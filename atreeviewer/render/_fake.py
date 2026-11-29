"""Typing stubs and fake data factories for the render package.

``atreeviewer.core`` is owned by another branch and is not merged yet, so this
module is the only place where render is allowed to describe core types. It
holds two things:

1. ``TYPE_CHECKING`` only references to the real core classes. Nothing here is
   imported at runtime, so ``atreeviewer.render`` never depends on core being
   present.
2. Dataclasses that replicate contract section 3 field-for-field, plus small
   builders (tetrahedron, cube mesh, brick voxel cluster) used by
   ``tests/test_render_channels.py`` and by any future offline benchmark.

The field lists are asserted to match in ``tests/test_render_channels.py`` so a
drift between this stub and the contract fails loudly instead of silently
producing a renderer that only works against fake input.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, List, Optional

import numpy as np

if TYPE_CHECKING:  # pragma: no cover - typing only, never executed
    from atreeviewer.core.model import Geometry, RepresentationId  # noqa: F401
    from atreeviewer.core.materials import (  # noqa: F401
        MaterialParams,
        MaterialTable,
    )
    from atreeviewer.core.resource import AtreeResource  # noqa: F401


# ---------------------------------------------------------------------------
# Geometry stand-in (mirror of core.model.Geometry, contract section 3)
# ---------------------------------------------------------------------------


@dataclass
class FakeGeometry:
    """Field-for-field copy of ``core.model.Geometry``."""

    cluster: int
    kind: str
    space: str
    lod_error: float
    positions: np.ndarray
    indices: np.ndarray
    normals: np.ndarray
    tangents: Optional[np.ndarray] = None
    colors: Optional[np.ndarray] = None
    uv_sets: List[np.ndarray] = field(default_factory=list)
    element_material: np.ndarray = field(
        default_factory=lambda: np.zeros((0,), np.uint32)
    )
    voxel_size: float = 0.0
    bounds: np.ndarray = field(
        default_factory=lambda: np.zeros((2, 3), np.float32)
    )


@dataclass
class FakeMaterialParams:
    """Mirror of ``core.materials.MaterialParams`` as the renderer reads it.

    The renderer only needs the two map paths, the clip threshold and a
    fallback constant color. It reads other attributes defensively.
    """

    name: str = "material"
    base_color_map_path: Optional[str] = None
    normal_map_path: Optional[str] = None
    alpha_clip: float = 0.333
    base_color: tuple = (1.0, 1.0, 1.0, 1.0)
    two_sided: bool = False


@dataclass
class FakeMaterialTable:
    """Mirror of ``core.materials.MaterialTable`` (list view)."""

    materials: List[FakeMaterialParams] = field(default_factory=list)


@dataclass
class FakeResourceFlags:
    """The three attributes ``channels.available_channels`` reads."""

    has_tangents: bool = False
    has_vertex_colors: bool = False
    num_tex_coords: int = 1


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------


def _bounds_of(positions: np.ndarray) -> np.ndarray:
    if positions.size == 0:
        return np.zeros((2, 3), np.float32)
    return np.stack(
        [positions.min(axis=0), positions.max(axis=0)]
    ).astype(np.float32)


def tetra_geometry(
    cluster: int = 0,
    half: float = 1.0,
    with_uv: int = 1,
    with_tangents: bool = False,
    with_colors: bool = False,
) -> FakeGeometry:
    """A regular tetrahedron centred on the origin, 4 verts / 4 triangles.

    Faces point away from the origin with counter clockwise outward winding, so
    it is a clean test object for culling: viewed down -Z two faces are
    front-facing and cover the centre of the screen.
    """
    h = float(half)
    positions = np.array(
        [
            [h, h, h],
            [h, -h, -h],
            [-h, h, -h],
            [-h, -h, h],
        ],
        dtype=np.float32,
    )
    indices = np.array(
        [
            0, 1, 2,
            0, 3, 1,
            0, 2, 3,
            1, 3, 2,
        ],
        dtype=np.uint32,
    )
    normals = _face_normals(positions, indices, 4)
    tangents = (
        np.tile(np.array([1.0, 0.0, 0.0, 1.0], np.float32), (4, 1))
        if with_tangents
        else None
    )
    colors = (
        np.tile(np.array([1.0, 0.5, 0.25, 1.0], np.float32), (4, 1))
        if with_colors
        else None
    )
    uv_sets = []
    for i in range(int(with_uv)):
        uv = np.array(
            [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]], dtype=np.float32
        )
        uv_sets.append(uv)
    return FakeGeometry(
        cluster=cluster,
        kind="mesh",
        space="part",
        lod_error=0.0,
        positions=positions,
        indices=indices,
        normals=normals,
        tangents=tangents,
        colors=colors,
        uv_sets=uv_sets,
        element_material=np.zeros((4,), np.uint32),
        voxel_size=0.0,
        bounds=_bounds_of(positions),
    )


def cube_geometry(
    cluster: int = 0,
    half: float = 1.0,
    with_uv: int = 1,
    with_tangents: bool = True,
    with_colors: bool = True,
) -> FakeGeometry:
    """An axis aligned cube, 24 verts (4 per face) / 12 triangles.

    Has tangents and vertex colors and up to ``with_uv`` UV sets, so every
    visualization channel is exercised by one object.
    """
    h = float(half)
    # Each ring is counter clockwise seen from outside, so the triangle winding
    # matches the declared face normal and back face culling keeps all six
    # faces. The +/-X rings in particular must not be copies of the +/-Z ones,
    # they were coplanar with them and self z-fighting hid half the cube.
    faces = [
        ((h, 0.0, 0.0), [(h, -h, -h), (h, h, -h), (h, h, h), (h, -h, h)]),
        ((-h, 0.0, 0.0), [(-h, -h, -h), (-h, -h, h), (-h, h, h), (-h, h, -h)]),
        ((0.0, h, 0.0), [(-h, h, -h), (-h, h, h), (h, h, h), (h, h, -h)]),
        ((0.0, -h, 0.0), [(-h, -h, -h), (h, -h, -h), (h, -h, h), (-h, -h, h)]),
        ((0.0, 0.0, h), [(-h, -h, h), (h, -h, h), (h, h, h), (-h, h, h)]),
        ((0.0, 0.0, -h), [(-h, -h, -h), (-h, h, -h), (h, h, -h), (h, -h, -h)]),
    ]
    positions = []
    normals = []
    for normal, corners in faces:
        length = float(np.linalg.norm(normal)) or 1.0
        for corner in corners:
            positions.append(corner)
            normals.append([normal[0] / length, normal[1] / length, normal[2] / length])
    positions = np.asarray(positions, np.float32)
    normals = np.asarray(normals, np.float32)
    indices = np.arange(24, dtype=np.uint32).reshape(6, 4)
    tris = []
    for face in range(6):
        a = indices[face]
        tris.extend([a[0], a[1], a[2], a[0], a[2], a[3]])
    indices = np.asarray(tris, np.uint32)
    uv0 = np.tile(
        np.array([[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]], np.float32), (6, 1)
    )
    uv_sets = []
    for i in range(int(with_uv)):
        if i == 0:
            uv_sets.append(uv0.copy())
        else:
            uv_sets.append(np.clip(uv0 * (0.25 * i + 0.5) + 0.1 * i, 0.0, 1.0).astype(np.float32))
    colors = np.zeros((24, 4), np.float32)
    for face in range(6):
        for corner in range(4):
            colors[face * 4 + corner] = (
                ((face * 37 + corner * 11) % 256) / 255.0,
                ((face * 91 + corner * 53) % 256) / 255.0,
                ((face * 13 + corner * 197) % 256) / 255.0,
                1.0,
            )
    tangents = np.zeros((24, 4), np.float32)
    tangents[:, 0] = 1.0
    tangents[:, 3] = 1.0
    return FakeGeometry(
        cluster=cluster,
        kind="mesh",
        space="part",
        lod_error=0.0,
        positions=positions,
        indices=indices,
        normals=normals,
        tangents=tangents if with_tangents else None,
        colors=colors if with_colors else None,
        uv_sets=uv_sets,
        element_material=np.zeros((12,), np.uint32),
        voxel_size=0.0,
        bounds=_bounds_of(positions),
    )


def _face_normals(positions: np.ndarray, indices: np.ndarray, vert_count: int) -> np.ndarray:
    """Average adjacent face normals per vertex, normalized.

    Mirrors what the decoded octahedral normals look like in magnitude, so the
    renderer can assume unit length input.
    """
    acc = np.zeros((vert_count, 3), np.float64)
    tris = indices.reshape(-1, 3)
    for tri in tris:
        a, b, c = positions[tri[0]], positions[tri[1]], positions[tri[2]]
        normal = np.cross(b - a, c - a)
        length = float(np.linalg.norm(normal))
        if length > 0.0:
            normal = normal / length
        for vertex in tri:
            acc[int(vertex)] += normal
    lengths = np.linalg.norm(acc, axis=1, keepdims=True)
    lengths[lengths == 0.0] = 1.0
    return (acc / lengths).astype(np.float32)


def brick_voxel_geometry(
    cluster: int = 0,
    lod_error: float = 0.1,
    bricks: Optional[List[Any]] = None,
) -> FakeGeometry:
    """A voxel cluster built from explicit bricks.

    ``bricks`` is a list of ``(origin(3,) int, occupied_offsets list[(x,y,z)])``.
    Centers follow the contract formula
    ``(origin + xyz + 0.5) * lod_error`` so the expected values in the test are
    derived the same way ``core.decode`` does.
    """
    bricks = bricks if bricks is not None else DEFAULT_BRICKS
    error = float(lod_error)
    centers = []
    per_brick_material = []
    for material_index, (origin, offsets) in enumerate(bricks):
        for (x, y, z) in offsets:
            centers.append(
                [
                    (int(origin[0]) + x + 0.5) * error,
                    (int(origin[1]) + y + 0.5) * error,
                    (int(origin[2]) + z + 0.5) * error,
                ]
            )
            per_brick_material.append(material_index)
    positions = np.asarray(centers, np.float32).reshape(-1, 3)
    normals = np.zeros((positions.shape[0], 3), np.float32)
    normals[:, 2] = 1.0
    colors = np.ones((positions.shape[0], 4), np.float32)
    uv_sets = [np.zeros((positions.shape[0], 2), np.float32)]
    return FakeGeometry(
        cluster=cluster,
        kind="voxel",
        space="part",
        lod_error=error,
        positions=positions,
        indices=np.zeros((0,), np.uint32),
        normals=normals,
        tangents=None,
        colors=colors,
        uv_sets=uv_sets,
        element_material=np.asarray(per_brick_material, np.uint32),
        voxel_size=error,
        bounds=_bounds_of(positions),
    )


#: One brick with a single occupied corner voxel and one with a 2x2 slab, which
#: is enough to check box centers, ordering and the per brick material id.
DEFAULT_BRICKS = [
    ((0, 0, 0), [(0, 0, 0), (3, 0, 0)]),
    ((0, 0, 4), [(1, 2, 3), (1, 2, 4), (0, 0, 0)]),
]


def material_table(
    base_color_map_path: Optional[str] = None,
    normal_map_path: Optional[str] = None,
    alpha_clip: float = 0.333,
    count: int = 1,
    two_sided: bool = False,
    color: tuple = (1.0, 1.0, 1.0, 1.0),
) -> FakeMaterialTable:
    """Build a material table of ``count`` identical entries."""
    return FakeMaterialTable(
        materials=[
            FakeMaterialParams(
                name="mat_%d" % i,
                base_color_map_path=base_color_map_path,
                normal_map_path=normal_map_path,
                alpha_clip=alpha_clip,
                base_color=color,
                two_sided=two_sided,
            )
            for i in range(int(count))
        ]
    )


def as_dict(geometry: Any) -> Dict[str, Any]:
    """Shallow dict view of a geometry, for test diagnostics."""
    out: Dict[str, Any] = {}
    for name in (
        "cluster",
        "kind",
        "space",
        "lod_error",
        "positions",
        "indices",
        "normals",
        "tangents",
        "colors",
        "uv_sets",
        "element_material",
        "voxel_size",
        "bounds",
    ):
        value = getattr(geometry, name, None)
        if isinstance(value, np.ndarray):
            out[name] = "%s%s" % (value.shape, str(value.dtype))
        else:
            out[name] = repr(value)
    return out


def fake_scene():
    """Return ``(geometries, transforms, materials, flags)`` for a small scene.

    Two objects that together cover everything a real asset exercises: a cube
    with tangents, vertex colors and four UV sets, and a voxel cluster built
    from the bricks in ``DEFAULT_BRICKS``. The cube is a mesh cluster in part
    space, so its transform carries a translation; the voxel cluster stands in
    for a BVH node proxy in assembly space and therefore gets the identity,
    which is the rule the contract sets for node proxies.
    """
    cube = cube_geometry(cluster=1, half=0.8, with_uv=4)
    voxels = brick_voxel_geometry(cluster=2, lod_error=0.12)
    # Same convention as camera_util.translate and the shaders: column vector
    # matrices with the translation in the last column, because mesh.wgsl
    # multiplies Draw.transform * local. Putting it in row 3 would end up in w.
    cube_shift = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
    cube_shift[0, 3] = -1.1
    identity = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
    materials = material_table(count=2, color=(0.85, 0.55, 0.35, 1.0))
    flags = FakeResourceFlags(
        num_tex_coords=len(cube.uv_sets),
        has_tangents=cube.tangents is not None,
        has_vertex_colors=cube.colors is not None,
    )
    return (cube, voxels), (cube_shift, identity), materials, flags


def scene_bounds(geometries) -> np.ndarray:
    """Assembly space ``(2, 3)`` bounds of a list of fake geometries."""
    lows, highs = [], []
    for geo in geometries:
        bounds = np.asarray(geo.bounds, np.float32).reshape(2, 3)
        lows.append(bounds[0])
        highs.append(bounds[1])
    return np.stack([np.min(np.stack(lows), axis=0), np.max(np.stack(highs), axis=0)])


def transformed_bounds(geometries, transforms) -> np.ndarray:
    """``(2, 3)`` bounds of the same scene with each node transform applied.

    The eight local bounding box corners are transformed and re-bounded, which
    stays conservative under rotation and is exact for the translations the fake
    scene uses. ``scene_bounds`` ignores transforms, so a shifted object would
    fall outside a camera fitted with it. The convention matches
    ``geometry.pack_vertices`` and the shaders: ``world = M @ local``, so the
    translation lives in the last column of ``M``.
    """
    corners = np.array(
        [[x, y, z] for x in (0.0, 1.0) for y in (0.0, 1.0) for z in (0.0, 1.0)],
        np.float32,
    )
    lows, highs = [], []
    for geo, matrix in zip(geometries, transforms):
        bounds = np.asarray(geo.bounds, np.float32).reshape(2, 3)
        local = corners * (bounds[1] - bounds[0]) + bounds[0]
        mat = np.asarray(matrix, np.float32).reshape(4, 4)
        world = local @ mat[:3, :3].T + mat[:3, 3]
        lows.append(world.min(axis=0))
        highs.append(world.max(axis=0))
    return np.stack([np.min(np.stack(lows), axis=0), np.max(np.stack(highs), axis=0)])


def uv_plane_geometry(
    cluster: int = 0,
    half_x: float = 1.0,
    half_y: float = 1.0,
    uv_scale: float = 1.0,
    z: float = 0.0,
    color_ramp: bool = False,
) -> FakeGeometry:
    """An axis aligned quad in the XY plane, normals +Z, UVs = the quad corner.

    All four UV sets carry the same ``(0,0) (1,0) (1,1) (0,1)`` corners scaled
    by ``uv_scale``. Viewed straight down -Z a plane at constant depth projects
    affinely, so a horizontal scanline of the image is a linear sweep of ``u``
    and the uvN channel must contain exactly ``8 << N`` checker cells across one
    UV period. That makes the formula documented in ``common.wgsl`` checkable
    from pixels instead of only from source, which is the only way to prove the
    shader applies it rather than drawing something that merely differs per set.

    ``color_ramp`` stores a per vertex RGBA ramp so the vertex_color channel can
    be asserted to carry geometry colors instead of a constant.
    """
    hx = float(half_x)
    hy = float(half_y)
    positions = np.array(
        [[-hx, -hy, z], [hx, -hy, z], [hx, hy, z], [-hx, hy, z]], np.float32
    )
    normals = np.tile(np.array([0.0, 0.0, 1.0], np.float32), (4, 1))
    tangents = np.zeros((4, 4), np.float32)
    tangents[:, 0] = 1.0
    tangents[:, 3] = 1.0
    if color_ramp:
        colors = np.array(
            [
                [0.0, 0.0, 0.5, 1.0],
                [1.0, 0.0, 0.5, 1.0],
                [1.0, 1.0, 0.5, 1.0],
                [0.0, 1.0, 0.5, 1.0],
            ],
            np.float32,
        )
    else:
        colors = np.ones((4, 4), np.float32)
    pairs = (
        np.array([[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]], np.float32)
        * float(uv_scale)
    )
    indices = np.array([0, 1, 2, 0, 2, 3], np.uint32)
    return FakeGeometry(
        cluster=cluster,
        kind="mesh",
        space="part",
        lod_error=0.0,
        positions=positions,
        indices=indices,
        normals=normals,
        tangents=tangents,
        colors=colors,
        uv_sets=[pairs.copy() for _ in range(4)],
        element_material=np.zeros((2,), np.uint32),
        voxel_size=0.0,
        bounds=_bounds_of(positions),
    )
