"""Compute voxel backend: the screen cell rasterizer behind ``set_voxel_backend``.

Contract 9.2 asks for a GPU per pixel voxel raster with one screen cell per
pixel, a cell buffer that is only rebuilt on resize, basic cluster level culling
and an indirect draw. This module owns all four, and it is the whole of the
"compute" backend: ``render/voxel.py`` keeps producing the box mesh for the
hardware path and nothing in the hardware path changes when this one is selected.

Structure of one frame, with the resolve drawn inside the render pass the
renderer already begins so voxels share the mesh depth buffer:

1. ``encoder.clear_buffer`` on the depth cells. Zero is the empty sentinel because
   a cell stores ``0xFFFFFFFF - bitcast(depth)``: nearer means larger, so an
   atomicMax wins and a freshly zeroed buffer loses to everything. That is what
   lets the per frame reset be a clear instead of an upload.
2. one compute dispatch per visible (cluster, material range), each reusing the
   ``DrawParams`` bind group and the material bind group the hardware path already
   built for the same range. That reuse is the consistency guarantee: identical
   transform, identical material, identical channel dispatch source.
3. a one thread compute pass that publishes the indirect draw arguments from the
   coverage counters, so an empty voxel pass draws zero instances without the CPU
   ever reading the GPU back.
4. ``draw_indirect`` of one fullscreen triangle that turns the cells back into
   colour plus real ``[0, 1]`` depth.

Cluster level culling is the CPU frustum test in :func:`frustum_planes` and
:func:`aabb_in_frustum`, run against the cluster bounds the geometry cache already
carries. It is view culling only: contract section 4 forbids culling by
``lod_error``, and whatever level the user picked is always drawn.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence

import numpy as np

from .voxel import INDICES_PER_VOXEL  # noqa: F401  (single source, see below)

# ``INDICES_PER_VOXEL`` is re-exported from ``render/voxel.py``, where it is derived
# from the box template. It used to be restated here as a literal 36, so editing the
# box mesh could leave this backend counting a different element size than the
# hardware path produces. A material range is expressed in indices, and
# :meth:`VoxelComputeRaster.job_for` divides by that count to find the voxels in it.

#: Workgroup size of the raster dispatch, matching ``@workgroup_size`` in
#: ``shaders/voxel_compute.wgsl``.
WORKGROUP_SIZE = 64
#: Bytes of the coverage counter block: voxels, cells, draws, pad.
COUNTER_BYTES = 16
#: Bytes of the indirect argument block consumed by ``draw_indirect``.
ARG_BYTES = 16


# ---------------------------------------------------------------------------
# Frustum culling, pure numpy so it is testable without a device
# ---------------------------------------------------------------------------


def frustum_planes(view: np.ndarray, proj: np.ndarray) -> np.ndarray:
    """Return the six inward facing ``(a, b, c, d)`` planes of ``proj @ view``.

    Column vector convention, so ``clip = M @ v`` and clip component ``i`` is row
    ``i`` of ``M`` dotted with ``v``. The six planes are ``row3 +/- rowi`` and a
    point is inside when ``dot(plane, (p, 1)) >= 0`` for all of them.
    """
    matrix = (
        np.asarray(proj, np.float64).reshape(4, 4)
        @ np.asarray(view, np.float64).reshape(4, 4)
    )
    planes = np.empty((6, 4), np.float64)
    planes[0] = matrix[3] + matrix[0]
    planes[1] = matrix[3] - matrix[0]
    planes[2] = matrix[3] + matrix[1]
    planes[3] = matrix[3] - matrix[1]
    planes[4] = matrix[3] + matrix[2]
    planes[5] = matrix[3] - matrix[2]
    norms = np.linalg.norm(planes[:, :3], axis=1)
    good = norms > 1.0e-12
    planes[good] = planes[good] / norms[good][:, None]
    return planes.astype(np.float32)


def aabb_in_frustum(bounds: Sequence[float], transform: Sequence[float],
                    planes: np.ndarray) -> bool:
    """True when the transformed ``(2, 3)`` bounds overlap all six planes.

    Tests the eight corners rather than a sphere: a tree branch cluster is long and
    thin, and a bounding sphere test would keep far too much of the scene alive.
    """
    array = np.asarray(bounds, np.float32).reshape(2, 3)
    lo, hi = array[0], array[1]
    matrix = np.asarray(transform, np.float32).reshape(4, 4)
    xs = np.array([lo[0], hi[0]], np.float32)
    ys = np.array([lo[1], hi[1]], np.float32)
    zs = np.array([lo[2], hi[2]], np.float32)
    corners = np.stack(np.meshgrid(xs, ys, zs, indexing="ij"), axis=-1).reshape(8, 3)
    hom = np.concatenate([corners, np.ones((8, 1), np.float32)], axis=1)
    world = (hom @ matrix.T)[:, :3]
    plane = np.asarray(planes, np.float32).reshape(6, 4)
    signed = world @ plane[:, :3].T + plane[:, 3]
    return bool(np.all(np.max(signed, axis=0) >= 0.0))


@dataclass
class VoxelJob:
    """One raster dispatch for one material range of one cluster."""

    record_group: Any
    params_group: Any
    material_group: Any
    workgroups: int
    voxels: int
    node: int = -1
    cluster: int = -1


class VoxelComputeRaster:
    """Owns the cell buffers, the three pipelines and the indirect arguments."""

    def __init__(
        self,
        device: Any,
        *,
        frame_layout: Any,
        draw_layout: Any,
        material_layout: Any,
        color_format: str,
        depth_format: str,
        width: int = 1,
        height: int = 1,
    ) -> None:
        self._device = device
        self._queue = device.queue
        self._frame_layout = frame_layout
        self._draw_layout = draw_layout
        self._material_layout = material_layout
        self._color_format = str(color_format)
        self._depth_format = str(depth_format)
        self._width = max(1, int(width))
        self._height = max(1, int(height))
        self._allocations = 0
        self._skips: List[str] = []
        self._last: Dict[str, int] = {}
        self._disposed = False
        self._job_cache: Dict[int, VoxelJob] = {}
        self._counts: Dict[str, int] = {}
        self._layouts: Dict[str, Any] = {}
        self._groups: Dict[str, Any] = {}
        self._buffers: Dict[str, Any] = {}
        self._ensure_layouts()
        self._allocate_cells()
        self._build_pipelines()

    # -- layouts ------------------------------------------------------------

    def _ensure_layouts(self) -> None:
        """Create every bind group layout once.

        The layouts carry no sizes, only types and stages, so a resize rebinds the
        buffers without touching them and the pipelines stay valid.
        """
        storage = str(_buffer_type("STORAGE"))
        read_only = str(_buffer_type("READ_ONLY_STORAGE"))
        uniform = str(_buffer_type("UNIFORM"))
        compute = int(_stage("COMPUTE"))
        fragment = int(_stage("FRAGMENT"))
        make = self._device.create_bind_group_layout
        # group 4 of the raster pass: the cells this dispatch writes.
        self._layouts["cells"] = make(
            label="atree-voxel-cells-layout",
            entries=[
                {"binding": 0, "visibility": compute,
                 "buffer": {"type": storage, "has_dynamic_offset": False}},
                {"binding": 1, "visibility": compute,
                 "buffer": {"type": storage, "has_dynamic_offset": False}},
                {"binding": 2, "visibility": compute,
                 "buffer": {"type": storage, "has_dynamic_offset": False}},
            ],
        )
        # group 3 of the raster pass: the voxel records of one material range.
        self._layouts["records"] = make(
            label="atree-voxel-records-layout",
            entries=[
                {"binding": 0, "visibility": compute,
                 "buffer": {"type": read_only, "has_dynamic_offset": False}},
            ],
        )
        # group 5 of the raster pass: viewport size.
        self._layouts["screen"] = make(
            label="atree-voxel-screen-layout",
            entries=[
                {"binding": 0, "visibility": compute,
                 "buffer": {"type": uniform, "has_dynamic_offset": False}},
            ],
        )
        # group 0 of the resolve: size plus the two cell arrays, read only.
        self._layouts["resolve"] = make(
            label="atree-voxel-resolve-layout",
            entries=[
                {"binding": 0, "visibility": fragment,
                 "buffer": {"type": uniform, "has_dynamic_offset": False}},
                {"binding": 1, "visibility": fragment,
                 "buffer": {"type": read_only, "has_dynamic_offset": False}},
                {"binding": 2, "visibility": fragment,
                 "buffer": {"type": read_only, "has_dynamic_offset": False}},
            ],
        )
        # group 0 of the finalize pass: counters in, indirect arguments out. Kept
        # separate from the resolve because wgpu-native refuses a render pass that
        # binds the same buffer as storage that it also reads for draw_indirect.
        self._layouts["finalize"] = make(
            label="atree-voxel-finalize-layout",
            entries=[
                {"binding": 3, "visibility": compute,
                 "buffer": {"type": read_only, "has_dynamic_offset": False}},
                {"binding": 4, "visibility": compute,
                 "buffer": {"type": storage, "has_dynamic_offset": False}},
            ],
        )

    # -- buffers ------------------------------------------------------------

    def _allocate_cells(self) -> None:
        """Create the cell, counter, argument and screen buffers for this size.

        Called from ``__init__`` and ``resize`` only. Contract 9.2 forbids
        rebuilding the cell buffer per frame, so the per frame reset goes through
        ``begin_frame`` and ``encoder.clear_buffer`` instead.
        """
        pixels = self._width * self._height
        # A u32 per pixel, padded so a future copy_texture style readback of the
        # same block would not need a second buffer.
        stride = ((pixels * 4) + 255) // 256 * 256
        usage = wgpu_usage("STORAGE", "COPY_DST", "COPY_SRC")
        for name in ("cells", "colors", "counters", "args", "screen"):
            old = self._buffers.get(name)
            if old is not None:
                try:
                    old.destroy()
                except Exception:
                    pass
        # Two separate buffers rather than two views of one block: the depth cells
        # are an array<atomic<u32>> in the raster module and the colour cells are a
        # plain array<u32>, and wgpu rejects atomic and non atomic views of the same
        # memory inside one usage scope.
        cells = self._device.create_buffer(
            label="atree-voxel-cells-%dx%d" % (self._width, self._height),
            size=stride,
            usage=usage,
        )
        colors = self._device.create_buffer(
            label="atree-voxel-colors-%dx%d" % (self._width, self._height),
            size=stride,
            usage=usage,
        )
        counters = self._device.create_buffer(
            label="atree-voxel-counters", size=COUNTER_BYTES, usage=usage,
        )
        args = self._device.create_buffer(
            label="atree-voxel-args", size=ARG_BYTES,
            usage=wgpu_usage("INDIRECT", "STORAGE", "COPY_DST", "COPY_SRC"),
        )
        screen = self._device.create_buffer(
            label="atree-voxel-screen", size=32,
            usage=wgpu_usage("UNIFORM", "COPY_DST"),
        )
        self._queue.write_buffer(
            screen, 0,
            np.array(
                [self._width, self._height, 1.0 / self._width, 1.0 / self._height,
                 0.0, 0.0, 0.0, 0.0], np.float32,
            ).tobytes(),
        )
        self._buffers = {
            "cells": cells, "colors": colors, "counters": counters,
            "args": args, "screen": screen,
        }
        self._cell_stride = stride
        self._allocations += 1
        self._rebind()

    def _rebind(self) -> None:
        """Recreate the bind groups that point at the current cell buffers."""
        cells = self._buffers["cells"]
        colors = self._buffers["colors"]
        counters = self._buffers["counters"]
        args = self._buffers["args"]
        screen = self._buffers["screen"]
        stride = self._cell_stride
        for name in ("cells", "resolve", "finalize", "screen"):
            group = self._groups.pop(name, None)
            if group is not None:
                try:
                    group._release()
                except Exception:
                    pass
        self._groups["cells"] = self._device.create_bind_group(
            label="atree-voxel-cells-group",
            layout=self._layouts["cells"],
            entries=[
                {"binding": 0, "resource": {"buffer": cells, "offset": 0, "size": stride}},
                {"binding": 1, "resource": {"buffer": colors, "offset": 0, "size": stride}},
                {"binding": 2, "resource": {"buffer": counters, "offset": 0, "size": COUNTER_BYTES}},
            ],
        )
        self._groups["screen"] = self._device.create_bind_group(
            label="atree-voxel-screen-group",
            layout=self._layouts["screen"],
            entries=[{"binding": 0, "resource": screen}],
        )
        self._groups["resolve"] = self._device.create_bind_group(
            label="atree-voxel-resolve-group",
            layout=self._layouts["resolve"],
            entries=[
                {"binding": 0, "resource": screen},
                {"binding": 1, "resource": {"buffer": cells, "offset": 0, "size": stride}},
                {"binding": 2, "resource": {"buffer": colors, "offset": 0, "size": stride}},
            ],
        )
        self._groups["finalize"] = self._device.create_bind_group(
            label="atree-voxel-finalize-group",
            layout=self._layouts["finalize"],
            entries=[
                {"binding": 3, "resource": {"buffer": counters, "offset": 0, "size": COUNTER_BYTES}},
                {"binding": 4, "resource": {"buffer": args, "offset": 0, "size": ARG_BYTES}},
            ],
        )
        # A resize invalidates every record slice: the record bind groups do not
        # reference the cells, but their job cache keys are draw objects that may
        # be rebuilt anyway, so only the counters are dropped here.
        self._last = {}

    # -- pipelines ----------------------------------------------------------

    def _build_pipelines(self) -> None:
        from atreeviewer.render.renderer import read_shader, read_source_file

        raster_source = read_shader("voxel_compute")
        resolve_source = read_source_file("voxel_resolve")
        try:
            resolve_source.encode("ascii")
        except UnicodeEncodeError as exc:
            raise ValueError(
                "voxel_resolve.wgsl is not pure ASCII at character %d" % int(exc.start)
            ) from None
        self._raster_module = self._device.create_shader_module(
            label="atree-voxel-compute", code=raster_source,
        )
        self._resolve_module = self._device.create_shader_module(
            label="atree-voxel-resolve", code=resolve_source,
        )
        self._raster_pipeline = self._device.create_compute_pipeline(
            label="atree-voxel-raster",
            layout=self._device.create_pipeline_layout(
                label="atree-voxel-raster-layout",
                bind_group_layouts=[
                    self._frame_layout,
                    self._draw_layout,
                    self._material_layout,
                    self._layouts["records"],
                    self._layouts["cells"],
                    self._layouts["screen"],
                ],
            ),
            compute={"module": self._raster_module, "entry_point": "cs_raster"},
        )
        self._finalize_pipeline = self._device.create_compute_pipeline(
            label="atree-voxel-finalize",
            layout=self._device.create_pipeline_layout(
                label="atree-voxel-finalize-pipeline",
                bind_group_layouts=[self._layouts["finalize"]],
            ),
            compute={"module": self._resolve_module, "entry_point": "cs_finalize"},
        )
        self._resolve_pipeline = self._device.create_render_pipeline(
            label="atree-voxel-resolve",
            layout=self._device.create_pipeline_layout(
                label="atree-voxel-resolve-pipeline",
                bind_group_layouts=[self._layouts["resolve"]],
            ),
            vertex={"module": self._resolve_module, "entry_point": "vs_resolve",
                    "buffers": []},
            fragment={"module": self._resolve_module, "entry_point": "fs_resolve",
                      "targets": [{"format": self._color_format}]},
            primitive={
                "topology": _enum("PrimitiveTopology", "triangle_list"),
                "front_face": _enum("FrontFace", "ccw"),
                "cull_mode": _enum("CullMode", "none"),
            },
            depth_stencil={
                "format": self._depth_format,
                "depth_write_enabled": True,
                "depth_compare": _enum("CompareFunction", "less"),
            },
            multisample={"count": 1, "mask": 0xFFFFFFFF,
                         "alpha_to_coverage_enabled": False},
        )

    # -- size ---------------------------------------------------------------

    def resize(self, width: int, height: int) -> None:
        """Rebuild the cell buffers. The only place they are reallocated."""
        width = max(1, int(width))
        height = max(1, int(height))
        if (width, height) == (self._width, self._height):
            return
        self._width = width
        self._height = height
        self._allocate_cells()

    @property
    def width(self) -> int:
        return self._width

    @property
    def height(self) -> int:
        return self._height

    @property
    def allocations(self) -> int:
        """How often the cell buffer was allocated: once per distinct size."""
        return self._allocations

    # -- jobs ---------------------------------------------------------------

    def job_for(self, draw: Any) -> Optional[VoxelJob]:
        """Build and cache the raster job that mirrors one hardware path ``_Draw``.

        ``draw`` carries the params and material bind groups the hardware path built for
        the same range, so the compute pass shades with the identical ``DrawParams``
        and ``Material`` records. The job is stored on the draw itself, not in a dict
        keyed by ``id(draw)``: the renderer releases those bind groups whenever the
        item list changes, and a cache that outlives them would hand a destroyed
        group back to the next frame. ``None`` means this range cannot be rasterized,
        which the renderer reports instead of silently drawing something else.
        """
        cached = getattr(draw, "voxel_job", None)
        if cached is not None:
            return cached
        buffer = getattr(draw, "voxel_buffer", None)
        if buffer is None or bool(getattr(buffer, "destroyed", False)):
            # A destroyed record buffer cannot be bound: a bind group over it reaches
            # ``wgpuQueueSubmit`` as a destroyed resource, which aborts the process with
            # a Rust panic instead of raising.  Returning ``None`` routes the range
            # through the reported fallback, the same answer a missing buffer gets.
            return None
        index_count = int(getattr(draw, "index_count", 0) or 0)
        first_index = int(getattr(draw, "first_index", 0) or 0)
        voxels = index_count // INDICES_PER_VOXEL
        if voxels <= 0:
            return None
        from atreeviewer.render.geometry import VOXEL_RECORD_SIZE

        offset = (first_index // INDICES_PER_VOXEL) * VOXEL_RECORD_SIZE
        size = voxels * VOXEL_RECORD_SIZE
        if offset + size > int(buffer.size):
            self._note(
                "cluster %s voxel records cover %d bytes, range needs %d"
                % (getattr(draw, "cluster", -1), int(buffer.size), offset + size)
            )
            return None
        group = self._device.create_bind_group(
            label="atree-voxel-records-%s-%d" % (getattr(draw, "cluster", -1), offset),
            layout=self._layouts["records"],
            entries=[{"binding": 0,
                      "resource": {"buffer": buffer, "offset": offset, "size": size}}],
        )
        job = VoxelJob(
            record_group=group,
            params_group=draw.params_group,
            material_group=draw.material_group,
            workgroups=(voxels + WORKGROUP_SIZE - 1) // WORKGROUP_SIZE,
            voxels=voxels,
            node=int(getattr(draw, "node", -1)),
            cluster=int(getattr(draw, "cluster", -1)),
        )
        # Kept in a list as well so dispose() can release groups the draws already
        # dropped, and counted for stats().
        self._job_cache[id(draw)] = job
        setattr(draw, "voxel_job", job)
        return job

    def invalidate_jobs(self) -> None:
        """Release every record group after the renderer rebuilt its draws."""
        for job in self._job_cache.values():
            try:
                job.record_group._release()
            except Exception:
                pass
        self._job_cache.clear()

    def select(self, jobs: List[VoxelJob], boxes: List[Optional[np.ndarray]],
               planes: Optional[np.ndarray]) -> List[VoxelJob]:
        """Drop jobs whose cluster bounds miss the frustum, keep the statistics."""
        kept: List[VoxelJob] = []
        culled = 0
        for job, box in zip(jobs, boxes):
            if box is None or planes is None:
                kept.append(job)
            elif aabb_in_frustum(box, np.eye(4, dtype=np.float32), planes):
                kept.append(job)
            else:
                culled += 1
        self._counts = {
            "clusters": len(kept),
            "culled": culled,
            "voxels": sum(job.voxels for job in kept),
            "workgroups": sum(job.workgroups for job in kept),
        }
        return kept

    # -- encoding -----------------------------------------------------------

    def begin_frame(self, encoder: Any) -> None:
        """Reset cells and counters. No upload, no reallocation."""
        if self._disposed:
            return
        encoder.clear_buffer(self._buffers["cells"], 0, self._cell_stride)
        encoder.clear_buffer(self._buffers["counters"], 0, COUNTER_BYTES)

    def encode_raster(self, encoder: Any, jobs: List[VoxelJob], frame_group: Any) -> None:
        if not jobs or self._disposed:
            return
        pass_encoder = encoder.begin_compute_pass(label="atree-voxel-raster")
        pass_encoder.set_pipeline(self._raster_pipeline)
        pass_encoder.set_bind_group(0, frame_group)
        pass_encoder.set_bind_group(4, self._groups["cells"])
        pass_encoder.set_bind_group(5, self._groups["screen"])
        for job in jobs:
            pass_encoder.set_bind_group(1, job.params_group)
            pass_encoder.set_bind_group(2, job.material_group)
            pass_encoder.set_bind_group(3, job.record_group)
            pass_encoder.dispatch_workgroups(job.workgroups)
        pass_encoder.end()

    def encode_finalize(self, encoder: Any) -> None:
        if self._disposed:
            return
        pass_encoder = encoder.begin_compute_pass(label="atree-voxel-finalize")
        pass_encoder.set_pipeline(self._finalize_pipeline)
        pass_encoder.set_bind_group(0, self._groups["finalize"])
        pass_encoder.dispatch_workgroups(1)
        pass_encoder.end()

    def draw_resolve(self, render_pass: Any) -> None:
        """The indirect draw: zero instances when the raster painted nothing."""
        if self._disposed:
            return
        render_pass.set_pipeline(self._resolve_pipeline)
        render_pass.set_bind_group(0, self._groups["resolve"])
        render_pass.draw_indirect(self._buffers["args"], 0)

    def read_counters(self) -> Dict[str, Any]:
        """Copy the coverage counters back. Diagnostic, never called per frame."""
        buffer = self._device.create_buffer(
            label="atree-voxel-counter-read", size=64,
            usage=wgpu_usage("COPY_DST", "MAP_READ"),
        )
        encoder = self._device.create_command_encoder(label="atree-voxel-counter-copy")
        encoder.copy_buffer_to_buffer(self._buffers["counters"], 0, buffer, 0, COUNTER_BYTES)
        encoder.copy_buffer_to_buffer(self._buffers["args"], 0, buffer, 16, ARG_BYTES)
        self._queue.submit([encoder.finish()])
        try:
            buffer.map_sync(_map_mode_read())
            values = np.frombuffer(buffer.read_mapped()[:64], np.uint32)
            out = {
                "voxels": int(values[0]),
                "cells": int(values[1]),
                "draws": int(values[2]),
                "args": [int(v) for v in values[4:8]],
            }
            self._last = out
            return out
        finally:
            try:
                buffer.unmap()
            except Exception:
                pass
            buffer.destroy()

    # -- reporting ----------------------------------------------------------

    def _note(self, text: str) -> None:
        if text not in self._skips:
            self._skips.append(text)

    @property
    def notes(self) -> List[str]:
        return list(self._skips)

    def stats(self) -> Dict[str, Any]:
        return {
            "cells": self._width * self._height,
            "cell_bytes": self._cell_stride * 2,
            "allocations": self._allocations,
            "jobs": len(self._job_cache),
            "visible": dict(getattr(self, "_counts", {})),
            "last": dict(self._last),
            "notes": list(self._skips),
        }

    def dispose(self) -> None:
        if self._disposed:
            return
        self._disposed = True
        for group in list(self._groups.values()):
            try:
                group._release()
            except Exception:
                pass
        self._groups.clear()
        for layout in self._layouts.values():
            try:
                layout._release()
            except Exception:
                pass
        self._layouts.clear()
        for buffer in self._buffers.values():
            try:
                buffer.destroy()
            except Exception:
                pass
        self._buffers.clear()
        for module in (getattr(self, "_raster_module", None),
                       getattr(self, "_resolve_module", None)):
            try:
                if module is not None:
                    module._release()
            except Exception:
                pass
        for pipeline in (getattr(self, "_raster_pipeline", None),
                         getattr(self, "_finalize_pipeline", None),
                         getattr(self, "_resolve_pipeline", None)):
            try:
                if pipeline is not None:
                    pipeline._release()
            except Exception:
                pass
        for job in self._job_cache.values():
            try:
                job.record_group._release()
            except Exception:
                pass
        self._job_cache.clear()


# ---------------------------------------------------------------------------
# wgpu accessors kept lazy so importing this module never needs a loader, which
# is what lets channels.voxel_backends() work on a machine without wgpu.
# ---------------------------------------------------------------------------


def wgpu_usage(*names: str) -> int:
    import wgpu

    value = 0
    for name in names:
        value |= int(getattr(wgpu.BufferUsage, name))
    return value


def _stage(name: str) -> int:
    import wgpu

    return int(getattr(wgpu.ShaderStage, name))


def _buffer_type(name: str) -> Any:
    import wgpu

    return getattr(wgpu.BufferBindingType, name.lower())


def _enum(cls: str, name: str) -> Any:
    import wgpu

    return getattr(getattr(wgpu, cls), name)


def _map_mode_read() -> Any:
    import wgpu

    return wgpu.MapMode.READ
