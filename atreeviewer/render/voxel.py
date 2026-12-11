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


def box_template() -> Tuple[np.ndarray, np.ndarray]:
    """Return the shared unit cube (positions, indices) used by the expansion.

    ``voxel_boxes`` reads the module privates directly, so this is the read only
    door for the template that docs/CONTRACT.md keeps by name: an outside caller
    can compare against the cube without importing ``_CORNER_SIGNS``.
    """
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


def voxel_aabb(geo: Any) -> Tuple[np.ndarray, np.ndarray]:
    """Return ``(min, max)`` float32 corners of the expanded boxes.

    Culling does not use this: ``renderer`` inflates ``Geometry.bounds`` by the
    half voxel in local space, which keeps the cluster transform out of the
    question. This is the whole cluster's hull in the space ``Geometry.positions``
    is already in, for a caller that needs the expanded box rather than the
    center point cloud.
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


def make_box_mesh(geo: Any, mode: str = None) -> Tuple[np.ndarray, np.ndarray]:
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
    return voxel_boxes(geo)
