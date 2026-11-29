"""GPU geometry upload, interleaving and the buffer ABI.

Layout of one vertex: 128 bytes, eight 16 byte ``vec4`` slots. Four UV sets
are always present even when the asset has fewer, so one pipeline serves
every asset and switching channels never needs a re-upload:

    slot    floats   bytes     meaning                 default when absent
    0       0..3     0..15     position xyz, w unused   required
    1       4..7     16..31    normal xyz, w unused     0,0,0
    2       8..11    32..47    tangent xyz + w sign     0,0,0,0
    3       12..15   48..63    color RGBA in 0..1       0,0,0,0
    4       16..19   64..79    uv0 xy, zw unused        0
    5       20..23   80..95    uv1 xy                   0
    6       24..27   96..111   uv2 xy                   0
    7       28..31   112..127  uv3 xy                   0

The slots are one ``vec4`` wide rather than tightly packed because wgpu
requires every vertex attribute offset to be a multiple of the format
alignment, and the three component float formats report an alignment of 16,
not 4: a 12 byte position immediately followed by a normal is rejected with
"the byte offset 12 into the vertex record does not meet the alignment
requirement of 16 bytes". The shaders therefore read all eight attributes
as ``vec4`` and take ``.xyz`` where only three components exist.

Tangent and color use an all zero vector (not 1) to mean "absent"; the
shaders test the length, and ``DrawParams.has_tangent`` / ``has_color``
carry the same information so a channel can be reported unavailable rather
than drawn black.

``DrawParams`` and ``FrameUniform`` are packed here so the byte layout lives
in exactly one place, mirrored by ``shaders/common.wgsl``.

``GeometryCache`` is bounded by a byte budget. Without one the cache grows with
every distinct (geometry, transform) pair a session touches, and the largest
asset fails with ``Not enough memory left`` long before the driver says so; see
the budget notes next to ``GeometryCache.DEFAULT_MAX_BYTES``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple
import os
import weakref

import numpy as np

#: float32 slots per interleaved vertex.
VERTEX_FLOATS = 32
#: bytes per interleaved vertex.
VERTEX_STRIDE = VERTEX_FLOATS * 4
#: bytes of one DrawParams record; also the storage offset granularity.
DRAW_PARAMS_SIZE = 128
#: bytes of the FrameUniform block.
FRAME_UNIFORM_SIZE = 224
#: bytes of one Material record.
MATERIAL_SIZE = 32

_UV_SLOT = 16  # first float of uv0, one vec4 slot per uv set


class GeometryUploadError(RuntimeError):
    """Raised when a geometry cannot be turned into GPU buffers."""


@dataclass
class ElementRange:
    """A contiguous run of indices that shares one material."""

    first_element: int
    count: int
    material_index: int


@dataclass
class GpuGeometry:
    """Buffers for one decoded cluster plus the per range material split."""

    cluster: int
    kind: str
    space: str
    lod_error: float
    vertex_count: int
    index_count: int
    vertex_buffer: Any
    index_buffer: Optional[Any]
    ranges: List[ElementRange]
    has_tangent: bool
    has_color: bool
    bounds: np.ndarray
    transform: np.ndarray
    #: Human readable, ASCII notes about degraded uploads (surfaced by stats).
    notes: List[str] = field(default_factory=list)
    #: Callable returning the source geometry while it is alive, or ``None``.
    #: The cache key contains ``id(geo)``, and CPython reuses an id as soon as
    #: the object dies, so an entry is only valid while this still resolves to
    #: the same object. See ``GeometryCache.upload``.
    owner: Optional[Any] = None
    #: Storage buffer of the ``(N, 24)`` float32 voxel records used by the compute
    #: backend, ``None`` for a mesh cluster. It is the same per voxel data the box
    #: expansion repeats over eight corners, which is why both backends shade a
    #: covered pixel identically.
    voxel_buffer: Optional[Any] = None
    voxel_count: int = 0
    #: Box edge length the records carry, from ``voxel._center_size``.
    voxel_size: float = 0.0
    #: Bytes this entry occupies in the device, the sum of the buffers it created.
    #: ``GeometryCache`` uses it for the byte budget; it stays correct after the
    #: buffers are destroyed, because it is an accounting figure, not a query.
    byte_size: int = 0

    @property
    def is_voxel(self) -> bool:
        return self.kind == "voxel"

    def release(self) -> None:
        """Destroy the GPU buffers. Safe to call more than once.

        Only the owner that knows no submitted command still reads these buffers
        may call this: a buffer destroyed while a submitted command references it
        aborts the process inside ``wgpuQueueSubmit`` with a Rust panic
        (``Buffer with 'atree-verts-N' label has been destroyed``), which no
        Python handler can catch. ``GeometryCache`` therefore evicts by dropping
        its own reference instead of calling this, and only ``release``/``clear``
        -- explicit caller intent at a moment the caller controls -- destroy.
        """
        for buffer in (self.vertex_buffer, self.index_buffer, self.voxel_buffer):
            if buffer is None:
                continue
            try:
                buffer.destroy()
            except Exception:
                pass
        self.vertex_buffer = None
        self.index_buffer = None
        self.voxel_buffer = None


@dataclass
class RenderItem:
    """Contract section 4 selection entry: one visible representation."""

    geo: GpuGeometry
    node: int
    cluster: int


# ---------------------------------------------------------------------------
# Vertex packing
# ---------------------------------------------------------------------------


def _zeros(geo: Any, name: str, count: int, width: int) -> np.ndarray:
    """Read an optional per vertex attribute, zero filled when absent.

    A present attribute must cover every vertex; a short one would silently
    misalign channels against positions, so it raises instead.
    """
    value = getattr(geo, name, None)
    if value is None:
        return np.zeros((count, width), np.float32)
    array = np.asarray(value, dtype=np.float32)
    if array.size == 0:
        return np.zeros((count, width), np.float32)
    if array.shape[0] != count:
        raise GeometryUploadError(
            "attribute %r has %d rows but the cluster has %d vertices"
            % (name, int(array.shape[0]), count)
        )
    array = array.reshape(count, -1)
    out = np.zeros((count, width), np.float32)
    used = min(width, array.shape[1])
    out[:, :used] = array[:, :used]
    return out


def pack_vertices(
    positions: np.ndarray,
    normals: np.ndarray,
    tangents: np.ndarray,
    colors: np.ndarray,
    uv_sets: List[np.ndarray],
) -> np.ndarray:
    """Assemble the interleaved ``(N, 32)`` float32 vertex block.

    Follows the slot table at the top of this module: position is floats
    0..2 of slot 0, normal is floats 4..6 of slot 1, and every later
    attribute keeps to its own 16 byte boundary.
    """
    count = int(positions.shape[0])
    block = np.zeros((count, VERTEX_FLOATS), np.float32)
    if count == 0:
        return block
    block[:, 0:3] = positions.reshape(count, 3)[:, :3]
    block[:, 4:7] = normals.reshape(count, 3)[:, :3]
    block[:, 8:12] = tangents.reshape(count, 4)[:, :4]
    block[:, 12:16] = colors.reshape(count, 4)[:, :4]
    for index, uv in enumerate(uv_sets[:4]):
        if uv is None:
            continue
        pairs = np.asarray(uv, dtype=np.float32).reshape(count, -1)[:, :2]
        start = _UV_SLOT + index * 4
        block[:, start:start + 2] = pairs
    return np.ascontiguousarray(block)


def vertex_attributes():
    """Return the vertex buffer attribute descriptors for the slot layout.

    Shared by every caller that builds a render pipeline so the offsets
    cannot drift from ``pack_vertices``.
    """
    return [
        {"shader_location": slot, "format": "float32x4", "offset": slot * 16}
        for slot in range(8)
    ]
#: float32 slots per voxel record: six vec4 lanes, mirrored by the ``Voxel``
#: struct in ``shaders/voxel_compute.wgsl``.
VOXEL_RECORD_FLOATS = 24
#: bytes per voxel record, also the storage alignment step (6 x 16).
VOXEL_RECORD_SIZE = VOXEL_RECORD_FLOATS * 4


def pack_voxel_records(geo: Any) -> Tuple[np.ndarray, float]:
    """Return the ``(N, 24)`` float32 per voxel records and the box side length.

    The compute backend reads these instead of an expanded mesh, so the content
    must equal what ``_expand_voxel_attributes`` writes into the eight corners of
    voxel ``i``: centre, size, normal, tangent, color and the four uv pairs. An
    absent attribute is zero filled exactly the same way, which is what makes a
    channel such as ``vertex_tangent`` agree between the two backends.

    ``(zeros, 0.0)`` is returned for a mesh cluster; callers must not upload it.
    """
    from . import voxel as voxel_module

    centers = np.asarray(getattr(geo, "positions", np.zeros((0, 3), np.float32)))
    centers = centers.reshape(-1, 3).astype(np.float32, copy=False)
    count = int(centers.shape[0])
    if getattr(geo, "kind", "mesh") != "voxel" or count == 0:
        return np.zeros((0, VOXEL_RECORD_FLOATS), np.float32), 0.0
    _positions, side = voxel_module._center_size(geo)
    normals = _zeros(geo, "normals", count, 3)
    tangents = _zeros(geo, "tangents", count, 4)
    colors = _zeros(geo, "colors", count, 4)
    uv_sets = [np.asarray(uv, np.float32).reshape(count, -1)[:, :2]
               for uv in (getattr(geo, "uv_sets", None) or [])[:4]]
    block = np.zeros((count, VOXEL_RECORD_FLOATS), np.float32)
    block[:, 0:3] = centers
    block[:, 3] = np.float32(side)
    block[:, 4:7] = normals
    block[:, 8:12] = tangents
    block[:, 12:16] = colors
    for index, pairs in enumerate(uv_sets):
        block[:, 16 + index * 2:18 + index * 2] = pairs
    return np.ascontiguousarray(block), float(side)


def _expand_voxel_attributes(geo: Any, count: int) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, List[np.ndarray]]:
    """Repeat per voxel attributes eight times to match box expansion.

    ``voxel_boxes`` guarantees voxel ``i`` owns vertices ``i*8 .. i*8+7``, so a
    plain ``np.repeat`` is the exact right mapping and no gather is needed.
    """
    from . import voxel as voxel_module

    normals = _zeros(geo, "normals", count, 3)
    tangents = _zeros(geo, "tangents", count, 4)
    colors = _zeros(geo, "colors", count, 4)
    uv_sets = [np.asarray(uv, np.float32) for uv in (getattr(geo, "uv_sets", None) or [])]
    for index, uv in enumerate(uv_sets):
        if uv.shape[0] != count:
            raise GeometryUploadError(
                "uv set %d has %d rows but the cluster has %d voxels"
                % (index, int(uv.shape[0]), count)
            )
    positions, indices = voxel_module.voxel_boxes(geo)
    voxels = int(positions.shape[0] // voxel_module.VERTS_PER_VOXEL)
    if voxels != count:
        raise GeometryUploadError(
            "voxel expansion produced %d voxels for %d centers" % (voxels, count)
        )
    normals = np.repeat(normals, voxel_module.VERTS_PER_VOXEL, axis=0)
    tangents = np.repeat(tangents, voxel_module.VERTS_PER_VOXEL, axis=0)
    colors = np.repeat(colors, voxel_module.VERTS_PER_VOXEL, axis=0)
    uv_sets = [np.repeat(uv.reshape(count, -1), voxel_module.VERTS_PER_VOXEL, axis=0)
               for uv in uv_sets]
    return positions, indices, normals, tangents, colors, uv_sets


def build_vertex_block(geo: Any) -> Tuple[np.ndarray, np.ndarray, Dict[str, Any]]:
    """Return ``(vertex_block, indices, meta)`` for a decoded ``Geometry``.

    ``vertex_block`` is the interleaved ``(V, 32)`` float32 buffer described at
    the top of this module and ``indices`` is ``(I,)`` uint32 into it. For a mesh
    cluster ``V`` is the cluster vertex count; for a voxel cluster it is eight
    times the occupied voxel count because the boxes were expanded on the CPU.
    ``meta`` records ``has_tangent`` / ``has_color`` and any degradation notes.
    """
    meta: Dict[str, Any] = {"notes": [], "has_tangent": False, "has_color": False}
    centers = np.asarray(getattr(geo, "positions", np.zeros((0, 3), np.float32)))
    centers = centers.reshape(-1, 3).astype(np.float32, copy=False)
    count = int(centers.shape[0])

    if getattr(geo, "kind", "mesh") == "voxel":
        (
            positions,
            indices,
            normals,
            tangents,
            colors,
            uv_sets,
        ) = _expand_voxel_attributes(geo, count)
    else:
        positions = centers
        indices = np.asarray(
            getattr(geo, "indices", np.zeros((0,), np.uint32)), dtype=np.uint32
        ).reshape(-1)
        normals = _zeros(geo, "normals", count, 3)
        tangents = _zeros(geo, "tangents", count, 4)
        colors = _zeros(geo, "colors", count, 4)
        uv_sets = [np.asarray(uv, np.float32) for uv in (getattr(geo, "uv_sets", None) or [])]

    if tangents.shape[0] and np.any(tangents[:, :3] != 0.0):
        meta["has_tangent"] = True
    if colors.shape[0] and np.any(colors[:, :3] != 0.0):
        meta["has_color"] = True

    indices = indices.astype(np.uint32, copy=False)
    if indices.size and int(indices.max()) >= positions.shape[0]:
        raise GeometryUploadError(
            "index %d out of range for %d vertices in cluster %s"
            % (int(indices.max()), positions.shape[0], getattr(geo, "cluster", -1))
        )

    block = pack_vertices(positions, normals, tangents, colors, uv_sets)
    return block, indices, meta


# ---------------------------------------------------------------------------
# Material ranges
# ---------------------------------------------------------------------------


def element_ranges(geo: Any, index_count: int) -> List[ElementRange]:
    """Derive contiguous ``(first_element, count, material)`` runs.

    Mesh clusters carry one material id per triangle, so an element is three
    indices. Voxel clusters carry one id per box after expansion, so an element
    is ``voxel.INDICES_PER_VOXEL`` indices. When a voxel geometry instead carries
    one id per brick there is no way to map bricks to voxels from ``Geometry``
    alone, so the cluster is drawn with material 0 and a note is recorded; this
    is the interface question raised for the contract owner.
    """
    material_ids = np.asarray(
        getattr(geo, "element_material", np.zeros((0,), np.uint32)), dtype=np.uint32
    ).reshape(-1)
    is_voxel = getattr(geo, "kind", "mesh") == "voxel"
    if is_voxel:
        from . import voxel as voxel_module
        elements = max(1, index_count // voxel_module.INDICES_PER_VOXEL)
        per_element = voxel_module.INDICES_PER_VOXEL
    else:
        elements = index_count // 3
        per_element = 3

    if material_ids.size == 0 or elements == 0:
        return [ElementRange(0, max(0, index_count), 0)]
    if material_ids.size != elements:
        note = (
            "cluster %s: element_material has %d entries for %d %s elements, "
            "drawing with material 0"
            % (
                getattr(geo, "cluster", -1),
                int(material_ids.size),
                int(elements),
                "voxel" if is_voxel else "triangle",
            )
        )
        notes = getattr(geo, "_render_notes", None)
        if notes is not None:
            notes.append(note)
        return [ElementRange(0, index_count, 0)]

    ranges: List[ElementRange] = []
    current = int(material_ids[0])
    start = 0
    for position in range(1, int(material_ids.size)):
        value = int(material_ids[position])
        if value != current:
            ranges.append(
                ElementRange(start * per_element, (position - start) * per_element, current)
            )
            current = value
            start = position
    ranges.append(
        ElementRange(
            start * per_element,
            (int(material_ids.size) - start) * per_element,
            current,
        )
    )
    return ranges


# ---------------------------------------------------------------------------
# Buffer ABI packing
# ---------------------------------------------------------------------------


def pack_draw_params(
    transform: np.ndarray,
    color: Tuple[float, float, float, float] = (1.0, 1.0, 1.0, 1.0),
    lod_error: float = 0.0,
    space: str = "part",
    two_sided: int = 0,
    material_index: int = -1,
    has_tangent: int = 0,
    has_color: int = 0,
    vertex_count: int = 0,
    index_count: int = 0,
    node: int = -1,
    cluster: int = -1,
) -> np.ndarray:
    """Pack one ``DrawParams`` record as ``(32,)`` float32.

    ``transform`` uses the usual column vector convention, world = M @ p. WGSL
    reads a mat4x4 column first, so the transpose is uploaded and the shader can
    write ``Draw.transform * vec4(p, 1.0)``.
    """
    matrix = np.asarray(transform, dtype=np.float32)
    if matrix.shape != (4, 4):
        raise GeometryUploadError(
            "draw transform must be (4,4), got %s" % (matrix.shape,)
        )
    block = np.zeros(VERTEX_FLOATS, np.float32)
    block[0:16] = matrix.T.reshape(-1)
    block[16:20] = np.asarray(color, np.float32)
    view = block.view(np.uint32)
    view[20] = int(np.float32(lod_error).view(np.uint32))
    view[21] = 1 if str(space) == "assembly" else 0
    view[22] = int(two_sided) & 0xFFFFFFFF
    view[23] = np.int32(material_index).astype(np.uint32)
    view[24] = int(has_tangent) & 1
    view[25] = int(has_color) & 1
    view[26] = int(vertex_count) & 0xFFFFFFFF
    view[27] = int(index_count) & 0xFFFFFFFF
    view[28] = np.int32(node).astype(np.uint32)
    view[29] = np.int32(cluster).astype(np.uint32)
    return block


def pack_frame_uniform(
    view: np.ndarray,
    proj: np.ndarray,
    eye: np.ndarray,
    channel: int,
    srgb_target: int,
    alpha_clip: float,
    two_sided: int = 0,
    mip: int = 0,
    color_mode: int = 0,
    light_dir: Tuple[float, float, float] = (0.466, 0.744, 0.478),
    light_color: Tuple[float, float, float] = (0.82, 0.82, 0.78),
    ambient: Tuple[float, float, float] = (0.28, 0.28, 0.30),
) -> np.ndarray:
    """Pack the ``(56,)`` float32 frame uniform described by ``FrameUniform``."""
    view_m = np.asarray(view, np.float32)
    proj_m = np.asarray(proj, np.float32)
    if view_m.shape != (4, 4) or proj_m.shape != (4, 4):
        raise GeometryUploadError("view and proj must both be (4,4)")
    block = np.zeros(FRAME_UNIFORM_SIZE // 4, np.float32)
    block[0:16] = view_m.T.reshape(-1)
    block[16:32] = proj_m.T.reshape(-1)
    eye_v = np.zeros(4, np.float32)
    eye_v[:3] = np.asarray(eye, np.float32).reshape(-1)[:3]
    block[32:36] = eye_v
    direction = np.asarray(light_dir, np.float32).reshape(-1)[:3]
    length = float(np.linalg.norm(direction)) or 1.0
    block[36:39] = direction / length
    block[39] = 0.0
    block[40:43] = np.asarray(light_color, np.float32).reshape(-1)[:3]
    block[43] = 0.0
    block[44:47] = np.asarray(ambient, np.float32).reshape(-1)[:3]
    block[47] = 0.0
    ints = block.view(np.uint32)
    ints[48] = int(channel) & 0xFFFFFFFF
    ints[49] = int(srgb_target) & 1
    ints[50] = int(mip) & 0xFFFFFFFF
    ints[51] = int(two_sided) & 1
    block[52] = np.float32(alpha_clip)
    # Slot 53 is the vertex color sub mode: 0 raw, 1 semantic (alpha is the
    # voxel builder NDF anisotropy). It was a pad word in the first draft.
    ints[53] = int(color_mode) & 0xFFFFFFFF
    return block


def pack_material(
    base_color: Tuple[float, float, float, float],
    alpha_clip: float,
    has_base_color_map: int,
    has_normal_map: int,
    two_sided: int = 0,
) -> np.ndarray:
    """Pack one ``(8,)`` float32 ``Material`` record."""
    block = np.zeros(MATERIAL_SIZE // 4, np.float32)
    block[0:4] = np.asarray(base_color, np.float32).reshape(-1)[:4]
    block[4] = np.float32(alpha_clip)
    ints = block.view(np.uint32)
    ints[5] = int(has_base_color_map) & 1
    ints[6] = int(has_normal_map) & 1
    ints[7] = int(two_sided) & 1
    return block


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------


def _owner(geo: Any) -> Any:
    """A no-argument callable that resolves back to ``geo`` while it is alive.

    A weak reference is preferred so the cache never keeps a decoded geometry
    alive. Objects that refuse weak references (a plain dict, for instance) fall
    back to a strong closure, which is the lesser evil compared with losing the
    identity check that keeps recycled ``id()`` values apart.
    """
    try:
        return weakref.ref(geo)
    except TypeError:
        return lambda: geo


class GeometryCache:
    """Turns decoded ``Geometry`` objects into GPU buffers, once per cluster.

    Keyed on the geometry identity and the transform bytes so the same cluster
    shown at two part transforms produces two independent ``GpuGeometry``
    objects. Uploads are deduplicated while the same object is still referenced
    by the active item list. Every entry also keeps a weak reference to its
    source, because ``id()`` alone is not a stable key: CPython hands the same
    address to the next object after the old one is collected, and the cache
    would otherwise serve one geometry's buffers to another.

    The byte budget bounds how much device memory that identity map may hold.
    An asset's representation set is far larger than any usable selection
    history: measured on the biggest tree in the test corpus (2361 nodes, 1237
    clusters), one uploaded node averages 10.5 MiB of buffers, a 256 node
    selection already costs 2.1 GiB, and an unbounded cache was still holding
    6.5 GiB after 638 of those 2361 nodes when the device started refusing new
    buffers with ``GPUValidationError: Not enough memory left``. Extrapolated
    over every node of that asset that is about 24 GiB. Eviction is LRU by
    insertion order, which is the order the user touched the geometry in.
    """

    #: Default device bytes one cache may hold before it retires old entries.
    #: One GiB keeps roughly a hundred clicks of the largest tree resident while
    #: staying inside the memory a shared laptop GPU has to spare. A negative
    #: budget means "no bound", which is what the audit measured the failure of.
    DEFAULT_MAX_BYTES = 1 << 30

    def __init__(self, device: Any, max_bytes: Optional[int] = None) -> None:
        self._device = device
        self._entries: Dict[Tuple[int, bytes], GpuGeometry] = {}
        self._stats = {
            "uploads": 0,
            "hits": 0,
            "stale": 0,
            "vertex_bytes": 0,
            "index_bytes": 0,
            "evicted": 0,
            "evicted_bytes": 0,
        }
        self._live_bytes = 0
        self._max_bytes = self._resolve_max_bytes(max_bytes)

    @classmethod
    def _resolve_max_bytes(cls, max_bytes: Optional[int]) -> Optional[int]:
        """Turn the argument and the environment override into a byte ceiling.

        Precedence is argument, then ``ATREEVIEWER_GPU_CACHE_BYTES``, then
        ``DEFAULT_MAX_BYTES``. The value is bytes; a negative number unbounds the
        cache so a benchmark can reproduce the old behaviour.
        """
        if max_bytes is None:
            raw = str(os.environ.get("ATREEVIEWER_GPU_CACHE_BYTES", "")).strip()
            if raw:
                try:
                    max_bytes = int(raw, 0)
                except ValueError:
                    max_bytes = None
        if max_bytes is None:
            max_bytes = cls.DEFAULT_MAX_BYTES
        value = int(max_bytes)
        return None if value < 0 else max(0, value)

    @property
    def device(self) -> Any:
        return self._device

    @property
    def max_bytes(self) -> Optional[int]:
        """Byte ceiling in force, or ``None`` when the cache is unbounded."""
        return self._max_bytes

    @property
    def live_bytes(self) -> int:
        """Bytes held by the entries currently in the cache."""
        return self._live_bytes

    def stats(self) -> Dict[str, int]:
        """Counters plus the live entry count, for the CLI stats command."""
        out = dict(self._stats)
        out["entries"] = len(self._entries)
        out["live_bytes"] = self._live_bytes
        out["max_bytes"] = -1 if self._max_bytes is None else self._max_bytes
        return out

    def _touch(self, key: Tuple[int, bytes]) -> None:
        """Move an existing key to the most recent end of the insertion order."""
        entry = self._entries.pop(key)
        self._entries[key] = entry

    def _evict(self, protect_newest: bool = False) -> int:
        """Retire least recently used entries until the byte budget is met.

        Returns how many entries were retired. ``protect_newest`` keeps the entry
        the caller just uploaded resident even when it alone is larger than the
        budget, because the alternative is evicting the selection the user is
        looking at before it can be drawn.

        Retiring means dropping the cache's reference only; the buffers are not
        destroyed here. That is deliberate and measured: destroying a buffer a
        submitted command still references aborts the process inside
        ``wgpuQueueSubmit`` with an uncatchable Rust panic. The entry is reclaimed
        when the last holder lets it go, so an in-flight frame finishes drawing it.
        """
        if self._max_bytes is None:
            return 0
        newest = None  # type: Optional[Tuple[int, bytes]]
        if protect_newest and self._entries:
            newest = next(reversed(self._entries))
        retired = 0
        while self._live_bytes > self._max_bytes:
            victim = None
            # Insertion order is the use order, so the first key that is not the
            # protected one is the least recently used one.
            for key in self._entries:
                if key == newest:
                    continue
                victim = key
                break
            if victim is None:
                break
            entry = self._entries.pop(victim)
            self._live_bytes -= entry.byte_size
            self._stats["evicted"] += 1
            self._stats["evicted_bytes"] += entry.byte_size
            retired += 1
        return retired

    def upload(self, geo: Any, transform: np.ndarray) -> GpuGeometry:
        """Return the ``GpuGeometry`` for ``geo`` at ``transform``.

        The key holds ``id(geo)``, which CPython recycles once an object dies,
        so a hit is only accepted when the stored owner still resolves to this
        exact object. Without that check a short lived geometry would inherit
        the buffers of an unrelated cluster that happened to use the same id.

        A new entry is placed at the most recent end of the LRU order and may
        retire older entries to stay inside the byte budget; a hit only refreshes
        the order, because the budget was already satisfied. A device that
        refuses the allocation raises out of this method before the entry is
        stored, so ``live_bytes`` never counts buffers the cache does not own.
        The buffers made before the failure are only held by this frame, and
        wgpu-py releases them once the exception's traceback is cleared.
        """
        matrix = np.ascontiguousarray(np.asarray(transform, np.float32).reshape(4, 4))
        key = (id(geo), matrix.tobytes())
        hit = self._entries.get(key)
        if hit is not None and hit.owner is not None and hit.owner() is not geo:
            self._entries.pop(key, None)
            self._live_bytes -= hit.byte_size
            hit.release()
            self._stats["stale"] += 1
            hit = None
        if hit is not None:
            self._stats["hits"] += 1
            self._touch(key)
            return hit

        block, indices, meta = build_vertex_block(geo)
        device = self._device
        vertex_buffer = None
        if block.shape[0]:
            vertex_buffer = device.create_buffer(
                label="atree-verts-%s" % getattr(geo, "cluster", -1),
                size=max(4, int(block.nbytes)),
                usage=wgpu_buffer_usage("VERTEX", "COPY_DST"),
            )
            device.queue.write_buffer(vertex_buffer, 0, block.tobytes())

        index_buffer = None
        if indices.size:
            index_buffer = device.create_buffer(
                label="atree-index-%s" % getattr(geo, "cluster", -1),
                size=max(4, int(indices.nbytes)),
                usage=wgpu_buffer_usage("INDEX", "COPY_DST"),
            )
            device.queue.write_buffer(index_buffer, 0, indices.tobytes())

        notes = list(meta["notes"])
        voxel_buffer = None
        voxel_count = 0
        voxel_size = 0.0
        if str(getattr(geo, "kind", "mesh")) == "voxel" and block.shape[0]:
            records, voxel_size = pack_voxel_records(geo)
            voxel_count = int(records.shape[0])
            if voxel_count:
                voxel_buffer = device.create_buffer(
                    label="atree-voxels-%s" % getattr(geo, "cluster", -1),
                    size=max(16, int(records.nbytes)),
                    usage=wgpu_buffer_usage("STORAGE", "COPY_DST"),
                )
                device.queue.write_buffer(voxel_buffer, 0, records.tobytes())
                self._stats["voxel_bytes"] = (
                    self._stats.get("voxel_bytes", 0) + int(records.nbytes)
                )
        # element_ranges may append a note through this side channel.
        geo_notes: List[str] = []
        try:
            setattr(geo, "_render_notes", geo_notes)
            ranges = element_ranges(geo, int(indices.size))
        finally:
            try:
                delattr(geo, "_render_notes")
            except AttributeError:
                pass
        notes.extend(geo_notes)

        bounds = np.asarray(getattr(geo, "bounds", np.zeros((2, 3), np.float32)), np.float32)
        # Exact allocation sizes, the same expressions used at create_buffer time,
        # so the budget tracks what the device actually holds and not an estimate.
        byte_size = 0
        if vertex_buffer is not None:
            byte_size += max(4, int(block.nbytes))
        if index_buffer is not None:
            byte_size += max(4, int(indices.nbytes))
        if voxel_buffer is not None:
            byte_size += max(16, int(records.nbytes))
        entry = GpuGeometry(
            cluster=int(getattr(geo, "cluster", -1)),
            kind=str(getattr(geo, "kind", "mesh")),
            space=str(getattr(geo, "space", "part")),
            lod_error=float(getattr(geo, "lod_error", 0.0) or 0.0),
            vertex_count=int(block.shape[0]),
            index_count=int(indices.size),
            vertex_buffer=vertex_buffer,
            index_buffer=index_buffer,
            ranges=ranges,
            has_tangent=bool(meta["has_tangent"]),
            has_color=bool(meta["has_color"]),
            bounds=bounds.reshape(2, 3) if bounds.size == 6 else np.zeros((2, 3), np.float32),
            transform=matrix,
            notes=notes,
            owner=_owner(geo),
            voxel_buffer=voxel_buffer,
            voxel_count=voxel_count,
            voxel_size=voxel_size,
            byte_size=byte_size,
        )
        self._entries[key] = entry
        self._live_bytes += byte_size
        self._stats["uploads"] += 1
        self._stats["vertex_bytes"] += int(block.nbytes)
        self._stats["index_bytes"] += int(indices.nbytes)
        self._evict(protect_newest=True)
        return entry

    def release(self, geo: Any, transform: Optional[np.ndarray] = None) -> None:
        """Drop one cache entry and destroy its buffers."""
        if transform is None:
            wanted = None
            matrix = None
        else:
            matrix = np.ascontiguousarray(np.asarray(transform, np.float32).reshape(4, 4))
            wanted = matrix.tobytes()
        keys = []
        for key, entry in self._entries.items():
            if key[0] != id(geo):
                continue
            if wanted is not None and key[1] != wanted:
                continue
            # Same guard as upload: an id can be recycled, and the buffers then
            # belong to whoever took over the address.
            if entry.owner is not None and entry.owner() is not geo:
                continue
            keys.append(key)
        for key in keys:
            entry = self._entries.pop(key, None)
            if entry is not None:
                self._live_bytes -= entry.byte_size
                entry.release()

    def clear(self) -> None:
        """Destroy every cached buffer. The cache stays usable afterwards."""
        for entry in self._entries.values():
            entry.release()
        self._entries.clear()
        self._live_bytes = 0

    def __len__(self) -> int:
        return len(self._entries)


def wgpu_buffer_usage(*names: str) -> int:
    """OR of ``BufferUsage`` bits, without importing wgpu at module import time.

    Every buffer this module creates is filled with ``queue.write_buffer``, so
    the caller must always ask for ``COPY_DST`` alongside ``VERTEX`` or
    ``INDEX``; leaving it out is a validation error at the first write, not at
    buffer creation.
    """
    import wgpu

    value = 0
    for name in names:
        value |= int(getattr(wgpu.BufferUsage, name))
    return value


def transform_for(resource: Any, node: int, cluster: int) -> np.ndarray:
    """Resolve the 4x4 model matrix a draw needs for one representation.

    ``part`` space clusters are placed by their node transform. ``assembly``
    space clusters (BVH voxel proxies) are already in world coordinates and
    taking their node transform would apply the instance matrix twice, so they
    always get the identity. The rule lives here so callers cannot get it wrong.
    """
    space = "part"
    try:
        space = str(resource.cluster_space(cluster))
    except Exception:
        space = "part"
    if space == "assembly":
        return np.eye(4, dtype=np.float32)
    matrix = np.eye(4, dtype=np.float32)
    try:
        value = resource.node_transform(node)
    except Exception:
        return matrix
    if value is None:
        return matrix
    array = np.asarray(value, np.float32)
    if array.shape == (4, 4):
        return np.ascontiguousarray(array)
    if array.shape == (3, 4):
        matrix[:3, :] = array
        matrix[3, 3] = 1.0
        return matrix
    raise GeometryUploadError(
        "node_transform returned %s, expected (4,4) or (3,4)" % (array.shape,)
    )
