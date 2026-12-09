"""Voxel cluster to triangle boxes expansion.

This module is the deliberate abstraction boundary between "voxels" and the
rasterizer. Today a voxel cluster becomes a normal indexed triangle mesh: one
axis aligned box per occupied voxel, drawn through the standard pipeline. That is
the ``hardware`` voxel backend of ``set_voxel_backend`` (``compute`` is the screen
cell rasterizer in ``render/voxel_compute.py``; both draw boxes, the two names say
which rasterizer does the coverage). It is also a stand-in for a Nanite style
software rasterizer, so the *interface* is what matters:

    voxel_boxes(geo) -> (positions, indices)

``positions`` is ``(8 * num_voxels, 3)`` float32 and ``indices`` is
``(36 * num_voxels,)`` uint32 with ``uint32`` indices, exactly like the mesh
path. A future GPU rasterizer only has to produce the same two arrays (or a
``RenderItem`` that resolves to an indirect draw) and nothing above this file
changes. ``VOXEL_BOX_MODE`` is the single switch for that.

Everything here is batched numpy. Per voxel loops exist only in the test helper
that builds the expected values.

Voxel centers
-------------
``atreeviewer.core.decode`` computes each occupied voxel's center as
``(brick_position + voxel_xyz + 0.5) * cluster.lod_error`` and hands the result
to ``Geometry.positions``. This module therefore never touches bricks; it only
inflates centers into boxes of side ``Geometry.voxel_size``.
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

import numpy as np

#: ``"expand"`` builds one CPU expanded box per voxel (the only implemented
#: path). ``"gpu_instanced"`` and ``"software_raster"`` are reserved for a
#: Nanite style voxel rasterizer; ``make_box_mesh`` raises for them so an
#: unfinished path can never silently render wrong pixels.
VOXEL_BOX_MODE = "expand"

#: ``"attribute"`` shows the decoded per voxel normal (correct for the
#: ``vertex_normal`` channel). ``"face"`` replaces it with the box face normal,
#: which reads better but hides decode errors. Tests and the default use
#: ``"attribute"``.
VOXEL_NORMAL_MODE = "attribute"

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


def box_template() -> Tuple[np.ndarray, np.ndarray]:
    """Return the shared unit cube (positions, indices) used by the expansion."""
    return _CORNER_SIGNS.copy(), _BOX_TRIANGLES.reshape(-1).copy()


def _center_size(geo: Any) -> Tuple[np.ndarray, float]:
    positions = np.asarray(getattr(geo, "positions", np.zeros((0, 3), np.float32)))
    if positions.size == 0:
        return np.zeros((0, 3), np.float32), 0.0
    positions = positions.reshape(-1, 3).astype(np.float32, copy=False)
    size = float(getattr(geo, "voxel_size", 0.0) or 0.0)
    if size <= 0.0:
        size = float(getattr(geo, "lod_error", 0.0) or 0.0)
    if size <= 0.0:
        # Defensive: a voxel cluster with no lod_error would collapse to zero
        # area and render nothing. Derive a size from the bounds instead.
        bounds = np.asarray(getattr(geo, "bounds", np.zeros((2, 3), np.float32)))
        span = float(np.max(np.abs(bounds[1] - bounds[0]))) if bounds.size == 6 else 0.0
        size = span / 64.0 if span > 0.0 else 1.0
    return positions, size


def voxel_boxes(geo: Any) -> Tuple[np.ndarray, np.ndarray]:
    """Expand every occupied voxel of ``geo`` into a 12 triangle box.

    Returns ``(positions, indices)``: ``positions`` is ``(N*8, 3)`` float32 in
    the geometry's own space and ``indices`` is ``(N*36,)`` uint32 referencing
    ``positions``. ``N`` is ``len(geo.positions)``.

    The output is vertex order stable: voxel ``i`` owns vertices ``i*8 ..
    i*8+7`` and triangles ``i*12 .. i*12+11``. ``geometry`` relies on that to
    repeat per voxel attributes with ``np.repeat(..., 8, axis=0)``.
    """
    positions, size = _center_size(geo)
    n = int(positions.shape[0])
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
            "voxel cluster with %d voxels exceeds uint32 index range" % n
        )

    corners = _CORNER_SIGNS * np.float32(size)
    # (N,1,3) + (8,3) -> (N,8,3) -> (N*8,3)
    out_positions = (positions[:, None, :] + corners[None, :, :]).reshape(-1, 3)
    out_positions = np.ascontiguousarray(out_positions, dtype=np.float32)

    base = np.arange(n, dtype=np.uint32) * np.uint32(VERTS_PER_VOXEL)
    out_indices = (base[:, None, None] + _BOX_TRIANGLES[None, :, :]).reshape(-1)
    return out_positions, np.ascontiguousarray(out_indices, dtype=np.uint32)


def voxel_face_ids() -> np.ndarray:
    """Return a ``(36,)`` uint8 array mapping each box index to its face 0..5.

    Used by ``geometry`` when ``VOXEL_NORMAL_MODE == "face"``.
    """
    face_of_tri = np.repeat(np.arange(6, dtype=np.uint8), 6)
    return np.broadcast_to(face_of_tri, (INDICES_PER_VOXEL,)).copy()


def voxel_aabb(geo: Any) -> Tuple[np.ndarray, np.ndarray]:
    """Return ``(min, max)`` float32 corners of the expanded boxes.

    Handy for camera fitting and for the future per cluster LOD/culling hook.
    """
    positions, size = _center_size(geo)
    if positions.shape[0] == 0:
        return (
            np.zeros((3,), np.float32),
            np.zeros((3,), np.float32),
        )
    half = np.float32(size * 0.5)
    lo = (positions.min(axis=0) - half).astype(np.float32)
    hi = (positions.max(axis=0) + half).astype(np.float32)
    return lo, hi


#: Anisotropy at or above which the container's axis lies in the surface instead of
#: across it. Mirrors ``NDF_ISOTROPIC`` in ``shaders/common.wgsl``: below it the
#: stored axis is the normal and nothing here is needed.
NDF_ISOTROPIC = 0.21
#: The fourth component of the plane lane, read by ``voxel_surface_normal``'s caller as a
#: statement about the direction's *side*. The three steps are empty, a side the lattice chose
#: and a side the source mesh chose: a direction the mesh handed over carries the surface's own
#: side, and one the lattice fitted or the box frame supplied carries an eigenvector's, which
#: means nothing until something settles it. Only the eye has ever settled it here, and that is
#: what moves when the eye moves. The shader's two tests sit at 0.25 and 0.75 rather than on
#: these values, because the lane is an interpolated varying there; see the note above
#: ``voxel_surface_normal`` in ``shaders/common.wgsl``.
TRUST_MESH = 1.0
TRUST_LATTICE = 0.5
#: Anything at or above this reads as "the lane holds a direction", which is the floor
#: ``voxel_surface_normal`` uses. Compare against this rather than against a trust step: the
#: steps are what the packer writes, and the floor is where the shader draws the line, so a
#: test written against a step is a test of a boundary the interpolated lane can cross.
PLANE_PRESENT = 0.25
#: Radius of the neighbourhood used for the fit, in voxel sides, and the width of the
#: Gaussian that weights it. Both measured; see ``docs/CONTRACT.md`` 10.58.
PLANE_RADIUS = 3.0
PLANE_SIGMA = 1.5
#: Weighted neighbour count below which a fit is not trusted. A voxel with almost no
#: lattice around it has no surface to read, and inventing one would be the same
#: mistake as reading the answer off the camera.
PLANE_SUPPORT = 4.0
#: Largest ratio of least to most in-plane variance that still counts as a sheet. A
#: neighbourhood as spread one way within its plane as the other has no least variance
#: direction, so the fit is refused and the stored axis stands. A ratio rather than a
#: variance, because the scale differs by five orders of magnitude between a branch and
#: a leaf and the decision must not. Measured in ``docs/CONTRACT.md`` 10.58.
PLANE_FLAT = 0.3
#: The lane's neighbour average: the window in voxel sides, the width of its Gaussian, the least
#: agreement two directions can have and still be called one sheet, the least weighted neighbour
#: mass worth averaging, and how many times. ``acos(0.75)`` is 41 degrees, wider than the angle two
#: of a leaf's own triangles differ by and narrower than the crease between two sheets of it.
#: Measured on the shipped asset, over the thin voxels and the lattice cell beside them
#: (``docs/CONTRACT.md`` 10.61): the angle between touching voxels is 34.0 degrees unaveraged,
#: 23.1 after one sweep at this window, 16.6 after two, and 13.3 after three -- against the mesh
#: draw's own 14.7 -- while the distance from the triangle the lane was sampled from goes 0.0, 7.2,
#: 5.5, 8.9. Two sweeps is where those curves cross: a third smooths past the mesh and starts
#: costing surface. Widen the window to 2.5 sides and the same trade goes 12.3 against 8.7, which is
#: blur, and narrow it to 1.0 and 34.0 only falls to 26.4 because six neighbours is not a surface.
PLANE_SHARE_RADIUS = 1.5
PLANE_SHARE_SIGMA = 0.9
PLANE_SHARE_ALIGN = 0.75
PLANE_SHARE_SUPPORT = 0.35
PLANE_SHARE_PASSES = 2

#: How many voxels away a triangle centre may sit and still describe this voxel's surface,
#: measured against the containment oracle on the shipped asset. Reaching further answers more
#: voxels (0.880 of them at 1.5, 0.897 at 2.5) but buys the wrong sheet: the thin voxels go
#: from 10.8 degrees median to 14.9, because past a cell and a half the search starts answering
#: for the leaf behind rather than the leaf this voxel is on.
MESH_REACH = 1.5

#: How lopsided a voxel's mesh neighbourhood has to be before the face that wins settles its side.
#: ``mesh_surfaces`` returns the imbalance between the area of the candidates on either side of the
#: sheet it chose, so 1.0 is a neighbourhood that holds one face only, 0.5 three quarters of it on
#: one face, and 0.0 the two faces of a leaf in equal measure -- which the shipped asset is a great
#: deal of, since 0.43 of its triangles sit within one voxel side of an antipodal one. Below this the
#: side is nobody's and the plane lane says so, which sends the voxel through the same eye turning a
#: mesh draw's depth test performs. Measured on the shipped node's three finest clusters: the share
#: of thin voxels holding the top step goes from 0.91, 0.98 and 1.00 at a gate of 0.0 to 0.57, 0.37
#: and 0.18 here, and on the rendered picture that takes the pixels in the opposite hemisphere from
#: the mesh's own drawing from 0.139 to 0.115 and the single rotation that would align the whole
#: field from 1.4 degrees to 1.0. A steeper gate is not better: 0.9 leaves more pixels opposed
#: (0.122) on a fifth fewer settled voxels. Settling nothing at all, which is the other end of the
#: same dial, is what turning every voxel toward the eye buys -- neighbours agree with neighbours
#: (0.144 opposed against the mesh's 0.123) while the field is wrong by 8 to 83 degrees depending on
#: where the camera is. ``docs/CONTRACT.md`` 10.61.
MESH_SIDE_SETTLED = 0.5

#: How many (voxel, triangle) pairs one probe cell is allowed to produce before it is sampled
#: instead of enumerated. A coarse ladder's cell holds hundreds of triangles and every voxel
#: reads twenty seven cells, so the honest gather is bounded only by the mesh; the cap keeps
#: one cluster's transfer to tens of megabytes of index arrays. A stride through runs that are
#: contiguous is still a mean of them, and the alternative is a gigabyte for a level nobody
#: is looking at closely.
MESH_CANDIDATES = 400000

_BALLS: dict = {}


def _ball(radius: float) -> np.ndarray:
    """Integer cell offsets within ``radius`` of a lattice point, cached."""
    hit = _BALLS.get(radius)
    if hit is None:
        r = int(np.ceil(radius))
        g = np.arange(-r, r + 1, dtype=np.int64)
        d = np.stack(np.meshgrid(g, g, g, indexing="ij"), axis=-1).reshape(-1, 3)
        hit = d[np.einsum("ij,ij->i", d, d) <= radius * radius + 1.0e-6]
        _BALLS[radius] = hit
    return hit


def plane_diagnostics(geo: Any) -> Dict[str, np.ndarray]:
    """The fit's own evidence, per voxel: which gate refused and how far from passing.

    ``defined`` is what ``surface_planes`` returned, ``support`` the weighted neighbour
    count in voxels, ``ratio`` the least in plane variance over the most, and ``sheet`` and
    ``certain`` the two gates that read it. A product path never needs this: a voxel with no
    direction falls back to its stored axis whichever reason emptied the lane. It exists
    because the only way to tell "this neighbourhood is a blob" from "the window is too
    small to see the sheet it is part of" is to read which gate refused, and a rule that
    lost its coverage on an asset would show up here long before it showed up on screen.
    """
    report: Dict[str, np.ndarray] = {}
    surface_planes(geo, report)
    return report


def _lattice(geo: Any, centers: np.ndarray, side: float) -> Optional[Tuple[np.ndarray, ...]]:
    """The occupied lattice, as a dense cell key and the sort that makes it searchable."""
    lo = centers.min(axis=0)
    cell = np.rint((centers - lo) / max(side, 1.0e-9)).astype(np.int64)
    wide = int(cell[:, 0].max()) + 1
    high = int(cell[:, 1].max()) + 1
    deep = int(cell[:, 2].max()) + 1
    if wide * high * deep > 4.0e8:
        # A dense key costs a table per axis. Past a few hundred million cells the lattice
        # is a sparse one and this whole approach stops being the cheap answer.
        return None
    key = (cell[:, 2] * high + cell[:, 1]) * wide + cell[:, 0]
    order = np.argsort(key)
    return cell, key, order, key[order], (wide, high, deep)


def _ball_moment(centers: np.ndarray, want: np.ndarray,
                 lattice: Tuple[np.ndarray, ...],
                 side: float, radius: float, sigma: float,
                 plane: Optional[np.ndarray] = None,
                 band: float = 0.0) -> Tuple[np.ndarray, np.ndarray]:
    """Weighted neighbour count and centred second moment around each row of ``want``.

   """
    cell, key, order, skey, (wide, high, deep) = lattice
    count = centers.shape[0]
    rows = int(want.shape[0])
    cellw = cell[want]
    base = key[want]
    row_of = np.arange(rows)
    total = np.zeros(rows)
    sums = np.zeros((rows, 3))
    cov = np.zeros((rows, 3, 3))
    inv2s2 = 1.0 / (2.0 * sigma * sigma)
    for off in _ball(radius):
        # The requested cell has to sit inside the bounding box. That test is the
        # whole aliasing guard: a cell key is dense, so a cell inside the box has
        # exactly one voxel and an offset that ran off the end would otherwise be
        # reported as the first cell of the next row, which is a real voxel name at
        # the wrong displacement.
        inside = ((cellw[:, 0] + off[0] >= 0) & (cellw[:, 0] + off[0] < wide)
                  & (cellw[:, 1] + off[1] >= 0) & (cellw[:, 1] + off[1] < high)
                  & (cellw[:, 2] + off[2] >= 0) & (cellw[:, 2] + off[2] < deep))
        probe = base + (off[2] * high + off[1]) * wide + off[0]
        found = np.searchsorted(skey, probe)
        held = found < count
        src = order[np.where(held, found, 0)]
        hit = inside & held & (key[src] == probe)
        owner = row_of[hit]
        delta = centers[src[hit]] - centers[want[owner]]
        dist = np.einsum("ij,ij->i", delta, delta) / (side * side)
        weight = np.exp(-dist * inv2s2)
        total[owner] += weight
        for j in range(3):
            sums[owner, j] += weight * delta[:, j]
        for i in range(3):
            for j in range(i, 3):
                v = weight * delta[:, i] * delta[:, j]
                if i == j:
                    cov[owner, i, i] += v
                else:
                    cov[owner, i, j] += v
                    cov[owner, j, i] += v
    mean = sums / np.maximum(total, 1.0e-9)[:, None]
    # total least squares through the ball: the second moment about its own centre.
    return total, cov - np.einsum("ni,nj->nij", mean, mean)


def _plane_of(cov: np.ndarray, axis: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray,
                                                          np.ndarray]:
    """Least variance direction of ``cov`` forced into the circle perpendicular to ``axis``.

    Returns ``(direction, low, high, certain)``: the two in plane eigenvalues, which say
    whether there is a least variance direction worth naming at all, and a flag for the
    degenerate case where the circle has no preferred direction to begin with.
    """
    a = axis
    ref = np.where((np.abs(a[:, 2]) > 0.9)[:, None],
                   np.array([0.0, 1.0, 0.0], np.float32)[None, :],
                   np.array([0.0, 0.0, 1.0], np.float32)[None, :])
    u = np.cross(a, ref)
    u /= np.maximum(np.linalg.norm(u, axis=1, keepdims=True), 1.0e-12)
    v = np.cross(a, u)
    v /= np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1.0e-12)
    # the 2x2 of that pair, written out so the smallest eigenvector needs no solver
    uu = np.einsum("ni,nij,nj->n", u, cov, u)
    uv = np.einsum("ni,nij,nj->n", u, cov, v)
    vv = np.einsum("ni,nij,nj->n", v, cov, v)
    trace = uu + vv
    half = np.sqrt(np.maximum(trace * trace * 0.25 - (uu * vv - uv * uv), 0.0))
    low = trace * 0.5 - half
    high = trace * 0.5 + half
    # Both rows of (cov - low*I) carry the smallest eigenvector, and one of them is
    # zero on the case that matters most: a perfectly flat leaf has no variance at all
    # along its normal, so the smaller diagonal entry is exactly the eigenvalue and the
    # row built on it vanishes. Taking the row that survives turns that case from a
    # refusal into the cleanest answer there is.
    r0, r1 = vv - low, -uv
    s0, s1 = -uv, uu - low
    rn = np.hypot(r0, r1)
    sn = np.hypot(s0, s1)
    take_s = sn > rn
    e0 = np.where(take_s, s0, r0)
    e1 = np.where(take_s, s1, r1)
    norm = np.where(take_s, sn, rn)
    scale = np.maximum.reduce([np.abs(uu), np.abs(vv), np.abs(uv)])
    certain = norm > 1.0e-9 * np.maximum(scale, 1.0e-30)
    direction = (e0[:, None] * u + e1[:, None] * v) / np.maximum(norm, 1.0e-30)[:, None]
    return direction, low, high, certain


def shared_planes(centers: np.ndarray, want: np.ndarray, dirs: np.ndarray,
                  lattice: Tuple[np.ndarray, ...], side: float,
                  radius: float = PLANE_SHARE_RADIUS,
                  sigma: float = PLANE_SHARE_SIGMA,
                  align: float = PLANE_SHARE_ALIGN,
                  support: float = PLANE_SHARE_SUPPORT,
                  passes: int = PLANE_SHARE_PASSES) -> np.ndarray:
    """Average each lane direction over the neighbouring voxels that lie on the same sheet.

    A mesh draw does this for free and it is the whole reason its colours run smoothly over a leaf
    while a voxel field speckles. The triangle a voxel was made from has one normal, and two
    triangles beside each other on a curved leaf disagree by 34 degrees on the shipped asset; the
    mesh that draws them shows an interpolated vertex normal, which averages the triangles that
    share a corner and changes by 14.7 degrees from pixel to its neighbour. Asking the mesh for a
    direction therefore copies its *sampling* noise, not its surface, and the picture that comes out
    is the mesh's own geometry with the smoothing taken back out again.

    The lattice is where that smoothing belongs, because it is the only thing the two
    representations have in common at this size: each voxel averages the directions of the voxels
    within ``radius`` sides of it, weighted by a Gaussian and gated on ``align`` so that a
    neighbour whose line is more than ``acos(align)`` away is a different sheet and joins no average.
    The fold is onto the voxel's own hemisphere and the result is realigned to it, so this can move
    a direction across a surface and never across a side: what ``mesh_surfaces`` and the fit settled
    stays settled, and a field that read as confetti reads as a leaf.

    Two passes, because one leaves the field it averaged half noisy: at this window the angle between
    touching thin voxels runs 34.0, 23.1, 16.6, 13.3 for zero, one, two and three sweeps while the
    distance from the triangle each was sampled from runs 0.0, 7.2, 5.5, 8.9, so the third sweep
    buys 3.3 degrees of smoothness for 3.4 degrees of surface and stops being a trade worth making.
    A row with less than ``support`` of neighbours, which is what a lone voxel or the end of a
    clipped cluster has, keeps the direction it was given -- inventing a sheet from nobody would be
    the mistake this whole module exists to stop.

    ``dirs`` is ``(N, 3)`` over all the cluster's voxels and only the rows of ``want`` are read or
    written; the geometry is untouched, and an empty lane stays empty.
    """
    cell, key, order, skey, (wide, high, deep) = lattice
    count = int(centers.shape[0])
    rows = np.asarray(want, np.int64).reshape(-1)
    out = np.array(dirs, np.float32, copy=True)
    if rows.size == 0:
        return out
    field = np.zeros((count, 3), np.float64)
    field[rows] = np.asarray(dirs, np.float64).reshape(count, -1)[:, :3][rows]
    have = np.zeros(count, bool)
    have[rows] = np.linalg.norm(field[rows], axis=1) > 1.0e-9
    cellw = cell[rows]
    base = key[rows]
    owner = np.arange(rows.size)
    offsets = _ball(radius)
    if offsets.shape[0] < 2:
        return out
    inv2s2 = 1.0 / (2.0 * sigma * sigma) if sigma > 0.0 else 0.0
    for _ in range(max(int(passes), 1)):
        acc = np.zeros((rows.size, 3))
        mass = np.zeros(rows.size)
        for off in offsets:
            step2 = float(off[0] * off[0] + off[1] * off[1] + off[2] * off[2])
            if step2 <= 0.0:
                continue
            # Same aliasing guard as ``_ball_moment``: a cell key is dense, so a cell outside the
            # bounding box reads as a real voxel at the wrong displacement.
            inside = ((cellw[:, 0] + off[0] >= 0) & (cellw[:, 0] + off[0] < wide)
                      & (cellw[:, 1] + off[1] >= 0) & (cellw[:, 1] + off[1] < high)
                      & (cellw[:, 2] + off[2] >= 0) & (cellw[:, 2] + off[2] < deep))
            probe = base + (off[2] * high + off[1]) * wide + off[0]
            at = np.searchsorted(skey, probe)
            held = at < count
            src = order[np.where(held, at, 0)]
            hit = inside & held & have[src] & (key[src] == probe)
            if not bool(hit.any()):
                continue
            mine = owner[hit]
            there = src[hit]
            dot = np.einsum("ij,ij->i", field[rows[mine]], field[there])
            use = np.abs(dot) >= align
            if not bool(use.any()):
                continue
            mine = mine[use]
            there = there[use]
            dot = dot[use]
            delta = centers[there] - centers[rows[mine]]
            weight = np.exp(-np.einsum("ij,ij->i", delta, delta) * inv2s2 / (side * side))
            acc[mine] += (field[there] * np.where(dot < 0.0, -1.0, 1.0)[:, None]
                          * weight[:, None])
            mass[mine] += weight
        norm = np.linalg.norm(acc, axis=1)
        moved = np.flatnonzero((mass >= support) & (norm > 1.0e-9))
        if moved.size == 0:
            break
        got = acc[moved] / norm[moved][:, None]
        back = np.einsum("ij,ij->i", got, field[rows[moved]]) < 0.0
        got[back] = -got[back]
        field[rows[moved]] = got
    out[rows] = field[rows].astype(np.float32)
    return out


def mesh_surfaces(centers: np.ndarray, side: float, tri_center: np.ndarray,
                  tri_normal: np.ndarray, reach: float = MESH_REACH,
                  tri_area: Optional[np.ndarray] = None,
                  evidence: Optional[Dict[str, np.ndarray]] = None
                  ) -> Tuple[np.ndarray, np.ndarray]:
    """Return ``(normal, found)`` per voxel: the mesh surface this voxel was made from.

    The voxels of a cluster are samples of a mesh, and that mesh says what the surface is
    without any of the guessing the lattice forces. Every estimator built on the lattice alone
    measures worse than this on the shipped asset: the sheet fit reaches 22 degrees but covers
    a fourth of the degenerate voxels, the frame axis snap reaches 52 everywhere, and the stored
    axis is 90 off by construction on a degenerate voxel. Asked of the mesh, six poses around
    the node come down from 49.8 degrees of median disagreement with the mesh draw to 32.3, and
    the part of that error that survives folding the sign out comes down from 44.9 to 30.2, so
    the direction improved and not just the sign. That ring drew every level of the ladder in one frame,
    which is not what the app draws, and read the angles through the test helper that folded the alpha lane
    into every direction it compared. ``docs/CONTRACT.md`` 10.59 restates both: the scene the viewer sends
    is one cluster, and the helper now decodes three lanes.

    The search is the lattice trick again, with the triangle centres hashed into cells of the
    voxel side: the twenty seven cells around a voxel hold every triangle the voxel could be
    within ``reach`` of, and a sorted key lookup replaces the tree that section 7 of the
    contract will not let this module import.

    A leaf is thin enough to have two faces in one neighbourhood, and their normals are
    opposite, so summing the candidates cancels them. The nearest triangle decides which face
    this voxel belongs to and the rest are folded into its hemisphere before averaging, which
    is what makes the result a sheet normal rather than the middle of two sheets.

    That choice is only a fact when one face wins. Ask the two hemispheres how much surface each
    holds and hand back the answer as ``evidence["mesh_side"]``: a neighbourhood that is all one
    face reads 1.0 and the direction it produced is the surface's own side, and one that holds
    the two faces of a leaf in equal measure reads 0.0 and says nothing about a side at all -- the
    fold was anchored on whichever triangle happened to be a fraction of a millimetre nearer. The
    shipped asset is mostly the second case: 0.43 of its triangles have an antipodal triangle
    within one voxel side of them, and 0.57 within two, because a leaf is modelled as a thin
    closed solid whose faces sit 0.7 voxel sides apart while a voxel of this cluster is 1.8mm
    across. The direction follows the majority of the two either way, so the fold's answer is
    flipped back when the anchor chose the minority face.

    Give ``tri_area`` and the average is over surface rather than over triangles, which is what
    a voxel bigger than a triangle should mean: without it a hundred slivers along a crease
    carry as much weight as the facet the box sits on.

    Inputs are ``(N, 3)`` and ``(T, 3)`` in one space, which for a voxel cluster means the
    cluster's own local space: callers transform the mesh, this function stays in the lattice.
    ``found`` is false where no triangle centre came within ``reach`` voxels, which is the case
    for the eighth of a node's voxels that sit on a hole or a clipped edge.
    """
    centers = np.asarray(centers, np.float64).reshape(-1, 3)
    tri_center = np.asarray(tri_center, np.float64).reshape(-1, 3)
    tri_normal = np.asarray(tri_normal, np.float64).reshape(-1, 3)
    count = centers.shape[0]
    out = np.zeros((count, 3), np.float32)
    found = np.zeros(count, bool)
    if count == 0 or tri_center.shape[0] == 0 or side <= 0.0:
        return out, found

    lo = np.minimum(centers.min(axis=0), tri_center.min(axis=0))
    hi = np.maximum(centers.max(axis=0), tri_center.max(axis=0))
    wide = int(np.floor((hi[0] - lo[0]) / side)) + 3
    high = int(np.floor((hi[1] - lo[1]) / side)) + 3
    deep = int(np.floor((hi[2] - lo[2]) / side)) + 3
    if wide * high * deep > 4.0e8 or wide <= 0 or high <= 0 or deep <= 0:
        return out, found

    def keys(points):
        c = np.rint((points - lo) / side).astype(np.int64)
        c = np.clip(c, 0, np.array([wide - 1, high - 1, deep - 1], np.int64))
        return (c[:, 2] * high + c[:, 1]) * wide + c[:, 0], c

    tkey, _ = keys(tri_center)
    order = np.argsort(tkey)
    skey = tkey[order]
    vkey, _ = keys(centers)
    rows = np.arange(count, dtype=np.int64)

    # Preferring the candidates whose normal is perpendicular to the stored axis -- the sheet
    # the axis describes rather than the one behind it -- measures better per voxel (7.0 degrees
    # against 10.8 against the containment oracle) and worse on screen (35.1 against 34.0 around
    # the node). A voxel box that straddles two leaves shows whichever of them faces the eye, so
    # the answer has to be the mean of the neighbourhood, not the sheet the axis is on.
    #
    # Which is what the neighbourhood was never quite being. The probe took the single entry
    # ``searchsorted`` landed on, and a cell that holds five hundred triangles contributes the
    # one the file listed first: an arbitrary facet, not a mean, and the reason the coarse end
    # of a ladder reads as one flat colour per box pointing nowhere in particular. Every
    # triangle in every probed cell is gathered now, which makes the fold and the weight below
    # the statements they are meant to be.
    offsets = [(dz * high + dy) * wide + dx
               for dz in (-1, 0, 1) for dy in (-1, 0, 1) for dx in (-1, 0, 1)]

    def cell(offset):
        """Every triangle in this probe cell of every voxel, as (triangle rows, voxel rows)."""
        probe = vkey + offset
        left = np.searchsorted(skey, probe, side="left")
        right = np.searchsorted(skey, probe, side="right")
        per = right - left
        sel = np.flatnonzero(per > 0)
        if sel.size == 0:
            return None
        cnt = per[sel]
        total = int(cnt.sum())
        base = np.repeat(left[sel], cnt)
        start = np.repeat(np.r_[0, np.cumsum(cnt)[:-1]], cnt)
        tri_rows = base + (np.arange(total, dtype=np.int64) - start)
        vox_rows = np.repeat(rows[sel], cnt)
        if total > MESH_CANDIDATES:
            stride = int(np.ceil(total / float(MESH_CANDIDATES)))
            tri_rows = tri_rows[::stride]
            vox_rows = vox_rows[::stride]
        return order[tri_rows], vox_rows

    def reached(offset):
        """The pairs of one probe cell within ``reach`` of their voxel, and the squared gap."""
        made = cell(offset)
        if made is None:
            return None
        tri_rows, vox_rows = made
        delta = tri_center[tri_rows] - centers[vox_rows]
        dist2 = np.einsum("ij,ij->i", delta, delta)
        inside = dist2 <= reach * reach * side * side
        if not bool(inside.any()):
            return None
        return tri_rows[inside], vox_rows[inside], dist2[inside]

    # Pass one settles the hemisphere on its own, because nothing about a single cell says
    # which way the surface faces: the nearest triangle of each voxel has to be found among
    # all twenty seven before any of them can be signed.
    anchor = np.zeros((count, 3))
    best = np.full(count, np.inf)
    probes = 0
    for offset in offsets:
        hit = reached(offset)
        if hit is None:
            continue
        tri_rows, vox_rows, dist2 = hit
        probes += 1
        pick = np.flatnonzero(dist2 < best[vox_rows])
        anchor[vox_rows[pick]] = tri_normal[tri_rows[pick]]
        np.minimum.at(best, vox_rows, dist2)
    if probes == 0:
        return out, found

    weight = None
    if tri_area is not None:
        # Each candidate counts for the surface it covers, not for being a triangle: on the
        # shipped leaf the median triangle is 1.7e-6 of a unit square and the largest is
        # seventy times that, so an unweighted mean lets the slivers along a fold outvote the
        # facet a coarse voxel sits on.
        tri_area = np.asarray(tri_area, np.float64).reshape(-1)
        if tri_area.shape[0] == tri_normal.shape[0]:
            weight = np.maximum(tri_area, 0.0)
    acc = np.zeros((count, 3))
    mass = np.zeros(count)
    front = np.zeros(count)
    back = np.zeros(count)
    for offset in offsets:
        hit = reached(offset)
        if hit is None:
            continue
        tri_rows, vox_rows, _dist2 = hit
        home = anchor[vox_rows]
        same = np.einsum("ij,ij->i", tri_normal[tri_rows], home) >= 0.0
        signed = tri_normal[tri_rows] * np.where(same, 1.0, -1.0)[:, None]
        if weight is None:
            np.add.at(acc, vox_rows, signed)
            np.add.at(mass, vox_rows, 1.0)
            np.add.at(front, vox_rows[same], 1.0)
            np.add.at(back, vox_rows[~same], 1.0)
        else:
            w = weight[tri_rows]
            np.add.at(acc, vox_rows, signed * w[:, None])
            np.add.at(mass, vox_rows, w)
            np.add.at(front, vox_rows[same], w[same])
            np.add.at(back, vox_rows[~same], w[~same])
    # Two antiparallel sheets folded onto one hemisphere add instead of cancelling, so the length
    # of the sum says nothing about which of them the voxel belongs to. The imbalance does.
    balance = np.zeros(count)
    np.divide(np.abs(front - back), mass, out=balance, where=mass > 0.0)
    minority = np.flatnonzero(back > front)
    acc[minority] = -acc[minority]
    mag = np.linalg.norm(acc, axis=1)
    got = (mass > 0.0) & (mag > 1.0e-6)
    out[got] = (acc[got] / mag[got][:, None]).astype(np.float32)
    found[got] = True
    if evidence is not None:
        evidence["mesh_side"] = balance.astype(np.float32)
    return out, found


def signed_axes(geo: Any, ref: np.ndarray, settled: np.ndarray) -> Optional[np.ndarray]:
    """Return ``geo.normals`` with the mesh's signs, or None where nothing had to change.

    An isotropic voxel stores the surface normal for real, and its length and direction are
    worth keeping, but the sign came out of an eigenvector solver and on the shipped asset
    about two fifths of those point into the leaf rather than out of it. That is invisible in a
    still image and becomes the difference between magenta and cyan as soon as the tree turns,
    because the raster path hides it by turning the normal toward the eye while a mesh draw
    shows what the file says. Asking the mesh which way the surface faces settles it once, in
    cluster space, for both backends.

    ``settled`` is the mesh's *certainty* rather than its reach: where a voxel's neighbourhood
    holds the two faces of a leaf in equal measure the mesh has no side to lend, and taking the
    side of whichever triangle was a fraction of a millimetre nearer replaces a solver's coin
    flip with the packer's. Those rows keep the sign they were built with and the plane lane
    marks them as unsettled, which is the case the shader turns toward the eye -- the same thing
    the mesh draw does by depth, and the reason a thin leaf drawn as voxels shows one colour
    instead of a band of them. See ``surface_planes`` and docs/CONTRACT.md 10.61.
    """
    if ref is None or settled is None:
        return None
    axes = getattr(geo, "normals", None)
    if axes is None:
        return None
    axes = np.asarray(axes, np.float32)
    if axes.size == 0:
        return None
    count = int(ref.shape[0])
    axes = axes.reshape(count, -1)[:, :3].astype(np.float32, copy=True)
    colors = np.asarray(getattr(geo, "colors", np.zeros((0, 4), np.float32)), np.float32)
    colors = colors.reshape(count, -1) if colors.size else np.zeros((count, 0), np.float32)
    if colors.shape[1] < 4:
        return None
    rows = np.flatnonzero((colors[:, 3] < NDF_ISOTROPIC) & settled)
    if rows.size == 0:
        return None
    dot = np.einsum("ij,ij->i", axes[rows], ref[rows])
    flip = rows[dot < 0.0]
    if flip.size == 0:
        return None
    axes[flip] = -axes[flip]
    return axes


def surface_planes(geo: Any, report: Optional[Dict[str, np.ndarray]] = None,
                   thin_fallback: str = "box",
                   mesh: Optional[Tuple[np.ndarray, np.ndarray]] = None
                   ) -> Tuple[np.ndarray, np.ndarray]:
    """Return ``(direction, defined)`` per voxel: the surface normal of the lattice.

    Three sources, in order of who knows the surface best. ``mesh`` -- the triangle centres and
    normals of the cluster's own source mesh, in this cluster's space -- answers nine voxels in
    ten and arrives signed. The lattice fit answers the rest wherever a sheet is present, which
    on the shipped asset is a fourth of the degenerate voxels. And the frame axis at right
    angles to the stored direction answers everything else: it cannot follow a curved surface,
    but a leaf is not curved, and it beats a guess made from the axis alone by a wide margin.

    A degenerate voxel stores an axis that lies *in* its surface, so the normal is one
    of the directions at right angles to it and the container carries nothing that
    picks between them. What does pick is the shape of the voxel's own neighbourhood:
    the voxels around a leaf, or around a branch, lie in a sheet, and the direction
    that sheet varies least along is its normal. The stored axis is used as the
    constraint it is rather than as an estimate -- the fit is taken over the unit
    circle of the plane perpendicular to it -- so the answer cannot drift off the
    surface the axis defines, and it is defined even where projecting a free
    principal axis would collapse to nothing.

    Two properties the raster path does not have and the contract now requires:
    the answer depends on the geometry only, so it cannot move when the camera moves,
    and it is one direction per voxel, so a flat leaf is one colour instead of a
    gradient that follows the eye.

    ``direction`` is ``(N, 3)`` float32 in the same cluster space as ``geo.positions``
    and ``geo.normals``, unrotated, because the vertex stages rotate the normal lane
    themselves. ``defined`` is ``(N, 1)`` float32 carrying the trust level described on
    ``TRUST_MESH``: nothing where the lane is empty, ``TRUST_LATTICE`` where a direction ships
    whose side only the lattice chose, and ``TRUST_MESH`` where the source mesh chose it. Mesh
    clusters get zeros. ``report`` collects the per voxel evidence (``fit``, ``support``,
    ``ratio``, ``sheet``, ``certain``, ``transfer``, ``mesh_ref``, ``mesh_found``) for the
    diagnostics and the tests, and ``mesh_ref`` is what ``signed_axes`` needs to give the
    solid voxels their signs back.
    """
    centers = np.asarray(
        getattr(geo, "positions", np.zeros((0, 3), np.float32)), np.float32
    ).reshape(-1, 3)
    count = int(centers.shape[0])
    dirs = np.zeros((count, 3), np.float32)
    ok = np.zeros((count, 1), np.float32)
    if count == 0 or getattr(geo, "kind", "mesh") != "voxel":
        return dirs, ok
    _positions, side = _center_size(geo)
    if side <= 0.0:
        return dirs, ok
    colors = np.asarray(getattr(geo, "colors", np.zeros((0, 4), np.float32)), np.float32)
    colors = colors.reshape(count, -1) if colors.size else np.zeros((count, 0), np.float32)
    if colors.shape[1] < 4:
        return dirs, ok
    axes = np.asarray(getattr(geo, "normals", np.zeros((count, 3), np.float32)), np.float32)
    axes = axes.reshape(count, -1)[:, :3]
    length = np.linalg.norm(axes, axis=1)
    unit = axes / np.maximum(length, 1.0e-9)[:, None]
    want = np.flatnonzero((colors[:, 3] >= NDF_ISOTROPIC) & (length > 1.0e-6))
    if want.size == 0:
        return dirs, ok

    # The centres are a lattice: views of the shipped asset place every one of them
    # on an integer cell of side ``side``, so a neighbourhood is a fixed set of cell
    # offsets and a sorted key lookup replaces a tree, which the dependency set of
    # contract section 7 does not even offer.
    lattice = _lattice(geo, centers, side)
    if lattice is None:
        return dirs, ok
    a = unit[want]
    total, cov = _ball_moment(centers, want, lattice, side, PLANE_RADIUS, PLANE_SIGMA)
    direction, low, high, certain = _plane_of(cov, a)
    sheet = low <= PLANE_FLAT * np.maximum(high, 1.0e-30)
    keep = (total >= PLANE_SUPPORT) & sheet & certain
    ratio = low / np.maximum(high, 1.0e-30)
    support = total

    # A refused fit leaves the lane empty rather than carrying the direction it did not
    # vouch for: the shader reads the flag first, but the invariant that a zero flag means
    # a zero direction is the one a later consumer can rely on without reading this.
    ship = keep
    transferred = np.zeros(want.size, bool)
    ref = None
    found = np.zeros(count, bool)
    settled = np.zeros(count, bool)
    side_evidence = np.zeros(count, np.float32)
    if mesh is not None:
        lanes: Dict[str, np.ndarray] = {}
        ref, found = mesh_surfaces(centers, side, mesh[0], mesh[1],
                                   tri_area=(mesh[2] if len(mesh) > 2 else None),
                                   evidence=lanes)
        got_side = lanes.get("mesh_side")
        if got_side is not None:
            side_evidence = got_side
        settled = found & (side_evidence >= MESH_SIDE_SETTLED)
        reached = found[want]
        transferred = settled[want]
        if reached.any():
            # The mesh outranks the lattice for the *line* wherever it reaches, and it arrives
            # with a side wherever one face of the sheet won the neighbourhood. Where the two
            # faces of a leaf tie, it has no side to lend and the voxel keeps the one its own
            # stored axis carries, which is the sign the whole lattice agrees on: about three
            # per cent of neighbouring axes point opposite ways, against a quarter of the nearest
            # triangle's on the finest cluster and nearly two fifths on the coarser ones, so a tie
            # is settled by the field rather than by a fraction of a millimetre. The flag below
            # then says the side is the lattice's, and the shader turns those voxels toward the
            # eye exactly as a mesh draw's depth does.
            rows = np.flatnonzero(reached)
            lent = ref[want[rows]].astype(np.float64)
            borrow = np.einsum("ij,ij->i", lent, a[rows]) < 0.0
            lent[borrow & ~transferred[rows]] *= -1.0
            direction[rows] = lent.astype(np.float32)
            ship = keep | reached
    if thin_fallback == "box":
        # The frame axis the stored direction lies in. A degenerate voxel says "the surface
        # runs along me" without saying which way it turns, and of the two box axes at right
        # angles to it one is nearer the sheet than the other: the one the axis has least of.
        # It cannot resolve a curved surface, and it is not meant to; it is the difference
        # between lighting a leaf by a line through it and lighting it by a guess at right
        # angles to that line, which on the shipped asset is the difference between eighty
        # seven degrees and forty eight, measured against the mesh it came from.
        weak = np.flatnonzero(~ship)
        if weak.size:
            fix = np.zeros((weak.size, 3), np.float32)
            fix[np.arange(weak.size), np.argmin(np.abs(a[weak]), axis=1)] = 1.0
            direction[weak] = fix
            ship = np.ones_like(keep)
    elif thin_fallback not in ("axis", "box"):
        raise ValueError("unknown thin voxel fallback %r" % (thin_fallback,))
    dirs[want] = (direction * ship[:, None]).astype(np.float32)
    dirs = shared_planes(centers, want, dirs, lattice, side)

    # The flag is the shader's answer to "does the side of this direction mean anything", and
    # it is graded rather than binary: a direction whose side one face of the surface won carries
    # that side, and one the lattice fitted, the box frame supplied, or a tie between two faces of
    # a leaf decided carries an eigenvector's. The eye settles the rest, which is what the mesh
    # draw's depth test does with them. See ``voxel_surface_normal`` and docs/CONTRACT.md 10.60.
    flag = np.where(ship, np.where(transferred, TRUST_MESH, TRUST_LATTICE), 0.0)
    ok[want] = flag.astype(np.float32)[:, None]
    if ref is not None:
        # A solid voxel is lit by its stored axis, and ``signed_axes`` below is about to give
        # that axis the mesh's side wherever the mesh *settled* which side that is. Where the
        # neighbourhood holds both faces of a leaf, the sign is the builder's and the flag has
        # to say so, or every voxel between two sheets claims a side it picked at random.
        solid = np.ones(count, bool)
        solid[want] = False
        rows = np.flatnonzero(solid)
        if rows.size:
            ok[rows, 0] = np.where(settled[rows], TRUST_MESH, TRUST_LATTICE).astype(np.float32)
    if report is not None:
        report["defined"] = ok.copy()
        report["fit"] = _spread(want, keep, count)
        report["support"] = _spread(want, support, count)
        report["ratio"] = _spread(want, ratio, count)
        report["sheet"] = _spread(want, sheet, count)
        report["certain"] = _spread(want, certain, count)
        report["transfer"] = _spread(want, transferred, count)
        report["mesh_ref"] = np.zeros((count, 3), np.float32) if mesh is None else ref
        report["mesh_found"] = found if mesh is not None else np.zeros(count, bool)
        report["mesh_settled"] = settled
        report["mesh_side"] = side_evidence if mesh is not None else np.zeros(count, np.float32)
    return dirs, ok


def _spread(want: np.ndarray, values: np.ndarray, count: int) -> np.ndarray:
    """Lay a per-``want`` vector back over every voxel of the cluster, zeros elsewhere.

    An isotropic voxel took part in no fit, so its evidence is empty rather than zero, and
    a caller reading a histogram of the ratio needs the two kept apart.
    """
    out = np.zeros((count, 1), np.float32)
    out[want] = np.asarray(values, np.float32).reshape(-1, 1)
    return out


def make_box_mesh(geo: Any, mode: str = None) -> Tuple[np.ndarray, np.ndarray]:
    """Explicit mode entry point, kept so the switch is testable.

    ``mode`` defaults to ``VOXEL_BOX_MODE``. Only ``"expand"`` produces output
    today; every other value raises ``NotImplementedError`` with the list of
    supported values, because silently falling back would make a half written
    GPU path look like a working one.
    """
    mode = mode or VOXEL_BOX_MODE
    if mode != "expand":
        raise NotImplementedError(
            "voxel mode %r is not implemented, supported: 'expand'" % (mode,)
        )
    return voxel_boxes(geo)
