"""Material parameter and texture upload for the renderer.

Reads the material table produced by ``atreeviewer.core.materials`` without
importing it: the renderer only needs, per material, the base color map path,
the normal map path, the alpha clip threshold, a constant fallback color and a
two sided flag. Attribute lookup is defensive so a field name that changes in
core produces a visible note and a default value, not a crash mid frame.

Texture conventions (contract section 5):
    Base Color Map  RGBA image. RGB is the albedo, A is opacity.
    Normal Map      RGBA image. RG carries normal XY in -1..1, Z is rebuilt in
                    the shader, BA is ignored.
    Alpha Clip      threshold for discarding a fragment, default 0.333.

Both uploads use a NON srgb format (``rgba8unorm``). Base color texels are then
delivered verbatim, which is what the display-space shading model in
``shaders/common.wgsl`` expects, and normal map texels are not gamma decoded,
which would corrupt the encoded XY.

A missing map never errors. ``base_color`` falls back to the material constant
and ``detailed_normal`` falls back to the vertex normal, because the flags in
the ``Material`` record say whether a map exists; a neutral 1x1 placeholder is
bound in its place so the bind group is always complete.
"""

from __future__ import annotations

import io
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

import wgpu

from .geometry import MATERIAL_SIZE, pack_material

#: Alpha clip threshold required by the contract when a material omits one.
DEFAULT_ALPHA_CLIP = 0.333

#: Downscale longest edge to this before upload. A 4096x4096 RGBA8 TGA is 64 MB
#: of host memory and the same on the device; the viewer default keeps it at
#: 2048 (16 MB) which is still sharper than a viewport at 1280x800.
DEFAULT_MAX_SIZE = 2048

_MAX_MATERIALS_PER_TABLE = 64


class MaterialUploadError(RuntimeError):
    """Raised when a texture exists but cannot be decoded or uploaded."""


@dataclass
class TextureHandle:
    """One uploaded 2D texture plus its metadata."""

    path: str
    texture: Any
    view: Any
    width: int
    height: int
    mip_levels: int
    original_size: Tuple[int, int]
    bytes_uploaded: int

    def release(self) -> None:
        try:
            self.texture._release()
        except Exception:
            pass


@dataclass
class MaterialEntry:
    """Everything the renderer needs to draw with one material."""

    index: int
    name: str
    bind_group: Any
    packed: np.ndarray
    two_sided: bool
    has_base_color_map: bool
    has_normal_map: bool
    alpha_clip: float
    notes: List[str] = field(default_factory=list)


def _first(obj: Any, names: Tuple[str, ...], default: Any = None) -> Any:
    for name in names:
        if obj is None:
            break
        if hasattr(obj, name):
            return getattr(obj, name)
    if isinstance(obj, dict):
        for name in names:
            if name in obj:
                return obj[name]
    return default


def _as_path(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return text


def load_image_rgba(
    path: str, max_size: int = DEFAULT_MAX_SIZE
) -> Tuple[np.ndarray, Tuple[int, int], Tuple[int, int]]:
    """Decode an image file to contiguous ``(H, W, 4)`` uint8 RGBA.

    Returns ``(pixels, (width, height), (original_width, original_height))``.
    ``max_size`` of 0 or None keeps the native resolution. Downsampling uses
    ``Image.BOX`` (true area average) rather than ``BILINEAR`` so a half size
    mip is not an aliased point sample.
    """
    from PIL import Image

    if not os.path.isfile(path):
        raise MaterialUploadError("texture file not found: %s" % path)
    try:
        with Image.open(path) as handle:
            handle.load()
            original = (int(handle.width), int(handle.height))
            if max_size and max(original) > int(max_size):
                ratio = float(max_size) / float(max(original))
                new_size = (
                    max(1, int(round(original[0] * ratio))),
                    max(1, int(round(original[1] * ratio))),
                )
                handle = handle.resize(new_size, Image.BOX)
            if handle.mode != "RGBA":
                handle = handle.convert("RGBA")
            array = np.asarray(handle, dtype=np.uint8)
    except MaterialUploadError:
        raise
    except Exception as exc:
        raise MaterialUploadError(
            "could not decode texture %s: %s: %s" % (path, type(exc).__name__, exc)
        ) from exc
    if array.ndim == 2:
        array = np.repeat(array[:, :, None], 4, axis=2)
    pixels = np.ascontiguousarray(array, dtype=np.uint8)
    return pixels, (int(pixels.shape[1]), int(pixels.shape[0])), original


def _mip_levels(width: int, height: int, count: int) -> int:
    if count <= 1:
        return 1
    largest = max(width, height)
    levels = 1
    while largest > 1 and levels < int(count):
        largest //= 2
        levels += 1
    return levels


class MaterialLibrary:
    """Owns the group 2 bind layout, the sampler, decoded textures and cache.

    Typical use from the renderer::

        library = MaterialLibrary(device)
        entries = library.sync(table)
    """

    def __init__(
        self,
        device: Any,
        max_size: int = DEFAULT_MAX_SIZE,
        mips: int = 1,
    ) -> None:
        self._device = device
        self._queue = device.queue
        self._max_size = int(max_size) if max_size else 0
        self._mips = max(1, int(mips))
        self._cache: Dict[Tuple[str, int], TextureHandle] = {}
        self._groups: Dict[int, MaterialEntry] = {}
        self._notes: List[str] = []
        self._stats = {"decodes": 0, "texture_bytes": 0, "cache_hits": 0}

        self._placeholder_bc = self._solid((255, 255, 255, 255), "bc-placeholder")
        self._placeholder_nm = self._solid((128, 128, 255, 255), "nm-placeholder")
        # max_anisotropy stays at 1: anisotropic filtering is an optional wgpu
        # feature and this machine's adapter does not advertise it in the core
        # feature level the device is created with.
        self._sampler = device.create_sampler(
            label="atree-map-sampler",
            address_mode_u="repeat",
            address_mode_v="repeat",
            address_mode_w="clamp-to-edge",
            mag_filter="linear",
            min_filter="linear",
            mipmap_filter="linear" if self._mips > 1 else "nearest",
            lod_min_clamp=0.0,
            lod_max_clamp=float(max(1, self._mips)),
            max_anisotropy=1,
        )
        # FRAGMENT | COMPUTE: the same sampler, maps and material record are read
        # by the fragment stages and by the compute voxel backend, and one bind
        # group per material has to serve both. wgpu matches a pipeline layout
        # entry against the layout object, not the stage mask, so widening the
        # visibility costs the fragment path nothing.
        _material_stage = int(wgpu.ShaderStage.FRAGMENT | wgpu.ShaderStage.COMPUTE)
        self.bind_group_layout = device.create_bind_group_layout(
            label="atree-materials",
            entries=[
                {
                    "binding": 0,
                    "visibility": _material_stage,
                    "sampler": {"type": str(wgpu.SamplerBindingType.filtering)},
                },
                {
                    "binding": 1,
                    "visibility": _material_stage,
                    "texture": {
                        "sample_type": str(wgpu.TextureSampleType.float),
                        "view_dimension": "2d",
                        "multisampled": False,
                    },
                },
                {
                    "binding": 2,
                    "visibility": _material_stage,
                    "texture": {
                        "sample_type": str(wgpu.TextureSampleType.float),
                        "view_dimension": "2d",
                        "multisampled": False,
                    },
                },
                {
                    # Read only storage rather than a uniform: the material record
                    # is 32 bytes and the device demands 64 byte alignment for
                    # uniform buffer offsets, which would waste half the slot and
                    # break odd indices. Storage only needs 32 byte alignment.
                    "binding": 3,
                    "visibility": _material_stage,
                    "buffer": {
                        "type": str(wgpu.BufferBindingType.read_only_storage),
                        "has_dynamic_offset": False,
                        "min_binding_size": MATERIAL_SIZE,
                    },
                },
            ],
        )
        self._param_buffer = device.create_buffer(
            label="atree-material-params",
            size=max(MATERIAL_SIZE, _MAX_MATERIALS_PER_TABLE * MATERIAL_SIZE),
            usage=int(wgpu.BufferUsage.STORAGE) | int(wgpu.BufferUsage.COPY_DST),
        )
        # One 32 byte record for the "no material table loaded" case. Kept in its
        # own buffer so sync() rewriting the table buffer can never leave a draw
        # pointing at a half updated record.
        self._fallback_buffer = device.create_buffer(
            label="atree-material-fallback",
            size=MATERIAL_SIZE,
            usage=int(wgpu.BufferUsage.STORAGE) | int(wgpu.BufferUsage.COPY_DST),
        )
        self._fallback_group = device.create_bind_group(
            label="atree-material-fallback-group",
            layout=self.bind_group_layout,
            entries=[
                {"binding": 0, "resource": self._sampler},
                {"binding": 1, "resource": self._placeholder_bc.view},
                {"binding": 2, "resource": self._placeholder_nm.view},
                {
                    "binding": 3,
                    "resource": {
                        "buffer": self._fallback_buffer,
                        "offset": 0,
                        "size": MATERIAL_SIZE,
                    },
                },
            ],
        )
        self._fallback_entry = MaterialEntry(
            index=-1,
            name="fallback",
            bind_group=self._fallback_group,
            packed=pack_material(
                (1.0, 1.0, 1.0, 1.0), DEFAULT_ALPHA_CLIP, 0, 0, 0
            ),
            two_sided=False,
            has_base_color_map=False,
            has_normal_map=False,
            alpha_clip=DEFAULT_ALPHA_CLIP,
            notes=[],
        )
        self._queue.write_buffer(
            self._fallback_buffer, 0, self._fallback_entry.packed.tobytes()
        )

    # -- textures ----------------------------------------------------------

    def _solid(self, rgba: Tuple[int, int, int, int], label: str) -> TextureHandle:
        data = np.array([[[rgba[0], rgba[1], rgba[2], rgba[3]]]], np.uint8)
        texture = self._device.create_texture(
            label=label,
            size=(1, 1, 1),
            format="rgba8unorm",
            usage=int(wgpu.TextureUsage.TEXTURE_BINDING)
            | int(wgpu.TextureUsage.COPY_DST),
            mip_level_count=1,
            sample_count=1,
            dimension="2d",
            view_formats=[],
        )
        self._device.queue.write_texture(
            {"texture": texture, "mip_level": 0, "origin": (0, 0, 0)},
            data.tobytes(),
            {"bytes_per_row": 4, "rows_per_image": 1},
            (1, 1, 1),
        )
        return TextureHandle(
            path="",
            texture=texture,
            view=texture.create_view(label=label),
            width=1,
            height=1,
            mip_levels=1,
            original_size=(1, 1),
            bytes_uploaded=4,
        )

    def texture(self, path: str, max_size: Optional[int] = None) -> TextureHandle:
        """Load, optionally downscale and upload ``path``, cached by key."""
        size = self._max_size if max_size is None else int(max_size)
        key = (os.path.normcase(os.path.abspath(path)), size)
        hit = self._cache.get(key)
        if hit is not None:
            self._stats["cache_hits"] += 1
            return hit
        pixels, (width, height), original = load_image_rgba(path, size)
        levels = _mip_levels(width, height, self._mips)
        texture = self._device.create_texture(
            label=os.path.basename(path)[:48],
            size=(width, height, 1),
            format="rgba8unorm",
            usage=int(wgpu.TextureUsage.TEXTURE_BINDING)
            | int(wgpu.TextureUsage.COPY_DST),
            mip_level_count=levels,
            sample_count=1,
            dimension="2d",
            view_formats=[],
        )
        view = texture.create_view(label=os.path.basename(path)[:48])
        self._write_rgba(texture, pixels, 0)
        uploaded = int(pixels.nbytes)
        for level in range(1, levels):
            height_l = max(1, height >> level)
            width_l = max(1, width >> level)
            from PIL import Image

            resized = np.asarray(
                Image.fromarray(pixels).resize((width_l, height_l), Image.BOX),
                np.uint8,
            )
            self._write_rgba(texture, resized, level)
            uploaded += int(resized.nbytes)
        handle = TextureHandle(
            path=path,
            texture=texture,
            view=view,
            width=width,
            height=height,
            mip_levels=levels,
            original_size=original,
            bytes_uploaded=uploaded,
        )
        self._cache[key] = handle
        self._stats["decodes"] += 1
        self._stats["texture_bytes"] += uploaded
        return handle

    def _write_rgba(self, texture: Any, pixels: np.ndarray, level: int) -> None:
        """Upload one mip. ``queue.write_texture`` needs no row alignment.

        That is why the 256 byte padding rule only shows up on the readback path
        in ``offscreen.py``, not here.
        """
        width, height = int(pixels.shape[1]), int(pixels.shape[0])
        self._device.queue.write_texture(
            {"texture": texture, "mip_level": level, "origin": (0, 0, 0)},
            np.ascontiguousarray(pixels, np.uint8).tobytes(),
            {"bytes_per_row": width * 4, "rows_per_image": height},
            (width, height, 1),
        )

    # -- table sync --------------------------------------------------------

    def resolve_path(self, path: str, roots: Optional[List[str]] = None) -> Optional[str]:
        """Return an existing file for ``path`` or None.

        Core stores USD style material paths and map paths that may be relative
        to the asset directory, so the lookup tries the path as given, then each
        root, then a basename search inside ``Material`` style subdirectories of
        those roots. Windows separators are preserved: no rewriting happens, so
        a path that already resolves is untouched.
        """
        if os.path.isfile(path):
            return path
        base = os.path.basename(path.replace("\\", "/"))
        roots = roots or []
        candidates = [os.path.join(root, base) for root in roots]
        candidates += [
            os.path.join(root, "Material", base)
            for root in roots
            if os.path.isdir(os.path.join(root, "Material"))
        ]
        for candidate in candidates:
            if candidate and os.path.isfile(candidate):
                return candidate
        return None

    def sync(
        self, table: Any, roots: Optional[List[str]] = None
    ) -> List[MaterialEntry]:
        """Rebuild the per material bind groups from a material table.

        ``table`` may expose ``materials`` or ``params`` or be a plain sequence.
        Materials whose map file is missing keep working with the placeholder
        texture and record a note.
        """
        materials = _iter_materials(table)
        entries: List[MaterialEntry] = []
        packed = np.zeros((max(1, len(materials)) * MATERIAL_SIZE // 4,), np.float32)
        self._notes = []
        for index, material in enumerate(materials[:_MAX_MATERIALS_PER_TABLE]):
            name = str(_first(material, ("name", "path", "usd_path"), "material_%d" % index))
            bc_path = _as_path(
                _first(material, ("base_color_map_path", "base_color_map", "diffuse_texture"))
            )
            nm_path = _as_path(
                _first(material, ("normal_map_path", "normal_map", "normal_texture"))
            )
            alpha_clip = _first(material, ("alpha_clip",), None)
            alpha_clip = (
                DEFAULT_ALPHA_CLIP if alpha_clip is None else float(alpha_clip)
            )
            two_sided = bool(
                _first(
                    material,
                    ("two_sided", "is_two_sided", "double_sided"),
                    "twosided" in name.lower().replace("/", "_").split("_"),
                )
            )
            color_value = _first(
                material,
                (
                    "base_color",
                    "base_color_factor",
                    "diffuse_color",
                    "color",
                ),
                (1.0, 1.0, 1.0, 1.0),
            )
            color = np.ones(4, np.float32)
            flat = np.asarray([float(v) for v in color_value], np.float32).reshape(-1)
            color[: min(4, flat.size)] = flat[: min(4, flat.size)]
            if flat.size == 3:
                color[3] = 1.0

            bc_handle = self._placeholder_bc
            nm_handle = self._placeholder_nm
            has_bc = 0
            has_nm = 0
            notes: List[str] = []
            for kind, raw_path in (("base_color", bc_path), ("normal", nm_path)):
                if not raw_path:
                    continue
                resolved = self.resolve_path(raw_path, roots)
                if resolved is None:
                    notes.append("%s map missing for material %d: %s" % (kind, index, raw_path))
                    continue
                try:
                    handle = self.texture(resolved)
                except MaterialUploadError as exc:
                    notes.append("%s map unusable: %s" % (kind, exc))
                    continue
                if kind == "base_color":
                    bc_handle, has_bc = handle, 1
                else:
                    nm_handle, has_nm = handle, 1

            record = pack_material(
                (float(color[0]), float(color[1]), float(color[2]), float(color[3])),
                alpha_clip,
                has_bc,
                has_nm,
                1 if two_sided else 0,
            )
            offset = index * (MATERIAL_SIZE // 4)
            packed[offset:offset + record.size] = record

            param_buffer = self._param_buffer
            bind_group = self._device.create_bind_group(
                label="atree-material-%d" % index,
                layout=self.bind_group_layout,
                entries=[
                    {"binding": 0, "resource": self._sampler},
                    {"binding": 1, "resource": bc_handle.view},
                    {"binding": 2, "resource": nm_handle.view},
                    {
                        "binding": 3,
                        "resource": {
                            "buffer": param_buffer,
                            "offset": index * MATERIAL_SIZE,
                            "size": MATERIAL_SIZE,
                        },
                    },
                ],
            )
            entries.append(
                MaterialEntry(
                    index=index,
                    name=name,
                    bind_group=bind_group,
                    packed=record,
                    two_sided=two_sided,
                    has_base_color_map=bool(has_bc),
                    has_normal_map=bool(has_nm),
                    alpha_clip=alpha_clip,
                    notes=notes,
                )
            )
            self._notes.extend(notes)

        if entries:
            self._device.queue.write_buffer(
                self._param_buffer, 0, np.ascontiguousarray(packed).tobytes()
            )
        for old in self._groups.values():
            try:
                old.bind_group._release()
            except Exception:
                pass
        self._groups = {entry.index: entry for entry in entries}
        return entries

    @property
    def notes(self) -> List[str]:
        return list(self._notes)

    def entry(self, index: int) -> Optional[MaterialEntry]:
        return self._groups.get(int(index))

    def fallback_entry(self) -> MaterialEntry:
        """Material 0 when a table is loaded, else a synthetic white entry.

        Never returns ``None``: the mesh and voxel pipelines both declare the
        material bind group, and wgpu refuses a draw whose pipeline layout
        mentions a group that was never set, so every draw has to resolve to a
        real group even before an asset is opened.
        """
        entry = self._groups.get(0)
        if entry is not None:
            return entry
        return self._fallback_entry

    def counters(self) -> Dict[str, int]:
        """Decoding counters, for diffing around a known upload."""
        stats = self.stats()
        keys = ("decodes", "cache_hits", "texture_bytes")
        return {key: int(stats[key]) for key in keys}

    def stats(self) -> Dict[str, Any]:
        return {
            "decodes": self._stats["decodes"],
            "cache_hits": self._stats["cache_hits"],
            "texture_bytes": self._stats["texture_bytes"],
            "materials": len(self._groups),
            "cached_textures": len(self._cache),
            "max_size": self._max_size,
            "mips": self._mips,
        }

    def clear_textures(self) -> None:
        for handle in self._cache.values():
            handle.release()
        self._cache.clear()
        self._stats["texture_bytes"] = 0

    def dispose(self) -> None:
        """Release every GPU object this library owns. Idempotent."""
        for entry in self._groups.values():
            try:
                entry.bind_group._release()
            except Exception:
                pass
        self._groups.clear()
        for resource in (self._fallback_entry,):
            if resource is not None and resource.bind_group is not None:
                try:
                    resource.bind_group._release()
                except Exception:
                    pass
        for buffer in (self._fallback_buffer, self._param_buffer):
            try:
                buffer.destroy()
            except Exception:
                pass
        self.clear_textures()
        for resource in (self._placeholder_bc, self._placeholder_nm):
            if resource is not None:
                resource.release()
        self._placeholder_bc = None  # type: ignore[assignment]
        self._placeholder_nm = None  # type: ignore[assignment]
        try:
            self._sampler._release()
        except Exception:
            pass
        try:
            self._param_buffer.destroy()
        except Exception:
            pass
        try:
            self.bind_group_layout._release()
        except Exception:
            pass


def _iter_materials(table: Any) -> List[Any]:
    """Normalise the possible material table shapes into a list."""
    if table is None:
        return []
    for name in ("materials", "params", "entries"):
        value = getattr(table, name, None)
        if isinstance(value, (list, tuple)):
            return list(value)
    if isinstance(table, dict):
        for name in ("materials", "params"):
            if isinstance(table.get(name), (list, tuple)):
                return list(table[name])
        return list(table.values())
    try:
        return list(table)
    except TypeError:
        return []
