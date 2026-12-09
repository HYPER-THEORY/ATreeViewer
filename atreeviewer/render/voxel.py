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

#: How many voxels away a triangle centre may sit and still describe this voxel's surface,
#: measured against the containment oracle on the shipped asset. Reaching further answers more
#: voxels (0.880 of them at 1.5, 0.897 at 2.5) but buys the wrong sheet: the thin voxels go
#: from 10.8 degrees median to 14.9, because past a cell and a half the search starts answering
#: for the leaf behind rather than the leaf this voxel is on.
MESH_REACH = 1.5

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


def mesh_surfaces(centers: np.ndarray, side: float, tri_center: np.ndarray,
                  tri_normal: np.ndarray,
                  reach: float = MESH_REACH) -> Tuple[np.ndarray, np.ndarray]:
    """Return ``(normal, found)`` per voxel: the mesh surface this voxel was made from.

    The voxels of a cluster are samples of a mesh, and that mesh says what the surface is
    without any of the guessing the lattice forces. Every estimator built on the lattice alone
    measures worse than this on the shipped asset: the sheet fit reaches 22 degrees but covers
    a fourth of the degenerate voxels, the frame axis snap reaches 52 everywhere, and the stored
    axis is 90 off by construction on a degenerate voxel. Asked of the mesh, six poses around
    the node come down from 49.8 degrees of median disagreement with the mesh draw to 32.3, and
    the part of that error that survives folding the sign out comes down from 44.9 to 30.2, so
    the direction improved and not just the sign.

    The search is the lattice trick again, with the triangle centres hashed into cells of the
    voxel side: the twenty seven cells around a voxel hold every triangle the voxel could be
    within ``reach`` of, and a sorted key lookup replaces the tree that section 7 of the
    contract will not let this module import.

    A leaf is thin enough to have two faces in one neighbourhood, and their normals are
    opposite, so summing the candidates cancels them. The nearest triangle decides which face
    this voxel belongs to and the rest are folded into its hemisphere before averaging, which
    is what makes the result a sheet normal rather than the middle of two sheets.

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

    owner = []
    tri = []
    step = []
    for dz in (-1, 0, 1):
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                probe = vkey + (dz * high + dy) * wide + dx
                at = np.searchsorted(skey, probe)
                held = at < skey.shape[0]
                src = order[np.where(held, at, 0)]
                hit = held & (skey[np.where(held, at, 0)] == probe)
                idx = np.flatnonzero(hit)
                if idx.size == 0:
                    continue
                owner.append(rows[idx])
                tri.append(src[idx])
                step.append(np.repeat(np.array([dx, dy, dz], np.float64)[None, :],
                                      int(idx.size), axis=0))
    if not owner:
        return out, found
    owner = np.concatenate(owner)
    tri = np.concatenate(tri)

    delta = tri_center[tri] - centers[owner]
    dist2 = np.einsum("ij,ij->i", delta, delta)
    inside = dist2 <= reach * reach * side * side
    owner = owner[inside]
    tri = tri[inside]
    dist2 = dist2[inside]
    # Preferring the candidates whose normal is perpendicular to the stored axis -- the sheet
    # the axis describes rather than the one behind it -- measures better per voxel (7.0 degrees
    # against 10.8 against the containment oracle) and worse on screen (35.1 against 34.0 around
    # the node). A voxel box that straddles two leaves shows whichever of them faces the eye, so
    # the answer has to be the mean of the neighbourhood, not the sheet the axis is on.

    # The closest candidate per voxel, taken as a row index by sorting on (voxel, distance):
    # the first row of each run is the nearest triangle, and its normal is the fold anchor.
    rank = np.lexsort((dist2, owner))
    starts = np.flatnonzero(np.r_[True, owner[rank][1:] != owner[rank][:-1]])
    anchor = np.zeros((count, 3))
    anchor[owner[rank[starts]]] = tri_normal[tri[rank[starts]]]
    home = anchor[owner]
    same = np.einsum("ij,ij->i", tri_normal[tri], home) >= 0.0
    signed = tri_normal[tri] * np.where(same, 1.0, -1.0)[:, None]
    acc = np.zeros((count, 3))
    mass = np.zeros(count)
    np.add.at(acc, owner, signed)
    np.add.at(mass, owner, 1.0)
    mag = np.linalg.norm(acc, axis=1)
    got = (mass > 0.0) & (mag > 1.0e-6)
    out[got] = (acc[got] / mag[got][:, None]).astype(np.float32)
    found[got] = True
    return out, found


def signed_axes(geo: Any, ref: np.ndarray, found: np.ndarray) -> Optional[np.ndarray]:
    """Return ``geo.normals`` with the mesh's signs, or None where nothing had to change.

    An isotropic voxel stores the surface normal for real, and its length and direction are
    worth keeping, but the sign came out of an eigenvector solver and on the shipped asset
    about two fifths of those point into the leaf rather than out of it. That is invisible in a
    still image and becomes the difference between magenta and cyan as soon as the tree turns,
    because the raster path hides it by turning the normal toward the eye while a mesh draw
    shows what the file says. Asking the mesh which way the surface faces settles it once, in
    cluster space, for both backends.
    """
    if ref is None or found is None:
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
    rows = np.flatnonzero((colors[:, 3] < NDF_ISOTROPIC) & found)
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
    themselves. ``defined`` is ``(N, 1)`` float32, one where a sheet was found. Mesh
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
    if mesh is not None:
        ref, found = mesh_surfaces(centers, side, mesh[0], mesh[1])
        transferred = found[want]
        if transferred.any():
            # The mesh outranks the fit wherever it reaches, and it arrives with a sign: the
            # surface it was sampled from knows which way it faces, which no lattice can say.
            direction[transferred] = ref[want[transferred]]
            ship = keep | transferred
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
    ok[want] = ship.astype(np.float32)[:, None]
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
