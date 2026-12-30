"""AO stages for the Advanced Render Pipeline (owner dev2).

This module owns the pipeline/target lifecycle of the three ambient-occlusion
blocks of SPEC section 5 step 6 -- GTAO, the contact shadow march and DFAO --
and the on-demand rebuild of the DFAO distance volume. The WGSL entries live in
``shaders/arp_ao.wgsl`` (include chain: arp_abi, arp_lib_hiz, common).

SPEC section 5.3's rebuild-only-on-change rule reaches the volume's *allocation*; this
module extends it to the allocation's *contents*, and skips ``cs_dfao_build`` on a frame
that neither made a volume nor moved anything the pass reads. ``stats()`` reports the
two counts apart (``dfao_rebuilds``, ``dfao_builds``) so a frame that filled the field
and a frame that read it are never the same number.

The walk the gate skips is not free, which is the point of skipping it: over the
shipped asset's 146-box mesh arm at ``dfao.resolution`` 64, forty static frames
measure 63.6 ms each with the pass dispatched and 54.9 ms without it, so refilling a
field that nothing moved costs about 8.7 ms -- one frame in seven -- and the picture
is the same bytes either way.

Contract kept from SPEC section 6.2: one stage class with the pinned method
shape. ``encode`` isolates each block: a block whose pipeline or bind group
fails is recorded with one single-line ASCII note and skipped, and the rest of
the frame still renders (its lane simply reads as "never ran", which SPEC
section 5.4 guarantees composes identically to the effect being disabled).

A switch the shader takes back is recorded in that same lane. ``cs_contact`` clamps
``contact.min_distance`` to half of ``contact.length`` before it derives the march, so
past that ceiling the key changes nothing at all, and
:meth:`AoStage._note_contact_start` says so in the frame's notes. The bound lives in one
place -- :func:`contact_start_distance`, which mirrors the entry's clamp instead of
restating it -- so the note and the pass cannot disagree about the same frame.

Timing is CPU-side: ``time.perf_counter`` around each block's encode, which is
what the ``"timing": "cpu"`` key reports. ``render/gpu_time.py`` does arm a
device counter, but on the frame encoder as a whole rather than per lane.

SPEC deviations owned by this file (reported for the merge; the shader side of
the same story is in arp_ao.wgsl's header):

* the packed ``ao`` rgba16float texture of SPEC section 5.1 cannot exist on
  this device -- read-write storage access to rgba16float is rejected -- so
  each block writes its own write-only target (``ao_gtao``/``ao_dfao``/
  ``ao_contact``) and the composite in arp_post.wgsl applies the same fixed
  rule from the three lanes. ao.py publishes them onto the targets holder as
  ``ao_gtao_view``/``ao_dfao_view``/``ao_contact_view`` (best effort) and via
  the ``lane_views``/``lane_mask`` attributes below.
* a box is what a draw reaches, not what it fills, so every row of the table also
  carries a ``fill``: the geometry's surface area over its own box shell area, both
  in the same local units so a uniform scale cancels. ``sources.py`` measures it --
  off the triangles for a mesh row, off the exposed faces of the occupied cells for a
  voxel row -- and a record without geometry answers 1.0, a closed box. Both arms answer a
  ratio of areas inside [0, 1], because the march reads one float per box and cannot tell an
  area ratio from a volume fraction: the two arms of the shipped cherry's leaf payloads
  measure 0.27-0.38 and 0.40-0.55 that way, where a volume fraction would have said
  0.002-0.006. It travels in
  the unused pad lane of the row's low corner, so the two vec4 slots per box and the
  whole ABI of the table are untouched.
* ``dfao_field`` is ``rgba8unorm`` in 3D instead of ``r8unorm``: wgpu here
  refuses to create an r8unorm texture with STORAGE_BINDING at all. Only the ``.r``
  lane is read, so the semantics are the pinned ones. A box's hull fill does not ride
  the volume: the volume keeps one saturated minimum over the union and forgets which
  box made it, and the fill has to be read off the box that occluded, which is the one
  ``cs_dfao_sample``'s ownership walk names. It travels in the table instead.
* the DFAO boxes come from ``ctx.draws`` records through a defensive
  attribute chain (dev2's ``ArpDrawRecord`` is not merged yet); see
  ``_box_records``. That pass also lays out the ownership table the sample entry
  binds beside the boxes -- one box index per draw record, which is the numbering
  the visibility raster writes into a texel's draw id -- so the march excludes the
  receiver's own box by identity instead of guessing at it from where the point
  sits. The table holds at most ``MAX_BOXES`` distinct boxes and a
  draw set that overflows it is reported -- once per session in the notes lane,
  every frame in ``stats()`` -- because a silently dropped tail is an invisible
  quality loss.
"""

from __future__ import annotations

import math
import time
from typing import Any, Callable, Dict, List, Optional

import numpy as np
import wgpu

from ...core.errors import single_line_ascii
from . import params
from .context import cache_revision_of
from .sources import NO_PARAMS

#: Include-chain spellings this module asks the loader for (SPEC section 14).
#: loader.py is dev1's; until it is merged a caller can inject any callable
#: ``(device, name, includes) -> shader module`` -- the tests inline a minimal
#: arp_lib_hiz stand-in behind the same door.
AO_SHADER = "arp_ao"
AO_INCLUDES = ("arp_lib_hiz", "common")

#: Max box pairs either DFAO entry reads. ``_box_records`` applies it to the
#: table it uploads and ``cs_dfao_sample`` walks the table to it per self-check
#: (its scratch clamp is ARP_AO_MAX_BOXES), so this is both the memory bound and
#: the cost bound of the term, and ARP_AO_MAX_BOXES in arp_ao.wgsl is the other
#: half of the spelling
#: (tests.test_advrender_ao.test_the_box_ceiling_is_the_same_on_both_sides).
#: The sample side reads the table only through the ownership walk, which the
#: span carry bounds at two passes per ray, so the ceiling prices two table
#: walks per ray rather than one per tap -- no wall-clock figure is quoted
#: because the card is shared and timings are contended. 512 holds the shipped
#: asset's 296 distinct boxes with room; what it cannot hold is reported by name
#: in the notes lane. The build chain reads rows 0 and 1 of the same table --
#: the scene box -- and stamps the surface off the merged streams instead of
#: walking the pairs.
MAX_BOXES = 512

#: Marker for "this draw owns no box in the table": a record with no usable
#: bounds, and a record whose box the ceiling evicted. Same word as
#: ARP_AO_NO_BOX in arp_ao.wgsl and as GROUND_PLANE_ID in params.py, which is
#: convenient rather than load-bearing -- the analytic ground's visibility id is
#: rejected by the table's length, not by its value.
NO_BOX = 0xFFFFFFFF

#: The DFAO field's build chain, in dispatch order, inside one compute pass
#: labelled ``arp_dfao_build``. init clears the working layer, seed stamps the
#: streams' triangles and the box-only records' boxes, three sweeps carry the
#: chamfer forward and back, and the encode is the last sweep writing the
#: encoded field. The order is load-bearing (seed over init's FAR, each sweep
#: over the previous one's layer) and the count is pinned by name in
#: tests.test_advrender_ao's build gate as ``BUILD_DISPATCHES``.
DFAO_BUILD_ENTRIES = (
    "cs_dfao_init",
    "cs_dfao_seed",
    "cs_dfao_sweep_fwd_ab",
    "cs_dfao_sweep_fwd_ba",
    "cs_dfao_sweep_bwd_ab",
    "cs_dfao_encode",
)

#: Lane bits of ArpPostCtl.lanes (shared spelling with arp_post.wgsl).
LANE_GTAO = 1
LANE_DFAO = 2
LANE_CONTACT = 4

_LANE_BITS = {"gtao": LANE_GTAO, "dfao": LANE_DFAO, "contact": LANE_CONTACT}

_FLOAT32 = np.float32

_UF = wgpu.ShaderStage.COMPUTE

__all__ = ["AoStage", "AO_SHADER", "AO_INCLUDES", "MAX_BOXES", "NO_BOX",
           "LANE_GTAO", "LANE_DFAO", "LANE_CONTACT", "CELL_GRID",
           "CELL_LIST_LIMIT", "scratch_bytes", "contact_start_distance",
           "dfao_voxel_edge", "dfao_tap_weight", "ownership_cells",
           "pack_cells_ctl", "cell_header_len", "DFAO_BUILD_ENTRIES"]


def _default_module_provider(device, name, includes):
    """Resolve modules through dev1's loader with the pinned include chain."""
    try:
        from . import loader  # noqa: PLC0415 (loader pulls wgpu; keep lazy)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError("arp loader unavailable: %s" % exc) from exc
    fn = getattr(loader, "module_for", None)
    if fn is None:
        raise RuntimeError("arp loader has no module_for")
    try:
        return fn(device, name, includes=tuple(includes))
    except TypeError:
        # dev1 shipped the section 6.3 shape, whose third argument is only the
        # common.wgsl toggle; the pinned chain for this shader names lib_hiz
        # too, so fall back and let the loader's own include list decide.
        return fn(device, name, True)


def _val(state: Dict[str, Any], key: str, default):
    """Read one normalised-state value, flat or nested, defensively."""
    if not isinstance(state, dict):
        return default
    if key in state:
        return state[key]
    node: Any = state
    for part in key.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


# -- declared defaults, taken from the table rather than repeated here -----------
#: The values the fallbacks below hand a state that arrived without the key. Read off
#: ``params`` at import so this file cannot keep a second copy of a default the table
#: has re-tuned: the divergence this closes was ``dfao.resolution`` falling back to 32
#: against a table shipping 64, and ``dfao.range`` to 0.25 against 0.5. Only a partial
#: state reaches a fallback -- ``ViewerRenderer.set_arp_params`` normalises every key --
#: but a stage handed a bare dict is such a caller, and a test fixture always is.
def _table_default(name):
    # type: (str) -> object
    """One declared default, from the parameter table that owns it."""
    return params.spec(name).default


_DFAO_RESOLUTION_DEFAULT = int(_table_default("dfao.resolution"))
_DFAO_RANGE_DEFAULT = float(_table_default("dfao.range"))
_CONTACT_LENGTH_DEFAULT = float(_table_default("contact.length"))
_CONTACT_MIN_DISTANCE_DEFAULT = float(_table_default("contact.min_distance"))

#: The world-unit floors ``cs_contact`` writes under the scene radius and the march
#: length: ``max(cam.eye.w, 1.0e-4)``, ``max(par.contact_length * scene_r, 1.0e-4)``.
_CONTACT_WORLD_FLOOR = 1.0e-4


def _f32(value):
    # type: (object) -> float
    """One state value as the float32 lane ``abi.pack_params`` puts on the wire."""
    return float(_FLOAT32(value))


def contact_start_distance(min_distance, length, scene_radius=None):
    # type: (object, object, Optional[float]) -> Optional[tuple]
    """The march start ``cs_contact`` uses, and the ceiling that binds it.

    The host mirror of the entry's own two lines::

        let length_max = max(par.contact_length * scene_r, 1.0e-4);
        let start = clamp(par.contact_min_distance * scene_r, 0.0, length_max * 0.5);

    read back in scene radii, which is the unit ``contact.min_distance`` is published
    in, so the answer sits beside the value the caller set. Each input goes through
    float32 first because that is the arithmetic the pass runs, and the note's job is to
    agree with the shader rather to second-guess it from a bound written twice.

    ``start`` is the *only* read of the key in the entry: it feeds ``step_world`` and
    ``travelled`` and nothing else. A value above the ceiling is therefore not a march
    that starts further along, it is the identical march, and every published stop past
    the ceiling draws byte-identical pixels. At the shipped ``contact.length`` default of
    0.14 the ceiling is 0.07, which leaves 65 of the 101 stops of the published
    0.0..0.2 range inert.

    ``scene_radius`` is ``cam.eye.w``. The entry's ``1.0e-4`` floors are world units, so
    they only bite once ``contact.length * scene_r`` falls to their level; ``None`` reads
    as radius 1.0, which is the exact normalised answer whenever they do not. Returns
    ``(asked, start, ceiling)`` in scene radii, or ``None`` for inputs the entry could
    not clamp.
    """
    try:
        asked = _f32(min_distance)
        reach = _f32(length)
        radius = 1.0 if scene_radius is None else _f32(scene_radius)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(value) for value in (asked, reach, radius)):
        return None
    scene_r = max(radius, _CONTACT_WORLD_FLOOR)
    length_max = max(reach * scene_r, _CONTACT_WORLD_FLOOR)
    ceiling = _f32(length_max * 0.5 / scene_r)
    return asked, min(max(asked, 0.0), ceiling), ceiling


#: World-unit floor ``arp_ao_voxel_edge`` writes under the scene AABB -- ``max(cell,
#: 1.0e-5)`` -- which is what keeps a collapsed volume from narrowing the kernel to
#: nothing rather than to the reach falloff.
_DFAO_VOXEL_FLOOR = 1.0e-5


def dfao_voxel_edge(scene_lo, scene_hi, range_w, res):
    # type: (object, object, object, object) -> Optional[float]
    """One voxel of the DFAO volume, as the world length ``arp_ao_voxel_edge`` uses.

    The host mirror of the entry's own lines::

        let res = max(arp_ao_scratch.y, 1u);
        let cell = (arp_ao_field_hi() - arp_ao_field_lo()) / vec3<f32>(f32(res));
        return max((cell.x + cell.y + cell.z) / 3.0, 1.0e-5);

    ``range_w`` is accepted and ignored, and it has to stay in the signature for the
    callers that still hand it: the volume is the scene AABB and nothing else, precisely
    so that the knob which lengthens the reach cannot coarsen the grid the reach is measured
    on. A mirror that quietly kept inflating would describe a field the GPU does not build.

    The volume is swept on a ``dfao.resolution`` cubed grid, so this is the length under
    which the field cannot localise a hit at all -- two taps one cell apart are the same trilinear read -- and
    therefore the width of the kernel :func:`dfao_tap_weight` scores a hit with. That is
    the one place ``dfao.resolution`` reaches into the shading instead of stopping at the
    allocation: halving it doubles this edge and flattens the weighting onto the reach
    falloff alone. Each input goes through float32 because that is the arithmetic the
    pass runs. ``None`` for a malformed table or a non-finite number, which is an input
    the entry could not build a volume from either.
    """
    try:
        edge = int(res)
        lo = np.asarray(scene_lo, dtype=_FLOAT32).reshape(-1)
        hi = np.asarray(scene_hi, dtype=_FLOAT32).reshape(-1)
    except (TypeError, ValueError):
        return None
    if lo.size != 3 or hi.size != 3:
        return None
    values = [float(range_w), edge] + lo.tolist() + hi.tolist()
    if not all(math.isfinite(float(v)) for v in values):
        return None
    res_f = _f32(max(edge, 1))
    cell = (hi - lo) / res_f
    mean = _f32((cell[0] + cell[1] + cell[2]) / _f32(3.0))
    return max(float(mean), _DFAO_VOXEL_FLOOR)


def dfao_tap_weight(t, voxel, range_w, near):
    # type: (object, object, object, object) -> Optional[float]
    """What one DFAO hit at distance ``t`` is worth, mirrored from the shader.

    The host mirror of ``arp_ao_tap_weight``::

        if (near >= range_w) { return 0.0; }
        let k2 = voxel * voxel;
        let solid = max(voxel, near);
        let reach = max(1.0 - t / range_w, 0.0);
        return clamp(reach * solid * solid / max(k2 + t * t, 1.0e-9), 0.0, 1.0);

    The solid angle a blocker subtends at the shaded point falls with the square of its
    distance, ``s^2 / (s^2 + t^2)``, with ``s = max(voxel, near)`` -- the wider of the
    cell the field can resolve and the gap the march's first tap proves solid. Multiplying
    by the reach factor the march already used carries the whole term to exactly 0 at
    ``range_w``. Both halves are needed: the ratio alone leaves a tap at the wall of the
    volume saying "not quite zero" where the query says "nothing", and the reach alone is
    the shipped straight line that never mentions the voxel. Crediting the anchor with
    ``max(k, n)^2`` rather than ``k^2 + n^2`` is what lets ``resolution`` bite at all: the
    sum is identically 1 at ``t == near`` for every voxel the row can pick, so the anchor
    booked 0.85 at 32, 64 and 128 alike. This is the distance half only -- the march multiplies it by the hull fill,
    which is a property of the occluder rather than of the gap -- and ``None`` for an
    input the entry could not evaluate, following :func:`contact_start_distance` in
    running the arithmetic at float32 so the note agrees with the pass instead of
    re-deriving it in a second precision.
    """
    try:
        d = _f32(t)
        k = _f32(voxel)
        r = _f32(range_w)
        n = _f32(near)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in (d, k, r, n)):
        return None
    if n >= r:
        return 0.0
    k2 = _f32(k * k)
    solid = _f32(max(k, n))
    reach = max(_f32(1.0 - _f32(d / r)), 0.0)
    num = _f32(_f32(reach * solid) * solid)
    den = max(_f32(k2 + _f32(d * d)), 1.0e-9)
    return min(max(num / den, 0.0), 1.0)


#: Cells per axis of the grid the ownership walk is restricted to.
#:
#: Measured at 1280x720 on the shipped canopy: with the walk disabled the DFAO
#: sample pass costs 0.009 ms and with it enabled 0.267 ms, so the walk -- not the
#: volume, not the sphere trace -- is the lane. It is a linear scan of every kept
#: box per guard, and a receiver in clear air is the common case, so the scan runs
#: to the end of the table for the taps that find nothing. Eight cells per axis
#: bounds the listing to the boxes that can be within ``dfao.range`` of the probe at
#: all, which is the only question the walk answers.
CELL_GRID = 8

#: Boxes one cell may hold before the grid is coarsened a step. The limit trades the
#: walk's length against the table's size: 32 keeps the shipped canopy's 146 boxes on
#: eight cells an axis, which is a fifth of the table per probe, and a scene of large
#: overlapping boxes settles at a coarser grid rather than at a long listing.
CELL_LIST_LIMIT = 32

#: Bytes of the u32 buffer that are cell ends rather than box indices: grid^3 + 1.
def cell_header_len(grid: int) -> int:
    return int(grid) ** 3 + 1


#: Byte offsets inside the ownership grid's control block, which is exactly
#: ``struct ArpAoCells`` in ``shaders/arp_ao.wgsl``: ``lo`` and ``size`` as ``vec3<f32>``,
#: then ``grid`` and ``total`` as ``u32``. WGSL aligns a ``vec3<f32>`` to 16 bytes, not to
#: 4, so ``size`` begins a quarter-float after the third lane of ``lo`` rather than in it,
#: and the two integers land at 28 and 32. Packing this by hand with a C reader's offsets
#: names a listing length where the shader reads a cell count, the header it computes
#: points past the end of the table, every read comes back zero, and the walk finds no
#: occluder at all -- a DFAO term that costs nothing and darkens nothing.
#: ``tests/test_advrender_ao_perf.py`` reads the struct out of the shader and fails on drift.
CELLS_BYTES = 48
CELLS_OFFSET_LO = 0
CELLS_OFFSET_SIZE = 16
CELLS_OFFSET_GRID = 28
CELLS_OFFSET_TOTAL = 32


def pack_cells_ctl(grid: int, origin, edge, total: int) -> np.ndarray:
    """``struct ArpAoCells`` as 12 float32 lanes, at the offsets the shader declares.

    Pure, no wgpu: the integers are written through a uint32 view of the same four
    bytes, so the buffer holds the bits ``arp_ao_cell_listing`` reinterprets.
    """
    ctl = np.zeros(CELLS_BYTES // 4, _FLOAT32)
    base = CELLS_OFFSET_LO // 4
    ctl[base:base + 3] = np.asarray(origin, _FLOAT32).reshape(3)
    base = CELLS_OFFSET_SIZE // 4
    ctl[base:base + 3] = np.asarray(edge, _FLOAT32).reshape(3)
    lanes = ctl.view(np.uint32)
    lanes[CELLS_OFFSET_GRID // 4] = np.uint32(max(int(grid), 1))
    lanes[CELLS_OFFSET_TOTAL // 4] = np.uint32(max(int(total), 0))
    return ctl


def ownership_cells(boxes, lo, hi, range_w, grid: int = CELL_GRID):
    """Box indices per grid cell, for ``arp_ao_open_distance``'s restricted scan.

    Pure, no Qt, no wgpu: ``(table, grid, lo, size)``, where ``table`` is a flat
    uint32 array of ``grid**3 + 1`` cell ends followed by the listings, ``lo`` is the
    near corner of the grid and ``size`` one cell's edge. A box is listed in every
    cell its AABB inflated by ``range_w`` touches, so any box within ``range_w`` of a
    probe in that cell is in its listing -- which is exactly the set the walk can act
    on, because a hit is booked at ``step_floor`` and ``step_floor`` is a tenth of
    ``range_w``, and a box beyond ``range_w`` is beyond the march.

    The listing keeps the table's own order, so the scan visits the same boxes in the
    same sequence as the full-table walk it replaces. A grid that would put more than
    :data:`CELL_LIST_LIMIT` boxes in one cell is coarsened a step at a time, and one
    cell holding every box is the old walk.

    The grid is widened to swallow the table it indexes as well as the scene box it was
    handed, because a probe reads one cell and one listing: a box clipped into a
    boundary cell by a context AABB tighter than the rows would be missing from the
    listing of the cell its own far end reaches.
    """
    grid = max(int(grid), 1)
    lo = np.asarray(lo, _FLOAT32).reshape(3)
    hi = np.asarray(hi, _FLOAT32).reshape(3)
    reach = _FLOAT32(max(float(range_w), 0.0))
    rows = [(np.asarray(record[0], _FLOAT32).reshape(3),
             np.asarray(record[1], _FLOAT32).reshape(3))
            for record in list(boxes)[:MAX_BOXES]]
    for blo, bhi in rows:
        lo = np.minimum(lo, blo)
        hi = np.maximum(hi, bhi)
    span = np.maximum(hi - lo, _FLOAT32(1.0e-4)) + _FLOAT32(2.0) * reach
    while True:
        edge = np.maximum(span / _FLOAT32(grid), _FLOAT32(1.0e-6)).astype(_FLOAT32)
        ilo = (lo - reach).astype(_FLOAT32)
        cells = grid ** 3
        lists = [[] for _ in range(cells)]
        for index, (blo, bhi) in enumerate(rows):
            a = np.clip(np.floor((blo - reach - ilo) / edge).astype(np.int64),
                        0, grid - 1)
            b = np.clip(np.floor((bhi + reach - ilo) / edge).astype(np.int64),
                        0, grid - 1)
            for x in range(int(a[0]), int(b[0]) + 1):
                for y in range(int(a[1]), int(b[1]) + 1):
                    for z in range(int(a[2]), int(b[2]) + 1):
                        lists[x + grid * (y + grid * z)].append(index)
        # The question the coarsener asks is how long a probe's walk gets, and a probe
        # walks one cell: the occupancy is the longest listing, not the widest box. The
        # two are not the same number and the difference is the whole narrowing -- a
        # reach of half the scene makes every box touch dozens of cells, so measuring
        # the footprint coarsens any useful grid straight down to one cell holding the
        # whole table, which is the walk the grid was cut to avoid.
        widest = max((len(entry) for entry in lists), default=0)
        if grid == 1 or widest <= CELL_LIST_LIMIT:
            break
        grid = max(grid // 2, 1)
    table = [0] * (cells + 1)
    for i in range(cells):
        table[i + 1] = table[i] + len(lists[i])
    flat = table[:cells + 1]
    for i in range(cells):
        flat.extend(lists[i])
    return (np.asarray(flat, np.uint32), grid, ilo.astype(_FLOAT32),
            edge.astype(_FLOAT32))


def _as_f32_array(value, count: int) -> Optional[np.ndarray]:
    """Coerce a packed uniform (bytes/memoryview/ndarray) to float32.

    ``np.frombuffer`` reinterprets the bytes; ``np.asarray`` with a dtype
    would instead CAST a byte memoryview element by element and triple the
    lane count.
    """
    if value is None:
        return None
    try:
        if isinstance(value, np.ndarray):
            arr = np.ascontiguousarray(value, dtype=_FLOAT32)
        else:
            arr = np.frombuffer(value, dtype=_FLOAT32)
    except (TypeError, ValueError):
        return None
    if arr.size != count:
        return None
    return arr


def _record_fill(rec) -> float:
    """One record's hull fraction, or 1.0 for a box the shader has to trust whole.

    ``sources.py`` writes ``box_fill`` on a record whose geometry it could measure.
    Everything else -- a bounds-only fixture, a stand-in row, a number that is not a
    number -- reads back as a closed box, which keeps a table built from the shapes
    the laws of this path are written against bit-identical to the one they measured.
    """
    raw = getattr(rec, "box_fill", None)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return 1.0
    if value != value:      # NaN: not an answer, so not a change of behaviour either
        return 1.0
    return min(max(value, 0.0), 1.0)


def _record_bounds(rec) -> Optional[tuple]:
    """A record's bounds as normalized ``(lo, hi)`` float32 triples, or ``None``.

    The one bounds parser both consumers share: the box table in
    :func:`_box_records` and the seed tables in :meth:`AoStage._ensure_seed`.
    Every record shape that is plausibly shipped is tried here: an
    ``arp_aabb``/``world_bounds``/``bounds``/``box_bounds`` attribute given as
    ((mn),(mx)), a flat six numbers, or a (3, 2) array. A record without any
    usable box answers ``None``, which the box table reads as "no row" and the
    seed reads as "nothing to stamp".
    """
    raw = None
    for attr in ("world_box", "arp_aabb", "world_bounds", "bounds", "box_bounds"):
        raw = getattr(rec, attr, None)
        if raw is not None:
            break
    if raw is None:
        return None
    try:
        arr = np.asarray(raw, dtype=_FLOAT32)
        if arr.shape == (3, 2):
            mn, mx = arr[:, 0].copy(), arr[:, 1].copy()
        elif arr.shape == (2, 3):
            mn, mx = arr[0].copy(), arr[1].copy()
        elif arr.size == 6:
            flat = arr.reshape(-1)
            mn, mx = flat[:3].copy(), flat[3:].copy()
        else:
            return None
    except Exception:  # noqa: BLE001
        return None
    return np.minimum(mn, mx), np.maximum(mn, mx)


def _box_records(draws) -> tuple[List[tuple], Dict[str, int], List[int]]:
    """AABB triples ``(min3, max3, fill)`` from the draw set, a census, the owners.

    ``fill`` is the row's hull fraction: how much of the box its own geometry covers,
    in ``[0, 1]``. It rides the third slot here and the pad lane of the box's low
    corner on the device, and :func:`_ensure_field` is what puts it there. The sample
    entry reads it back out of the same slot for the box its ownership walk named, so
    unlike the volume's lanes it never has to be guessed from a union minimum. A record
    that does not answer -- no such attribute, a non-number, a number out of range --
    is a closed box, which is what every fixture on this path is and what the march
    assumed before the value existed. Duplicated bounds keep the first row's answer;
    the field takes the union minimum either way and two copies of one box with two
    different densities is not a case the shipped draw set can make.

    Both arms measure it -- triangles for a mesh row, the exposed faces of the occupied
    cells for a voxel row -- so the attribute is only ever present on a record that names
    geometry: a draw whose mesh is a brick, a branch, a spray of petals, or a puff of
    them. A 0.0 answer is real and means "this box is all air", which is the row that
    stops painting its footprint on the ground.

    dev2's ``ArpDrawSet.records`` layout is not merged; every record shape that
    is plausibly shipped is tried by the shared parser :func:`_record_bounds`
    (the seed tables read the same one, so a row's box and its seed can never
    disagree). Records without any usable box are dropped.

    The attribute chain for the box is the shipped one and the chain for the fill is
    deliberately short: a record that predates the measurement is a closed box, not a
    broken table.

    Two boxes with identical bounds are the same occluder: the field is a
    minimum over the union, so the second copy changes nothing and only spends a
    table slot and a loop step. Duplicates are folded before the ceiling. The
    shipped asset measures 592 usable rows as 296 distinct boxes, which is why
    the ceiling is a real risk only for scenes bigger than the one on disk.

    Order in the table is draw order, because the union is order-independent and
    a stable table keeps a rebuild's bytes comparable. Draw order is dropped
    only where it has to be paid for: when the distinct count exceeds
    MAX_BOXES, the largest boxes by volume claim the slots first (measured on the
    shipped table: its 256 largest cover 92.2 per cent of its box volume, the
    first 256 rows in draw order cover 74.1 per cent), and the survivors are put
    back in draw order.

    The third value is the ownership table ``cs_dfao_sample`` marches with: one
    entry per draw RECORD, in record order, holding the index that record's box
    took in the finished table or ``NO_BOX`` for a record that has no box at all
    or lost its box to the ceiling. Record order is the same numbering the
    visibility raster writes into lane x of the texel it paints (one scratch lane
    per record, ``raster.py``), which is what lets a shaded texel name the box it
    belongs to. Duplicate rows share an index, so a body that reaches the table
    through two ranges still excludes exactly one box, and the eviction path is
    resolved after the sort rather than before it: an index handed back has to be
    the one the bytes were uploaded at, not the one the row had while it was a
    candidate.

    The census names every row the table did not take. A dropped tail can only
    shrink detail, never corrupt, but it has to be visible when it happens --
    AoStage._note_ceiling turns ``dropped`` into a note and ``stats()`` reports
    all five counts every frame.
    """
    records = getattr(draws, "records", None) or ()
    seen: set = set()
    picked: List[tuple] = []
    row_box: List[Optional[tuple]] = []
    rows = 0
    boxed = 0
    for rec in records:
        rows += 1
        parsed = _record_bounds(rec)
        if parsed is None:
            row_box.append(None)
            continue
        lo, hi = parsed
        boxed += 1
        key = (lo.tobytes(), hi.tobytes())
        row_box.append(key)
        if key in seen:
            continue
        seen.add(key)
        edge = (hi - lo).astype(np.float64)
        picked.append((len(picked), float(edge[0] * edge[1] * edge[2]),
                       lo, hi, key, _record_fill(rec)))
    if len(picked) > MAX_BOXES:
        picked = sorted(picked, key=lambda item: (-item[1], item[0]))[:MAX_BOXES]
        picked.sort(key=lambda item: item[0])
    boxes: List[tuple] = []
    slot: Dict[tuple, int] = {}
    for _order, _volume, lo, hi, key, fill in picked:
        slot[key] = len(boxes)
        boxes.append((lo, hi, fill))
    owners = [slot.get(key, NO_BOX) if key is not None else NO_BOX
              for key in row_box]
    census = {
        "rows": rows,
        "boxed": boxed,
        "duplicates": boxed - len(seen),
        "distinct": len(seen),
        "kept": len(boxes),
        "dropped": len(seen) - len(boxes),
    }
    return boxes, census, owners


def _scene_bounds(ctx, boxes: List[tuple]):
    """The DFAO volume as two float32 triples: the scene AABB, widened over the table.

    ``ctx.scene_aabb`` is the preferred answer and the box list is folded in on top of
    it, because ``cs_dfao_sample`` bounds a probe that left the volume by its distance to
    the volume's own face -- a bound that only holds if every box the build wrote sits
    inside it. A context whose AABB already contains its table pays nothing for that
    (the two min/max are no-ops, and the shipped bake's corners are unchanged by this
    line); one that reports a tighter box than it hands over gets a volume that contains
    its own table rather than a march that trusts a bound the table breaks.
    """
    lo = hi = None
    aabb = getattr(ctx, "scene_aabb", None)
    try:
        if aabb is not None:
            arr = np.asarray(aabb, dtype=_FLOAT32)
            if arr.shape == (2, 3):
                lo, hi = arr[0].copy(), arr[1].copy()
            elif arr.size == 6:
                flat = arr.reshape(-1)
                lo, hi = flat[:3].copy(), flat[3:].copy()
    except Exception:  # noqa: BLE001
        lo = hi = None
    if boxes:
        blo = np.min([b[0] for b in boxes], axis=0)
        bhi = np.max([b[1] for b in boxes], axis=0)
        lo = blo if lo is None else np.minimum(lo, blo)
        hi = bhi if hi is None else np.maximum(hi, bhi)
    if lo is None:
        return np.zeros(3, dtype=_FLOAT32), np.ones(3, dtype=_FLOAT32)
    return lo, hi


class AoStage:
    """GTAO + contact shadow + DFAO: pipelines, targets, on-demand rebuilds.

    Public surface read by the post stage and by dev6:

    ``lane_views``     dict name -> texture view for the lanes that ran
    ``lane_mask``      bit flags (LANE_GTAO/LANE_DFAO/LANE_CONTACT) of the
                       lanes that actually ran this frame
    ``outputs_ready``  True once ``encode`` has published the lanes
    ``field_view``     the DFAO volume view, for tests and debugging

    Constructor args: ``device`` plus ``module_provider`` (see
    ``_default_module_provider``; the tests inject one that compiles against
    an inline arp_lib_hiz stand-in).
    """

    def __init__(self, device, adapter=None, module_provider: Optional[
        Callable[[Any, str, tuple], Any]
    ] = None) -> None:
        self.device = device
        self.adapter = adapter
        self._module_for = module_provider or _default_module_provider
        self._queue = device.queue
        # Per-lane dicts keep every device resource so one block can be torn
        # down on a size change without touching the others.
        self._targets: Dict[str, Dict[str, Any]] = {}
        self._pipelines: Dict[str, Any] = {}
        self._layouts: Dict[str, Dict[int, Any]] = {}
        self._shared: Dict[str, Any] = {}
        self._size = (0, 0)
        # Bind groups this stage has already named the same objects with. See
        # :meth:`_bind_group` for what may be reused and for how long.
        self._groups: Dict[tuple, tuple] = {}
        self._group_builds = 0
        self._group_hits = 0
        self._dfao_key = None
        # The ownership listing's key: (field key, reach). See :meth:`_ensure_cells`.
        self._cells_key = None
        self._dfao_rebuilds = 0
        # The ``cs_dfao_build`` gate: the volume this stage has filled, and every value
        # that pass reads. See :meth:`_build_inputs`.
        self._dfao_volume = None
        self._dfao_inputs = None
        # The seed tables this frame reached the build through, walked once and
        # dead with the frame. See :meth:`_frame_seed`.
        self._frame_seed_plan = None
        self._dfao_builds = 0
        self._dfao_frames = 0
        # The lane's liveness claim, the cull's ``active`` shape scoped to one
        # block: frames that asked for the DFAO lane, and the fault the last
        # refused one named. A lane asked and never completed is the dead-pass
        # shape -- a pass that dies has to fail a test, not just print a note --
        # and :meth:`stats` turns the pair into the claim the pipeline's reader
        # understands. ``dfao_frames`` counts only encodes that reached their
        # last dispatch, so a chain that dies before its sample never moves it.
        self._dfao_asks = 0
        self._dfao_fault = ""
        self._cell_grid = 0
        self._cell_entries = 0
        self.lane_mask = 0
        self.lane_views: Dict[str, Any] = {}
        self.field_view = None
        self.outputs_ready = False
        self._notes: List[str] = []
        self._ceiling_notes: List[str] = []
        self._census: Dict[str, int] = {}
        # The box table the DFAO pass reads, keyed on the draw set and the content
        # revision it reports: the table is a pure function of ``draws.records``, and a
        # frame that only moves the camera rebuilds the same 296 boxes, one numpy walk
        # per record, every frame. Cleared by ``reset``; see :meth:`_encode_dfao`.
        self._box_cache = None
        # The FNV digest ``_dfao_signature`` derives from that table, keyed on the list's
        # identity: the table is not mutated while the cache holds it, so the digest is a
        # fact about the object, not the frame.
        self._sig_cache = None
        # The owner rows ``_ensure_owners`` last uploaded, keyed on the owners list's
        # identity: an unchanged draw set yields the same rows, so re-uploading repeats
        # identical bytes into a buffer nobody else writes.
        self._owners_memo = None
        self._timings: Dict[str, float] = {}
        self._frames = 0
        # The reset ledger. ``_notes`` is rebuilt by ``ensure`` every frame, so the one
        # report that can still say "this stage was asked to drop its field, and why" after
        # the fact is a counter, and under the two-action split of
        # ``pipeline._sync_state`` it is the only way to see that a camera-only frame did
        # NOT ask.
        self._resets = 0
        self._last_reset = ""
        self._failed_once: set = set()
        # Refused ``arp_ao`` compiles, counted in ``_module`` before the raise. This
        # stage swallows a compile refusal inside ``encode`` (the lane's own note),
        # so no pipeline lane counter ever sees it -- the same lesson the cull
        # counters and the raster stage's ``compile_refusals`` were added for: a
        # note is not an assertion. The lane does not latch, so the count is
        # cumulative across the retries.
        self._compile_refusals = 0

    # -- state reads ---------------------------------------------------------

    def _state_flags(self, ctx) -> Dict[str, bool]:
        state = getattr(ctx, "state", None) or {}
        return {
            "gtao": bool(_val(state, "gtao.enable", False)),
            "contact": bool(_val(state, "contact.enable", False)),
            "dfao": bool(_val(state, "dfao.enable", False)),
        }

    def _frame_size(self, ctx) -> tuple:
        cam = _as_f32_array(getattr(ctx, "camera", None), 96)
        if cam is not None:
            return (max(int(cam[84]), 1), max(int(cam[85]), 1))
        targets = getattr(ctx, "targets", None)
        w = getattr(targets, "width", 0)
        h = getattr(targets, "height", 0)
        return (max(int(w or 1), 1), max(int(h or 1), 1))

    # -- lifecycle -----------------------------------------------------------

    def ensure(self, ctx) -> None:
        """Build pipelines and per-lane targets for the enabled blocks only.

        A disabled block never allocates its texture (SPEC 5.1 "only when
        enabled"); a size change disposes the old per-size textures and
        pipelines first, so exactly one set exists at a time.
        """
        self._notes = []
        flags = self._state_flags(ctx)
        width, height = self._frame_size(ctx)
        if (width, height) != self._size:
            self._drop_size_resources()
            self._size = (width, height)
        if self._shared.get("sampler") is None:
            self._shared["sampler"] = self.device.create_sampler(
                label="arp_ao_sampler",
                mag_filter="linear", min_filter="linear",
                # Address mode: every axis defaults to clamp-to-edge already.
            )
        for name, enabled in (
            ("gtao", flags["gtao"]),
            ("contact", flags["contact"]),
            ("dfao", flags["dfao"]),
        ):
            if not enabled or name in self._failed_once or name in self._targets:
                continue
            try:
                self._build_lane_target(name, width, height)
            except Exception as exc:  # noqa: BLE001
                self._failed_once.add(name)
                self._notes.append(
                    "arp ao %s unavailable: %s" % (name, single_line_ascii(exc))
                )

    def _build_lane_target(self, name: str, width: int, height: int) -> None:
        # COPY_SRC has no per-frame cost and lets the acceptance suite read
        # the lane pictures back for the analytic assertions.
        usage = (wgpu.TextureUsage.STORAGE_BINDING
                 | wgpu.TextureUsage.TEXTURE_BINDING
                 | wgpu.TextureUsage.COPY_SRC)
        tex = self.device.create_texture(
            label="arp_ao_%s" % name,
            size=(width, height, 1),
            sample_count=1,
            dimension="2d",
            format="rgba16float",
            usage=usage,
            mip_level_count=1,
        )
        self._targets[name] = {
            "texture": tex,
            "view": tex.create_view(label="arp_ao_%s_view" % name),
        }

    def _drop_size_resources(self) -> None:
        # ``id`` rather than identity-in-a-set because a view is not hashable on
        # every backend.
        released = set()
        for entry in self._targets.values():
            for key in ("view", "texture"):
                obj = entry.get(key)
                if obj is None or id(obj) in released:
                    continue
                released.add(id(obj))
                try:
                    obj.destroy()
                except Exception:  # noqa: BLE001
                    pass
        self._targets = {}
        self._pipelines = {}
        self._layouts = {}
        self.field_view = None
        for key in ("field_texture", "field_view", "field_write_view", "boxes",
                    "owners", "cells", "cells_ctl", "dist_a", "dist_b",
                    "dist_a_write", "dist_a_read", "dist_b_write", "dist_b_read",
                    "seed_rows", "seed_boxes", "seed_dummy"):
            obj = self._shared.pop(key, None)
            if obj is not None:
                try:
                    obj.destroy()
                except Exception:  # noqa: BLE001
                    pass
        self._forget_build()
        # Every object the remembered groups named was either destroyed just above or is
        # about to be rebuilt at the new extent. Clearing here is the "dies on a resize"
        # half of :meth:`_bind_group`'s rule, and it is also what keeps the table from
        # holding destroyed views alive.
        self._groups.clear()

    def _forget_build(self) -> None:
        """Retire the rebuild key and the build gate together.

        The gate is a claim about one texture -- "the volume the sample pass binds is the
        volume the last build filled" -- so it can only live as long as the texture it
        names. Every path that releases the volume goes through here, and ``reset`` uses
        it too, because a reset is the caller saying the field no longer describes the
        scene.
        """
        self._dfao_key = None
        self._dfao_volume = None
        self._dfao_inputs = None
        # The listing indexes the table the field owns, so it retires with it, and the
        # cell grid it reports describes the listing that is no longer resident.
        self._cells_key = None
        self._cell_grid = 0
        self._cell_entries = 0

    # -- uniform helpers -------------------------------------------------------

    def _uniform_bytes(self, ctx):
        cam = _as_f32_array(getattr(ctx, "camera", None), 96)
        par = _as_f32_array(getattr(ctx, "params", None), 64)
        if cam is None or par is None:
            raise RuntimeError("arp ao needs packed camera (96 lanes) and params (64 lanes)")
        hiz = _as_f32_array(getattr(ctx, "hiz", None), 8)
        if hiz is None:
            targets = getattr(ctx, "targets", None)
            mips = int(getattr(targets, "hiz_mips", 1) or 1)
            w, h = self._size
            hiz = np.array([w, h, mips, 0.0, 1.0 / max(w, 1), 1.0 / max(h, 1),
                            0.0, 0.0], dtype=_FLOAT32)
        return cam.tobytes(), par.tobytes(), hiz.tobytes()

    def _uniform_buffer(self, key: str, data: bytes, size: int):
        buf = self._shared.get(key)
        if buf is None:
            buf = self.device.create_buffer(
                label="arp_ao_" + key, size=size,
                usage=wgpu.BufferUsage.UNIFORM | wgpu.BufferUsage.COPY_DST,
            )
            self._shared[key] = buf
        self._queue.write_buffer(buf, 0, data)
        return buf

    def _g0_buffers(self, ctx, data=None) -> Dict[int, Any]:
        """The group-0 uniforms, from an already packed frame when the caller has one.

        ``_encode_dfao`` packs the blocks once to validate them and then hands the
        same bytes here: packing twice per frame was two numpy walks over blocks the
        first walk had already converted.
        """
        if data is None:
            data = self._uniform_bytes(ctx)
        return {
            0: self._uniform_buffer("camera", data[0], 384),
            1: self._uniform_buffer("params", data[1], 256),
            3: self._uniform_buffer("hiz", data[2], 32),
        }

    # -- pipeline plumbing -----------------------------------------------------

    def _module(self, name: str):
        cached = self._shared.get("module_" + name)
        if cached is None:
            try:
                cached = self._module_for(self.device, name, AO_INCLUDES)
            except Exception:  # noqa: BLE001 - counted, then the lane's own handler notes it
                # Counted before the raise, exactly the ``_RasterStage._module`` shape:
                # the refusal reaches ``encode``'s per-lane note, and this counter is
                # what a liveness test can require to move.
                self._compile_refusals += 1
                raise
            self._shared["module_" + name] = cached
        return cached

    def _bind_layout(self, entry: str) -> Dict[int, Any]:
        """Per-entry bind group layouts keyed by group index.

        Each group mirrors exactly the bindings the WGSL entry names; the
        layouts differ per pass and are built once.
        """
        cached = self._layouts.get(entry)
        if cached is not None:
            return cached
        camera = {"buffer": {"type": "uniform", "has_dynamic_offset": False}}
        depth_tex = {"texture": {"sample_type": "depth", "view_dimension": "2d",
                                 "multisampled": False}}
        float_tex = {"texture": {"sample_type": "unfilterable-float",
                                 "view_dimension": "2d", "multisampled": False}}
        uint_tex = {"texture": {"sample_type": "uint", "view_dimension": "2d",
                                "multisampled": False}}
        field_tex = {"texture": {"sample_type": "float", "view_dimension": "3d",
                                 "multisampled": False}}
        sampler = {"sampler": {"type": "filtering"}}
        storage_ro = {"buffer": {"type": "read-only-storage",
                                 "has_dynamic_offset": False}}
        out16 = {"storage_texture": {"format": "rgba16float",
                                     "view_dimension": "2d",
                                     "access": "write-only"}}
        field3d = {"storage_texture": {"format": "rgba8unorm",
                                       "view_dimension": "3d",
                                       "access": "write-only"}}
        dist3d = {"storage_texture": {"format": "rgba16float",
                                      "view_dimension": "3d",
                                      "access": "write-only"}}
        dist_tex = {"texture": {"sample_type": "float", "view_dimension": "3d",
                                "multisampled": False}}
        if entry in ("cs_gtao", "cs_contact"):
            layouts = {
                0: [(0, camera), (1, camera), (3, camera)],
                3: [(0, uint_tex), (1, depth_tex), (2, float_tex)],
                4: [(0, out16)],
            }
        elif entry in DFAO_BUILD_ENTRIES:
            # Per-entry interfaces, one group per role a body actually reaches. A
            # dispatch's usage scope is every resource its bind groups carry, and
            # the two working layers are EXCLUSIVE-WRITE storage when stored and
            # sampled resources when swept: a sweep whose group also held the layer
            # it reads as a write view would trip the usage-scope rule on a binding
            # its body never names. Group 0 is the frame blocks (the cell map reads
            # the scratch row), group 3 the box table -- the volume's corners, which
            # every body after the init reaches through arp_ao_field_lo/hi -- plus,
            # for the seed only, the merged streams and the rows/box-seed tables;
            # group 4 the one field/layer pair the entry touches. The init has no
            # group 3 at all: it writes air into layer A and reads nothing else.
            chain = {
                "cs_dfao_init": ({}, {3: dist3d}),
                "cs_dfao_seed": ({3: storage_ro, 7: storage_ro, 10: storage_ro,
                                  11: storage_ro, 12: storage_ro,
                                  13: storage_ro}, {3: dist3d}),
                "cs_dfao_sweep_fwd_ab": ({3: storage_ro},
                                         {4: dist3d, 5: dist_tex}),
                "cs_dfao_sweep_fwd_ba": ({3: storage_ro},
                                         {3: dist3d, 6: dist_tex}),
                "cs_dfao_sweep_bwd_ab": ({3: storage_ro},
                                         {4: dist3d, 5: dist_tex}),
                "cs_dfao_encode": ({3: storage_ro},
                                   {1: field3d, 6: dist_tex}),
            }
            g3_spec, g4_spec = chain[entry]
            layouts = {
                0: [(0, camera), (1, camera), (5, camera)],
                3: [(binding, spec) for binding, spec in sorted(g3_spec.items())],
                4: [(binding, spec) for binding, spec in sorted(g4_spec.items())],
            }
            layouts = {group: items for group, items in layouts.items() if items}
        elif entry == "cs_dfao_sample":
            # Group 0 binding 5 is the same scratch uniform the build pass gets:
            # the sample entry walks the box table for its ownership answer and
            # has to know how far the table reaches -- .x for the boxes, .z for
            # the ownership rows. Group 3 binding 6 is that ownership table,
            # which only the sample entry reads, so the build pipeline's
            # interface never names it and needs no group 3 slot for it.
            # Group 3 binding 8 is the ownership grid's geometry and binding 9 the
            # box indices per cell. Both are written with the box table, and the
            # sample pass is the only reader: the build fills the volume from every
            # box, and only the walk asks which boxes are worth a distance test.
            layouts = {
                0: [(0, camera), (1, camera), (5, camera)],
                3: [(0, uint_tex), (1, depth_tex), (3, storage_ro),
                    (4, field_tex), (5, sampler), (6, storage_ro),
                    (8, camera), (9, storage_ro)],
                4: [(2, out16)],
            }
        else:
            raise RuntimeError("unknown ao entry %s" % entry)
        built: Dict[int, Any] = {}
        for group, items in layouts.items():
            entries = []
            for binding, spec in items:
                merged = {"binding": binding, "visibility": _UF}
                merged.update(spec)
                entries.append(merged)
            built[group] = self.device.create_bind_group_layout(
                label="arp_ao_%s_g%d" % (entry, group), entries=entries)
        self._layouts[entry] = built
        return built

    def _pipeline(self, entry: str):
        cached = self._pipelines.get(entry)
        if cached is not None:
            return cached
        layouts = self._bind_layout(entry)
        full = []
        for group in range(max(layouts) + 1):
            full.append(layouts.get(group)
                        or self.device.create_bind_group_layout(entries=[]))
        pipeline = self.device.create_compute_pipeline(
            label="arp_ao_" + entry,
            layout=self.device.create_pipeline_layout(
                label="arp_ao_%s_layout" % entry, bind_group_layouts=full),
            compute={"module": self._module(AO_SHADER), "entry_point": entry},
        )
        self._pipelines[entry] = pipeline
        return pipeline

    @staticmethod
    def _group(device, label, layout, resources: Dict[int, Any]):
        return device.create_bind_group(
            label=label, layout=layout,
            entries=[{"binding": b, "resource": r} for b, r in resources.items()],
        )

    #: How many distinct identity sets one stage remembers a group for. Past this the table
    #: is dropped, which is the pre-cache behaviour: a bound cost, never a wrong picture.
    _GROUP_CACHE_LIMIT = 24

    def _bind_group(self, slot: str, label: str, layout, resources: Dict[int, Any]):
        """The group for one pass's group index, re-bound only when a name stopped holding.

        *Why reuse cannot move a pixel.* A bind group is a list of NAMES, not a snapshot of
        what they contained when it was made: it records which buffer object, which texture
        view object and which sampler object a binding refers to. Every per-frame value this
        stage passes through a group -- the camera block, the params block, the Hi-Z block,
        the scratch row, the box table, the ownership table -- is rewritten into the SAME
        object by :meth:`_uniform_buffer` / :meth:`_ensure_owners` / :meth:`_ensure_field`
        via ``queue.write_buffer``. A group that already names that buffer reads the new
        bytes, and re-creating the group would read exactly the same new bytes. The only way
        a cached group could serve stale data is if the stage wrote a frame's values into a
        *different* object while the group still named the old one -- which is precisely the
        failure the key below forbids.

        *What the key has to hold.* A view is sized by the texture it came from and a buffer
        by its ``size``, both immutable after creation, so "the same object" already carries
        "the same extent" for anything the group names. It says nothing about the frame the
        group is bound into, and this project has been bitten twice by sized state that
        outlived its holder (``1afa621``, ``cac079f``: a borrowed history pair is sized by
        the holder that lent it). So the key names the stage's own ``(width, height)`` too,
        and every release path clears the table:

        * :meth:`_drop_size_resources` -- an extent change destroys the lane targets, the
          field and the box/owner tables. Called by :meth:`ensure` and by :meth:`dispose`.
        * :meth:`reset` -- called by ``pipeline._sync_state`` exactly when
          ``RESET_ACTIONS`` says the reason drops caches, i.e. never for a camera-only frame.

        That is the ``pipeline.py`` rule applied rather than a third one invented here: a
        group whose names are stage-owned buffers plus a pool view survives an orbit (a
        camera write cannot change either identity) and dies on a resize, a content revision,
        a parameter change or a caller request.
        """
        ordered = [resources[b] for b in sorted(resources)]
        key = (slot, self._size, id(layout)) + tuple(id(obj) for obj in ordered)
        held = self._groups.get(key)
        if held is not None and held[2] is layout and \
                all(a is b for a, b in zip(held[1], ordered)):
            self._group_hits += 1
            return held[0]
        group = self._group(self.device, label, layout, resources)
        if len(self._groups) >= self._GROUP_CACHE_LIMIT:
            self._groups.clear()
        # The held tuple is what keeps ``id`` honest: an object referenced here cannot be
        # collected, so its address cannot be recycled onto a different resource.
        self._groups[key] = (group, ordered, layout)
        self._group_builds += 1
        return group

    # -- encode ----------------------------------------------------------------

    def encode(self, encoder, ctx, targets) -> None:
        """Encode the enabled AO passes. One failing block never kills the frame.

        Returns None per the stage contract; consumers read ``lane_mask`` /
        ``lane_views`` afterwards. Each block times CPU-side around its own
        pass; the number is recorded per frame, not accumulated.
        """
        self._notes = []
        self.lane_mask = 0
        self.lane_views = {}
        self.outputs_ready = False
        flags = self._state_flags(ctx)
        if flags["dfao"]:
            self._dfao_asks += 1
        if flags["contact"]:
            # Ahead of the dispatch, and not inside it: the clamp is a fact about the
            # frame's parameters, so it belongs on the lane even for a block whose
            # pipeline or bind group then fails and writes its own note.
            self._note_contact_start(ctx)
        ran: Dict[str, bool] = {}
        for name, entry in (("gtao", "cs_gtao"), ("contact", "cs_contact"),
                            ("dfao", None)):
            if not flags[name] or name in self._failed_once:
                ran[name] = False
                continue
            started = time.perf_counter()
            try:
                if name == "dfao":
                    ran[name] = self._encode_dfao(encoder, ctx, targets)
                else:
                    ran[name] = self._encode_march(encoder, ctx, targets, name, entry)
            except Exception as exc:  # noqa: BLE001
                ran[name] = False
                self._notes.append("arp ao %s skipped: %s"
                                   % (name, single_line_ascii(exc)))
                if name == "dfao":
                    self._dfao_fault = self._notes[-1]
            if ran[name]:
                self._timings[name] = (time.perf_counter() - started) * 1000.0
        if not ran["dfao"]:
            # The gate is a claim this frame makes or does not make. A DFAO that was off,
            # that errored part way through, or that could not allocate never reached the
            # end of ``_encode_dfao``, so nothing re-validated the volume across the gap;
            # the first frame after the switch refills instead of resting on an argument
            # about what the gap could have done. One build per deliberate toggle is the
            # cheap side of that trade, and it is what makes ``dfao.enable`` off then on --
            # a switch that tears nothing down -- an invalidation event and not a hole.
            self._dfao_volume = None
            self._dfao_inputs = None
        for name in ("gtao", "contact", "dfao"):
            if ran[name]:
                self.lane_mask |= _LANE_BITS[name]
                self.lane_views[name] = self._targets[name]["view"]
        self.outputs_ready = True
        for key, attr in (("gtao", "ao_gtao_view"), ("dfao", "ao_dfao_view"),
                          ("contact", "ao_contact_view")):
            # Every lane is republished each frame, including as None: a holder
            # survives across frames, so leaving an old view behind would let the
            # composite read an AO texture this frame never wrote (and, once the
            # lane texture is rebuilt at a new size, a destroyed view).
            try:
                setattr(targets, attr, self.lane_views.get(key))
            except Exception:  # noqa: BLE001 (dev6 may hand a frozen holder)
                pass
        self._frames += 1

    def _march_inputs(self, targets):
        vis = getattr(targets, "visibility_view", None)
        depth = getattr(targets, "depth_view", None)
        hiz = getattr(targets, "hiz_view", None)
        if vis is None or depth is None or hiz is None:
            raise RuntimeError("arp ao needs visibility/depth/hiz views")
        return vis, depth, hiz

    @staticmethod
    def _compute_pass(encoder, label, pipeline, groups, size):
        """One compute pass whose encoder always closes.

        A raise between begin and end would leave the encoder locked and let
        one bad pass swallow the whole frame; ``finally`` keeps that inside
        this pass so the caller's per-block handler can note and continue.
        """
        pass_ = encoder.begin_compute_pass(label=label)
        try:
            pass_.set_pipeline(pipeline)
            for index, group in groups:
                pass_.set_bind_group(index, group)
            pass_.dispatch_workgroups(*size)
        finally:
            pass_.end()

    def _encode_march(self, encoder, ctx, targets, name, entry) -> bool:
        """One screen-space march, straight into the texture the composite binds.

        A pass that raises leaves the lane out of ``lane_mask`` and the composite
        substitutes the identity for the whole lane, so a lane is never read while it
        holds last frame's bytes.
        """
        pipeline = self._pipeline(entry)
        layouts = self._bind_layout(entry)
        g0 = self._g0_buffers(ctx)
        vis, depth, hiz = self._march_inputs(targets)
        lane = self._targets[name]
        group0 = self._bind_group("march:%s:g0" % name, "arp_ao_%s_g0" % name,
                                  layouts[0], {0: g0[0], 1: g0[1], 3: g0[3]})
        group3 = self._bind_group("march:%s:g3" % name, "arp_ao_%s_g3" % name,
                                  layouts[3], {0: vis, 1: depth, 2: hiz})
        group4 = self._bind_group("march:%s:g4" % name, "arp_ao_%s_g4" % name,
                                  layouts[4], {0: lane["view"]})
        width, height = self._size
        self._compute_pass(encoder, "arp_ao_" + name, pipeline,
                           [(0, group0), (3, group3), (4, group4)],
                           ((width + 7) // 8, (height + 7) // 8, 1))
        return True

    def _dfao_signature(self, ctx, boxes: List[tuple], res: int, rng: float):
        """Rebuild key: (asset/representation signature, resolution, range).

        dev2's draw set may carry an explicit ``signature``; without one the
        payload the field is built from is the signature: the box bytes (as
        shipped) PLUS the seed tables the chain now stamps the field from -- one
        row per triangle-carrying record and one lo/hi pair per geometry-less
        record, :meth:`_seed_plan`'s exact upload. An identical scene never
        rebuilds, and any representation change (different boxes, or the same
        boxes measured against different geometry, or a record whose triangles
        moved within them) does. The merged streams' bytes themselves are not
        hashed -- they are restaged exactly when the draw set is rebuilt, and a
        set whose rows and boxes are unchanged is a scene whose seed is
        unchanged -- so the digest stays a per-frame walk over a few thousand
        record integers and floats, numpy's ``tobytes`` plus one ``hash``.
        Only the box-byte FNV walk is identity-cached (``_sig_cache``); the
        seed-table hash is recomputed every frame and always rides the key.
        """
        sig = getattr(ctx.draws, "signature", None)
        if sig is None:
            # FNV-1a over every box byte: truncating to a low word would let
            # boxes that share lo.x collide and freeze the field on moves.
            cached = self._sig_cache
            if cached is not None and cached[0] is boxes:
                # The table is the one this stage built and holds: the walk over its
                # bytes repeats itself until the object is replaced (a content change
                # replaces it via the box cache). Only the box digest is cached here --
                # the seed-table hash below is recomputed every frame and always rides
                # the key, because task-arp2d's field is stamped from triangles that can
                # move inside unchanged bounds; caching that hash too would freeze the
                # field on exactly those moves.
                sig = cached[1]
            else:
                digest = 2166136261
                for lo, hi, fill in boxes:
                    raw = np.ascontiguousarray(
                        np.asarray(np.concatenate(
                            (lo, hi, np.array([fill], np.float32))),
                            np.float32)).tobytes()
                    for byte in raw:
                        digest = ((digest ^ byte) * 16777619) & 0xFFFFFFFF
                sig = digest
                self._sig_cache = (boxes, sig)
            rows_data, boxes_data, _n, (slo, shi) = self._frame_seed(ctx.draws)
            # The seed tables ride the same key under one content hash of their
            # exact bytes plus the hull they widen the volume with: a changed row
            # or a record that moved moves the digest, a steady scene repeats the
            # bytes and the key holds.
            if slo is None:
                hull_bytes = b""
            else:
                hull_bytes = b"".join(
                    np.ascontiguousarray(np.asarray(a, np.float32)).tobytes()
                    for a in (slo, shi))
            sig = (sig, hash(rows_data + boxes_data + hull_bytes))
        return (sig, res, round(float(rng), 6))

    def _ensure_field(self, ctx, boxes: List[tuple]) -> bool:
        """Create/rebuild the DFAO volume only when the key moved (SPEC 5.3).

        Answers whether this call *made* the volume: True when it created a texture,
        False when it left the resident one alone. That is the first half of
        :meth:`_encode_dfao`'s gate on ``cs_dfao_build``, and it is cheap here because
        the rebuild branch is the only writer of the texture. It is a necessary condition
        for a refill and not a sufficient one -- the build pass also reads a per-frame
        uniform this key never names -- so the gate leans on :meth:`_build_inputs` for
        the rest.
        """
        state = getattr(ctx, "state", None) or {}
        # The table's defaults, the same pair ``_field_res`` reads, so a partial state
        # cannot size the volume one way and price the scratch uniform the other.
        res = max(int(_val(state, "dfao.resolution", _DFAO_RESOLUTION_DEFAULT)), 4)
        rng = float(_val(state, "dfao.range", _DFAO_RANGE_DEFAULT))
        key = self._dfao_signature(ctx, boxes, res, rng)
        if self._dfao_key == key and self._shared.get("field_texture") is not None:
            return False
        lo, hi = _scene_bounds(ctx, boxes)
        # The seed stamps every record's own geometry, not only the boxes the
        # ceiling kept, and ``arp_ao_field_outside``'s bound -- a probe outside
        # the volume is at least that far from every solid thing -- holds only
        # while the volume contains what was stamped. So the records' own hull
        # folds in beside the table, the same fold ``_scene_bounds`` makes for
        # the boxes it was handed; a record whose hull moves moves the seed
        # digest, which is the key's other half, so the volume cannot go stale
        # over an extent this fold grew.
        slo, shi = self._frame_seed(ctx.draws)[3]
        if slo is not None:
            lo = np.minimum(lo, slo)
            hi = np.maximum(hi, shi)
        # The bare scene box, with no range term anywhere near it: arp_ao_field_lo and
        # arp_ao_field_hi hand these two rows to the build, to the sample's uv map and to
        # the tap kernel's voxel, so this is the one place the volume is defined and the
        # reach knob cannot widen the cell it is measured against.
        span = 2 + 4 * len(boxes)
        table = np.zeros((span, 4), dtype=_FLOAT32)
        table[0, :3] = lo
        table[1, :3] = hi
        for i, (blo, bhi, fill) in enumerate(boxes):
            table[2 + 2 * i, :3] = blo
            table[2 + 2 * i, 3] = fill   # arp_ao_box_fill reads the pad lane
            table[3 + 2 * i, :3] = bhi
        data = table.tobytes()
        old = self._shared.get("field_texture")
        # COPY_SRC has no per-frame cost and lets the acceptance suite read the
        # encoded volume back for occupancy assertions, the same door the lane
        # textures open (``_build_lane_target``).
        usage = (wgpu.TextureUsage.STORAGE_BINDING
                 | wgpu.TextureUsage.TEXTURE_BINDING
                 | wgpu.TextureUsage.COPY_SRC)
        tex = self.device.create_texture(
            label="arp_dfao_field",
            size=(res, res, res), sample_count=1, dimension="3d",
            format="rgba8unorm", usage=usage, mip_level_count=1,
        )
        view = tex.create_view(label="arp_dfao_field_view")
        # The two working distance layers the build chain's chamfer sweeps
        # ping-pong through, in world units. Same edge as the field, same
        # lifetime: a sweep reads only what the previous sweep of the same
        # chain wrote, so the pair is retired with the volume it feeds. (The
        # loop walks ``dist_key``: ``key`` is the rebuild key this method ends
        # by storing.)
        for dist_key in ("dist_a", "dist_b"):
            old_dist = self._shared.get(dist_key)
            if old_dist is not None:
                try:
                    old_dist.destroy()
                except Exception:  # noqa: BLE001
                    pass
            dist = self.device.create_texture(
                label="arp_dfao_" + dist_key,
                size=(res, res, res), sample_count=1, dimension="3d",
                format="rgba16float", usage=usage, mip_level_count=1,
            )
            self._shared[dist_key] = dist
            self._shared[dist_key + "_write"] = dist.create_view(
                label="arp_dfao_%s_store" % dist_key)
            self._shared[dist_key + "_read"] = dist.create_view(
                label="arp_dfao_%s_read" % dist_key)
        buf = self._shared.get("boxes")
        if buf is None or buf.size != len(data):
            if buf is not None:
                try:
                    buf.destroy()
                except Exception:  # noqa: BLE001
                    pass
            buf = self.device.create_buffer(
                label="arp_dfao_boxes", size=len(data),
                usage=wgpu.BufferUsage.STORAGE | wgpu.BufferUsage.COPY_DST,
            )
            self._shared["boxes"] = buf
        self._queue.write_buffer(buf, 0, data)
        if old is not None:
            try:
                old.destroy()
            except Exception:  # noqa: BLE001
                pass
        self._shared["field_texture"] = tex
        self._shared["field_view"] = view
        self._shared.pop("field_write_view", None)   # stale after a rebuild
        self.field_view = view
        self._dfao_key = key
        self._dfao_rebuilds += 1
        return True

    def _dfao_range_w(self, ctx) -> float:
        """``dfao.range`` in world units: the fraction times the scene radius.

        One reading for the places that need it. :meth:`_ensure_field` scales what a
        cell's stored depth MEANS by it (and only that -- the volume's extent is the scene
        box, deliberately not this product), :meth:`_ensure_cells` inflates every box by it
        before deciding which cells that box can be seen from, and ``cs_dfao_sample``
        rebuilds it from ``par.dfao_range * cam.eye.w``. A second arithmetic path here would
        let one of the three drift.
        """
        state = getattr(ctx, "state", None) or {}
        rng = float(_val(state, "dfao.range", _DFAO_RANGE_DEFAULT))
        cam = _as_f32_array(getattr(ctx, "camera", None), 96)
        radius = float(cam[83]) if cam is not None else 0.0
        return rng * radius

    def _ensure_cells(self, ctx, boxes: List[tuple], range_w: float) -> None:
        """Upload the ownership grid the sample walk narrows the box table with.

        The listing names indices into ``arp_dfao_boxes``, so it is only ever correct
        beside the table it was cut from, and it is only wide enough for the range it was
        cut with: every box is grown by ``range_w`` before it is stamped into cells, so a
        probe finds all the boxes that could touch it within that reach. That makes the
        scene radius part of the key and not just the table -- ``cs_dfao_sample`` reads
        the live reach from ``cam.eye.w`` each frame, so a radius change with an
        unchanged table asks for a wider listing over the same indices, exactly the split
        :meth:`_build_inputs` names for the volume. Same key plus the same buffers means
        the frame is told to reuse what is already uploaded. A grid the stage cannot
        build (no camera block, an empty table) falls back to one cell holding every box
        in table order -- the slower answer, never a wrong one.
        """
        key = (self._dfao_key, round(float(range_w), 6))
        if (key == self._cells_key and self._shared.get("cells") is not None
                and self._shared.get("cells_ctl") is not None):
            return
        lo, hi = _scene_bounds(ctx, boxes)
        grid = 0
        table = np.zeros(cell_header_len(1), dtype=np.uint32)
        origin = np.zeros(3, _FLOAT32)
        edge = np.ones(3, _FLOAT32)
        if boxes and range_w > 0.0:
            try:
                table, grid, origin, edge = ownership_cells(boxes, lo, hi, range_w)
            except Exception:  # noqa: BLE001 -- a grid is an optimisation
                grid = 0
        if grid <= 0:
            # One cell, every box, in table order: the walk the shader falls back to.
            n = min(len(boxes), MAX_BOXES)
            table = np.asarray([0, n] + list(range(n)), np.uint32)
            grid = 1
            origin = np.asarray(lo, _FLOAT32) - _FLOAT32(max(range_w, 0.0))
            edge = np.maximum(np.asarray(hi, _FLOAT32) - np.asarray(lo, _FLOAT32),
                              _FLOAT32(1.0e-4)) + _FLOAT32(2.0 * max(range_w, 0.0))
        payload = table.tobytes()
        buf = self._shared.get("cells")
        if buf is None or buf.size != len(payload):
            if buf is not None:
                try:
                    buf.destroy()
                except Exception:  # noqa: BLE001
                    pass
            buf = self.device.create_buffer(
                label="arp_dfao_cells", size=len(payload),
                usage=wgpu.BufferUsage.STORAGE | wgpu.BufferUsage.COPY_DST,
            )
            self._shared["cells"] = buf
        self._queue.write_buffer(buf, 0, payload)
        total = int(table[grid ** 3]) if len(table) > grid ** 3 else 0
        ctl = pack_cells_ctl(grid, origin, edge, total)
        cbuf = self._shared.get("cells_ctl")
        if cbuf is None or cbuf.size != ctl.nbytes:
            if cbuf is not None:
                try:
                    cbuf.destroy()
                except Exception:  # noqa: BLE001
                    pass
            cbuf = self.device.create_buffer(
                label="arp_dfao_cells_ctl", size=ctl.nbytes,
                usage=wgpu.BufferUsage.UNIFORM | wgpu.BufferUsage.COPY_DST,
            )
            self._shared["cells_ctl"] = cbuf
        self._queue.write_buffer(cbuf, 0, ctl.tobytes())
        self._cell_grid = grid
        self._cell_entries = total
        self._cells_key = key

    # -- the build gate --------------------------------------------------------

    def _seed_streams(self, draws) -> tuple:
        """The merged streams the seed entry reads, or ``None`` where absent.

        The draw set's buffer properties raise on a disposed or superseded set
        rather than answering ``None`` -- a set whose buffers belong to a newer
        build must not be bound -- so every stream is read through this guard and
        a set that cannot name its streams falls back to the box-seed path: the
        field is then built from the rows' bounds alone, which is what the
        bounds-only fixtures and a superseded set both want.
        """
        streams = []
        for name in ("vertex_buffer", "index_buffer", "params_buffer"):
            try:
                streams.append(getattr(draws, name, None))
            except Exception:  # noqa: BLE001 -- the property's own refusal
                streams.append(None)
        return tuple(streams)

    def _seed_plan(self, draws) -> tuple:
        """Walk the records once and answer what the seed tables will hold.

        ``(rows_bytes, boxes_bytes, row_count, bounds)`` -- the exact bytes
        :meth:`_ensure_seed` uploads plus the hull of every record's bounds,
        rows and box-only rows alike, so the volume can be widened over the
        geometry the seed stamps and not only over the table it keeps. Total
        over any record: a record the parser cannot read falls to the box path
        with no bounds and contributes nothing, which is where the shipped
        ``_box_records`` leaves it too.
        """
        vertex, index, params = self._seed_streams(draws)
        rows: List[tuple] = []
        boxes: List[float] = []
        lo = hi = None
        for rec in getattr(draws, "records", None) or ():
            count = int(getattr(rec, "index_count", 0) or 0)
            bounds = _record_bounds(rec)
            if count > 0 and vertex is not None and index is not None \
                    and params is not None:
                rows.append((int(getattr(rec, "index_base", 0) or 0),
                             int(getattr(rec, "vertex_base", 0) or 0),
                             int(count),
                             int(getattr(rec, "params_row", NO_PARAMS))))
            elif bounds is not None:
                blo, bhi = bounds
                boxes.extend((float(blo[0]), float(blo[1]), float(blo[2]), 0.0,
                              float(bhi[0]), float(bhi[1]), float(bhi[2]), 0.0))
            if bounds is not None:
                blo, bhi = bounds
                lo = blo.copy() if lo is None else np.minimum(lo, blo)
                hi = bhi.copy() if hi is None else np.maximum(hi, bhi)
        rows_data = (np.asarray(rows, np.uint32).reshape(-1, 4).tobytes()
                     if rows else b"")
        boxes_data = (np.asarray(boxes, np.float32).tobytes()
                      if boxes else b"")
        return rows_data, boxes_data, len(rows), (lo, hi)

    def _frame_seed(self, draws) -> tuple:
        """The seed tables this frame reaches the build through, walked once.

        One encode touches the tables three times -- the rebuild key digests
        them, the build inputs name their row count, and a fill uploads them --
        so the record walk is answered once and the slot dies with the frame:
        ``_encode_dfao`` clears it at its top, and the draws identity in the
        slot keeps a direct (test) call from reading another context's plan.
        """
        if self._frame_seed_plan is not None and self._frame_seed_plan[0] is draws:
            return self._frame_seed_plan[1]
        plan = self._seed_plan(draws)
        self._frame_seed_plan = (draws, plan)
        return plan

    def _ensure_seed(self, ctx, draws) -> int:
        """Upload the seed tables the build chain's ``cs_dfao_seed`` reads.

        One ``vec4<u32>`` row per record that carries triangles -- exactly the
        ``index_base``/``vertex_base``/``index_count``/``params_row`` facts the
        raster's ``draw_indexed`` dispatches with -- and one lo/hi pair per record
        that has a box but no triangles (the analytic ground, a released source).
        The seed stamps the merged streams' OWN geometry: mesh rows as their
        staged triangles, voxel rows as the per-cell box soup the raster draws, so
        the field's zero set is the surface and not the hull. Re-uploaded on every
        fill, which is the only frame that reads it -- a fill is already the rare
        event, so the tables carry no key of their own.
        """
        rows_data, boxes_data, n_rows, _hull = self._frame_seed(draws)
        # A row padded in is (0, 0, 0, 0): the seed entry reads n_tri off lane z,
        # zero triangles means the stamping loop never runs, so the row is inert.
        # A box pair padded in is deliberately INVERTED -- hi under lo -- which
        # seeds nothing: the stamping range ends before it starts. A zero pair
        # would stamp the field's near corner as solid, which is the one way
        # padding could paint.
        self._seed_buffer("seed_rows", rows_data,
                          b"\x00" * 16)
        self._seed_buffer("seed_boxes", boxes_data,
                          np.asarray([1.0, 1.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0],
                                     np.float32).tobytes())
        dummy = self._shared.get("seed_dummy")
        if dummy is None:
            dummy = self.device.create_buffer(
                label="arp_dfao_seed_dummy", size=16,
                usage=wgpu.BufferUsage.STORAGE | wgpu.BufferUsage.COPY_DST,
            )
            self._shared["seed_dummy"] = dummy
        return n_rows

    def _seed_buffer(self, key: str, data: bytes, pad: bytes) -> None:
        """(Re)create one seed table buffer, exact-sized to its payload.

        The payload is padded out to the buffer's own size, because the entry
        reads its row count with ``arrayLength`` -- the buffer's whole extent,
        not the length of the last write -- and a stale tail would be geometry
        the draw set no longer holds. The pad is applied in whole units and the
        surplus truncated, because a pad unit can be wider than an empty
        table's floor: the box pad is a 32-byte pair and an all-mesh scene's
        box table floors at 16, so a floor division there answered ZERO pads
        and an empty payload -- and the queue refuses an empty write
        (measured: ``arp ao dfao skipped: Invalid data_offset`` on the shipped
        asset, every frame, the build chain never run once). A truncated pad
        is safe on both tables: a zero row is inert, and a half pair is short
        one vec4 of ``n_boxes = arrayLength / 2`` so the shader never reads it.
        """
        want = max(len(data), 16)
        buf = self._shared.get(key)
        if buf is not None and buf.size != want:
            try:
                buf.destroy()
            except Exception:  # noqa: BLE001
                pass
            buf = None
        if buf is None:
            buf = self.device.create_buffer(
                label="arp_dfao_" + key, size=want,
                usage=wgpu.BufferUsage.STORAGE | wgpu.BufferUsage.COPY_DST,
            )
            self._shared[key] = buf
        gap = want - len(data)
        units = (gap + len(pad) - 1) // len(pad)
        payload = (data + pad * units)[:want]
        self._queue.write_buffer(buf, 0, payload)

    def _build_inputs(self, ctx, boxes: List[tuple], res: int):
        """Every value the build chain reads, as the pass itself sees it.

        The chain is a pure function of six things, and :meth:`_ensure_field`'s rebuild
        key names all but the radius (and the volume, which the caller matches by
        identity):

        * the seed tables, which only a rebuild writes, so a frame that did not
          rebuild one reads the bytes the last build read;
        * ``arp_ao_scratch`` -- the box count and the volume edge, both here;
        * ``arp_ao_par.dfao_range``, which the key carries as ``rng``;
        * ``arp_ao_cam.eye.w``, the **scene radius**. It scales the range into world
          units, so it sets both the volume's extent and the divide in
          ``1 - d / range_w``: every texel moves with it. It rides the per-frame
          camera block and the rebuild key never names it. A range and a radius are the
          same distance in different units, and keying on only one of them would freeze
          a field the other had moved, which is the whole reason the gate is not simply
          ``if not refilled: return``;
        * the destination volume, matched by object identity in the caller;
        * the seed ROW COUNT, here. The key digests the tables' bytes when the draw
          set carries no signature of its own, so production catches every record
          change there; the count rides the inputs as the cheap observable for a set
          that does carry one -- the same granularity the shipped gate held for box
          payloads, where a changed payload under a constant count was the caller's
          contract too.

        What it does not read is the point: group 0 is camera, params and scratch, group
        3 the seed tables, and the entries name no matrix lane, no jitter, no frame
        index, no depth and no HiZ. So a push of an unchanged scene moves nothing the
        pass can see, which is what makes the skip worth taking. ``None`` for blocks
        the uniform path will not parse means "cannot tell", and the caller builds.
        """
        cam = _as_f32_array(getattr(ctx, "camera", None), 96)
        par = _as_f32_array(getattr(ctx, "params", None), 64)
        if cam is None or par is None:
            return None
        # Lane 83: ``eye`` owns lanes 80..83 of ``ArpCamera`` and its ``.w`` carries the
        # radius (``arp_abi.wgsl``) -- the lane :meth:`_frame_size` steps past at 84/85
        # when it reads the extent.
        radius = float(cam[83])
        # The whole params block rather than the one lane the entry reads, because
        # ``abi.pack_params`` is a pure function of the normalised state the frame
        # carries: an unchanged block is an unchanged ``dfao_range``, and no lane index
        # in this file then has to keep step with ``params.ARPPARAMS_FLOAT_LANES``.
        # Conservative in the safe direction only -- a state edit moves the block, and a
        # steady frame repeats it byte for byte.
        seed_rows = self._frame_seed(ctx.draws)[2]
        return (len(boxes), int(res), radius, par.tobytes(), seed_rows)

    def _ensure_owners(self, owners: List[int]):
        """Upload this draw set's draw-id -> box-index table and return its buffer.

        Written every frame, not on the field's rebuild key: the volume and the
        owners answer different questions. An unchanged box table reached through
        different rows -- a record added, a representation swapped, the ceiling
        evicting a different tail -- is the same field and a different owner for
        every texel in it, and only the owner follows the ids the visibility
        raster is writing this frame. The buffer is four bytes a record, so the
        shipped 592-row set costs 2368 bytes an upload -- which an unchanged draw
        set repeats as identical bytes into a buffer nothing else writes, so the
        rows are memoised on the list's identity and the upload is skipped while
        the table stands. ``reset`` drops the memo with the box table it came from.
        """
        memo = self._owners_memo
        if memo is not None and memo[0] is owners:
            buf = self._shared.get("owners")
            if buf is not None and buf.size >= max(len(owners), 1) * 4:
                return buf
        data = np.asarray(owners, dtype=np.uint32).tobytes()
        want = max(len(data), 4)
        buf = self._shared.get("owners")
        if buf is not None and buf.size < want:
            # Grow only. A table longer than this frame's rows is harmless: the
            # shader bounds the lookup by the row count in the scratch uniform, so
            # a stale tail can never be read, and re-creating on every shrink would
            # spend a device allocation per frame on a flickering draw set.
            try:
                buf.destroy()
            except Exception:  # noqa: BLE001
                pass
            buf = None
        if buf is None:
            buf = self.device.create_buffer(
                label="arp_dfao_owners", size=want,
                usage=wgpu.BufferUsage.STORAGE | wgpu.BufferUsage.COPY_DST,
            )
            self._shared["owners"] = buf
        if data:
            self._queue.write_buffer(buf, 0, data)
        self._owners_memo = (owners, data)
        return buf

    def _encode_dfao(self, encoder, ctx, targets) -> bool:
        # One frame, one record walk: the seed slot dies here, before the key,
        # the inputs and a fill each reach it.
        self._frame_seed_plan = None
        # The box table is a pure function of the draw set's records: keyed on the set
        # and the content revision, an orbit reuses it and only a content change pays
        # the per record numpy walk again. A context that reports no content counter
        # falls back to ``scene_revision``, which moves with the camera, so a hand-made
        # context merely loses the reuse rather than risking a stale table. The seed
        # tables stay per-frame by design: a triangle can move inside unchanged bounds,
        # and only a fresh walk of their bytes can see it (the key above always folds
        # that walk in).
        key = (id(ctx.draws), cache_revision_of(ctx))
        cache = self._box_cache
        if cache is not None and cache[0] == key:
            boxes, census, owners = cache[1], cache[2], cache[3]
        else:
            boxes, census, owners = _box_records(ctx.draws)
            self._box_cache = (key, boxes, census, owners)
        self._census = census
        self._note_ceiling(census)
        if not boxes:
            raise RuntimeError("no aabb records for dfao")
        refilled = self._ensure_field(ctx, boxes)
        # The listing is keyed by the table *and* the reach, so a refill rebuilds it and
        # a scene radius change over an unchanged table rebuilds it too. It has to be in
        # place before ``g3_sample`` names it.
        self._ensure_cells(ctx, boxes, self._dfao_range_w(ctx))
        vis = getattr(targets, "visibility_view", None)
        depth = getattr(targets, "depth_view", None)
        if vis is None or depth is None:
            raise RuntimeError("arp dfao needs visibility/depth views")
        packed = self._uniform_bytes(ctx)  # validates the packed blocks
        res = self._field_res(ctx)
        scratch = self._uniform_buffer(
            "scratch", scratch_bytes(self._box_count(ctx, boxes), res,
                                     len(owners)), 16)
        g0 = self._g0_buffers(ctx, packed)
        volume = self._shared.get("field_texture")
        inputs = self._build_inputs(ctx, boxes, res)
        # The build walk is ``res`` cubed cells swept four times over -- 262,144
        # cells, an init, a seed and four chamfer passes at the shipped 64 voxels --
        # against a field a steady scene already holds. It goes with the refill, and
        # the refill goes with the texture: ``_ensure_field`` answers whether this
        # frame made the volume, and ``_build_inputs`` whether anything the chain
        # reads moved since the frame that last filled it. Both halves have to hold.
        # An unanswerable frame (``inputs is None``) builds, and so does any frame
        # whose volume is not the object the last build wrote, because a new texture
        # is an empty texture.
        if (refilled or inputs is None or volume is not self._dfao_volume
                or inputs != self._dfao_inputs):
            if self._shared.get("field_write_view") is None:
                # Storage use needs its own view from the same texture.
                self._shared["field_write_view"] = volume.create_view(
                    label="arp_dfao_field_store")
            seed_rows = self._ensure_seed(ctx, ctx.draws)
            # One bind group set per entry, each naming exactly the bindings that
            # entry's call graph reaches (:meth:`_bind_layout` mirrors the split).
            g0_build = self._bind_group("dfao_build:g0", "arp_dfao_build_g0",
                                        self._bind_layout("cs_dfao_init")[0],
                                        {0: g0[0], 1: g0[1], 5: scratch})
            vertex, index, params = self._seed_streams(ctx.draws)
            seed_streams = {7: vertex or self._shared["seed_dummy"],
                            10: index or self._shared["seed_dummy"],
                            11: self._shared["seed_rows"],
                            12: params or self._shared["seed_dummy"],
                            13: self._shared["seed_boxes"]}
            g3_seed = self._bind_group(
                "dfao_build:seed:g3", "arp_dfao_seed_g3",
                self._bind_layout("cs_dfao_seed")[3],
                {3: self._shared["boxes"], **seed_streams})
            g3_sweep = self._bind_group(
                "dfao_build:sweep:g3", "arp_dfao_sweep_g3",
                self._bind_layout("cs_dfao_sweep_fwd_ab")[3],
                {3: self._shared["boxes"]})
            g4_layer_a = self._bind_group(
                "dfao_build:g4a", "arp_dfao_layer_a_g4",
                self._bind_layout("cs_dfao_init")[4],
                {3: self._shared["dist_a_write"]})
            g4_fwd_ab = self._bind_group(
                "dfao_build:g4fwd_ab", "arp_dfao_fwd_ab_g4",
                self._bind_layout("cs_dfao_sweep_fwd_ab")[4],
                {4: self._shared["dist_b_write"],
                 5: self._shared["dist_a_read"]})
            g4_fwd_ba = self._bind_group(
                "dfao_build:g4fwd_ba", "arp_dfao_fwd_ba_g4",
                self._bind_layout("cs_dfao_sweep_fwd_ba")[4],
                {3: self._shared["dist_a_write"],
                 6: self._shared["dist_b_read"]})
            g4_encode = self._bind_group(
                "dfao_build:g4enc", "arp_dfao_encode_g4",
                self._bind_layout("cs_dfao_encode")[4],
                {1: self._shared["field_write_view"],
                 6: self._shared["dist_b_read"]})
            # The chain, one pass, in the order the shader's header names: init,
            # seed, forward-forward-backward chamfer, encode. The seed's extent
            # is one workgroup per buffered row plus one for the box-only
            # records; every other dispatch covers the volume once. Each entry
            # binds only its own groups (the init declares no group 3 at all).
            # Armed only after the pass closes, and only with the volume this
            # frame reached. A raise inside leaves the next frame building
            # rather than trusting a volume it never wrote.
            blocks = (res + 3) // 4
            chain = (
                ("cs_dfao_init", None, g4_layer_a, (blocks, blocks, blocks)),
                ("cs_dfao_seed", g3_seed, g4_layer_a, None),
                ("cs_dfao_sweep_fwd_ab", g3_sweep, g4_fwd_ab,
                 (blocks, blocks, blocks)),
                ("cs_dfao_sweep_fwd_ba", g3_sweep, g4_fwd_ba,
                 (blocks, blocks, blocks)),
                ("cs_dfao_sweep_bwd_ab", g3_sweep, g4_fwd_ab,
                 (blocks, blocks, blocks)),
                ("cs_dfao_encode", g3_sweep, g4_encode,
                 (blocks, blocks, blocks)),
            )
            pass_ = encoder.begin_compute_pass(label="arp_dfao_build")
            try:
                for entry, g3_entry, g4_entry, extent in chain:
                    pass_.set_pipeline(self._pipeline(entry))
                    pass_.set_bind_group(0, g0_build)
                    if g3_entry is not None:
                        pass_.set_bind_group(3, g3_entry)
                    pass_.set_bind_group(4, g4_entry)
                    if extent is None:
                        # The seed entry reads its row count off the BUFFER
                        # (arrayLength), and _seed_buffer pads that buffer to at
                        # least one row even when no record carries triangles --
                        # so the box-only workgroup is row ``max(seed_rows, 1)``,
                        # one past whatever the buffer holds, and the extent has
                        # to name it: a scene of boxes only would never seed
                        # under a plain ``rows + 1``.
                        pass_.dispatch_workgroups(max(seed_rows, 1) + 1, 1, 1)
                    else:
                        pass_.dispatch_workgroups(*extent)
            finally:
                pass_.end()
            self._dfao_volume = volume
            self._dfao_inputs = inputs
            self._dfao_builds += 1
        sample_layouts = self._bind_layout("cs_dfao_sample")
        g0_sample = self._bind_group("dfao_sample:g0", "arp_dfao_sample_g0",
                                     sample_layouts[0],
                                     {0: g0[0], 1: g0[1], 5: scratch})
        g3_sample = self._bind_group("dfao_sample:g3", "arp_dfao_sample_g3",
                                     sample_layouts[3],
                                     {0: vis, 1: depth, 3: self._shared["boxes"],
                                      4: self._shared["field_view"],
                                      5: self._shared["sampler"],
                                      6: self._ensure_owners(owners),
                                      8: self._shared.get("cells_ctl"),
                                      9: self._shared.get("cells")})
        g4_sample = self._bind_group("dfao_sample:g4", "arp_dfao_sample_g4",
                                     sample_layouts[4],
                                     {2: self._targets["dfao"]["view"]})
        sample = self._pipeline("cs_dfao_sample")
        width, height = self._size
        self._compute_pass(encoder, "arp_dfao_sample", sample,
                           [(0, g0_sample), (3, g3_sample), (4, g4_sample)],
                           ((width + 7) // 8, (height + 7) // 8, 1))
        self._dfao_frames += 1
        return True

    def _field_res(self, ctx) -> int:
        """The volume edge this frame asked for, at the table's default when it did not.

        One reading with :meth:`_ensure_field`, which is the only writer of the texture
        the scratch uniform prices: the two must agree or ``cs_dfao_build`` sweeps a
        grid the volume does not have.
        """
        state = getattr(ctx, "state", None) or {}
        return max(int(_val(state, "dfao.resolution",
                            _DFAO_RESOLUTION_DEFAULT)), 4)

    def _box_count(self, ctx, boxes: List[tuple]) -> int:
        """Boxes actually uploaded, which is every box _box_records kept.

        Kept as a method because the scratch uniform is built from it. It can no
        longer hide a truncation: _box_records applies MAX_BOXES and reports the
        tail it dropped in the census, so the count here is the count that
        reached the table.
        """
        if len(boxes) > MAX_BOXES:
            raise RuntimeError("dfao box table exceeds MAX_BOXES")
        return len(boxes)

    def _note_contact_start(self, ctx) -> None:
        """Report the march start the shader took back from the caller.

        ``contact.min_distance`` is published over 0.0..0.2 and ``cs_contact`` clamps it
        to half of ``contact.length``, so most of the upper range is one identical frame
        and nothing on the reply says which half was honoured. That is the project rule:
        an ineffective switch explains why. The sentence comes from
        :func:`contact_start_distance`, which mirrors the entry's clamp in the same
        float32 the lane travels in, so the note and the pass cannot disagree about
        whether the value survived -- which is why neither number is written here.

        A frame note and not a session one, like the failure notes beside it: it names
        the value the caller has on the switch now, and it goes away the frame the value
        is honoured or the block is off.
        """
        state = getattr(ctx, "state", None) or {}
        asked = _val(state, "contact.min_distance", _CONTACT_MIN_DISTANCE_DEFAULT)
        reach = _val(state, "contact.length", _CONTACT_LENGTH_DEFAULT)
        cam = _as_f32_array(getattr(ctx, "camera", None), 96)
        answer = contact_start_distance(
            asked, reach, None if cam is None else float(cam[83]))
        if answer is None:
            return
        asked, start, _ceiling = answer
        if start >= asked:
            return                          # the value reached the march untouched
        line = single_line_ascii(
            "arp contact.min_distance %.4f clamped to %.4f: contact.length %.4f caps "
            "the march start at half the march distance"
            % (asked, start, _f32(reach)))
        if line and line not in self._notes:
            self._notes.append(line)

    def _note_ceiling(self, census: Dict[str, int]) -> None:
        """Once per session, name the rows the box table could not take.

        The ceiling is a quality bound and not only a memory one: a dropped box
        is an occluder the volume never sees and the self-check never walks, so
        an overflowing scene reads as flatter than it is. The line lives in its
        own list because encode() clears the per-frame notes and a truncation is
        not a per-frame surprise -- the same once-per-spelling discipline as
        ShadowStage._note_once, and it reaches the notes lane through notes().
        """
        dropped = int(census.get("dropped", 0))
        if dropped <= 0:
            return
        line = single_line_ascii(
            "arp dfao box table holds %d of %d distinct boxes: %d dropped, "
            "%d duplicate rows folded out of %d draw rows"
            % (MAX_BOXES, int(census.get("distinct", 0)), dropped,
               int(census.get("duplicates", 0)), int(census.get("rows", 0))))
        if line and line not in self._ceiling_notes:
            self._ceiling_notes.append(line)

    # -- reporting ---------------------------------------------------------------

    def notes(self) -> List[str]:
        return list(self._notes) + list(self._ceiling_notes)

    def stats(self) -> Dict[str, Any]:
        # The cull's liveness shape, scoped to the DFAO lane: asked and never
        # completed is a dead pass; asked-and-served, or never asked, is not. One
        # completed frame keeps the claim alive -- a later frame that costs a note
        # is the fault-tolerance contract, not a death -- and ``reset`` re-arms it.
        dfao_dead = self._dfao_asks > 0 and self._dfao_frames == 0
        out: Dict[str, Any] = {
            "timing": "cpu",
            "frames": self._frames,
            "active": not dfao_dead,
            # Refused ``arp_ao`` compiles since the stage was built. Cumulative, no
            # latch: the lane retries the compile every frame the switch asks for
            # it, so the count climbs with the retries until the source is fixed.
            "compile_refusals": int(self._compile_refusals),
            # The reset ledger, and the reason the last one was asked for. A stage that
            # served a camera-only frame with no reset has to be able to prove it.
            "resets": int(self._resets),
            "last_reset": str(self._last_reset),
            "dfao_rebuilds": self._dfao_rebuilds,
            # DFAO frames the lane encoded, of which how many refilled the volume and how
            # many were answered out of it. ``dfao_builds == dfao_frames`` is the shape
            # the stage shipped with; the gate's whole case is the gap between them.
            "dfao_frames": self._dfao_frames,
            "dfao_builds": self._dfao_builds,
            "dfao_build_skips": max(0, self._dfao_frames - self._dfao_builds),
            "dfao_asks": self._dfao_asks,
            # The narrowing the ownership grid actually bought on the live table:
            # cells per axis, the listing entries uploaded, and the walk length one
            # probe reads -- entries over cells, against the box count it would
            # otherwise walk. A ``dfao_cell_grid`` of 1 says the grid degenerated
            # and the lane pays for the whole table again.
            "dfao_cell_grid": int(self._cell_grid),
            "dfao_cell_entries": int(self._cell_entries),
            "dfao_cell_walk": (round(self._cell_entries
                               / float(max(self._cell_grid, 1) ** 3), 2)
                               if self._cell_grid else
                               float(self._census.get("kept", 0))),
            "dfao_boxes": int(self._census.get("kept", 0)),
            "lane_mask": self.lane_mask,
            "box_limit": MAX_BOXES,
            # The bind-group cache ledger. ``bind_group_builds`` is what this stage used to
            # pay every frame; a still frame reads builds == the frame that armed the cache
            # and hits growing from there. ``live`` is the table size, i.e. how many distinct
            # identity sets the stage has seen without a reset since.
            "bind_group_builds": int(self._group_builds),
            "bind_group_hits": int(self._group_hits),
            "bind_group_cached": len(self._groups),
        }
        for key in ("rows", "boxed", "duplicates", "distinct", "kept", "dropped"):
            out["boxes_" + key] = int(self._census.get(key, 0))
        for key in ("gtao", "contact", "dfao"):
            out[key + "_ms"] = round(self._timings.get(key, 0.0), 3)
        if dfao_dead:
            out["error"] = self._dfao_fault or (
                "the dfao lane was asked %d times and never encoded a frame"
                % self._dfao_asks)
        return out

    def reset(self, reason: str) -> None:
        """Forget reusable state; the DFAO field rebuilds on the next frame.

        The picture never changes (the rebuilt field is a rebuild of the same
        data), only ``dfao_builds``/``dfao_build_skips`` in ``stats()`` moves.

        ``reason`` reaches ``stats()["last_reset"]`` rather than a note: the audit this
        stage got for the history/cache split was "what survives a frame that only moved the
        camera", and the honest answer is that this stage is never asked on such a frame at
        all -- so it has to be able to say what it *was* asked, and when. Nothing here acts
        on the name, which is the correct outcome: every product this stage keeps is keyed on
        content, so there is no reason that should make it drop more than another.

        What ``reset`` deliberately does not drop is ``_targets`` and ``_size``, and that is
        the part of the audit worth writing down. Those three textures are the AO lanes'
        *outputs*: whichever of ``cs_gtao``, ``cs_contact`` and ``cs_dfao_sample`` a lane
        runs through overwrites the texture in full on the
        frame that runs it, no lane is ever sampled before the pass that writes it
        has encoded, and their only staleness axis is the extent, which ``ensure`` rechecks
        against ``_frame_size`` and answers with :meth:`_drop_size_resources`. So keeping
        them across a reset -- and across a camera-only frame, which is no longer a reset --
        cannot serve a stale texel. The claim that *does* have to die on a reset is the
        field's, and it does: :meth:`_forget_build` retires the rebuild key together with the
        volume and the input tuple the build gate names, because that gate is a claim about
        one texture and can only outlive it as long as it does.

        The box ceiling note is re-armed here and not in encode(): a reset is
        the point where the draw set can have changed enough that the next
        frame's truncation is a different fact worth saying again.

        The bind-group table goes with it, and that is the narrower claim it has to carry:
        a reset is only ever sent for a reason ``RESET_ACTIONS`` marks cache-dropping, and
        each of those names something a group can point at -- an extent (every pool view
        and every lane target), or a content/parameter change (the box table, the field,
        the ownership rows). A camera-only frame sends no reset, which is the other half of
        the rule: those groups name stage-owned uniform buffers and pool views a camera write
        cannot replace, so they survive an orbit unchanged.
        """
        self._forget_build()
        self._groups.clear()
        self._failed_once = set()
        self._ceiling_notes = []
        self._census = {}
        # The liveness claim re-arms with everything else: a reset is a deliberate
        # teardown, not a fault the claim should remember.
        self._dfao_asks = 0
        self._dfao_fault = ""
        # The box table, its digest and the owner rows are keyed on the draw set and the
        # content revision, and reset is sent for a reason one of those moves: drop them
        # with the rest rather than letting a stale table survive to the next frame.
        self._box_cache = None
        self._sig_cache = None
        self._owners_memo = None
        self._resets += 1
        self._last_reset = single_line_ascii(reason) or "reset"

    def dispose(self) -> None:
        self._drop_size_resources()
        for key in list(self._shared):
            obj = self._shared[key]
            try:
                if hasattr(obj, "destroy"):
                    obj.destroy()
            except Exception:  # noqa: BLE001
                pass
        self._shared.clear()
        self._notes = []
        self._ceiling_notes = []
        self._census = {}
        self._box_cache = None
        self._sig_cache = None
        self._owners_memo = None


def scratch_bytes(count: int, res: int, rows: int) -> bytes:
    """vec4<u32> scratch for the two DFAO entries: (box count, volume edge, rows, 0).

    ``rows`` is the length of the ownership table, which is one entry per draw
    record and not one per box: duplicates fold into a shared slot and unboxed
    records keep a row. ``cs_dfao_sample`` bounds its draw-id lookup with it so an
    id past the table (the analytic ground, whose visibility id no draw can
    produce) reads as ``NO_BOX`` instead of running off the buffer.
    """
    return np.array([count, res, rows, 0], dtype=np.uint32).tobytes()
