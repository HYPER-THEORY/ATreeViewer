"""ARP geometry sources: the merged draw set (owner dev2, SPEC section 6.5).

What this module owns
---------------------

ARP resolves visibility by rasterising the visible set into one ``rgba32uint`` buffer and
then shading each draw inside its own scissor box (SPEC section 0). Both halves want one
geometry input a shader can index by draw id, so this module turns the draw records the
renderer already resolved (``renderer._draws``, ``renderer.py:231-299``) into four device
buffers:

``arp_vertices``
    one merged stream of interleaved attribute records -- the layout ``shaders/mesh.wgsl``
    declares as ``MeshVertex`` (eight ``vec4`` slots, :data:`VERTEX_STRIDE` bytes each). One
    distinct payload occupies the stream once, so the raster pass binds it once and the
    shading pass can pull an attribute out of a storage array. A payload is the byte content
    a ``GpuGeometry`` entry was uploaded from, not the entry: a representation drawn at 146
    instance transforms is 146 table rows over 3 slices, because ``render/geometry.py``
    packs one representation once and hands every placement the same block (:func:`plan`
    keys its dedup on the same inputs that payload memo keys on).
``arp_indices``
    one merged uint32 index stream. Each distinct range of each payload gets its own run,
    so a range's ``index_base`` is its own offset rather than an offset into a shared copy,
    and two placements of one payload drawing one range address the same run.
``arp_draw_params``
    the renderer's own 128 byte ``DrawParams`` records, copied byte for byte. Nothing here
    re-packs a lane, so the shading pass reads the exact record the shipped pipeline packed
    and a colour, a ``two_sided`` flag or a ``color_a_data`` payload cannot drift between the
    two pipelines. ``voxel_compute.VoxelComputeRaster`` assembles its merged dispatch the
    same way (``voxel_compute.py:1241-1320``), which is the precedent this follows.
``arp_draws``
    the ``array<ArpDraw>`` table, sixteen uint32 lanes / 64 bytes per record, in the field
    order ``shaders/arp_abi.wgsl:160-177`` writes. Table order and buffer order agree, so a
    visibility texel's draw id indexes both.

Both node representations participate in the visibility raster and are told apart by the
record's flags: a mesh representation as its imported triangles, a voxel representation as
the CPU expanded boxes the shipped triangle path already draws, which is what
``ARP_FLAG_VOXEL`` and ``ARP_FLAG_AXIS_NORMAL`` say. The shipped frame replaces a voxel
range's triangle draw with the compute resolve (``renderer.py:2457-2470``); ARP has no
compute voxel backend, so a voxel range stays in this table as geometry and is never dropped
on that account.

Staging deduplicates by payload content (see :func:`_payload_key`) and prefers
``encoder.copy_buffer_to_buffer``, so no vertex byte crosses to the host twice and none
crosses at all. Keying that dedup on ``id(geo)`` instead cost the shipped cherry tree 146
attribute slices for 3 distinct payloads -- 2 392 636 416 bytes of ``arp_vertices`` against
the 2 147 483 644 byte ceiling this device binds at -- which is the defect :func:`plan`
closes and :func:`binding_problems` refuses to hide. That preference has one
condition, which is the source's: the buffer has to carry ``COPY_SRC``, and the shared upload
does ask for it (``geometry._buffer_set_for`` creates ``VERTEX|COPY_DST|COPY_SRC`` and
``INDEX|COPY_DST|COPY_SRC``). The bit is what the fallback is for rather than decoration -- on
wgpu-py 0.33.0 a copy from a buffer without it is refused by ``wgpuCommandEncoderFinish`` with
a ``GPUValidationError``, measured, and it is refused at ``finish()`` for the whole encoder, so
one uncopyable payload would take the rest of the merged set down with it. A geometry whose
buffers cannot be named as a copy source -- a borrowed table, a hand-made one -- is therefore
staged from the decoded geometry instead, through the very same
:func:`atreeviewer.render.geometry.build_vertex_block` that filled the shipped buffers, and the
build says so in a note and in ``counts["cpu_staged"]``. A geometry that can be neither copied
nor re-packed is dropped, counted in ``counts["dropped"]`` and named in a note, because contract
10.3 forbids letting a frame lose geometry silently.

Contracts this module keeps
---------------------------

* Nothing outside ARP changes. The shipped pipeline is read only through the records the
  renderer built; no renderer behaviour is modified and no renderer buffer is written to.
* ``render`` stays Qt free (contract section 7): this module imports ``wgpu``, ``numpy`` and
  two render-layer modules, and nothing else.
* ``_buffer_unusable`` semantics are preserved. Naming a destroyed buffer inside a submitted
  command aborts the process with a Rust panic and no Python exception
  (``renderer.py:2473-2483``), so a record whose geometry the caller released leaves the table
  here instead of reaching that point. The predicate is the renderer's, mirrored rather than
  imported: a module level import of ``renderer`` from here would be a real cycle the moment
  dev8 wires the seam.
* Every error message is one ASCII line and every degenerate input answers with a value:
  :meth:`ArpDrawSet.screen_rect` returns ``None`` for a record it cannot place and a zero
  area rect for a record that is off screen, and never raises.
* A buffer is never destroyed while a submitted command may still read it. A grown buffer is
  retired by dropping the reference (``renderer.py:1629-1648``); :meth:`ArpDrawSet.dispose`
  and :meth:`ArpSourceCache.dispose` -- explicit caller intent at a moment the caller
  controls -- are the only routes that destroy.
* A merged stream is never bound past what the device can bind. :func:`binding_limit` reads
  ``max-storage-buffer-binding-size`` off ``device.limits`` and :func:`build` refuses the
  frame, before allocating, with the byte count, the limit and the remedy in one sentence.
  wgpu's own answer to an over limit binding is to reject the bind group and leave the pass
  with ``frames: 0``, which renders an empty frame while the panel still shows a picture --
  the one outcome this repository treats as worse than not drawing at all.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

import wgpu

from ..geometry import DRAW_PARAMS_SIZE, VERTEX_STRIDE
from . import params as arp_params

__all__ = [
    "ARP_FLAG_VOXEL",
    "ARP_FLAG_TWO_SIDED",
    "ARP_FLAG_HAS_TANGENT",
    "ARP_FLAG_HAS_COLOR",
    "ARP_FLAG_AXIS_NORMAL",
    "FLAG_BITS",
    "DRAW_FIELDS",
    "DRAW_WORDS",
    "DRAW_BYTES",
    "PARAM_LANES",
    "INDICES_PER_PRIMITIVE",
    "NO_PARAMS",
    "NO_NODE",
    "ROLE_VERTEX",
    "ROLE_INDEX",
    "ROLE_PARAMS",
    "ROLE_TABLE",
    "BUFFER_USAGES",
    "ArpSourceError",
    "ArpDrawRecord",
    "ArpDrawSet",
    "ArpSourceCache",
    "buffer_unusable",
    "BINDING_LIMIT_KEYS",
    "BINDING_LIMIT_REMEDY",
    "binding_limit",
    "binding_problems",
    "pack_draw_table",
    "plan",
    "draw_signature",
    "build",
]

# ---------------------------------------------------------------------------
# The ABI this module writes
# ---------------------------------------------------------------------------

#: ``ArpDraw.flags`` bits, mirroring ``shaders/arp_abi.wgsl:49-53`` bit for bit.
#: ``tests/test_advrender_sources.py`` reads the same names out of that file, so the two
#: halves of the mirror cannot drift apart quietly.
ARP_FLAG_VOXEL = 1
ARP_FLAG_TWO_SIDED = 2
ARP_FLAG_HAS_TANGENT = 4
ARP_FLAG_HAS_COLOR = 8
ARP_FLAG_AXIS_NORMAL = 16

#: Bit to name, for notes and for the tests. An unmapped bit is reported as its number.
FLAG_BITS = (
    (ARP_FLAG_VOXEL, "voxel"),
    (ARP_FLAG_TWO_SIDED, "two_sided"),
    (ARP_FLAG_HAS_TANGENT, "has_tangent"),
    (ARP_FLAG_HAS_COLOR, "has_color"),
    (ARP_FLAG_AXIS_NORMAL, "axis_normal"),
)

#: The field order of one ``ArpDraw`` record. This tuple *is* the packing order; the WGSL
#: struct is the authority and the test compares the two by name, because the struct's
#: comments carry lane ranges rather than lane numbers (SPEC section 4).
DRAW_FIELDS = (
    "vertex_base",
    "index_base",
    "index_count",
    "flags",
    "node",
    "representation",
    "material",
    "prim_base",
    "prim_count",
    "first_index",
    "params_row",
    "color_a_data",
    "spare_0",
    "spare_1",
    "spare_2",
    "spare_3",
)

#: Lanes and bytes of one table record. Sixteen u32 is 64 bytes, which is also the stride a
#: ``array<ArpDraw>`` storage binding reads at.
DRAW_WORDS = len(DRAW_FIELDS)
DRAW_BYTES = DRAW_WORDS * 4

#: Every ARP range is a triangle list, which is what lets ``prim_base`` be ``index_base / 3``
#: exactly. Staging pads a range whose count is not a whole primitive so the division stays
#: lossless for every record after it as well.
INDICES_PER_PRIMITIVE = 3

#: ``ArpDraw.params_row`` for a record with no ``DrawParams`` behind it. The analytic ground
#: plane is the only such record, and a pass must not index ``arp_draw_params`` with it.
NO_PARAMS = 0xFFFFFFFF

#: ``ArpDraw.node`` when the record names no node. The lane is ``i32``, so a negative value
#: is written through the sign bit and read back signed.
NO_NODE = -1

#: The ``DrawParams`` lanes this module reads, mirrored from ``shaders/common.wgsl:72-87``.
#: The unsigned ones are reached through a uint32 view of the float32 record, exactly as
#: ``geometry.pack_draw_params`` wrote them, which is why reading a lane here cannot disagree
#: with the record the shipped pipeline bound.
PARAM_LANES = {
    "lod_error": 20,
    "space": 21,
    "two_sided": 22,
    "material_index": 23,
    "has_tangent": 24,
    "has_color": 25,
    "vertex_count": 26,
    "index_count": 27,
    "node": 28,
    "representation_index": 29,
    "axis_normal": 30,
    "color_a_data": 31,
}

#: How many distinct sentences one build may accumulate. The shape of ``channels.NOTE_LIMIT``
#: but smaller on purpose: source notes repeat per rebuild, so an unbounded list would grow
#: with the frames rather than with the conditions.
NOTE_LIMIT = 8

#: Roles of the four buffers, which are also the keys of the cache's size keyed pool.
ROLE_VERTEX = "arp_vertices"
ROLE_INDEX = "arp_indices"
ROLE_PARAMS = "arp_draw_params"
ROLE_TABLE = "arp_draws"

#: Usage flags per role. ``STORAGE`` everywhere because the shading pass reads all four as
#: storage arrays; ``VERTEX``/``INDEX`` because the visibility raster is a raster pass that
#: binds the merged streams once for the whole table and offsets per draw; ``COPY_SRC`` because
#: a merged stream has to be readable back -- the diagnostics pass and the GPU cases of
#: ``tests/test_advrender_sources.py`` both ask what a frame actually put in the table, and the
#: shipped precedent for combining the two is the indirect argument buffer of
#: ``voxel_compute.py:571-576``, which is ``INDIRECT|STORAGE|COPY_DST|COPY_SRC``.
BUFFER_USAGES = {
    ROLE_VERTEX: ("STORAGE", "VERTEX", "COPY_DST", "COPY_SRC"),
    ROLE_INDEX: ("STORAGE", "INDEX", "COPY_DST", "COPY_SRC"),
    ROLE_PARAMS: ("STORAGE", "COPY_DST", "COPY_SRC"),
    ROLE_TABLE: ("STORAGE", "COPY_DST", "COPY_SRC"),
}


class ArpSourceError(RuntimeError):
    """ARP could not produce, hold or answer from a merged draw set."""

    def __init__(self, detail: str) -> None:
        super().__init__(_plain(detail))


def _plain(value: Any) -> str:
    """``value`` as one printable ASCII line, so an error survives the CLI envelope."""
    text = str(value)
    text = "".join(char if 32 <= ord(char) < 127 else " " for char in text)
    text = " ".join(text.split())
    return text.encode("ascii", "backslashreplace").decode("ascii")


def buffer_unusable(buffer: Any) -> bool:
    """True when a stage may not name ``buffer`` to the device.

    The renderer's predicate (``renderer.py:302-313``) restated rather than imported, for the
    cycle reason this module's docstring gives. A missing buffer is always unusable and the
    ``destroyed`` flag is honoured when a binding offers one, which is all this binding can
    offer: wgpu-py 0.33 has no post-mortem query.
    """
    if buffer is None:
        return True
    return bool(getattr(buffer, "destroyed", False))


def _copyable(buffer: Any) -> bool:
    """Whether ``buffer`` may be the source of ``copy_buffer_to_buffer``.

    ``BufferUsage.COPY_SRC`` is the whole test. A stand-in that reports no usage mask is
    treated as copyable, because a real wgpu buffer always reports one and the device is the
    authority for anything else.
    """
    usage = getattr(buffer, "usage", None)
    if usage is None:
        return True
    try:
        return bool(int(usage) & int(wgpu.BufferUsage.COPY_SRC))
    except (TypeError, ValueError):
        return True


def _u32(value: Any) -> int:
    """``value`` clipped to one uint32 lane, keeping the sign bit of a negative input."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    return number & 0xFFFFFFFF


def _i32(value: Any) -> int:
    """``value`` read back as the signed integer an ABI lane carries."""
    lane = _u32(value)
    return lane - 0x100000000 if lane >= 0x80000000 else lane


def _round4(value: int) -> int:
    """``value`` up to the next multiple of four, the buffer and copy alignment step."""
    return int(value) + 3 & ~3


#: The storage binding ceiling, in the two spellings it is found in. ``device.limits`` on
#: wgpu-py 0.33.0 is kebab cased, the WebGPU IDL and any host side stand-in are snake
#: cased; both are read because guessing wrong here reads no limit and skips the guard.
BINDING_LIMIT_KEYS = (
    "max-storage-buffer-binding-size",
    "max_storage_buffer_binding_size",
)

#: The remedy half of a refusal sentence. A guard that only names a number is a bug report
#: the reader cannot act on, and the switch that fixes this one is in the panel.
BINDING_LIMIT_REMEDY = (
    "draw a smaller level of detail, raise arp.lod.bias, keep less of the tree in "
    "camera.clip, or turn arp off -- the shipped path draws the frame either way"
)


def binding_limit(device: Any) -> Optional[int]:
    """The largest buffer ``device`` may bind as a storage buffer, or ``None``.

    The ceiling that matters for the merged streams: all four are bound as storage, so the
    smallest of the reported limits is the one a bind group is checked against. ``None`` for
    a device that names none -- a stand-in, an old binding, a query that failed -- because an
    invented ceiling would refuse frames the device accepts, which is the same class of harm
    as binding past one.
    """
    limits = getattr(device, "limits", None)
    if limits is None:
        return None
    found: Optional[int] = None
    for name in BINDING_LIMIT_KEYS:
        value = None
        try:
            value = limits.get(name)
            if value is None:
                value = limits.get(name.replace("-", "_"))
        except AttributeError:
            value = getattr(limits, name.replace("-", "_"), None)
        except Exception:  # noqa: BLE001 -- an unreadable limit is no limit
            value = None
        if value is None:
            continue
        try:
            number = int(value)
        except (TypeError, ValueError):
            continue
        if number <= 0:
            continue
        found = number if found is None else min(found, number)
    return found


def binding_problems(sizes: Dict[str, int], limit: Optional[int]) -> List[str]:
    """One sentence per stream ``sizes`` that ``limit`` cannot bind.

    Each line names the role, the byte count that was planned, the ceiling, the device key
    the ceiling came from and what to do about it. This is the whole point of the check: the
    device reports an over limit binding by refusing the bind group, and a refused bind group
    is a stage that renders nothing while the panel keeps showing a frame -- so the
    explanation has to arrive before the binding does, in words.
    """
    if not limit:
        return []
    problems: List[str] = []
    for role in (ROLE_VERTEX, ROLE_INDEX, ROLE_PARAMS, ROLE_TABLE):
        try:
            size = int(sizes.get(role, 0) or 0)
        except (TypeError, ValueError):
            continue
        if size <= int(limit):
            continue
        _note(problems, "the arp stream %s would be %d bytes, over this device's storage "
              "binding limit of %d bytes (device.limits['%s']), so the frame is refused "
              "instead of bound: %s" % (
                  role, size, int(limit), BINDING_LIMIT_KEYS[0], BINDING_LIMIT_REMEDY))
    return problems


def _binding_refusal(sizes: Dict[str, int], device: Any) -> Optional[ArpSourceError]:
    """The error a build raises when ``device`` cannot bind ``sizes``, or ``None``.

    One line even for several streams, because the renderer copies a build failure into a
    frame note and into ``stats()['arp']['reason']`` verbatim.
    """
    problems = binding_problems(sizes, binding_limit(device))
    if not problems:
        return None
    return ArpSourceError(_plain("; ".join(problems)))


# ---------------------------------------------------------------------------
# One table record
# ---------------------------------------------------------------------------


@dataclass
class ArpDrawRecord:
    """One ``ArpDraw`` entry, plus the cpu side facts the shading pass reads for itself.

    The first sixteen fields are the ABI, in ABI order, and :meth:`as_words` writes exactly
    those. ``world_box``, ``shade_corners`` and ``source_position`` are deliberately outside
    the record: where a draw lands on screen is a property of this frame's camera, not of the
    geometry stream, and the struct has no lane for either.
    """

    vertex_base: int = 0
    index_base: int = 0
    index_count: int = 0
    flags: int = 0
    node: int = NO_NODE
    representation: int = 0
    material: int = 0
    prim_base: int = 0
    prim_count: int = 0
    first_index: int = 0
    params_row: int = NO_PARAMS
    color_a_data: int = 0
    spare_0: int = 0
    spare_1: int = 0
    spare_2: int = 0
    spare_3: int = 0
    #: ``(2, 3)`` world space box of the geometry this record draws, or ``None`` when there is
    #: no usable box: the analytic ground plane, or a representation whose stored box is
    #: absent. ``advrender.ao`` and ``advrender.shadow`` read this one; the scissor prefers
    #: :attr:`ArpDrawRecord.shade_corners`, which is what this box was wrapped from.
    world_box: Any = field(default=None, repr=False, compare=False)
    #: The ``(8, 4)`` float64 homogeneous world corners of the box above *before* it was
    #: wrapped: the local box's own eight corners taken through the draw's model. The scissor
    #: is projected off these, because they bound the geometry the row paints while
    #: ``world_box`` bounds them. ``None`` exactly where ``world_box`` is ``None``, and for
    #: every record a caller built by hand, which is the case that keeps such a record
    #: answering with the rect it always answered with.
    shade_corners: Any = field(default=None, repr=False, compare=False)
    #: Index of the source record in the list :func:`build` was handed, so a note points at
    #: the row ARP produced rather than at the draw the renderer made.
    source_position: int = -1
    #: The shipped material bind group of that draw, borrowed, not owned. ``arp_shade.wgsl``
    #: binds group 2 per record (SPEC 6.5), and the only honest source for it is the group
    #: ``renderer._rebuild_draws`` built from the current table. :meth:`ArpDrawSet.dispose`
    #: never touches it; :attr:`ArpDrawSet.pinned` keeps the ``_Draw`` that owns it alive for
    #: as long as this record can be bound, which is what stops a submitted frame naming a
    #: destroyed bind group.
    material_group: Any = field(default=None, repr=False, compare=False)
    #: How much of ``world_box`` this record's geometry spreads its surface over, in
    #: ``[0, 1]``: an area over the box's own shell area -- triangles for a mesh row,
    #: exposed cell faces for a voxel row. 1.0 is a closed box.
    #: Outside the ABI with the box it describes -- SPEC 6.5 gives the record no lane
    #: for it -- and read by exactly one consumer, ``advrender.ao._box_records``, which
    #: uploads it in the pad lane of the DFAO table. A hull is the right thing to
    #: scissor and the wrong thing to occlude with, and this is the number that says
    #: how wrong.
    box_fill: float = field(default=1.0, repr=False, compare=False)

    def as_words(self) -> Tuple[int, ...]:
        """The record as the sixteen uint32 lanes the table buffer holds."""
        return tuple(_u32(getattr(self, name)) for name in DRAW_FIELDS)

    @classmethod
    def from_words(cls, words: Sequence[int]) -> "ArpDrawRecord":
        """Rebuild a record from sixteen uint32 lanes, reading the signed lanes back signed."""
        lane = [int(value) for value in words]
        if len(lane) != DRAW_WORDS:
            raise ArpSourceError(
                "an arp draw record is %d lanes, got %d" % (DRAW_WORDS, len(lane)))
        values = dict(zip(DRAW_FIELDS, lane))
        for name in ("node", "material", "representation"):
            values[name] = _i32(values[name])
        return cls(**values)

    @property
    def analytic(self) -> bool:
        """True for a record with no geometry and no params row: the ground plane row."""
        return self.index_count == 0 and self.params_row == NO_PARAMS

    def flag_names(self) -> Tuple[str, ...]:
        """The set bits, named as ``arp_abi.wgsl`` names them."""
        return tuple(name for bit, name in FLAG_BITS if self.flags & bit)


def pack_draw_table(records: Sequence[ArpDrawRecord]) -> np.ndarray:
    """``records`` as one flat ``(16 * n,)`` uint32 array, ready for ``write_buffer``.

    :data:`DRAW_FIELDS` is the order. Once ``advrender/abi.py`` (dev1) lands, its
    ``pack_draw_table`` is the intended owner of this loop and the integrator should route
    here through it; the local one keeps ``sources`` importable before that merge, and the
    same ABI test pins the order either way.
    """
    if not records:
        return np.zeros(DRAW_WORDS, np.uint32)
    rows = np.array([record.as_words() for record in records], np.uint32)
    return rows.reshape(-1)


# ---------------------------------------------------------------------------
# Reading a draw record
# ---------------------------------------------------------------------------


def _param_words(row: Any) -> Optional[np.ndarray]:
    """The uint32 view of one ``DrawParams`` record, or ``None`` when it is unreadable.

    Accepts what the renderer stores on a ``_Draw`` -- the ``(32,)`` float32 array of
    ``renderer.py:1672`` -- as well as the raw 128 bytes, so a caller that kept the buffer
    slice instead of the array still lands on the same lanes. A record of any other length is
    refused rather than guessed at: a short row would read another draw's lanes as its own.
    """
    if row is None:
        return None
    try:
        if isinstance(row, (bytes, bytearray)) or getattr(row, "dtype", None) == np.dtype(
                np.uint8):
            raw = bytes(row)
            if len(raw) != DRAW_PARAMS_SIZE:
                return None
            block = np.frombuffer(raw, dtype=np.float32)
        else:
            block = np.asarray(row, np.float32).reshape(-1)
    except (TypeError, ValueError):
        return None
    if block.size != DRAW_PARAMS_SIZE // 4:
        return None
    return np.ascontiguousarray(block).view(np.uint32)


def _lane(words: Optional[np.ndarray], name: str) -> Optional[int]:
    """One named ``DrawParams`` lane as a uint32, or ``None`` without the record."""
    if words is None:
        return None
    return int(words[PARAM_LANES[name]])


def _readable_box(value: Any) -> Optional[np.ndarray]:
    """``value`` as a finite, ordered ``(2, 3)`` box, or ``None`` when it is not one.

    The absence rule is ``renderer._box_is_absent`` (``renderer.py:316-336``): an all zero box
    is what the decoder writes for a point set with no points and what the geometry layer
    falls back to for a box it could not read, so it means "no box", not "flattened onto the
    origin". Reading one as real would place a representation at world zero that no draw
    covers.
    """
    if value is None:
        return None
    try:
        box = np.asarray(value, np.float32).reshape(2, 3)
    except (TypeError, ValueError):
        return None
    if not bool(np.all(np.isfinite(box))) or bool(np.any(box[1] < box[0])):
        return None
    if not bool(np.any(box)):
        return None
    return box


def _local_box(draw: Any) -> Optional[np.ndarray]:
    """The local space box a draw actually paints, before the model transform.

    Prefers ``box_bounds`` -- the hull of the boxes a voxel representation draws, which a
    brick reaches past -- and otherwise grows ``bounds`` by half a cell. That is the order of
    preference and the arithmetic of ``renderer.voxel_cull_bounds`` (``renderer.py:434-490``),
    and it is the difference between a scissor box that contains a brick draw and one that
    clips it.
    """
    hull = _readable_box(getattr(draw, "box_bounds", None))
    if hull is not None:
        return hull
    stored = _readable_box(getattr(draw, "bounds", None))
    if stored is None:
        return None
    try:
        size = float(getattr(draw, "voxel_size", 0.0) or 0.0)
    except (TypeError, ValueError):
        size = 0.0
    if size > 0.0:
        half = np.float32(size * 0.5)
        return np.stack([stored[0] - half, stored[1] + half]).astype(np.float32)
    return stored


#: Triangles a single geometry's hull fill may cost to measure. A sprite sheet and a
#: scanned trunk both clear the budget; past it an even stride of the index range
#: answers to within a few per cent of the ratio, which is a shading weight and not a
#: measurement anyone audits.
FILL_SAMPLE_LIMIT = 20000

#: Cells a single voxel row's hull fill may cost to measure. The count is exact below the
#: ceiling and declined above it, not sampled: an even stride through rows the decoder laid
#: out in lattice order picks a sub-lattice, which hides almost every shared face and so
#: reports a near-solid sheet for a sparse one. A representation coarse enough to pass the
#: ceiling is also dense enough that its hull is nearly solid, which is the answer declining
#: to measure gives anyway.
#:
#: Its price, measured on the shipped cherry (one run, one card): 2 to 6 ms for a leaf
#: payload of ~26 000 cells and ~15 ms per plan, against the mesh branch's ~3 ms, paid once
#: per distinct payload. A still frame plans once and the number is invisible; a camera move
#: re-plans every frame, where the same run measures 79 ms/frame against 28 ms for a frame
#: that plans nothing, so this is ~15 ms added to a ~51 ms re-plan. ``tools/gpu_frame_time.py``
#: ceilings GPU executor time and excludes host encode, so no gate moves on it; a ceiling that
#: ever does wants the adjacency count on the device, next to ``cs_dfao_build``.
FILL_CELL_LIMIT = 200000

#: How close to a lattice node a cell centre has to sit for the adjacency count to mean
#: anything, in pitches. A decoded representation lands within ~1e-4 of its node; past a
#: quarter pitch a centre is nearer to the neighbour's node than to its own, so the set is
#: not a voxelisation of anything this path draws and its surface cannot be counted.
LATTICE_TOLERANCE = 0.25

#: Largest packed lattice key the adjacency search sorts. Three axes at ``side`` nodes each
#: have to fit a positive int64, and the ceiling is the round number under the true one.
FILL_PACK_LIMIT = 1 << 62


def _geometry_source(geo: Any) -> Any:
    """The decoded source one uploaded geometry was packed from, or ``None``.

    ``GpuGeometry.owner`` is a weak callable, so a source released between frames answers
    ``None`` here rather than raising. ``source`` is the fallback for an entry that names its
    bytes without vouching for their lifetime, which is the shape a stand-in record has.
    """
    owner = getattr(geo, "owner", None)
    source = owner() if callable(owner) else None
    if source is None:
        source = getattr(geo, "source", None)
    return source


def _voxel_pitch(geo: Any, draw: Any, source: Any) -> float:
    """The cell edge one voxel of this row occupies, in the row's own local units.

    The same derivation ``voxel._center_size`` uses (``voxel.py:220-235``) so the pitch the
    fill counts at is the pitch the boxes were drawn at: the uploaded entry first, which is
    where ``pack_voxel_records`` put the number it rasterised against, then the draw's copy,
    then the decoded record's own ``voxel_size`` and ``lod_error``. ``0.0`` when none of them
    answers a positive finite number, which is the caller's cue to decline.
    """
    for holder, lane in ((geo, "voxel_size"), (draw, "voxel_size"),
                         (source, "voxel_size"), (source, "lod_error")):
        try:
            size = float(getattr(holder, lane, 0.0) or 0.0)
        except (TypeError, ValueError):
            continue
        if size > 0.0 and bool(np.isfinite(size)):
            return size
    return 0.0


def _voxel_hull_fill(draw: Any, geo: Any, source: Any, shell: float) -> float:
    """The fraction of its box shell one voxel row's occupied cells paint, in ``[0, 1]``.

    The numerator is the surface area of the UNION of the drawn cells: six faces per cell,
    less the two a face-sharing neighbour hides, times the cell's face area. That is exactly
    what ``cs_dfao_sample`` wants to know about a row whose geometry is a pile of boxes, and
    it is the same kind of quantity the mesh branch takes off triangles -- an area over an
    area -- so one float per box in the table means one thing to both arms.

    Two properties make it safe to replace the asserted 1.0. A row whose cells fill their hull
    solid has a union surface equal to the shell, so it still answers exactly 1.0: the trunk,
    the brick column, and every box-shaped fixture on this path are unchanged. A row whose
    cells are a spray inside a hull answers the spray's surface over that hull, which is what
    the shipped cherry's leaf instances are -- about 26 000 cells of 1.7 mm through a hull they
    fill under one half per cent of, drawn 146 times over.

    The cells, not the drawn boxes, set the numerator at brick granularity too: a
    ``voxel_brick`` row repeats one solid box per stored brick, so its union surface is larger
    than its cells'. That is a lower bound on the row's real opacity, and a low ``fill`` only
    ever lifts the darkening this function exists to limit, so the coarse unit errs toward the
    frame that was drawn before the weight existed rather than toward a harder one.
    """
    try:
        pos = np.asarray(getattr(source, "positions", None), np.float32).reshape(-1, 3)
        if pos.shape[0] < 1 or pos.shape[0] > FILL_CELL_LIMIT:
            return 1.0
        if not bool(np.all(np.isfinite(pos))):
            return 1.0
        pitch = _voxel_pitch(geo, draw, source)
        if not pitch > 0.0:
            return 1.0
        steps = (pos.astype(np.float64) - pos[0].astype(np.float64)) / pitch
        residual = steps - np.rint(steps)
        if float(np.abs(residual).max()) > LATTICE_TOLERANCE:
            return 1.0          # not a lattice, so not a surface that can be counted
        lattice = np.rint(steps).astype(np.int64)
        shift = lattice.min(0)
        side = int((lattice.max(0) - shift).max()) + 2
        if side ** 3 > FILL_PACK_LIMIT:
            return 1.0
        # One int64 per cell, three axes wide, sorted and de-duplicated: a cell that appears
        # twice in the decoded record is one cell of the union, not two.
        keys = np.unique((lattice[:, 0] - shift[0]) * np.int64(side * side)
                         + (lattice[:, 1] - shift[1]) * np.int64(side)
                         + (lattice[:, 2] - shift[2]))
        faces = 6 * int(keys.size)
        for step in (side * side, side, 1):
            # A neighbour exists along this axis wherever key + step is in the set. Each such
            # pair hides one face from each of its two cells, and every pair is found once
            # because the step points only the positive way.
            moved = keys + np.int64(step)
            at = np.searchsorted(keys, moved)
            np.minimum(at, keys.size - 1, out=at)
            faces -= 2 * int(np.count_nonzero(keys[at] == moved))
        area = float(faces) * pitch * pitch
    except Exception:  # noqa: BLE001 -- advisory measurement, never a build failure
        return 1.0
    if not shell > 0.0 or not np.isfinite(area):
        return 1.0
    return min(max(area / shell, 0.0), 1.0)


def _hull_fill(draw: Any, geo: Any) -> float:
    """The fraction of its own box one draw's surface actually covers, in ``[0, 1]``.

    Why this number exists: every row of the DFAO box table is a WORLD AABB, and an
    AABB says where a draw reaches. On the shipped cherry that difference is the whole
    defect -- a branch draws a diagonal of air inside a cube, a flower cluster draws a
    spray inside a hull a tenth of whose volume it fills, and 146 of those hulls
    overlap -- so a distance field built from them reads as one coarse solid. The
    march then paints a branch's footprint on the ground as a hard-edged parallelogram
    and crushes the canopy to one flat value.

    The ratio is surface area over box shell area, both in the same local units, so a
    uniform scale cancels. A closed cube scores 1.0 and changes nothing anywhere; the
    shipped cherry's leaf payloads score 0.27 to 0.38 on the mesh arm, which is the honest
    reading of "mostly you are looking at air".

    Both arms are measured, and both are measured as areas. A mesh row sums the area of the
    triangles it draws (the tail of this function); a voxel row sums the exposed faces of the
    cells it draws (:func:`_voxel_hull_fill`), which is the surface of the same body had it been
    triangulated, because a voxel representation's decoded record carries no index buffer to
    walk. Voxel rows used to answer 1.0 on the argument that ``box_bounds`` is "the hull of the
    cells that are drawn, so the box is the geometry". It is the hull's *extent*: on the
    shipped asset those cells fill 0.24 to 0.60 per cent of the volume it bounds, so the box
    is emphatically not the geometry, and 146 overlapping boxes scored solid is what blacked
    out the canopy. A volume fraction is not the substitute -- it is a different quantity, an
    order of magnitude smaller, and the shader reads one float per box.

    Everything about this is advisory, so everything that can go wrong goes wrong
    quietly to 1.0 -- a stand-in record with no ``geo``, a decoded source released
    between frames, an index range that runs past the vertex count, cells that are not on
    any lattice, a row too coarse to count exactly. 1.0 is the value the shipped field used
    for every row, so a failure here cannot make the picture worse than the frame that is
    being replaced.
    """
    try:
        box = _local_box(draw)
        if box is None:
            return 1.0
        edge = box[1] - box[0]
        shell = 2.0 * (float(edge[0]) * float(edge[1]) + float(edge[1]) * float(edge[2])
                       + float(edge[2]) * float(edge[0]))
        if not shell > 0.0:
            return 1.0          # a flat representation: its hull is its surface
        source = _geometry_source(geo)
        if source is None:
            return 1.0
        if _kind_is_voxel(draw):
            return _voxel_hull_fill(draw, geo, source, shell)
        pos = np.asarray(getattr(source, "positions", None), np.float32).reshape(-1, 3)
        idx = np.asarray(getattr(source, "indices", None), np.uint32).reshape(-1)
    except Exception:  # noqa: BLE001 -- advisory measurement, never a build failure
        return 1.0
    if pos.shape[0] < 3 or idx.size < 3 or not bool(np.all(np.isfinite(pos))):
        return 1.0
    tris = idx[:int(idx.size / 3) * 3].reshape(-1, 3)
    if int(tris.max()) >= pos.shape[0]:
        return 1.0              # a range the vertex count cannot address
    total = int(tris.shape[0])
    if total > FILL_SAMPLE_LIMIT:
        stride = total / float(FILL_SAMPLE_LIMIT)
        tris = tris[(np.arange(FILL_SAMPLE_LIMIT) * stride).astype(np.int64)]
    try:
        a = pos[tris[:, 0]]
        b = pos[tris[:, 1]]
        cc = pos[tris[:, 2]]
        cross = np.cross(b - a, cc - a)
        area = 0.5 * float(np.sqrt(np.maximum(
            np.einsum("ij,ij->i", cross, cross), 0.0)).sum())
    except Exception:  # noqa: BLE001
        return 1.0
    area *= total / float(max(int(tris.shape[0]), 1))
    return min(max(area / shell, 0.0), 1.0)


def _world_box(draw: Any) -> Optional[np.ndarray]:
    """The world space ``(2, 3)`` box of one draw, or ``None``.

    The axis aligned wrap of :func:`_world_box_and_corners`, kept under its own name because
    the fill measurement and the table notes want a box and nothing beside it.
    """
    return _world_box_and_corners(draw)[0]


def _world_box_and_corners(draw: Any) -> Tuple[Optional[np.ndarray], Optional[np.ndarray]]:
    """One draw's world ``(2, 3)`` box, and the eight corners that box was wrapped from.

    The same corner transform as ``renderer.world_aabb`` (``renderer.py:339-370``) with one
    deliberate difference: a malformed model answers ``(None, None)`` here rather than raising,
    because these values only ever feed a scissor box and a light anchor box, and SPEC section
    6.5 requires ``screen_rect`` to be unable to raise.

    One set of eight points answers both halves because the two halves are asked different
    questions. The box is a wrap, and an occlusion anchor or a shadow cull wants the world axis
    aligned bounds of a draw -- that is what ``advrender.ao`` and ``advrender.shadow`` read, and
    neither of them asked for anything else. The corners are the solid itself, and a scissor
    wants the projection of the solid: a twig whose model turns a quarter turn fits its local
    box snugly, does not fit the world AABB of that box, and a rect built by projecting the
    AABB's corners -- the box's own corners, projected a second time -- is the rect of the wrap
    of the wrap. Projecting the eight corners once is the same arithmetic, the same batched
    matmul, and a rect that contains every texel the row paints and fewer of the ones it does
    not: containment holds because a linear fractional function of ``x``, ``y`` and ``w``
    reaches its extremes over a convex polytope at its vertices, and the eight corners are
    those vertices.
    """
    local = _local_box(draw)
    if local is None:
        return None, None
    corners = _box_corners(local).astype(np.float32)
    model = getattr(draw, "model", None)
    if model is None:
        return local.astype(np.float32, copy=True), corners.astype(np.float64)
    try:
        matrix = np.asarray(model, np.float32).reshape(4, 4)
    except (TypeError, ValueError):
        return None, None
    if not bool(np.all(np.isfinite(matrix))):
        return None, None
    world = corners @ matrix.T
    if not bool(np.all(np.isfinite(world))):
        return None, None
    box = np.stack([world[:, :3].min(0), world[:, :3].max(0)]).astype(np.float32)
    return box, world.astype(np.float64)


def _ground_enabled(state: Any) -> bool:
    """Whether the caller's ARP state asks for the analytic ground plane.

    Read through ``params`` so an absent key lands on the shipped default (off) instead of on
    a local guess, and a ``state`` that is not a mapping (``None``, a stand-in) lands there
    too.
    """
    default = bool(arp_params.default("ground.enable"))
    if not isinstance(state, dict):
        return default
    return bool(state.get("ground.enable", default))


def _kind_is_voxel(draw: Any) -> bool:
    """Whether a draw stands for a voxel representation, from either place it is recorded."""
    voxel = getattr(draw, "voxel", None)
    if voxel is not None:
        return bool(voxel)
    geo = getattr(draw, "geo", None)
    kind = getattr(geo, "kind", None) if geo is not None else None
    if kind is not None:
        return str(kind) == "voxel"
    return False


def _buffers_of(draw: Any) -> Tuple[Any, Any]:
    """``(vertex_buffer, index_buffer)``, read *through* ``geo`` and never cached.

    ``_Draw`` exposes both as properties over ``geo`` (``renderer.py:282-299``) precisely so a
    record cannot hold on to a buffer ``GpuGeometry.release`` destroyed. The fallback to the
    geometry is for a stand-in record without the properties, and it reads the live entry the
    same way.
    """
    vertex = getattr(draw, "vertex_buffer", None)
    index = getattr(draw, "index_buffer", None)
    geo = getattr(draw, "geo", None)
    if geo is not None:
        if vertex is None:
            vertex = getattr(geo, "vertex_buffer", None)
        if index is None:
            index = getattr(geo, "index_buffer", None)
    return vertex, index


def _payload_key(geo: Any, draw: Any) -> Any:
    """What one placement's merged bytes are decided by, so equal keys mean equal streams.

    :class:`atreeviewer.render.geometry.GeometryCache` keys its *entries* on
    ``(id(geo), transform_bytes, unit)`` and its packed host side streams on
    ``(id(geo), unit, colors_declared)``: one representation drawn at many instance
    transforms is many entries wrapped around ONE payload, and every attribute record and
    every index run it uploads is the same bytes. Keying the merge on the entry (the old
    ``id(geo)``) therefore copied identical payloads over and over -- 146 slices for 3
    payloads on the shipped cherry tree, which is what pushed ``arp_vertices`` past the
    device's binding ceiling and left the frame empty.

    So the key names exactly the inputs the bytes are a function of: the decoded source the
    weak reference resolves to, the drawn unit (``voxel`` and ``voxel_brick`` pack different
    record counts from one cell set), the two declarations ``pack_geometry_payload`` branches
    on, the kind and the record counts that say what the streams hold, and the two things
    :func:`_hull_fill` reads off the draw -- whether it stands for voxels and what its local
    hull is -- because a shared slice also shares the DFAO box weight it carries. It is
    deliberately the same tuple the payload memo is keyed on, plus the fill inputs: no new
    assumption about a geometry's immutability is added here that ``render/geometry.py`` does
    not already make, and no byte is shared that the shipped upload did not already write
    twice.

    ``id(geo)`` is the answer when the source cannot be named. A geometry with a dead or
    absent owner reference has nothing to vouch for its bytes against, so it keeps the old
    per object placement: one extra slice, never a wrong one.
    """
    try:
        owner = getattr(geo, "owner", None)
        source = owner() if callable(owner) else None
        if source is None:
            return id(geo)
        box = _local_box(draw)
        return (
            id(source),
            str(getattr(geo, "kind", "")),
            str(getattr(geo, "unit", "")),
            bool(getattr(geo, "has_color", False)),
            bool(getattr(geo, "has_tangent", False)),
            int(getattr(geo, "vertex_count", 0) or 0),
            int(getattr(geo, "index_count", 0) or 0),
            bool(_kind_is_voxel(draw)),
            b"" if box is None else np.ascontiguousarray(box, np.float32).tobytes(),
        )
    except Exception:  # noqa: BLE001 -- an unreadable key means no sharing, never a drop
        return id(geo)


def _extent_of(geo: Any, vertex_buffer: Any) -> Tuple[int, Optional[str]]:
    """``(vertex_count, problem)`` for one uploaded geometry.

    The stream is only mergeable if every record is :data:`VERTEX_STRIDE` bytes, because the
    shading pass indexes it as ``vertex_base * stride`` with one stride for the whole buffer.
    A geometry whose buffer is shorter than its own vertex count is refused with the reason
    rather than staged as a truncated copy the shader would then read past.
    """
    try:
        count = int(getattr(geo, "vertex_count", 0) or 0)
    except (TypeError, ValueError):
        return 0, "the vertex count is not a number"
    if count <= 0:
        return 0, "no vertices"
    size = getattr(vertex_buffer, "size", None)
    if size is None:
        return count, None
    try:
        available = int(size)
    except (TypeError, ValueError):
        return count, None
    if available < count * VERTEX_STRIDE:
        return count, "its vertex buffer holds %d of the %d bytes the vertex count needs" % (
            available, count * VERTEX_STRIDE)
    return count, None


# ---------------------------------------------------------------------------
# The merged plan, which is device free
# ---------------------------------------------------------------------------


@dataclass
class _VertexStage:
    """One geometry's single placement in ``arp_vertices``, and how its bytes get there."""

    key: int
    geo: Any
    vertex_buffer: Any
    index_buffer: Any
    vertex_base: int
    record_count: int
    copyable: bool
    #: Only for a geometry that is not copyable: the packed attribute block and the whole
    #: uint32 index array, made once here so staging is a write per stream and nothing else.
    vertex_bytes: Optional[bytes] = None
    index_array: Optional[np.ndarray] = None
    #: How much of the geometry's own box its surface covers, from :func:`_hull_fill`.
    #: Measured once with the placement because it is a property of the geometry and not
    #: of the range, and it is the DFAO box table that spends it.
    box_fill: float = 1.0
    #: The decoded source :attr:`key` was taken from, when there was one. The plan pins it
    #: the way it pins the geometry: an ``id()`` is only a key while the object behind it
    #: lives, and a payload key outlives its entry's buffer if nothing holds the asset.
    source: Any = None


@dataclass
class _IndexStage:
    """One material range's placement in ``arp_indices``."""

    stage: _VertexStage
    src_offset: int
    dst_offset: int
    byte_count: int


@dataclass
class _Plan:
    """Everything :func:`build` needs before it touches a device."""

    records: List[ArpDrawRecord] = field(default_factory=list)
    vertices: List[_VertexStage] = field(default_factory=list)
    indices: List[_IndexStage] = field(default_factory=list)
    rows: List[np.ndarray] = field(default_factory=list)
    counts: Dict[str, int] = field(default_factory=dict)
    notes: List[str] = field(default_factory=list)
    #: Objects whose ``id()`` the signature used. CPython hands an address to the next object
    #: as soon as the old one dies, so an id is only a key while the object lives, which is
    #: the reason ``renderer._rebuild_draws`` pins its items (``renderer.py:1689-1694``).
    pinned: Tuple[Any, ...] = ()
    ground_index: int = -1


def _note(notes: List[str], text: str) -> None:
    """Append a sentence once, until the list is full."""
    line = _plain(text)
    if line and len(notes) < NOTE_LIMIT and line not in notes:
        notes.append(line)


def _cpu_payload(geo: Any, record_count: int,
                 notes: List[str]) -> Tuple[Optional[bytes], Optional[np.ndarray]]:
    """``(vertex_bytes, indices)`` re-packed from the decoded geometry.

    Only for a geometry whose uploaded buffers carry no ``COPY_SRC``. The answer has to be the
    bytes the shipped upload wrote, so the vertex count and the tangent and colour gates are
    compared against the ``GpuGeometry`` that came out of the same packer, and any
    disagreement drops the geometry instead of shading a stream that reads differently. The
    import is function level: ``geometry`` is a heavy module and the copy path, which is what
    the merged design is for, never needs it.
    """
    from ..geometry import build_vertex_block

    owner = getattr(geo, "owner", None)
    source = owner() if callable(owner) else None
    if source is None:
        _note(notes, "a geometry has no live source and its buffers carry no COPY_SRC, so it "
              "cannot be merged into the arp streams")
        return None, None
    try:
        block, indices, meta = build_vertex_block(
            source, str(getattr(geo, "unit", "voxel")), bool(getattr(geo, "has_color", False)))
    except Exception as exc:
        _note(notes, "the cpu re-pack of a geometry failed: %s" % _plain(exc))
        return None, None
    if int(block.shape[0]) != record_count:
        _note(notes, "the cpu re-pack made %d vertices where the uploaded geometry has %d, so "
              "the geometry is not merged" % (int(block.shape[0]), record_count))
        return None, None
    if int(block.shape[1]) * 4 != VERTEX_STRIDE:
        _note(notes, "the cpu re-pack made %d byte vertex records where the arp stream holds "
              "%d, so the geometry is not merged" % (int(block.shape[1]) * 4, VERTEX_STRIDE))
        return None, None
    for name in ("has_tangent", "has_color"):
        if bool(meta.get(name)) != bool(getattr(geo, name, False)):
            _note(notes, "the cpu re-pack disagrees with the uploaded geometry about its %s "
                  "stream, so the geometry is not merged" % name)
            return None, None
    return np.ascontiguousarray(block).tobytes(), np.ascontiguousarray(
        np.asarray(indices, np.uint32)).reshape(-1)


def plan(draws: Optional[Sequence[Any]], state: Any = None, geometry: bool = True,
         verdicts: Optional[Dict[int, Tuple[int, bool, Tuple[str, ...]]]] = None) -> _Plan:
    """Turn the renderer's draw list into the merged layout, without a device.

    Pure cpu work by design: record order, the dedup and every arithmetic invariant a shader
    relies on are checkable with no adapter present, which is what lets
    ``tests/test_advrender_sources.py`` assert them on a machine whose driver is missing.

    The dedup is by payload content rather than by geometry object: ``counts["geoms"]`` is how
    many slices ``arp_vertices`` needs, ``counts["geometries"]`` how many distinct geometries
    were drawn, and the difference ``counts["payload_shares"]`` is the placements that rode on
    a slice somebody else staged. Those three are the difference between a merged stream that
    fits the device and one 2.4 GB of it.

    ``geometry`` says whether the merged vertex and index streams are about to be written.
    When it is false they are not, so a geometry whose upload cannot be copied has its host
    side re-pack skipped: :func:`_cpu_payload` re-packs and serialises the whole attribute
    block, which is the only reason ``plan`` is expensive at all, and the bytes it makes would
    be thrown away. ``verdicts`` is where the answer survives instead -- a mapping from a
    :func:`_payload_key` to ``(record_count, stageable, notes)`` -- so the drop decision, the
    notes that explain it and the resulting record layout are the same as if the pack had run.
    A geometry the verdicts do not know, or know at a different vertex count, is packed anyway.
    """
    notes: List[str] = []
    counts: Dict[str, int] = {
        "vertices": 0,
        "indices": 0,
        "draws": 0,
        "geoms": 0,
        "geometries": 0,
        "payload_shares": 0,
        "dropped": 0,
        "dropped_no_geometry": 0,
        "dropped_released": 0,
        "dropped_empty": 0,
        "dropped_unstageable": 0,
        "params_rows": 0,
        "params_missing": 0,
        "index_pad": 0,
        "cpu_staged": 0,
        "payload_skips": 0,
        "index_reuses": 0,
        "mesh": 0,
        "voxel": 0,
        "ground": 0,
    }
    result = _Plan(counts=counts, notes=notes)
    seen: Dict[Any, _VertexStage] = {}
    broken: set = set()
    #: Distinct ``GpuGeometry`` objects that reached the table. The difference against
    #: ``geoms`` is the sharing, and a reader has to be able to tell 146 placements of 3
    #: payloads from 3 placements of 3 payloads.
    placed: set = set()
    #: One index run per (payload, range), so the placements of a payload that draw the
    #: same material range point at one copy rather than at N identical ones.
    runs: Dict[Tuple[Any, int, int], _IndexStage] = {}
    cursor_records = 0
    cursor_indices = 0
    for position, draw in enumerate(draws or ()):
        geo = getattr(draw, "geo", None)
        if geo is None:
            counts["dropped"] += 1
            counts["dropped_no_geometry"] += 1
            _note(notes, "draw %d names no geometry, so it is not in the arp table" % position)
            continue
        key = _payload_key(geo, draw)
        if key in broken:
            counts["dropped"] += 1
            counts["dropped_unstageable"] += 1
            continue
        vertex_buffer, index_buffer = _buffers_of(draw)
        if (vertex_buffer is None or index_buffer is None
                or buffer_unusable(vertex_buffer) or buffer_unusable(index_buffer)):
            # The caller released this geometry after the record was built. Naming a
            # destroyed buffer inside a submitted command is the uncatchable panic of
            # ``renderer.py:2473-2483``, so the record leaves the table here and the loss is
            # stated once instead of silently shrinking the frame.
            counts["dropped"] += 1
            counts["dropped_released"] += 1
            _note(notes, "geometry released by the caller: draw %d has no buffers, so its "
                  "record is not in the arp table" % position)
            continue
        try:
            index_count = int(getattr(draw, "index_count", 0) or 0)
            first_index = int(getattr(draw, "first_index", 0) or 0)
        except (TypeError, ValueError):
            index_count = 0
            first_index = 0
        if index_count <= 0 or first_index < 0:
            counts["dropped"] += 1
            counts["dropped_empty"] += 1
            _note(notes, "draw %d has no index range to rasterise, so it is not in the arp "
                  "table" % position)
            continue
        index_bytes_available = getattr(index_buffer, "size", None)
        try:
            room = int(index_bytes_available) if index_bytes_available is not None else 0
        except (TypeError, ValueError):
            room = 0
        if room and (first_index + index_count) * 4 > room:
            counts["dropped"] += 1
            counts["dropped_unstageable"] += 1
            _note(notes, "the index range %d+%d of draw %d runs past the %d bytes of its "
                  "buffer, so the record is not in the arp table" % (
                      first_index, index_count, position, room))
            continue
        stage = seen.get(key)
        if stage is None:
            # One placement per payload, so the decision to copy or to re-pack is made once
            # too, and a failure here costs the whole representation rather than one range.
            record_count, problem = _extent_of(geo, vertex_buffer)
            copyable = _copyable(vertex_buffer) and _copyable(index_buffer)
            vertex_bytes = None
            index_array = None
            if problem is not None:
                broken.add(key)
                counts["dropped"] += 1
                counts["dropped_unstageable"] += 1
                _note(notes, "the geometry of draw %d cannot be merged (%s), so none of its "
                      "ranges are in the arp table" % (position, problem))
                continue
            if not copyable:
                verdict = None
                if not geometry and verdicts is not None:
                    held = verdicts.get(key)
                    if held is not None and held[0] == record_count:
                        verdict = held
                if verdict is None:
                    before = len(notes)
                    vertex_bytes, index_array = _cpu_payload(geo, record_count, notes)
                    stageable = vertex_bytes is not None
                    if verdicts is not None:
                        verdicts[key] = (record_count, stageable, tuple(notes[before:]))
                    if not stageable:
                        broken.add(key)
                        counts["dropped"] += 1
                        counts["dropped_unstageable"] += 1
                        continue
                else:
                    counts["payload_skips"] += 1
                    if not verdict[1]:
                        for line in verdict[2]:
                            _note(notes, line)
                        broken.add(key)
                        counts["dropped"] += 1
                        counts["dropped_unstageable"] += 1
                        continue
                counts["cpu_staged"] += 1
            owner = getattr(geo, "owner", None)
            stage = _VertexStage(
                key=key,
                geo=geo,
                source=(owner() if callable(owner) else None),
                vertex_buffer=vertex_buffer,
                index_buffer=index_buffer,
                vertex_base=cursor_records,
                record_count=record_count,
                copyable=copyable,
                vertex_bytes=vertex_bytes,
                index_array=index_array,
                box_fill=_hull_fill(draw, geo),
            )
            seen[key] = stage
            result.vertices.append(stage)
            cursor_records += record_count
            counts["geoms"] += 1
        placed.add(id(geo))
        words = _param_words(getattr(draw, "params_row", None))
        params_row = NO_PARAMS
        if words is None:
            counts["params_missing"] += 1
            _note(notes, "draw %d carries no DrawParams record: its arp row keeps the flags "
                  "read off the draw but names no params row, so a pass must not index "
                  "arp_draw_params with it" % position)
        else:
            # ``words`` is the uint32 view of the same 128 bytes the renderer packed, so
            # reading them back as float32 restages the record byte for byte whatever shape
            # ``params_row`` arrived in.
            block = np.ascontiguousarray(words).view(np.float32).reshape(-1)
            params_row = len(result.rows)
            result.rows.append(block)
            counts["params_rows"] += 1
        voxel = _kind_is_voxel(draw)
        flags = ARP_FLAG_VOXEL if voxel else 0
        two_sided = _lane(words, "two_sided")
        if bool(two_sided) if two_sided is not None else bool(getattr(draw, "two_sided", False)):
            flags |= ARP_FLAG_TWO_SIDED
        has_tangent = _lane(words, "has_tangent")
        if has_tangent is None:
            has_tangent = int(bool(getattr(geo, "has_tangent", False)))
        if has_tangent:
            flags |= ARP_FLAG_HAS_TANGENT
        has_color = _lane(words, "has_color")
        if has_color is None:
            has_color = int(bool(getattr(geo, "has_color", False)))
        if has_color:
            flags |= ARP_FLAG_HAS_COLOR
        axis_normal = _lane(words, "axis_normal")
        if axis_normal is None:
            axis_normal = int(voxel)
        if axis_normal:
            flags |= ARP_FLAG_AXIS_NORMAL
        node_lane = _lane(words, "node")
        node = NO_NODE if node_lane is None else _i32(node_lane)
        representation = _lane(words, "representation_index")
        if representation is None:
            representation = _u32(getattr(draw, "representation_index",
                                           getattr(geo, "representation_index", 0)))
        material = _lane(words, "material_index")
        if material is None:
            material = _u32(getattr(draw, "material_index", NO_NODE))
        run = runs.get((key, first_index, index_count))
        if run is None:
            # A run of a payload is copied once, however many placements draw it, and the
            # pad keeps every run in the stream starting on a primitive boundary so a row's
            # ``prim_base`` stays ``index_base / 3`` for the merged buffer.
            index_base = cursor_indices
            pad = (-index_count) % INDICES_PER_PRIMITIVE
            counts["index_pad"] += pad
            cursor_indices += index_count + pad
            run = _IndexStage(
                stage=stage,
                src_offset=first_index * 4,
                dst_offset=index_base * 4,
                byte_count=index_count * 4,
            )
            runs[(key, first_index, index_count)] = run
            result.indices.append(run)
        else:
            index_base = run.dst_offset // 4
            counts["index_reuses"] += 1
        world_box, shade_corners = _world_box_and_corners(draw)
        result.records.append(ArpDrawRecord(
            vertex_base=stage.vertex_base,
            index_base=index_base,
            index_count=index_count,
            flags=flags,
            node=node,
            representation=_u32(representation),
            material=_u32(material),
            prim_base=index_base // INDICES_PER_PRIMITIVE,
            prim_count=index_count // INDICES_PER_PRIMITIVE,
            first_index=first_index,
            params_row=params_row,
            color_a_data=_u32(_lane(words, "color_a_data")),
            world_box=world_box,
            shade_corners=shade_corners,
            box_fill=stage.box_fill,
            source_position=position,
            material_group=getattr(draw, "material_group", None),
        ))
        counts["draws"] += 1
        counts["voxel" if voxel else "mesh"] += 1
    counts["vertices"] = cursor_records
    counts["indices"] = cursor_indices
    counts["geometries"] = len(placed)
    counts["payload_shares"] = max(0, len(placed) - counts["geoms"])
    if _ground_enabled(state):
        # The analytic ground plane is no node and owns no geometry, so it is the last row,
        # with a range of no indices: a pass that walks the table for triangles skips it, a
        # visibility texel that names ARP_GROUND_ID finds it, and a table built with
        # ground.enable off does not contain it at all.
        result.ground_index = len(result.records)
        result.records.append(ArpDrawRecord(world_box=None, source_position=-1))
        counts["ground"] = 1
        counts["draws"] += 1
        _note(notes, "the arp table carries the analytic ground plane as row %d of %d: it owns "
              "no geometry, so only a visibility texel naming ARP_GROUND_ID reads it"
              % (result.ground_index, len(result.records)))
    if counts["cpu_staged"]:
        _note(notes, "%d geometries were staged on the cpu because the shared upload carries "
              "no COPY_SRC (render/geometry.py:1389 and :1401): the merged streams hold the "
              "same bytes either way%s" % (
                  counts["cpu_staged"],
                  ", and %d of their re-packs were skipped because those streams were already "
                  "staged" % counts["payload_skips"] if counts["payload_skips"] else ""))
    if counts["payload_shares"]:
        _note(notes, "%d of the %d geometries drawn are placements of a payload the merged "
              "streams already hold, so they share its attribute slice and its index runs "
              "instead of taking one each" % (
                  counts["payload_shares"], counts["geometries"]))
    if counts["dropped"]:
        _note(notes, "%d draw records were left out of the arp table this build"
              % counts["dropped"])
    result.pinned = tuple(
        [stage.geo for stage in result.vertices]
        + [stage.source for stage in result.vertices if stage.source is not None]
        + list(draws or ()))
    return result


# ---------------------------------------------------------------------------
# The merged set
# ---------------------------------------------------------------------------


class ArpDrawSet:
    """The four merged buffers and the table they were built from (SPEC section 6.5).

    A set built through an :class:`ArpSourceCache` does not own its buffers -- the pool keeps
    them and grows them by size, so a rebuild restages content instead of allocating -- and
    :meth:`dispose` then only releases this set's claim on them. A set built with ``cache=None``
    owns them, and :meth:`dispose` destroys them.
    """

    def __init__(self, device: Any, records: Sequence[ArpDrawRecord], *,
                 vertex_buffer: Any = None, index_buffer: Any = None,
                 params_buffer: Any = None, table_buffer: Any = None,
                 counts: Optional[Dict[str, int]] = None,
                 notes: Optional[Sequence[str]] = None, owned: bool = True,
                 pinned: Sequence[Any] = (), ground_index: int = -1) -> None:
        self._device = device
        self.records: Tuple[ArpDrawRecord, ...] = tuple(records)
        self._vertex_buffer = vertex_buffer
        self._index_buffer = index_buffer
        self._params_buffer = params_buffer
        self._table_buffer = table_buffer
        self.counts: Dict[str, int] = dict(counts or {})
        self.notes: List[str] = [_plain(note) for note in (notes or ())]
        self._owned = bool(owned)
        self._pinned = tuple(pinned)
        self.ground_index = int(ground_index)
        self.disposed = False
        #: True once a cache handed these buffers to a newer set. The records stay readable --
        #: a scissor box needs nothing but them -- but naming a buffer would be a lie.
        self.superseded = False
        #: Scissor counters. A scissor verdict belongs to a camera, not to a build, so it is
        #: reported apart from ``counts``, which is a build claim.
        self.rect_stats: Dict[str, int] = {
            "asked": 0, "none": 0, "empty": 0, "expanded": 0, "matrix_builds": 0}
        self._rects: Dict[int, Tuple[Optional[Tuple[int, int, int, int]], bool]] = {}
        self._rect_token: Optional[Tuple[Any, int, int]] = None
        #: The ``view_proj`` the memoised rects were projected with. The matrix rides with the
        #: token because building it costs ten numpy calls and a product, which a table of
        #: several hundred rows per encode cannot pay per row.
        self._rect_matrix: Any = None
        self._rect_problem: Optional[str] = None

    # -- the buffers ------------------------------------------------------

    def _live(self, what: str) -> None:
        """The set has not been thrown away, which is all a scissor box needs."""
        if self.disposed:
            raise ArpSourceError("the arp draw set is disposed, so %s is gone: build a new one"
                                 % what)

    def _bound(self, what: str) -> None:
        """The buffers are still this set's to hand out.

        A set a cache superseded keeps its records -- a frame in flight still has to know where
        its draws were -- but its buffer attributes name objects the newer build owns now, and a
        pass that bound them would be shading the next frame's geometry.
        """
        self._live(what)
        if self.superseded:
            raise ArpSourceError("this arp draw set was superseded by a later build, so its %s "
                                 "belongs to that one: ask the cache for the current set" % what)

    @property
    def vertex_buffer(self) -> Any:
        """``arp_vertices``: the merged attribute stream."""
        self._bound("arp_vertices")
        return self._vertex_buffer

    @property
    def index_buffer(self) -> Any:
        """``arp_indices``: the merged uint32 index stream."""
        self._bound("arp_indices")
        return self._index_buffer

    @property
    def params_buffer(self) -> Any:
        """``arp_draw_params``: the renderer's DrawParams records, byte for byte."""
        self._bound("arp_draw_params")
        return self._params_buffer

    @property
    def table_buffer(self) -> Any:
        """``arp_draws``: the ``array<ArpDraw>`` storage buffer."""
        self._bound("arp_draws")
        return self._table_buffer

    @property
    def owned(self) -> bool:
        """Whether :meth:`dispose` destroys these buffers or only releases the claim."""
        return self._owned

    @property
    def record_count(self) -> int:
        """Rows in the table, ground plane included when it is enabled."""
        return len(self.records)

    def __len__(self) -> int:
        return len(self.records)

    def table_bytes(self) -> bytes:
        """The whole table as bytes -- the same array ``write_buffer`` was handed."""
        return pack_draw_table(self.records).tobytes()

    def note(self, text: str) -> None:
        """Add one sentence to this set's notes, capped at :data:`NOTE_LIMIT`."""
        _note(self.notes, text)

    # -- record lookup ----------------------------------------------------

    def position_of(self, index: Any) -> int:
        """The table position of a row index or of a record object from :attr:`records`.

        Identity, not equality, is the test for a record: two rows of a geometry with one
        material would otherwise answer with the first of them.
        """
        if isinstance(index, ArpDrawRecord):
            for position, record in enumerate(self.records):
                if record is index:
                    return position
            raise ArpSourceError("the record is not in this arp draw set")
        try:
            position = int(index)
        except (TypeError, ValueError):
            raise ArpSourceError("an arp draw index must be an int, got %s"
                                 % _plain(type(index).__name__)) from None
        if position < 0:
            position += len(self.records)
        if not 0 <= position < len(self.records):
            raise ArpSourceError("arp draw index %d is outside the table of %d records"
                                 % (position, len(self.records)))
        return position

    def record_at(self, index: Any) -> ArpDrawRecord:
        """The record for a row index or for a record handed back to us."""
        return self.records[self.position_of(index)]

    # -- scissor boxes ----------------------------------------------------

    def screen_rect(self, index: Any, ctx: Any) -> Optional[Tuple[int, int, int, int]]:
        """The scissor box one draw's projected box covers, as ``(x, y, width, height)``.

        The record's eight world corners go through the frame's ``view_proj`` and land in
        texels with the same arithmetic ``arp_texel`` in ``arp_abi.wgsl`` uses, so the cpu rect
        and the shader's texel agree on one pixel. Those eight are the corners of the draw's
        local box under its model, not the corners of a world AABB wrapped around them: see
        :func:`_world_box_and_corners`. The result is clamped to the viewport.

        Three answers, and none of them raises:

        * a rect with a positive area -- shade inside it;
        * a zero area rect -- the draw is off screen, so a scissor of that size shades
          nothing, which is what the clamp says rather than an error;
        * ``None`` -- this build cannot say where the draw is at all: no usable world box (the
          analytic ground plane, or a representation whose stored box is absent), a box wholly
          behind the eye, an unreadable camera, or no viewport size. SPEC section 6.5 wants
          ``None`` for the degenerate cases, and every ``None`` is counted in
          :attr:`rect_stats` so a frame that shaded too little can be told why.

        A box that straddles the eye plane covers the whole viewport: the projection of such a
        box is not a rectangle, and a scissor too wide costs shading time while one too
        narrow costs pixels.

        Results are memoised while the frame context reports the same ``camera_revision`` and
        the same extent, which is what makes a per pass loop over a few hundred draws cheap.
        A context that names no revision is not memoised, because nothing says it did not move.
        The ``view_proj`` build rides with the memo instead of running per ask: the shading pass
        walks the whole table once per encode, so a per ask build is per ask cost and a hit has
        to cost a dict lookup and nothing else. :attr:`rect_stats` counts the builds under
        ``matrix_builds`` next to the asks, which is how the ratio stays checkable.
        """
        self._live("screen_rect")
        position = self.position_of(index)
        camera = getattr(ctx, "camera", None)
        if camera is None:
            # A stand-in frame object that *is* the camera is as good a reading of the intent
            # as refusing, and dev6's frame context may hand us either shape.
            camera = ctx
        revision = getattr(ctx, "camera_revision", None)
        if (revision is not None and self._rect_token is not None
                and self._rect_token[0] == revision):
            # Same revision as the table already holds: the extent is the only other thing
            # the token names, and a dict hit needs no projection at all.
            width, height = _viewport_size(ctx, camera)
            if (width, height) == (self._rect_token[1], self._rect_token[2]):
                found = self._rects.get(position)
                if found is not None:
                    self._count_rect(found[0], found[1])
                    return found[0]
        width, height = _viewport_size(ctx, camera)
        token = (getattr(ctx, "camera_revision", None), width, height)
        memoised = token[0] is not None
        if not memoised:
            matrix, camera_problem = self._build_rect_matrix(camera)
        elif self._rect_token != token:
            self._rects = {}
            self._rect_token = token
            matrix, camera_problem = self._build_rect_matrix(camera)
            self._rect_matrix = matrix
            self._rect_problem = camera_problem
            self._fill_rects(matrix, camera_problem, width, height)
        else:
            matrix, camera_problem = self._rect_matrix, self._rect_problem
        if memoised:
            found = self._rects.get(position)
            if found is not None:
                self._count_rect(found[0], found[1])
                return found[0]
        rect, expanded = self._project(self.records[position], position, matrix,
                                       camera_problem, width, height)
        if memoised:
            self._rects[position] = (rect, expanded)
        self._count_rect(rect, expanded)
        return rect

    def _build_rect_matrix(self, camera: Any) -> Tuple[Any, Optional[str]]:
        """``_camera_view_proj`` plus the counter that shows whether the memo earns its keep."""
        self.rect_stats["matrix_builds"] += 1
        return _camera_view_proj(camera)

    def _count_rect(self, rect: Optional[Tuple[int, int, int, int]],
                    expanded: bool = False) -> None:
        """Move the scissor counters, which are the note the shading pass reads."""
        self.rect_stats["asked"] += 1
        if rect is None:
            self.rect_stats["none"] += 1
        elif rect[2] <= 0 or rect[3] <= 0:
            self.rect_stats["empty"] += 1
        if expanded:
            self.rect_stats["expanded"] += 1

    def _project(self, record: ArpDrawRecord, position: int, matrix: Any,
                 camera_problem: Optional[str], width: Optional[int],
                 height: Optional[int]
                 ) -> Tuple[Optional[Tuple[int, int, int, int]], bool]:
        """One record's scissor box, with the note each refusal earns."""
        if camera_problem is not None:
            self.note("screen_rect: %s, so draw %d has no scissor box this frame"
                      % (camera_problem, position))
            return (None, False)
        if width is None or height is None:
            self.note("screen_rect: the frame named no viewport size, so draw %d has no "
                      "scissor box" % position)
            return (None, False)
        if width <= 0 or height <= 0:
            return ((0, 0, 0, 0), False)
        points = _scissor_points(record)
        if points is None:
            self.note("screen_rect: draw %d has no usable world box, so it is not shaded this "
                      "frame" % position)
            return (None, False)
        corners = _corner_texels(points, matrix, width, height)
        if corners is None:
            return (None, False)
        if corners is True:
            return ((0, 0, int(width), int(height)), True)
        x0, y0, x1, y1 = corners
        return (_clamp_rect(x0, y0, x1, y1, width, height), False)

    def _fill_rects(self, matrix: Any, camera_problem: Optional[str],
                    width: Optional[int], height: Optional[int]) -> None:
        """Project every row of the table at once into :attr:`_rects`.

        :meth:`screen_rect` memoises per row, but the memo only survives as long as the set
        does, and a frame that re-plans gets a fresh set: the 292 leaf rows of the Yoshino
        tree were therefore projected one at a time, fifteen numpy calls each, which measured
        as the bulk of the shading pass's cpu. The rows this cannot answer silently are left
        out so :meth:`_project` still runs for them and says why.
        """
        if camera_problem is not None or width is None or height is None:
            return
        if width <= 0 or height <= 0:
            for position in range(len(self.records)):
                if _scissor_points(self.records[position]) is not None:
                    self._rects[position] = ((0, 0, 0, 0), False)
            return
        placed = [(i, _scissor_points(record)) for i, record in enumerate(self.records)]
        usable = [(i, points) for i, points in placed if points is not None]
        if not usable:
            return
        outcomes = _corner_texels_batch(
            [points for _, points in usable], matrix, width, height)
        positions = [i for i, _ in usable]
        for position, corners in zip(positions, outcomes):
            if corners is None:
                self._rects[position] = (None, False)
            elif corners is True:
                self._rects[position] = ((0, 0, int(width), int(height)), True)
        # The numeric rows clamp as one array instead of one ``_clamp_rect`` per row: the
        # per row form was four numpy floor/ceil calls and eight comparisons each, 290 rows
        # a frame, and the arithmetic is row independent. It is the same arithmetic -- the
        # same ``floor``/``ceil`` in float64, the same ``max(0, ...)``/``min(width, ...)``
        # clip, the same ints -- just across an ``(N, 4)`` table at once.
        numeric = [(position, corners) for position, corners in zip(positions, outcomes)
                   if corners is not None and corners is not True]
        if numeric:
            arr = np.array([corners for _, corners in numeric], np.float64)
            left = np.floor(arr[:, 0]).astype(np.int64)
            top = np.floor(arr[:, 1]).astype(np.int64)
            right = np.ceil(arr[:, 2]).astype(np.int64)
            bottom = np.ceil(arr[:, 3]).astype(np.int64)
            np.clip(left, 0, None, out=left)
            np.clip(top, 0, None, out=top)
            np.clip(right, None, width, out=right)
            np.clip(bottom, None, height, out=bottom)
            spans_w = right - left
            spans_h = bottom - top
            np.clip(spans_w, 0, None, out=spans_w)
            np.clip(spans_h, 0, None, out=spans_h)
            for (position, _corners), l, t, w, h in zip(numeric, left.tolist(),
                                                        top.tolist(), spans_w.tolist(),
                                                        spans_h.tolist()):
                self._rects[position] = ((l, t, w, h), False)

    def screen_rects(self, ctx: Any) -> Tuple[Optional[Tuple[int, int, int, int]], ...]:
        """Every row's scissor box, in table order: the per pass convenience."""
        return tuple(self.screen_rect(position, ctx) for position in range(len(self.records)))

    def screen_rect_table(self, ctx: Any) -> Dict[int, Tuple[Optional[Tuple[int, int, int, int]], bool]]:
        """The whole scissor memo at once, for a caller that reads every row.

        A per pass loop that reads every row asked for them one at a time, and each ask
        re-walked ``position_of``, the token check and the viewport read to fetch a dict
        entry the table already held -- 292 asks a frame for 292 rows the fill had already
        answered. This hands the table itself back after making sure it is filled for this
        frame's revision and extent, so the loop's remaining per row work is one dict read.

        Rows the table cannot answer -- a record with no usable world box, the analytic
        ground plane among them -- are absent on purpose, exactly as ``_fill_rects`` leaves
        them, so a caller falls back to :meth:`screen_rect` for those rows and receives the
        same refusal note and the same counters it would have had. A context that names no
        ``camera_revision`` gets an empty table: ``screen_rect`` refuses to memoise such a
        frame, so the caller asks row by row and nothing answers from a stale camera.

        The dict is the stage's live memo -- read it, do not keep it: the next token change
        replaces the object, which is what keeps a caller from pinning last frame's boxes.
        The ``asked`` counter counts :meth:`screen_rect` calls, so a caller that reads the
        table directly does not move it; the fallback rows still do.
        """
        self._live("screen_rect_table")
        revision = getattr(ctx, "camera_revision", None)
        if revision is None:
            return {}
        camera = getattr(ctx, "camera", None)
        if camera is None:
            camera = ctx
        if (self._rect_token is not None and self._rect_token[0] == revision):
            width, height = _viewport_size(ctx, camera)
            if (width, height) == (self._rect_token[1], self._rect_token[2]):
                return self._rects
        width, height = _viewport_size(ctx, camera)
        token = (revision, width, height)
        if self._rect_token != token:
            # The one ``view_proj`` build per token change, through the same counted door
            # :meth:`screen_rect` fills by: whichever of the two doors reaches a new token
            # first pays the build once and leaves the matrix for the other to reuse.
            matrix, camera_problem = self._build_rect_matrix(camera)
            self._rects = {}
            self._rect_token = token
            self._rect_matrix = matrix
            self._rect_problem = camera_problem
            self._fill_rects(matrix, camera_problem, width, height)
        return self._rects

    # -- teardown ---------------------------------------------------------

    def release_buffers(self) -> None:
        """Give the buffers back to a pool without destroying them."""
        self._vertex_buffer = None
        self._index_buffer = None
        self._params_buffer = None
        self._table_buffer = None
        self._pinned = ()

    def supersede(self) -> None:
        """A newer build took these buffers; this set keeps its records and loses its bindings.

        The records survive because a scissor box is computed from them alone, and a frame that
        is already in flight still has to know where its draws landed. What it may not do is
        bind a buffer the next frame is restaging, which is what :meth:`_bound` refuses.
        """
        self.superseded = True
        self.release_buffers()

    def dispose(self) -> None:
        """Release every GPU resource this set holds. Safe to call more than once.

        A set a pool owns drops its claim only: the buffers stay in :class:`ArpSourceCache`,
        and a command submitted from an earlier frame may still be reading them, which is the
        same reason ``GeometryCache`` evicts by dropping a reference instead of destroying
        (``geometry.py:283-300``). The per buffer guard is not decoration either: an exception
        half way through this loop would leave an attribute naming a destroyed buffer, and the
        frame that names it in a submit is the uncatchable panic.
        """
        if self.disposed:
            return
        self.disposed = True
        owned = self._owned
        self._owned = False
        buffers = (self._vertex_buffer, self._index_buffer, self._params_buffer,
                   self._table_buffer)
        if owned:
            for buffer in buffers:
                if buffer is None:
                    continue
                try:
                    buffer.destroy()
                except Exception:
                    pass
        self.release_buffers()
        self._device = None


class ArpSourceCache:
    """A size keyed buffer pool plus the revision gate that decides when to restage.

    :func:`build` hands back the cached set while both the draw signature and
    ``scene_revision`` match what is stored, so an unchanged frame costs no encoder and no
    byte of traffic. Either one moving re-plans and restages into the *same* buffers when they
    are already large enough, which is the shipped pattern for the merged DrawParams block
    (``renderer.py:1629-1650``): grow by dropping the old reference, never by destroying a
    buffer a submitted command may still read.

    Re-planning is not the same as re-uploading, and the two are gated apart on purpose. A
    re-plan restages the DrawParams block and the draw table -- tens of kilobytes -- but the
    merged vertex and index streams are only restaged when :func:`geometry_signature` moves or
    the pool replaced one of the two buffers. ``scene_revision`` is not in that key: the
    renderer moves it for a camera push, and a camera push changes no vertex byte. Bundling
    the streams into the revision gate was measured to upload the whole cherry tree, 835 MB,
    once per frame.
    """

    def __init__(self, growth: float = 1.25) -> None:
        self._device: Optional[Any] = None
        self._growth = max(1.0, float(growth))
        self._buffers: Dict[str, Any] = {}
        self._capacities: Dict[str, int] = {}
        self._signature: Optional[Tuple[Any, ...]] = None
        self._revision: Optional[int] = None
        self._set: Optional[ArpDrawSet] = None
        #: What the pooled vertex and index streams currently hold: the
        #: :func:`geometry_signature` they were staged from, and the identity of the two
        #: buffers that hold it. ``None`` means "nothing is known to be in there".
        self._geometry_key: Optional[Tuple[Any, ...]] = None
        self._geometry_buffers: Optional[Tuple[int, int]] = None
        #: Per geometry ``(record_count, stageable, notes)`` from the last build that actually
        #: packed it, so a build that skips the packing still makes the same drop decision.
        self._payload_verdicts: Dict[int, Tuple[int, bool, Tuple[str, ...]]] = {}
        self.disposed = False
        self._stats = {
            "builds": 0,
            "reuses": 0,
            "invalidations": 0,
            "buffer_creations": 0,
            "buffer_growths": 0,
            "device_copies": 0,
            "cpu_writes": 0,
            "geometry_restages": 0,
            "geometry_reuses": 0,
            "bytes": 0,
        }

    # -- the pool ---------------------------------------------------------

    def capacity(self, role: str) -> int:
        """Bytes the pooled buffer for ``role`` currently holds."""
        return int(self._capacities.get(role, 0))

    def buffer_for(self, role: str, size: int, device: Any = None) -> Any:
        """The pooled buffer for ``role``, grown to at least ``size`` bytes.

        Never grown past :func:`binding_limit`, and :class:`ArpSourceError` when ``size``
        itself is past it: a short buffer is a bind group that fails, and a frame that fails
        at the binding is a frame that draws nothing.
        """
        if self.disposed:
            raise ArpSourceError("the arp source cache is disposed: build a new one")
        if device is not None:
            self._device = device
        if self._device is None:
            raise ArpSourceError("an arp source cache needs a device before it can hold one")
        if role not in BUFFER_USAGES:
            raise ArpSourceError("no arp buffer role is called %s" % _plain(role))
        needed = _round4(max(int(size), 4))
        held = self._buffers.get(role)
        if held is not None and self._capacities[role] >= needed:
            return held
        # A pool grows by a factor, and a factor overshoots a ceiling. Growing past the
        # binding limit would allocate a buffer the very next bind group refuses, which is
        # the failure this module exists to name, so the growth stops at the limit and a need
        # the limit cannot hold is refused here rather than at the binding.
        limit = binding_limit(self._device)
        if limit and needed > limit:
            raise ArpSourceError(_plain(
                "the arp stream %s needs %d bytes, over this device's storage binding limit "
                "of %d bytes (device.limits['%s']), so it is not allocated: %s" % (
                    role, needed, int(limit), BINDING_LIMIT_KEYS[0],
                    BINDING_LIMIT_REMEDY)))
        current = self._capacities.get(role, 0)
        capacity = needed if not current else max(needed, _round4(int(current * self._growth)))
        if limit:
            capacity = min(capacity, _round4(int(limit)))
        usage = 0
        for name in BUFFER_USAGES[role]:
            usage |= int(getattr(wgpu.BufferUsage, name))
        buffer = self._device.create_buffer(label=role, size=capacity, usage=usage)
        self._buffers[role] = buffer
        self._capacities[role] = capacity
        self._stats["buffer_creations"] += 1
        self._stats["bytes"] += capacity
        if role in (ROLE_VERTEX, ROLE_INDEX):
            # A stream nobody has written to yet. The other one may still be current, but the
            # pair is staged as a unit, so the pair is forgotten as a unit.
            self._forget_geometry()
        if held is not None:
            # Retired, not destroyed: the frames already submitted still name it, and wgpu-py
            # releases the native object once the last Python reference goes.
            self._stats["buffer_growths"] += 1
        return buffer

    def release(self, role: str) -> None:
        """Drop one pooled buffer, by retiring it rather than destroying it."""
        self._buffers.pop(role, None)
        self._capacities.pop(role, None)
        if role in (ROLE_VERTEX, ROLE_INDEX):
            self._forget_geometry()

    # -- the geometry gate ------------------------------------------------

    def _forget_geometry(self) -> None:
        """The merged streams no longer hold anything this cache can vouch for."""
        self._geometry_key = None
        self._geometry_buffers = None
        self._payload_verdicts = {}

    def geometry_ready(self, key: Tuple[Any, ...]) -> bool:
        """Whether the pooled streams still hold ``key``, without asking for a buffer.

        :meth:`geometry_staged` needs the two buffers in hand, which a caller only learns after
        it has planned. This is the same test read off the pool: the layout matches, the pair is
        recorded, and the pool has not replaced either stream since. A pool that still names the
        same two objects cannot have grown them either, and growth is the only way the recorded
        bytes go missing, so a plan that skips the host side re-pack here is safe.
        """
        if self.disposed or self._geometry_buffers is None:
            return False
        if key != self._geometry_key:
            return False
        vertex = self._buffers.get(ROLE_VERTEX)
        index = self._buffers.get(ROLE_INDEX)
        if vertex is None or index is None:
            return False
        return (id(vertex), id(index)) == self._geometry_buffers

    def payload_verdicts(self) -> Dict[int, Tuple[int, bool, Tuple[str, ...]]]:
        """The mutable per geometry re-pack verdicts of the current staged layout."""
        return self._payload_verdicts

    def geometry_staged(self, key: Tuple[Any, ...], vertex_buffer: Any,
                        index_buffer: Any) -> bool:
        """Whether the merged streams already hold ``key``.

        Both the layout and the buffers have to match: the same layout staged into a buffer
        the pool replaced in the meantime is an empty buffer, and a matching pair of buffers
        holding a different layout is a half overwritten stream.
        """
        if self.disposed:
            return False
        return (key == self._geometry_key
                and (id(vertex_buffer), id(index_buffer)) == self._geometry_buffers)

    def note_geometry_staged(self, key: Tuple[Any, ...], vertex_buffer: Any,
                             index_buffer: Any,
                             verdicts: Optional[Dict[int, Tuple[int, bool,
                                                                Tuple[str, ...]]]] = None
                             ) -> None:
        """Record that ``key`` is what the two streams now hold, and how it was judged."""
        self._geometry_key = key
        self._geometry_buffers = (id(vertex_buffer), id(index_buffer))
        if verdicts is not None:
            self._payload_verdicts = verdicts

    # -- the revision gate ------------------------------------------------

    def lookup(self, signature: Tuple[Any, ...], scene_revision: int) -> Optional[ArpDrawSet]:
        """The current set when nothing about the draw list or the scene moved."""
        if self.disposed:
            raise ArpSourceError("the arp source cache is disposed: build a new one")
        held = self._set
        if (held is not None and not held.disposed and self._signature == signature
                and self._revision == int(scene_revision)):
            self._stats["reuses"] += 1
            return held
        return None

    def store(self, signature: Tuple[Any, ...], scene_revision: int,
              draw_set: ArpDrawSet) -> ArpDrawSet:
        """Remember the set :func:`build` just produced as the current one."""
        previous = self._set
        self._signature = tuple(signature)
        self._revision = int(scene_revision)
        self._set = draw_set
        if previous is not None and previous is not draw_set and not previous.disposed:
            # The buffers belong to the pool. The superseded set keeps its own records, which
            # is all a scissor box is built from, so it stays readable for a frame that is
            # still in flight even though it can no longer name a buffer.
            previous.supersede()
        self._stats["builds"] += 1
        return draw_set

    def invalidate(self, reason: str = "") -> None:
        """Forget the current set, keeping the buffers, so the next build restages into them."""
        held = self._set
        self._signature = None
        self._revision = None
        self._set = None
        self._forget_geometry()
        if held is not None and not held.disposed:
            held.supersede()
        self._stats["invalidations"] += 1
        del reason

    @property
    def current(self) -> Optional[ArpDrawSet]:
        """The set the last :meth:`store` handed in, or ``None`` after an invalidation."""
        return self._set

    def count(self, name: str, amount: int = 1) -> None:
        """One more of a build counter, used by :func:`build`'s staging pass."""
        self._stats[name] = int(self._stats.get(name, 0)) + int(amount)

    def stats(self) -> Dict[str, Any]:
        """Build and pool counters, all of them cpu side. ``bytes`` is allocated capacity, not
        bytes read back, because this binding has no way to ask the device the latter."""
        out = dict(self._stats)
        out["capacities"] = dict(self._capacities)
        return out

    def dispose(self) -> None:
        """Destroy every buffer the pool holds. Idempotent."""
        if self.disposed:
            return
        self.disposed = True
        held = self._set
        self._set = None
        self._signature = None
        self._revision = None
        buffers = list(self._buffers.values())
        self._buffers.clear()
        self._capacities.clear()
        if held is not None and not held.disposed:
            # The set cannot reach these objects any more, so the pool does the destroying and
            # the set only marks itself spent.
            held.disposed = True
            held.release_buffers()
        for buffer in buffers:
            try:
                buffer.destroy()
            except Exception:
                pass
        self._device = None


# ---------------------------------------------------------------------------
# Reading the frame context for a scissor box
# ---------------------------------------------------------------------------


def _matrix4(value: Any, column_major: bool = False) -> Optional[np.ndarray]:
    """One finite 4x4 matrix from 16 lanes, or ``None``.

    ``column_major`` is how ``geometry.pack_draw_params`` and ``abi.pack_camera`` store a
    matrix (the transpose, flattened), so a lane slice comes back the way it went in.
    """
    shape = getattr(value, "shape", None)
    try:
        block = np.asarray(value, np.float32).reshape(-1)
    except (TypeError, ValueError):
        return None
    if block.size != 16:
        return None
    matrix = block.reshape(4, 4)
    if column_major or (shape is not None and tuple(shape) != (4, 4)):
        matrix = matrix.T
    matrix = np.ascontiguousarray(matrix, np.float32)
    return matrix if bool(np.all(np.isfinite(matrix))) else None


def _camera_view_proj(camera: Any) -> Tuple[Any, Optional[str]]:
    """``(view_proj, problem)`` from whatever the frame context named as its camera.

    Four shapes, in the order a caller is likely to mean them: ``abi.pack_camera``'s 96 lane
    block, where lanes 32..47 are ``view_proj`` written column major; an object or mapping
    naming ``view_proj``; a ``renderer._camera`` style mapping with ``view`` and ``proj``; and
    a bare 4x4 matrix. Never raises -- a context that names no readable matrix answers with
    the reason, which becomes a note and a counter.
    """
    if camera is None:
        return None, "the frame context names no camera"
    if isinstance(camera, np.ndarray) and camera.ndim == 1 and camera.size >= 48:
        matrix = _matrix4(np.asarray(camera, np.float32).reshape(-1)[32:48], True)
        if matrix is not None:
            return matrix, None
        return None, "the camera block has no finite view_proj"
    if getattr(camera, "shape", None) is not None and tuple(np.shape(camera)) == (4, 4):
        matrix = _matrix4(camera)
        if matrix is not None:
            return matrix, None
        return None, "the camera matrix holds no finite values"
    for reader in (_view_proj_of, _view_pair_of):
        matrix = reader(camera)
        if matrix is not None:
            return matrix, None
    return None, "the frame camera carries no readable view_proj"


def _view_proj_of(camera: Any) -> Optional[np.ndarray]:
    value = getattr(camera, "view_proj", None) if not isinstance(camera, dict) else (
        camera.get("view_proj"))
    return _matrix4(value) if value is not None else None


def _view_pair_of(camera: Any) -> Optional[np.ndarray]:
    """``proj @ view`` from a camera that stores the two halves, as ``renderer._camera`` does."""
    getter = camera.get if isinstance(camera, dict) else (
        lambda name, obj=camera: getattr(obj, name, None))
    view = getter("view")
    proj = getter("proj")
    if view is None or proj is None:
        return None
    left = _matrix4(proj)
    right = _matrix4(view)
    if left is None or right is None:
        return None
    return np.ascontiguousarray(left @ right, np.float32)


def _viewport_size(ctx: Any, camera: Any) -> Tuple[Optional[int], Optional[int]]:
    """``(width, height)`` in texels: the context, its targets, or the camera block's screen."""
    for source in (ctx, getattr(ctx, "targets", None), camera):
        if source is None:
            continue
        if isinstance(source, dict):
            width = source.get("width")
            height = source.get("height")
        else:
            width = getattr(source, "width", None)
            height = getattr(source, "height", None)
        if width is None or height is None:
            continue
        try:
            return int(width), int(height)
        except (TypeError, ValueError):
            continue
    if isinstance(camera, np.ndarray) and camera.ndim == 1 and camera.size >= 88:
        lanes = np.asarray(camera, np.float32).reshape(-1)
        width = float(lanes[84])
        height = float(lanes[85])
        if np.isfinite(width) and np.isfinite(height) and width > 0.0 and height > 0.0:
            return int(width), int(height)
    return None, None


def _box_corners(box: Any) -> np.ndarray:
    """One axis aligned box as the ``(8, 4)`` homogeneous corners ``_corner_texels`` projects.

    The corner order is the one :func:`_world_box_and_corners` transforms a local box with, so
    a record's stored corners and a box expanded here list the same eight points in the same
    order and a comparison between the two is a comparison of the boxes and not of a shuffle.
    """
    xs = (float(box[0][0]), float(box[1][0]))
    ys = (float(box[0][1]), float(box[1][1]))
    zs = (float(box[0][2]), float(box[1][2]))
    return np.array([(x, y, z, 1.0) for x in xs for y in ys for z in zs], np.float64)


def _scissor_points(record: Any) -> Optional[np.ndarray]:
    """The eight points a record's scissor is the projection of, or ``None``.

    ``shade_corners`` first, which bound the geometry itself. ``world_box`` next, which bounds
    those corners and so bounds the geometry too -- the wider answer that every hand built
    record, and every record from before the corners existed, still scissors with. Read through
    ``getattr`` because a stand-in record from a test need not declare the field.
    """
    corners = getattr(record, "shade_corners", None)
    if corners is not None:
        return corners
    box = getattr(record, "world_box", None)
    return None if box is None else _box_corners(box)


def _as_corner_points(value: Any) -> Optional[np.ndarray]:
    """A scissor input as the ``(8, 4)`` float64 points to project.

    A corner array built by :func:`_scissor_points` is handed back untouched, and a
    ``(2, 3)`` box is expanded the way :func:`_box_corners` always expanded it, so the two
    shapes a caller may have answer the same rect they always answered.
    """
    if value is None:
        return None
    if isinstance(value, np.ndarray) and value.shape == (8, 4):
        return value if value.dtype == np.float64 else value.astype(np.float64)
    return _box_corners(value)


def _clamp_rect(x0: float, y0: float, x1: float, y1: float,
                width: int, height: int) -> Tuple[int, int, int, int]:
    """Projected corner extents as the scissor box, clamped into the viewport."""
    left = max(0, int(np.floor(x0)))
    top = max(0, int(np.floor(y0)))
    right = min(int(width), int(np.ceil(x1)))
    bottom = min(int(height), int(np.ceil(y1)))
    return (left, top, max(0, right - left), max(0, bottom - top))


def _corner_texels_batch(boxes: Sequence[Any], matrix: np.ndarray,
                         width: int, height: int) -> List[Any]:
    """``_corner_texels`` for a whole table in one matmul.

    Every box or corner set is stacked into a single ``(M * 8, 4)`` array, projected once,
    and reduced with a masked ``min``/``max``, so a frame pays one numpy call per stage instead
    of fifteen per
    draw. The arithmetic is the function above's, in the same order: the same float64 corner
    construction, the same ``clip @ M.T``, the same ``weight > 1e-6`` front test, the same
    ``arp_texel`` mapping. Per box the answer is one of ``None`` (nothing in front of the eye,
    or a clip that is not finite), ``True`` (it straddles the eye plane, or a texel that is not
    finite) and ``(x0, y0, x1, y1)``, and ``None``/``True`` are handed back unresolved for
    :meth:`ArpDrawSet._project` to turn into a rect, because which of the two it was changes
    what the caller says about the draw.
    """
    count = len(boxes)
    if not count:
        return []
    corners = np.stack([_as_corner_points(box) for box in boxes]).reshape(count * 8, 4)
    clip = corners @ matrix.astype(np.float64).T
    shape = (count, 8)
    finite = np.isfinite(clip).all(axis=1).reshape(shape).all(axis=1)
    weight = clip[:, 3]
    front = (weight > 1.0e-6).reshape(shape)
    any_front = front.any(axis=1)
    all_front = front.all(axis=1)
    # A box that is not wholly in front never reaches the division below, so the weight is
    # only ever read where it already passed the 1e-6 gate.
    safe = np.where(front.reshape(-1), weight, 1.0)
    ndc = clip[:, :3] / safe[:, None]
    texel_x = (ndc[:, 0] * 0.5 + 0.5) * float(width)
    texel_y = (0.5 - ndc[:, 1] * 0.5) * float(height)
    texels_finite = (np.isfinite(texel_x) & np.isfinite(texel_y)).reshape(shape).all(axis=1)
    # Whatever a box never uses is pushed out of the reduction rather than masked afterwards,
    # so the surviving entries are exactly the ones ``_corner_texels`` would have min/maxed.
    usable = (finite & any_front & all_front & texels_finite)[:, None]
    xs = np.where(usable, texel_x.reshape(shape), np.inf)
    ys = np.where(usable, texel_y.reshape(shape), np.inf)
    x0 = xs.min(axis=1)
    y0 = ys.min(axis=1)
    x1 = np.where(usable, texel_x.reshape(shape), -np.inf).max(axis=1)
    y1 = np.where(usable, texel_y.reshape(shape), -np.inf).max(axis=1)
    out: List[Any] = []
    for row in range(count):
        if not bool(finite[row]) or not bool(any_front[row]):
            out.append(None)
        elif not bool(all_front[row]):
            out.append(True)
        elif not bool(texels_finite[row]):
            out.append(True)
        else:
            out.append((float(x0[row]), float(y0[row]), float(x1[row]), float(y1[row])))
    return out


def _corner_texels(box: Any, matrix: np.ndarray, width: int, height: int) -> Any:
    """Projected corners as ``(x0, y0, x1, y1)`` float texels.

    ``None`` when the box lies wholly behind the eye, ``True`` when it straddles the eye plane
    so the projection is not a rectangle and the caller should widen instead. The front case
    mirrors ``arp_texel`` in ``arp_abi.wgsl`` -- x from ``ndc.x * 0.5 + 0.5``, y from ``0.5 -
    ndc.y * 0.5`` -- so the cpu rect and the shader's texel land on the same pixel.
    """
    corners = _as_corner_points(box)
    if corners is None:
        return None
    clip = corners @ matrix.astype(np.float64).T
    if not bool(np.all(np.isfinite(clip))):
        return None
    weight = clip[:, 3]
    front = weight > 1.0e-6
    if not bool(np.any(front)):
        return None
    if not bool(np.all(front)):
        return True
    ndc = clip[:, :3] / weight[:, None]
    texel_x = (ndc[:, 0] * 0.5 + 0.5) * float(width)
    texel_y = (0.5 - ndc[:, 1] * 0.5) * float(height)
    if not bool(np.all(np.isfinite(texel_x))) or not bool(np.all(np.isfinite(texel_y))):
        return True
    return (float(texel_x.min()), float(texel_y.min()), float(texel_x.max()),
            float(texel_y.max()))


# ---------------------------------------------------------------------------
# The build
# ---------------------------------------------------------------------------


def geometry_signature(draws: Optional[Sequence[Any]]) -> Tuple[Any, ...]:
    """Content key of the merged *vertex and index streams* alone.

    :func:`draw_signature` keys the whole cached set, and :meth:`ArpSourceCache.lookup`
    additionally demands ``scene_revision``. That combination was measured to miss on every
    frame of the 146 leaf cherry tree: ``renderer._write_frame`` (``renderer.py:1541-1548``)
    moves ``_scene_revision`` for a camera, channel, mip or colour mode push, the controller
    pushes all of those before every frame it is asked to draw, and so the merged streams --
    835 MB of vertex and index bytes for this asset -- were re-uploaded once per frame for a
    scene that had not changed. The streams are a function of the geometry only, so they get
    a key of the geometry only.

    What the tuple names is everything :func:`plan` reads to lay the streams out: the draw
    order, the payload each geometry shares (which decides how many slices the layout needs),
    the identity of each geometry, how much of it is copied where, whether it is a
    voxel representation, and whether its upload buffer died. ``render/geometry.py`` writes a
    representation's vertex and index buffers once, at :mod:`atreeviewer.render.geometry`
    lines 1394 and 1403, and never rewrites them in place, so ``id(geo)`` is a content key and
    not merely an address; :func:`buffer_unusable` is what catches the release, and
    :attr:`ArpDrawSet._pinned` is what keeps the address from being recycled underneath the
    key. A material edit is deliberately absent: it changes the params rows, not a vertex.
    """
    key: List[Any] = [len(draws or ())]
    for draw in draws or ():
        geo = getattr(draw, "geo", None)
        vertex_buffer, index_buffer = _buffers_of(draw)
        key.append((
            id(geo) if geo is not None else 0,
            # The payload, not just the entry: two caches that disagree about which of their
            # placements share a slice would otherwise vouch for the same layout key.
            _payload_key(geo, draw) if geo is not None else 0,
            _i32(getattr(draw, "node", NO_NODE)),
            _u32(getattr(draw, "representation_index", 0)),
            _u32(getattr(draw, "index_count", 0)),
            _u32(getattr(draw, "first_index", 0)),
            _kind_is_voxel(draw),
            buffer_unusable(vertex_buffer),
            buffer_unusable(index_buffer),
        ))
    return tuple(key)


def draw_signature(draws: Optional[Sequence[Any]], state: Any = None) -> Tuple[Any, ...]:
    """Content key of the table a draw list would produce.

    ``id(geo)`` is in it because that is what the shared upload is keyed on, the packed row's
    identity because a material edit re-packs rows without moving a single geometry, and the
    unusable flag because a release and an empty list change the table without changing either
    id. ``renderer._draw_signature`` (``renderer.py:1706-1734``) is the same idea one layer up.
    Whatever the key names is pinned by :attr:`ArpDrawSet._pinned`, since a recycled address is
    only a key while the object behind it lives.
    """
    key: List[Any] = [len(draws or ()), _ground_enabled(state)]
    for draw in draws or ():
        geo = getattr(draw, "geo", None)
        row = getattr(draw, "params_row", None)
        vertex_buffer = getattr(geo, "vertex_buffer", None) if geo is not None else None
        key.append((
            id(geo),
            id(row) if row is not None else 0,
            _i32(getattr(draw, "node", NO_NODE)),
            _u32(getattr(draw, "representation_index", 0)),
            _u32(getattr(draw, "material_index", NO_NODE)),
            _u32(getattr(draw, "index_count", 0)),
            _u32(getattr(draw, "first_index", 0)),
            _kind_is_voxel(draw),
            buffer_unusable(vertex_buffer),
        ))
    return tuple(key)


def _stream_sizes(merged: _Plan) -> Dict[str, int]:
    """Bytes each merged stream is allocated for, never less than one element.

    A zero sized storage buffer is a legal object and a useless binding, and a shader that
    indexes one reports an out of range read as undefined rather than as a clean miss, so every
    stream is at least one element wide even when the frame drew nothing at all.
    """
    records = sum(stage.record_count for stage in merged.vertices)
    return {
        ROLE_VERTEX: max(records, 1) * VERTEX_STRIDE,
        ROLE_INDEX: max(merged.counts["indices"], INDICES_PER_PRIMITIVE) * 4,
        ROLE_PARAMS: max(len(merged.rows), 1) * DRAW_PARAMS_SIZE,
        ROLE_TABLE: max(len(merged.records), 1) * DRAW_BYTES,
    }


def _create(device: Any, role: str, size: int,
            cache: Optional[ArpSourceCache]) -> Any:
    if cache is not None:
        return cache.buffer_for(role, size, device)
    usage = 0
    for name in BUFFER_USAGES[role]:
        usage |= int(getattr(wgpu.BufferUsage, name))
    return device.create_buffer(label=role, size=size, usage=usage)


def _stage(device: Any, merged: _Plan, draw_set: ArpDrawSet,
           cache: Optional[ArpSourceCache], geometry: bool = True) -> None:
    """Fill the merged streams, by device copy wherever the source allows it.

    The copies go in one encoder and one submit, so the whole merged set lands between two
    frames rather than in a hundred pieces, and no vertex byte travels through the host unless
    the source buffer refused to be a copy source.

    ``geometry`` is the gate the caller could not apply itself: when it is false the vertex and
    index loops are skipped and only the params block and the draw table are written, because
    the cache already vouches for what the two large streams hold. Leaving it true every frame
    restaged 835 MB for the 146 leaf cherry tree, which is the whole of that frame's cost.
    """
    queue = getattr(device, "queue", None)
    vertices = draw_set._vertex_buffer
    indices = draw_set._index_buffer
    copies = 0
    writes = 0
    encoder = None
    if geometry and any(stage.copyable for stage in merged.vertices):
        encoder = device.create_command_encoder(label="atree-arp-sources")
    for stage in (merged.vertices if geometry else ()):
        if stage.copyable:
            if encoder is None:
                continue
            encoder.copy_buffer_to_buffer(
                stage.vertex_buffer, 0, vertices, stage.vertex_base * VERTEX_STRIDE,
                stage.record_count * VERTEX_STRIDE)
            copies += 1
        elif queue is not None and stage.vertex_bytes is not None:
            queue.write_buffer(vertices, stage.vertex_base * VERTEX_STRIDE,
                               stage.vertex_bytes)
            writes += 1
    for op in (merged.indices if geometry else ()):
        stage = op.stage
        if stage.copyable:
            if encoder is None:
                continue
            encoder.copy_buffer_to_buffer(stage.index_buffer, op.src_offset, indices,
                                          op.dst_offset, op.byte_count)
            copies += 1
            continue
        if queue is None or stage.index_array is None:
            continue
        start = op.src_offset // 4
        count = op.byte_count // 4
        window = stage.index_array[start:start + count]
        if int(window.size) != count:
            # The plan checked the range against the buffer, so a short window here means the
            # re-packed stream is smaller than the uploaded one, which is a mismatch worth
            # naming rather than a silent zero tail.
            draw_set.note("the index range %d+%d ran past the re-packed geometry and was "
                          "left out" % (start, count))
            continue
        queue.write_buffer(indices, op.dst_offset, np.ascontiguousarray(window).tobytes())
        writes += 1
    if merged.rows and queue is not None:
        block = np.ascontiguousarray(np.concatenate(merged.rows), np.float32)
        queue.write_buffer(draw_set._params_buffer, 0, block.tobytes())
        writes += 1
    if queue is not None:
        queue.write_buffer(draw_set._table_buffer, 0,
                           pack_draw_table(merged.records).tobytes())
        writes += 1
    if encoder is not None and copies and queue is not None:
        queue.submit([encoder.finish()])
    if cache is not None:
        cache.count("device_copies", copies)
        cache.count("cpu_writes", writes)


def build(device: Any, draws: Optional[Sequence[Any]], cache: Optional[ArpSourceCache],
          scene_revision: int, state: Any = None) -> ArpDrawSet:
    """Return the merged draw set for ``draws`` (SPEC section 6.5).

    ``device`` is the wgpu device, ``draws`` the renderer's ``_draws`` list, ``cache`` an
    :class:`ArpSourceCache` -- or ``None`` for a one shot build whose buffers the returned set
    owns -- ``scene_revision`` the renderer's scene counter, and ``state`` the normalised ARP
    parameter dict, which is where ``ground.enable`` is read.

    A build whose signature and revision already match what the cache holds returns the same
    object without touching the device; ``cache.stats()["reuses"]`` is the counter that says so.
    Anything else re-plans and restages, growing a stream only when the need outgrew it.

    Raises :class:`ArpSourceError` before allocating anything when a planned stream would be
    larger than :func:`binding_limit`, with the byte count, the limit and the remedy in the
    message. ``counts["binding_limit"]`` of a set that did build is that ceiling, or ``-1``
    for a device that names none.
    """
    if device is None:
        raise ArpSourceError("arp sources need a wgpu device to merge buffers into")
    if cache is not None and cache.disposed:
        raise ArpSourceError("the arp source cache is disposed: build a new one")
    signature = draw_signature(draws, state)
    if cache is not None:
        hit = cache.lookup(signature, scene_revision)
        if hit is not None:
            return hit
    # The gate, decided before the plan rather than after it, because the plan is where the
    # expensive part lives: a geometry whose upload carries no COPY_SRC is re-packed and
    # serialised on the host, which for the 146 leaf cherry tree is 410 ms of the frame and
    # exists only to be written. The layout cannot change between the two checks unless the pool
    # replaced a stream, and :meth:`ArpSourceCache.geometry_ready` reads the pool directly, so
    # the pre-check is the same test the post-check makes; the post-check still runs and a build
    # that lost the race plans again with the streams back on. Everything small -- the DrawParams
    # block and the draw table -- is restaged regardless, because a material edit rewrites those
    # rows in place and the ids that name them do not move.
    geometry_key = geometry_signature(draws)
    stage_geometry = True
    verdicts: Optional[Dict[int, Tuple[int, bool, Tuple[str, ...]]]] = None
    if cache is not None:
        stage_geometry = not cache.geometry_ready(geometry_key)
        verdicts = {} if stage_geometry else cache.payload_verdicts()
    merged = plan(draws, state, geometry=stage_geometry, verdicts=verdicts)
    sizes = _stream_sizes(merged)
    refusal = _binding_refusal(sizes, device)
    if refusal is not None:
        # Before a byte is allocated: wgpu's own answer to this is a bind group that will not
        # build, a stage that encodes no frame and a picture that is black while the panel
        # still says arp is on. The renderer turns this into the note the switch explains
        # itself with, and draws the frame the shipped path draws.
        raise refusal
    buffers = {
        role: _create(device, role, sizes[role], cache)
        for role in (ROLE_VERTEX, ROLE_INDEX, ROLE_PARAMS, ROLE_TABLE)
    }
    if cache is not None and not stage_geometry and not cache.geometry_staged(
            geometry_key, buffers[ROLE_VERTEX], buffers[ROLE_INDEX]):
        # A stream was replaced while planning, so the bytes the skip assumed are gone.
        stage_geometry = True
        verdicts = {}
        merged = plan(draws, state, geometry=True, verdicts=verdicts)
        sizes = _stream_sizes(merged)
        refusal = _binding_refusal(sizes, device)
        if refusal is not None:
            raise refusal
        buffers = {
            role: _create(device, role, sizes[role], cache)
            for role in (ROLE_VERTEX, ROLE_INDEX, ROLE_PARAMS, ROLE_TABLE)
        }
    if cache is not None:
        cache.count("geometry_restages" if stage_geometry else "geometry_reuses")
    counts = dict(merged.counts)
    counts["table_bytes"] = len(merged.records) * DRAW_BYTES
    counts["vertex_bytes"] = sum(stage.record_count for stage in merged.vertices) * VERTEX_STRIDE
    counts["index_bytes"] = merged.counts["indices"] * 4
    counts["binding_limit"] = int(binding_limit(device) or -1)
    counts["params_bytes"] = len(merged.rows) * DRAW_PARAMS_SIZE
    draw_set = ArpDrawSet(
        device,
        merged.records,
        vertex_buffer=buffers[ROLE_VERTEX],
        index_buffer=buffers[ROLE_INDEX],
        params_buffer=buffers[ROLE_PARAMS],
        table_buffer=buffers[ROLE_TABLE],
        counts=counts,
        notes=merged.notes,
        owned=cache is None,
        pinned=merged.pinned,
        ground_index=merged.ground_index,
    )
    _stage(device, merged, draw_set, cache, geometry=stage_geometry)
    if cache is not None and stage_geometry:
        cache.note_geometry_staged(geometry_key, buffers[ROLE_VERTEX], buffers[ROLE_INDEX],
                                   verdicts)
    if cache is not None:
        cache.store(signature, scene_revision, draw_set)
    return draw_set
