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

That budget bounds device bytes, and a retired entry is rebuilt from scratch --
which would be free if rebuilding meant only the buffers, but the packed streams
it copies into them are a pure function of the geometry, the drawn unit and the
colour declaration, so they are remembered separately in a host side memo. See
``GeometryCache.DEFAULT_PAYLOAD_MAX_BYTES`` and ``GeometryCache._payload_for``:
one voxel draw set that does not fit the device budget stops paying for the same
box expansion on every rebuild.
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
#:
#: The record is its own struct with its own lane count. It happens to be the same
#: size as an interleaved vertex, but borrowing :data:`VERTEX_FLOATS` for it would
#: make the two ABI halves move together by accident the first time one of them
#: grows, so the lane count is derived from the byte size that both sides share.
DRAW_PARAMS_SIZE = 128
#: float32 slots per ``DrawParams`` record.
DRAW_PARAMS_LANES = DRAW_PARAMS_SIZE // 4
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
#: The space tokens a draw may name, and the ``DrawParams.space`` lane 21 value each
#: one owns.  ``local`` is the retired source-space word, renamed by the wave 2 ruling;
#: ``docs/NAMING.md`` Q1 is the question that asked for it and the file is still a
#: proposal, so this constant, not that document, is what the code follows.
#: ``assembly`` is unchanged.
#:
#: This table is the whole accepted vocabulary.  Before it existed, lane 21 was
#: written ``1 if space == "assembly" else 0``, so any token at all -- a typo, a
#: renamed constant, ``"Assembly"``, ``""``, ``None`` -- silently became the local
#: case, and a draw that should have been placed by its node transform was placed by
#: nothing, or the reverse.  ``docs/FORMAT.md`` section 6 fixes exactly two transform
#: rules, so a third token is a corrupt record and says so here instead of on screen.
#: Mirrors the ``space`` field comment of ``struct DrawParams`` in
#: ``shaders/common.wgsl`` lane for lane.
DRAW_SPACE_LOCAL = "local"
DRAW_SPACE_ASSEMBLY = "assembly"
DRAW_SPACE_LANES = {DRAW_SPACE_LOCAL: 0, DRAW_SPACE_ASSEMBLY: 1}
#: bytes of the FrameUniform block.
FRAME_UNIFORM_SIZE = 224
#: float32 slots per ``FrameUniform`` record.
FRAME_UNIFORM_LANES = FRAME_UNIFORM_SIZE // 4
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
    """Buffers for one decoded representation plus the per range material split."""

    representation_index: int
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
    #: Storage buffer of the ``(U, 28)`` float32 voxel records used by the compute
    #: backend, ``None`` for a mesh representation. It is the same per unit data the box
    #: expansion repeats over eight corners, which is why both backends shade a
    #: covered pixel identically.
    voxel_buffer: Optional[Any] = None
    #: How many boxes the representation became: occupied cells at ``voxel`` granularity,
    #: stored bricks at ``voxel_brick``. The compute path indexes one record per box, so
    #: the name says which buffer it counts rather than what a box stands for.
    voxel_count: int = 0
    #: Cell edge length the records carry, from ``voxel._center_size``. A brick box is
    #: wider than this by its own ``brick_extent``, and the records say so in their
    #: ``extent`` lane; the number stays the pitch of one cell because the debug overlay
    #: draws its lattice hint at it.
    voxel_size: float = 0.0
    #: What one drawn box stands for: ``"voxel"`` or ``"voxel_brick"``, the normalized name
    #: the cache key carries. Kept because a reader outside the cache asks it: the renderer
    #: needs the unit to know whether a draw whose hull it cannot read is a brick draw, whose
    #: boxes reach past the half cell margin, or a cell draw, whose ones do not (10.75).
    unit: str = "voxel"
    #: ``(2, 3)`` local space hull of the boxes this entry actually draws, read back off
    #: the packed records rather than re-derived from the source geometry.
    #:
    #: ``bounds`` is the representation's own stored box, which is the same pair of corners in
    #: either unit, and a brick is wider than half a cell: its half range is
    #: ``brick_extent * voxel_size / 2`` per axis, so at brick granularity the drawn hull
    #: reaches further than the stored box on any axis whose brick is not a single cell.
    #: Frustum culling needs the hull, not the stored box, or it drops a representation whose
    #: boxes are on screen. Zeroed for a mesh representation, which has no unit and no records.
    box_bounds: Optional[np.ndarray] = None
    #: The asset's ``voxel_ndf`` header field, copied off the decoded record so a
    #: draw can say which payload its colour A lane carries. 0 for a mesh, whose
    #: lane is the imported vertex alpha.
    voxel_ndf: int = 0
    #: Device bytes of the buffers this entry draws with -- the whole of one
    #: :class:`SharedBuffers`, whether this entry uploaded them or joined a neighbour
    #: that had. It stays correct after the buffers are destroyed, because it is an
    #: accounting figure, not a query.
    #:
    #: It is deliberately NOT what this entry cost the byte budget: 146 placements of
    #: one representation each read the same 20 MiB and the device holds 20 MiB once,
    #: so the budget is charged per :attr:`buffers`, not per entry. See
    #: :attr:`GeometryCache.live_bytes`.
    byte_size: int = 0
    #: The buffer trio this entry draws through, shared with every other entry built
    #: from the same :class:`GeometryPayload`. ``None`` only for an entry nobody
    #: uploaded, which then owns whatever buffers it carries outright.
    buffers: Optional["SharedBuffers"] = None
    #: Whether ``GeometryCache._entries`` currently holds this entry. The cache sets
    #: and clears it; it is what lets the budget stop counting a retired entry's bytes
    #: while the entry object itself keeps drawing.
    in_cache: bool = False

    @property
    def is_voxel(self) -> bool:
        return self.kind == "voxel"

    def release(self) -> None:
        """Give up this entry's claim on its buffers, destroying them if it was the last.

        Safe to call more than once, and safe to call while a neighbour draws the same
        payload at another transform: the buffers are shared, so this clears this
        entry's accessors -- which is what ``renderer._buffer_unusable`` reads to drop
        the record -- and only reaches the device when no other holder is left.

        Only the owner that knows no submitted command still reads these buffers
        may call this: a buffer destroyed while a submitted command references it
        aborts the process inside ``wgpuQueueSubmit`` with a Rust panic
        (``Buffer with 'atree-verts-N' label has been destroyed``), which no
        Python handler can catch. ``GeometryCache`` therefore evicts by dropping
        its own reference instead of calling this, and only ``release``/``clear``
        -- explicit caller intent at a moment the caller controls -- destroy.

        A cache-resident entry hands its budget claim back through
        :meth:`GeometryCache.release` rather than by calling this directly: the byte
        budget is the cache's account, and this method cannot debit it.
        """
        shared = self.buffers
        self.buffers = None
        self.in_cache = False
        self.vertex_buffer = None
        self.index_buffer = None
        self.voxel_buffer = None
        if shared is not None:
            if shared.drop_holder():
                shared.destroy()
            return
        # An entry that was never uploaded through a payload owns its buffers outright.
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
            # first. So a teardown that raises half way through this loop leaves
            # ``vertex_buffer`` pointing at a destroyed buffer while the entry still
            # reads as uploaded, and the next frame that names it in a submit aborts
            # the process inside ``wgpuQueueSubmit`` -- the uncatchable panic above.
            # Dropping this ``except`` trades a swallowed cleanup error for a crash.
            # ``SharedBuffers.destroy`` repeats the ruling for the shared path.
            try:
                buffer.destroy()
            except Exception:
                pass


@dataclass
class RenderItem:
    """Contract section 4 selection entry: one visible representation."""

    geo: GpuGeometry
    node: int
    representation_index: int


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
            "attribute %r has %d rows but the representation has %d vertices"
            % (name, int(array.shape[0]), count)
        )
    array = array.reshape(count, -1)
    out = np.zeros((count, width), np.float32)
    used = min(width, array.shape[1])
    out[:, :used] = array[:, :used]
    return out


def _declared(geo: Any, name: str, count: int) -> bool:
    """True when ``geo`` actually carries attribute ``name``.

    Presence is a header fact, not a content fact: an all black vertex color set,
    or a tangent set whose handed frames are degenerate, is still a set the asset
    shipped, and ``core.model.Geometry.to_info`` reports exactly this answer
    (``has_colors: self.colors is not None``). Deriving it from ``np.any(...)``
    instead makes the packed ``has_color`` flag say "no colors" for a semantic
    encoding that multiplies rgb down towards zero, and every gate that reads the
    flag then turns off -- the anisotropy lobe of contract 10.66 among them.

    An empty array counts as absent because ``_zeros`` zero fills it, so there is
    nothing for a channel to read either way.
    """
    value = getattr(geo, name, None)
    if value is None or count <= 0:
        return False
    size = getattr(value, "size", None)
    if size is None:
        try:
            size = len(value)
        except TypeError:
            size = 1
    return int(size) > 0


def _colors_are_asset_data(geo: Any, count: int,
                           has_vertex_colors: Optional[bool] = None) -> bool:
    """Whether ``geo``'s colour column is the asset's own colour data.

    Format 5 gives a mesh representation and a voxel representation one shared attribute
    record -- normal, optional tangent, colour, then the UV sets -- so a colour field exists
    for a mesh even when the asset has no vertex colours, and column presence alone can no
    longer answer the question. The header's ``bHasVertexColors`` does: with it off the
    builder writes a white fill into every mesh row (measured on all four reference assets,
    where the colour bytes are 255). Multiplying that into a material colour is a no-op, but
    it makes the ``vertex_color`` channel paint a filler the asset never
    authored, which is the reading contract 9.3 refuses and the one ``shaders/common.wgsl``
    answers with ``MISSING_STREAM`` for exactly that reason. So the field stays decoded and
    uploaded at its reserved offset, and only the gate says whether it means anything.

    A voxel representation always passes: its colour column is data regardless of the flag,
    rgb being the material-facing colour and alpha the ``voxel_ndf`` payload.

    ``has_vertex_colors`` is the caller's chance to name the header fact, which a decoded
    ``Geometry`` does not carry. The attribute of the same name is the next answer, and when
    neither is known the column's presence decides, so a geometry built without the flag
    keeps the reading its builder intended.
    """
    if not _declared(geo, "colors", count):
        return False
    if getattr(geo, "kind", "mesh") == "voxel":
        return True
    flag = has_vertex_colors
    if flag is None:
        flag = getattr(geo, "has_vertex_colors", None)
    return True if flag is None else bool(flag)


def _uv_rows(array: np.ndarray, count: int, index: int, kind: str) -> None:
    """Reject a uv set that does not line up with the representation's vertices.

    Every other attribute mismatch in this module raises ``GeometryUploadError``;
    a ``reshape`` here would raise a bare ``ValueError`` instead, and a caller that
    catches the upload error to degrade one representation would die on it.
    """
    if int(array.size) == 0 or count == 0:
        return
    if array.ndim <= 1:
        # A flat set is one row per vertex only when the floats divide evenly; the
        # row width is whatever the pair slice needs, decided by ``_uv_pairs``.
        if int(array.size) % int(count):
            raise GeometryUploadError(
                "uv set %d holds %d floats, which is not a whole number of rows"
                " for %d %s" % (index, int(array.size), count, kind)
            )
        return
    if int(array.shape[0]) != count:
        raise GeometryUploadError(
            "uv set %d has %d rows but the representation has %d %s"
            % (index, int(array.shape[0]), count, kind)
        )


def _uv_pairs(uv: Any, count: int, index: int, kind: str) -> np.ndarray:
    """One uv set sliced to the two floats a vertex slot has room for.

    A set with a single column is padded rather than narrowed, because
    ``pack_vertices`` writes exactly two floats per slot and a ``(N, 1)`` slice
    would raise a shape error out of what is only a sparse asset.
    """
    array = np.asarray(uv, dtype=np.float32)
    _uv_rows(array, count, index, kind)
    pairs = np.zeros((count, 2), np.float32)
    if int(array.size) == 0 or count == 0:
        return pairs
    wide = array.reshape(count, -1)
    pairs[:, :min(2, wide.shape[1])] = wide[:, :2]
    return pairs


def _uv_sets(geo: Any, count: int, kind: str) -> List[np.ndarray]:
    """Every uv set of ``geo`` (up to the four a vertex block has slots for).

    An empty set becomes a zero filled pair column rather than a lengthless array:
    ``np.repeat`` and the ``reshape(count, -1)`` after it have no row width to read
    out of nothing, and an asset that stores no uv data at all is an ordinary asset
    rather than a broken one.
    """
    sets: List[np.ndarray] = []
    for index, uv in enumerate((getattr(geo, "uv_sets", None) or [])[:4]):
        array = np.asarray(uv, dtype=np.float32)
        _uv_rows(array, count, index, kind)
        if int(array.size) == 0:
            array = np.zeros((count, 2), np.float32)
        sets.append(array)
    return sets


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
        pairs = _uv_pairs(uv, count, index, "vertices")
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
#: float32 slots per voxel record: seven vec4 lanes, mirrored by the ``Voxel``
#: struct in ``shaders/voxel_compute.wgsl``.
#:
#: The seventh lane is the box's own half extent per axis. It exists because a brick is
#: not a cube: ``block_max`` is stored per axis, so a brick whose cells fill 2x2x1
#: reaches 2, 2 and 1 voxels and the scalar edge in ``center.w`` cannot say that. The
#: scalar stays written for the record's own readability, and for a voxel unit the three
#: components of ``extent`` are equal to it halved, which is what keeps the compute
#: pixels of ``voxel`` mode exactly what they were before the lane arrived.
VOXEL_RECORD_FLOATS = 28
#: bytes per voxel record, also the storage alignment step (7 x 16).
VOXEL_RECORD_SIZE = VOXEL_RECORD_FLOATS * 4


def _unit_name(unit: Any) -> str:
    """``unit`` as :mod:`atreeviewer.render.voxel` spells it, or a refusal naming both units.

    One door for every question this module asks about granularity -- the cache key, the
    attribute reduction, the record packer -- so ``"Voxel"`` and ``"voxel"`` are one
    granularity and not two LRU entries holding the same expansion, and so a name no control
    can produce is refused by the same message the box expansion would give. The import is
    lazy for the same reason every other use of ``voxel`` here is lazy.
    """
    from . import voxel as voxel_module

    return voxel_module.normalize_unit(unit)


def pack_voxel_records(geo: Any, unit: str = "voxel"
                       ) -> Tuple[np.ndarray, float]:
    """Return the ``(U, 28)`` float32 per unit records and the cell pitch.

    The compute backend reads these instead of an expanded mesh, so the content
    must equal what ``_expand_voxel_attributes`` writes into the eight corners of
    unit ``i``: centre, cell edge, normal, tangent, color, the four uv pairs and the
    half extent per axis. An absent attribute is zero filled exactly the same way,
    which is what makes a channel such as ``vertex_tangent`` agree between the two
    backends.

    ``unit`` is ``"voxel"`` or ``"voxel_brick"``; a brick record carries the mean the
    hardware path repeats over the brick's corners, so the two backends agree at brick
    granularity for the same reason they agree at cell granularity.

    ``(zeros, 0.0)`` is returned for a mesh representation; callers must not upload it.
    """
    from . import voxel as voxel_module

    voxels = np.asarray(getattr(geo, "positions", np.zeros((0, 3), np.float32)))
    voxels = voxels.reshape(-1, 3).astype(np.float32, copy=False)
    count = int(voxels.shape[0])
    if getattr(geo, "kind", "mesh") != "voxel" or count == 0:
        return np.zeros((0, VOXEL_RECORD_FLOATS), np.float32), 0.0
    centers, extents = voxel_module.voxel_units(geo, unit)
    rows = int(centers.shape[0])
    _positions, side = voxel_module._center_size(geo)
    normals, tangents, colors, uv_sets = _unit_attributes(geo, count, rows, unit)
    block = np.zeros((rows, VOXEL_RECORD_FLOATS), np.float32)
    block[:, 0:3] = centers
    block[:, 3] = np.float32(side)
    block[:, 4:7] = normals
    block[:, 8:12] = tangents
    block[:, 12:16] = colors
    for index, uv in enumerate(uv_sets[:4]):
        pairs = _uv_pairs(uv, rows, index, "units")
        block[:, 16 + index * 2:18 + index * 2] = pairs
    block[:, 24:27] = extents
    return np.ascontiguousarray(block), float(side)


def attribute_columns(geo: Any, rows: int, kind_label: str = "vertices"
                      ) -> Tuple[np.ndarray, np.ndarray, np.ndarray, List[np.ndarray]]:
    """Read one representation's decoded attribute record as float columns.

    Format 5 gives mesh vertices and voxels a single shared attribute stream with a single
    record layout -- normal, optional tangent, colour, then the UV sets -- so this is the
    only reader either kind needs, and what separates them is only what the caller does with
    the rows afterwards: a mesh uploads them as they stand, a voxel box expansion repeats
    each row eight times (or, at brick granularity, reduces a brick's rows to one first).
    Keeping one reader is what stops a new attribute from being decoded for one kind and
    forgotten for the other.

    ``rows`` is the number of attribute rows the representation has, which is
    ``positions.shape[0]`` for both kinds, and ``kind_label`` names them in the error a
    misaligned column raises.
    """
    normals = _zeros(geo, "normals", rows, 3)
    tangents = _zeros(geo, "tangents", rows, 4)
    colors = _zeros(geo, "colors", rows, 4)
    return normals, tangents, colors, _uv_sets(geo, rows, kind_label)


def _unit_attributes(geo: Any, voxels: int, units: int, unit: str
                     ) -> Tuple[np.ndarray, np.ndarray, np.ndarray, List[np.ndarray]]:
    """Per unit normals, tangents, colors and uv pairs, in ``(units, width)`` rows.

    The columns start at :func:`attribute_columns`, the reader a mesh representation uses
    unchanged, so the only work here is the reduction the box granularity asks for. At cell
    granularity a unit *is* a voxel, so the stored columns are the answer. At
    brick granularity each column is reduced to one row per brick first, which is the
    only reading a box that covers several cells can paint: one draw element carries one
    normal, one colour and one uv pair.

    ``units`` is the box count the caller is about to paint, and it is the cross check:
    ``voxel_units`` answers one box per row of ``brick_origin`` while ``reduce_to_bricks``
    groups by ``brick_counts``, so a ``Geometry`` whose two tables disagree in row count
    would otherwise reach the record block as a bare numpy broadcast error. Naming the
    representation here is what keeps the failure attributable.
    """
    normals, tangents, colors, uv_sets = attribute_columns(geo, voxels, "voxels")
    if _unit_name(unit) != "voxel_brick":
        return normals, tangents, colors, uv_sets
    from . import voxel as voxel_module

    reduce = voxel_module.reduce_to_bricks
    starts, counts = voxel_module.brick_runs(geo)
    representation_index = getattr(geo, "representation_index", -1)
    if int(counts.shape[0]) != int(units):
        raise GeometryUploadError(
            "representation %s counts %d bricks, its brick tables became %d boxes"
            % (representation_index, int(counts.shape[0]), int(units))
        )
    if int(counts.sum()) != int(voxels):
        raise GeometryUploadError(
            "representation %s brick_counts sum to %d for %d occupied voxels"
            % (representation_index, int(counts.sum()), int(voxels))
        )
    if counts.size and int(counts.min()) <= 0:
        raise GeometryUploadError(
            "representation %s stores a brick with no occupied voxel, which the stored brick "
            "ranges leave no room for and a box cannot paint" % representation_index
        )
    # A tangent is an axis *and* the chirality of the frame that axis belongs to, and only
    # the axis has a mean. Folding all four columns treats the +-1 handedness lane as a
    # direction component: two cells whose axes are +X and -X keep their w, the hemisphere
    # test sees a longer four dimensional vector, no flip happens and the axes cancel to a
    # row of no length -- which the shader reads as a frame it has to invent. One cell also
    # shrinks, because a (x, y, z, 1) row has length sqrt(2). So the three axis columns go
    # through the fold and the fourth is the brick's own answer, taken from the first cell
    # the brick stores (``decode.py`` writes one bit per cell, and ``common.wgsl`` reads
    # only its sign, so no cell of a brick is a better answer than the first).
    axis = reduce(geo, tangents[:, :3], direction=True)
    handed = tangents[starts, 3:4] if starts.size else np.zeros((0, 1), np.float32)
    return (
        reduce(geo, normals, direction=True),
        np.concatenate([axis, handed], axis=1).astype(np.float32),
        reduce(geo, colors),
        [reduce(geo, uv) for uv in uv_sets],
    )


def _expand_voxel_attributes(geo: Any, count: int, unit: str = "voxel"
                             ) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, List[np.ndarray]]:
    """Repeat per unit attributes eight times to match box expansion.

    ``voxel_boxes`` guarantees unit ``i`` owns vertices ``i*8 .. i*8+7``, so a
    plain ``np.repeat`` is the exact right mapping and no gather is needed. ``count``
    is the occupied voxel row count, which is what the decoded columns are indexed by;
    the brick unit reduces them to one row per brick before that repeat.
    """
    from . import voxel as voxel_module

    positions, indices = voxel_module.voxel_boxes(geo, unit)
    units = int(positions.shape[0] // voxel_module.VERTS_PER_VOXEL)
    if units != voxel_module.unit_count(geo, unit):
        raise GeometryUploadError(
            "voxel expansion produced %d %s boxes for %d centers"
            % (units, unit, count)
        )
    normals, tangents, colors, uv_sets = _unit_attributes(geo, count, units, unit)
    if _unit_name(unit) == "voxel" and units != count:
        raise GeometryUploadError(
            "voxel expansion produced %d voxels for %d centers" % (units, count)
        )
    normals = np.repeat(normals, voxel_module.VERTS_PER_VOXEL, axis=0)
    tangents = np.repeat(tangents, voxel_module.VERTS_PER_VOXEL, axis=0)
    colors = np.repeat(colors, voxel_module.VERTS_PER_VOXEL, axis=0)
    if units:
        uv_sets = [np.repeat(uv.reshape(units, -1), voxel_module.VERTS_PER_VOXEL, axis=0)
                   for uv in uv_sets]
    else:
        # A representation that stores no unit (the coarse BVH proxies do not) has no
        # row width for ``-1`` to read out of a zero sized array, and numpy refuses the
        # reshape outright.  The columns are simply empty at the width the block has
        # room for, which is what the repeat above would have produced.
        uv_sets = [np.zeros((0, int(uv.shape[-1]) if getattr(uv, "ndim", 0) > 1 else 2),
                            np.float32) for uv in uv_sets]
    return positions, indices, normals, tangents, colors, uv_sets


def build_vertex_block(geo: Any, unit: str = "voxel",
                       has_vertex_colors: Optional[bool] = None
                       ) -> Tuple[np.ndarray, np.ndarray, Dict[str, Any]]:
    """Return ``(vertex_block, indices, meta)`` for a decoded ``Geometry``.

    ``vertex_block`` is the interleaved ``(V, 32)`` float32 buffer described at
    the top of this module and ``indices`` is ``(I,)`` uint32 into it. For a mesh
    representation ``V`` is the representation vertex count; for a voxel representation it is eight
    times the unit count, because the boxes were expanded on the CPU. ``unit``
    picks what a box stands for -- an occupied cell, or one stored brick -- so a
    representation of five cells in two bricks is ``80`` vertices at ``voxel`` and ``16`` at
    ``voxel_brick``. ``meta`` records ``has_tangent`` / ``has_color`` and any
    degradation notes.

    Both kinds read their attributes through :func:`attribute_columns`, because format 5
    stores mesh vertices and voxels in one stream with one record layout
    (``AssemblyTreeResources.h:79-80``); the kind only decides whether the rows are repeated
    into boxes. ``has_vertex_colors`` is the asset header's answer for the colour field of a
    mesh representation, which exists either way -- see :func:`_colors_are_asset_data`.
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
        ) = _expand_voxel_attributes(geo, count, unit)
    else:
        positions = centers
        indices = np.asarray(
            getattr(geo, "indices", np.zeros((0,), np.uint32)), dtype=np.uint32
        ).reshape(-1)
        normals, tangents, colors, uv_sets = attribute_columns(geo, count, "vertices")

    # Read from the attribute the header declared, never from what the values happen
    # to be: the semantic vertex color encoding scales rgb by (0.6, 0.6, 0.15), so a
    # content test reads a real color set as "no colors" and switches off every gate
    # that reads the flag -- ``vertex_color`` availability and the 10.66 anisotropy
    # lobe among them. The color gate then asks the second half of the same question,
    # whether a field that exists holds data, which for a mesh representation only
    # ``bHasVertexColors`` can say.
    meta["has_tangent"] = _declared(geo, "tangents", count)
    meta["has_color"] = _colors_are_asset_data(geo, count, has_vertex_colors)

    indices = indices.astype(np.uint32, copy=False)
    if indices.size and int(indices.max()) >= positions.shape[0]:
        raise GeometryUploadError(
            "index %d out of range for %d vertices in representation %s"
            % (int(indices.max()), positions.shape[0], getattr(geo, "representation_index", -1))
        )

    block = pack_vertices(positions, normals, tangents, colors, uv_sets)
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

    Both describe one order, and the file fixes it: ``AssemblyTreeResources.h:131-132``
    stores a brick's voxels in mask order starting at the brick's own vertex offset, so the
    rows of ``brick_counts`` in stored brick order and the per voxel ``voxel_brick_index``
    are the same mapping read two ways. Measured against the brick tables of all four
    reference assets under format 5, where they agree element for element (A 1 224
    representations over 1 018 516 voxels, B 830 over 980 686, C 636 over 212 877, D 164
    over 124 979).

    A representation that carries neither is a shape this layer may not guess through:
    falling back to material 0 would paint the whole representation in one colour and
    take away the per material control contract 5.1 and 5.2 promise, so it raises
    and the caller reports the reason instead.
    """
    representation_index = getattr(geo, "representation_index", -1)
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
        "representation %s: voxel element_material has %d ids for %d expanded boxes and "
        "neither voxel_brick_index (%s rows) nor brick_counts (%s rows, sum %s) "
        "maps them to voxels"
        % (
            representation_index,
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

    Mesh representations carry one material id per triangle, so an element is three
    indices. Voxel representations carry one id per box after expansion, so an element is
    ``voxel.INDICES_PER_VOXEL`` indices; a per brick column is expanded by
    ``_voxel_element_material`` first. An empty ``element_material`` is the one
    honest "no material split" case: the asset declared nothing, so the representation is
    one run of material 0. Any other size disagreement raises rather than drawing
    the representation in a single colour.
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
            "representation %s: element_material has %d ids for %d %s elements, so the "
            "material split cannot be derived"
            % (
                getattr(geo, "representation_index", -1),
                int(material_ids.size),
                int(elements),
                "voxel" if is_voxel else "triangle",
            )
        )

    # Runs, not elements: the column is one id per triangle or per brick, and the largest
    # representation of the reference assets has over two hundred thousand of them, so the
    # split is found by comparing neighbours in one pass and only the boundaries are walked.
    boundaries = np.flatnonzero(material_ids[1:] != material_ids[:-1]) + 1
    starts = np.concatenate(([0], boundaries))
    stops = np.concatenate((boundaries, [int(material_ids.size)]))
    return [
        ElementRange(
            int(start) * per_element,
            (int(stop) - int(start)) * per_element,
            int(material_ids[int(start)]),
        )
        for start, stop in zip(starts.tolist(), stops.tolist())
    ]


# ---------------------------------------------------------------------------
# Buffer ABI packing
# ---------------------------------------------------------------------------


def normalize_draw_space(space: object) -> str:
    """The canonical space token, refused when the table has no row for it.

    Case and surrounding space are tolerated because a token that arrives from a
    reply, a fixture or a hand written table row has been through string handling
    already; an unknown *word* is not a spelling problem and is not forgiven.  The
    retired source-space spelling is deliberately absent: the naming contract retires it
    with no alias, so a caller still handing it over is a bug this raises on rather
    than a compatibility the renderer quietly keeps.
    """
    token = str(space).strip().lower()
    if token not in DRAW_SPACE_LANES:
        raise GeometryUploadError(
            "draw space %r is not one of %s, so it has no lane 21 value and no "
            "transform rule" % (str(space), ", ".join(sorted(DRAW_SPACE_LANES)))
        )
    return token


def draw_space_lane(space: object) -> int:
    """``DrawParams.space`` (lane 21) for one space token: 0 local, 1 assembly."""
    return DRAW_SPACE_LANES[normalize_draw_space(space)]


def pack_draw_params(
    transform: np.ndarray,
    color: Tuple[float, float, float, float] = (1.0, 1.0, 1.0, 1.0),
    lod_error: float = 0.0,
    space: str = DRAW_SPACE_LOCAL,
    two_sided: int = 0,
    material_index: int = -1,
    has_tangent: int = 0,
    has_color: int = 0,
    vertex_count: int = 0,
    index_count: int = 0,
    node: int = -1,
    representation_index: int = -1,
    axis_normal: int = 0,
    color_a_data: int = 0,
) -> np.ndarray:
    """Pack one ``DrawParams`` record as ``(DRAW_PARAMS_LANES,)`` float32.

    ``transform`` uses the usual column vector convention, world = M @ p. WGSL
    reads a mat4x4 column first, so the transpose is uploaded and the shader can
    write ``Draw.transform * vec4(p, 1.0)``.

    ``color`` occupies lanes 16..19 and no shader reads them today: every colour a
    draw can show comes from its ``Material`` record, and the size of this struct is
    a frozen part of the ABI, so the lanes stay allocated as the per draw tint a
    future material-less path would use. Renaming or dropping them would move the
    two halves of the ABI together, which is why they are named here rather than
    silently padded.

    ``space`` names the frame the geometry was authored in and is the only thing
    lane 21 carries: ``"local"`` (the node transform places it) or ``"assembly"``
    (it is already placed).  It is validated through :func:`draw_space_lane`, so an
    unknown token raises here rather than landing on lane 0.

    ``axis_normal`` marks a draw whose vertex attribute is an axis rather than a
    direction, which the viewer sets for every voxel representation: under the builder's
    ``voxel_ndf`` setting the stored normal is the principal axis of the voxel's
    normal distribution function, and the sign of an eigenvector carries no
    surface orientation. See ``docs/FORMAT.md`` section 5.

    ``color_a_data`` says what a draw's vertex colour A lane holds: one of
    :data:`COLOR_A_OPACITY`, :data:`COLOR_A_COVERAGE`, :data:`COLOR_A_ANISOTROPY`.
    Only the first is an opacity, so the other two keep the lane out of the
    fragment alpha, where the material channels' ordinary ``alpha_clip`` would
    discard geometry the builder never meant to hide. The payload split matters
    beyond that: a voxel whose asset set ``voxel_ndf`` carries the NDF anisotropy
    here, and that byte is what turns a stored axis into the mean of the half of
    the distribution the eye sees, in ``ndf_visible_normal()`` of
    ``shaders/common.wgsl``. Coverage of the same value means a partly empty cell
    and says nothing about the normal, so the two must not be conflated: an asset
    built with ``voxel_ndf`` off keeps its axis as it stands, turned toward the eye
    and nothing more. ``axis_normal`` and this field share a source but stay
    separate, because the first says a normal is an axis and the second says what
    the colour lane adds to it.
    """
    matrix = np.asarray(transform, dtype=np.float32)
    if matrix.shape != (4, 4):
        raise GeometryUploadError(
            "draw transform must be (4,4), got %s" % (matrix.shape,)
        )
    block = np.zeros(DRAW_PARAMS_LANES, np.float32)
    block[0:16] = matrix.T.reshape(-1)
    block[16:20] = np.asarray(color, np.float32)
    view = block.view(np.uint32)
    view[20] = int(np.float32(lod_error).view(np.uint32))
    view[21] = draw_space_lane(space)
    view[22] = int(two_sided) & 0xFFFFFFFF
    view[23] = np.int32(material_index).astype(np.uint32)
    view[24] = int(has_tangent) & 1
    view[25] = int(has_color) & 1
    view[26] = int(vertex_count) & 0xFFFFFFFF
    view[27] = int(index_count) & 0xFFFFFFFF
    view[28] = np.int32(node).astype(np.uint32)
    view[29] = np.int32(representation_index).astype(np.uint32)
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
    """Pack the ``(56,)`` float32 frame uniform described by ``FrameUniform``.

    Slots 36..47 carry the light direction, light colour and ambient term. No shader
    reads them -- shading is unlit by contract -- but they are part of the 56 slot
    layout the ``FrameUniform`` struct allocates, so a caller that sets them gets a
    stable record rather than a shifted field, and a lit preview path could appear
    without moving anything.
    """
    view_m = np.asarray(view, np.float32)
    proj_m = np.asarray(proj, np.float32)
    if view_m.shape != (4, 4) or proj_m.shape != (4, 4):
        raise GeometryUploadError("view and proj must both be (4,4)")
    block = np.zeros(FRAME_UNIFORM_LANES, np.float32)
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
            for position, component in enumerate(parts):
                try:
                    flat["%s.%d" % (key, position)] = float(component)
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


class SharedBuffers:
    """The device buffer trio one :class:`GeometryPayload` was uploaded into.

    Why this exists is a measurement rather than a preference. Tier D's 146 leaf
    placements pack from 3 distinct representations, and the vertex buffer holds
    *local* positions -- the instance transform is a per draw uniform, not baked
    geometry -- so 146 placements wanted 146 byte-identical copies of 3 payloads.
    That is 2 990 795 520 device bytes holding 78 685 440 of information, and the
    frame went DRAM bound on vertex fetch. Sharing the set is the difference between
    drawing a tree and re-reading it once per leaf.

    One payload, one set. Two counters, because two different questions get asked:

    ``holders``
        How many ``GpuGeometry`` objects draw through these buffers. A cache entry
        retired by eviction keeps its reference because it may still be in a live item
        list, and this count reaching zero is the only moment ``destroy()`` is allowed
        to run at all.
    ``cached``
        How many of those ``GeometryCache._entries`` still holds. That is what the
        device byte budget bounds: the moment the last cache-resident entry is gone the
        budget stops counting the bytes, whether or not a retired item still draws them.

    The payload keeps only a *weak* reference to a set. That is not tidiness: a strong
    reference would make the memo pin device allocations, so retiring a cache entry --
    the mechanism the ``GPUValidationError: Not enough memory left`` fix runs on --
    would stop freeing anything, and the budget would bound the entry map while the
    buffers grew behind it. Weak means the set dies with the last entry that draws it,
    exactly as an unshared buffer did, and ``holders`` stays what it always was: an
    instruction about whether an explicit release may reach the device, never a
    lifetime the cache has to honour.
    """

    def __init__(self, vertex_buffer: Any, index_buffer: Optional[Any],
                 voxel_buffer: Optional[Any], byte_size: int, owner: Any) -> None:
        self.vertex_buffer = vertex_buffer
        self.index_buffer = index_buffer
        self.voxel_buffer = voxel_buffer
        #: Exact allocation bytes, the same expressions used at create_buffer time.
        self.byte_size = int(byte_size)
        self.holders = 0
        self.cached = 0
        self.destroyed = False
        #: Recycled-address guard, the same check ``upload`` and ``_payload_for`` apply:
        #: ``id(geo)`` is a cache key and CPython hands the address to the next object.
        self.owner = owner

    def add_holder(self, in_cache: bool) -> int:
        """Register one entry against this set; return the device bytes it charges.

        A set is charged to the budget the first time it becomes reachable from the
        cache, so the 145th placement of one representation adds nothing to
        ``live_bytes`` -- which is the honest number, because it adds nothing to the
        device either.
        """
        charge = self.byte_size if (in_cache and self.cached == 0) else 0
        self.holders += 1
        if in_cache:
            self.cached += 1
        return charge

    def drop_cache(self) -> int:
        """Retire one cache-resident entry; return the device bytes the budget lost.

        The whole set is released only when no cache entry is left drawing it. Entries
        that survive outside the cache keep drawing and keep the bytes uncharged, which
        is the pre-sharing behaviour of an evicted ``GpuGeometry`` renamed, not a change
        in what the ceiling is allowed to under-report.
        """
        if self.cached <= 0:
            return 0
        self.cached -= 1
        return self.byte_size if self.cached == 0 else 0

    def drop_holder(self) -> bool:
        """Hand back one entry's reference; answer whether this was the last holder.

        Releasing a neighbour must not destroy a buffer another neighbour reads, so the
        caller only calls :meth:`destroy` when this says true.
        """
        if self.holders > 0:
            self.holders -= 1
        return self.holders <= 0

    def destroy(self) -> None:
        """Destroy the three buffers. Safe to call more than once.

        Same per-buffer swallow ruling as ``GpuGeometry.release`` documents, for the same
        reason: a teardown that raises half way would leave this set -- and every entry
        still drawing through it -- naming a destroyed buffer, and the next submit that
        names one is the uncatchable Rust panic rather than an exception.
        """
        if self.destroyed:
            return
        self.destroyed = True
        for buffer in (self.vertex_buffer, self.index_buffer, self.voxel_buffer):
            if buffer is None:
                continue
            try:
                buffer.destroy()
            except Exception:
                pass


@dataclass
class GeometryPayload:
    """The host side streams one decoded ``Geometry`` packs into.

    Every field here is a pure function of ``(geo, unit, colors_declared)``: the
    transform is not read by :func:`build_vertex_block`,
    :func:`pack_voxel_records` or :func:`element_ranges`, so two cache entries of
    one representation at two instance transforms want the same bytes.  The entry
    keeps the transform because the buffers belong to it; this keeps only what
    cannot differ between them.

    ``host_bytes`` is what this object itself holds in system memory, which is what
    the payload ceiling bounds.  The *device* total an entry of this payload costs is
    still summed inside :meth:`GeometryCache.upload`, from the buffers it actually
    created, so retiring a payload can never move the byte budget.
    """

    block: np.ndarray
    indices: np.ndarray
    meta: Dict[str, Any]
    ranges: List[ElementRange]
    records: Optional[np.ndarray]
    voxel_size: float
    voxel_count: int
    box_bounds: np.ndarray
    host_bytes: int
    owner: Any = None
    #: Weak reference to the device buffers these streams were uploaded into, alive
    #: while some entry still draws them. This is what a second placement of one
    #: representation joins instead of copying the payload to the device again; the
    #: payload keeps it weakly so retiring the last entry really does free the device.
    buffers: Optional[Any] = None


def pack_geometry_payload(
    geo: Any,
    unit: str = "voxel",
    colors_declared: Optional[bool] = None,
) -> GeometryPayload:
    """Pack ``geo`` into the transform independent streams an entry needs.

    This is :meth:`GeometryCache.upload` minus the device calls: the same three
    derivations, in the same order, reading the same three inputs.  Splitting it out
    is what makes the work memoisable; nothing here decides a pixel that
    ``upload`` did not already decide from the geometry alone.
    """
    name = _unit_name(unit)
    block, indices, meta = build_vertex_block(geo, name, colors_declared)
    is_voxel = str(getattr(geo, "kind", "mesh")) == "voxel"
    records = None
    voxel_size = 0.0
    voxel_count = 0
    box_bounds = np.zeros((2, 3), np.float32)
    if is_voxel and block.shape[0]:
        records, voxel_size = pack_voxel_records(geo, name)
        voxel_count = int(records.shape[0])
    if records is not None and voxel_count:
        # The hull of the boxes that will actually be drawn, from the same two
        # lanes the compute shader rasterizes against. No second pass over the
        # source geometry: the records are already in hand here, and a brick's
        # reach is exactly its centre lane plus its extent lane. A row with no
        # number in it leaves the hull zeroed, which is the absent box
        # ``voxel_cull_bounds`` falls back away from the hull on -- the centre span
        # grown by half a cell, and the renderer says when that is a brick.
        corners = np.stack([
            records[:, 0:3] - records[:, 24:27],
            records[:, 0:3] + records[:, 24:27],
        ])
        hull = np.stack([corners.min(axis=(0, 1)), corners.max(axis=(0, 1))])
        if bool(np.isfinite(hull).all()):
            box_bounds = hull.astype(np.float32)
    ranges = element_ranges(geo, int(indices.size))
    host_bytes = int(block.nbytes) + int(indices.nbytes)
    if records is not None and voxel_count:
        host_bytes += int(records.nbytes)
    return GeometryPayload(
        block=block,
        indices=indices,
        meta=meta,
        ranges=ranges,
        records=records if voxel_count else None,
        voxel_size=voxel_size,
        voxel_count=voxel_count,
        box_bounds=box_bounds,
        host_bytes=host_bytes,
        owner=_owner(geo),
    )


class GeometryCache:
    """Turns decoded ``Geometry`` objects into GPU buffers, once per representation.

    Keyed on the geometry identity and the transform bytes so the same representation
    shown at two instance transforms produces two independent ``GpuGeometry``
    objects: each carries its own ``transform``, which is the uniform the shader
    multiplies the vertices by, so the entries are separate draws even when they are
    the same leaves of one tree. What they no longer duplicate is the buffers. A
    payload's vertex data is local space and byte identical for every placement, so
    all entries made from one payload draw through one :class:`SharedBuffers`, and
    tier D's 146 leaf placements are 3 uploads rather than 146 -- 78 685 440 device
    bytes instead of the 2 990 795 520 identical ones they used to be, which is what
    had the frame reading vertices off DRAM instead of reading them once.

    Uploads are deduplicated while the same object is still referenced
    by the active item list. Every entry also keeps a weak reference to its
    source, because ``id()`` alone is not a stable key: CPython hands the same
    address to the next object after the old one is collected, and the cache
    would otherwise serve one geometry's buffers to another.

    The byte budget bounds how much device memory that identity map may hold --
    counting each buffer set once, because that is what the device holds.
    An asset's representation set is far larger than any usable selection
    history, and the size is header arithmetic rather than a measured accident:
    the biggest tree of the current asset set -- tier A, whose counts are read off
    its own ``ATRE`` header -- has 2 367 nodes, 1 231 representations, 1 362 151
    mesh vertices and 1 018 516 voxels. One interleaved vertex is
    :data:`VERTEX_STRIDE` bytes and one voxel costs the box of
    :data:`atreeviewer.render.voxel.INDICES_PER_VOXEL` indices plus its
    :data:`VOXEL_RECORD_SIZE` compute record on top of its eight vertices, so the
    asset is 1.4 GiB of buffers even with the part meshes shared and counted once.
    What a selection pays is per node: summed over each node's own mesh and voxel
    levels, the 1 372 nodes of that asset that carry geometry average 17.8 MiB and
    peak at 270.8 MiB, a 256 node selection is several GiB, and the whole node set
    extrapolates to 24 GiB. An unbounded cache was still holding gigabytes when the
    device started refusing new buffers with
    ``GPUValidationError: Not enough memory left``. Eviction is LRU by
    insertion order, which is the order the user touched the geometry in.
    """

    #: Default device bytes one cache may hold before it retires old entries.
    #: One GiB keeps some dozens of clicks of the largest tree resident, at the
    #: per node average its headers imply, while staying inside the memory a shared
    #: laptop GPU has to spare. A negative budget means "no bound", which is what the
    #: audit measured the failure of.
    DEFAULT_MAX_BYTES = 1 << 30

    #: Default system bytes one cache may hold for packed streams it has built once.
    #: The same figure as the device budget, and for the same reason: this is the same
    #: geometry counted the same way, in the memory that has more of it. It is not a
    #: second share of the device budget -- an entry costs device bytes and retires,
    #: a payload costs host bytes and is what the retirement threw away.
    #:
    #: The two ceilings bound different things and neither one is a share of the other.
    #: A representation drawn at 146 instance transforms is now charged to the *device*
    #: once -- the 146 leaf voxel placements of tier D are 3 distinct geometries, so 3
    #: buffer sets and 78 685 440 device bytes, not 2 990 795 520 -- while it is charged
    #: to the host once as well, because the packed streams behind those sets are the
    #: same 78 685 440 bytes whichever way they are counted. What the host ceiling is for
    #: is the pack: retire a payload and the next placement re-derives the streams, and on
    #: tier D that was 3.2 to 3.7 s of CPU per frame. One GiB therefore holds a whole
    #: voxel draw set's streams with more than ten times to spare, and still refuses to
    #: grow past what a machine has to spare for it.
    DEFAULT_PAYLOAD_MAX_BYTES = 1 << 30

    def __init__(self, device: Any, max_bytes: Optional[int] = None,
                 has_vertex_colors: Optional[bool] = None,
                 payload_max_bytes: Optional[int] = None) -> None:
        self._device = device
        self._entries: Dict[Tuple[int, bytes, str], GpuGeometry] = {}
        self._payloads: Dict[Tuple[int, str, Any], GeometryPayload] = {}
        self._payload_bytes = 0
        self._payload_ceiling = self._resolve_payload_max_bytes(payload_max_bytes)
        self._stats = {
            "uploads": 0,
            "hits": 0,
            "stale": 0,
            "vertex_bytes": 0,
            "index_bytes": 0,
            "evicted": 0,
            "evicted_bytes": 0,
            "payload_packs": 0,
            "payload_reuses": 0,
            "payload_stale": 0,
            "payload_evictions": 0,
            #: Distinct device buffer sets uploaded, and entries that joined a set a
            #: neighbour had already put on the device. ``uploads`` minus ``sets`` is the
            #: copy the sharing removed, and it is the number the tier D frame moved on.
            "sets": 0,
            "shares": 0,
        }
        self._live_bytes = 0
        self._max_bytes = self._resolve_max_bytes(max_bytes)
        #: The loaded asset's ``bHasVertexColors``, for uploads that do not name one.
        #: Format 5 stores a colour field for every mesh vertex whether or not the asset
        #: has colours, so this is the difference between gating on data and gating on a
        #: column that always exists. ``None`` means nobody said, which is what keeps a
        #: caller written before the flag reached here uploading what it always uploaded.
        self._has_vertex_colors = None if has_vertex_colors is None else bool(has_vertex_colors)

    @property
    def has_vertex_colors(self) -> Optional[bool]:
        """The asset-level colour answer this cache defaults to, or ``None``."""
        return self._has_vertex_colors

    @has_vertex_colors.setter
    def has_vertex_colors(self, value: Optional[bool]) -> None:
        """Record the loaded asset's colour fact for the uploads that follow.

        Setting it does not retire the entries made under the previous answer: the gate
        only decides the ``has_color`` lane of a ``DrawParams``, so a caller that switches
        assets clears the cache the way it already does for a device change.
        """
        self._has_vertex_colors = None if value is None else bool(value)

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

    @classmethod
    def _resolve_payload_max_bytes(cls, payload_max_bytes: Optional[int]) -> Optional[int]:
        """Turn the payload argument into a host byte ceiling, or ``None`` for unbounded.

        The payload memo has no environment override on purpose: the device ceiling is
        tunable from outside because the device runs out, and a second outside knob would
        let one run pack the geometry and the next reuse it, which is two different
        amounts of work for one picture. A negative value means unbounded; anything else
        is a byte count, and a ceiling smaller than one payload keeps that payload for the
        upload that built it and retires it for the next one, exactly as ``_evict``
        protects the newest entry.
        """
        if payload_max_bytes is None:
            return cls.DEFAULT_PAYLOAD_MAX_BYTES
        value = int(payload_max_bytes)
        return None if value < 0 else max(0, value)

    @property
    def payload_bytes(self) -> int:
        """System bytes held by the packed streams this cache remembers."""
        return self._payload_bytes

    @property
    def payload_max_bytes(self) -> Optional[int]:
        """Host byte ceiling in force for packed streams, or ``None`` when unbounded."""
        return self._payload_ceiling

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
        out["payload_entries"] = len(self._payloads)
        out["payload_bytes"] = self._payload_bytes
        out["payload_max_bytes"] = (
            -1 if self._payload_ceiling is None else self._payload_ceiling
        )
        return out

    def _touch_payload(self, key: Tuple[int, str, Any]) -> None:
        """Move one remembered packed stream to the most recent end."""
        entry = self._payloads.pop(key)
        self._payloads[key] = entry

    def _drop_payload(self, key: Tuple[int, str, Any]) -> int:
        """Forget one packed stream, answering the host bytes it was holding."""
        entry = self._payloads.pop(key, None)
        if entry is None:
            return 0
        self._payload_bytes -= entry.host_bytes
        return entry.host_bytes

    def _forget_payloads(self, geo_id: int) -> None:
        """Drop every packed stream of one geometry id."""
        for key in [key for key in self._payloads if key[0] == int(geo_id)]:
            self._drop_payload(key)

    def _evict_payloads(self, protect_newest: bool = True) -> int:
        """Retire least recently used packed streams until the host ceiling is met.

        Same shape as ``_evict`` and for the same reason: the newest payload is the one
        this call just built, and the order is a use order because a hit promotes. A
        payload nothing else can reach is freed here -- unlike an entry, whose buffers
        outlive the cache by design -- so this is what actually bounds the memory the
        memo costs.
        """
        if self._payload_ceiling is None:
            return 0
        newest = None  # type: Optional[Tuple[int, str, Any]]
        if protect_newest and self._payloads:
            newest = next(reversed(self._payloads))
        retired = 0
        while self._payload_bytes > self._payload_ceiling:
            victim = None
            for key in self._payloads:
                if key == newest:
                    continue
                victim = key
                break
            if victim is None:
                break
            self._drop_payload(victim)
            self._stats["payload_evictions"] += 1
            retired += 1
        return retired

    def _payload_for(self, geo: Any, unit: str,
                    colors_declared: Optional[bool]) -> GeometryPayload:
        """Return the packed streams of ``geo`` at ``unit``, packing them once.

        The key is ``(id(geo), unit, colors_declared)`` and deliberately holds no
        transform: what :func:`pack_geometry_payload` reads is the geometry, the drawn
        unit and that colour declaration, so a representation shown at a new instance
        transform wants the same bytes and only a new ``GpuGeometry`` around them. The
        declaration has no place in the *entry* key, per the ruling in :meth:`upload`,
        because two calls that name it differently for one object disagree about the asset;
        a memo has no such excuse for picking one of the two answers, and the argument is
        free to carry. ``None`` and ``False`` stay distinct because the pack treats them
        differently. The owner check is the same recycled-address guard ``upload`` applies
        to an entry, and it fails closed the same way: a payload whose geometry cannot be
        confirmed is packed again rather than served.
        """
        key = (id(geo), unit, colors_declared)
        hit = self._payloads.get(key)
        if hit is not None and hit.owner is not None and hit.owner() is not geo:
            self._drop_payload(key)
            self._stats["payload_stale"] += 1
            hit = None
        if hit is not None:
            self._stats["payload_reuses"] += 1
            self._touch_payload(key)
            return hit
        payload = pack_geometry_payload(geo, unit, colors_declared)
        self._payloads[key] = payload
        self._payload_bytes += payload.host_bytes
        self._stats["payload_packs"] += 1
        self._evict_payloads()
        return payload

    def _buffer_set_for(self, geo: Any,
                        payload: GeometryPayload) -> Tuple[SharedBuffers, bool]:
        """Return the device buffers holding ``payload``; return ``(set, was_uploaded)``.

        An already uploaded payload hands back the same set, which is the entire fix: the
        second placement of one representation costs one more entry and no bytes on the
        wire, because the vertex data it wants is the same local space bytes at a
        different uniform.

        The address guard runs again here and not only in :meth:`_payload_for`. A live set
        is reachable through a weak reference, so it is live because some entry is drawing
        it, and that entry came from this payload -- but a payload retired by the host
        ceiling is re-packed, and a re-pack of a recycled ``id()`` is exactly the case where
        the bytes on the device belong to a geometry that no longer exists. A set whose
        owner cannot be confirmed is uploaded again rather than served, the same way the
        entry and payload lookups fail closed.
        """
        reference = payload.buffers
        if reference is not None:
            shared = reference()
            if shared is not None and not shared.destroyed:
                owner = shared.owner
                if owner is None or owner() is geo:
                    return shared, False
            # Nothing of this geometry is drawing it. Let the payload drop the claim so a
            # retired set cannot be handed to anybody, and upload the real one below.
            payload.buffers = None
        device = self._device
        block = payload.block
        indices = payload.indices
        records = payload.records
        label = getattr(geo, "representation_index", -1)
        # COPY_SRC on the vertex and index pair because ARP merges these two streams into the
        # one attribute buffer and the one index buffer its visibility raster binds, and it
        # prefers a device copy for that: ``advrender/sources.py::_copyable`` tests exactly this
        # bit and ``_stage`` issues ``copy_buffer_to_buffer`` when a source carries it. Without
        # it every payload of a build is re-packed on the host by ``build_vertex_block`` and
        # uploaded a second time, which is what that stage's ``cpu_staged`` count and its
        # fallback note report. Nothing here pays for the bit: a vertex or index buffer has no
        # attachment format to preserve and no compression path to block, unlike ARP's depth
        # target (``advrender/context.py::_USAGE_DEPTH``), where the same flag was declined.
        vertex_buffer = None
        if block.shape[0]:
            vertex_buffer = device.create_buffer(
                label="atree-verts-%s" % label,
                size=max(4, int(block.nbytes)),
                usage=wgpu_buffer_usage("VERTEX", "COPY_DST", "COPY_SRC"),
            )
            device.queue.write_buffer(vertex_buffer, 0, block.tobytes())

        index_buffer = None
        if indices.size:
            index_buffer = device.create_buffer(
                label="atree-index-%s" % label,
                size=max(4, int(indices.nbytes)),
                usage=wgpu_buffer_usage("INDEX", "COPY_DST", "COPY_SRC"),
            )
            device.queue.write_buffer(index_buffer, 0, indices.tobytes())

        # COPY_SRC because the compute backend copies these records into the
        # per texture set block its single dispatch reads.
        voxel_buffer = None
        if records is not None:
            voxel_buffer = device.create_buffer(
                label="atree-voxels-%s" % label,
                size=max(16, int(records.nbytes)),
                usage=wgpu_buffer_usage("STORAGE", "COPY_DST", "COPY_SRC"),
            )
            device.queue.write_buffer(voxel_buffer, 0, records.tobytes())

        # Exact allocation sizes, the same expressions used at create_buffer time, so the
        # budget tracks what the device actually holds and not an estimate.
        byte_size = 0
        if vertex_buffer is not None:
            byte_size += max(4, int(block.nbytes))
        if index_buffer is not None:
            byte_size += max(4, int(indices.nbytes))
        if voxel_buffer is not None and records is not None:
            byte_size += max(16, int(records.nbytes))
        shared = SharedBuffers(
            vertex_buffer, index_buffer, voxel_buffer, byte_size, _owner(geo)
        )
        # Weak on purpose: the entries decide whether these buffers exist. See the class.
        payload.buffers = weakref.ref(shared)
        self._stats["sets"] += 1
        self._stats["vertex_bytes"] += int(block.nbytes)
        self._stats["index_bytes"] += int(indices.nbytes)
        if records is not None:
            self._stats["voxel_bytes"] = (
                self._stats.get("voxel_bytes", 0) + int(records.nbytes)
            )
        return shared, True

    def _detach(self, entry: GpuGeometry) -> int:
        """Retire one cache-resident entry from the sharing; return bytes the budget lost.

        A whole set leaves ``live_bytes`` only when this was the last cache entry drawing
        it, so a retired neighbour keeps the ceiling counting the memory a live neighbour
        still occupies. Nothing here destroys anything or touches the entry's buffers: the
        item list may still be naming them, which is the ruling ``_evict`` documents.
        """
        if not entry.in_cache:
            return 0
        entry.in_cache = False
        shared = entry.buffers
        released = int(entry.byte_size) if shared is None else shared.drop_cache()
        self._live_bytes -= released
        return released

    def _retire(self, entry: GpuGeometry) -> int:
        """Explicitly retire a cache entry: drop its claim, then its reference.

        The only path that reaches ``destroy``, and it reaches it through
        :meth:`GpuGeometry.release`, which declines unless this entry was the last holder.
        Releasing one placement of a payload therefore leaves the other 145 draws intact
        where it used to destroy the bytes they read -- and it still frees the device when
        the last placement goes, which is what keeps the byte budget real.
        """
        released = self._detach(entry)
        entry.release()
        return released

    def _touch(self, key: Tuple[int, bytes, str]) -> None:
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

        Sharing did not soften that, it made it load bearing: a retired entry is now
        one holder of a set other entries are drawing, so ``_detach`` hands back the
        cache's claim and nothing else. There is no destroy call reachable from this
        method, and ``test_no_retirement_path_can_destroy_a_shared_buffer`` fails if one
        is ever added.
        """
        if self._max_bytes is None:
            return 0
        newest = None  # type: Optional[Tuple[int, bytes, str]]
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
            # Charged back through the set, not through the entry: a retired sharer
            # released no memory, so charging it one would understate what lives here.
            self._stats["evicted"] += 1
            self._stats["evicted_bytes"] += self._detach(entry)
            retired += 1
        return retired

    @staticmethod
    def key_for(geo: Any, transform: np.ndarray, unit: str = "voxel") -> tuple:
        """The one key shape an entry of this cache lives under.

        Stated as a method so a caller that has to name a key -- a test that injects a
        recycled address, a future debug report -- cannot drift away from ``upload`` by
        rebuilding the tuple itself. The unit is the normalized name for the same reason:
        ``upload`` and ``_fake`` may hand the same granularity to the box expansion in two
        spellings, and one expansion must not occupy the byte budget twice.
        """
        matrix = np.ascontiguousarray(np.asarray(transform, np.float32).reshape(4, 4))
        return (id(geo), matrix.tobytes(), _unit_name(unit))

    def upload(self, geo: Any, transform: np.ndarray, unit: str = "voxel",
               has_vertex_colors: Optional[bool] = None) -> GpuGeometry:
        """Return the ``GpuGeometry`` for ``geo`` at ``transform``, drawn as ``unit``.

        The key holds ``id(geo)``, which CPython recycles once an object dies,
        so a hit is only accepted when the stored owner still resolves to this
        exact object. Without that check a short lived geometry would inherit
        the buffers of an unrelated representation that happened to use the same id.

        The key holds the drawn unit as well, and that is what lets the HUD's
        granularity row work with no invalidate call anywhere: the two units of one
        representation are two different buffer sets -- different vertex counts, different
        records -- served from one geometry object, so one entry per
        (geometry, transform, unit) is the honest shape of the cache. Switching back is
        then a hit rather than a second expansion, which is what the LRU is for.

        The entry is per transform; the buffers are not. ``transform`` reaches the shader
        as a uniform, so 146 placements of one representation read one
        :class:`SharedBuffers`, which :meth:`_buffer_set_for` finds through the payload's
        weak reference and reference counts. The budget charges the set once, and
        :meth:`GpuGeometry.release` destroys it only when the last entry naming it goes.

        ``has_vertex_colors`` is the asset header's answer for the colour field of a mesh
        representation, which format 5 stores whether or not the asset has colours. Left at
        ``None`` the cache's own answer serves, and when that is ``None`` too the column's
        presence decides. It needs no place in the key because it is a fact about the asset
        rather than about the buffers: two calls that name it differently for one object
        disagree about the asset, and the second is not a picture anyone can look at.

        A new entry is placed at the most recent end of the LRU order and may
        retire older entries to stay inside the byte budget; a hit only refreshes
        the order, because the budget was already satisfied. A device that
        refuses the allocation raises out of this method before the entry is
        stored, so ``live_bytes`` never counts buffers the cache does not own.
        The buffers made before the failure are only held by this frame, and
        wgpu-py releases them once the exception's traceback is cleared.
        """
        matrix = np.ascontiguousarray(np.asarray(transform, np.float32).reshape(4, 4))
        unit = _unit_name(unit)
        key = self.key_for(geo, matrix, unit)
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
            self._detach(hit)
            self._stats["stale"] += 1
            hit = None
        if hit is not None:
            self._stats["hits"] += 1
            self._touch(key)
            return hit

        colors_declared = (
            self._has_vertex_colors if has_vertex_colors is None else has_vertex_colors
        )
        payload = self._payload_for(geo, key[2], colors_declared)
        meta = payload.meta
        # One payload, one buffer set. The second placement of a representation lands here
        # with the same three device buffers the first one uploaded, which is the whole
        # performance claim of this method.
        shared, uploaded_set = self._buffer_set_for(geo, payload)
        notes = list(meta["notes"])
        voxel_count = payload.voxel_count
        voxel_size = payload.voxel_size
        box_bounds = payload.box_bounds
        # A geometry whose material split cannot be derived raises here. It is not
        # degraded to material 0: that would paint a whole representation in one colour and
        # the caller would never hear about it.
        ranges = payload.ranges

        bounds = np.asarray(getattr(geo, "bounds", np.zeros((2, 3), np.float32)), np.float32)
        entry = GpuGeometry(
            representation_index=int(getattr(geo, "representation_index", -1)),
            kind=str(getattr(geo, "kind", "mesh")),
            space=normalize_draw_space(
                getattr(geo, "space", DRAW_SPACE_LOCAL)),
            lod_error=float(getattr(geo, "lod_error", 0.0) or 0.0),
            vertex_count=int(payload.block.shape[0]),
            index_count=int(payload.indices.size),
            vertex_buffer=shared.vertex_buffer,
            index_buffer=shared.index_buffer,
            ranges=ranges,
            has_tangent=bool(meta["has_tangent"]),
            has_color=bool(meta["has_color"]),
            bounds=bounds.reshape(2, 3) if bounds.size == 6 else np.zeros((2, 3), np.float32),
            transform=matrix,
            notes=notes,
            owner=_owner(geo),
            voxel_buffer=shared.voxel_buffer,
            voxel_count=voxel_count,
            voxel_size=voxel_size,
            unit=key[2],
            box_bounds=box_bounds,
            voxel_ndf=1 if int(getattr(geo, "voxel_ndf", 0) or 0) else 0,
            byte_size=shared.byte_size,
            buffers=shared,
        )
        entry.in_cache = True
        self._entries[key] = entry
        # Charged through the set, not through the entry: 145 of these 146 placements add
        # nothing to the device, and the budget says so.
        self._live_bytes += shared.add_holder(True)
        self._stats["uploads"] += 1
        if not uploaded_set:
            # This entry added a draw, not a buffer set. The pair with ``sets`` is what
            # shows the sharing working: tier D's 146 leaves are 3 sets and 143 shares.
            self._stats["shares"] += 1
        self._evict(protect_newest=True)
        return entry

    def release(self, geo: Any, transform: Optional[np.ndarray] = None) -> None:
        """Retire cache entries and free their buffers once nothing draws them.

        With one transform this retires that placement: the shared buffers stay alive for
        every other placement of the same payload, and the device is reached only when this
        was the last holder. With no transform it retires the whole geometry -- every
        placement plus the packed streams behind them -- so the last one does destroy, which
        is what the caller means by asking. Both halves are pinned by
        ``test_an_explicit_release_still_destroys``.
        """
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
                self._retire(entry)
        if matrix is None:
            # No transform named means this geometry is being retired rather than one
            # of its placements, and a retired geometry has no stream worth remembering.
            # A named transform leaves the payload alone: the other placements of the
            # same representation still want those exact bytes.
            self._forget_payloads(id(geo))

    def clear(self) -> None:
        """Destroy every cached buffer. The cache stays usable afterwards.

        Entries go through :meth:`_retire`, so a set shared by 146 placements is destroyed
        once, by the last one, and not 146 times.
        """
        for entry in list(self._entries.values()):
            self._retire(entry)
        self._entries.clear()
        self._live_bytes = 0
        self._payloads.clear()
        self._payload_bytes = 0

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


def transform_for(resource: Any, node: int, representation_index: int) -> np.ndarray:
    """Resolve the 4x4 model matrix a draw needs for one representation.

    ``local`` space representations are placed by their node transform. ``assembly``
    space ones (BVH voxel proxies) are already in world coordinates and
    taking their node transform would apply the instance matrix twice, so they
    always get the identity. The rule lives here so callers cannot get it wrong, and
    it is read through the same :data:`DRAW_SPACE_LANES` table the draw record is
    packed with, so the transform rule and lane 21 cannot drift apart.

    A space that is not in that table raises. It used to fall through to the local
    branch, which is the fail-open half of this function: a token the reader never
    produced -- a retired spelling, a truncated reply, a renamed constant that missed
    one call site -- drew the geometry under a transform it was never meant to
    inherit, and nothing said so.

    A representation whose space cannot be read is an error, not a ``local`` guess:
    ``core.hierarchy.space_name`` raises precisely because no transform rule
    applies to a representation no node references, and the guess that used to live here
    drew the geometry under the instance matrix it was never meant to inherit.
    The call site reports ``last_error`` and keeps the identity, so the failure is
    loud where it can be seen and never silently misplaced on screen.

    The node transform follows the same rule. A ``None`` is the documented "this
    node has no instance" answer and means the origin, and ``(4,4)`` plus ``(3,4)``
    are the shapes core produces; an exception, a non numeric value or any other
    shape raises instead of falling back to the identity, because an identity here
    draws a representation at the world origin, which looks exactly like a
    representation that belongs there.
    """
    try:
        space = str(resource.representation_space(representation_index))
    except GeometryUploadError:
        raise
    except Exception as exc:
        raise GeometryUploadError(
            "representation %d has no readable space (%s), so no transform rule applies"
            % (int(representation_index), _one_line(exc))
        ) from exc
    token = normalize_draw_space(space)
    if token == DRAW_SPACE_ASSEMBLY:
        return np.eye(4, dtype=np.float32)
    matrix = np.eye(4, dtype=np.float32)
    try:
        value = resource.node_transform(node)
    except GeometryUploadError:
        raise
    except Exception as exc:
        raise GeometryUploadError(
            "node %d has no readable transform (%s), so a local space representation "
            "cannot be placed" % (int(node), _one_line(exc))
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
