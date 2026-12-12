"""Material parameter and texture upload for the renderer.

Reads the material table produced by ``atreeviewer.core.materials`` without
importing it: the renderer only needs, per material, the base color map path,
the normal map path, the alpha clip threshold, a constant fallback color, a two
sided flag, the shading model and that model's parameters. Every field spelling
is resolved by ``atreeviewer.render.channels.material_entries``, which is also
what ``available_channels`` uses, so the two entry points cannot disagree about
what a table says. That reader is what makes the real ``MaterialTable`` work: the
object is not iterable, it exposes ``len(table)``, ``params(index)`` and
``names``.

Two sided is resolved per material first and the renderer's global
``set_two_sided`` value is only the fallback for a table that declares nothing
(contract 9.5), so an asset that says single sided stays single sided.

Texture conventions (contract section 5):
    Base Color Map  RGBA image. RGB is the albedo, A is opacity.
    Normal Map      RGBA image. RG carries normal XY in -1..1, Z is rebuilt in
                    the shader. The B lane is model specific: translucency for the
                    leaves material, ambient occlusion for the trunk, ignored by the
                    standard model. BA beyond that is unused.
    Alpha Clip      threshold for discarding a fragment, default 0.333. Only the
                    standard model clips; a Megaplant material draws every texel.

Both uploads use a NON srgb format (``rgba8unorm``). Base color texels are then
delivered verbatim and ``shaders/common.wgsl`` linearizes them itself before the
Megaplant evaluation, which is what the reference material's sRGB sample delivers;
normal map texels must not be gamma decoded, which would corrupt the encoded XY.

A missing map never errors. ``base_color`` falls back to the material constant
and ``world_normal`` falls back to the vertex normal, because the flags in the
``Material`` record say whether a map exists; a neutral 1x1 placeholder is bound
in its place so the bind group is always complete.
"""

from __future__ import annotations

import io
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

import numpy as np

import wgpu

from . import channels as channels_module
from .geometry import ALPHA_CLIP_UNSET, MATERIAL_SIZE, pack_material

#: Alpha clip threshold the renderer starts a frame with when nothing says
#: otherwise. Mirrors ``core.materials.DEFAULT_ALPHA_CLIP`` (the render layer keeps
#: no runtime import of core) and is asserted equal to it in
#: ``tests/test_render_channels.py``. A material row that declares nothing does not
#: get this value baked into its record: it gets ``ALPHA_CLIP_UNSET`` so the shader
#: falls back to the frame threshold, which is what the user can still change.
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
    #: The threshold this material row declares. ``ALPHA_CLIP_UNSET`` (negative)
    #: means the row says nothing and the frame level ``set_alpha_clip`` decides.
    #: ``0.0`` is a real user value ("discard no fragments") and must not be
    #: confused with that silence.
    alpha_clip: float
    notes: List[str] = field(default_factory=list)
    #: ``True`` when the table answered the question, either through a resolved
    #: ``double_sided`` field, an older spelling of it, or the material name rule
    #: of decision 15. ``False`` means nothing in the asset said anything, so
    #: ``set_two_sided_default`` is in charge. See contract 9.5.
    two_sided_declared: bool = True
    base_color: Tuple[float, float, float, float] = (1.0, 1.0, 1.0, 1.0)
    #: Shading model and parameters this record was packed from. Kept on the entry so
    #: ``set_two_sided_default`` can rewrite one lane without a fresh table read.
    model: str = "standard"
    params: Dict[str, Any] = field(default_factory=dict)


def _as_path(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return text


def _as_color(value: Any) -> Tuple[float, float, float, float]:
    """Normalise a base color factor into four floats.

    A three component color is opaque: a material that only states an RGB albedo
    is not asking for transparency, and the alpha channel is what the base color
    map multiplies with the clip threshold.
    """
    out = [1.0, 1.0, 1.0, 1.0]
    if value is None:
        return tuple(out)  # type: ignore[return-value]
    flat = [float(v) for v in np.asarray(value, np.float32).reshape(-1)]
    if not flat:
        return tuple(out)  # type: ignore[return-value]
    if len(flat) == 3:
        flat.append(1.0)
    for slot in range(min(4, len(flat))):
        out[slot] = flat[slot]
    return (out[0], out[1], out[2], out[3])



def load_image_rgba(
    path: str,
    max_size: int = DEFAULT_MAX_SIZE,
    flip_rows: bool = True,
) -> Tuple[np.ndarray, Tuple[int, int], Tuple[int, int]]:
    """Decode an image file to contiguous ``(H, W, 4)`` uint8 RGBA, ready to upload.

    Returns ``(pixels, (width, height), (original_width, original_height))``.
    ``max_size`` of 0 or None keeps the native resolution. Downsampling uses
    ``Image.BOX`` (true area average) rather than ``BILINEAR`` so a half size
    mip is not an aliased point sample.

    With ``flip_rows``, which is the default because an upload is what this reader
    exists for, the rows come back **reversed** against what PIL decoded. A
    ``.atree`` keeps the UV origin of the DCC tool it was exported from: ``v = 0`` is
    the bottom of the image, the OpenGL convention, and ``docs/FORMAT.md`` states the
    stored value as ``uv = bias + q * scale`` with no transform on top. wgpu puts
    ``v = 0`` on the first uploaded row, so a top-down decode lands the whole map
    upside down and every leaf card samples the island mirrored across the atlas.
    Reversing the rows here is the same single flip the reference sample gets by
    baking the ``UsdPreviewSurface`` y-flip into the imported UVs
    (``Showcase_Tree.cpp``, "Its UVs already carry the UsdPreviewSurface y-flip,
    which SceneBuilder baked in from the imported material's texture transform"),
    so the two agree texel for texel on the colour map and on the normal map
    alike, and the ``uv0`` channel keeps reporting the stored value. Contract 10.50.

    ``flip_rows=False`` hands back the file in the order a person sees it, which is the
    right answer for a caller that paints the block rather than binds it: the material
    editor's thumbnail door (``cli.controller.texture_pixels``) builds a ``QImage``, where
    row 0 is the top of the picture, and taking the flip there too would show every
    texture in that panel upside down.  The default stays the upload's order: the flag
    moves the one reversal between the two consumers, it never adds a second one.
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
    pixels = np.ascontiguousarray(array[::-1] if flip_rows else array, dtype=np.uint8)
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


class _MaterialRow(NamedTuple):
    """One table row as ``MaterialLibrary._collect`` read it, before any GPU object.

    The row is collected first and bound afterwards so the whole table can be compared
    against what is already bound (contract 10.32): the resolved map path and the
    texture handle it produced are part of the row, and those are exactly what a bind
    group points at.
    """

    index: int
    name: str
    alpha_clip: float
    declared: bool
    two_sided: bool
    color: Tuple[float, float, float, float]
    base_color_path: str
    normal_path: str
    base_color_handle: Any
    normal_handle: Any
    has_base_color: int
    has_normal: int
    #: The shading model id and its parameter mapping. Both reach the packed record,
    #: so both belong in the row: a table that only changed one slider has to key
    #: differently, or the gate in ``sync`` would keep the old record bound.
    model: str
    params: Dict[str, Any]
    notes: Tuple[str, ...]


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
        #: Map path to ``(file size, bound size)`` for every texture the upload cap
        #: resized. Reported through ``notes`` and ``stats``; see ``texture``.
        self._resized: Dict[str, Tuple[Tuple[int, int], Tuple[int, int]]] = {}
        self._stats = {"decodes": 0, "texture_bytes": 0, "cache_hits": 0}
        #: Bumped whenever the texture cache loses entries a resolved table points
        #: at, so the sync gate below re builds instead of keeping bind groups over
        #: released textures.
        self._generation = 0
        #: Counts syncs that really rebuilt the bind groups. The renderer reads it in
        #: its draw list signature, because such a sync releases the groups a previous
        #: draw record bound.
        self._sync_generation = 0
        #: The entries the last real sync bound, in table order.
        self._entries: List[MaterialEntry] = []
        #: Key of ``_entries``, see ``_table_key``; None once anything bound changed.
        self._sync_key: Optional[Tuple[Any, ...]] = None
        #: Syncs handed the previous entries back without touching the device.
        self._sync_skips = 0
        #: Global two sided fallback, see ``set_two_sided_default`` and contract 9.5.
        self._two_sided_default = False

        self._disposed = False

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
                    # Read only storage rather than a uniform so one buffer serves the
                    # fragment and the compute stage with the same layout, and so a
                    # record offset stays MATERIAL_SIZE aligned without the 64 byte
                    # uniform padding rule getting in the way of odd indices.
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
        # One ``MATERIAL_SIZE`` record -- 256 bytes, sixteen ``vec4`` slots, the same
        # layout as a table row -- for the "no material table loaded" case. Kept in its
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
            # The synthetic row is the case "the material says nothing": it has to
            # inherit the frame level threshold, otherwise a baked in constant here
            # outranks whatever the user set with ``set_alpha_clip``.
            packed=pack_material(
                (1.0, 1.0, 1.0, 1.0), ALPHA_CLIP_UNSET, 0, 0, 0
            ),
            two_sided=False,
            has_base_color_map=False,
            has_normal_map=False,
            alpha_clip=ALPHA_CLIP_UNSET,
            notes=[],
            two_sided_declared=False,
            base_color=(1.0, 1.0, 1.0, 1.0),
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
        if tuple(original) != (width, height):
            # The bound texel is the BOX mean of a block of stored texels, and the
            # sampler then magnifies it. Naming the pair is the difference between a
            # memory decision the user can inspect and a texture that quietly stopped
            # being the one in the file.
            self._resized[str(path)] = (tuple(original), (width, height))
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

    @property
    def generation(self) -> int:
        """Texture cache generation, part of the ``sync`` dirty key."""
        return int(self._generation)

    @property
    def sync_generation(self) -> int:
        """Counts the ``sync`` calls that replaced the bind groups it handed out.

        ``ViewerRenderer._draw_signature`` reads this: a caller that syncs the library
        directly releases the bind groups the current draw records still name, and the
        renderer has to rebuild even when its own item list and material revision are
        untouched. Without it that rebuild would depend on the caller going through
        ``set_materials``.
        """
        return int(self._sync_generation)

    def _collect(
        self, materials: List[dict], roots: Optional[List[str]]
    ) -> Tuple[List[_MaterialRow], List[str]]:
        """Read every row ``sync`` would bind, and the notes that go with them.

        No GPU object is created here. Map paths are resolved and their handles looked
        up, which is what makes the gate honest rather than optimistic: a map file that
        appeared since the last sync produces a different handle and therefore a
        different table key, an unchanged one is a texture cache hit, and a row that
        still cannot find its file keeps its note and its placeholder.
        """
        rows: List[_MaterialRow] = []
        notes: List[str] = []
        undetermined = 0
        if len(materials) > _MAX_MATERIALS_PER_TABLE:
            # The parameter buffer holds exactly this many records, so the tail of a
            # longer table cannot be bound at all. Naming it here is the difference
            # between a capped render and a render that quietly redraws the first row:
            # draws past the cap fall through ``Renderer._material_for`` and say so too.
            notes.append(
                "material table holds %d rows, the bound table carries %d: the last %d "
                "are not on the GPU and their draws use row 0"
                % (
                    len(materials),
                    _MAX_MATERIALS_PER_TABLE,
                    len(materials) - _MAX_MATERIALS_PER_TABLE,
                )
            )
        for record in materials[:_MAX_MATERIALS_PER_TABLE]:
            index = int(record["index"])
            name = str(record["name"])
            bc_path = _as_path(record["base_color_map_path"])
            nm_path = _as_path(record["normal_map_path"])
            # A row that declares nothing gets the negative sentinel, not a baked in
            # threshold: substituting ``DEFAULT_ALPHA_CLIP`` here made the default and
            # a deliberate user ``0.0`` (discard nothing) indistinguishable inside the
            # buffer, so the frame level value always won. Silence is now the sentinel
            # and ``0.0`` stays the legal threshold the user asked for.
            alpha_clip = record["alpha_clip"]
            alpha_clip = (
                ALPHA_CLIP_UNSET if alpha_clip is None else float(alpha_clip)
            )
            declared = record["double_sided"] is not None
            two_sided_value = (
                bool(record["double_sided"]) if declared else self._two_sided_default
            )
            undetermined += 0 if declared else 1
            color = _as_color(record["base_color"])
            model = str(record.get("model") or "standard")
            raw_params = record.get("params") or {}
            params = dict(raw_params) if isinstance(raw_params, dict) else {}
            if record.get("params_error"):
                # The shading parameters are the packed defaults, not the asset's. Without
                # this line the frame is indistinguishable from one whose material really
                # declares nothing.
                notes.append(
                    "material %d (%s): shading parameters unreadable, the packed defaults "
                    "are used (%s)" % (index, name, record["params_error"])
                )

            bc_handle = self._placeholder_bc
            nm_handle = self._placeholder_nm
            has_bc = 0
            has_nm = 0
            row_notes: List[str] = []
            for kind, raw_path in (("base_color", bc_path), ("normal", nm_path)):
                if not raw_path:
                    continue
                resolved = self.resolve_path(raw_path, roots)
                if resolved is None:
                    row_notes.append(
                        "%s map missing for material %d: %s" % (kind, index, raw_path)
                    )
                    continue
                try:
                    handle = self.texture(resolved)
                except MaterialUploadError as exc:
                    row_notes.append("%s map unusable: %s" % (kind, exc))
                    continue
                if kind == "base_color":
                    bc_handle, has_bc = handle, 1
                    bc_path = resolved
                else:
                    nm_handle, has_nm = handle, 1
                    nm_path = resolved
            rows.append(
                _MaterialRow(
                    index=index,
                    name=name,
                    alpha_clip=alpha_clip,
                    declared=declared,
                    two_sided=two_sided_value,
                    color=color,
                    base_color_path=str(bc_path or ""),
                    normal_path=str(nm_path or ""),
                    base_color_handle=bc_handle,
                    normal_handle=nm_handle,
                    has_base_color=has_bc,
                    has_normal=has_nm,
                    model=model,
                    params=params,
                    notes=tuple(row_notes),
                )
            )
            notes.extend(row_notes)
        if undetermined:
            # Say it out loud: the global fallback is in charge for these rows, which
            # is the gap contract 9.5 asks dev1 to close.
            notes.append(
                "%d materials declare no two sided state, the global default %s is used"
                % (undetermined, "on" if self._two_sided_default else "off")
            )
        return rows, notes

    def _table_key(
        self, rows: List[_MaterialRow], material_count: int, roots: Optional[List[str]]
    ) -> Tuple[Any, ...]:
        """Content key of the state ``_collect`` just read.

        Everything that reaches a bind group or the parameter buffer is in here: the
        texture cache generation, the upload size and mip count, the global two sided
        fallback, the roots, how many rows the table has at all (not just how many were
        taken), and per row the index, the name, the resolved map paths, the identity of
        the handles those paths produced, the alpha clip sentinel, the two sided answer,
        the base color, the shading model and its parameters. Two tables that key alike
        cannot differ in what the device holds, which is the whole claim the gate in
        ``sync`` makes.

        The parameters go in as a sorted key/value tuple rather than the dict, which is
        unorderable and would compare by identity; a float slider moved by 0.01 has to
        reach the buffer, so it has to change the key.

        The sync generation is deliberately absent: it counts uploads, so putting it in
        the key it gates would make every upload a reason to upload again. The renderer
        reads it separately, in its draw list signature.
        """
        return (
            int(self._generation),
            int(self._max_size),
            int(self._mips),
            bool(self._two_sided_default),
            tuple(str(root) for root in (roots or ())),
            int(material_count),
            tuple(
                (
                    row.index,
                    row.name,
                    row.base_color_path,
                    row.normal_path,
                    row.alpha_clip,
                    row.two_sided,
                    row.color,
                    row.model,
                    tuple(sorted(row.params.items())),
                    id(row.base_color_handle),
                    id(row.normal_handle),
                )
                for row in rows
            ),
        )

    def sync(
        self,
        table: Any,
        roots: Optional[List[str]] = None,
        two_sided: Optional[bool] = None,
    ) -> List[MaterialEntry]:
        """Rebuild the per material bind groups from a material table.

        ``table`` goes through ``channels.material_entries``, the single reader for
        every shape a table has: the real ``core.materials.MaterialTable`` is not
        iterable at all (``len(table)`` plus ``params(index)`` and a ``names``
        list), the CLI forwards a list of dicts with ``base_color_map`` style keys,
        and the fixtures are dataclasses. Iterating the core table produced an empty
        list, which read as "this asset has no textures".

        ``two_sided`` is the global fallback for a material the table cannot answer.
        A resolved ``double_sided`` wins, then an older field spelling, then the
        material name rule (contract 9.5); only when all three are silent does this
        value apply, so ``renderer.set_two_sided`` cannot override an asset.
        Materials whose map file is missing keep working with the placeholder
        texture and record a note.

        Contract 10.32 gates the call. The rows are collected first (``_collect``) and
        keyed (``_table_key``); a table that keys the same as the entries already bound
        returns those entries without creating a bind group, writing the parameter
        buffer or releasing anything. The renderer's ``set_materials`` reads
        ``sync_generation`` across the call to learn whether the draws it built from
        the previous answer are still valid.
        """
        if self._disposed:
            raise MaterialUploadError("material library is disposed")
        if two_sided is not None:
            self._two_sided_default = bool(two_sided)
        materials = channels_module.material_entries(table)
        rows, notes = self._collect(materials, roots)
        self._notes = notes
        key = self._table_key(rows, len(materials), roots)
        if key == self._sync_key and len(self._entries) == len(rows):
            # Contract 10.32: the controller pushes its table on every presented frame.
            # Rows that resolve to the maps, the parameter bytes and the two sided
            # answers already bound need no new bind group, no parameter write and no
            # release of the groups the live draw records point at, so the previous
            # entries are handed straight back. This is also what makes the sync cheap
            # enough to keep calling ``_collect`` per frame: the filesystem and the
            # texture cache are still consulted, the device is not.
            self._sync_skips += 1
            return list(self._entries)
        entries: List[MaterialEntry] = []
        # Sized by the rows that get written, not by the table that came in. ``_collect``
        # caps the rows it resolves at ``_MAX_MATERIALS_PER_TABLE``, so a longer table
        # would otherwise hand ``write_buffer`` more bytes than the destination holds --
        # a validation error on an asset with more materials than the shipped one.
        packed = np.zeros((max(1, len(rows)) * MATERIAL_SIZE // 4,), np.float32)
        for row in rows:
            # The table names the slot its record lives in, so an index the collected
            # rows do not cover would write outside ``packed`` as a broadcast error from
            # numpy rather than as the reason the table is wrong.
            if not 0 <= int(row.index) < len(rows):
                raise MaterialUploadError(
                    "material %r is indexed %d, outside the %d rows collected"
                    % (row.name, int(row.index), len(rows))
                )
            packed_record = pack_material(
                row.color,
                row.alpha_clip,
                row.has_base_color,
                row.has_normal,
                1 if row.two_sided else 0,
                row.model,
                row.params,
            )
            offset = row.index * (MATERIAL_SIZE // 4)
            packed[offset:offset + packed_record.size] = packed_record
            param_buffer = self._param_buffer
            bind_group = self._device.create_bind_group(
                label="atree-material-%d" % row.index,
                layout=self.bind_group_layout,
                entries=[
                    {"binding": 0, "resource": self._sampler},
                    {"binding": 1, "resource": row.base_color_handle.view},
                    {"binding": 2, "resource": row.normal_handle.view},
                    {
                        "binding": 3,
                        "resource": {
                            "buffer": param_buffer,
                            "offset": row.index * MATERIAL_SIZE,
                            "size": MATERIAL_SIZE,
                        },
                    },
                ],
            )
            entries.append(
                MaterialEntry(
                    index=row.index,
                    name=row.name,
                    bind_group=bind_group,
                    packed=packed_record,
                    two_sided=row.two_sided,
                    has_base_color_map=bool(row.has_base_color),
                    has_normal_map=bool(row.has_normal),
                    alpha_clip=row.alpha_clip,
                    notes=list(row.notes),
                    two_sided_declared=row.declared,
                    base_color=row.color,
                    model=row.model,
                    params=dict(row.params),
                )
            )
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
        self._entries = entries
        self._sync_key = key
        self._sync_generation += 1
        return list(entries)

    def set_two_sided_default(self, enabled: bool) -> bool:
        """Change the global fallback without reloading a single texture.

        Only the entries whose table declared nothing follow the new value; a
        material that resolves ``double_sided`` keeps its own answer, which is what
        makes ``set_two_sided`` a fallback rather than an override. Returns ``True``
        when at least one packed record changed, so the caller knows to rebuild its
        draw list and reselect pipelines.
        """
        value = bool(enabled)
        if self._disposed:
            return False
        changed = value != self._two_sided_default
        self._two_sided_default = value
        if not changed:
            return False
        touched = False
        rows = list(self._groups.values())
        if self._fallback_entry is not None:
            rows.append(self._fallback_entry)
        for entry in rows:
            if entry is self._fallback_entry:
                # The synthetic entry exists precisely for the no table case.
                entry.two_sided = value
            elif entry.two_sided_declared or entry.two_sided == value:
                continue
            else:
                entry.two_sided = value
            entry.packed = pack_material(
                entry.base_color,
                entry.alpha_clip,
                1 if entry.has_base_color_map else 0,
                1 if entry.has_normal_map else 0,
                1 if value else 0,
                entry.model,
                entry.params,
            )
            if entry.index >= 0:
                offset = entry.index * MATERIAL_SIZE
                self._device.queue.write_buffer(
                    self._param_buffer, offset, entry.packed.tobytes()
                )
            else:
                self._device.queue.write_buffer(
                    self._fallback_buffer, 0, entry.packed.tobytes()
                )
            touched = True
        return touched

    @property
    def notes(self) -> List[str]:
        notes = list(self._notes)
        for path in sorted(self._resized):
            stored, bound = self._resized[path]
            notes.append(
                "texture %s is %dx%d in the file and bound as %dx%d: every texel on "
                "screen is the mean of a stored block (upload cap %d, 0 means no cap)"
                % (
                    os.path.basename(path),
                    stored[0],
                    stored[1],
                    bound[0],
                    bound[1],
                    self._max_size,
                )
            )
        return notes

    @property
    def entries(self) -> List[MaterialEntry]:
        """What this library currently has bound, in table order.

        Read this instead of keeping a copy elsewhere: ``sync`` returns the same list
        on a gated call and a fresh one after an upload, and a copy can outlive the
        bind groups a later sync released.
        """
        return self._entries

    @property
    def sync_key(self) -> Optional[Tuple[Any, ...]]:
        """Key of the entries ``sync`` last really uploaded, None before that."""
        return self._sync_key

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
        declared = sum(1 for entry in self._groups.values() if entry.two_sided_declared)
        return {
            "decodes": self._stats["decodes"],
            "cache_hits": self._stats["cache_hits"],
            "texture_bytes": self._stats["texture_bytes"],
            "materials": len(self._groups),
            "cached_textures": len(self._cache),
            "max_size": self._max_size,
            "resized_textures": len(self._resized),
            "material_cap": _MAX_MATERIALS_PER_TABLE,
            "mips": self._mips,
            # Contract 9.5 evidence: how many rows answered for themselves and what
            # the fallback says for the rest.
            "two_sided_default": bool(self._two_sided_default),
            "two_sided_declared": declared,
            "two_sided_fallback": len(self._groups) - declared,
            # Contract 10.32 evidence: sync_skips counts the sync calls that handed
            # back the already bound entries instead of rebuilding them, so a caller
            # can watch the dirty gate work without instrumenting the device.
            "sync_skips": self._sync_skips,
            "sync_generation": int(self._sync_generation),
            "texture_generation": int(self._generation),
        }

    def clear_textures(self) -> None:
        for handle in self._cache.values():
            handle.release()
        self._cache.clear()
        self._stats["texture_bytes"] = 0
        # Every handle the cached table keyed on is gone, and a fresh upload of the
        # same path can land on a recycled address, so the gate has to forget it.
        self._generation += 1
        self._sync_key = None
        # And the scaling record goes with them: ``notes`` reads it as "bound as WxH",
        # which is a claim about a texture that is no longer bound.  A caption outliving
        # the picture it describes is the failure this lane keeps being asked about.
        self._resized.clear()

    def dispose(self) -> None:
        """Release every GPU object this library owns. Idempotent."""
        if self._disposed:
            return
        for entry in self._groups.values():
            try:
                entry.bind_group._release()
            except Exception:
                pass
        self._groups.clear()
        self._entries = []
        self._sync_key = None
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
        self._disposed = True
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
