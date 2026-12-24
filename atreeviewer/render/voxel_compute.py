"""Compute voxel backend: the screen cell rasterizer behind ``set_voxel_backend``.

Contract 9.2 asks for a GPU per pixel voxel raster with one screen cell per
pixel, a cell buffer that is only rebuilt on resize, basic representation level culling
and an indirect draw. This module owns all four, and it is the whole of the
"compute" backend: ``render/voxel.py`` keeps producing the box mesh for the
hardware path and nothing in the hardware path changes when this one is selected.

Structure of one frame, with the resolve drawn inside the render pass the
renderer already begins so voxels share the mesh depth buffer:

1. ``encoder.clear_buffer`` on the depth cells. Zero is the empty sentinel because
   a cell stores ``0xFFFFFFFF - bitcast(depth)``: nearer means larger, so an
   atomicMax wins and a freshly zeroed buffer loses to everything. That is what
   lets the per frame reset be a clear instead of an upload.
2. one compute dispatch per visible texture set claiming the depth cells, then a second
   over the same buckets publishing the colour of whichever voxel ended up owning them.
   Both reuse the ``DrawParams`` bind group and the material bind group the hardware
   path already built for the same range. That reuse is the consistency guarantee:
   identical transform, identical material, identical channel dispatch source. The two
   halves are separate dispatches because one pixel is two locations: a colour stored
   after this thread won the cell is not ordered against the colour stored by the thread
   that later beats it, so a single pass can paint a pixel with the shading of a voxel
   its own depth test rejected. See ``raster_walk`` in ``shaders/voxel_compute.wgsl``.
3. a one thread compute pass that publishes the indirect draw arguments from the
   coverage counters, so an empty voxel pass draws zero instances without the CPU
   ever reading the GPU back.
4. ``draw_indirect`` of one fullscreen triangle that turns the cells back into
   colour plus real ``[0, 1]`` depth.

Representation level culling is the CPU frustum test in :func:`frustum_planes` and
:func:`aabb_in_frustum`, run against the box the geometry cache draws -- the hull of the
record centre and extent lanes, falling back to the representation's stored bounds grown by half a
cell. It is view culling only: contract section 4 forbids culling by
``lod_error``, and whatever level the user picked is always drawn.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence

import numpy as np

from .channels import NOTE_LIMIT
from .voxel import INDICES_PER_VOXEL  # noqa: F401  (single source, see below)

# ``INDICES_PER_VOXEL`` is re-exported from ``render/voxel.py``, where it is derived
# from the box template. It used to be restated here as a literal 36, so editing the
# box mesh could leave this backend counting a different element size than the
# hardware path produces. A material range is expressed in indices, and
# :meth:`VoxelComputeRaster.job_for` divides by that count to find the voxels in it.

#: Workgroup size of the raster dispatch, matching ``@workgroup_size`` in
#: ``shaders/voxel_compute.wgsl``.
WORKGROUP_SIZE = 64
#: Voxels one workgroup covers: the group splits into that many lane groups of eight
#: lanes, so the dispatch granularity is voxels per group, not threads. Mirrors
#: ``VOXELS_PER_GROUP`` in ``shaders/voxel_compute.wgsl``.
VOXELS_PER_GROUP = 8

#: Fallback for a device that reports no workgroup limit. WebGPU's default for
#: ``maxComputeWorkgroupsPerDimension`` is 65535, and a dispatch above it is a
#: validation error rather than a degraded frame, so the number has to come from
#: somewhere even when the binding hides the limit table.
DEFAULT_MAX_WORKGROUPS = 65535


def max_workgroups_per_dimension(device: Any) -> int:
    """The device's one dimensional workgroup ceiling for a compute dispatch.

    ``render.device`` is imported here rather than at module scope: it pulls in ``wgpu``,
    and this module stays importable without a loader, which is what lets
    ``channels.voxel_backends()`` answer on a machine that has none.
    """
    from .device import limit

    value = int(limit(device, "max_compute_workgroups_per_dimension",
                      DEFAULT_MAX_WORKGROUPS))
    return value if value > 0 else DEFAULT_MAX_WORKGROUPS


#: Bytes of the coverage counter block: voxels, cells and the two words that pad it
#: out to an aligned vector. It used to be three counters, the third of which the
#: raster incremented in the same branch as the first.
COUNTER_BYTES = 16
#: Bytes of the indirect argument block consumed by ``draw_indirect``.
ARG_BYTES = 16
#: Coverage witnesses kept in flight. A slot is copied on a witnessed frame and read back
#: without blocking, so the answer arrives a frame or two after the frame it judges. The
#: ring depth is how much of that lag the raster tolerates before samples have to be
#: dropped, and ``encode_witness`` names a drop rather than swallowing it.
WITNESS_RING = 4
#: Frames a witness read may stay outstanding before it is called stalled and named. At
#: 60 fps that is about two seconds of a map the device never finished settling; longer is
#: a wait nobody is blocking on, and an unsettled read is an unchecked frame.
WITNESS_SETTLE_FRAMES = 120


# ---------------------------------------------------------------------------
# Frustum culling, pure numpy so it is testable without a device
# ---------------------------------------------------------------------------


def frustum_planes(view: np.ndarray, proj: np.ndarray) -> np.ndarray:
    """Return the six inward facing ``(a, b, c, d)`` planes of ``proj @ view``.

    Column vector convention, so ``clip = M @ v`` and clip component ``i`` is row
    ``i`` of ``M`` dotted with ``v``. A point is inside when ``dot(plane, (p, 1)) >= 0``
    for all of them.

    The side planes are ``row3 +/- rowi``, because both conventions bound ``x`` and ``y``
    the same way. The depth planes are not: wgpu's NDC depth is ``[0, 1]``, not OpenGL's
    ``[-1, 1]`` (see :func:`camera_util.perspective`), so the near test is ``clip.z >= 0``
    -- ``row2`` on its own -- and only the far test keeps the ``row3 - row2`` shape. Using
    ``row3 + row2`` for near does build a plane, which is why nothing crashed: it is the
    OpenGL near plane, and under this projection it sits at ``near * far / (2 * far - near)``
    from the eye instead of at ``near``, roughly half of it. That admits the near slab the
    hardware path clips away, and it moves :func:`boxes_cross_near` onto a plane no
    rasterizer uses.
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
    planes[4] = matrix[2]
    planes[5] = matrix[3] - matrix[2]
    norms = np.linalg.norm(planes[:, :3], axis=1)
    good = norms > 1.0e-12
    planes[good] = planes[good] / norms[good][:, None]
    return planes.astype(np.float32)


def boxes_in_frustum(boxes: np.ndarray, planes: np.ndarray) -> np.ndarray:
    """Per box visibility for a stack of world space ``(N, 2, 3)`` boxes.

    The same test as :func:`aabb_in_frustum` with the eight corners eliminated
    analytically: the corner that maximises ``dot(plane.xyz, corner)`` is the one that
    takes ``center + sign(plane.xyz) * half`` per axis, so the maximum over the corners
    is ``dot(plane.xyz, center) + dot(abs(plane.xyz), half)``. That is two matrix
    products for the whole stack instead of a meshgrid, a homogenous multiply and a
    reduction per representation, which is what made the cull cost more than the dispatch.
    """
    plane = np.asarray(planes, np.float32).reshape(6, 4)
    array = np.asarray(boxes, np.float32).reshape(-1, 2, 3)
    center = (array[:, 0] + array[:, 1]) * 0.5
    half = (array[:, 1] - array[:, 0]) * 0.5
    normal = plane[:, :3]
    reach = center @ normal.T + np.abs(half) @ np.abs(normal).T
    return (reach + plane[:, 3]).min(axis=1) >= 0.0


#: Index of the near plane in :func:`frustum_planes` ordering
#: (left, right, bottom, top, near, far).
NEAR_PLANE = 4

#: Row of a view matrix whose dot product gives view space z, which is the axis the
#: rasterizer measures its own reject against. See :func:`boxes_reach_eye`.
EYE_PLANE_ROW = 2

#: The slack ``setup_voxel`` compares its eye distance with, copied rather than compared
#: against a normalised plane so the CPU count asks the shader's own question.
EYE_PLANE_SLACK = 1.0e-6


def _corner_reach(boxes: np.ndarray, plane: Sequence[float]) -> tuple:
    """``(farthest, nearest)`` signed corner distance of each box to one plane.

    The same analytic corner elimination :func:`boxes_in_frustum` uses for six planes at
    once: the corner that maximises ``dot(n, corner)`` takes ``center + sign(n) * half``
    per axis, so the maximum is ``dot(n, center) + dot(abs(n), abs(half))`` and the
    minimum is the same expression negated. Two matrix products, no corner expansion.
    """
    array = np.asarray(boxes, np.float32).reshape(-1, 2, 3)
    normal = np.asarray(plane, np.float32).reshape(4)
    center = (array[:, 0] + array[:, 1]) * 0.5
    half = (array[:, 1] - array[:, 0]) * 0.5
    base = center @ normal[:3] + float(normal[3])
    reach = np.abs(half) @ np.abs(normal[:3])
    return base + reach, base - reach


def boxes_cross_near(boxes: np.ndarray, planes: np.ndarray) -> np.ndarray:
    """Per box ``True`` when any part of it is nearer to the eye than the near plane.

    The mirror of the inside test in :func:`boxes_in_frustum` for one plane: a box passes
    when its *nearest* corner falls on the outside of the frustum's near plane, which is
    the straddling case the compute rasterizer has no polygon clipper for. It is measured
    against the near plane of the projection, and that is *not* the plane the shader
    declines a box on -- ``setup_voxel`` divides by its own hull distance from the camera
    and rejects at the eye plane (:func:`boxes_reach_eye`). The two sets are different
    boxes, not one set with a rounding margin between them: a box can straddle the near
    plane and still sit entirely in front of the eye, and a box entirely in front of the
    near plane can reach the eye when the camera is inside the representation.

    What a straddling box does cost is the clipping itself. The hull projection stays
    finite for it, so it walks its rectangle and loses the pixels whose hit lands nearer
    than the near plane to the per pixel ``depth < 0.0`` test, where the triangle pipeline
    clips the polygon and paints the remainder. That is the divergence this count names.

    Measured on the world space AABB of a whole material range, so it names the ranges
    that contain such a voxel rather than counting the voxels. The range box is a hull of
    the boxes inside it, which makes the count never under-reporting at that level and
    free to over-report: an empty corner of a hull reaches a plane the voxels in it do not.
    """
    array = np.asarray(boxes, np.float32).reshape(-1, 2, 3)
    plane = np.asarray(planes, np.float32).reshape(6, 4)[NEAR_PLANE]
    _farthest, nearest = _corner_reach(array, plane)
    return nearest < 0.0


def eye_plane(view: np.ndarray) -> np.ndarray:
    """The ``(a, b, c, d)`` row pair of ``view`` that carries the shader's eye distance.

    Row 2 of the view matrix is view space z, and view space looks down ``-z``, so a
    point's distance in front of the camera is ``-dot(row2, (p, 1))``. Returning the row
    un-normalised is deliberate: ``setup_voxel`` compares ``1.0e-6`` against that same
    un-normalised quantity, and normalising here would compare the constant with something
    else instead.

    ``None`` stands for "no view, so no eye test", the same answer an unreadable camera
    gives :func:`frustum_planes_for` upstream.
    """
    if view is None:
        return None
    try:
        row = np.asarray(view, np.float32).reshape(4, 4)[EYE_PLANE_ROW]
    except (TypeError, ValueError):
        return None
    return row.astype(np.float32) if bool(np.isfinite(row).all()) else None


def eye_row(view: Any) -> Optional[np.ndarray]:
    """The plane row the eye test measures against, however the caller happens to have it.

    ``ViewerRenderer`` derives the row once for the frame and passes that; a caller holding a
    camera passes the matrix and gets the same row out of :func:`eye_plane`. One door for
    both, because "could this frame measure the eye plane at all" has to have one answer --
    the count and the disclosure read it the same way, and ``None`` says it could not rather
    than leaving a zero that reads as "no box reached it" (contract 10.71).
    """
    if isinstance(view, np.ndarray) and np.ndim(view) == 1:
        row = np.asarray(view, np.float32)
        return row if bool(np.isfinite(row).all()) else None
    return eye_plane(view)


def boxes_reach_eye(boxes: np.ndarray, view: Any) -> np.ndarray:
    """Per box ``True`` when any part of it reaches the plane the shader rejects on.

    The CPU mirror of ``dist_near <= 1.0e-6`` in ``setup_voxel``, plane for plane and
    threshold for threshold: the shader widens the box centre by the hull radius along z
    and declines when that reaches the camera, which for an axis aligned box is the
    *farthest* corner test against row 2 of ``view``. A box counted here is a box the
    compute pass paints nothing at all, early in its setup, so this is the count the
    disclosure needs; :func:`boxes_cross_near` counts a different plane.

    Same hull caveat as :func:`boxes_cross_near`: range level, never under-reporting, able
    to over-report.
    """
    plane = eye_row(view)
    if plane is None:
        return np.zeros((int(np.asarray(boxes).reshape(-1, 2, 3).shape[0]),), bool)
    array = np.asarray(boxes, np.float32).reshape(-1, 2, 3)
    farthest, _nearest = _corner_reach(array, plane)
    return farthest >= -float(EYE_PLANE_SLACK)


def _box_stack(boxes: Sequence[Any],
               valid: Optional[np.ndarray]):
    """Normalise the two shapes ``select`` accepts into one array and one mask.

    A stack comes back as it is; a list of per representation arrays, which is what a caller
    without a frame wide batch has, is copied into one. Entries that are missing or
    cannot be read as numbers are reported unusable rather than raising, because an
    unreadable box may not cost pixels, only frames.

    The mask that comes back when the caller supplies no ``valid`` says one thing only:
    the row is finite and not inverted, so a corner arithmetic on it returns a number
    rather than a lie. It does not say the row is a box the rasterizer would draw --
    a flat or empty entry passes it, and the shader declines those on its own terms --
    and it does not say the row is the *drawn* hull rather than whatever the caller
    measured. :func:`boxes_in_frustum` is only ever run against a box that over-approximates
    the geometry, so an over-approximation is what has to come back here; a caller that
    hands over a box narrower than what it draws gets a mask that reads as usable and a
    cull that drops visible ranges.
    """
    if isinstance(boxes, np.ndarray) and boxes.ndim == 3 and boxes.shape[1:] == (2, 3):
        array = boxes.astype(np.float32, copy=False)
        if valid is not None:
            return array, np.asarray(valid, bool).reshape(-1)
        usable = np.isfinite(array).all(axis=(1, 2)) & (
            array[:, 1] >= array[:, 0]).all(axis=1)
        return array, usable
    count = len(boxes)
    if count == 0:
        return None, None
    array = np.zeros((count, 2, 3), np.float32)
    usable = np.zeros(count, bool)
    for position, box in enumerate(boxes):
        if box is None:
            continue
        try:
            array[position] = np.asarray(box, np.float32).reshape(2, 3)
        except (TypeError, ValueError):
            continue
        usable[position] = bool(np.isfinite(array[position]).all()) and bool(
            (array[position][1] >= array[position][0]).all())
    return array, usable


def aabb_in_frustum(bounds: Sequence[float], transform: Sequence[float],
                    planes: np.ndarray) -> bool:
    """True when the transformed ``(2, 3)`` bounds overlap all six planes.

    Tests the eight corners rather than a sphere: a tree branch representation is long and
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
    """One material range of one representation, as the merged raster dispatch needs it.

    A job used to own a bind group over its voxel record slice because it was
    dispatched on its own. One dispatch now covers a whole texture set, so a job is a
    description instead: the source slice the records are copied out of, plus the
    ``DrawParams`` and ``Material`` rows, which the cpu packs into per bucket arrays.
    """

    material_group: Any
    workgroups: int
    voxels: int
    src_buffer: Any = None
    src_offset: int = 0
    src_size: int = 0
    params_row: Any = None
    material_row: Any = None
    node: int = -1
    representation_index: int = -1


class VoxelComputeRaster:
    """Owns the cell buffers, the four pipelines and the indirect arguments."""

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
        sample_count: int = 1,
    ) -> None:
        self._device = device
        self._queue = device.queue
        self._frame_layout = frame_layout
        self._draw_layout = draw_layout
        self._material_layout = material_layout
        self._color_format = str(color_format)
        #: The cell stores display space bytes, so the resolve pass has to know whether
        #: the attachment will encode them again. An ``-srgb`` attachment re-encodes the
        #: fragment it is given, so the resolve linearizes the display space cell; a
        #: linear one takes it as authored. Derived from the same helper the frame
        #: uniform uses, and the renderer disposes this backend on a format switch, so
        #: the flag cannot go stale under a rebuilt pipeline.
        # Local import for the same reason as ``max_workgroups_per_dimension``: the
        # module must stay importable without wgpu.
        from .device import srgb_target_is_linearizing

        self._srgb_target = 1 if srgb_target_is_linearizing(self._color_format) else 0
        self._depth_format = str(depth_format)
        #: Sample count of the render pass this raster is recorded into. wgpu validates
        #: a pipeline's ``multisample.count`` against the pass it is bound in, so only
        #: the resolve -- the one pipeline that draws -- follows this number; the three
        #: compute pipelines are sample-count agnostic. The renderer falls back to 1
        #: when a 4x probe fails, so both values have to build.
        self._sample_count = int(sample_count)
        self._width = max(1, int(width))
        self._height = max(1, int(height))
        self._allocations = 0
        #: Voxels one dispatch can address. A bucket larger than this needs another
        #: dispatch, because ``dispatch_workgroups`` beyond the device ceiling is a
        #: validation error that takes the frame with it.
        self._bucket_voxels = (
            max_workgroups_per_dimension(device) * VOXELS_PER_GROUP)
        #: Ranges this backend refused, in the order it refused them. Scoped to the draw
        #: set (``invalidate_jobs`` clears it) and capped at ``channels.NOTE_LIMIT``.
        self._skips: List[str] = []
        self._last: Dict[str, int] = {}
        #: The coverage witness: slots holding a copied counter block, the ones free for
        #: reuse, and what the last finished read said. See ``encode_witness``.
        self._witness: List[Dict[str, Any]] = []
        self._witness_pool: List[Any] = []
        self._witness_samples = 0
        self._witness_drops = 0
        self._witness_stalled = 0
        self._witness_lag = 0
        self._encoded_frames = 0
        self._poll_token: Any = None
        self._zero_writes = 0
        #: How many of those zero writes claimed no cell either. The split is the difference
        #: between a publish pass that rejected its own owners and a frame the jobs do not
        #: cover, and the two notes say different things, so the counts have to as well.
        self._witness_unclaimed = 0
        self._witness_zero = False
        self._witness_key: Any = None
        self._witness_due = False
        self._disposed = False
        #: The merged dispatch state: one bucket per texture set, plus the job list the
        #: buffers were built for. Held so the buffer identities the buckets copy from
        #: stay alive and their ids stay meaningful as a signature.
        self._planned: List[VoxelJob] = []
        self._planned_key: Any = None
        self._buckets: List[Dict[str, Any]] = []
        self._counts: Dict[str, Any] = {}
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
        # group 1 of the raster pass: the per representation records of one texture set,
        # indexed by the job a voxel belongs to. Arrays rather than one bound record
        # because the pass is one dispatch, and a dispatch has one bind state.
        self._layouts["jobs"] = make(
            label="atree-voxel-jobs-layout",
            entries=[
                {"binding": 0, "visibility": compute,
                 "buffer": {"type": read_only, "has_dynamic_offset": False}},
                {"binding": 1, "visibility": compute,
                 "buffer": {"type": read_only, "has_dynamic_offset": False}},
                {"binding": 2, "visibility": compute,
                 "buffer": {"type": read_only, "has_dynamic_offset": False}},
                {"binding": 3, "visibility": compute,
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
        # Retire the old block by dropping the references, never by destroying it.
        # ``resize`` runs while the previous frame is still queued -- the renderer calls
        # it from inside ``_render`` on every extent change -- and a command buffer that
        # was already submitted names these buffers and the groups built over them.
        # Naming a destroyed buffer to the device is not a recoverable error: wgpu aborts
        # inside ``wgpuQueueSubmit`` with a Rust panic and no Python exception (the
        # measured ruling behind ``renderer._buffer_unusable``, contract 10.3, and the
        # eviction rule asserted in ``tests/test_render_channels.py``). wgpu-py releases
        # the block once nothing references it, which is the same answer
        # ``GeometryCache`` eviction gives.
        self._buffers.clear()
        # Two separate buffers rather than two views of one block. The raster binds the
        # depth cells and the colour cells as ``array<atomic<u32>>`` -- a colour has to be
        # atomic because two boxes at one quantized depth both publish to one pixel -- and
        # the resolve reads both back as plain ``array<u32>``, which wgpu only allows for
        # memory that no atomic view reaches inside the same usage scope. Separate buffers
        # also keep the per frame reset a clear of the depth cells alone: a colour left
        # behind by an older frame is unreadable, because the resolve discards any pixel
        # whose depth is the empty sentinel.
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
        screen_block = np.array(
            [self._width, self._height, 1.0 / self._width, 1.0 / self._height,
             0.0, 0.0, 0.0, 0.0], np.float32,
        )
        # Float slot 6 is byte 24 of the block, which is where both Screen structs
        # declare the u32 sRGB lane. Writing it as an integer keeps the flag exactly
        # 0 or 1 instead of trusting a float comparison in the shader.
        screen_block.view(np.uint32)[6] = np.uint32(self._srgb_target)
        self._queue.write_buffer(screen, 0, screen_block.tobytes())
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
        # No ASCII check here: ``read_source_file`` decodes the bytes as ASCII and raises
        # ``ShaderSourceError`` when they are not, which is the one place contract 7.1 is
        # enforced for the shader subtree. A second check in this module raised a plain
        # ``ValueError`` for a condition the loader had already rejected, so a caller
        # written against the documented error type would not have caught it.
        resolve_source = read_source_file("voxel_resolve")
        self._raster_module = self._device.create_shader_module(
            label="atree-voxel-compute", code=raster_source,
        )
        self._resolve_module = self._device.create_shader_module(
            label="atree-voxel-resolve", code=resolve_source,
        )
        # One layout serves both halves of the raster: the publishing pass reads exactly
        # the state the claiming pass read, so a bucket needs one set of bind groups and
        # the two pipelines are layout compatible by construction.
        raster_layout = self._device.create_pipeline_layout(
            label="atree-voxel-raster-layout",
            bind_group_layouts=[
                self._frame_layout,
                self._layouts["jobs"],
                self._material_layout,
                self._layouts["records"],
                self._layouts["cells"],
                self._layouts["screen"],
            ],
        )
        self._raster_pipeline = self._device.create_compute_pipeline(
            label="atree-voxel-raster",
            layout=raster_layout,
            compute={"module": self._raster_module, "entry_point": "cs_raster"},
        )
        self._publish_pipeline = self._device.create_compute_pipeline(
            label="atree-voxel-publish",
            layout=raster_layout,
            compute={"module": self._raster_module, "entry_point": "cs_publish"},
        )
        self._finalize_pipeline = self._device.create_compute_pipeline(
            label="atree-voxel-finalize",
            layout=self._device.create_pipeline_layout(
                label="atree-voxel-finalize-pipeline",
                bind_group_layouts=[self._layouts["finalize"]],
            ),
            compute={"module": self._resolve_module, "entry_point": "cs_finalize"},
        )
        self._build_resolve_pipeline()

    def _build_resolve_pipeline(self) -> None:
        """(Re)build the one render pipeline of this backend at the current sample count.

        Kept apart from the compute pipelines because :meth:`set_sample_count` rebuilds
        this pipeline alone. The resolve draws its fullscreen triangle inside the
        multisampled geometry pass on purpose: it compares its cell depth against the
        real geometry depth with ``less``, and WebGPU's ``resolve_target`` only carries
        colour attachments -- a depth attachment cannot be resolved, so moving this draw
        to a post-resolve single-sample pass would have nothing to depth-test against.
        That is also why the pipeline's ``multisample.count`` must equal the pass's:
        the fragment runs per sample and reads one cell per pixel (``fs_resolve``
        truncates ``@builtin(position)``, and the pixel is whole before the resolve
        averages it), so a 4x pass wants 4x samples here or wgpu rejects the draw.
        """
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
            multisample={"count": self._sample_count, "mask": 0xFFFFFFFF,
                         "alpha_to_coverage_enabled": False},
        )

    def set_sample_count(self, n: int) -> None:
        """Follow the renderer's MSAA decision without rebuilding the compute pipelines.

        Only the resolve pipeline carries a ``multisample`` state, so that is the one
        rebuilt, the same way a target-format switch is carried by ``color_format``.
        An unchanged count is a no-op: a needless rebuild would retire a pipeline a
        frame still queued may name.
        """
        count = int(n)
        if count == self._sample_count or self._disposed:
            return
        old = self._resolve_pipeline
        self._sample_count = count
        self._build_resolve_pipeline()
        # New before old, and the old one retired the way ``_rebind`` retires groups:
        # released here, not destroyed mid-flight, so a submitted command buffer that
        # still names it keeps running.
        try:
            old._release()
        except Exception:
            pass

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

        A range is counted in boxes, and this needs no second divisor for the brick
        granularity: ``voxel_boxes`` emits 36 indices per box at either unit and
        ``pack_voxel_records`` writes one record per box at either unit, so the record
        slot of element ``i`` is ``i`` in both pictures. What differs between them is
        where a box sits and how far it reaches, and both are facts inside the record.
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
            self._note(
                "representation %s has no usable voxel record buffer, so the compute pass cannot "
                "rasterize its %d indices"
                % (
                    getattr(draw, "representation_index", -1),
                    int(getattr(draw, "index_count", 0) or 0),
                )
            )
            return None
        index_count = int(getattr(draw, "index_count", 0) or 0)
        first_index = int(getattr(draw, "first_index", 0) or 0)
        voxels = index_count // INDICES_PER_VOXEL
        if voxels <= 0:
            self._note(
                "representation %s range holds %d indices, which is fewer than one box, so the "
                "compute pass rasterizes nothing from it"
                % (getattr(draw, "representation_index", -1), index_count)
            )
            return None
        if voxels > self._bucket_voxels:
            # One range can be split across buckets by record offset, but not this way:
            # a job is one contiguous slice bound as one storage range, and dispatching
            # past ``maxComputeWorkgroupsPerDimension`` is a validation error that loses
            # the frame. Refusing sends the range to the hardware pipeline, which has no
            # such ceiling.
            self._note(
                "representation %s has %d voxels, above the %d one dispatch can address"
                % (getattr(draw, "representation_index", -1), voxels, self._bucket_voxels)
            )
            return None
        from atreeviewer.render.geometry import VOXEL_RECORD_SIZE

        offset = (first_index // INDICES_PER_VOXEL) * VOXEL_RECORD_SIZE
        size = voxels * VOXEL_RECORD_SIZE
        if offset + size > int(buffer.size):
            self._note(
                "representation %s voxel records cover %d bytes, range needs %d"
                % (getattr(draw, "representation_index", -1), int(buffer.size), offset + size)
            )
            return None
        params_row = getattr(draw, "params_row", None)
        material_row = getattr(draw, "material_row", None)
        if params_row is None or material_row is None:
            # A draw built without its packed rows cannot join the merged dispatch;
            # reporting it routes the range through the fallback like any other
            # unusable record.
            self._note(
                "representation %s draw carries no params or material row"
                % getattr(draw, "representation_index", -1)
            )
            return None
        job = VoxelJob(
            material_group=draw.material_group,
            workgroups=(voxels + VOXELS_PER_GROUP - 1) // VOXELS_PER_GROUP,
            voxels=voxels,
            src_buffer=buffer,
            src_offset=offset,
            src_size=size,
            params_row=np.ascontiguousarray(params_row, np.float32),
            material_row=np.ascontiguousarray(material_row, np.float32),
            node=int(getattr(draw, "node", -1)),
            representation_index=int(getattr(draw, "representation_index", -1)),
        )
        # Only the draw holds the job. An id keyed mirror here would outlive the record
        # it describes, and a recycled address is exactly what the cache must not trust.
        setattr(draw, "voxel_job", job)
        return job

    def invalidate_jobs(self) -> None:
        """Forget the merged dispatch state after the renderer rebuilt its draws.

        The buffers are retired, not destroyed: a frame submitted before this call
        still names them, and wgpu aborts the process when a submitted command
        references a destroyed buffer. Dropping the references lets wgpu-py release
        them once the device is done.

        The refusal list goes with them. Every sentence in it names a representation's record
        buffer, and this is the event that retires those records -- an asset reload keeps
        this raster alive (the renderer is reused, only its draw set changes), so without
        the clear the previous file's declines stayed readable as declines of the ranges
        now on screen.
        """
        for bucket in self._buckets:
            for group in bucket.get("groups", ()):
                try:
                    group._release()
                except Exception:
                    pass
        self._buckets = []
        self._planned = []
        self._planned_key = None
        self._skips = []
        self._counts = {}

    def select(self, jobs: List[VoxelJob], boxes: Sequence[Any],
               planes: Optional[np.ndarray],
               valid: Optional[np.ndarray] = None,
               view: Any = None) -> List[VoxelJob]:
        """Drop jobs whose representation bounds miss the frustum, keep the statistics.

        ``boxes`` is either the ``(N, 2, 3)`` stack the renderer builds for the whole
        frame or, for a caller that has one representation at hand, a list of such arrays with
        ``None`` for a representation whose bounds could not be read. ``valid`` names the rows
        of a stack that hold a usable box; an unusable one is kept, because culling is
        an optimization and a missing box may not cost pixels.

        The ``near_plane_*`` pair this call publishes into ``stats()["visible"]`` is
        ``None``, not ``0``, when the test could not run -- no planes from a degenerate
        camera, or no usable box to test. A frame that was not measured is not a frame in
        which nothing crossed the near plane.

        ``view`` is the frame's view matrix, which is what makes the eye plane test
        possible at all: the rasterizer declines a box whose hull reaches the camera, and
        that is a different box from the one straddling the projected near plane, so the
        ``eye_*`` pair is counted apart and is ``None`` too when no view answers the
        question. Neither pair borrows the other's number for a test the shader did not
        run.
        """
        if planes is None:
            kept = list(jobs)
            culled = 0
            crossing = None
            crossing_voxels = None
            eye = None
            eye_voxels = None
        else:
            array, usable = _box_stack(boxes, valid)
            if array is None:
                kept = list(jobs)
                culled = 0
                crossing = None
                crossing_voxels = None
                eye = None
                eye_voxels = None
            else:
                inside = boxes_in_frustum(array, planes) | ~usable
                kept = [job for job, ok in zip(jobs, inside) if bool(ok)]
                culled = len(jobs) - len(kept)
                # Two declines, two planes, two numbers. ``boxes_cross_near`` is the
                # straddle the pass has no clipper for; ``boxes_reach_eye`` is the box
                # ``setup_voxel`` returns early on. They are not subsets of each other --
                # see their docstrings -- so neither is reported as the other's receipt.
                crosses = boxes_cross_near(array, planes) & inside & usable
                crossing = int(crosses.sum())
                crossing_voxels = 0
                if crossing:
                    crossing_voxels = sum(
                        int(job.voxels) for job, ok in zip(jobs, crosses) if bool(ok)
                    )
                if eye_row(view) is None:
                    # The eye plane is measured from the camera, so a view with no depth axis gives
                    # this test no answer at all. A zero here would read as "no box reaches the
                    # eye", which is a claim about a frame nobody measured (contract 10.71).
                    eye = None
                    eye_voxels = None
                else:
                    reaches = boxes_reach_eye(array, view) & inside & usable
                    eye = int(reaches.sum())
                    eye_voxels = 0
                    if eye:
                        eye_voxels = sum(
                            int(job.voxels) for job, ok in zip(jobs, reaches) if bool(ok)
                        )
                if crossing or eye:
                    # Fixed text, and one sentence for both declines: the numbers belong to
                    # ``stats()["visible"]``, the note states a standing limit of this backend. A
                    # count inside the sentence made every camera notch a new entry in a lane that
                    # is capped and expires with the draw set, so two contradictory totals sat in it
                    # in the present tense.
                    #
                    # What may not be said is that the hardware path picks these up. A
                    # range that reached this point has a job, and a job replaces the
                    # triangle draw (``ViewerRenderer._encode_draws`` skips a voxel record
                    # whose ``voxel_fallback`` is clear), so a voxel the compute pass
                    # declines is declined by both paths for the frame. Only a range the
                    # raster refused outright keeps its hardware draw.
                    self._note(
                        "compute pass declines boxes that reach the eye and does not clip "
                        "boxes across the near plane; the replaced triangle draw does not "
                        "paint them either, so both fall out of the frame"
                    )
        # The merged buffers are built from the whole plan, never from the surviving
        # subset: a culling change is then one small visibility write instead of a
        # rebuild that copies every voxel record again.
        self._planned = list(jobs)
        # Whether this frame's coverage has to be witnessed. Whether a plan writes any
        # cell at all is a property of the plan -- the same records under the same
        # frustum claim the same cells every frame -- so the first frame of a plan is
        # sampled and a steady plan is not, except while the last sample said "nothing",
        # when every frame is sampled until one of them writes a cell again.
        key = None
        if kept:
            key = (self._plan_key(kept),
                   None if planes is None else np.asarray(planes).tobytes(),
                   self._width, self._height)
        if key != self._witness_key or self._witness_zero:
            self._witness_due = bool(key)
        self._witness_key = key
        self._counts = {
            "representations": len(kept),
            "culled": culled,
            "voxels": sum(job.voxels for job in kept),
            "workgroups": sum(job.workgroups for job in kept),
            "near_plane_ranges": crossing,
            "near_plane_voxels": crossing_voxels,
            "eye_ranges": eye,
            "eye_voxels": eye_voxels,
        }
        return kept

    # -- encoding -----------------------------------------------------------

    def begin_frame(self, encoder: Any) -> None:
        """Reset cells and counters. No upload, no reallocation."""
        if self._disposed:
            return
        self._pump_witness()
        self._encoded_frames += 1
        encoder.clear_buffer(self._buffers["cells"], 0, self._cell_stride)
        encoder.clear_buffer(self._buffers["counters"], 0, COUNTER_BYTES)

    def encode_witness(self, encoder: Any, jobs: List[VoxelJob]) -> None:
        """Copy the coverage counters of a frame that has to be witnessed.

        ``read_counters`` cannot be used here: its own docstring says the blocking copy is a
        diagnostic and is never called per frame, and it is right that ``map_sync`` waits for
        the queue. The witness records a 16 byte copy instead and lets ``_pump_witness`` map
        it on a later frame, after the submit that ran the copy. Mapping is ``map_async``, so
        the calling thread never waits for the GPU; the mode is the plain ``READ`` rather than
        the unsynchronised one because wgpu-py flushes the queue when a read map is set up
        (its comment cites gfx-rs/wgpu-native#305, "otherwise the memory may be all zeros"),
        and a witness that reads zeros it never earned would say the opposite of the truth.

        A frame whose plan was fully culled is never due: zero cells is the correct answer
        for it, and reporting it as a skip would be a claim about nothing.
        """
        if self._disposed or not self._witness_due or not jobs:
            return
        self._witness_due = False
        if len(self._witness_pool):
            slot = self._witness_pool.pop()
        elif len(self._witness) < WITNESS_RING:
            slot = self._device.create_buffer(
                label="atree-voxel-witness", size=COUNTER_BYTES,
                usage=wgpu_usage("COPY_DST", "MAP_READ"),
            )
        else:
            # The ring is full, so the reads are lagging behind the frames. Saying so is
            # the whole point of the witness: an unchecked frame must not read as a
            # checked one.
            self._witness_drops += 1
            self._note("coverage witness is %d frames behind: those frames were not "
                       "checked for a zero write" % self._witness_drops)
            return
        encoder.copy_buffer_to_buffer(self._buffers["counters"], 0, slot, 0,
                                      COUNTER_BYTES)
        self._witness_samples += 1
        self._witness.append({
            "buffer": slot,
            "representations": len(jobs),
            "voxels": sum(int(job.voxels) for job in jobs),
            "frame": self._encoded_frames,
            "mapping": False,
            "promise": None,
        })

    def _pump_witness(self) -> None:
        """Settle finished counter reads and name the frames that wrote no cell."""
        if self._disposed:
            return
        outstanding = []
        for entry in self._witness:
            buffer = entry["buffer"]
            if not entry["mapping"]:
                try:
                    self._keep_polling()
                    entry["promise"] = buffer.map_async(_map_mode_read())
                    entry["mapping"] = True
                    entry["tries"] = 0
                except Exception as exc:
                    self._drop_slot(buffer)
                    self._note("coverage witness could not map its counters (%s), so "
                               "frames that paint nothing stay unreported" % str(exc)[:120])
                    continue
                outstanding.append(entry)
                continue
            if not self._promise_settled(entry["promise"]):
                # ``map_state`` is not the thing to wait on. The native callback only marks
                # the promise fulfilled; ``buffer.map_state`` flips to ``mapped`` when the
                # promise's own handler runs, and with no event loop on this thread that
                # handler is run by ``sync_wait`` below. Waiting for the mapped state here
                # would watch a frame that already arrived still look pending.
                #
                # ``_keep_polling`` holds a token so the device's poll thread keeps working
                # while the ring is not empty, and the promise itself is kept on the entry:
                # dropping the last reference to an unresolved promise is not a thing this
                # file should rely on. If the answer still has not come after the grace
                # period, say so: an outstanding witness is an unchecked frame, and the
                # difference has to be readable.
                entry["tries"] = int(entry.get("tries", 0)) + 1
                if entry["tries"] < WITNESS_SETTLE_FRAMES:
                    outstanding.append(entry)
                    continue
                self._witness_stalled += 1
                entry["promise"] = None
                self._drop_slot(buffer)
                self._note("coverage witness reads never settled, so %d frames were not "
                           "checked for a zero write" % self._witness_stalled)
                continue
            promise = entry["promise"]
            entry["promise"] = None
            try:
                # Already fulfilled, so this runs the handler and returns without blocking.
                promise.sync_wait()
                values = np.frombuffer(buffer.read_mapped()[:COUNTER_BYTES], np.uint32)
                voxels = int(values[0])
                cells = int(values[1])
                published = int(values[2])
            except Exception as exc:
                self._witness_zero = False
                self._drop_slot(buffer)
                self._note("coverage witness could not read its counters (%s), so frames "
                           "that paint nothing stay unreported" % str(exc)[:120])
                continue
            try:
                buffer.unmap()
            except Exception:
                pass
            self._witness_pool.append(buffer)
            self._last["voxels"] = voxels
            self._last["cells"] = cells
            self._last["published"] = published
            # ``cells`` is the claim pass and only says a depth landed. ``published`` says a
            # colour landed, and a frame that took jobs and stored no colour paints nothing:
            # the resolve draws cells whose colour lane is empty. That is the case this
            # witness exists for, so it is keyed on colours rather than depths.
            # The flag is the latest settled answer, so a frame that publishes again ends
            # the hardware fallback on its own.
            self._witness_zero = published == 0
            if published:
                continue
            self._zero_writes += 1
            self._witness_lag = self._encoded_frames - int(entry["frame"])
            # Two different losses arrive here, and the two halves of the pass say which.
            # Claims without colours is the ownership bug: the raster found the pixels and the
            # publish half rejected the record that owns them. No claims at all is a frame the
            # job list covers nothing of -- a camera that puts the boxes off screen, a record
            # set the walk never reaches -- which the resolve publishes as empty instances
            # rather than as empty colour. Both hand the frame to hardware, and neither may
            # borrow the other's sentence: contract 10.71 is about a report naming the
            # condition it actually measured. Fixed text for each, since ``_note``
            # deduplicates and the counts belong to the stats line.
            if cells:
                self._note(
                    "compute pass took voxel jobs and published no colour though its claims "
                    "filled cells: the hardware path draws those ranges while that stands"
                )
            else:
                self._witness_unclaimed += 1
                self._note(
                    "compute pass took voxel jobs and claimed no cell at all: the hardware "
                    "path draws those ranges while that stands"
                )
        self._witness = outstanding
        if not outstanding:
            self._stop_polling()

    def _keep_polling(self) -> None:
        """Hold a poll token for as long as a witness read is in flight.

        ``map_async`` takes a token from the device's poll thread and drops it when it
        returns, and that thread only runs callbacks while a token is alive -- so a buffer
        mapped this way could sit in ``pending``. The raster holds one itself from the first
        map until the ring empties and gives it back then, which keeps the thread asleep in
        the steady state instead of polling for a number nobody is waiting on.

        A device that exposes no poll thread is not an error here: app-level submits poll it
        anyway, and a witness that settles late still settles. The stall note the pump
        raises after the grace period is what names a read that never lands, so this path
        stays silent rather than adding an alarm about a thing that may well work.
        """
        if self._poll_token is not None:
            return
        poller = getattr(self._device, "_poller", None)
        if poller is not None:
            self._poll_token = poller.get_token()

    @staticmethod
    def _promise_settled(promise: Any) -> bool:
        """True once the native map callback has answered, before the handler has run.

        ``wgpu`` marks a fulfilled async map ``pending-fulfilled`` and only flips the
        buffer's ``map_state`` when the promise's own handler runs. Any non-zero window of
        that state machine means the bytes are there, so this reads the promise rather than
        the buffer's state, and the caller settles the handler with a ``sync_wait`` that
        cannot block.
        """
        return str(getattr(promise, "_state", "pending")) != "pending"

    def _stop_polling(self) -> None:
        token, self._poll_token = self._poll_token, None
        if token is not None:
            try:
                token.set_done()
            except Exception:
                pass

    def _drop_slot(self, buffer: Any) -> None:
        """Return a witness slot to the pool, unmapping it first if the device allows."""
        try:
            buffer.unmap()
        except Exception:
            pass
        self._witness_pool.append(buffer)

    @property
    def witness_zero(self) -> bool:
        """The last settled witness read found a frame with jobs that published no colour.

        Which of the two conditions that was -- claims without colours, or no claims at all --
        is in ``stats()["witness"]["unclaimed"]`` and in the note the read published, not here;
        this flag only says the compute path is not trusted with the frame it counted.
        """
        return bool(self._witness_zero)

    def _build_buckets(self, encoder: Any, jobs: List[VoxelJob]) -> None:
        """Pack the planned jobs into the arrays one merged dispatch reads.

        A dispatch has one bind state, but a material brings its own two textures and
        WGSL has no bindless array of them, so the plan splits by material group: one
        bucket per texture set, one dispatch per bucket. An asset that shares one
        material across its representations -- which is what a baked tree is -- collapses to a
        single dispatch for the whole frame, and every representation of the bucket still gets
        its own ``DrawParams`` and ``Material`` because those are read from arrays
        indexed by ``JobOf``.

        The voxel records move device to device: the geometry cache uploaded them once,
        and re-packing them on the cpu would cost more than the dispatches saved. The
        tail up to a whole workgroup belongs to the sentinel row, which is never made
        visible, so no lane reads a record that does not exist.
        """
        from atreeviewer.render.geometry import (
            DRAW_PARAMS_SIZE,
            MATERIAL_SIZE,
            VOXEL_RECORD_SIZE,
        )

        for bucket in self._buckets:
            for group in bucket.get("groups", ()):
                try:
                    group._release()
                except Exception:
                    pass
        self._buckets = []
        # One open bucket per texture set. A set that reaches the dispatch ceiling gets
        # a second bucket, so a big frame costs another dispatch instead of an invalid
        # ``dispatch_workgroups`` call; ``open`` always names the bucket the next job of
        # that set goes to, which is what makes the split reusable rather than one new
        # bucket per job.
        open_bucket: Dict[int, Dict[str, Any]] = {}
        for job in jobs:
            key = id(job.material_group)
            bucket = open_bucket.get(key)
            # Round up to the workgroup step: the padded tail is what the dispatch
            # actually spends, so a bucket is full when the padding crosses the ceiling.
            if bucket is not None and (
                bucket["voxels"] + job.voxels + VOXELS_PER_GROUP - 1
            ) > self._bucket_voxels:
                bucket = None
            if bucket is None:
                bucket = {"group": job.material_group, "jobs": [], "voxels": 0}
                open_bucket[key] = bucket
                self._buckets.append(bucket)
            bucket["jobs"].append(job)
            bucket["voxels"] += job.voxels

        params_floats = DRAW_PARAMS_SIZE // 4
        material_floats = MATERIAL_SIZE // 4
        usage = wgpu_usage("STORAGE", "COPY_DST")
        for bucket in self._buckets:
            rows = len(bucket["jobs"])
            # One workgroup owns VOXELS_PER_GROUP records, one per lane group, so the
            # tail rounds to that step and no lane indexes a record that was not copied.
            padded = (
                (bucket["voxels"] + VOXELS_PER_GROUP - 1) // VOXELS_PER_GROUP
            ) * VOXELS_PER_GROUP
            params = np.zeros((rows + 1) * params_floats, np.float32)
            mats = np.zeros((rows + 1) * material_floats, np.float32)
            job_of = np.full(padded, rows, np.uint32)
            flags = np.zeros(rows + 1, np.uint32)
            cursor = 0
            records = self._device.create_buffer(
                label="atree-voxel-records-merged-%d" % padded,
                size=padded * VOXEL_RECORD_SIZE,
                usage=usage,
            )
            for position, job in enumerate(bucket["jobs"]):
                params[
                    position * params_floats:(position + 1) * params_floats
                ] = job.params_row.reshape(-1)
                mats[
                    position * material_floats:(position + 1) * material_floats
                ] = job.material_row.reshape(-1)
                job_of[cursor:cursor + job.voxels] = np.uint32(position)
                encoder.copy_buffer_to_buffer(
                    job.src_buffer, job.src_offset,
                    records, cursor * VOXEL_RECORD_SIZE, job.src_size,
                )
                cursor += job.voxels
            arrays = {
                "params": params, "mats": mats, "job_of": job_of, "visible": flags,
            }
            for name, array in arrays.items():
                buffer = self._device.create_buffer(
                    label="atree-voxel-%s" % name, size=array.nbytes, usage=usage,
                )
                self._queue.write_buffer(buffer, 0, array.tobytes())
                bucket["%s_array" % name] = array
                bucket["%s_buffer" % name] = buffer
            bucket["records_buffer"] = records
            bucket["groups"] = [
                self._device.create_bind_group(
                    label="atree-voxel-jobs-group-%d" % rows,
                    layout=self._layouts["jobs"],
                    entries=[
                        {"binding": 0, "resource": bucket["params_buffer"]},
                        {"binding": 1, "resource": bucket["mats_buffer"]},
                        {"binding": 2, "resource": bucket["job_of_buffer"]},
                        {"binding": 3, "resource": bucket["visible_buffer"]},
                    ],
                ),
                self._device.create_bind_group(
                    label="atree-voxel-records-group-%d" % padded,
                    layout=self._layouts["records"],
                    entries=[{"binding": 0, "resource": records}],
                ),
            ]
            bucket["workgroups"] = padded // VOXELS_PER_GROUP
        self._allocations += 1

    @staticmethod
    def _job_key(job: VoxelJob) -> tuple:
        """Identity of a job across the ``_Draw`` objects that name it.

        The renderer rebuilds its draws on every flush, so a key built from object
        identities says "new plan" once per frame and the merged records get packed
        again for nothing. A job is its source range instead: the voxel records, the
        texture set and the packed rows do not move unless something really changed.
        """
        return (
            id(job.src_buffer), job.src_offset, job.src_size,
            id(job.material_group), job.voxels,
        )

    def _plan_key(self, jobs: List[VoxelJob]) -> tuple:
        return tuple(
            (
                self._job_key(job),
                job.params_row.tobytes(),
                job.material_row.tobytes(),
            )
            for job in jobs
        )

    def encode_raster(self, encoder: Any, jobs: List[VoxelJob], frame_group: Any) -> None:
        """Two dispatches per texture set. The record arrays only change with the plan.

        ``wgpu`` charges about four microseconds for a ``dispatch_workgroups`` record
        while a bind group change costs nothing at all, so the per representation dispatches
        this backend used to encode were the whole cost of the pass: 290 of them
        measured 1.15 ms of the 1.38 ms, for rasterization work worth about 0.2 ms.
        Culling stays per frame because it only rewrites the visibility array, and the
        write is skipped when the flags did not change, because a ``write_buffer`` on a
        static buffer is worth more than the dispatch it feeds.

        The publishing dispatch walks the same footprints a second time, and its setup runs
        again with them, so a voxel is shaded for the frame twice. That is the price of a
        pixel being two locations instead of one, and what it buys is that no pixel shows the
        shading of a voxel that lost its own depth test. Each half pays some of it back: the
        claim pass neither runs the per pixel side test nor stores a colour, and the publish
        pass issues no atomic on the depth cell -- it reads a winner there rather than
        competing for one. Its single store is atomic, because an equal key is matched by every
        box that reaches the cell and two of them are two threads writing one pixel.
        """
        if not jobs or self._disposed:
            return
        plan = self._planned or jobs
        key = self._plan_key(plan)
        if key != self._planned_key:
            self._build_buckets(encoder, plan)
            self._planned_key = key
        visible = set(self._job_key(job) for job in jobs)
        pass_encoder = encoder.begin_compute_pass(label="atree-voxel-raster")
        pass_encoder.set_pipeline(self._raster_pipeline)
        pass_encoder.set_bind_group(0, frame_group)
        pass_encoder.set_bind_group(4, self._groups["cells"])
        pass_encoder.set_bind_group(5, self._groups["screen"])
        for bucket in self._buckets:
            flags = bucket["visible_array"]
            wanted = bytes(
                np.array(
                    [
                        1 if self._job_key(job) in visible else 0
                        for job in bucket["jobs"]
                    ],
                    np.uint32,
                ).tobytes()
            )
            if wanted != bucket.get("visible_bytes"):
                flags[: len(bucket["jobs"])] = np.frombuffer(wanted, np.uint32)
                bucket["visible_bytes"] = wanted
                self._queue.write_buffer(
                    bucket["visible_buffer"], 0, wanted,
                )
            pass_encoder.set_bind_group(1, bucket["groups"][0])
            pass_encoder.set_bind_group(2, bucket["group"])
            pass_encoder.set_bind_group(3, bucket["groups"][1])
            pass_encoder.dispatch_workgroups(bucket["workgroups"])
        # Every claim of the frame precedes every publish. Two buckets can reach the same
        # pixel, and a publish interleaved between the two claims would be reading a cell
        # the second claim was still free to take, which is the ordering the one pass
        # design could not get.
        #
        # This encoding depends on the dispatch boundary to order those writes: the publish
        # pass reads cells no claim thread can still touch, so it can name the winner with
        # an equality test instead of a second depth atomic. That dependence is not a
        # guarantee this module may state as one. WebGPU puts its visibility rules at pass
        # boundaries, and two dispatches inside one pass are ordered by the implementation;
        # wgpu has shipped a requirements analysis that called same pass dispatches ordered
        # whenever the usage did not change and skipped the barrier (contract 10.75), and
        # the pinned version here has not been shown to sit on either side of that fix. On
        # a backend where the assumption is untrue the failure is silent and specific: a
        # cell whose claim landed after its publish reads it keeps a depth with no colour,
        # which the resolve discards, so pixels go missing inside the silhouette rather
        # than at its edge. ``tests/test_render_voxel.py`` gates that shape on this machine;
        # it is not portable evidence, and moving the publish dispatch into its own compute
        # pass is the fix if it ever stops holding.
        pass_encoder.set_pipeline(self._publish_pipeline)
        for bucket in self._buckets:
            pass_encoder.set_bind_group(1, bucket["groups"][0])
            pass_encoder.set_bind_group(2, bucket["group"])
            pass_encoder.set_bind_group(3, bucket["groups"][1])
            pass_encoder.dispatch_workgroups(bucket["workgroups"])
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
                "published": int(values[2]),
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
        """Record a refused range, deduplicated and capped.

        The cap is the renderer's own ``channels.NOTE_LIMIT``, which is the number a
        reader of ``fidelity_notes`` has to assume for every session level lane; this list
        used to carry none, so a camera that moved was enough to grow it without bound.
        Sentences here state a standing property of this backend -- what it declines, and
        why -- so they are written without a per frame count: ``stats()["visible"]`` is
        where the current frame's number lives.
        """
        if text not in self._skips and len(self._skips) < NOTE_LIMIT:
            self._skips.append(text)

    def clear_frame_report(self) -> None:
        """Forget the visibility numbers the last frame measured.

        ``stats()["visible"]`` describes a frame, and only :meth:`select` measures one. A
        frame that never reaches it -- the hardware backend, no voxel representation, a pass that
        built no job -- measured nothing, and the previous frame's counts are not that
        answer. Contract 10.71: what was not measured has to read as unmeasured.
        """
        self._counts = {}

    @property
    def notes(self) -> List[str]:
        """The refusals this raster stated, in the order it stated them.

        Scoped to the draw set: :meth:`invalidate_jobs` drops the list when the renderer
        retires the records the sentences named, so an entry cannot outlive the buffers it
        describes. An empty list means the current records were asked and none was refused.
        """
        return list(self._skips)

    def stats(self) -> Dict[str, Any]:
        """What this raster holds, plus the visibility the last ``select`` measured.

        ``visible`` is empty between frames (``clear_frame_report``) and carries
        ``near_plane_*`` as ``None`` when that test could not run, so a reader never sees a
        number where nothing was measured. ``notes`` is capped at
        ``channels.NOTE_LIMIT``, the ceiling every other session level lane uses.
        """
        return {
            "cells": self._width * self._height,
            "cell_bytes": self._cell_stride * 2,
            "allocations": self._allocations,
            "jobs": len(self._planned),
            "buckets": len(self._buckets),
            "dispatch_voxels": self._bucket_voxels,
            "visible": dict(getattr(self, "_counts", {})),
            "last": dict(self._last),
            # The coverage witness, in the same "reported, not assumed" terms as the
            # visibility counts: how many frames were sampled, how many copies are still
            # in flight, how many frames the ring could not cover, and what the last
            # settled sample said.
            "witness": {
                "frames": self._encoded_frames,
                "samples": self._witness_samples,
                "outstanding": len(self._witness),
                "drops": self._witness_drops,
                "stalled": self._witness_stalled,
                "zero_writes": self._zero_writes,
                "unclaimed": self._witness_unclaimed,
                "lag": self._witness_lag,
                "armed": bool(self._witness_zero),
            },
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
        self._stop_polling()
        # The witness slots are the renderer's own buffers, mapped or not; a mapped one
        # cannot be destroyed cleanly on every backend, so unmap first and let the device
        # finish whatever the poll thread was doing with them.
        for entry in self._witness:
            try:
                entry["buffer"].unmap()
            except Exception:
                pass
        self._witness = []
        for buffer in self._witness_pool:
            try:
                buffer.destroy()
            except Exception:
                pass
        self._witness_pool = []
        for module in (getattr(self, "_raster_module", None),
                       getattr(self, "_resolve_module", None)):
            try:
                if module is not None:
                    module._release()
            except Exception:
                pass
        for pipeline in (getattr(self, "_raster_pipeline", None),
                         getattr(self, "_publish_pipeline", None),
                         getattr(self, "_finalize_pipeline", None),
                         getattr(self, "_resolve_pipeline", None)):
            try:
                if pipeline is not None:
                    pipeline._release()
            except Exception:
                pass
        for bucket in self._buckets:
            for group in bucket.get("groups", ()):
                try:
                    group._release()
                except Exception:
                    pass
        self._buckets = []
        self._planned = []
        self._planned_key = None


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
