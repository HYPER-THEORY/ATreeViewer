"""Voxel representation to triangle boxes expansion.

This module is the deliberate abstraction boundary between "voxels" and the
rasterizer. Today a voxel representation becomes a normal indexed triangle mesh: one
axis aligned box per *unit*, drawn through the standard pipeline. ``hardware`` and
``compute`` are the two rasterizers -- the CPU box expansion here and the screen
cell software rasterizer in ``render/voxel_compute.py`` -- and a *unit* is the other
axis of that choice, ``voxel`` or ``voxel_brick`` (``render/channels.py``
:data:`~atreeviewer.render.channels.VOXEL_GRANULARITY_NAMES`, and the HUD's
granularity row):

    voxel_boxes(geo, unit) -> (positions, indices)
    voxel_units(geo, unit) -> (centers, extents)

``positions`` is ``(8 * num_units, 3)`` float32 and ``indices`` is
``(36 * num_units,)`` uint32 with ``uint32`` indices, exactly like the mesh path.
``voxel_units`` answers the same geometry as one center plus one half extent per
axis, which is what the compute path uploads. A box is a box in either unit, so the
counts, the vertex order and every consumer of them stay the shape the mesh path
expects; only what one box stands for changes. ``VOXEL_BOX_MODE`` is the single
switch for a different producer.

A voxel unit is one occupied cell: ``atreeviewer.core.decode`` computes its center as
``(brick_position + voxel_xyz + 0.5) * representation.lod_error``, the rule of
``AssemblyTreeResources.h:75-77``, and hands the result to ``Geometry.positions``, so this
module inflates centers into boxes of side ``Geometry.voxel_size`` and never touches bricks.

A brick unit is one ``PackedBrick`` at the range the file gives it:
``origin .. origin + block_max`` per axis, from ``Geometry.brick_origin`` and
``Geometry.brick_extent``. The box is therefore not cubic -- a brick holding a
2x2x1 slab of cells draws that slab's box -- and it is drawn at the stored range
without being shrunk to the cells, so a cell the brick does not occupy inside that
range stays inside the picture the user asked for. On the shipped assets the stored
origin is already the lowest occupied cell (ruling 10.67 measured no leading gap), so
what a brick adds over its cells is the interior emptiness, not a border. The two
arrays come out of ``decode.brick_fields``, the same call that made ``positions``,
so nothing here re-derives a lattice from float centers.

Everything here is batched numpy. Per voxel loops exist only in the test helper
that builds the expected values.
"""

from __future__ import annotations

from typing import Any, Tuple

import numpy as np

#: ``"expand"`` builds one CPU expanded box per voxel (the only implemented
#: path). ``"gpu_instanced"`` and ``"software_raster"`` are reserved for a
#: Nanite style voxel rasterizer; ``make_box_mesh`` raises for them so an
#: unfinished path can never silently render wrong pixels.
VOXEL_BOX_MODE = "expand"

#: Corner offsets of a unit cube, in vertex order 0..7.
_CORNER_SIGNS = np.array(
    [
        [-1.0, -1.0, -1.0],
        [1.0, -1.0, -1.0],
        [1.0, 1.0, -1.0],
        [-1.0, 1.0, -1.0],
        [-1.0, -1.0, 1.0],
        [1.0, -1.0, 1.0],
        [1.0, 1.0, 1.0],
        [-1.0, 1.0, 1.0],
    ],
    dtype=np.float32,
) * 0.5

#: 12 triangles, wound counter clockwise when seen from outside, so the default
#: ``front_face="ccw"`` cull setup shows the box faces correctly.
_BOX_TRIANGLES = np.array(
    [
        1, 2, 6,
        1, 6, 5,
        0, 4, 7,
        0, 7, 3,
        3, 7, 6,
        3, 6, 2,
        0, 1, 5,
        0, 5, 4,
        4, 5, 6,
        4, 6, 7,
        0, 3, 2,
        0, 2, 1,
    ],
    dtype=np.uint32,
).reshape(12, 3)

VERTS_PER_VOXEL = 8
TRIS_PER_VOXEL = 12
INDICES_PER_VOXEL = _BOX_TRIANGLES.shape[0] * 3

#: The two units one drawn box can stand for, mirrored by
#: :data:`atreeviewer.render.channels.VOXEL_GRANULARITY_NAMES`. ``INDICES_PER_VOXEL``
#: keeps its name and its 36 because a box is a box: in brick mode one element is one
#: brick box, so ``element_ranges`` and ``voxel_compute.job_for`` divide by the same
#: number and read the same per brick ``element_material`` column.
UNIT_VOXEL = "voxel"
UNIT_BRICK = "voxel_brick"
VOXEL_UNITS = (UNIT_VOXEL, UNIT_BRICK)


def normalize_unit(unit) -> str:
    """Return a supported unit name, or raise with the list of them.

    An unknown unit is a bug in a caller, never a default: drawing voxels when the
    user asked for bricks would put a picture on the screen that no control says is
    there, which is the failure contract 9.2 and 10.2 both wrote the refusal rule for.
    """
    name = str(unit or UNIT_VOXEL).strip().lower()
    if name not in VOXEL_UNITS:
        raise ValueError(
            "unknown voxel unit %r, expected one of: %s"
            % (unit, ", ".join(VOXEL_UNITS))
        )
    return name


def unit_count(geo: Any, unit: str = UNIT_VOXEL) -> int:
    """How many boxes ``geo`` becomes at ``unit``: occupied cells, or bricks."""
    if normalize_unit(unit) == UNIT_BRICK:
        return _brick_rows(geo)[0].shape[0]
    positions = np.asarray(getattr(geo, "positions", np.zeros((0, 3), np.float32)))
    return int(positions.reshape(-1, 3).shape[0])


def _brick_rows(geo: Any):
    """``(origin, extent, pitch)`` for a voxel representation, as float32 friendly arrays.

    ``origin`` and ``extent`` are rows of ``Geometry.brick_origin`` and
    ``Geometry.brick_extent``, in voxel index units. A representation that carries voxels but
    no brick rows is a shape this layer may not guess through: inventing an extent of
    ``4x4x4`` would draw bricks the asset never stored, and collapsing to cells would
    answer a brick ask with the other picture, so it raises and the caller reports why.
    """
    size = float(_pitch(geo))
    origin = getattr(geo, "brick_origin", None)
    extent = getattr(geo, "brick_extent", None)
    if origin is None or extent is None:
        raise ValueError(
            "representation %s carries no brick_origin/brick_extent, so it cannot be drawn "
            "as bricks (core.model.Geometry documents both for voxel representations)"
            % getattr(geo, "representation_index", -1)
        )
    origin = np.asarray(origin, np.float32).reshape(-1, 3)
    extent = np.asarray(extent, np.float32).reshape(-1, 3)
    if origin.shape[0] == 0 and extent.shape[0] == 0:
        positions = np.asarray(getattr(geo, "positions", np.zeros((0, 3), np.float32)))
        cells = int(positions.reshape(-1, 3).shape[0])
        if cells:
            raise ValueError(
                "representation %s carries %d voxels but no brick rows, so it cannot be drawn "
                "as bricks (core.model.Geometry documents both for voxel representations)"
                % (getattr(geo, "representation_index", -1), cells)
            )
    if origin.shape != extent.shape:
        raise ValueError(
            "representation %s has %d brick origins for %d brick extents"
            % (getattr(geo, "representation_index", -1), int(origin.shape[0]), int(extent.shape[0]))
        )
    if origin.shape[0] and float(extent.min()) <= 0.0:
        raise ValueError(
            "representation %s stores a brick with an empty extent, so its box has no area"
            % getattr(geo, "representation_index", -1)
        )
    return origin, extent, size


def voxel_units(geo: Any, unit: str = UNIT_VOXEL):
    """Return ``(centers, extents)``: ``(U, 3)`` float32 boxes for ``U`` units.

    ``extents`` are half extents along the representation's own axes, which is the form both
    backends want -- the hardware path offsets corners by them, the compute path ships
    them in a record lane -- and the form a brick's stored range has, since
    ``block_max`` is per axis. For ``voxel`` the three components of one row are equal,
    and they equal ``Geometry.voxel_size * 0.5``, which is the box every baseline holds.
    """
    if normalize_unit(unit) == UNIT_BRICK:
        origin, extent, pitch = _brick_rows(geo)
        if origin.shape[0] == 0:
            return (
                np.zeros((0, 3), np.float32),
                np.zeros((0, 3), np.float32),
            )
        half = extent * np.float32(pitch * 0.5)
        centers = (origin + extent * np.float32(0.5)) * np.float32(pitch)
        return (
            np.ascontiguousarray(centers, dtype=np.float32),
            np.ascontiguousarray(half, dtype=np.float32),
        )
    positions, size = _center_size(geo)
    if positions.shape[0] == 0:
        return np.zeros((0, 3), np.float32), np.zeros((0, 3), np.float32)
    extents = np.full_like(positions, np.float32(size * 0.5))
    return positions, extents


def box_template() -> Tuple[np.ndarray, np.ndarray]:
    """Return the shared unit cube (positions, indices) used by the expansion.

    ``voxel_boxes`` reads the module privates directly, so this is the read only
    door for the template that docs/CONTRACT.md keeps by name: an outside caller
    can compare against the cube without importing ``_CORNER_SIGNS``.
    """
    return _CORNER_SIGNS.copy(), _BOX_TRIANGLES.reshape(-1).copy()


def _pitch(geo: Any) -> float:
    """The edge length of one occupied cell, shared by both units.

    ``_center_size`` answers it beside the centers; this is the same rule for a caller
    that only needs the pitch, so the two units cannot disagree about how wide a voxel
    is. The derivation order -- ``voxel_size``, then ``lod_error``, then a bounds span
    divided by 64 -- is the one 10.54 documents for the shipped assets.
    """
    return _center_size(geo)[1]


def _center_size(geo: Any) -> Tuple[np.ndarray, float]:
    positions = np.asarray(getattr(geo, "positions", np.zeros((0, 3), np.float32)))
    if positions.size == 0:
        return np.zeros((0, 3), np.float32), 0.0
    positions = positions.reshape(-1, 3).astype(np.float32, copy=False)
    size = float(getattr(geo, "voxel_size", 0.0) or 0.0)
    if size <= 0.0:
        size = float(getattr(geo, "lod_error", 0.0) or 0.0)
    if size <= 0.0:
        # A voxel representation without a positive edge length has no box to draw: its
        # centers were already multiplied by that length, so every voxel sits on the
        # same point. ``core.resource`` refuses such a representation, and inventing a size
        # here would turn a data error into a visible blob of the wrong volume, which
        # is what ``shaders/voxel.wgsl`` says this path must not do.
        size = 0.0
    return positions, size


def voxel_boxes(geo: Any, unit: str = UNIT_VOXEL) -> Tuple[np.ndarray, np.ndarray]:
    """Expand every unit of ``geo`` into a 12 triangle box.

    Returns ``(positions, indices)``: ``positions`` is ``(U*8, 3)`` float32 in the
    geometry's own space and ``indices`` is ``(U*36,)`` uint32 referencing
    ``positions``. ``U`` is the occupied voxel count for ``voxel`` and the brick count
    for ``voxel_brick``.

    The output is vertex order stable: unit ``i`` owns vertices ``i*8 .. i*8+7`` and
    triangles ``i*12 .. i*12+11``. ``geometry`` relies on that to repeat per unit
    attributes with ``np.repeat(..., 8, axis=0)``.
    """
    centers, extents = voxel_units(geo, unit)
    n = int(centers.shape[0])
    if n == 0:
        return (
            np.zeros((0, 3), np.float32),
            np.zeros((0,), np.uint32),
        )
    if VOXEL_BOX_MODE != "expand":
        raise NotImplementedError(
            "VOXEL_BOX_MODE=%r is not implemented; use 'expand'" % VOXEL_BOX_MODE
        )
    if n > (1 << 29):  # 8 * n must stay inside uint32
        raise MemoryError(
            "voxel representation with %d %s boxes exceeds uint32 index range"
            % (n, normalize_unit(unit))
        )

    # ``_CORNER_SIGNS`` is +-0.5 of a unit cube, so scaling it by the full extent is
    # the corner offset. For a voxel the three axes carry the same number and this
    # product is the one the box mesh has always produced.
    full = extents * np.float32(2.0)
    out_positions = (
        centers[:, None, :] + _CORNER_SIGNS[None, :, :] * full[:, None, :]
    ).reshape(-1, 3)
    out_positions = np.ascontiguousarray(out_positions, dtype=np.float32)

    base = np.arange(n, dtype=np.uint32) * np.uint32(VERTS_PER_VOXEL)
    out_indices = (base[:, None, None] + _BOX_TRIANGLES[None, :, :]).reshape(-1)
    return out_positions, np.ascontiguousarray(out_indices, dtype=np.uint32)


def voxel_aabb(geo: Any, unit: str = UNIT_VOXEL) -> Tuple[np.ndarray, np.ndarray]:
    """Return ``(min, max)`` float32 corners of the expanded boxes.

    A brick box reaches further than the cells inside it, so the two units answer
    different boxes for the same representation and the caller picks the one it drew.

    Culling does not use this: ``renderer.voxel_cull_bounds`` inflates
    ``Geometry.bounds`` by the half voxel in local space, which keeps the representation
    transform out of the question. This is the whole representation's hull in the space
    ``Geometry.positions`` is already in, for a caller that needs the expanded box
    rather than the center point cloud.
    """
    centers, extents = voxel_units(geo, unit)
    if centers.shape[0] == 0:
        return (
            np.zeros((3,), np.float32),
            np.zeros((3,), np.float32),
        )
    lo = (centers - extents).min(axis=0).astype(np.float32)
    hi = (centers + extents).max(axis=0).astype(np.float32)
    return lo, hi


def brick_runs(geo: Any) -> Tuple[np.ndarray, np.ndarray]:
    """Return ``(starts, counts)``: the row each brick's voxels begin on, and how many.

    ``core.model.Geometry`` guarantees the two orders agree -- ``positions`` runs in
    stored brick order and ``brick_counts`` is one occupancy count per brick -- so a
    grouped reduction over ``starts`` is the whole mapping. ``AssemblyTreeResources.h:131``
    is what that follows: the stored vertex offset is the index of the brick's first voxel
    within the representation's own voxel range and the voxels follow in mask order, so the
    rows are contiguous and no per brick padding exists. Returns two empty int64 rows when
    the representation carries no brick counts.
    """
    counts = getattr(geo, "brick_counts", None)
    if counts is None:
        return np.zeros((0,), np.int64), np.zeros((0,), np.int64)
    counts = np.asarray(counts, np.int64).reshape(-1)
    if counts.size == 0:
        return np.zeros((0,), np.int64), counts
    starts = np.concatenate(([0], np.cumsum(counts)[:-1])).astype(np.int64)
    return starts, counts


def reduce_to_bricks(geo: Any, values: Any, direction: bool = False) -> np.ndarray:
    """Average a per voxel ``values`` column down to one row per brick.

    A brick box is one draw element, so it can only carry one normal, one colour and
    one uv pair; the honest reading of the cells inside it is their mean. With
    ``direction`` the rows are treated as axes rather than vectors: 10.54 records that
    a voxel's stored axis carries no sign, so a cell pointing along ``-A`` and one
    pointing along ``A`` describe the same axis, and averaging them naively would
    cancel a real direction into nothing. Each row is therefore folded onto the
    hemisphere of its brick's first row before the mean, then renormalised; a brick
    whose folded sum has no length keeps its first row, which is a direction the asset
    actually stored.

    The mean of the colour's A lane is the mean of the stored anisotropy bytes, not a
    blend of opacities -- 10.56 keeps that lane a statement about the distribution, and
    a brick lit by ``ndf_visible_normal`` reads the same rule as a cell does.
    """
    array = np.asarray(values, np.float32)
    if array.size == 0:
        return np.zeros((0, int(array.shape[1]) if array.ndim > 1 else 1), np.float32)
    rows = array.reshape(array.shape[0], -1)
    starts, counts = brick_runs(geo)
    if starts.size == 0:
        raise ValueError(
            "representation %s has %d voxel rows but no brick_counts to group them by"
            % (getattr(geo, "representation_index", -1), int(rows.shape[0]))
        )
    if int(counts.sum()) != int(rows.shape[0]):
        raise ValueError(
            "representation %s brick_counts sum to %d for %d voxel rows"
            % (getattr(geo, "representation_index", -1), int(counts.sum()), int(rows.shape[0]))
        )
    if int(counts.min(initial=1)) <= 0:
        # A brick's vertex offset is the index of its first voxel inside the
        # representation's own voxel range (AssemblyTreeResources.h:131), so an empty mask
        # would leave that range empty and break the offsets tiling ``numVoxels``. A row of
        # zeros here means the arrays disagree, and grouping by it would put a box on the
        # screen whose attributes belong to no cell at all.
        raise ValueError(
            "representation %s stores a brick with no occupied voxel, so its averaged "
            "attributes would describe an empty range" % getattr(geo, "representation_index", -1)
        )
    safe = counts.astype(np.float32)[:, None]
    if not direction:
        total = np.add.reduceat(rows, starts, axis=0)
        return (total / safe).astype(np.float32)
    # Fold each row onto its brick's first row, then mean, then normalise. A row of
    # zero length has no hemisphere to fold onto and stays what it is. ``starts`` is
    # in bounds because every count is at least one, so the first row of brick ``b`` is
    # row ``starts[b]``; the lead has to be spread back over the voxel rows before the
    # dot product, or a brick of three cells cannot be compared with a vector of two.
    lead = rows[starts]
    lead_norm = np.linalg.norm(lead, axis=1, keepdims=True)
    unit_lead = lead / np.where(lead_norm > 0.0, lead_norm, np.float32(1.0))
    dots = np.add.reduce(rows * np.repeat(unit_lead, counts, axis=0), axis=1)
    folded = np.where(dots[:, None] < 0.0, -rows, rows)
    total = np.add.reduceat(folded, starts, axis=0)
    mean = total / safe
    length = np.linalg.norm(mean, axis=1, keepdims=True)
    kept = mean / np.where(length > 0.0, length, np.float32(1.0))
    # A brick whose folded axes cancel -- a cross of them, say -- has no mean
    # direction, so it keeps the first cell's axis, which is one the asset stored.
    empty = np.repeat(length <= 0.0, folded.shape[1], axis=1)
    return np.where(empty, lead, kept).astype(np.float32)


def make_box_mesh(geo: Any, mode: str = None, unit: str = UNIT_VOXEL
                  ) -> Tuple[np.ndarray, np.ndarray]:
    """Explicit mode entry point, named by docs/CONTRACT.md alongside the switch.

    ``mode`` defaults to ``VOXEL_BOX_MODE``. Only ``"expand"`` produces output
    today; every other value raises ``NotImplementedError`` with the list of
    supported values, because silently falling back would make a half written
    GPU path look like a working one. Nothing in the package calls it: the
    renderer goes through ``voxel_boxes``, so this is the door a caller that
    picks the mode itself uses.
    """
    mode = mode or VOXEL_BOX_MODE
    if mode != "expand":
        raise NotImplementedError(
            "voxel mode %r is not implemented, supported: 'expand'" % (mode,)
        )
    return voxel_boxes(geo, unit)
