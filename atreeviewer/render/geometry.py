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

``DrawParams``, ``FrameUniform`` and ``Material`` are packed here so the byte
layout lives in exactly one place, mirrored by ``shaders/common.wgsl``. The
``Material`` record is a field table (:data:`MATERIAL_SLOTS`) rather than a tight
struct because a Megaplant material has thirty sliders and the shader reads the
same slots in the same order.

``GeometryCache`` is bounded by a byte budget. Without one the cache grows with
every distinct (geometry, transform) pair a session touches, and the largest
asset fails with ``Not enough memory left`` long before the driver says so; see
the budget notes next to ``GeometryCache.DEFAULT_MAX_BYTES``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Tuple
import os
import weakref

import numpy as np

#: float32 slots per interleaved vertex.
VERTEX_FLOATS = 32
#: bytes per interleaved vertex.
VERTEX_STRIDE = VERTEX_FLOATS * 4
#: bytes of one DrawParams record; also the storage offset granularity.
DRAW_PARAMS_SIZE = 128
#: What a draw's vertex colour A lane holds, into ``DrawParams.color_a_data``.
#:
#: Only the first is an opacity. The two payloads are what the Megaplant builder
#: spends the lane on for a voxel record, and which one it spent it on is the
#: asset's ``voxel_ndf`` header field: anisotropy when it is set, coverage when
#: it is not. The shader needs the difference because a low anisotropy is
#: evidence that the stored axis is the surface normal, while the same value as
#: coverage says nothing about the normal -- reading the wrong one as the other
#: would rewrite every normal of an asset built without the distribution.
#: Mirrors the ``A_DATA_*`` constants in ``shaders/common.wgsl``.
COLOR_A_OPACITY = 0
COLOR_A_COVERAGE = 1
COLOR_A_ANISOTROPY = 2
#: bytes of the FrameUniform block.
FRAME_UNIFORM_SIZE = 224
#: bytes of one Material record.
#:
#: 256 bytes, sixteen ``vec4`` slots, because a Megaplant material carries about
#: thirty scalars and the old 32 byte record could only hold an albedo, a clip
#: threshold and three flags. The layout is :data:`MATERIAL_SLOTS` here and the
#: ``Material`` struct in ``shaders/common.wgsl``, and the slots past the last
#: named one are zeroed padding so the record can grow without moving the rest.
MATERIAL_SIZE = 256
#: float32 count of one Material record.
MATERIAL_FLOATS = MATERIAL_SIZE // 4

#: ``parameter name -> float index`` of the packed record. ``shaders/common.wgsl``
#: reads the same floats out of the same slots, so this table and that struct are
#: one ABI expressed twice. ``specular`` is the trunk multiplier and
#: ``specular_factor`` the standard model's finished value: they are different
#: quantities that share a UI label, not two spellings of one field. The two
#: three-component controls are spread over their own ``vec4``, so a component is
#: spelled ``base_color_controls.0``; ``pack_material`` accepts the whole tuple too.
MATERIAL_ALPHA_CLIP_INDEX = 4
MATERIAL_SLOTS = {
    "metallic": 5,
    "roughness": 6,
    "specular_factor": 7,
    "base_color_controls.0": 8,
    "base_color_controls.1": 9,
    "base_color_controls.2": 10,
    "translucency_controls.0": 12,
    "translucency_controls.1": 13,
    "translucency_controls.2": 14,
    "normal_strength": 16,
    "roughness_contrast": 17,
    "roughness_leaves_strength": 18,
    "roughness_seeds_strength": 19,
    "specular_leaves": 20,
    "specular_seeds": 21,
    "specular_max": 22,
    "translucency_mask_threshold": 23,
    "roughness_strength": 24,
    "roughness_ao": 25,
    "specular": 26,
    "specular_ao": 27,
    "ao_strength": 28,
}
#: Integer fields live in the ``vec4`` after ``ao_strength`` and are read with a
#: bitcast, so a model id costs no extra slot.
MATERIAL_FLAGS_INDEX = 29
MATERIAL_MODEL_INDEX = 30
#: ``name -> default``, mirroring the ``ParamSpec`` defaults in
#: ``core.materials.PARAM_SPEC``. The render layer keeps no runtime import of core,
#: so the two tables are asserted equal in ``tests/test_render_channels.py`` the same
#: way ``DEFAULT_ALPHA_CLIP`` is. A parameter a caller does not send keeps its default
#: rather than reading as ``0``, which for ``specular`` or ``ao_strength`` would
#: silently delete the effect instead of meaning "not written".
MATERIAL_DEFAULTS = {
    "metallic": 0.0,
    "roughness": 0.5,
    "specular_factor": 0.5,
    "base_color_controls.0": 1.0,
    "base_color_controls.1": 1.0,
    "base_color_controls.2": 1.0,
    "translucency_controls.0": 1.0,
    "translucency_controls.1": 1.0,
    "translucency_controls.2": 1.0,
    "normal_strength": 1.0,
    "roughness_contrast": 1.0,
    "roughness_leaves_strength": 1.0,
    "roughness_seeds_strength": 1.0,
    "specular_leaves": 0.5,
    "specular_seeds": 0.5,
    "specular_max": 1.0,
    "translucency_mask_threshold": 0.0,
    "roughness_strength": 1.0,
    "roughness_ao": 0.0,
    "specular": 1.0,
    "specular_ao": 0.0,
    "ao_strength": 1.0,
}

#: ``core.materials`` model id -> the integer ``shaders/common.wgsl`` switches on.
#: The short spellings are accepted too: a hand written table row says ``leaves``,
#: and ``core.materials._clean_model`` already resolves it, so the packer must not
#: quietly downgrade it to the standard model on the way to the GPU.
MODEL_STANDARD = 0
MODEL_LEAVES = 1
MODEL_TRUNK = 2
MODEL_CODES = {
    "standard": MODEL_STANDARD,
    "megaplant_leaves": MODEL_LEAVES,
    "leaves": MODEL_LEAVES,
    "foliage": MODEL_LEAVES,
    "megaplant_trunk": MODEL_TRUNK,
    "trunk": MODEL_TRUNK,
    "bark": MODEL_TRUNK,
}
#: Bits of ``Material.flags``. ``shaders/common.wgsl`` tests the same numbers.
FLAG_TWO_SIDED = 1
FLAG_BASE_COLOR_MAP = 2
FLAG_NORMAL_MAP = 4
#: Value packed into ``Material.alpha_clip`` when the material row declares no
#: threshold. ``0.0`` is a legal user value ("discard no fragments"), so it cannot
#: double as "unset": ``shaders/common.wgsl`` reads a negative threshold as the
#: inherit-frame case. A negative sentinel costs no extra struct field, and the
#: legal range ``[0, 1]`` from ``core.materials.ALPHA_CLIP_MIN/MAX`` never collides
#: with it.
ALPHA_CLIP_UNSET = -1.0

_UV_SLOT = 16  # first float of uv0, one vec4 slot per uv set
#: First float of the ``uv1`` slot, which a voxel cluster with no second uv set lends
#: to the lattice surface plane. ``voxel.wgsl`` reads it as a vec4, so all four floats
#: are usable, and the compute record mirrors the same values across its uv1 and uv2
#: pairs. See ``pack_voxel_records``.
_PLANE_SLOT = _UV_SLOT + 4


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
    #: The asset's ``voxel_ndf`` header field, copied off the decoded record so a
    #: draw can say which payload its colour A lane carries. 0 for a mesh, whose
    #: lane is the imported vertex alpha.
    voxel_ndf: int = 0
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
            # Deliberate: the guard stays per buffer, and it is not decoration.
            # Measured on wgpu-py 0.33.0 (native): ``destroy()`` twice is a silent
            # no-op and ``destroy()`` while mapped is fine, but the calls a teardown
            # sits next to are not -- ``unmap()`` on a buffer that is not currently
            # mapped raises ``RuntimeError("Can only unmap a buffer if its currently
            # mapped.")``, ``unmap()`` or ``map_sync()`` after ``destroy()`` raises
            # ``GPUValidationError``, and there is no ``destroyed`` attribute to test
            # first. So a teardown that raises part way through this loop leaves
            # ``vertex_buffer`` pointing at a destroyed buffer while the entry still
            # reads as uploaded, and the next frame that names it in a submit aborts
            # the process inside ``wgpuQueueSubmit`` -- the uncatchable panic above.
            # Dropping this ``except`` trades a swallowed cleanup error for a crash.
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


def _as_rows(value: Any, count: int, width: int) -> np.ndarray:
    """Shape an attribute handed in by a caller, with the same row check as ``_zeros``.

    The signed normal array comes from ``voxel.signed_axes`` rather than from the geometry, so
    it needs the same guard: a short array would misalign every channel against the positions.
    """
    array = np.asarray(value, dtype=np.float32)
    if array.shape[0] != count:
        raise GeometryUploadError(
            "supplied attribute has %d rows but the cluster has %d vertices"
            % (int(array.shape[0]), count)
        )
    array = array.reshape(count, -1)
    out = np.zeros((count, width), np.float32)
    used = min(width, array.shape[1])
    out[:, :used] = array[:, :used]
    return out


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


def pack_voxel_records(geo: Any, plane: Any = None,
                       normals: Any = None) -> Tuple[np.ndarray, float]:
    """Return the ``(N, 24)`` float32 per voxel records and the box side length.

    The compute backend reads these instead of an expanded mesh, so the content
    must equal what ``_expand_voxel_attributes`` writes into the eight corners of
    voxel ``i``: centre, size, normal, tangent, color and the four uv pairs. An
    absent attribute is zero filled exactly the same way, which is what makes a
    channel such as ``vertex_tangent`` agree between the two backends.

    The lattice surface plane goes in the ``uv1`` and ``uv2`` pairs of a cluster
    that ships at most one uv set (see ``_plane_slot_free``), laid out as
    ``(x, y | z)`` with the defined flag in ``normal.w``, which no channel reads. The
    hardware path puts the same four floats in the ``uv1`` slot, where the flag is the
    slot's own padding, so the pair the backend consistency channel compares is the
    plane in both and the uv pairs the record cannot spare are left alone.

    ``(zeros, 0.0)`` is returned for a mesh cluster; callers must not upload it.
    """
    from . import voxel as voxel_module

    centers = np.asarray(getattr(geo, "positions", np.zeros((0, 3), np.float32)))
    centers = centers.reshape(-1, 3).astype(np.float32, copy=False)
    count = int(centers.shape[0])
    if getattr(geo, "kind", "mesh") != "voxel" or count == 0:
        return np.zeros((0, VOXEL_RECORD_FLOATS), np.float32), 0.0
    _positions, side = voxel_module._center_size(geo)
    # ``normals`` may arrive already signed by the source mesh from ``GeometryCache.upload``.
    # Both backends have to read the same array, or the two voxel paths disagree on which
    # side of a leaf faces the camera.
    normals = _as_rows(normals, count, 3) if normals is not None else _zeros(geo, "normals", count, 3)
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
    if _plane_slot_free(geo):
        dirs, defined = _plane_payload(geo, plane)
        block[:, 18:20] = dirs[:, :2]
        block[:, 20] = dirs[:, 2]
        # The hardware path flags the plane with the fourth component of its uv1 slot,
        # which is padding in a vec4 lane and so reads zero whenever the plane is not
        # there. This record packs uv sets end to end with no padding: a cluster with
        # three of them fills float 21 with a real texture coordinate, and the compute
        # backend lighting voxels by that is a 123 level disagreement on a four uv
        # fixture. The flag rides normal.w instead, the one float no channel reads.
        block[:, 7] = defined[:, 0]
    return np.ascontiguousarray(block), float(side)


def _plane_slot_free(geo: Any) -> bool:
    """True when the uv lanes the plane needs are unused by this cluster.

    A cluster with two or more uv sets has a real ``uv1``, and the uv channel shows
    it; overwriting it to carry a plane would make that channel lie about the asset.
    Such a cluster keeps the stored axis, which is what the shader does when the
    plane lane reads zero. Measured on the shipped corpus: every voxel cluster in
    asset A ships a single uv set, so this costs nothing there.
    """
    return len(getattr(geo, "uv_sets", None) or []) <= 1


def _plane_payload(geo: Any, plane: Any) -> Tuple[np.ndarray, np.ndarray]:
    """The per voxel ``(direction, defined)`` pair, computed unless handed over.

    ``GeometryCache.upload`` passes it in because both backends of one cluster need
    the same fit and the fit is a neighbourhood gather over every degenerate voxel:
    measured at 152 ms for a 37798 voxel cluster and 377 ms for 87587. A direct
    caller gets the same answer for the cost of computing it.
    """
    from . import voxel as voxel_module

    if plane is None:
        plane = voxel_module.surface_planes(geo)
    return plane[0].reshape(-1, 3), plane[1].reshape(-1, 1)


def _expand_voxel_attributes(geo: Any, count: int, normals: Any = None
                             ) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, List[np.ndarray]]:
    """Repeat per voxel attributes eight times to match box expansion.

    ``voxel_boxes`` guarantees voxel ``i`` owns vertices ``i*8 .. i*8+7``, so a
    plain ``np.repeat`` is the exact right mapping and no gather is needed.
    """
    from . import voxel as voxel_module

    normals = _as_rows(normals, count, 3) if normals is not None else _zeros(geo, "normals", count, 3)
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


def source_surface(res: Any, node: Any, geo: Any) -> Optional[Tuple[np.ndarray, ...]]:
    """Return the node's mesh triangles ``(centres, normals, areas)`` in ``geo``'s space, or None.

    A leaf node carries one mesh cluster and the voxel ladder that replaces it at a distance,
    so the mesh is the surface the voxels were sampled from. Asked of the shipped asset it
    answers 88 percent of the voxels and, measured against the triangles inside each voxel box,
    a degenerate voxel's transferred direction lands at 10.8 degrees while the best the lattice
    can do everywhere is 52 and the stored axis is 90 off by construction. It also carries a
    sign, which nothing else about a voxel does: two fifths of the solid voxels store a normal
    pointing into the leaf, and that is the part of the mismatch that moves when the camera does.

    The third lane is the triangle's own area, which the transfer needs as a weight: a coarse
    voxel holds hundreds of triangles and the median one on this asset is 1.7e-6 of a unit
    square while the largest is seventy times that, so counting them equally lets slivers at
    the edge of a fold outvote the facet the voxel actually covers.

    Returns None when there is no mesh for the node, no transform, or a mesh with no triangles.
    The degenerate cases matter here because a cluster of a non leaf node, or a geometry built
    without a resource, has to fall back to the lattice fit rather than lose its normals.
    """
    if res is None or geo is None or node is None:
        return None
    if str(getattr(geo, "kind", "mesh")) != "voxel":
        return None
    try:
        mesh_cluster = int(res.node_mesh_cluster(int(node)))
    except (AttributeError, TypeError, ValueError, KeyError, IndexError):
        return None
    if mesh_cluster < 0:
        return None
    cache = getattr(res, "_geometry_cache", None)
    # Decoding a cluster hands back a float array per vertex and the resource keeps every one
    # it has ever handed back. For a node that is drawn as voxels the mesh is exactly the thing
    # the ladder was made to avoid loading, and asking for it here -- once per leaf in view --
    # would keep it resident for the rest of the session. If nothing else wanted it, put it back
    # the way it was found: the triangles below are all the transfer ever needs.
    borrowed = isinstance(cache, dict) and mesh_cluster not in cache
    try:
        mgeo = res.geometry(mesh_cluster)
        tri = np.asarray(getattr(mgeo, "indices", None), np.int64).reshape(-1, 3)
        pos = np.asarray(getattr(mgeo, "positions", None), np.float64).reshape(-1, 3)
        nrm = np.asarray(getattr(mgeo, "normals", None), np.float64).reshape(-1, 3)
    except (AttributeError, TypeError, ValueError):
        return None
    if tri.size == 0 or pos.size == 0:
        return None
    to_mesh = transform_for(res, int(node), mesh_cluster)
    to_voxel = transform_for(res, int(node), int(getattr(geo, "cluster", -1)))
    if to_mesh is None or to_voxel is None:
        return None
    rel = np.linalg.inv(np.asarray(to_voxel, np.float64)) @ np.asarray(to_mesh, np.float64)
    rot = rel[:3, :3]
    corner = pos[tri] @ rot.T + rel[:3, 3]
    centres = corner.mean(axis=1)
    span = np.cross(corner[:, 1] - corner[:, 0], corner[:, 2] - corner[:, 0])
    area = 0.5 * np.linalg.norm(span, axis=1)
    try:
        # Normals are not points: a non uniform scale in either transform means the direction
        # has to go by the inverse transpose to stay perpendicular to the surface.
        normals = nrm[tri].mean(axis=1) @ np.linalg.inv(rot).T
    except np.linalg.LinAlgError:
        return None
    normals = normals / np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1e-12)
    keep = (np.isfinite(centres).all(axis=1) & np.isfinite(normals).all(axis=1)
            & np.isfinite(area))
    out = None
    if bool(keep.any()):
        out = (centres[keep].astype(np.float32), normals[keep].astype(np.float32),
               area[keep].astype(np.float32))
    if borrowed:
        cache.pop(mesh_cluster, None)
    return out


def build_vertex_block(
    geo: Any, plane: Any = None, normals: Any = None
) -> Tuple[np.ndarray, np.ndarray, Dict[str, Any]]:
    """Return ``(vertex_block, indices, meta)`` for a decoded ``Geometry``.

    ``vertex_block`` is the interleaved ``(V, 32)`` float32 buffer described at
    the top of this module and ``indices`` is ``(I,)`` uint32 into it. For a mesh
    cluster ``V`` is the cluster vertex count; for a voxel cluster it is eight
    times the occupied voxel count because the boxes were expanded on the CPU.
    ``meta`` records ``has_tangent`` / ``has_color`` and any degradation notes.

    For a voxel cluster the ``uv1`` slot carries the lattice surface plane,
    ``(x, y, z, defined)``, repeated over the eight corners of its voxel, whenever
    the cluster ships no second uv set. ``voxel.wgsl`` reads that slot as the plane
    and not as texture coordinates; see ``pack_voxel_records`` for the mirror of the
    same four floats on the compute path.
    """
    from . import voxel as voxel_module

    meta: Dict[str, Any] = {"notes": [], "has_tangent": False, "has_color": False}
    centers = np.asarray(getattr(geo, "positions", np.zeros((0, 3), np.float32)))
    centers = centers.reshape(-1, 3).astype(np.float32, copy=False)
    count = int(centers.shape[0])
    is_voxel = getattr(geo, "kind", "mesh") == "voxel"

    if is_voxel:
        (
            positions,
            indices,
            normals,
            tangents,
            colors,
            uv_sets,
        ) = _expand_voxel_attributes(geo, count, normals)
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
    if is_voxel and _plane_slot_free(geo) and block.shape[0]:
        dirs, defined = _plane_payload(geo, plane)
        payload = np.concatenate([dirs, defined], axis=1)
        block[:, _PLANE_SLOT:_PLANE_SLOT + 4] = np.repeat(
            payload, voxel_module.VERTS_PER_VOXEL, axis=0
        )
    return block, indices, meta


# ---------------------------------------------------------------------------
# Material ranges
# ---------------------------------------------------------------------------


def _voxel_element_material(
    geo: Any, per_brick: np.ndarray, elements: int
) -> np.ndarray:
    """Expand a per brick material column to one id per expanded box.

    ``core.model.Geometry`` documents ``element_material`` as "per triangle for
    mesh and per brick for voxels", while the voxel path draws one box per
    occupied voxel, so the column has to be expanded before ranges can be cut.
    Two descriptions of the brick layout are accepted, most specific first:

    * ``voxel_brick_index``: one row of ``brick_counts`` per voxel, in the order
      of ``positions``. This is the mapping the asset itself declares.
    * ``brick_counts``: one occupancy count per brick in stored order, expanded
      with ``np.repeat``.

    Both were measured element for element against every voxel cluster of the two
    reference assets (1230 clusters, 1574331 voxels in A; 164 clusters, 198670
    voxels in D) and they agree everywhere.

    A cluster that carries neither is a shape this layer may not guess through:
    falling back to material 0 would paint the whole cluster in one colour and
    take away the per material control contract 5.1 and 5.2 promise, so it raises
    and the caller reports the reason instead.
    """
    cluster = getattr(geo, "cluster", -1)
    index = getattr(geo, "voxel_brick_index", None)
    if index is not None:
        rows = np.asarray(index, np.int64).reshape(-1)
        if rows.size == elements and rows.size:
            if int(rows.min()) >= 0 and int(rows.max()) < int(per_brick.size):
                return per_brick[rows]
    counts = getattr(geo, "brick_counts", None)
    if counts is not None:
        occupancy = np.asarray(counts, np.int64).reshape(-1)
        if (
            occupancy.size == int(per_brick.size)
            and int(occupancy.sum()) == elements
            and int(occupancy.min(initial=0)) >= 0
        ):
            return np.repeat(per_brick, occupancy)
    raise GeometryUploadError(
        "cluster %s: voxel element_material has %d ids for %d expanded boxes and "
        "neither voxel_brick_index (%s rows) nor brick_counts (%s rows, sum %s) "
        "maps them to voxels"
        % (
            cluster,
            int(per_brick.size),
            int(elements),
            _rows_of(getattr(geo, "voxel_brick_index", None)),
            _rows_of(getattr(geo, "brick_counts", None)),
            _sum_of(getattr(geo, "brick_counts", None)),
        )
    )


def _rows_of(value: Any) -> str:
    """Row count of an optional array attribute, for error text."""
    if value is None:
        return "absent"
    return str(int(np.asarray(value).size))


def _sum_of(value: Any) -> str:
    """Total of an optional integer array, for error text."""
    if value is None:
        return "absent"
    array = np.asarray(value)
    if not array.size:
        return "0"
    return str(int(array.sum()))


def element_ranges(geo: Any, index_count: int) -> List[ElementRange]:
    """Derive contiguous ``(first_element, count, material)`` runs.

    Mesh clusters carry one material id per triangle, so an element is three
    indices. Voxel clusters carry one id per box after expansion, so an element is
    ``voxel.INDICES_PER_VOXEL`` indices; a per brick column is expanded by
    ``_voxel_element_material`` first. An empty ``element_material`` is the one
    honest "no material split" case: the asset declared nothing, so the cluster is
    one run of material 0. Any other size disagreement raises rather than drawing
    the cluster in a single colour.
    """
    material_ids = np.asarray(
        getattr(geo, "element_material", np.zeros((0,), np.uint32)), dtype=np.uint32
    ).reshape(-1)
    is_voxel = getattr(geo, "kind", "mesh") == "voxel"
    if is_voxel:
        from . import voxel as voxel_module
        per_element = voxel_module.INDICES_PER_VOXEL
    else:
        per_element = 3
    elements = int(index_count) // per_element if index_count > 0 else 0

    if material_ids.size == 0 or elements == 0:
        return [ElementRange(0, max(0, int(index_count)), 0)]
    if is_voxel and int(material_ids.size) != elements:
        material_ids = _voxel_element_material(geo, material_ids, elements)
    if int(material_ids.size) != elements:
        raise GeometryUploadError(
            "cluster %s: element_material has %d ids for %d %s elements, so the "
            "material split cannot be derived"
            % (
                getattr(geo, "cluster", -1),
                int(material_ids.size),
                int(elements),
                "voxel" if is_voxel else "triangle",
            )
        )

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
    axis_normal: int = 0,
    color_a_data: int = 0,
) -> np.ndarray:
    """Pack one ``DrawParams`` record as ``(32,)`` float32.

    ``transform`` uses the usual column vector convention, world = M @ p. WGSL
    reads a mat4x4 column first, so the transpose is uploaded and the shader can
    write ``Draw.transform * vec4(p, 1.0)``.

    ``axis_normal`` marks a draw whose vertex attribute is an axis rather than a
    direction, which the viewer sets for every voxel cluster: under the builder's
    ``voxel_ndf`` setting the stored normal is the principal axis of the voxel's
    normal distribution function, and the sign of an eigenvector carries no
    surface orientation. See ``docs/FORMAT.md`` section 5.

    ``color_a_data`` says what a draw's vertex colour A lane holds: one of
    :data:`COLOR_A_OPACITY`, :data:`COLOR_A_COVERAGE`, :data:`COLOR_A_ANISOTROPY`.
    Only the first is an opacity, so the other two keep the lane out of the
    fragment alpha, where the material channels' ordinary ``alpha_clip`` would
    discard geometry the builder never meant to hide. The payload split matters
    beyond that: a voxel whose asset set ``voxel_ndf`` carries the NDF anisotropy
    here, and a low value is evidence that the stored axis is the surface normal
    itself, which is the reading ``shaders/common.wgsl`` calls ``NDF_ISOTROPIC``.
    Coverage of the same value means a partly empty cell and says nothing about
    the normal, so the two must not be conflated. ``axis_normal`` and this field
    share a source but stay separate: an asset built with ``voxel_ndf`` off
    stores coverage in the lane and a normal from the mesh.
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
    view[30] = int(axis_normal) & 1
    view[31] = int(color_a_data) & 0xFFFFFFFF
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


def _flatten_params(params: Optional[Mapping[str, object]]) -> Dict[str, float]:
    """Turn a material parameter mapping into ``{slot name -> float}``.

    Accepts both the nested form a resolved :class:`~atreeviewer.core.materials.MaterialParams`
    produces (``base_color_controls`` as a 3-sequence) and the already flat form. Names
    outside :data:`MATERIAL_SLOTS` are dropped, so a parameter the shader does not read
    cannot occupy a slot by accident.
    """
    flat: Dict[str, float] = {}
    for name, value in (params or {}).items():
        key = str(name).strip()
        if isinstance(value, (tuple, list, np.ndarray)):
            parts = list(value)[:3]
            for position, part in enumerate(parts):
                try:
                    flat["%s.%d" % (key, position)] = float(part)
                except (TypeError, ValueError):
                    continue
            continue
        try:
            flat[key] = float(value)
        except (TypeError, ValueError):
            continue
    return flat


def pack_material(
    base_color: Tuple[float, float, float, float],
    alpha_clip: Optional[float],
    has_base_color_map: int,
    has_normal_map: int,
    two_sided: int = 0,
    model: str = "standard",
    params: Optional[Mapping[str, object]] = None,
) -> np.ndarray:
    """Pack one ``(64,)`` float32 ``Material`` record.

    ``model`` selects the shading equations ``shaders/common.wgsl`` runs and ``params``
    the values it reads from :data:`MATERIAL_SLOTS`. A parameter the caller leaves out
    keeps its default instead of reading as ``0``: the shader cannot tell "absent" from
    "zero", and a ``specular`` of ``0`` would silently delete the trunk highlight.

    ``alpha_clip`` is the material's own discard threshold and ``0.0`` is a legal
    value for it: it means "discard nothing", which is what the material editor and
    the CLI let a user pick. "This material declares no threshold" is therefore not
    expressible as ``0.0`` and is packed as :data:`ALPHA_CLIP_UNSET` instead, so the
    shader can fall back to the frame level threshold only for a row that really is
    silent. ``None`` from a table row maps to that sentinel. The Megaplant port
    discards nothing at all, so the field only governs the standard model.
    """
    block = np.zeros(MATERIAL_FLOATS, np.float32)
    block[0:4] = np.asarray(base_color, np.float32).reshape(-1)[:4]
    block[MATERIAL_ALPHA_CLIP_INDEX] = (
        np.float32(ALPHA_CLIP_UNSET)
        if alpha_clip is None
        else np.float32(alpha_clip)
    )
    flat = _flatten_params(params)
    for name, index in MATERIAL_SLOTS.items():
        block[index] = np.float32(flat.get(name, MATERIAL_DEFAULTS[name]))
    ints = block.view(np.uint32)
    ints[MATERIAL_FLAGS_INDEX] = (
        (int(two_sided) & 1)
        | ((int(has_base_color_map) & 1) << 1)
        | ((int(has_normal_map) & 1) << 2)
    )
    ints[MATERIAL_MODEL_INDEX] = MODEL_CODES.get(
        str(model).strip().lower().replace(" ", "_"), MODEL_STANDARD
    )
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

    def upload(self, geo: Any, transform: np.ndarray,
               mesh: Optional[Tuple[np.ndarray, np.ndarray]] = None) -> GpuGeometry:
        """Return the ``GpuGeometry`` for ``geo`` at ``transform``.

        ``mesh`` is the source surface of ``source_surface``: the node's mesh triangles in this
        cluster's space. Only a voxel cluster reads it. It decides the direction a degenerate
        voxel draws with and the sign every voxel's stored normal carries, so the key holds it:
        the same geometry uploaded against a different mesh is a different buffer set, and
        serving a cached entry made without it would put the lattice guess back on screen.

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
        # Appended to the transform bytes rather than added to the tuple: the key's shape is
        # part of this class's internals that the budget and eviction tests read directly.
        stamp = b"" if mesh is None else b"|mesh:%d:%.9g" % (
            int(np.asarray(mesh[0]).shape[0]), float(np.asarray(mesh[0]).sum(dtype=np.float64)))
        key = (id(geo), matrix.tobytes() + stamp)
        hit = self._entries.get(key)
        if hit is not None and hit.owner is not None and hit.owner() is not geo:
            # The address was recycled, so this entry is not the geometry being
            # uploaded and must not be served.  Retiring it means dropping the cache
            # reference only, exactly like ``_evict``: ``release()`` would destroy
            # buffers this method has no way to know nobody is reading.  A live item
            # list can hold the very same ``GpuGeometry``, and destroying those buffers
            # both drops geometry from a frame without a word and risks the
            # uncatchable panic ``release`` documents -- measured in phase 7 with three
            # renderers over one device, where 144 of 291 draws lost their buffers
            # mid frame.  An entry nothing else holds is freed by the garbage collector
            # through the same path eviction relies on.
            self._entries.pop(key, None)
            self._live_bytes -= hit.byte_size
            self._stats["stale"] += 1
            hit = None
        if hit is not None:
            self._stats["hits"] += 1
            self._touch(key)
            return hit

        # Both backends of this cluster read the same neighbourhood fit, so it is
        # gathered once here rather than once per packing call.
        plane = None
        signed = None
        if str(getattr(geo, "kind", "mesh")) == "voxel" and _plane_slot_free(geo):
            from . import voxel as voxel_module

            evidence: Dict[str, Any] = {}
            plane = voxel_module.surface_planes(geo, evidence,
                                                thin_fallback="box", mesh=mesh)
            if mesh is not None:
                # The stored axes of the solid voxels are the surface for real but carry an
                # eigenvector's sign, and about two fifths of them face into the leaf. The mesh
                # settles which way is out wherever one face of the sheet actually won the
                # neighbourhood, once, in cluster space, and both backends then draw the same
                # array instead of each turning the normal toward whatever the camera happens to
                # see. Where the two faces of a leaf tie nothing was settled and the builder's own
                # sign stands, which the plane lane reports as unsettled. The gather that
                # answers it is the one the fit already paid for, so it comes out of the evidence
                # rather than being run a second time.
                signed = voxel_module.signed_axes(
                    geo, evidence.get("mesh_ref"), evidence.get("mesh_settled"))
        block, indices, meta = build_vertex_block(geo, plane, signed)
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
            records, voxel_size = pack_voxel_records(geo, plane, signed)
            voxel_count = int(records.shape[0])
            if voxel_count:
                voxel_buffer = device.create_buffer(
                    label="atree-voxels-%s" % getattr(geo, "cluster", -1),
                    size=max(16, int(records.nbytes)),
                    # COPY_SRC because the compute backend copies these records into the
                    # per texture set block its single dispatch reads.
                    usage=wgpu_buffer_usage("STORAGE", "COPY_DST", "COPY_SRC"),
                )
                device.queue.write_buffer(voxel_buffer, 0, records.tobytes())
                self._stats["voxel_bytes"] = (
                    self._stats.get("voxel_bytes", 0) + int(records.nbytes)
                )
        # A geometry whose material split cannot be derived raises here. It is not
        # degraded to material 0: that would paint a whole cluster in one colour and
        # the caller would never hear about it.
        ranges = element_ranges(geo, int(indices.size))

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
            voxel_ndf=1 if int(getattr(geo, "voxel_ndf", 0) or 0) else 0,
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


def _one_line(value: Any) -> str:
    """Single printable ASCII line of an exception message.

    Error text from this layer reaches the CLI as one json field, so it may not
    carry newlines or non ASCII bytes.
    """
    text = "".join(char if 32 <= ord(char) < 127 else " " for char in str(value))
    text = " ".join(text.split())
    return text.encode("ascii", "backslashreplace").decode("ascii")


def transform_for(resource: Any, node: int, cluster: int) -> np.ndarray:
    """Resolve the 4x4 model matrix a draw needs for one representation.

    ``part`` space clusters are placed by their node transform. ``assembly``
    space clusters (BVH voxel proxies) are already in world coordinates and
    taking their node transform would apply the instance matrix twice, so they
    always get the identity. The rule lives here so callers cannot get it wrong.

    A cluster whose space cannot be read is an error, not a ``part`` guess:
    ``core.hierarchy.space_name`` raises precisely because no transform rule
    applies to a cluster no node references, and the guess that used to live here
    drew the geometry under the instance matrix it was never meant to inherit.
    The call site reports ``last_error`` and keeps the identity, so the failure is
    loud where it can be seen and never silently misplaced on screen.

    The node transform follows the same rule. A ``None`` is the documented "this
    node has no instance" answer and means the origin, and ``(4,4)`` plus ``(3,4)``
    are the shapes core produces; an exception, a non numeric value or any other
    shape raises instead of falling back to the identity, because an identity here
    draws a part at the world origin, which looks exactly like a part that belongs
    there.
    """
    try:
        space = str(resource.cluster_space(cluster))
    except GeometryUploadError:
        raise
    except Exception as exc:
        raise GeometryUploadError(
            "cluster %d has no readable space (%s), so no transform rule applies"
            % (int(cluster), _one_line(exc))
        ) from exc
    if space == "assembly":
        return np.eye(4, dtype=np.float32)
    matrix = np.eye(4, dtype=np.float32)
    try:
        value = resource.node_transform(node)
    except GeometryUploadError:
        raise
    except Exception as exc:
        raise GeometryUploadError(
            "node %d has no readable transform (%s), so a part space cluster cannot be "
            "placed" % (int(node), _one_line(exc))
        ) from exc
    if value is None:
        # The one documented "no transform" answer: core returns identity for a node
        # without an instance, and a table that has no transform column hands back None.
        # Absent placement is the origin, so this is a rule rather than a guess.
        return matrix
    try:
        array = np.asarray(value, np.float32)
    except (TypeError, ValueError) as exc:
        raise GeometryUploadError(
            "node %d returned a transform that is not numeric (%s)"
            % (int(node), _one_line(exc))
        ) from exc
    if array.shape == (4, 4):
        return np.ascontiguousarray(array)
    if array.shape == (3, 4):
        matrix[:3, :] = array
        matrix[3, 3] = 1.0
        return matrix
    raise GeometryUploadError(
        "node %d returned a %s transform, expected (4,4) or (3,4)"
        % (int(node), array.shape)
    )
