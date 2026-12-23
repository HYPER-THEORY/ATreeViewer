"""Typing stubs and fake data factories for the render package.

``atreeviewer.core`` is owned by another branch and is not merged yet, so this
module is the only place where render is allowed to describe core types. It
holds two things:

1. ``TYPE_CHECKING`` only references to the real core classes. Nothing here is
   imported at runtime, so ``atreeviewer.render`` never depends on core being
   present.
2. Dataclasses that replicate contract section 3 field-for-field, plus small
   builders (tetrahedron, cube mesh, brick voxel representation) used by
   ``tests/test_render_channels.py`` and by any future offline benchmark.

The field lists are asserted to match in ``tests/test_render_channels.py`` so a
drift between this stub and the contract fails loudly instead of silently
producing a renderer that only works against fake input.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, List, Optional

import numpy as np

from .geometry import DRAW_SPACE_ASSEMBLY, DRAW_SPACE_LOCAL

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

    representation_index: int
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
    brick_counts: np.ndarray = field(
        default_factory=lambda: np.zeros(0, dtype=np.int32)
    )
    voxel_brick_index: np.ndarray = field(
        default_factory=lambda: np.zeros(0, dtype=np.int64)
    )
    brick_origin: np.ndarray = field(
        default_factory=lambda: np.zeros((0, 3), dtype=np.int32)
    )
    brick_extent: np.ndarray = field(
        default_factory=lambda: np.zeros((0, 3), dtype=np.int32)
    )
    voxel_ndf: int = 0

    @property
    def vertex_count(self):
        # type: () -> int
        return int(np.asarray(self.positions).reshape(-1, 3).shape[0])

    @property
    def brick_count(self):
        # type: () -> int
        return int(np.asarray(self.brick_counts).shape[0])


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
    #: ``None`` means the table declares nothing, which is the state the renderer's
    #: global ``set_two_sided`` fallback is there for. Pass ``two_sided=None`` to
    #: ``material_table`` to exercise that path.
    two_sided: Optional[bool] = False

    def set_two_sided(self, value):
        # type: (Optional[bool]) -> None
        """The resolved bool dev1 will expose, mirrored so tests can cover both."""
        self.double_sided = None if value is None else bool(value)
        self.two_sided = value


@dataclass
class FakeMaterialTable:
    """Mirror of ``core.materials.MaterialTable`` (list view)."""

    materials: List[FakeMaterialParams] = field(default_factory=list)

    def set_two_sided(self, value):
        # type: (Optional[bool]) -> None
        """Apply ``set_two_sided`` to every row, as the material editor would."""
        for row in self.materials:
            row.set_two_sided(value)
        return self


@dataclass
class FakeResourceFlags:
    """The three header attributes the render layer asks an asset about.

    ``channels.available_channels`` reads all three; ``geometry.GeometryCache.upload`` reads
    ``has_vertex_colors`` too, because format 5 stores a colour field for every mesh vertex
    and only this flag says whether the asset authored it or the builder filled it white.
    """

    has_tangents: bool = False
    has_vertex_colors: bool = False
    num_tex_coords: int = 1


@dataclass
class FakeResource:
    """The things ``render.debug_overlay`` and ``render.channels`` read off a loaded resource.

    ``nodes`` is the structured table and ``node_transform`` maps a node row to the
    local to assembly matrix a *geometry* upload needs. Render code is not allowed to
    import core, so this stand-in is what the debug layer tests walk. The node rows
    stay assembly space either way (docs/FORMAT.md), which is why no overlay layer
    multiplies them by this matrix; ``tests/test_render_debug.py`` pins that.

    ``representations`` is the format 5 record table :func:`representation_table` builds, and
    it is what lets a fixture answer "is this representation a voxel one" the way a real file
    does -- one ``type`` column, no ``flags`` word to mask. ``None`` leaves the question
    unanswered, which is a state the channel table has to survive.
    """

    nodes: Any
    transforms: Optional[List[np.ndarray]] = None
    representations: Any = None

    def node_transform(self, index: int) -> np.ndarray:
        if self.transforms is not None and 0 <= int(index) < len(self.transforms):
            return np.asarray(self.transforms[int(index)], np.float32).reshape(4, 4)
        return np.eye(4, dtype=np.float32)


#: Node columns the overlay reads, field for field with ``core.container.NODE_DTYPE``.
#: Declared here rather than imported because ``atreeviewer.render`` must not
#: depend on core; ``tests/test_render_debug.py`` compares the two lists.
NODE_COLUMNS = [
    ("bounds_min", "<f4", (3,)),
    ("bounds_max", "<f4", (3,)),
    ("lod_sphere", "<f4", (4,)),
    ("lod_error", "<f4"),
    ("parent_lod_error", "<f4"),
    ("mip_level", "<u4"),
    ("child0", "<u4"),
    ("child1", "<u4"),
    ("instance_index", "<u4"),
    ("mesh_representation_index", "<u4"),
    ("voxel_index_offset", "<u4"),
    ("voxel_index_count", "<u4"),
]


#: Representation columns in the format 5 order, field for field with the builder's
#: ``PackedRepresentation`` (``AssemblyTreeResources.h:82-100``). Declared here rather than
#: imported because ``atreeviewer.render`` must not depend on core, and the channel table
#: reads the record's ``type`` column, so a fixture has to be able to name one. There is one
#: attribute pair (``attribute_offset``/``attribute_stride``) because format 5 merged the two
#: streams: the builder says "mesh vertices and voxels share one attribute stream and one
#: layout, so the offset and stride apply to both kinds" (``AssemblyTreeResources.h:79-80``),
#: which is why the format 4 ``voxelAttributeOffset``/``voxelAttributeStride`` pair and the
#: ``flags`` word this record replaced are both absent.
REPRESENTATION_COLUMNS = [
    ("type", "<u4"),
    ("lod_error", "<f4"),
    ("decode_info_index", "<u4"),
    ("first_material_range", "<u4"),
    ("num_material_ranges", "<u4"),
    # Mesh payload, zero for a voxel representation.
    ("num_verts", "<u4"),
    ("position_offset", "<u4"),
    ("num_tris", "<u4"),
    ("index_offset", "<u4"),
    # Voxel payload, zero for a mesh representation.
    ("num_voxels", "<u4"),
    ("brick_offset", "<u4"),
    ("num_bricks", "<u4"),
    # Shared payload.
    ("attribute_offset", "<u4"),
    ("attribute_stride", "<u4"),
]

#: Bytes per record, the ``static_assert`` of ``AssemblyTreeResources.h:101``: fourteen
#: 32 bit fields, no padding.
REPRESENTATION_SIZE = 14 * 4

#: ``PackedRepresentation::type`` values, mirrored from ``channels`` for the same reason the
#: columns are: a fixture must not import core to say what kind of row it is building.
REPRESENTATION_TYPE_MESH = 0
REPRESENTATION_TYPE_VOXEL = 1


def representation_table(rows: Optional[List[Any]] = None) -> np.ndarray:
    """Structured ``representations`` view of the format 5 record.

    ``rows`` is a list of mappings; a missing column is zero, which is what the builder
    writes for the payload a representation does not carry. ``kind`` is accepted as a
    spelling of ``type`` so a fixture can say ``{"kind": "voxel"}`` instead of remembering
    the number. ``attribute_stride`` defaults to the width of one shared record for a
    normal, a colour and one UV set, because that is what the shipped assets store.
    """
    dtype = np.dtype(REPRESENTATION_COLUMNS)
    rows = list(rows if rows is not None else _DEFAULT_REPRESENTATIONS)
    table = np.zeros(len(rows), dtype=dtype)
    for index, source in enumerate(rows):
        row = dict(source)
        kind = row.pop("kind", None)
        if kind is not None and "type" not in row:
            row["type"] = (REPRESENTATION_TYPE_VOXEL
                           if str(kind) == "voxel" else REPRESENTATION_TYPE_MESH)
        row.setdefault("attribute_stride", 12)
        for name, _format in REPRESENTATION_COLUMNS:
            if name in row:
                table[index][name] = row[name]
    return table[:len(rows)] if rows else table[:0]


#: One mesh row and one voxel row, the shape :func:`fake_scene` uploads.
_DEFAULT_REPRESENTATIONS = [
    {"kind": "mesh", "num_verts": 24, "num_tris": 12, "attribute_offset": 0,
     "attribute_stride": 12},
    {"kind": "voxel", "lod_error": 0.12, "num_voxels": 5, "num_bricks": 2,
     "attribute_offset": 288, "attribute_stride": 12},
]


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
    representation_index: int = 0,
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
        representation_index=representation_index,
        kind="mesh",
        space=DRAW_SPACE_LOCAL,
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
    representation_index: int = 0,
    half: float = 1.0,
    with_uv: int = 1,
    with_tangents: bool = True,
    with_colors: Any = True,
) -> FakeGeometry:
    """An axis aligned cube, 24 verts (4 per face) / 12 triangles.

    Has tangents and vertex colors and up to ``with_uv`` UV sets, so every
    visualization channel is exercised by one object.

    ``with_colors`` takes three values because format 5 gives a mesh representation a colour
    field whether or not the asset has colours: ``True`` is a real per vertex colour set,
    ``False`` is no column at all (what a format 4 mesh of an asset without colours decoded),
    and ``"fill"`` is the format 5 case of a column the builder filled with white. The last
    two differ only in whether the attribute exists, which is exactly the distinction
    ``geometry.build_vertex_block`` has to make from ``has_vertex_colors``: an existing field
    that is not data must still upload, and must still leave ``has_color`` false. Pair a
    ``"fill"`` cube with ``FakeResourceFlags(has_vertex_colors=False)``.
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
    if str(with_colors).lower() == "fill":
        # The format 5 white fill: the field exists and every byte of it is 255, which is
        # what the builder writes for a mesh whose input carried no colours
        # (``AssemblyTreeResources.h:184``, ``:218``). Nothing in the column is authored.
        colors[:, :] = 1.0
    return FakeGeometry(
        representation_index=representation_index,
        kind="mesh",
        space=DRAW_SPACE_LOCAL,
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
    representation_index: int = 0,
    lod_error: float = 0.1,
    bricks: Optional[List[Any]] = None,
    space: str = DRAW_SPACE_LOCAL,
    voxel_ndf: int = 1,
) -> FakeGeometry:
    """A voxel representation built from explicit bricks.

    ``bricks`` is a list of ``(origin(3,) int, occupied_offsets list[(x,y,z)])``.
    Centers follow the contract formula
    ``(origin + xyz + 0.5) * lod_error`` so the expected values in the test are
    derived the same way ``core.decode`` does.

    ``element_material`` follows ``core.model.Geometry`` and carries **one id per
    brick**, not per voxel: ``DEFAULT_BRICKS`` has two bricks and five voxels, so the
    column is length two while ``positions`` has five rows. ``brick_counts`` and
    ``voxel_brick_index`` describe that layout the way the decoder does, which is what
    lets a renderer expand the column. A fixture that wrote one id per voxel here would
    have kept the material split looking correct while no real asset was shaped that way.

    ``space`` selects the transform rule: ``"assembly"`` stands in for a BVH voxel proxy
    that is already in world coordinates, ``"local"`` (the retired source-space spelling)
    for geometry the node transform places.

    ``voxel_ndf`` is the asset header field, and it defaults to 1 because every shipped
    asset sets it: the colour A lane of these records then means the NDF anisotropy,
    which is what a draw has to say for the voxel normal rules to read it. Pass 0 for a
    builder that stored coverage there instead.

    ``brick_origin`` and ``brick_extent`` describe the same list, so a fixture can be
    drawn at either granularity. They are derived here rather than authored, because the
    two facts a brick has -- where it starts and how far it reaches -- are what the
    occupancy offsets already say. Offsets are therefore restricted to the 4x4x4 grid a
    ``PackedBrick`` stores; a fixture must not describe a cell the file cannot occupy.
    """
    bricks = bricks if bricks is not None else DEFAULT_BRICKS
    error = float(lod_error)
    centers = []
    per_brick_material = []
    brick_counts = []
    brick_origins = []
    brick_extents = []
    voxel_brick_index = []
    for material_index, (origin, offsets) in enumerate(bricks):
        brick_counts.append(len(offsets))
        # ``brick_origin`` is the stored grid origin and ``brick_extent`` is
        # ``block_max``, the exclusive per axis upper bound of the occupied cells, which
        # is exactly what the builder's ``block_bounds`` writes for a mask. An offset
        # outside the 4 wide grid the format allows is refused rather than clamped:
        # clamping writes an extent that does not reach the cell it was computed from.
        brick_origins.append([int(v) for v in origin])
        extent = [1, 1, 1]
        for (x, y, z) in offsets:
            for axis, value in enumerate((x, y, z)):
                if not 0 <= int(value) < 4:
                    raise ValueError(
                        "brick at %s occupies offset %d on axis %d, outside the 4 wide "
                        "grid a PackedBrick stores" % (origin, int(value), axis)
                    )
                extent[axis] = max(extent[axis], int(value) + 1)
        brick_extents.append(extent)
        # One id per brick row, exactly as core decodes it: the column length is the
        # brick count, never the voxel count.
        per_brick_material.append(material_index)
        for (x, y, z) in offsets:
            voxel_brick_index.append(material_index)
            centers.append(
                [
                    (int(origin[0]) + x + 0.5) * error,
                    (int(origin[1]) + y + 0.5) * error,
                    (int(origin[2]) + z + 0.5) * error,
                ]
            )
    positions = np.asarray(centers, np.float32).reshape(-1, 3)
    normals = np.zeros((positions.shape[0], 3), np.float32)
    normals[:, 2] = 1.0
    colors = np.ones((positions.shape[0], 4), np.float32)
    # For a voxel the colour's alpha is not opacity, it is the NDF anisotropy the
    # builder wrote, and with ``voxel_ndf`` set the normal channels read it as a
    # statement about the stored axis: 0.5 or below means the axis is the dominant
    # direction of the distribution, so it is a normal, and above it means the axis is
    # the short one, the direction the surface turns around. This fixture authors real
    # directions pointing along Z, so its byte has to agree with them.
    colors[:, 3] = 0.25
    uv_sets = [np.zeros((positions.shape[0], 2), np.float32)]
    return FakeGeometry(
        representation_index=representation_index,
        kind="voxel",
        space=str(space),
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
        brick_counts=np.asarray(brick_counts, np.int32),
        voxel_brick_index=np.asarray(voxel_brick_index, np.int64),
        brick_origin=np.asarray(brick_origins, np.int32).reshape(-1, 3),
        brick_extent=np.asarray(brick_extents, np.int32).reshape(-1, 3),
        voxel_ndf=int(voxel_ndf),
    )


#: Two bricks and five voxels: one brick reaches the far corner of its grid along x, the
#: other holds a diagonal within its own 4x4x4. Enough to check box centers, ordering, the
#: per brick material id and the range a brick box has to cover.
DEFAULT_BRICKS = [
    ((0, 0, 0), [(0, 0, 0), (3, 0, 0)]),
    ((0, 0, 4), [(1, 2, 3), (1, 2, 2), (0, 0, 0)]),
]


def material_table(
    base_color_map_path: Optional[str] = None,
    normal_map_path: Optional[str] = None,
    alpha_clip: float = 0.333,
    count: int = 1,
    two_sided: bool = False,
    color: tuple = (1.0, 1.0, 1.0, 1.0),
    colors: Optional[List[tuple]] = None,
) -> FakeMaterialTable:
    """Build a material table.

    ``count`` rows all share ``color`` and ``alpha_clip``. Pass ``colors`` (or an
    ``alpha_clip`` of ``None``, meaning "this row declares nothing") to get rows that
    differ, which is what a per material pixel comparison needs: identical rows make a
    wrong material split invisible.
    """
    rows = list(colors) if colors else [color] * int(count)
    return FakeMaterialTable(
        materials=[
            FakeMaterialParams(
                name="mat_%d" % i,
                base_color_map_path=base_color_map_path,
                normal_map_path=normal_map_path,
                alpha_clip=alpha_clip,
                base_color=rows[i % len(rows)],
                two_sided=two_sided,
            )
            for i in range(max(int(count), len(rows)))
        ]
    )


def as_dict(geometry: Any) -> Dict[str, Any]:
    """Shallow dict view of a geometry, for test diagnostics."""
    out: Dict[str, Any] = {}
    for name in (
        "representation_index",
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
        "brick_counts",
        "voxel_brick_index",
    ):
        value = getattr(geometry, name, None)
        if isinstance(value, np.ndarray):
            out[name] = "%s%s" % (value.shape, str(value.dtype))
        else:
            out[name] = repr(value)
    return out


def fake_scene(mesh_colors: Any = True):
    """Return ``(geometries, transforms, materials, flags)`` for a small scene.

    Two objects that together cover everything a real asset exercises: a cube
    with tangents, vertex colors and four UV sets, and a voxel representation built
    from the bricks in ``DEFAULT_BRICKS``. The cube is a mesh representation in local
    space, so its transform carries a translation; the voxel representation stands in
    for a BVH node proxy in assembly space and therefore gets the identity,
    which is the rule the contract sets for node proxies. The two therefore also
    cover both values of draw lane 21, which is the only way this scene tests
    the space field at all -- the shader treats it as informational, so the
    pixels of the two records cannot differ because of it.

    ``mesh_colors`` is handed to :func:`cube_geometry` and independently decides the
    resource's ``has_vertex_colors``, because in format 5 those are two questions: the colour
    field of a mesh record exists whatever the asset authored, and only the header says
    whether its bytes are colours. Pass ``"fill"`` for an asset without vertex colours.
    """
    cube = cube_geometry(representation_index=1, half=0.8, with_uv=4,
                         with_colors=mesh_colors)
    voxels = brick_voxel_geometry(representation_index=2, lod_error=0.12,
                                  space=DRAW_SPACE_ASSEMBLY)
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
        has_vertex_colors=bool(mesh_colors) and str(mesh_colors).lower() != "fill",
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
    representation_index: int = 0,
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
        representation_index=representation_index,
        kind="mesh",
        space=DRAW_SPACE_LOCAL,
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


def node_table(
    half: float = 1.6,
    with_transforms: bool = False,
    columns: Optional[List[str]] = None,
) -> Any:
    """A three row BVH node table shaped like ``core.container.NODE_DTYPE``.

    Row 0 is the root box, rows 1 and 2 its children, offset along x so the two
    child boxes are separable on screen. ``lod_sphere`` is the circumscribed sphere
    of each row, which is what makes ``lod_sphere`` visibly larger than
    ``bvh_box`` for a thin branch. The mip levels are distinct (0, 1, 2) so a label
    test can tell the rows apart.

    ``columns`` drops named columns, which is how the tests prove a missing column
    produces a note instead of an empty layer. ``with_transforms`` gives every row
    its own local to assembly matrix, the shape a real ``AtreeResource`` has, so the
    tests can pin that the overlay leaves the assembly space rows where the table
    puts them instead of transforming them a second time.
    """
    keep = None if columns is None else set(columns)
    fields = [
        entry for entry in NODE_COLUMNS if keep is None or entry[0] in keep
    ]
    dtype = np.dtype(fields)
    rows = np.zeros(3, dtype=dtype)
    settable = set(dtype.names or ())
    centers = [
        np.array([0.0, 0.0, 0.0], np.float32),
        np.array([-half * 0.5, 0.0, 0.0], np.float32),
        np.array([half * 0.5, 0.0, 0.0], np.float32),
    ]
    sizes = [
        np.array([half, half, half], np.float32),
        np.array([half * 0.5, half, half], np.float32),
        np.array([half * 0.5, half * 0.6, half * 0.7], np.float32),
    ]
    for index, (center, size) in enumerate(zip(centers, sizes)):
        if "bounds_min" in settable:
            rows["bounds_min"][index] = center - size
        if "bounds_max" in settable:
            rows["bounds_max"][index] = center + size
        if "lod_sphere" in settable:
            radius = float(np.linalg.norm(size))
            rows["lod_sphere"][index] = [center[0], center[1], center[2], radius]
        if "lod_error" in settable:
            rows["lod_error"][index] = 0.25 / float(index + 1)
        if "parent_lod_error" in settable:
            rows["parent_lod_error"][index] = 0.5 / float(index + 1)
        if "mip_level" in settable:
            rows["mip_level"][index] = index
        if "child0" in settable:
            rows["child0"][index] = 1 if index == 0 else 0xFFFFFFFF
        if "child1" in settable:
            rows["child1"][index] = 2 if index == 0 else 0xFFFFFFFF
        if "instance_index" in settable:
            rows["instance_index"][index] = 0 if index == 0 else index
        if "mesh_representation_index" in settable:
            rows["mesh_representation_index"][index] = 1 if index == 1 else 0xFFFFFFFF
        if "voxel_index_offset" in settable:
            rows["voxel_index_offset"][index] = 0 if index == 2 else 0xFFFFFFFF
        if "voxel_index_count" in settable:
            rows["voxel_index_count"][index] = 1 if index == 2 else 0
    transforms = None
    if with_transforms:
        # Row 1 is pushed down in y, row 2 scaled up, so a layer that ignored the
        # transform lands on the wrong pixels in a detectable way.
        lift = translate_matrix(0.0, -0.7, 0.0)
        stretch = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
        stretch[1, 1] = 1.6
        transforms = [np.eye(4, dtype=np.float32), lift, stretch]
    return FakeResource(nodes=rows, transforms=transforms)


def translate_matrix(x: float, y: float, z: float) -> np.ndarray:
    """Column major friendly translation matrix, translation in the last column.

    Same convention as ``camera_util.translate`` and the shaders: ``world = M @
    local``.
    """
    matrix = np.eye(4, dtype=np.float32)
    matrix[0, 3] = float(x)
    matrix[1, 3] = float(y)
    matrix[2, 3] = float(z)
    return matrix


# ---------------------------------------------------------------------------
# Device-free renderer double (selection highlight surface)
# ---------------------------------------------------------------------------


class FakeViewerRenderer:
    """Stand-in for the ``ViewerRenderer`` selection highlight surface, no GPU.

    ``render/renderer.py`` owns the real class; the UI and CLI layers keep their
    own full doubles (``ui.facade.FakeRenderer``, ``cli._stub_renderer``). This
    one exists because the render package is where the highlight API is defined,
    and a device-free caller (or a render test without a GPU) needs the same
    three methods with the same signatures and return values, plus a ``stats()``
    whose ``"selection_highlight"`` lane has the same shape as the real one.
    Nothing here draws; the counts stay at the zeros a renderer reports before
    its first frame.
    """

    def __init__(self) -> None:
        self._debug_selection: List[int] = []
        self._selection_highlight_enabled = False
        self._highlight_records = 0
        self._highlight_matched = 0
        self._highlight_skipped = 0

    def set_debug_selection(self, nodes) -> None:
        """Mirror of the real setter's coercion: keep integers, drop the rest."""
        kept: List[int] = []
        for value in nodes or ():
            try:
                kept.append(int(value))
            except (TypeError, ValueError):
                continue
        self._debug_selection = kept

    def debug_selection(self) -> List[int]:
        return list(self._debug_selection)

    def set_selection_highlight(self, enabled: bool) -> bool:
        """Store the normalized bool and return the value now in effect."""
        self._selection_highlight_enabled = bool(enabled)
        return self._selection_highlight_enabled

    def selection_highlight_enabled(self) -> bool:
        return bool(self._selection_highlight_enabled)

    def selection_highlight_state(self) -> Dict[str, Any]:
        """The same four-key dict ``ViewerRenderer.selection_highlight_state`` returns."""
        return {
            "enabled": bool(self._selection_highlight_enabled),
            "records": int(self._highlight_records),
            "matched": int(self._highlight_matched),
            "skipped": int(self._highlight_skipped),
        }

    def stats(self) -> Dict[str, Any]:
        """Minimal statistics carrying the highlight lane, as the real one does."""
        return {
            "selection_highlight": self.selection_highlight_state(),
            "debug_selection": self.debug_selection(),
        }
