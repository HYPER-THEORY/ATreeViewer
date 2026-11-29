"""ViewerRenderer: the three render passes and the per frame timing.

Passes, in order, inside one render pass so the depth buffer is shared:

1. background fullscreen triangle (only when enabled, depth compare always,
   depth write off)
2. mesh clusters, indexed triangles, one draw per material range
3. voxel clusters, CPU expanded boxes, same draw loop

Pipeline layouts are per pass and must match exactly what the shader module
declares: wgpu-native refuses a draw when a pipeline layout mentions a bind
group that was never bound, so the background pass has its own one entry layout.

Timing
------
``render()`` returns the CPU wall clock milliseconds of the frame and stores it
in ``last_frame_ms``. ``last_submit_ms`` brackets only ``queue.submit``. The UI
shows the largest of the two as "last render time"; both are CPU side because
wgpu-py has no timestamp query wrapper here, so the number is "time the app was
busy producing this frame", which is what the contract asks to display.

Idle behaviour
--------------
The upper layer stops calling ``render()`` when the view is static. Nothing in
this class clears or releases the color target outside ``render()``, so the last
presented image stays on screen indefinitely.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

import wgpu

from . import channels as channels_module
from .device import srgb_target_is_linearizing
from .geometry import (
    DRAW_PARAMS_SIZE,
    FRAME_UNIFORM_SIZE,
    GeometryCache,
    RenderItem,
    pack_draw_params,
    pack_frame_uniform,
    vertex_attributes,
)
from .materials_gpu import DEFAULT_ALPHA_CLIP, MaterialLibrary

SHADER_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "shaders")
DEPTH_FORMAT = "depth24plus"
OFFSCREEN_FORMAT = "rgba8unorm"
#: Neutral clear color used when the background pass is switched off. Mostly a
#: test hook: with no background drawn, discarded fragments stay exactly here.
NO_BACKGROUND_CLEAR: Tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)


class ShaderCompileError(RuntimeError):
    """A WGSL module failed to compile or a pipeline failed to build."""

    def __init__(self, stage: str, detail: str) -> None:
        self.stage = stage
        self.detail = detail
        super().__init__("%s failed: %s" % (stage, one_line(detail)))


class ShaderSourceError(RuntimeError):
    """A ``.wgsl`` file is missing or contains non ASCII bytes."""


def one_line(text: str) -> str:
    """Collapse to a single printable ASCII line, for the CLI reply envelope.

    The contract requires the ``err`` field to be one ASCII line. Whitespace is
    run together instead of using ``repr``, so a driver message stays readable
    after passing through here.
    """
    return " ".join(sanitize(text).split())


def sanitize(text: str) -> str:
    """Return printable ASCII only.

    Two jobs. Contract section 7 requires ASCII in every artifact and a wgpu
    shader error carries box drawing characters for the source location, which
    become their escape form here. Tabs, carriage returns and newlines become
    spaces so the result always fits on the CLI's single json output line. The
    return value is always safe to ``encode("ascii")``.
    """
    text = str(text)
    text = "".join(char if 32 <= ord(char) < 127 else " " for char in text)
    text = " ".join(text.split())
    return text.encode("ascii", "backslashreplace").decode("ascii")


def read_source_file(name: str) -> str:
    """Read ``<name>.wgsl`` from disk and require pure ASCII bytes."""
    path = os.path.join(SHADER_DIR, "%s.wgsl" % name)
    if not os.path.isfile(path):
        raise ShaderSourceError("shader source missing: %s" % path)
    with open(path, "rb") as handle:
        raw = handle.read()
    try:
        return raw.decode("ascii")
    except UnicodeDecodeError as exc:
        raise ShaderSourceError(
            "shader %s is not pure ASCII at byte %d" % (name, int(exc.start))
        ) from exc


def read_shader(name: str) -> str:
    """Return ``common.wgsl`` followed by ``<name>.wgsl``.

    WGSL has no include mechanism, so the shared structs and channel functions
    are concatenated in Python. Every file is checked for non ASCII bytes here,
    which is also where contract rule 7.1 is enforced for the shader subtree.
    """
    body = read_source_file(name)
    source = common_source() + "\n" + body
    try:
        source.encode("ascii")
    except UnicodeEncodeError as exc:
        # Also catches a non ASCII fragment contributed by a replaced
        # common_source, which is how the test injects one.
        raise ShaderSourceError(
            "assembled shader %s is not pure ASCII at character %d"
            % (name, int(exc.start))
        ) from exc
    return source


_COMMON_CACHE: Dict[str, str] = {}


def common_source() -> str:
    """Return ``common.wgsl`` text, read once."""
    cached = _COMMON_CACHE.get("common")
    if cached is not None:
        return cached
    text = read_source_file("common")
    _COMMON_CACHE["common"] = text
    return text


@dataclass
class _Draw:
    """One resolved draw command for the current item list."""

    voxel: bool
    two_sided: bool
    index_count: int
    first_index: int
    vertex_buffer: Any
    index_buffer: Any
    params_group: Any
    material_group: Any
    node: int
    cluster: int
    material_index: int


@dataclass
class RenderStats:
    draws: int = 0
    items: int = 0
    vertices: int = 0
    indices: int = 0
    materials: int = 0
    notes: List[str] = field(default_factory=list)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "draws": self.draws,
            "items": self.items,
            "vertices": self.vertices,
            "indices": self.indices,
            "materials": self.materials,
            "notes": list(self.notes),
        }


class ViewerRenderer:
    """Contract section 4 renderer."""

    def __init__(
        self,
        device: Any,
        sample_format: str = OFFSCREEN_FORMAT,
        width: int = 1280,
        height: int = 800,
        alpha_clip: float = DEFAULT_ALPHA_CLIP,
        materials: Optional[MaterialLibrary] = None,
        depth_format: str = DEPTH_FORMAT,
    ) -> None:
        self._device = device
        self._queue = device.queue
        self._sample_format = str(sample_format)
        self._depth_format = str(depth_format)
        self._width = max(1, int(width))
        self._height = max(1, int(height))
        self._alpha_clip = float(alpha_clip)
        self._srgb_target = 1 if srgb_target_is_linearizing(self._sample_format) else 0

        self._cache = GeometryCache(device)
        self._materials = materials or MaterialLibrary(device)
        self._owns_materials = materials is None

        self._items: List[RenderItem] = []
        self._draws: List[_Draw] = []
        self._material_entries: List[Any] = []
        self._fallback_group: Any = None

        self._channel = channels_module.SHADE
        self._channel_code = channels_module.channel_code(self._channel)
        self._camera = {
            "view": np.eye(4, dtype=np.float32),
            "proj": np.eye(4, dtype=np.float32),
            "eye": np.zeros(3, np.float32),
        }
        self._background_enabled = True
        self._two_sided_default = 0
        self._mip = 0
        self._color_mode = 0

        self._frame_block = pack_frame_uniform(
            self._camera["view"],
            self._camera["proj"],
            self._camera["eye"],
            self._channel_code,
            self._srgb_target,
            self._alpha_clip,
            two_sided=self._two_sided_default,
            mip=self._mip,
            color_mode=self._color_mode,
        )
        self._frame_buffer = device.create_buffer(
            label="atree-frame",
            size=FRAME_UNIFORM_SIZE,
            usage=int(wgpu.BufferUsage.UNIFORM) | int(wgpu.BufferUsage.COPY_DST),
        )
        self._queue.write_buffer(self._frame_buffer, 0, self._frame_block.tobytes())

        self._frame_layout = device.create_bind_group_layout(
            label="atree-frame-layout",
            entries=[
                {
                    "binding": 0,
                    "visibility": int(wgpu.ShaderStage.VERTEX | wgpu.ShaderStage.FRAGMENT),
                    "buffer": {
                        "type": str(wgpu.BufferBindingType.uniform),
                        "has_dynamic_offset": False,
                        "min_binding_size": FRAME_UNIFORM_SIZE,
                    },
                }
            ],
        )
        self._frame_group = device.create_bind_group(
            label="atree-frame-group",
            layout=self._frame_layout,
            entries=[{"binding": 0, "resource": self._frame_buffer}],
        )
        self._draw_layout = device.create_bind_group_layout(
            label="atree-draw-layout",
            entries=[
                {
                    "binding": 0,
                    "visibility": int(wgpu.ShaderStage.VERTEX | wgpu.ShaderStage.FRAGMENT),
                    "buffer": {
                        "type": str(wgpu.BufferBindingType.read_only_storage),
                        "has_dynamic_offset": False,
                        "min_binding_size": DRAW_PARAMS_SIZE,
                    },
                }
            ],
        )
        self._params_buffer = device.create_buffer(
            label="atree-draw-params",
            size=max(DRAW_PARAMS_SIZE, DRAW_PARAMS_SIZE * 16),
            usage=int(wgpu.BufferUsage.STORAGE) | int(wgpu.BufferUsage.COPY_DST),
        )

        self._modules: Dict[str, Any] = {}
        self._pipelines: Dict[Tuple[str, str, bool], Any] = {}
        self._build_pipelines()

        self._color_texture = None
        self._color_view = None
        self._depth_texture = None
        self._depth_view = None
        self._read_buffer = None
        self._read_stride = 0
        self._depth_cache: Dict[Tuple[int, int], Tuple[Any, Any]] = {}
        self._ensure_targets()

        self._last_frame_ms = 0.0
        self._last_submit_ms = 0.0
        self._frames = 0
        self._disposed = False
        self._stats = RenderStats()

    # -- shader / pipeline setup -------------------------------------------

    def _module(self, name: str) -> Any:
        cached = self._modules.get(name)
        if cached is not None:
            return cached
        source = read_shader(name)
        try:
            module = self._device.create_shader_module(
                label="atree-%s" % name, code=source
            )
        except Exception as exc:
            raise ShaderCompileError(
                "shader module %s" % name, sanitize(str(exc))
            ) from exc
        self._modules[name] = module
        return module

    def _vertex_layout(self) -> List[Dict[str, Any]]:
        """Eight ``float32x4`` slots, every offset 16 byte aligned.

        Delegates to ``geometry.vertex_attributes`` so the offsets cannot
        drift from ``pack_vertices``. The alignment is not cosmetic: wgpu
        rejects a three component float attribute that does not start on a
        16 byte boundary, which is why position and normal each own a full
        slot.
        """
        return [
            {
                "array_stride": 128,
                "step_mode": "vertex",
                "attributes": vertex_attributes(),
            }
        ]

    def _pipeline(self, shader: str, fmt: str, two_sided: bool) -> Any:
        key = (shader, fmt, two_sided)
        cached = self._pipelines.get(key)
        if cached is not None:
            return cached
        module = self._module(shader)
        if shader == "background":
            layout_entries = [self._frame_layout]
        else:
            layout_entries = [
                self._frame_layout,
                self._draw_layout,
                self._materials.bind_group_layout,
            ]
        try:
            layout = self._device.create_pipeline_layout(
                label="atree-layout-%s-%s" % (shader, fmt),
                bind_group_layouts=layout_entries,
            )
            depth_compare = (
                wgpu.CompareFunction.always
                if shader == "background"
                else wgpu.CompareFunction.less
            )
            pipeline = self._device.create_render_pipeline(
                label="atree-pipeline-%s-%s" % (shader, fmt),
                layout=layout,
                vertex={
                    "module": module,
                    "entry_point": "vs_main",
                    # The background triangle reads only vertex_index, so it is
                    # the one pass with no vertex buffer at all.
                    "buffers": [] if shader == "background" else self._vertex_layout(),
                },
                fragment={
                    "module": module,
                    "entry_point": "fs_main",
                    "targets": [{"format": fmt}],
                },
                primitive={
                    "topology": wgpu.PrimitiveTopology.triangle_list,
                    "front_face": wgpu.FrontFace.ccw,
                    "cull_mode": (
                        wgpu.CullMode.none
                        if (two_sided or shader == "background")
                        else wgpu.CullMode.back
                    ),
                },
                # No stencil state: depth24plus has no stencil plane and wgpu
                # rejects a stencil load op for a format without one.
                depth_stencil={
                    "format": self._depth_format,
                    "depth_write_enabled": shader != "background",
                    "depth_compare": depth_compare,
                },
                multisample={
                    "count": 1,
                    "mask": 0xFFFFFFFF,
                    "alpha_to_coverage_enabled": False,
                },
            )
        except Exception as exc:
            raise ShaderCompileError(
                "pipeline %s/%s" % (shader, fmt), sanitize(str(exc))
            ) from exc
        self._pipelines[key] = pipeline
        return pipeline

    def _build_pipelines(self) -> None:
        fmt = self._sample_format
        self._pipelines[("background", fmt, False)] = self._pipeline("background", fmt, False)
        for name in ("mesh", "voxel"):
            for two_sided in (False, True):
                self._pipeline(name, fmt, two_sided)

    def set_target_format(self, sample_format: str) -> None:
        """Switch the color target format, rebuilding pipelines if needed.

        Use this when a canvas reports a surface format other than the default,
        for example ``bgra8unorm-srgb`` on a screen. The srgb flag is derived
        from the name so display authored colors stay correct either way.
        """
        fmt = str(sample_format)
        if fmt == self._sample_format:
            return
        self._sample_format = fmt
        self._srgb_target = 1 if srgb_target_is_linearizing(fmt) else 0
        self._frame_block = pack_frame_uniform(
            self._camera["view"],
            self._camera["proj"],
            self._camera["eye"],
            self._channel_code,
            self._srgb_target,
            self._alpha_clip,
            two_sided=self._two_sided_default,
            mip=self._mip,
            color_mode=self._color_mode,
        )
        self._queue.write_buffer(self._frame_buffer, 0, self._frame_block.tobytes())
        self._build_pipelines()
        self._ensure_targets()

    # -- targets ------------------------------------------------------------

    def _ensure_targets(self) -> None:
        width, height = self._width, self._height
        if self._color_texture is not None and getattr(self, "_target_size", None) == (width, height):
            return
        for texture in (self._color_texture, self._depth_texture):
            if texture is not None:
                try:
                    texture._release()
                except Exception:
                    pass
        for stale in self._depth_cache.values():
            try:
                stale[0]._release()
            except Exception:
                pass
        self._depth_cache.clear()
        self._color_texture = self._device.create_texture(
            label="atree-color",
            size=(width, height, 1),
            format=self._sample_format,
            usage=int(wgpu.TextureUsage.RENDER_ATTACHMENT)
            | int(wgpu.TextureUsage.COPY_SRC),
        )
        self._color_view = self._color_texture.create_view(label="atree-color-view")
        self._depth_texture = self._device.create_texture(
            label="atree-depth",
            size=(width, height, 1),
            format=self._depth_format,
            usage=int(wgpu.TextureUsage.RENDER_ATTACHMENT),
        )
        self._depth_view = self._depth_texture.create_view(label="atree-depth-view")
        self._target_size = (width, height)
        self._read_stride = ((width * 4 + 255) // 256) * 256
        if self._read_buffer is not None:
            try:
                self._read_buffer.destroy()
            except Exception:
                pass
        self._read_buffer = self._device.create_buffer(
            label="atree-readback",
            size=self._read_stride * height,
            usage=int(wgpu.BufferUsage.COPY_DST) | int(wgpu.BufferUsage.MAP_READ),
        )

    @property
    def width(self) -> int:
        return self._width

    @property
    def height(self) -> int:
        return self._height

    @property
    def sample_format(self) -> str:
        return self._sample_format

    @property
    def geometry_cache(self) -> GeometryCache:
        return self._cache

    @property
    def material_library(self) -> MaterialLibrary:
        return self._materials

    # -- contract setters ---------------------------------------------------

    def set_camera(self, view: np.ndarray, proj: np.ndarray, eye: np.ndarray) -> None:
        """Upload view, projection and eye position.

        All three use the column vector convention: ``clip = proj @ view @
        world`` and ``world = model @ local``. The matrices are transposed on
        the way to the GPU because WGSL reads a mat4x4 column first.
        """
        self._camera = {
            "view": np.ascontiguousarray(view, np.float32).reshape(4, 4),
            "proj": np.ascontiguousarray(proj, np.float32).reshape(4, 4),
            "eye": np.asarray(eye, np.float32).reshape(-1)[:3],
        }
        self._write_frame()

    def set_channel(self, name: str) -> None:
        """Select a visualization channel by public name."""
        self._channel_code = channels_module.channel_code(name)
        self._channel = name
        self._write_frame()

    @property
    def channel(self) -> str:
        return self._channel

    def set_alpha_clip(self, value: float) -> None:
        """Global fallback alpha clip; materials may override it."""
        self._alpha_clip = float(value)
        self._write_frame()

    def set_background_enabled(self, enabled: bool) -> None:
        """Turn the gradient pass off. Discarded fragments then keep the clear
        value, which is how the alpha clip test counts clipped pixels."""
        self._background_enabled = bool(enabled)
        self._clear_color = NO_BACKGROUND_CLEAR if not enabled else (0.0, 0.0, 0.0, 1.0)

    def set_two_sided(self, enabled: bool) -> None:
        """Global default for materials that do not declare two sided."""
        self._two_sided_default = 1 if enabled else 0
        self._write_frame()

    def set_mip(self, level: int) -> None:
        """Explicit texture mip level used when sampling maps."""
        self._mip = max(0, int(level))
        self._write_frame()

    def _write_frame(self) -> None:
        if self._disposed:
            return
        self._frame_block = pack_frame_uniform(
            self._camera["view"],
            self._camera["proj"],
            self._camera["eye"],
            self._channel_code,
            self._srgb_target,
            self._alpha_clip,
            two_sided=self._two_sided_default,
            mip=self._mip,
            color_mode=self._color_mode,
        )
        self._queue.write_buffer(self._frame_buffer, 0, self._frame_block.tobytes())

    def set_vertex_color_mode(self, mode: str) -> None:
        """Vertex color sub mode, ``"raw"`` or ``"semantic"``.

        ``raw`` shows the stored RGBA as is. ``semantic`` treats ``a`` as the NDF
        anisotropy the voxel builder writes and draws it in its own lane, so the
        two values are not confused. Anything else raises ``ValueError``.
        """
        name = str(mode).strip().lower()
        if name not in ("raw", "semantic"):
            raise ValueError("vertex color mode must be raw or semantic")
        self._color_mode = 0 if name == "raw" else 1
        self._write_frame()

    def vertex_color_mode(self) -> str:
        return "raw" if self._color_mode == 0 else "semantic"

    def set_materials(self, table: Any, roots: Optional[List[str]] = None) -> None:
        """Upload material parameters and maps, then rebuild the draw list."""
        self._material_entries = list(self._materials.sync(table, roots))
        self._fallback_group = None
        if self._material_entries:
            self._fallback_group = self._material_entries[0].bind_group
        self._rebuild_draws()

    def set_items(self, items: List[RenderItem]) -> None:
        """Replace the visible representation list."""
        self._items = list(items)
        self._rebuild_draws()

    # -- draw list ----------------------------------------------------------

    def _material_for(self, index: int) -> Tuple[Any, Any, bool]:
        """Return ``(bind_group, packed_record, two_sided)`` for a material id."""
        if index >= 0 and index < len(self._material_entries):
            entry = self._material_entries[index]
            return entry.bind_group, entry.packed, entry.two_sided
        if self._material_entries:
            entry = self._material_entries[0]
            return entry.bind_group, entry.packed, entry.two_sided
        return None, None, False

    def _rebuild_draws(self) -> None:
        """Pack DrawParams for every (item, material range) and bind them.

        Runs when the selection or the material table changes, never per frame.
        Three ordered passes: collect records, ensure the shared storage buffer
        is large enough, then create one bind group per record. The order is not
        cosmetic: a bind group whose slice runs past the end of its buffer is a
        validation error at draw time, so capacity must be settled first.
        """
        pending: List[Tuple[Any, Any, bool, int, int, int]] = []
        records: List[np.ndarray] = []
        total_vertices = 0
        total_indices = 0
        notes: List[str] = []
        for item in self._items:
            geo = getattr(item, "geo", None)
            if geo is None or not geo.index_count:
                continue
            total_vertices += geo.vertex_count
            total_indices += geo.index_count
            notes.extend(geo.notes)
            for element_range in geo.ranges:
                group, packed, two_sided = self._material_for(element_range.material_index)
                if group is None:
                    # No material table yet. The pipeline layout requires a bound
                    # group 2, so the item is skipped rather than drawn with a
                    # half built bind set. set_materials() will pick it up.
                    continue
                color = (1.0, 1.0, 1.0, 1.0)
                if packed is not None and packed.size >= 4:
                    color = (
                        float(packed[0]),
                        float(packed[1]),
                        float(packed[2]),
                        float(packed[3]),
                    )
                records.append(
                    pack_draw_params(
                        geo.transform,
                        color=color,
                        lod_error=geo.lod_error,
                        space=geo.space,
                        two_sided=1 if two_sided else 0,
                        material_index=element_range.material_index,
                        has_tangent=1 if geo.has_tangent else 0,
                        has_color=1 if geo.has_color else 0,
                        vertex_count=geo.vertex_count,
                        index_count=geo.index_count,
                        node=int(getattr(item, "node", -1)),
                        cluster=int(getattr(item, "cluster", geo.cluster)),
                    )
                )
                pending.append(
                    (
                        geo,
                        group,
                        bool(two_sided),
                        int(element_range.count),
                        int(element_range.first_element),
                        int(element_range.material_index),
                        int(getattr(item, "node", -1)),
                        int(getattr(item, "cluster", geo.cluster)),
                    )
                )

        self._release_draw_groups()
        if records:
            needed = DRAW_PARAMS_SIZE * len(records)
            if needed > self._params_buffer.size:
                try:
                    self._params_buffer.destroy()
                except Exception:
                    pass
                self._params_buffer = self._device.create_buffer(
                    label="atree-draw-params",
                    size=needed,
                    usage=int(wgpu.BufferUsage.STORAGE)
                    | int(wgpu.BufferUsage.COPY_DST),
                )
            packed_block = np.ascontiguousarray(np.concatenate(records), np.float32)
            self._queue.write_buffer(self._params_buffer, 0, packed_block.tobytes())

        draws: List[_Draw] = []
        for position, entry in enumerate(pending):
            (
                geo,
                material_group,
                two_sided,
                index_count,
                first_index,
                material_index,
                node,
                cluster,
            ) = entry
            draws.append(
                _Draw(
                    voxel=geo.is_voxel,
                    two_sided=two_sided,
                    index_count=index_count,
                    first_index=first_index,
                    vertex_buffer=geo.vertex_buffer,
                    index_buffer=geo.index_buffer,
                    params_group=self._params_bind_group(position * DRAW_PARAMS_SIZE),
                    material_group=material_group,
                    node=node,
                    cluster=cluster,
                    material_index=material_index,
                )
            )
        self._draws = draws
        self._stats = RenderStats(
            draws=len(draws),
            items=len(self._items),
            vertices=total_vertices,
            indices=total_indices,
            materials=len(self._material_entries),
            notes=notes,
        )

    def _release_draw_groups(self) -> None:
        """Drop bind groups that reference the previous params buffer."""
        for draw in self._draws:
            try:
                draw.params_group._release()
            except Exception:
                pass
        self._draws = []

    def _params_bind_group(self, offset: int) -> Any:
        return self._device.create_bind_group(
            label="atree-draw-group-%d" % offset,
            layout=self._draw_layout,
            entries=[
                {
                    "binding": 0,
                    "resource": {
                        "buffer": self._params_buffer,
                        "offset": int(offset),
                        "size": DRAW_PARAMS_SIZE,
                    },
                }
            ],
        )

    # -- rendering ----------------------------------------------------------

    def render(self) -> float:
        """Draw into the internal target and return CPU milliseconds."""
        return self._render(self._color_view, self._width, self._height)

    def render_to_view(self, view: Any, width: int, height: int, format: str = "") -> float:
        """Draw directly into an external texture view (a canvas backbuffer)."""
        if format:
            self.set_target_format(format)
        return self._render(view, int(width), int(height))

    def render_to_canvas(self, canvas: Any) -> float:
        """Draw into a rendercanvas wgpu backbuffer.

        Call this from the canvas draw handler; rendercanvas presents the
        texture itself once the handler returns, which is what keeps the last
        frame on screen while the camera is idle.
        """
        context = canvas.get_wgpu_context()
        config = context.get_configuration()
        if config is None:
            raise RuntimeError(
                "canvas wgpu context must be configured before render_to_canvas"
            )
        texture = context.get_current_texture()
        width, height = texture.width, texture.height
        fmt = str(texture.format)
        if fmt != self._sample_format:
            self.set_target_format(fmt)
        return self._render(texture.create_view(), width, height)

    def _render(self, view: Any, width: int, height: int) -> float:
        if self._disposed:
            raise RuntimeError("ViewerRenderer was disposed")
        started = time.perf_counter()
        encoder = self._device.create_command_encoder(label="atree-frame")
        # The load op is always clear. Skipping render() entirely is what keeps
        # the previous frame visible; clearing inside render() is what stops
        # geometry from accumulating across redraws of the same target.
        clear = getattr(self, "_clear_color", (0.0, 0.0, 0.0, 1.0))
        render_pass = encoder.begin_render_pass(
            color_attachments=[
                {
                    "view": view,
                    "resolve_target": None,
                    "load_op": wgpu.LoadOp.clear,
                    "store_op": wgpu.StoreOp.store,
                    "clear_value": clear,
                }
            ],
            depth_stencil_attachment={
                "view": self._depth_view_for(width, height),
                "depth_load_op": wgpu.LoadOp.clear,
                "depth_store_op": wgpu.StoreOp.store,
                "depth_clear_value": 1.0,
            },
        )
        if self._background_enabled:
            render_pass.set_pipeline(self._pipelines[("background", self._sample_format, False)])
            render_pass.set_bind_group(0, self._frame_group)
            render_pass.draw(3, 1)
        for draw in self._draws:
            shader = "voxel" if draw.voxel else "mesh"
            try:
                pipeline = self._pipeline(shader, self._sample_format, draw.two_sided)
            except ShaderCompileError:
                if not draw.voxel:
                    raise
                continue
            render_pass.set_pipeline(pipeline)
            render_pass.set_bind_group(0, self._frame_group)
            render_pass.set_bind_group(1, draw.params_group)
            render_pass.set_bind_group(2, draw.material_group)
            if draw.vertex_buffer is None or draw.index_buffer is None:
                continue
            render_pass.set_vertex_buffer(0, draw.vertex_buffer)
            render_pass.set_index_buffer(draw.index_buffer, "uint32", 0)
            render_pass.draw_indexed(
                draw.index_count,
                instance_count=1,
                first_index=draw.first_index,
                base_vertex=0,
            )
        render_pass.end()
        submitted = time.perf_counter()
        self._queue.submit([encoder.finish()])
        submit_done = time.perf_counter()
        self._last_submit_ms = (submit_done - submitted) * 1000.0
        self._last_frame_ms = (submit_done - started) * 1000.0
        self._frames += 1
        return self._last_frame_ms

    def _depth_view_for(self, width: int, height: int) -> Any:
        """Return a depth view matching the active color attachment size.

        wgpu requires the depth and color attachments of one render pass to have
        the same dimensions, so drawing into a canvas backbuffer whose size the
        caller did not push through ``resize()`` still needs its own depth
        texture. Small LRU so a live window resize cannot leak one per frame.
        """
        if (width, height) == (self._width, self._height) and self._depth_view is not None:
            return self._depth_view
        key = (int(width), int(height))
        cached = self._depth_cache.get(key)
        if cached is not None:
            return cached[1]
        texture = self._device.create_texture(
            label="atree-depth-%dx%d" % key,
            size=(key[0], key[1], 1),
            format=self._depth_format,
            usage=int(wgpu.TextureUsage.RENDER_ATTACHMENT),
        )
        view = texture.create_view(label="atree-depth-view-%dx%d" % key)
        self._depth_cache[key] = (texture, view)
        while len(self._depth_cache) > 4:
            for stale_key in list(self._depth_cache.keys()):
                if stale_key == key or stale_key == (self._width, self._height):
                    continue
                stale = self._depth_cache.pop(stale_key)
                try:
                    stale[0]._release()
                except Exception:
                    pass
                break
            else:
                break
        return view

    def last_frame_ms(self) -> float:
        return float(self._last_frame_ms)

    def last_submit_ms(self) -> float:
        return float(self._last_submit_ms)

    @property
    def frame_count(self) -> int:
        return self._frames

    def resize(self, width: int, height: int) -> None:
        """Resize the internal color, depth and readback targets."""
        width = max(1, int(width))
        height = max(1, int(height))
        if (width, height) == (self._width, self._height):
            return
        self._width = width
        self._height = height
        self._target_size = None
        self._ensure_targets()

    # -- readback -----------------------------------------------------------

    def read_pixels(self) -> np.ndarray:
        """Copy the internal color target back as a contiguous ``(H, W, 4)`` uint8.

        ``bytes_per_row`` must be a multiple of 256, so the download buffer is
        padded and the padding is sliced off after mapping. Only the internal
        target is readable: a canvas backbuffer is presented by rendercanvas and
        reading it every frame would stall the swapchain. Call ``render()`` (or
        ``offscreen.render_to_array``) first.
        """
        if self._color_texture is None:
            raise RuntimeError("renderer has no color target, call render() first")
        width, height = self._width, self._height
        stride = ((width * 4 + 255) // 256) * 256
        buffer = self._device.create_buffer(
            label="atree-readback-temp",
            size=stride * height,
            usage=int(wgpu.BufferUsage.COPY_DST) | int(wgpu.BufferUsage.MAP_READ),
        )
        encoder = self._device.create_command_encoder(label="atree-readback")
        encoder.copy_texture_to_buffer(
            {
                "texture": self._color_texture,
                "mip_level": 0,
                "origin": (0, 0, 0),
            },
            {
                "buffer": buffer,
                "offset": 0,
                "bytes_per_row": stride,
                "rows_per_image": height,
            },
            (width, height, 1),
        )
        self._queue.submit([encoder.finish()])
        try:
            buffer.map_sync(wgpu.MapMode.READ)
            raw = buffer.read_mapped()
            array = np.frombuffer(raw, np.uint8).reshape(height, stride // 4, 4)
            return np.ascontiguousarray(array[:, :width, :])
        finally:
            try:
                buffer.unmap()
            except Exception:
                pass
            buffer.destroy()

    # -- diagnostics / teardown --------------------------------------------

    def stats(self) -> Dict[str, Any]:
        data = self._stats.as_dict()
        data.update(
            {
                "frames": self._frames,
                "last_frame_ms": round(self._last_frame_ms, 3),
                "last_submit_ms": round(self._last_submit_ms, 3),
                "channel": self._channel,
                "channel_code": self._channel_code,
                "vertex_color_mode": self.vertex_color_mode(),
                "sample_format": self._sample_format,
                "srgb_target": bool(self._srgb_target),
                "alpha_clip": self._alpha_clip,
                "size": [self._width, self._height],
                "geometry": self._cache.stats(),
                "materials": self._materials.stats(),
                "material_notes": self._materials.notes,
            }
        )
        return data

    def dispose(self) -> None:
        """Release every GPU object owned by the renderer. Idempotent."""
        if self._disposed:
            return
        self._disposed = True
        self._draws = []
        self._items = []
        self._cache.clear()
        if self._owns_materials:
            self._materials.dispose()
        for texture in (self._color_texture, self._depth_texture):
            if texture is not None:
                try:
                    texture._release()
                except Exception:
                    pass
        self._color_texture = None
        self._color_view = None
        self._depth_texture = None
        self._depth_view = None
        for buffer in (self._read_buffer, self._frame_buffer, self._params_buffer):
            if buffer is not None:
                try:
                    buffer.destroy()
                except Exception:
                    pass
        self._read_buffer = None
        for pipeline in self._pipelines.values():
            try:
                pipeline._release()
            except Exception:
                pass
        self._pipelines.clear()
        for module in self._modules.values():
            try:
                module._release()
            except Exception:
                pass
        self._modules.clear()
        for resource in (self._frame_group, self._frame_layout, self._draw_layout):
            if resource is not None:
                try:
                    resource._release()
                except Exception:
                    pass
