"""Ready made synthetic assets built with tests.fixtures.synth_atree.

Owner: dev4. ``write_default_asset`` produces a small but fully featured tree
(about a dozen kilobytes) that exercises every attribute and hierarchy rule the
shipped assets do not carry: tangents, vertex colors, four UV sets, three
materials, multi level local voxel chains, assembly space BVH proxies and
non trivial instance transforms.

``write_torture_asset`` concentrates on the packed brick bit fields: all 64
blockMax combinations, fully occupied masks and 19 bit signed positions that
cross the sign boundary and the two word split of the Y component.

Both write container format 5. A node's voxel levels are listed here fine to
coarse, which is the order format 5 stores them in; the writer reorders a chain
that arrives the other way round, so the level lists below are documentation
rather than a second place the rule has to be remembered.

Rejection gate platform
-----------------------

Three more writers exist so a reader test can be handed a file that is wrong, or
surprisingly legal, in exactly one named way:

``write_tie_asset(path, end, swap)``
    a leaf whose voxel ladder contains equal ``lod_error`` steps, at the coarse end
    (the shape the shipped assets carry), at the fine end (legal and unmeasured), or
    both. ``swap=True`` lists the tied pair to the builder in the opposite order, so
    the stored order and therefore the "smallest LOD number wins" answer flip while
    the errors stay identical; that is what proves a reader ranks positionally.

``write_shape_asset(path, internal_levels, only_leaf)``
    a tree whose internal node carries 0, 1 or 2+ voxel levels instead of the exactly
    one every shipped asset has, or a single node tree with no internal node at all.

``write_fault_asset(path, kind, compress, **kw)``
    the one call a test needs: dispatches every name of
    ``synth_atree.FAULT_EXPECTATIONS`` to the writer that produces it and stamps
    ``manifest["fault_kind"]`` and ``manifest["fault_expectation"]`` on the result.
    The four byte level knobs (tail bytes, unknown flag bits, a descending ladder,
    material mask bits above num_materials) ride on the default tree through
    ``write_default_asset(..., faults=Faults.for_kind(kind))``.

Each of these asserts on its own manifest before returning it: a tie asset with no
tie group, a knob that changed no byte, or a node count that does not match the
requested shape raises in the writer, so nobody can report "the reader accepted a
corrupt file" from a file that is secretly honest.

Shipped bake layout platform
----------------------------

The four shipped trees are bakes: one mesh row and one voxel ladder per archetype,
the archetype rows interleaved from row 0, and the assembly space proxies after the
whole ladder block. Four calls state that shape:

``write_bake_asset(path, archetypes, ladders, leaves, tie_end, tie_archetypes, tie_pairs, ...)``
    a tree in that layout, with the knobs a bake reader needs: ``tie_archetypes`` names which
    archetype carries the duplicated coarse end (one archetype in the shipped assets),
    ``tie_pairs`` how many levels share it, ``ladder_errors`` the exact run an archetype walks,
    and ``interleave="bake_interleaved"`` the mesh row positions of the real files. The
    manifest answers with ``bake_case``: the counts, ``mesh_rows``, ``tied_nodes`` and
    ``tied_archetypes``, ``tie_groups``, the span and reply list censuses, and
    ``reply_list_sample`` -- the reply list of one leaf as the reader states it.

Format 5 states the range law per representation kind, and the writer keeps that split. A mesh
row carries ``SHIPPED_RANGE_COUNT`` material ranges whose ``material_index`` values are the
ordered tuple ``(0, 1)``, both non empty, tiling the row's own elements. A voxel row carries 2
ranges when its source used both materials, 1 when the source used a single material, and none
on an empty proxy level. That is the shipped law, counted on the four bakes in
``docs/review/w6_fixture_shape.md``: ``num_material_ranges`` is 2 on all 7 / 7 / 3 / 3 mesh rows
and {0: 6, 1: 43, 2: 1175} / {0: 2, 1: 20, 2: 808} / {0: 2, 1: 14, 2: 620} / {0: 2, 1: 6,
2: 156} on the 1224 / 830 / 636 / 164 voxel rows, so the range table is the sum of the per row
counts -- 2407 / 1650 / 1260 / 324 over 1231 / 837 / 639 / 167 rows -- and not twice anything.
The bake asset reaches all three voxel counts on purpose: the coarsest level of every ladder is
a single material row (``single_range_bricks``) and the root's proxy level is an empty row,
which is the shape the shipped files carry for the root row that stores zero voxels. Before the
law, the writer cycled materials over a row's elements, so roughly 97 per cent of rows collapsed
onto a single range and the corpus never took the two range path a shipped file always takes;
``shipped_range_bricks``, ``single_range_bricks`` and ``shipped_range_materials`` lay elements
out to order, ``_check_bake_manifest`` measures the result from the written arrays, and the
histogram lands in ``bake_case["material_range_law"]``.

``BAKE_EVIDENCE`` / ``bake_evidence_kwargs(tag)``
    the layout of ``Tree_Yoshino_Cherry_01_{A,B,C,D}.atree`` measured off the shipped
    bytes, and the kwargs that rebuild that row through ``write_bake_asset`` alone.

``verify_bake_evidence(out_dir, assets_dir, write_replicas)``
    the same census twice: over the shipped file, and over the replica this writer builds
    from ``bake_evidence_kwargs``. A published number that the bytes contradict, or a
    replica that misses the shipped layout, is a problem string; a machine without the
    assets reports ``missing`` instead of passing.

``SHAPE_VERDICTS`` / ``reader_detail``
    what the product reader answers for each named shape: ``load`` means
    ``container.read_container`` accepts the file, ``refuse`` names the layer and a
    fragment of the sentence, ``lazy`` means the container accepts it and the model or the
    ladder gate is the first to answer. Two shapes are refused for the reason stage 6 of
    ``validate_tree`` added: a span entry past the representation count, and a voxel row a
    leaf and an internal node both claim.

``synth_atree.projection_node_table`` and ``synth_atree.projection_representation_table``
    the same file as the two tables a reader walks: one row per node with its mesh lane,
    its stored span, its ``lod_errors`` and its ``tie_groups``, and one row per
    representation with its kind, its space and the nodes that name it. A test writes an
    asset and reads these instead of re-deriving the layout.
"""

from __future__ import annotations

import inspect
import os
import sys
import tempfile
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

try:  # imported as a package by the harness
    from tests.fixtures.synth_atree import (
        BYTE_FAULTS,
        FAULT_EXPECTATIONS,
        FAULT_NOTES,
        INTERLEAVE_MODES,
        K_INVALID_INDEX,
        K_ROOT_PARENT_LOD_ERROR,
        NODE_MESH_FIELD,
        REFUSAL_TEXTS,
        REPRESENTATION_TYPE_MESH,
        REPRESENTATION_TYPE_VOXEL,
        SPACE_ASSEMBLY,
        SPACE_LOCAL,
        SPACE_TOKENS,
        AtreeBuilder,
        BrickSpec,
        Faults,
        MeshSpec,
        VoxelSpec,
        chain_facts,
        dtype_of,
        manifest_ladder_facts,
        node_record,
        projection_node_table,
        projection_representation_table,
        read_node_table,
        read_representation_table,
        representation_record,
        representation_rows,
        write_node_table,
        write_representation_table,
    )
except ImportError:  # executed with tests/fixtures on sys.path
    from synth_atree import (  # type: ignore
        BYTE_FAULTS,
        FAULT_EXPECTATIONS,
        FAULT_NOTES,
        INTERLEAVE_MODES,
        K_INVALID_INDEX,
        K_ROOT_PARENT_LOD_ERROR,
        NODE_MESH_FIELD,
        REFUSAL_TEXTS,
        REPRESENTATION_TYPE_MESH,
        REPRESENTATION_TYPE_VOXEL,
        SPACE_ASSEMBLY,
        SPACE_LOCAL,
        SPACE_TOKENS,
        AtreeBuilder,
        BrickSpec,
        Faults,
        MeshSpec,
        VoxelSpec,
        chain_facts,
        dtype_of,
        manifest_ladder_facts,
        node_record,
        projection_node_table,
        projection_representation_table,
        read_node_table,
        read_representation_table,
        representation_record,
        representation_rows,
        write_node_table,
        write_representation_table,
    )

CUBE_POSITIONS = (
    (-0.5, -0.5, -0.5),
    (0.5, -0.5, -0.5),
    (0.5, 0.5, -0.5),
    (-0.5, 0.5, -0.5),
    (-0.5, -0.5, 0.5),
    (0.5, -0.5, 0.5),
    (0.5, 0.5, 0.5),
    (-0.5, 0.5, 0.5),
)
CUBE_TRIANGLES = (
    (0, 2, 1),
    (0, 3, 2),
    (4, 5, 6),
    (4, 6, 7),
    (0, 1, 5),
    (0, 5, 4),
    (2, 3, 7),
    (2, 7, 6),
    (1, 5, 6),
    (1, 6, 2),
    (0, 4, 7),
    (0, 7, 3),
)
TETRA_POSITIONS = (
    (0.0, 0.6, 0.0),
    (-0.5, -0.3, 0.0),
    (0.5, -0.3, 0.0),
    (0.0, 0.0, 0.55),
)
TETRA_TRIANGLES = (
    (0, 1, 2),
    (0, 2, 3),
    (0, 3, 1),
    (1, 3, 2),
)

# Brick origin and occupied voxel offsets. Together the patterns cover blockMax
# (1,1,1), (2,2,2), (4,4,4), (4,3,4), (2,1,3), (3,3,3) and the 64 voxel mask.
BRICK_PATTERNS = (
    ((0, 0, 0), ((0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 1))),
    ((3, -2, 1), ((0, 0, 0),)),
    ((-4, 2, -1), ((0, 0, 0), (3, 3, 3), (2, 1, 0))),
    ((1, 1, -3), None),
    ((-2, -2, -2), ((1, 2, 3), (3, 0, 0), (0, 3, 1))),
    ((5, 0, 2), ((0, 0, 1), (0, 0, 2), (1, 0, 0))),
    ((-1, 4, -4), ((2, 2, 2), (3, 3, 3), (0, 1, 2), (2, 0, 1), (1, 1, 1))),
)


def full_brick_offsets() -> Tuple[Tuple[int, int, int], ...]:
    return tuple((x, y, z) for z in range(4) for y in range(4) for x in range(4))


def pattern_bricks(count: int, material_count: int, start: int = 0) -> List[BrickSpec]:
    bricks: List[BrickSpec] = []
    for index in range(count):
        position, offsets = BRICK_PATTERNS[(start + index) % len(BRICK_PATTERNS)]
        if offsets is None:
            offsets = full_brick_offsets()
        bricks.append(BrickSpec(position, offsets, material=(start + index) % material_count))
    return bricks


#: How many material ranges a shipped MESH representation row carries, which is the only count
#: format 5 pins to one number. Measured on the four bakes by ``docs/review/w6_fixture_shape.md``:
#: ``num_material_ranges`` (docs/FORMAT.md 5, the 12 byte ``PackedMaterialRange`` row group named by
#: the representation record) is 2 on every one of the 7 / 7 / 3 / 3 mesh rows, the two
#: ``material_index`` values are the two mask materials (the shipped pair rows are ``(0, 1)`` apart
#: from two tier C rows the census recorded as ``(1, 0)``), and no range is zero length. A voxel row
#: carries the same 2 when its source used both materials, 1 when it used one, and none on an empty
#: level, so the table is the sum of the per row counts, not this number times the row count.
SHIPPED_RANGE_COUNT = 2

#: How many levels a shipped node stores, by node kind, and the shortest ladder a leaf carries.
#: Measured on the four bakes by ``docs/review/w8_ladder_shape.py``, which reads
#: ``voxel_index_count`` (docs/FORMAT.md 4, the 76 byte node record at offset 72) and splits it by
#: ``child0`` (offset 52, ``0xFFFFFFFF`` for a leaf, docs/FORMAT.md:316):
#:
#: * a leaf stores the ladder of the archetype it draws -- {5: 251, 6: 509, 7: 63, 8: 264, 9: 94}
#:   in tier A, {5: 101, 6: 45} in tier D;
#: * a branch node stores one proxy level in every shipped tier, because ``BAKE_EVIDENCE`` lays one
#:   assembly row per branch;
#: * the value 2 names no shipped span at all, and the spans of all nodes sum to
#:   ``voxel_representation_indices`` (8888 / 5656 / 4039 / 920).
#:
#: This is the node side of the same census whose row side is ``SHIPPED_RANGE_COUNT``. A round of
#: review read the row histogram as a per node claim, so the two are named apart here.
SHIPPED_BRANCH_LEVELS = 1
SHIPPED_LADDER_MIN = 2


def ladder_span_expectation(plan, is_leaf, archetype=None, claims_shared=0):
    # type: (Dict[str, object], bool, Optional[int], int) -> int
    """How many ``voxel_index_count`` a node of this plan has to store, in one place.

    The bake writer lays a leaf's chain as its archetype's ladder and a branch node's chain as its
    proxy levels; ``shared_levels`` rows are then named a second time by one leaf and by the root,
    which adds ``claims_shared`` to whichever node claims them. A caller that wants the shipped
    reading asks for a plan with ``internal_levels == SHIPPED_BRANCH_LEVELS``; the shape assets in
    ``write_shape_asset`` deliberately do not, and that is their point.
    """
    if is_leaf:
        base = int(plan["ladders"][archetype]) if archetype is not None else SHIPPED_LADDER_MIN
    else:
        base = int(plan["internal_levels"])
    return base + int(claims_shared)



def shipped_range_bricks(count: int, start: int = 0) -> List[BrickSpec]:
    """Bricks laid out the way a shipped representation row lays its elements out.

    ``pattern_bricks`` cycles the material index, which is what the hand built fixtures want:
    cycling three materials over four bricks yields three or four runs, and those assets are the
    multi segment material sample (``tests/test_format_synthetic.py`` counts it).  A bake row is
    not that shape.  It is two runs, material 0 then material 1, both non empty, so that
    ``_runs_from_elements`` in the writer turns them into the two ``PackedMaterialRange`` rows the
    shipped table carries.  The bake writer uses it for every mesh row, every middle ladder level
    and every non empty proxy level; the coarsest ladder level is the single range case of
    ``single_range_bricks`` and the root's proxy level carries no bricks at all, which together
    reach the {0, 1, 2} voxel histogram the shipped files carry.  The split moves with ``start`` so
    two rows of one ladder do not share the same element count by accident, which would make a
    range length assertion vacuous.
    """
    if count < SHIPPED_RANGE_COUNT:
        raise ValueError(
            "a row holding %d non empty material ranges needs %d elements, got %d"
            % (SHIPPED_RANGE_COUNT, SHIPPED_RANGE_COUNT, count)
        )
    split = 1 + (int(start) % (count - 1))
    bricks: List[BrickSpec] = []
    for index in range(count):
        position, offsets = BRICK_PATTERNS[(start + index) % len(BRICK_PATTERNS)]
        if offsets is None:
            offsets = full_brick_offsets()
        bricks.append(BrickSpec(position, offsets, material=int(index >= split)))
    return bricks


def single_range_bricks(count: int, start: int = 0) -> List[BrickSpec]:
    """Bricks of a shipped single range voxel row: one run, every brick names material 0.

    Format 5 lets a voxel row keep a single range when its source mesh used one material, and the
    four bakes carry 43 / 20 / 14 / 6 such rows (``docs/review/w6_fixture_shape.md``). The bake
    writer lays the coarsest level of every ladder this way, so the reader's short path -- the
    element range expansion, the per element material column, the mask check -- runs on bake bytes
    and not only on the hand built fixtures. The row is non empty either way: a level that holds
    nothing is the 0 range case, not a 1 range case, and the writer builds that as an empty brick
    list on the root's proxy row instead.
    """
    if count < 1:
        raise ValueError(
            "a row holding 1 non empty material range needs 1 element, got %d" % count
        )
    bricks: List[BrickSpec] = []
    for index in range(count):
        position, offsets = BRICK_PATTERNS[(start + index) % len(BRICK_PATTERNS)]
        if offsets is None:
            offsets = full_brick_offsets()
        bricks.append(BrickSpec(position, offsets, material=0))
    return bricks


def shipped_range_materials(total: int, start: int = 0) -> List[int]:
    """The triangle material list of a shipped shaped mesh row: two runs, ``(0, 1)``."""
    if total < SHIPPED_RANGE_COUNT:
        raise ValueError(
            "a mesh row holding %d non empty material ranges needs %d triangles, got %d"
            % (SHIPPED_RANGE_COUNT, SHIPPED_RANGE_COUNT, total)
        )
    split = 1 + (int(start) % (total - 1))
    return [0] * split + [1] * (total - split)


def rotation_y(angle: float) -> np.ndarray:
    cos = float(np.cos(angle))
    sin = float(np.sin(angle))
    return np.array([[cos, 0.0, sin], [0.0, 1.0, 0.0], [-sin, 0.0, cos]], dtype=np.float64)


def rotation_x(angle: float) -> np.ndarray:
    cos = float(np.cos(angle))
    sin = float(np.sin(angle))
    return np.array([[1.0, 0.0, 0.0], [0.0, cos, -sin], [0.0, sin, cos]], dtype=np.float64)


def make_transform(
    rotation: Sequence[Sequence[float]], scale: Sequence[float], translation: Sequence[float]
) -> np.ndarray:
    """Row major 3x4 local to assembly matrix that acts on column vectors."""
    rot = np.asarray(rotation, dtype=np.float64).reshape(3, 3)
    sca = np.asarray(scale, dtype=np.float64).reshape(3)
    out = np.zeros((3, 4), dtype=np.float32)
    out[:, :3] = rot * sca.reshape(1, 3)
    out[:, 3] = np.asarray(translation, dtype=np.float64).reshape(3)
    return out


def _sphere(points: np.ndarray) -> np.ndarray:
    pts = np.asarray(points, dtype=np.float64)
    center = pts.mean(axis=0)
    radius = float(np.sqrt(((pts - center) ** 2).sum(axis=1)).max()) if len(pts) else 0.0
    return np.array([center[0], center[1], center[2], radius * 1.01], dtype=np.float32)


def _leaf_node(builder: AtreeBuilder, instance: int, mesh_representation: int, voxel_representations: Sequence[int]) -> int:
    points = builder.world_positions(mesh_representation)
    levels = [int(v) for v in voxel_representations]
    # PackedNode::lodError is the error of the node's coarsest representation, so
    # the last entry of the fine to coarse chain. Taking the largest error keeps
    # that true whatever order the levels are listed in.
    lod = max((builder.voxel_specs[level].lod_error for level in levels), default=0.0)
    return builder.add_node(
        instance_index=np.uint32(instance),
        mesh_representation_index=np.uint32(mesh_representation),
        voxel_representations=levels,
        bounds_min=points.min(axis=0),
        bounds_max=points.max(axis=0),
        lod_sphere=_sphere(points),
        lod_error=np.float32(lod),
        mip_level=np.uint32(0),
    )


def write_default_asset(path: str, compress: bool = False, faults=None) -> Dict[str, object]:
    """Write the standard tree: 5 nodes, 2 source meshes, 3 instances, 9 representations.

    ``faults`` is a tests.fixtures.synth_atree.Faults and defaults to none: an
    honest asset's bytes do not depend on the knob machinery existing.
    """
    builder = AtreeBuilder(
        num_tex_coords=4, has_tangents=True, has_vertex_colors=True, faults=faults
    )
    builder.add_material("MAT_BARK_A")
    builder.add_material("MAT_LEAF_CA")
    builder.add_material("MAT_BRANCH_N")

    cube_mesh = builder.add_mesh_representation(
        MeshSpec(CUBE_POSITIONS, CUBE_TRIANGLES, [0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2])
    )
    # Fine to coarse, the order format 5 stores a node's levels in.
    branch_levels = [
        builder.add_voxel_representation(VoxelSpec(0.125, pattern_bricks(4, 3, 4)), space="local"),
        builder.add_voxel_representation(VoxelSpec(0.25, pattern_bricks(3, 3, 2)), space="local"),
        builder.add_voxel_representation(VoxelSpec(0.5, pattern_bricks(2, 3, 0)), space="local"),
    ]
    source_branch = builder.add_group(cube_mesh, branch_levels)

    leaf_mesh = builder.add_mesh_representation(
        MeshSpec(TETRA_POSITIONS, TETRA_TRIANGLES, [2, 2, 1, 1])
    )
    leaf_levels = [
        builder.add_voxel_representation(VoxelSpec(0.2, pattern_bricks(2, 3, 5)), space="local"),
        builder.add_voxel_representation(VoxelSpec(0.4, pattern_bricks(1, 3, 1)), space="local"),
    ]
    source_leaf = builder.add_group(leaf_mesh, leaf_levels)

    # An instance is a placement only: format 5 carries no source index on it, so
    # which representations it draws comes from the leaf nodes that name it.
    instance_a = builder.add_instance(
        make_transform(rotation_y(0.5236), (1.0, 1.3, 0.7), (0.2, 0.0, -0.1))
    )
    instance_b = builder.add_instance(
        make_transform(np.eye(3), (1.0, 1.0, 1.0), (-0.7, 0.15, 0.4))
    )
    instance_c = builder.add_instance(
        make_transform(rotation_x(0.349), (0.9, 0.9, 1.7), (0.45, 0.55, 0.35))
    )
    if (source_branch, source_leaf) != (0, 1):
        raise RuntimeError("unexpected group ordering")

    proxy_root = builder.add_voxel_representation(VoxelSpec(1.0, pattern_bricks(2, 3, 3)), space="assembly")
    proxy_inner = builder.add_voxel_representation(VoxelSpec(0.8, pattern_bricks(1, 3, 6)), space="assembly")

    # Emitted in DFS preorder: 0 root, 1 inner, 2 leaf, 3 leaf, 4 leaf.
    root = builder.add_node(
        child0=np.uint32(1),
        child1=np.uint32(4),
        voxel_representations=[proxy_root],
        parent_lod_error=np.float32(1e10),
    )
    inner = builder.add_node(
        child0=np.uint32(2),
        child1=np.uint32(3),
        voxel_representations=[proxy_inner],
        parent_lod_error=np.float32(1e10),
    )
    leaf_a = _leaf_node(builder, instance_a, cube_mesh, branch_levels)
    leaf_b = _leaf_node(builder, instance_b, cube_mesh, branch_levels)
    leaf_c = _leaf_node(builder, instance_c, leaf_mesh, leaf_levels)
    if (root, inner, leaf_a, leaf_b, leaf_c) != (0, 1, 2, 3, 4):
        raise RuntimeError("nodes were not emitted in DFS preorder")

    # Ownership is only knowable once the leaves exist: v5 has no source index on an
    # instance, so the leaf nodes that name it are what says what it draws.
    for instance, mesh, levels in (
        (instance_a, cube_mesh, branch_levels),
        (instance_b, cube_mesh, branch_levels),
        (instance_c, leaf_mesh, leaf_levels),
    ):
        uses = builder.representations_of_instance(instance)
        if uses["mesh_representations"] != [mesh]:
            raise RuntimeError("instance %d does not resolve to one mesh representation" % instance)
        if sorted(uses["voxel_representations"]) != sorted(int(v) for v in levels):
            raise RuntimeError("instance %d does not resolve to its voxel levels" % instance)

    all_points = np.concatenate(
        [builder.world_positions(rep) for rep in range(len(builder.mesh_specs))], axis=0
    )
    for node, children in ((inner, (leaf_a, leaf_b)), (root, (inner, leaf_c))):
        spec = builder.nodes[node]
        spec["bounds_min"] = all_points.min(axis=0)
        spec["bounds_max"] = all_points.max(axis=0)
        spec["lod_sphere"] = _sphere(all_points)
        spec["lod_error"] = np.float32(
            max(builder.voxel_specs[int(v)].lod_error for v in spec["voxel_representations"])
        )
        spec["mip_level"] = np.uint32(1 + max(int(builder.nodes[child]["mip_level"]) for child in children))
    for leaf in (leaf_a, leaf_b, leaf_c):
        builder.nodes[leaf]["parent_lod_error"] = np.float32(builder.nodes[leaf]["lod_error"]) * np.float32(4.0)

    manifest = builder.write(path, compress=compress)
    manifest["name"] = "tiny_tree"
    return manifest


def write_torture_asset(path: str, compress: bool = False) -> Dict[str, object]:
    """Write an asset whose only purpose is to stress the packed brick layout."""
    builder = AtreeBuilder(num_tex_coords=2, has_tangents=True, has_vertex_colors=False)
    builder.add_material("MAT_TORTURE")
    builder.add_material("MAT_OTHER")

    mesh = builder.add_mesh_representation(
        MeshSpec(TETRA_POSITIONS, TETRA_TRIANGLES, [0, 0, 1, 1])
    )
    blocks: List[BrickSpec] = []
    for bx in range(1, 5):
        for by in range(1, 5):
            for bz in range(1, 5):
                blocks.append(
                    BrickSpec(
                        (bx - 2, by - 2, bz - 2),
                        ((0, 0, 0), (bx - 1, by - 1, bz - 1)),
                        material=(bx + by + bz) % 2,
                    )
                )
    edges = [
        BrickSpec((0, 0, 0), full_brick_offsets(), material=0),
        BrickSpec((-1, -1, -1), ((0, 0, 0), (3, 3, 3)), material=1),
        BrickSpec((0, 128, 0), ((1, 0, 0),), material=0),
        BrickSpec((0, -129, 0), ((0, 1, 0),), material=1),
        BrickSpec((0, 300, -300), ((2, 2, 2),), material=0),
        BrickSpec((-262144, 262143, -262144), ((0, 0, 0),), material=1),
        BrickSpec((262143, -262144, 0), ((3, 3, 3),), material=0),
        BrickSpec((-262144, -262144, 262143), ((1, 2, 3),), material=1),
    ]
    fine = builder.add_voxel_representation(VoxelSpec(0.0625, blocks), space="local")
    coarse = builder.add_voxel_representation(VoxelSpec(0.5, edges), space="local")
    proxy = builder.add_voxel_representation(
        VoxelSpec(1.0, [BrickSpec((4, -5, 6), ((0, 0, 0), (1, 1, 1)), material=1)]),
        space="assembly",
    )
    # fine to coarse, as format 5 stores the chain
    builder.add_group(mesh, [fine, coarse])

    instance_a = builder.add_instance(
        make_transform(rotation_y(1.0), (2.0, 0.5, 1.0), (0.0, 0.0, 0.0))
    )
    instance_b = builder.add_instance(
        make_transform(np.eye(3), (1.0, 1.0, 1.0), (0.02, 0.03, 0.01))
    )

    root = builder.add_node(
        child0=np.uint32(1),
        child1=np.uint32(2),
        voxel_representations=[proxy],
        parent_lod_error=np.float32(1e10),
        bounds_min=np.array([-2.0, -2.0, -2.0], dtype=np.float32),
        bounds_max=np.array([2.0, 2.0, 2.0], dtype=np.float32),
        lod_sphere=np.array([0.0, 0.0, 0.0, 4.0], dtype=np.float32),
        lod_error=np.float32(1.0),
        mip_level=np.uint32(1),
    )
    leaf_a = _leaf_node(builder, instance_a, mesh, [fine, coarse])
    leaf_b = _leaf_node(builder, instance_b, mesh, [fine, coarse])
    if (root, leaf_a, leaf_b) != (0, 1, 2):
        raise RuntimeError("torture nodes are out of order")

    manifest = builder.write(path, compress=compress)
    manifest["name"] = "brick_torture"
    return manifest


# -----------------------------------------------------------------------------
# rejection gate assets
#
# The three writers below exist so a reader test can be handed a file that is
# provably the case it means to check. Each one asserts on its own manifest before
# returning it, so a broken knob or a moved layout fails at the writer rather than
# turning into "the reader accepted a corrupt asset" in someone else's suite.
# -----------------------------------------------------------------------------

#: Every knob of write_fault_asset, grouped by which writer builds it. The groups come from
#: the fixture's own tables (``synth_atree.BYTE_FAULTS`` and ``Faults.REFERENCE_KINDS``), so
#: adding a row to FAULT_EXPECTATIONS without wiring a writer fails the self check rather
#: than quietly producing an honest file under a fault name.
TIE_ENDS = {"coarse_tie": "coarse", "fine_tie": "fine", "both_ties": "both", "tie_stable_order": "both"}
HEADER_FAULT_KINDS = tuple(
    kind for kind in BYTE_FAULTS
    if kind not in Faults.REFERENCE_KINDS and kind != "descending_chain"
)
CHAIN_FAULT_KINDS = ("descending_chain",)
REFERENCE_FAULT_KINDS = tuple(kind for kind in Faults.REFERENCE_KINDS)
# Two reference rows are tree shapes rather than lane edits, because the defect is a row
# that no node reaches or one that two nodes reach with different transforms.
MODEL_SHAPE_KINDS = ("unreferenced_representation", "space_claim_conflict")
TIE_FAULT_KINDS = tuple(TIE_ENDS) + ("internal_coarse_tie",)
SHAPE_FAULT_KINDS = ("internal_two_levels", "internal_no_levels", "single_instance_no_internal")
BAKE_FAULT_KINDS = ("bake_interleaved", "meshes_first")
BYTE_FAULT_KINDS = HEADER_FAULT_KINDS + CHAIN_FAULT_KINDS + REFERENCE_FAULT_KINDS
#: Every kind write_fault_asset dispatches, in one place so a missing branch is visible.
FAULT_KINDS_BY_WRITER = {
    "header": HEADER_FAULT_KINDS,
    "chain": CHAIN_FAULT_KINDS,
    "reference": REFERENCE_FAULT_KINDS,
    "model shape": MODEL_SHAPE_KINDS,
    "tie": TIE_FAULT_KINDS,
    "tree shape": SHAPE_FAULT_KINDS,
}


def write_tie_asset(
    path: str, end: str = "coarse", swap: bool = False, compress: bool = False
) -> Dict[str, object]:
    """A leaf whose voxel ladder contains steps of equal lod_error.

    ``end`` picks where the equal steps sit:

    ``"coarse"``  0.125, 0.5, 1.0, 1.0   the end a bake knob duplicates, because
                                          ``BAKE_EVIDENCE`` shows no shipped v5 asset
                                          repeating a step at either end
    ``"fine"``    0.125, 0.125, 0.5      legal, and never measured in the shipped trees
    ``"both"``    0.125, 0.125, 0.5, 1.0, 1.0

    ``swap`` lists the tied pair to add_node in the opposite order to the order the
    representations were created. The writer's sort is stable, so the stored order follows
    the caller, which means the two files differ in their chain bytes while both are
    legal. That is the whole content of the tie rule being positional: a reader that
    answers "smallest LOD number wins" from the stored order gets the other representation on
    the swapped file, and a reader that quietly ranks by representation index does not notice.

    ``manifest["tie_case"]`` states the expected winner per tie group.
    """
    if end not in ("coarse", "fine", "both"):
        raise ValueError("tie end must be coarse, fine or both, got %r" % (end,))
    builder = AtreeBuilder(num_tex_coords=2, has_tangents=True, has_vertex_colors=False)
    builder.add_material("MAT_TIE")
    builder.add_material("MAT_OTHER")
    mesh = builder.add_mesh_representation(MeshSpec(TETRA_POSITIONS, TETRA_TRIANGLES, [0, 0, 1, 1]))

    # Errors are the voxel size, so an equal pair is two representations at the same size.
    # Only the rows this end needs are created: a row no node names is a file core.model
    # refuses (docs/FORMAT.md 7), and a tie control has to be an acceptable file. Each row is
    # created in ladder order, which makes the representation index the natural LOD number and
    # leaves ``swap`` the only way to break that coincidence.
    specs = {
        "fine_a": (0.125, (2, 1, 0)),
        "fine_b": (0.125, (2, 1, 2)),
        "mid": (0.5, (1, 1, 4)),
        "top_a": (1.0, (1, 1, 6)),
        "top_b": (1.0, (3, 1, 3)),
    }
    if end == "coarse":
        names, pairs = ["fine_a", "mid", "top_a", "top_b"], [("top_a", "top_b")]
    elif end == "fine":
        names, pairs = ["fine_a", "fine_b", "mid"], [("fine_a", "fine_b")]
    else:
        names, pairs = ["fine_a", "fine_b", "mid", "top_a", "top_b"], [
            ("fine_a", "fine_b"), ("top_a", "top_b")
        ]
    made = {
        name: builder.add_voxel_representation(
            VoxelSpec(specs[name][0], pattern_bricks(*specs[name][1])), space="local"
        )
        for name in names
    }
    ladder = [made[name] for name in names]
    if swap:
        for low, high in pairs:
            first, second = ladder.index(made[low]), ladder.index(made[high])
            ladder[first], ladder[second] = ladder[second], ladder[first]
    builder.add_group(mesh, list(ladder))

    instance = builder.add_instance(make_transform(rotation_y(0.4), (1.0, 1.2, 0.9), (0.1, 0.0, 0.0)))
    proxy = builder.add_voxel_representation(
        VoxelSpec(2.0, [BrickSpec((0, 0, 0), ((0, 0, 0), (3, 3, 3)), material=0)]), space="assembly"
    )
    root = builder.add_node(
        child0=np.uint32(1),
        child1=np.uint32(K_INVALID_INDEX),
        voxel_representations=[proxy],
        parent_lod_error=np.float32(1e10),
        bounds_min=np.array([-2.0, -2.0, -2.0], dtype=np.float32),
        bounds_max=np.array([2.0, 2.0, 2.0], dtype=np.float32),
        lod_sphere=np.array([0.0, 0.0, 0.0, 4.0], dtype=np.float32),
        lod_error=np.float32(2.0),
        mip_level=np.uint32(1),
    )
    leaf = _leaf_node(builder, instance, mesh, list(ladder))
    if (root, leaf) != (0, 1):
        raise RuntimeError("tie asset nodes are out of order")
    builder.nodes[root]["child0"] = np.uint32(leaf)

    manifest = builder.write(path, compress=compress)
    # A tie control must be a file a reader accepts, and core.model refuses any representation
    # row no node names ("... is not referenced by any node, so its space is unknown"), so ask
    # the fixture's own projection which rows have users before letting the file out.
    orphans = [
        row["representation_index"]
        for row in projection_representation_table(manifest)
        if not row["users"]
    ]
    if orphans:
        raise RuntimeError(
            "tie asset leaves rows %s unreferenced, which core.model refuses as an unknown space"
            % orphans
        )
    record = manifest["chain_evidence"][leaf]
    expected_groups = 2 if end == "both" else 1
    groups = record["tie_groups"]
    if len(groups) != expected_groups:
        raise RuntimeError("tie asset has %d tie groups, expected %d" % (len(groups), expected_groups))
    if not record["monotonic"]:
        raise RuntimeError("tie asset chain is not non-decreasing: %s" % record["lod_errors"])
    for group in groups:
        # The rule under test, asserted against this file rather than described:
        # earliest stored entry of an equal error run is the winner, and it is the
        # entry the caller listed first, because the writer's sort is stable.
        requested = group["requested_positions"]
        first = min(requested.values())
        winner = [rep for rep, position in requested.items() if position == first]
        if len(winner) != 1 or group["winner_representation"] != winner[0]:
            raise RuntimeError("tie group does not rank by smallest LOD number: %s" % group)
        if group["positions"][0] != group["winner_lod_number"]:
            raise RuntimeError("tie winner is not the earliest stored entry: %s" % group)
    if swap:
        # With the pair listed the other way round the winner is the representation created
        # second, so a ranker keyed on representation index is provably wrong here.
        for group in manifest["chain_evidence"][leaf]["tie_groups"]:
            if group["winner_representation"] != max(group["representations"]):
                raise RuntimeError("swapped tie winner is not the higher representation index: %s" % group)
    else:
        for group in manifest["chain_evidence"][leaf]["tie_groups"]:
            if group["winner_representation"] != min(group["representations"]):
                raise RuntimeError("tie winner is not the lower representation index: %s" % group)
    manifest["name"] = "tie_%s%s" % (end, "_swapped" if swap else "")
    manifest["tie_case"] = {
        "end": end,
        "swap": bool(swap),
        "leaf_node": leaf,
        "ladder": [int(v) for v in ladder],
        "chain": list(record["written"]),
        "lod_errors": list(record["lod_errors"]),
        "finest_representation": record["finest_representation"],
        "coarsest_representation": record["coarsest_representation"],
        "tie_groups": groups,
        "rule": "the coarsest/finest of an equal error run is its earliest stored entry",
    }
    return manifest


def write_shape_asset(
    path: str, internal_levels: int = 1, only_leaf: bool = False, compress: bool = False,
    internal_tie: bool = False
) -> Dict[str, object]:
    """A tree whose internal node does not carry exactly one voxel level.

    Every shipped v5 asset has exactly one assembly space proxy on each internal node and at
    least one level plus a mesh on each leaf, which ``synth_atree.asset_layout`` measures as an
    empty ``empty_spans``, ``mesh_in_span`` and ``claim_conflicts`` on all four files. Nothing in
    FORMAT.md section 7 requires that, so these are legal shapes a reader
    that assumes them breaks on:

    ``internal_levels=0``  the root names no voxel level at all, so its
                           ``voxel_index_count`` is zero and its chain span is empty
    ``internal_levels=2``  the root names two levels, whose errors must still be
                           non-decreasing, so a reader that reads one entry and stops
                           silently drops a level
    ``only_leaf=True``     a single node tree: no internal node, one instance, the root
                           is the leaf

    ``internal_tie=True`` or ``"swapped"``  the two coarsest proxies share one ``lod_error``, so
                           the tie ruling has an answer on an internal node span and not only on a
                           leaf. ``True`` lists the pair to the node in creation order,
                           ``"swapped"`` in the opposite order, which is what separates "the first
                           row of the run" from "the smallest LOD index" on a branch node. Needs
                           ``internal_levels`` of 2 or more, because a span of one row has no pair
                           to tie and the caller would be handed a file that proves nothing.

    ``manifest["shape_case"]`` states what the file claims to be, including the stored and
    requested order of the root span and its tie groups.
    """
    if internal_levels not in (0, 1, 2, 3):
        raise ValueError("internal_levels must be 0, 1, 2 or 3, got %d" % internal_levels)
    if only_leaf:
        # A leaf only tree has no internal node to carry levels. The default of 1 is
        # dropped rather than rejected, because only_leaf is how the caller says so.
        if internal_levels not in (0, 1):
            raise ValueError("only_leaf has no internal node, so internal_levels must be 0")
        internal_levels = 0
    builder = AtreeBuilder(num_tex_coords=2, has_tangents=True, has_vertex_colors=False)
    builder.add_material("MAT_SHAPE")
    builder.add_material("MAT_OTHER")
    mesh = builder.add_mesh_representation(MeshSpec(CUBE_POSITIONS, CUBE_TRIANGLES, [0] * 8 + [1] * 4))
    levels = [
        builder.add_voxel_representation(VoxelSpec(0.25, pattern_bricks(2, 2, 0)), space="local"),
        builder.add_voxel_representation(VoxelSpec(0.5, pattern_bricks(1, 2, 3)), space="local"),
    ]
    builder.add_group(mesh, list(levels))

    if internal_tie and internal_levels < 2:
        raise ValueError(
            "internal_tie needs two proxies to tie, got internal_levels=%d" % internal_levels
        )
    if internal_tie not in (False, True, "created", "swapped"):
        raise ValueError(
            "internal_tie must be false, true or \"swapped\", got %r" % (internal_tie,)
        )
    proxy_errors = [1.0 + 2.0 * step for step in range(internal_levels)]
    if internal_tie:
        # The later row takes the earlier value, so the span stays non-decreasing and the only
        # ambiguity left is which of the two rows an end of ladder picks.
        proxy_errors[-1] = proxy_errors[-2]
    proxies = [
        builder.add_voxel_representation(
            VoxelSpec(proxy_errors[step], [BrickSpec((step, -step, 0), ((0, 0, 0), (2, 2, 2)), material=step % 2)]),
            space="assembly",
        )
        for step in range(internal_levels)
    ]
    # ``swapped`` hands the tied pair to the node in descending id order. The writer's sort is
    # stable and the two errors are equal, so the stored span keeps that order: the first row of
    # the run is then the larger id, which is exactly where "first row wins" and "smallest LOD
    # index wins" give different answers on a branch node's own ladder.
    root_chain = list(proxies)
    if internal_tie == "swapped":
        root_chain[-2], root_chain[-1] = root_chain[-1], root_chain[-2]
    instance = builder.add_instance(make_transform(rotation_y(0.25), (1.0, 1.1, 1.0), (0.0, 0.1, 0.0)))
    if only_leaf:
        root = _leaf_node(builder, instance, mesh, list(levels))
        if root != 0:
            raise RuntimeError("a leaf only tree is one node, index 0")
        leaf = root
    else:
        root = builder.add_node(
            child0=np.uint32(1),
            child1=np.uint32(K_INVALID_INDEX),
            voxel_representations=list(root_chain),
            parent_lod_error=np.float32(1e10),
            bounds_min=np.array([-2.0, -2.0, -2.0], dtype=np.float32),
            bounds_max=np.array([2.0, 2.0, 2.0], dtype=np.float32),
            lod_sphere=np.array([0.0, 0.0, 0.0, 4.0], dtype=np.float32),
            lod_error=np.float32(
                max(float(builder.voxel_specs[row].lod_error) for row in proxies) if proxies else 0.0
            ),
            mip_level=np.uint32(1),
        )
        leaf = _leaf_node(builder, instance, mesh, list(levels))
        if (root, leaf) != (0, 1):
            raise RuntimeError("shape asset nodes are out of order")
        builder.nodes[root]["child0"] = np.uint32(leaf)

    manifest = builder.write(path, compress=compress)
    root_record = manifest["chain_evidence"][root]
    leaf_record = manifest["chain_evidence"][leaf]
    if not only_leaf and len(root_record["written"]) != internal_levels:
        raise RuntimeError(
            "internal node carries %d levels, expected %d" % (len(root_record["written"]), internal_levels)
        )
    if not root_record["monotonic"] or not leaf_record["monotonic"]:
        raise RuntimeError("shape asset chains are not non-decreasing")
    if only_leaf:
        if int(manifest["counts"]["instances"]) != 1 or int(manifest["counts"]["nodes"]) != 1:
            raise RuntimeError("the leaf only tree is not one instance and one node")
        if manifest["nodes"][leaf]["mesh_representation_index"] == int(K_INVALID_INDEX):
            raise RuntimeError("the leaf only tree lost its mesh representation")
    mesh_lane = manifest["nodes"][root]["mesh_representation_index"]
    if not only_leaf and mesh_lane != int(K_INVALID_INDEX):
        raise RuntimeError("the internal node names a mesh representation")
    tie_word = (
        None
        if not internal_tie
        else ("created" if internal_tie is True else str(internal_tie))
    )
    manifest["name"] = (
        "shape_leaf_only"
        if only_leaf
        else "shape_internal_%d%s"
        % (internal_levels, "" if tie_word is None else "_tie_" + tie_word)
    )
    manifest["shape_case"] = {
        "internal_levels": int(internal_levels),
        "only_leaf": bool(only_leaf),
        "root_node": root,
        "leaf_node": leaf,
        "root_chain": list(root_record["written"]),
        "root_requested_chain": list(root_record["requested"]),
        "root_lod_errors": list(root_record["lod_errors"]),
        "leaf_chain": list(leaf_record["written"]),
        "leaf_lod_errors": list(leaf_record["lod_errors"]),
        "node_count": int(manifest["counts"]["nodes"]),
        "instance_count": int(manifest["counts"]["instances"]),
        "root_mesh_index": int(mesh_lane),
        "internal_tie": bool(internal_tie),
        "internal_tie_order": tie_word,
        "internal_tie_groups": list(root_record["tie_groups"]),
        "internal_tied": bool(root_record["tied"]),
        "shipped_invariant": "every internal node carries exactly one voxel level",
    }
    if internal_tie:
        if not root_record["tied"]:
            raise RuntimeError("internal_tie wrote a root span with no tie group")
        if len(root_record["written"]) != internal_levels:
            raise RuntimeError(
                "the tied root span holds %d rows, expected %d" % (len(root_record["written"]), internal_levels)
            )
        if leaf_record["tied"]:
            raise RuntimeError("the leaf chain took the tie as well, so the asset proves nothing")
        groups = list(root_record["tie_groups"])
        if len(groups) != 1 or len(groups[0]["representations"]) != 2:
            raise RuntimeError("internal_tie wrote %s, expected one pair" % (groups,))
        stored = [int(v) for v in root_record["written"]]
        if internal_tie == "swapped":
            # The pair has to stay in the caller's descending id order, or the asset is the
            # created order again and the two rulings agree instead of disagreeing.
            if not stored[-2] > stored[-1]:
                raise RuntimeError("the swapped tie stored %s, expected the larger id first" % (stored,))
        elif not stored[-2] < stored[-1]:
            raise RuntimeError("the created tie stored %s, expected the smaller id first" % (stored,))
    elif root_record["tied"]:
        raise RuntimeError("internal_tie was not asked for and the root span ties anyway")
    return manifest


# -----------------------------------------------------------------------------
# the shape the current bake actually writes
#
# The shipped representation array is not laid out "all the meshes then all the levels": an
# archetype writes its mesh row, then its voxel levels fine to coarse, then the next
# archetype's mesh row opens, and the internal node proxies are appended after every archetype
# ladder. That is what the bytes of the four v5 files say (measured with
# ``synth_atree.asset_layout``, which groups the leaves by the exact mesh row and span they
# name), and it makes the mesh rows non contiguous (asset A: rows 0, 8, 15, 22, 28, 34, 40),
# makes ``mesh_index == span[0] - 1`` a build artefact rather than a format law, and makes a
# leaf's reply list end on a row whose error is 0.0 while the span before it rose. None
# of the three is expressible with the older writers, which add one mesh and then its
# levels in the order the caller listed them and put the proxies wherever the tree walk
# reached them, so a test of the rules that depend on those shapes could not be written.
# -----------------------------------------------------------------------------

#: The four shipped assets, measured from their own bytes by ``synth_atree.asset_layout``, which
#: is the same census the bake plan reproduces. Archetype order here is mesh row order, because
#: that is the order the bake lays the ladder block out in: ``mesh_rows[i]`` is archetype i's mesh
#: row, ``ladders[i]`` how many voxel levels that archetype has, ``leaves[i]`` how many leaf nodes
#: draw it, and ``runs[i]`` which of ``BAKE_LADDER_RUNS`` its ``lod_error`` values are. The next
#: four numbers are the counts the container carries and the row the assembly proxies start at;
#: the rest is the stage 6 and ladder-order census, which says no shipped bake reaches a
#: representation off the table, none has a row a leaf and an internal node both claim, and none
#: has a ladder that repeats an error.
#:
#: The node counts are 2367, 1579, 1240 and 296, so the four files together are 5482 nodes and
#: not one of them ties. An earlier round of this table quoted counts from the pre-v5 bakes; the
#: numbers below are the current bytes, and ``verify_bake_evidence`` re-measures them.
BAKE_EVIDENCE = {
    "A": {
        "mesh_rows": [0, 8, 15, 22, 28, 34, 40],
        "ladders": [7, 6, 6, 5, 5, 5, 4],
        "leaves": [94, 97, 167, 63, 260, 249, 251],
        "runs": [0, 1, 2, 3, 4, 5, 6],
        "nodes": 2367,
        "representations": 1231,
        "voxel_representation_indices": 7292,
        "instances": 1181,
        "voxel_rows": 1224,
        "internal_first_row": 45,
        # No shipped v5 ladder repeats an error, so the tie census of the bytes is empty and a
        # replica has to reach a tie by knob, never by these values.
        "tied_archetypes": [],
        "tied_nodes": 0,
        "rule_split_nodes": 0,
        "claim_conflicts": 0,
        "span_entries_out_of_range": 0,
        # Item 5, counted over the leaf nodes of this asset. Every leaf reply list is
        # its span with the mesh row appended after the last level, and that row carries
        # no lod_error of the ladder, so all of them fall at the appended row and none
        # of them carries a mesh row indexing past its own span.
        "reply_lists": 1181,
        "monotonic_reply_lists": 0,
        "nonmonotonic_reply_lists": 1181,
        "reply_lists_mesh_tail": 1181,
        "reply_lists_mesh_last_by_index": 0,
    },
    "B": {
        "mesh_rows": [0, 8, 15, 22, 28, 34, 40],
        "ladders": [7, 6, 6, 5, 5, 5, 4],
        "leaves": [1, 58, 114, 1, 209, 204, 200],
        "runs": [0, 1, 2, 3, 4, 5, 6],
        "nodes": 1579,
        "representations": 837,
        "voxel_representation_indices": 4701,
        "instances": 787,
        "voxel_rows": 830,
        "internal_first_row": 45,
        "tied_archetypes": [],
        "tied_nodes": 0,
        "rule_split_nodes": 0,
        "claim_conflicts": 0,
        "span_entries_out_of_range": 0,
        # Item 5, counted over the leaf nodes of this asset. Every leaf reply list is
        # its span with the mesh row appended after the last level, and that row carries
        # no lod_error of the ladder, so all of them fall at the appended row and none
        # of them carries a mesh row indexing past its own span.
        "reply_lists": 787,
        "monotonic_reply_lists": 0,
        "nonmonotonic_reply_lists": 787,
        "reply_lists_mesh_tail": 787,
        "reply_lists_mesh_last_by_index": 0,
    },
    "C": {
        "mesh_rows": [0, 6, 12],
        "ladders": [5, 5, 4],
        "leaves": [68, 264, 286],
        "runs": [4, 5, 6],
        "nodes": 1240,
        "representations": 639,
        "voxel_representation_indices": 3426,
        "instances": 618,
        "voxel_rows": 636,
        "internal_first_row": 17,
        "tied_archetypes": [],
        "tied_nodes": 0,
        "rule_split_nodes": 0,
        "claim_conflicts": 0,
        "span_entries_out_of_range": 0,
        # Item 5, counted over the leaf nodes of this asset. Every leaf reply list is
        # its span with the mesh row appended after the last level, and that row carries
        # no lod_error of the ladder, so all of them fall at the appended row and none
        # of them carries a mesh row indexing past its own span.
        "reply_lists": 618,
        "monotonic_reply_lists": 0,
        "nonmonotonic_reply_lists": 618,
        "reply_lists_mesh_tail": 618,
        "reply_lists_mesh_last_by_index": 0,
    },
    "D": {
        "mesh_rows": [0, 6, 12],
        "ladders": [5, 5, 4],
        "leaves": [18, 27, 101],
        "runs": [4, 5, 6],
        "nodes": 296,
        "representations": 167,
        "voxel_representation_indices": 779,
        "instances": 146,
        "voxel_rows": 164,
        "internal_first_row": 17,
        "tied_archetypes": [],
        "tied_nodes": 0,
        "rule_split_nodes": 0,
        "claim_conflicts": 0,
        "span_entries_out_of_range": 0,
        # Item 5, counted over the leaf nodes of this asset. Every leaf reply list is
        # its span with the mesh row appended after the last level, and that row carries
        # no lod_error of the ladder, so all of them fall at the appended row and none
        # of them carries a mesh row indexing past its own span.
        "reply_lists": 146,
        "monotonic_reply_lists": 0,
        "nonmonotonic_reply_lists": 146,
        "reply_lists_mesh_tail": 146,
        "reply_lists_mesh_last_by_index": 0,
    },
}

#: The seven distinct ``lod_error`` runs the four shipped assets share, in the order the mesh
#: rows of asset A meet them. The values are what the container stores, read back as float32 and
#: written here in the shortest decimal that lands on the same 32 bit value, so the bake and the
#: bytes agree lane for lane. The bake uses one run per archetype, so an asset with seven
#: archetypes states all seven (A, B) and one with three states the last three (C, D).
#:
#: Every run strictly increases: measured over the 2361 ladders of the four shipped v5 files, no
#: two levels of any node carry the same ``lod_error``, so ``tied_nodes`` is 0 and
#: ``voxel_rule_split_nodes`` is 0 for all four. A tie is therefore not a shape a v5 bake
#: reproduces from these numbers; it is a shape only ``tie_end`` and ``tie_archetypes`` create,
#: which is the opposite of what the bake used to carry and the reason the tie assets state the
#: duplicated error out loud instead of inheriting it.
BAKE_LADDER_RUNS = (
    (0.0017952957, 0.0028212904, 0.004631117, 0.007842865, 0.013815592, 0.025528468, 0.049613),
    (0.0017663799, 0.0027736237, 0.0045481585, 0.007697503, 0.013528093, 0.024909426),
    (0.0017860329, 0.002802588, 0.0045949942, 0.007767843, 0.013648, 0.025145704),
    (0.001835112, 0.0028722682, 0.0046830215, 0.007869918, 0.013800253),
    (0.0017405418, 0.0027318092, 0.0044803526, 0.007594429, 0.0133917425),
    (0.0017571391, 0.0027592767, 0.004524887, 0.007655571, 0.013538456),
    (0.0016271609, 0.002556709, 0.004200942, 0.0071243485),
)


def bake_evidence_kwargs(tag: str) -> Dict[str, object]:
    # type: (str) -> Dict[str, object]
    """The ``write_bake_asset`` call that reproduces a shipped asset's layout, offline.

    A caller gets ``archetypes``, ``ladders``, ``leaves``, ``internal_levels``, ``interleave`` and the
    per archetype ``ladder_errors``, all read out of ``BAKE_EVIDENCE`` and ``BAKE_LADDER_RUNS``. No tie
    knob appears, because the shipped files hold no tie to reproduce: every measured run strictly
    increases, so a bake of these numbers writes the ladder order the bytes show and a test that
    wants equal steps has to ask for one.
    """
    evidence = BAKE_EVIDENCE[tag]
    return {
        "archetypes": len(evidence["ladders"]),
        "ladders": list(evidence["ladders"]),
        "leaves": list(evidence["leaves"]),
        "internal_levels": 1,
        "interleave": "bake_interleaved",
        "ladder_errors": [list(BAKE_LADDER_RUNS[i]) for i in evidence["runs"]],
    }


#: The keywords the bake vocabulary retired, each mapped to the word that replaced it.
#: ``write_bake_asset`` ends in ``**kw`` and read none of it, so a caller who still typed the old
#: word got a knob that was silently dropped: ``write_bake_asset(path, parts=2)`` wrote the
#: seven archetype default while the caller believed they had asked for two, and the manifest they
#: then read contradicted the call that produced it. Commit 4f04dce deleted the writer's
#: ``NAME_SPELLING`` switch with the ruling that a retired word kept alive in the writer is a
#: compat branch, and a keyword that vanishes without effect is that branch in its quietest form.
#: So the table works the way ``synth_atree.RETIRED_SPACE_TOKENS`` works for space words: the
#: retired spelling is not accepted and not ignored, it reaches a sentence naming the live word.
#: Only the keys are exempt from the gate -- renaming one deletes a refusal -- and the sentence
#: below that names them is a claim the reader can check.
RETIRED_BAKE_KWARGS = {
    "parts": "archetypes",
    "part": "archetype",
    "part_rows": "archetype_rows",
    "parts_asked": "archetypes_asked",
    "errors_per_part": "errors_per_archetype",
    "part_of_leaf": "archetype_of_leaf",
    "part_of_mesh": "archetype_of_mesh",
    "tie_parts": "tie_archetypes",
    "tied_parts": "tied_archetypes",
}


def reject_bake_kwargs(writer, kw):
    # type: (object, Dict[str, object]) -> None
    """Refuse every keyword ``writer`` does not hold, and name the live word for a retired one.

    ``_bake_builder`` states the rule this enforces across the file: an unexpected key is a
    failure rather than a silently dropped argument. The live list comes off the signature rather
    than being copied out of it, because a copied list is a second place to remember. A retired
    spelling is reported apart from an ordinary typo because the caller needs the new word, not a
    dump of every parameter they did not mistype.
    """
    if not kw:
        return
    retired = sorted(name for name in kw if name in RETIRED_BAKE_KWARGS)
    if retired:
        raise ValueError(
            "%s no longer takes %s: the grouping word is retired and the knob is %s "
            "(NAMING.md P3)" % (writer.__name__, retired,
                                [RETIRED_BAKE_KWARGS[name] for name in retired]))
    live = [name for name, param in inspect.signature(writer).parameters.items()
            if param.kind is not inspect.Parameter.VAR_KEYWORD]
    unknown = sorted(set(kw) - set(live))
    if unknown:
        raise ValueError("%s takes %s, got %s" % (writer.__name__, live, unknown))


def _comparable(value):
    # type: (object) -> list
    """A list for a field that may be a list, a tuple, an int or ``None``."""
    if value is None or isinstance(value, (int, float, str)):
        return [value]
    return list(value)


def _ladder_run_index(values):
    # type: (Sequence[float]) -> Optional[int]
    """Which published ``BAKE_LADDER_RUNS`` entry a measured span holds, or ``None``.

    The values are compared as the container stores them, so a decimal in this module that lands
    on the same float32 as the asset's value counts as the same run.
    """
    got = [float(np.float32(v)) for v in values]
    for index, run in enumerate(BAKE_LADDER_RUNS):
        if [float(np.float32(v)) for v in run] == got:
            return index
    return None


def verify_bake_evidence(out_dir=None, assets_dir=None, write_replicas=True):
    # type: (Optional[str], Optional[str], bool) -> Dict[str, object]
    """Check ``BAKE_EVIDENCE`` against the bytes, and the replica against the evidence.

    Two halves, and only one needs the shipped assets:

    ``measured``  ``synth_atree.asset_layout`` on each shipped file, compared field by field to
    the published row above. Absent files are reported as ``missing``, never as a pass, so a
    machine without the assets still learns which claims went unproven.

    ``replica``  ``write_bake_asset`` on ``bake_evidence_kwargs(tag)`` and the same census over
    the file it wrote. This is the half that proves the writer can state the bake's shape: the
    mesh rows, the row the proxies start at, the archetypes that tie and the number of nodes that
    tie all have to come out as the shipped asset reports them, from the published numbers alone.
    The three counts that read off the tree shape -- ``nodes``, ``representations``,
    ``voxel_representation_indices`` -- are compared against their replica derivation instead:
    ``_emit_binary_tree`` lays a full binary tree with one internal node per pair of children,
    while the shipped BVHs keep a handful of single-child interior nodes (tier D: 150 branch nodes
    for 146 leaves), which is a fact about their bake, not about the format. What still has to
    hold is the arithmetic between the two: every extra shipped branch node adds itself once to
    each of the three counts, and a drift that is not that difference means the per-kind shape
    law moved. The shipped absolutes stay published in ``evidence`` for the measured half.

    Replicas go to ``out_dir/replica`` so they do not join the asset census of the caller's
    directory. Raises when a published number is wrong; returns the rows so a caller can print them.
    """
    try:
        from tests.fixtures.synth_atree import asset_layout, assets_dir as _assets_dir
    except ImportError:
        from synth_atree import asset_layout, assets_dir as _assets_dir  # type: ignore

    base = _assets_dir(assets_dir)
    fields = (
        "mesh_rows", "ladders", "leaves", "nodes", "representations",
        "voxel_representation_indices", "instances", "internal_first_row",
    )
    rows: Dict[str, object] = {}
    problems: List[str] = []
    out_root = os.path.join(out_dir or tempfile.mkdtemp(prefix="atree_replicas_"), "replica")
    if write_replicas:
        os.makedirs(out_root, exist_ok=True)
    for tag in sorted(BAKE_EVIDENCE):
        evidence = BAKE_EVIDENCE[tag]
        path = os.path.join(base, "Tree_Yoshino_Cherry_01_%s.atree" % tag)
        row: Dict[str, object] = {"evidence": dict(evidence)}
        if os.path.isfile(path):
            real = asset_layout(path)
            measured = {
                "mesh_rows": real["archetype_mesh_rows"],
                "ladders": real["ladders"],
                "leaves": real["leaves"],
                "nodes": int(real["counts"]["nodes"]),
                "representations": int(real["counts"]["representations"]),
                "voxel_representation_indices": int(real["counts"]["voxel_representation_indices"]),
                "instances": int(real["counts"]["instances"]),
                "internal_first_row": real["internal_first_row"],
                "tied_nodes": real["tied_nodes"],
                "rule_split_nodes": real["voxel_rule_split_nodes"],
                "claim_conflicts": len(real["claim_conflicts"]),
                "span_entries_out_of_range": len(real["span_entries_out_of_range"]),
                # Item 5: the reply list of every leaf, counted the three ways a test can ask.
                "reply_lists": real["reply_lists"],
                "monotonic_reply_lists": real["monotonic_reply_lists"],
                "nonmonotonic_reply_lists": real["nonmonotonic_reply_lists"],
                "reply_lists_mesh_tail": real["reply_lists_mesh_tail"],
                "reply_lists_mesh_last_by_index": real["reply_lists_mesh_last_by_index"],
            }
            order = sorted(range(len(measured["mesh_rows"])), key=lambda i: measured["mesh_rows"][i])
            measured["mesh_rows"] = [measured["mesh_rows"][i] for i in order]
            measured["ladders"] = [measured["ladders"][i] for i in order]
            measured["leaves"] = [measured["leaves"][i] for i in order]
            # The run each archetype uses, named by its index into ``BAKE_LADDER_RUNS``. The comparison
            # goes through float32 because that is the column the container stores: the published
            # run is a decimal that lands on the same 32 bit value, and the measured run is that
            # value read back.
            measured["runs"] = [
                _ladder_run_index(real["archetypes"][i]["lod_errors"]) for i in order
            ]
            # Which archetype carries a tie: the archetype index of a tied archetype is its position in
            # the file's first leaf order, and the archetype index is where its mesh row sits once the
            # mesh rows are ascending, which is the order ``ladders``/``leaves``/``runs`` use.
            measured["tied_archetypes"] = sorted(
                measured["mesh_rows"].index(real["archetypes"][index]["mesh_row"])
                for index in real["tied_archetypes"]
            )
            row["measured"] = measured
            row["path"] = path.replace("\\", "/")
            for field in fields + (
                "runs", "tied_nodes", "rule_split_nodes", "claim_conflicts",
                "span_entries_out_of_range", "reply_lists", "monotonic_reply_lists",
                "nonmonotonic_reply_lists", "reply_lists_mesh_tail",
                "reply_lists_mesh_last_by_index",
            ):
                if field not in evidence:
                    continue
                if _comparable(measured[field]) != _comparable(evidence[field]):
                    problems.append("%s %s measured %s, published %s" % (tag, field, measured[field], evidence[field]))
        else:
            row["measured"] = "missing"
        if write_replicas:
            replica = os.path.join(out_root, "replica_%s.atree" % tag)
            kwargs = bake_evidence_kwargs(tag)
            manifest = write_bake_asset(replica, compress=False, **kwargs)
            mine = asset_layout(replica)
            case = manifest["bake_case"]
            got = {
                "nodes": int(mine["counts"]["nodes"]),
                "representations": int(mine["counts"]["representations"]),
                "voxel_representation_indices": int(mine["counts"]["voxel_representation_indices"]),
                "instances": int(mine["counts"]["instances"]),
                "mesh_rows": mine["archetype_mesh_rows"],
                "internal_first_row": mine["internal_first_row"],
                "tied_nodes": mine["tied_nodes"],
                "tied_archetypes": case["tied_archetypes"],
                "rule_split_nodes": mine["voxel_rule_split_nodes"],
                "claim_conflicts": len(mine["claim_conflicts"]),
                "span_entries_out_of_range": len(mine["span_entries_out_of_range"]),
                "reply_lists": mine["reply_lists"],
                "monotonic_reply_lists": mine["monotonic_reply_lists"],
                "nonmonotonic_reply_lists": mine["nonmonotonic_reply_lists"],
                "reply_lists_mesh_tail": mine["reply_lists_mesh_tail"],
                "reply_lists_mesh_last_by_index": mine["reply_lists_mesh_last_by_index"],
            }
            order = sorted(range(len(got["mesh_rows"])), key=lambda i: got["mesh_rows"][i])
            got["mesh_rows"] = [got["mesh_rows"][i] for i in order]
            # The replica's own reading of the three tree-shape counts, from the published
            # layout columns and the binary tree law stated above: leaves, plus one internal
            # node per pair of children, plus one row and one word per internal node.
            leaves_total = sum(int(v) for v in evidence["leaves"])
            replica_branches = leaves_total - 1
            ladder_words = sum(
                int(l) * int(v) for l, v in zip(evidence["ladders"], evidence["leaves"])
            )
            proxy_levels = int(kwargs["internal_levels"])
            want = {
                "nodes": leaves_total + replica_branches,
                "representations": len(evidence["mesh_rows"])
                + sum(int(v) for v in evidence["ladders"])
                + replica_branches * proxy_levels,
                "voxel_representation_indices": ladder_words + replica_branches * proxy_levels,
                "instances": evidence["instances"],
                "mesh_rows": evidence["mesh_rows"],
                "internal_first_row": evidence["internal_first_row"],
                "tied_nodes": evidence["tied_nodes"],
                "tied_archetypes": evidence["tied_archetypes"],
                "rule_split_nodes": evidence["rule_split_nodes"],
                "claim_conflicts": 0,
                "span_entries_out_of_range": 0,
                "reply_lists": evidence["reply_lists"],
                "monotonic_reply_lists": evidence["monotonic_reply_lists"],
                "nonmonotonic_reply_lists": evidence["nonmonotonic_reply_lists"],
                "reply_lists_mesh_tail": evidence["reply_lists_mesh_tail"],
                "reply_lists_mesh_last_by_index": evidence["reply_lists_mesh_last_by_index"],
            }
            for key in sorted(want):
                if got[key] != want[key]:
                    problems.append("%s replica %s is %s, the published plan says %s" % (tag, key, got[key], want[key]))
            # The shipped file's surplus over its own replica is the single-child interior nodes
            # of its BVH, and each one moves all three tree-shape counts by the same amount: one
            # node, one proxy row, one index word. A surplus that is not that difference would
            # mean a leaf stopped storing its ladder or a branch stopped storing its levels, which
            # is the per-kind law this census exists to hold.
            branch_difference = (int(evidence["nodes"]) - leaves_total) - replica_branches
            surpluses = {
                key: int(evidence[key]) - int(want[key])
                for key in ("nodes", "representations", "voxel_representation_indices")
            }
            if any(value != branch_difference for value in surpluses.values()):
                problems.append(
                    "%s: the shipped file exceeds its replica by %s over nodes, representations and "
                    "index words, which is not the %d extra branch nodes times %d of the per-kind law"
                    % (tag, sorted(surpluses.items()), branch_difference, SHIPPED_BRANCH_LEVELS)
                )
            row["replica"] = got
            row["branch_difference"] = branch_difference
            row["replica_path"] = replica.replace("\\", "/")
        rows[tag] = row
    return {"rows": rows, "problems": problems, "dir": out_root.replace("\\", "/")}


#: How many leaves one instance placement owns in the shipped bake: one. The plan keeps
#: that, which is why a smaller ``scale`` shrinks the tree and not the layout.
LEAVES_PER_INSTANCE = 1


def plan_bake_layout(
    archetypes=7,
    ladders=None,
    leaves=None,
    internal_levels=1,
    interleave="bake_interleaved",
    scale=8,
    shared_levels=0,
    orphan_rows=0,
):
    # type: (int, Optional[Sequence[int]], Optional[Sequence[int]], int, str, int, int, int) -> Dict[str, object]
    """Where every representation row of a bake shaped asset will sit, before writing it.

    ``ladders[p]`` is the number of voxel levels archetype p has and ``leaves[p]`` the number
    of leaves that draw it; both default to asset A's measured tables (the leaf counts
    divided by ``scale``, so the file stays a few hundred rows while the layout stays
    A's). ``interleave`` picks the two layouts a reader has to survive:

    ``"bake_interleaved"``  archetype by archetype: mesh row, its levels, next mesh row, then all
                            the internal node proxies. ``mesh_index == span[0] - 1``
                            holds here and nowhere else, so a reader that relies on it
                            has to be shown the other case.
    ``"meshes_first"``      every mesh row first, then every ladder, then the proxies.
                            Same tree, same ladders, different row ids: the law above is
                            false, and a mesh row id equals the archetype id.

    ``shared_levels`` asks for rows that a leaf and an internal node both name, and
    ``orphan_rows`` for rows no node names at all. Each such row takes the id right after the
    proxies, so the mesh rows, the ladders and the proxies keep the positions the layout above
    describes and the two claim shapes are the only difference from a plain bake. A shared row
    costs one extra index word for the leaf and one for the branch node; an orphan row costs no
    word, because nothing reaches it.

    Returns the row ids, the per archetype ladder ranges, the proxy range, the counts, and
    which layout law holds. Nothing here reads a file: it is the plan the writer follows
    and the expectation the manifest is checked against.
    """
    if interleave not in INTERLEAVE_MODES:
        raise ValueError(
            "interleave must be one of %s, got %r" % (list(INTERLEAVE_MODES), interleave)
        )
    if internal_levels < 0:
        raise ValueError("internal_levels must be 0 or more")
    measured_ladders = ladders is None
    ladder_counts = [
        int(v) for v in (BAKE_EVIDENCE["A"]["ladders"] if measured_ladders else ladders)
    ]
    if len(ladder_counts) < archetypes:
        # Repeat the measured pattern for any extra archetype, so a caller that asks for more
        # archetypes than the measurement covers still gets a distinct ladder per archetype.
        ladder_counts = ladder_counts + [ladder_counts[index % len(ladder_counts)] for index in range(archetypes - len(ladder_counts))]
    ladder_counts = ladder_counts[:archetypes]
    if any(count < 1 for count in ladder_counts):
        raise ValueError("every archetype needs at least one voxel level, got %s" % (ladder_counts,))
    measured_leaves = leaves is None
    # ``scale`` shrinks the *measured* leaf counts of asset A into a file a test can write in
    # a second. A caller who states leaves by hand means those numbers, so they are never
    # divided: a ladder test that asks for two leaves gets two leaves.
    divisor = float(scale) if measured_leaves else 1.0
    leaf_counts = [
        max(LEAVES_PER_INSTANCE, int(round(int(v) / divisor)))
        for v in (BAKE_EVIDENCE["A"]["leaves"] if measured_leaves else leaves)
    ]
    if len(leaf_counts) < archetypes:
        leaf_counts = leaf_counts + [leaf_counts[index % len(leaf_counts)] for index in range(archetypes - len(leaf_counts))]
    leaf_counts = leaf_counts[:archetypes]
    total_leaves = sum(leaf_counts)
    if total_leaves < 2:
        raise ValueError(
            "a bake asset of %d leaves has no internal node, so there is no proxy to "
            "place after the archetype ladders; pass leaves that sum to 2 or more" % total_leaves
        )

    mesh_rows: List[int] = []
    ladder_rows: List[List[int]] = []
    cursor = 0
    if interleave == "bake_interleaved":
        for archetype in range(archetypes):
            mesh_rows.append(cursor)
            cursor += 1
            ladder_rows.append(list(range(cursor, cursor + ladder_counts[archetype])))
            cursor += ladder_counts[archetype]
    else:
        mesh_rows = list(range(archetypes))
        cursor = archetypes
        for archetype in range(archetypes):
            ladder_rows.append(list(range(cursor, cursor + ladder_counts[archetype])))
            cursor += ladder_counts[archetype]
    archetype_rows = cursor
    internal_nodes = max(total_leaves - 1, 0)
    shared_levels = int(shared_levels)
    orphan_rows_count = int(orphan_rows)
    if shared_levels < 0 or orphan_rows_count < 0:
        raise ValueError("shared_levels and orphan_rows cannot be negative")
    if shared_levels > 0 and internal_nodes < 1:
        raise ValueError("a shared row needs an internal node to share with")
    proxies = [
        archetype_rows + internal * internal_levels + step
        for internal in range(internal_nodes)
        for step in range(internal_levels)
    ]
    # The two tree shapes that are not a layout question at all, and that no shipped bake
    # carries: a row no node reaches, and a row a leaf and an internal node both claim. Each is
    # a row of its own laid after the proxies, so no mesh row, no ladder and no other span moves
    # its id, and the row under test is not also the row a layout law is stated about. A claimed
    # row is named twice in the index array, once by the branch node and once by a leaf.
    shared_base = archetype_rows + len(proxies)
    shared = list(range(shared_base, shared_base + shared_levels)) if internal_nodes else []
    orphans = list(range(shared_base + len(shared), shared_base + len(shared) + orphan_rows_count))
    vci_words = (
        sum(leaf_counts[p] * ladder_counts[p] for p in range(archetypes))
        + len(proxies)
        + 2 * len(shared)
    )
    return {
        "archetypes": archetypes,
        "ladders": ladder_counts,
        "leaves": leaf_counts,
        "internal_levels": int(internal_levels),
        "interleave": interleave,
        "mesh_rows": mesh_rows,
        "ladder_rows": ladder_rows,
        "proxy_rows": proxies,
        "shared_rows": shared,
        "orphan_rows": orphans,
        "archetype_rows": archetype_rows,
        "nodes": total_leaves + internal_nodes,
        "leaves_total": total_leaves,
        "internal_nodes": internal_nodes,
        "representations": archetype_rows + len(proxies) + len(shared) + len(orphans),
        "voxel_representation_indices": vci_words,
        # The two things a reader must not assume, stated as the layout's own law: the bake
        # writes ``[mesh row] + [ladder rows]`` per archetype, so the mesh row is the table row
        # immediately before the span's first stored word. Under the bake layout that holds
        # for every leaf, under meshes_first it is false as soon as two archetypes exist (the row
        # before a ladder is the previous archetype's coarsest level), and with one archetype it is
        # true by accident. The format states neither, which is why both cases need an asset.
        "expect_layout_law": (interleave == "bake_interleaved" or archetypes == 1),
        # A tie or a reversed span moves the finest *value* away from the first stored word,
        # so the value form of the same sentence is a separate claim, and a knob can be what
        # separates them. The check publishes both; only the layout form is a plan promise.
        "law_mesh_is_span_minus_one": interleave == "bake_interleaved",
        "law_mesh_rows_contiguous": interleave == "meshes_first",
        "evidence_source": "BAKE_EVIDENCE[A] (synth_atree.asset_layout on the shipped v5 bytes)",
    }


def _emit_binary_tree(leaf_count, start, out):
    # type: (int, int, List[Tuple[int, int, int]]) -> int
    """Pre-order node records for a full binary tree: (index, child0, child1) per branch.

    ``docs/FORMAT.md`` 7 requires one pre-order tree whose two edges point forward, and
    ``core.container.validate_tree`` rule 2 walks it in ascending index order, so the
    indices here are the walk order and child1 opens where the left subtree closed.
    """
    if leaf_count <= 1:
        return 0
    left = max(1, leaf_count // 2)
    right = leaf_count - left
    out.append((start, start + 1, start + 1 + (2 * left - 1)))
    used = 1
    used += _emit_binary_tree(left, start + 1, out)
    used += _emit_binary_tree(right, start + 1 + (2 * left - 1), out)
    return used


def write_bake_asset(
    path: str,
    archetypes=7,
    ladders=None,
    leaves=None,
    internal_levels=1,
    interleave="bake_interleaved",
    scale=8,
    tie_end=None,
    tie_pairs=2,
    tie_lod_order="created",
    tie_archetypes=None,
    mesh_row_error=None,
    ladder_errors=None,
    descending_nodes=None,
    shared_levels=0,
    orphan_rows=0,
    compress=False,
    faults=None,
    **kw
):
    # type: (str, int, Optional[Sequence[int]], Optional[Sequence[int]], int, str, int, Optional[str], int, str, Optional[Sequence[int]], object, Optional[Sequence[object]], Optional[Sequence[int]], int, int, bool, object, **object) -> Dict[str, object]
    """An asset laid out the way the current bake lays one out.

    Beyond ``plan_bake_layout``, three knobs put the ladder questions inside that shape,
    because the rules that decide an end of a ladder are only interesting where a real
    tree has them:

    ``tie_end``  ``"coarse"``, ``"fine"`` or ``"both"``: repeats the coarsest, the finest
                 or both ``lod_error`` values at the end of every archetype ladder, with
                 ``tie_pairs`` how many levels share the value.
    ``tie_archetypes``  which archetype ladders the tie lands on, as indices into ``ladders``. ``None``
                 is every archetype; the shipped bakes tie one archetype only (``synth_atree.asset_layout``
                 measured A on archetype 0 and B on archetype 0, C and D on none), so naming the archetype is
                 what makes an isomorphic tie count come out as the real one rather than as the
                 leaf total. An archetype index outside the plan is refused, and an archetype shorter than
                 the tie is refused too, because a silent no-op is the worst outcome a knob can
                 have.
    ``tie_lod_order``  ``"created"`` lists a tied pair in creation order, ``"swapped"``
                 in the opposite order. The writer's sort is stable, so the two files
                 differ only in which of the two rows the "smallest LOD number wins" rule
                 picks: the pair is what separates a value ranking from a position
                 ranking on a bake shaped span.
    ``ladder_errors``  the ``lod_error`` of each level. One flat sequence is the same ladder for
                 every archetype (the historical meaning); a sequence of sequences gives each archetype its
                 own run, which is how a replica of a measured asset states its nine real values
                 on archetype 0 and its five on the short archetype. Per archetype entries must match that
                 archetype's level count.
    ``mesh_row_error``  the ``lod_error`` written into every mesh row. ``None`` is the
                 format's own answer, 0.0; a number makes the mesh row rankable, which is
                 how a test shows that a span containing a mesh row is refused by the
                 ladder gate for value reasons and not by any kind check.
    ``descending_nodes``  node ids whose span is stored in the caller's order rather than
                 sorted, which is what makes a reply list fall. The nodes have to hold two
                 rows or more; a leaf gets an archetype ladder, a branch node needs
                 ``internal_levels`` above 1.
    ``shared_levels``  how many rows a leaf and the root both name. Each is a row of its own,
                 laid after the proxies in assembly space and coarser than every row before it,
                 named once by the root chain and once by the lowest numbered leaf of the first
                 archetype. A row a leaf and an internal node both reach has two transform rules, which
                 is the ambiguity docs/CONTRACT.md 10.86 refuses, and no shipped bake carries it.
    ``orphan_rows``  how many voxel rows to add that no node names, which docs/FORMAT.md 7
                 refuses because no transform rule applies. They land after the proxies, so
                 the layout law of every other row is untouched.

    ``manifest["bake_case"]`` states the plan, the measured law that holds, every archetype's
    mesh row, ladder and leaves, the proxy range, the tie groups and the spans whose
    reply list is not monotonic. The writer asserts all of it against the bytes it wrote
    before returning.

    A keyword this signature does not hold is a raise, not a dropped argument, and a keyword on
    ``RETIRED_BAKE_KWARGS`` says which word replaced it.
    """
    reject_bake_kwargs(write_bake_asset, kw)
    if tie_end is not None and tie_end not in ("coarse", "fine"):
        raise ValueError(
            "tie_end must be coarse or fine, got %r; a bake asset ties one end per run, "
            "write_tie_asset(end=\"both\") is the asset that ties both at once" % (tie_end,)
        )
    if tie_lod_order not in ("created", "swapped"):
        raise ValueError("tie_lod_order must be created or swapped, got %r" % (tie_lod_order,))
    if tie_end is not None and tie_pairs < 2:
        raise ValueError(
            "a tie needs at least two levels sharing a value, got %d; pass tie_end=None for a "
            "strictly increasing ladder" % tie_pairs
        )
    archetypes_asked = int(archetypes)
    if tie_archetypes is not None:
        tie_archetypes = [int(v) for v in tie_archetypes]
        if len(set(tie_archetypes)) != len(tie_archetypes):
            raise ValueError("tie_archetypes names an archetype twice: %s" % (tie_archetypes,))
        outside = [p for p in tie_archetypes if not 0 <= p < archetypes_asked]
        if outside:
            raise ValueError(
                "tie_archetypes names %s, this bake has archetypes 0..%d" % (outside, archetypes_asked - 1)
            )
        if tie_end is None:
            raise ValueError(
                "tie_archetypes names archetypes to tie but tie_end is None, which ties nothing; "
                "pass tie_end=\"coarse\" or drop tie_archetypes"
            )
        if ladders is not None:
            too_short = [p for p in tie_archetypes if int(ladders[p]) < 2]
            if too_short:
                raise ValueError(
                    "tie_archetypes %s name ladders shorter than two levels, where no tie can live"
                    % too_short
                )

    def _bake_mesh_spec(archetype):
        # One cube per archetype, split into the two material runs a shipped mesh row carries:
        # material 0 then material 1, both non empty, so the row's two ranges are the ordered
        # pair (0, 1) exactly as the four shipped bakes store them. The split moves with the
        # archetype so an archetype is still distinguishable in the range table as well as by its
        # row id, which is what the old cycling spelling bought and what the law leaves room for.
        return MeshSpec(
            CUBE_POSITIONS, CUBE_TRIANGLES,
            shipped_range_materials(len(CUBE_TRIANGLES), archetype),
        )

    plan = plan_bake_layout(
        archetypes=archetypes, ladders=ladders, leaves=leaves, internal_levels=internal_levels,
        interleave=interleave, scale=scale, shared_levels=shared_levels, orphan_rows=orphan_rows,
    )
    # ``ladder_errors`` is either one run for every archetype or one run per archetype, told apart by the
    # element type, so a caller can state nine real values for the tied archetype and five for a short
    # one in the same call.
    errors_per_archetype = None
    if ladder_errors is not None:
        given = list(ladder_errors)
        if given and all(isinstance(v, (list, tuple)) for v in given):
            if len(given) != plan["archetypes"]:
                raise ValueError(
                    "ladder_errors holds %d per archetype runs, the plan has %d archetypes"
                    % (len(given), plan["archetypes"])
                )
            errors_per_archetype = [[float(v) for v in run] for run in given]
            wrong = [
                (archetype, len(errors_per_archetype[archetype]), plan["ladders"][archetype])
                for archetype in range(plan["archetypes"])
                if len(errors_per_archetype[archetype]) != plan["ladders"][archetype]
            ]
            if wrong:
                raise ValueError(
                    "ladder_errors runs must match their archetype level count, wrong at %s" % wrong
                )
        else:
            if len(given) != plan["ladders"][0]:
                raise ValueError(
                    "ladder_errors holds %d values, the plan has %d levels"
                    % (len(given), plan["ladders"][0])
                )
            errors_per_archetype = [[float(v) for v in given] for _ in range(plan["archetypes"])]
    # Internal node proxies: one row (or more) per branch node, after every archetype ladder,
    # which is the second half of the bake layout law. The tree is walked before any row is
    # made, because which node carries a ladder and which carries a proxy is exactly what an
    # order knob has to aim at, and a knob on a one row span silently does nothing.
    branches: List[Tuple[int, int, int]] = []
    _emit_binary_tree(plan["leaves_total"], 0, branches)
    branch_order = sorted(branches)
    if len(branch_order) != plan["internal_nodes"]:
        raise RuntimeError("the tree walk made %d branches, the plan said %d" % (len(branch_order), plan["internal_nodes"]))
    branch_indices = {record[0] for record in branch_order}
    if descending_nodes:
        asked = [int(v) for v in descending_nodes]
        outside = [n for n in asked if not 0 <= n < plan["nodes"]]
        if outside:
            raise ValueError(
                "this bake has nodes 0..%d, descending_nodes names %s" % (plan["nodes"] - 1, outside)
            )
        short = [
            n for n in asked
            if (plan["internal_levels"] if n in branch_indices else min(plan["ladders"])) < 2
        ]
        if short:
            raise ValueError(
                "nodes %s hold one span row, and an order knob needs two rows to order; aim at a "
                "leaf, which carries an archetype ladder (the first leaves are %s), or raise internal_levels "
                "above 1 to give a branch node a ladder of its own"
                % (short, sorted(i for i in range(plan["nodes"]) if i not in branch_indices)[:4])
            )
    builder = _bake_builder(
        plan,
        mesh_row_error=mesh_row_error,
        # The descending knob is the same knob the named fault kind uses, so a caller that
        # passed its own Faults keeps it and one that only named nodes gets the ladder gate
        # aimed at exactly those nodes.
        faults=faults if faults is not None else (
            Faults.for_kind("descending_chain", nodes=list(descending_nodes))
            if descending_nodes else None
        ),
    )
    builder.add_material("MAT_BAKE_A")
    builder.add_material("MAT_BAKE_B")

    # Errors are the voxel edge, so a ladder is a run of doubling sizes, fine first,
    # which is the order the container stores and the order the reader must see. A tie is
    # a repeated value at one end of that run, never a change of the run's length, so the
    # span keeps its shape and only the ranking question at the end becomes ambiguous.
    ladder_rows: List[List[int]] = []
    mesh_rows_made: List[int] = []
    if plan["interleave"] == "meshes_first":
        # The contrast layout: every mesh row exists before any level does, so a mesh row
        # id equals the archetype id and span[0] - 1 names the previous archetype's coarsest level.
        for archetype in range(plan["archetypes"]):
            mesh_rows_made.append(
                builder.add_mesh_representation(_bake_mesh_spec(archetype), space=SPACE_LOCAL)
            )
    for archetype in range(plan["archetypes"]):
        if plan["interleave"] == "bake_interleaved":
            mesh_rows_made.append(
                builder.add_mesh_representation(_bake_mesh_spec(archetype), space=SPACE_LOCAL)
            )
        if mesh_rows_made[archetype] != plan["mesh_rows"][archetype]:
            raise RuntimeError(
                "mesh row %d landed at %d, the plan said %d"
                % (archetype, mesh_rows_made[archetype], plan["mesh_rows"][archetype])
            )
        count = plan["ladders"][archetype]
        ties_here = tie_end is not None and (tie_archetypes is None or archetype in tie_archetypes)
        pairs = min(tie_pairs, count)
        if ties_here and pairs < 2:
            raise RuntimeError("a ladder of %d levels cannot hold a tie of %d" % (count, pairs))
        if errors_per_archetype is not None:
            errors = list(errors_per_archetype[archetype])
        else:
            errors = [0.125 * (2.0 ** step) for step in range(count)]
        if ties_here:
            if tie_end == "coarse":
                errors = errors[: count - pairs] + [errors[-1]] * pairs
            elif tie_end == "fine":
                errors = [errors[0]] * pairs + errors[pairs:]
        rows = []
        for step, error in enumerate(errors):
            # The coarsest level of a ladder is the single material row of the format 5 range law:
            # a source that used one material bakes its coarse levels with one range, and the
            # reader's short path has to run on bake bytes, not only on the hand built fixtures.
            # Every finer level keeps the pair, so one ladder states both halves of the law.
            level_bricks = (
                single_range_bricks(2 + (step % 2), archetype + step)
                if step == count - 1
                else shipped_range_bricks(2 + (step % 2), archetype + step)
            )
            rows.append(
                builder.add_voxel_representation(
                    VoxelSpec(error, level_bricks),
                    space=SPACE_LOCAL,
                )
            )
        if rows != plan["ladder_rows"][archetype]:
            raise RuntimeError(
                "archetype %d ladder landed at %s, the plan said %s" % (archetype, rows, plan["ladder_rows"][archetype])
            )
        # ``swapped`` lists the tied pair to the tree the other way round. The rows and
        # their representation ids do not change: the container's sort is stable, so the
        # stored order of two equal errors is the order the caller listed them. Under
        # "created" the smallest representation id of the pair is the first row of the
        # run, under "swapped" it is the last, which is what separates a rule that reads
        # the smallest LOD index from a rule that reads the first stored row.
        if tie_lod_order == "swapped" and ties_here and pairs >= 2:
            if tie_end == "coarse":
                rows = rows[: count - pairs] + list(reversed(rows[count - pairs:]))
            else:
                rows = list(reversed(rows[:pairs])) + rows[pairs:]
        builder.add_group(mesh_rows_made[archetype], list(rows))
        ladder_rows.append(rows)

    # The proxy rows themselves: after every archetype ladder, which is the second half of the
    # bake layout law, and one per level of the branch node that will name them.
    proxy_rows: Dict[int, List[int]] = {}
    for step, (node_index, _child0, _child1) in enumerate(branch_order):
        rows = []
        for level in range(plan["internal_levels"]):
            # Each level of a branch node is finer than the one after it, so a multi level
            # proxy span is a ladder in its own right: strictly increasing, and reversible by
            # the order knob. A tie on a branch span is a separate shape, which
            # write_shape_asset(internal_tie=...) makes on purpose rather than by accident.
            error = 4.0 + 2.0 * (step % 7) + 1.0 * level
            # The root's proxy here is the empty row the format 5 range law permits and no shipped
            # bake uses: measured on A, C and D, no row any ladder publishes stores zero vertices
            # and zero voxels, and each root's own row holds voxels (A 392, C 661, D 581). This
            # fixture closes on the empty shape on purpose. Only the root and only its first level,
            # so every other branch keeps a pair row and internal_levels stays a real knob.
            level_bricks = (
                [] if (step == 0 and level == 0)
                else shipped_range_bricks(2, step + level)
            )
            rows.append(
                builder.add_voxel_representation(
                    VoxelSpec(error, level_bricks),
                    space=SPACE_ASSEMBLY,
                )
            )
        proxy_rows[node_index] = rows
    first_proxy = plan["archetype_rows"]
    if proxy_rows and min(min(v) for v in proxy_rows.values()) != first_proxy:
        raise RuntimeError("proxies started at %d, the plan said %d" % (min(min(v) for v in proxy_rows.values()), first_proxy))

    # The two shapes a bake never produces, built here so a rejection test is one call away.
    # A shared row is a row a leaf and a branch node both name: the leaf reaches it through its
    # instance transform and the branch node through assembly space, which is the double claim
    # docs/CONTRACT.md 10.86 refuses. An orphan row is one no node reaches at all, which
    # docs/FORMAT.md 7 refuses because no transform rule applies to it. Both are rows of their own
    # laid after the proxies, so no mesh row, no ladder and no other span moves its id, and both
    # are coarser than every proxy so the sort keeps each span fine to coarse. The claim is then
    # the only defect in the file, which is what makes the row usable as a rejection sample.
    root = int(branch_order[0][0])
    # The coarsest error of every row made so far, so both new rows sit above the whole ladder
    # and proxy set of this asset. ``voxel_specs`` holds a slot per id and a reserved id that
    # nothing filled is a None, which is a gap in the table, not an error of zero.
    ceiling = max(
        (float(spec.lod_error) for spec in builder.voxel_specs if spec is not None), default=0.0
    )
    shared_made: List[int] = []
    for step in range(len(plan["shared_rows"])):
        want = int(plan["shared_rows"][step])
        got = int(
            builder.add_voxel_representation(
                VoxelSpec(
                    ceiling + 8.0 + 4.0 * step,
                    shipped_range_bricks(2, 1 + step),
                ),
                space=SPACE_ASSEMBLY,
            )
        )
        if got != want:
            raise RuntimeError("shared row %d landed at %d, the plan said %d" % (step, got, want))
        shared_made.append(got)
        if got in proxy_rows[root]:
            raise RuntimeError("node %d already names %d, so the claim is not a conflict" % (root, got))
        proxy_rows[root].append(got)
    orphan_made: List[int] = []
    for step in range(len(plan["orphan_rows"])):
        want = int(plan["orphan_rows"][step])
        got = int(
            builder.add_voxel_representation(
                VoxelSpec(
                    ceiling + 64.0 + 4.0 * step,
                    shipped_range_bricks(2, 4 + step),
                ),
                space=SPACE_ASSEMBLY,
            )
        )
        if got != want:
            raise RuntimeError("orphan row %d landed at %d, the plan said %d" % (step, got, want))
        orphan_made.append(got)

    # Leaves fill the tree in pre-order, each with its own instance, so the leaf count
    # per archetype and the mesh row it names are both visible in the node table.
    leaf_slots: List[int] = []

    def walk(count, start):
        if count <= 1:
            leaf_slots.append(start)
            return
        left = max(1, count // 2)
        right = count - left
        walk(left, start + 1)
        walk(right, start + 1 + (2 * left - 1))

    walk(plan["leaves_total"], 0)
    if len(leaf_slots) != plan["leaves_total"]:
        raise RuntimeError("the pre-order walk found %d leaves, the plan said %d" % (len(leaf_slots), plan["leaves_total"]))
    archetype_of_leaf: Dict[int, int] = {}
    # Sweep the archetypes round robin over the pre-order leaf slots, so the leaves that draw
    # one archetype are scattered through the node array rather than sitting in one run. A
    # bake splits space, not archetype lists, and a reader that walked the nodes expecting
    # "the archetype 0 leaves first" has to be shown this file.
    sweep: List[int] = []
    remaining = {archetype: count for archetype, count in enumerate(plan["leaves"])}
    while any(remaining.values()):
        for archetype in list(remaining):
            if remaining[archetype]:
                sweep.append(archetype)
                remaining[archetype] -= 1
    if len(sweep) != plan["leaves_total"]:
        raise RuntimeError("the leaf sweep is %d wide, not %d" % (len(sweep), plan["leaves_total"]))
    for slot, archetype in enumerate(sweep):
        archetype_of_leaf[leaf_slots[slot]] = archetype

    # A shared row is a row a leaf and a branch node both name, so the plan needs a leaf to
    # carry it as well: the branch half went onto the root chain above, and the lowest numbered
    # leaf of the first archetype takes the other half here. The double claim is then only about the
    # two spaces a row can be reached through (docs/CONTRACT.md 10.86), with no mesh row, ladder
    # row or span position moved, which is what makes the row usable as a rejection sample.
    claim_leaf = None
    if shared_made:
        branch_set = {node for node, _, _ in branch_order}
        for index in range(plan["nodes"]):
            if index not in branch_set and archetype_of_leaf.get(index) == 0:
                claim_leaf = index
                break
        if claim_leaf is None or claim_leaf == root:
            raise RuntimeError("the claim needs a leaf of archetype 0 that is not a branch node")

    branch_children = {node: (child0, child1) for node, child0, child1 in branch_order}
    nodes: List[Dict[str, object]] = []
    for index in range(plan["nodes"]):
        if index in branch_children:
            child0, child1 = branch_children[index]
            rows = proxy_rows[index]
            nodes.append(
                {
                    "leaf": False,
                    "child0": child0,
                    "child1": child1,
                    "instance": None,
                    "mesh": None,
                    "chain": list(rows),
                    "mip": 1 + max(
                        _subtree_height(child0, branch_children), _subtree_height(child1, branch_children)
                    ),
                }
            )
        else:
            archetype = archetype_of_leaf[index]
            nodes.append(
                {
                    "leaf": True,
                    "child0": None,
                    "child1": None,
                    "instance": None,
                    "mesh": plan["mesh_rows"][archetype],
                    "archetype": archetype,
                    "chain": list(ladder_rows[archetype])
                    + (shared_made if index == claim_leaf else []),
                    "mip": 0,
                }
            )
    # parent_lod_error is the parent's finest error (CONTRACT.md 10.89), so a child needs
    # its parent's chain first: resolve the tree top down before any row is written.
    parent_of: Dict[int, int] = {}
    for node, child0, child1 in branch_order:
        parent_of[child0] = node
        parent_of[child1] = node
    for index, node in enumerate(nodes):
        if index == 0:
            node["parent_lod_error"] = float(K_ROOT_PARENT_LOD_ERROR)
            continue
        upper = parent_of.get(index)
        if upper is None:
            node["parent_lod_error"] = 0.0
            continue
        errors = [float(builder.voxel_specs[row].lod_error) for row in nodes[upper]["chain"]]
        node["parent_lod_error"] = min(errors) if errors else 0.0

    for index, node in enumerate(nodes):
        if node["leaf"]:
            instance = builder.add_instance(
                make_transform(
                    rotation_y(0.15 * (index % 11)),
                    (1.0 + 0.02 * (index % 5), 1.0, 1.0 - 0.01 * (index % 3)),
                    (0.4 * (index % 7) - 1.2, 0.2 * (index % 4) - 0.3, 0.1 * (index % 5)),
                )
            )
            points = builder.world_positions(int(node["mesh"]))
            errors = [float(builder.voxel_specs[row].lod_error) for row in node["chain"]]
            builder.add_node(
                instance_index=np.uint32(instance),
                mesh_representation_index=np.uint32(node["mesh"]),
                voxel_representations=list(node["chain"]),
                bounds_min=points.min(axis=0),
                bounds_max=points.max(axis=0),
                lod_sphere=_sphere(points),
                lod_error=np.float32(max(errors) if errors else 0.0),
                parent_lod_error=np.float32(node["parent_lod_error"]),
                mip_level=np.uint32(node["mip"]),
                child0=K_INVALID_INDEX,
                child1=K_INVALID_INDEX,
            )
        else:
            errors = [float(builder.voxel_specs[row].lod_error) for row in node["chain"]]
            builder.add_node(
                voxel_representations=list(node["chain"]),
                bounds_min=np.array([-3.0, -3.0, -3.0], dtype=np.float32),
                bounds_max=np.array([3.0, 3.0, 3.0], dtype=np.float32),
                lod_sphere=np.array([0.0, 0.0, 0.0, 8.0], dtype=np.float32),
                lod_error=np.float32(max(errors) if errors else 0.0),
                parent_lod_error=np.float32(node["parent_lod_error"]),
                mip_level=np.uint32(node["mip"]),
                child0=np.uint32(node["child0"]),
                child1=np.uint32(node["child1"]),
            )
    if len(builder.nodes) != plan["nodes"]:
        raise RuntimeError("the builder holds %d nodes, the plan said %d" % (len(builder.nodes), plan["nodes"]))

    manifest = builder.write(path, compress=compress)
    case = _check_bake_manifest(
        manifest, plan, tie_end=tie_end, tie_lod_order=tie_lod_order,
        mesh_row_error=mesh_row_error, expect_descending=descending_nodes,
        tie_archetypes=tie_archetypes,
    )
    manifest["name"] = "bake_%s_%darchetypes%s%s%s" % (
        interleave, plan["archetypes"],
        "_tie_" + tie_end if tie_end else "",
        ("_archetype" + "_".join(str(p) for p in tie_archetypes)) if tie_archetypes else "",
        "_descended" if descending_nodes else "",
    )
    manifest["bake_case"] = case
    return manifest


def _subtree_height(index, branch_children):
    # type: (int, Dict[int, Tuple[int, int]]) -> int
    """Levels below a node: 0 for a leaf, one more than the tallest child for a branch."""
    if index not in branch_children:
        return 0
    child0, child1 = branch_children[index]
    return 1 + max(_subtree_height(child0, branch_children), _subtree_height(child1, branch_children))


def _check_bake_manifest(
    manifest, plan, tie_end=None, tie_lod_order="created", mesh_row_error=None,
    expect_descending=None, tie_archetypes=None,
):
    # type: (Dict[str, object], Dict[str, object], Optional[str], str, object, Optional[Sequence[int]], Optional[Sequence[int]]) -> Dict[str, object]
    """Assert the file is the layout the plan promised, then publish what it found.

    Every claim here is read out of the arrays that went into the file, so a layout change
    in the writer fails here instead of quietly producing a different asset.
    """
    counts = manifest["counts"]
    facts = manifest["faults"]["chain_facts"]
    rows = manifest["arrays"]["representations"]
    problems: List[str] = []
    for key in ("nodes", "representations", "voxel_representation_indices"):
        if int(counts[key]) != int(plan[key]):
            problems.append("%s %s, planned %s" % (key, counts[key], plan[key]))
    leaves = [f for f in facts if f["leaf"]]
    internals = [f for f in facts if not f["leaf"]]
    mesh_ids = sorted({int(f["mesh_row"]) for f in leaves if f["mesh_row"] is not None})
    if mesh_ids != sorted(plan["mesh_rows"]):
        problems.append("leaf mesh rows %s, planned %s" % (mesh_ids, plan["mesh_rows"]))
    if len(mesh_ids) != plan["archetypes"]:
        problems.append("%d distinct mesh rows for %d archetypes" % (len(mesh_ids), plan["archetypes"]))
    mesh_contiguous = mesh_ids == list(range(len(mesh_ids)))
    # A single archetype makes both layout questions degenerate: one mesh row is id 0, which is
    # contiguous under either interleave, and it is the row before the ladder either way. The
    # contrast the two layouts exist to provide needs archetypes >= 2, so a one archetype asset publishes
    # that it cannot distinguish them instead of failing or pretending.
    laws_distinguishable = plan["archetypes"] >= 2
    if mesh_contiguous != plan["law_mesh_rows_contiguous"] and laws_distinguishable:
        problems.append(
            "mesh rows contiguous=%s, the layout %s said %s"
            % (mesh_contiguous, plan["interleave"], plan["law_mesh_rows_contiguous"])
        )
    # The bake layout law, measured on the file: the row a leaf names as its mesh is the
    # representation table row immediately before that archetype's ladder. "Immediately before the
    # ladder" is read as the row before the *lowest id* the span names, because the bake lays
    # one archetype's rows out consecutively in the table; the container then sorts the span by
    # error, so the first stored word is only the lowest id while nothing reorders the run.
    table_law = all(
        f["mesh_row"] is not None and f["written"]
        and f["mesh_row"] == min(int(v) for v in f["written"]) - 1
        for f in leaves
    )
    if table_law != plan["expect_layout_law"] and laws_distinguishable:
        problems.append(
            "mesh == min(span rows) - 1 reads %s on %d leaves, the layout %s said %s"
            % (table_law, len(leaves), plan["interleave"], plan["expect_layout_law"])
        )
    # The positional form, published rather than promised: the mesh row sits before the first
    # word actually stored in the span. A swapped fine tie lists the tied pair the other way
    # round, and the container's sort is stable, so the first stored word becomes the second
    # row of the pair and the positional form fails while the table form holds. A reader that
    # derives an archetype from "the row before my first word" is reading the positional form.
    position_law = all(
        f["mesh_row"] is not None and f["written"] and f["mesh_row"] == int(f["written"][0]) - 1
        for f in leaves
    )
    # ``meshes_first`` with one archetype satisfies the layout law by accident (there is no previous
    # archetype), so the contrast asset is only a contrast from two archetypes up. A caller who asks for
    # one archetype gets the accident published instead of a surprise.
    law_by_accident = (
        plan["interleave"] == "meshes_first" and plan["archetypes"] == 1 and table_law
    )
    # The value form of the same sentence, published rather than promised: it holds exactly
    # while the finest row by ``lod_error`` is also the first stored row. A coarse tie keeps
    # it, a swapped fine tie does not, which is the difference between a reader that ranks
    # spans by value and one that reads the bake layout.
    minus_one = all(
        f["mesh_row"] is not None and f["finest_voxel_by_value"] is not None
        and f["mesh_row"] == int(f["finest_voxel_by_value"]) - 1
        for f in leaves
    )
    # A branch node names its proxies and, when the caller asked for a claim conflict, a row of
    # an archetype ladder too. The two are measured apart: the layout law is about the proxies sitting
    # after every ladder, and a shared row is by construction inside one, so folding them
    # together would report a working knob as a broken layout.
    planned_shared = [int(v) for v in plan["shared_rows"]]
    proxy_ids = sorted({int(r) for f in internals for r in f["written"]} - set(planned_shared))
    if proxy_ids != sorted(plan["proxy_rows"]):
        problems.append("internal node rows %s, planned %s" % (proxy_ids[:6], plan["proxy_rows"][:6]))
    after_ladders = bool(proxy_ids) and min(proxy_ids) >= plan["archetype_rows"]
    if plan["proxy_rows"] and not after_ladders:
        problems.append(
            "proxies start at %d, which is inside the archetype ladders ending at %d"
            % (min(proxy_ids), plan["archetype_rows"] - 1)
        )
    archetype_of_mesh = {int(row): i for i, row in enumerate(plan["mesh_rows"])}

    def _tied_archetypes_of(fact):
        # type: (Dict) -> Optional[int]
        row = fact["mesh_row"]
        return archetype_of_mesh.get(int(row)) if row is not None else None

    tied = [f["node"] for f in facts if f["tied"]]
    tied_archetypes = sorted({p for f in facts if f["tied"] for p in [_tied_archetypes_of(f)] if p is not None})
    nonmono = [f["node"] for f in facts if not f["monotonic"]]
    reply_monotonic = [
        f["node"] for f in facts if f["leaf"] and f["reply_list_monotonic"]
    ]
    reply_nonmono = [
        f["node"] for f in facts if f["leaf"] and not f["reply_list_monotonic"]
    ]
    # Item 5, in the spelling docs/CONTRACT.md 10.79 uses: a leaf's reply list is its voxel
    # chain with the mesh row appended after every level, so the list runs one entry past the
    # span. That last entry has the mesh row's error, which the bake stores as 0.0, so a span
    # that is itself stored fine to coarse still ends on a fall. ``reply_lists_mesh_tail`` is
    # the count of leaves whose reply list falls *only* there, which is the honest reading of a
    # shipped asset: the ladder is ordered and the mesh row is what breaks the sequence.
    # ``reply_lists_mesh_last_by_index`` asks the other question, the one a stored-order reader
    # answers: how many leaves carry a mesh row that indexes past every row of their own span, so
    # sorting the reply list by row puts the mesh row last. A fixture that allocates a mesh row
    # before each archetype's ladder has it first everywhere, which is why both are censuses here and
    # not assertions. ``tests/fixtures/synth_atree.asset_layout`` reports the same names for a
    # shipped asset, so a test can compare a fixture shape against the real one.
    reply_mesh_tail = [
        f["node"] for f in facts
        if f["leaf"] and f["mesh_row"] is not None and f["written"]
        and [pair[0] for pair in f["reply_list_descends_at"]] == [len(f["written"]) - 1]
    ]
    reply_mesh_last_row = [
        f["node"] for f in facts
        if f["leaf"] and f["mesh_row"] is not None and f["written"]
        and int(f["mesh_row"]) > max(int(v) for v in f["written"])
    ]
    if tie_end is not None and not tied:
        problems.append("tie_end %r wrote no tie group" % tie_end)
    # Which archetypes carry a tie is a layout fact, not an intention. The real bake puts a
    # duplicated coarse-end value on exactly one archetype, so a caller who says
    # ``tie_archetypes=[0]`` must see tied spans only under archetype 0: the count of tied nodes then
    # equals that archetype's leaf count, and every other archetype stays strictly ordered. Without this
    # check a knob that ties everything and a knob that ties one archetype look identical in the log.
    if tie_archetypes is not None:
        want = sorted(int(p) for p in tie_archetypes)
        if tied_archetypes != want:
            problems.append(
                "tie groups landed on archetypes %s, the caller asked for %s" % (tied_archetypes, want)
            )
        want_nodes = sum(int(plan["leaves"][p]) for p in want)
        if len(tied) != want_nodes:
            problems.append(
                "%d nodes carry a tie group, the named archetypes have %d leaves between them"
                % (len(tied), want_nodes)
            )
    if set(nonmono) - set(expect_descending or ()):
        problems.append(
            "spans the caller did not ask to descend read out of order: %s" % nonmono[:4]
        )
    if expect_descending and set(nonmono) != set(int(v) for v in expect_descending):
        problems.append(
            "the knob said nodes %s descend, the bytes say %s"
            % (sorted(int(v) for v in expect_descending), nonmono)
        )
    if mesh_row_error is None and not reply_nonmono:
        problems.append("no leaf reply list falls at the mesh row appended after its span")
    # The two claim shapes, measured from the node table rather than from the intention. A bake
    # reuses an archetype ladder across the leaves of that archetype, so "named twice" is normal; what is
    # not normal is a row a leaf and an internal node both reach, because the two place it under
    # different transforms. That split, not the count of users, is the conflict.
    leaf_of = {int(f["node"]) for f in leaves}
    internal_of = {int(f["node"]) for f in internals}
    leaf_users: Dict[int, List[int]] = {}
    internal_users: Dict[int, List[int]] = {}
    for fact in facts:
        node = int(fact["node"])
        for row in [int(v) for v in fact["written"]]:
            (internal_users if node in internal_of else leaf_users).setdefault(row, []).append(node)
        mesh = fact["mesh_row"]
        if mesh is not None:
            leaf_users.setdefault(int(mesh), []).append(node)
    named = set(leaf_users) | set(internal_users)
    unreferenced = sorted(set(range(int(counts["representations"]))) - named)
    if unreferenced != [int(v) for v in plan["orphan_rows"]]:
        problems.append(
            "rows no node reaches are %s, the plan said %s" % (unreferenced, plan["orphan_rows"])
        )
    conflicts = sorted(
        row for row in named
        if row in leaf_users and row in internal_users and internal_users[row] and leaf_users[row]
    )
    if conflicts != sorted(int(v) for v in plan["shared_rows"]):
        problems.append(
            "rows claimed by a leaf and an internal node are %s, the plan said %s"
            % (conflicts, plan["shared_rows"])
        )
    # The material range law of a shipped v5 bake, measured on the rows this writer just made.
    # A mesh row carries SHIPPED_RANGE_COUNT ranges, the pair of mask materials in the order
    # (0, 1), both non empty, tiling the row's own elements from element 0 upward without a gap
    # (docs/FORMAT.md 5). A voxel row carries the same 2 when its source used both materials, 1
    # when it used a single material, and none on an empty level: counted on the four files as
    # {0: 6, 1: 43, 2: 1175} on A, {0: 2, 1: 20, 2: 808} on B, {0: 2, 1: 14, 2: 620} on C and
    # {0: 2, 1: 6, 2: 156} on D, so the table is the sum of the per row counts and not twice the
    # row count. The gate used to demand 2 on every row of either kind -- true of the format 4
    # bakes it was written from, false of the merged reader's own v5 census -- and what it refuses
    # now is what stays illegal: a mesh row off the pair, a voxel row naming a count no shipped
    # file reaches, a pair row that names one material twice, a row whose ranges and elements
    # disagree about holding anything, empty ranges, and untiled ranges.
    range_rows = manifest["arrays"]["material_ranges"]
    range_hist: Dict[int, int] = {}
    mesh_range_hist: Dict[int, int] = {}
    voxel_range_hist: Dict[int, int] = {}
    range_tuples: Dict[Tuple[int, ...], int] = {}
    range_empty = 0
    range_untilled: List[int] = []
    range_hollow: List[int] = []
    range_double: List[Tuple[int, ...]] = []
    for index, row in enumerate(rows):
        owned = int(row["num_material_ranges"])
        first = int(row["first_material_range"])
        mine = [range_rows[first + offset] for offset in range(owned)]
        is_voxel = int(row["type"]) == REPRESENTATION_TYPE_VOXEL
        range_hist[owned] = range_hist.get(owned, 0) + 1
        bucket = voxel_range_hist if is_voxel else mesh_range_hist
        bucket[owned] = bucket.get(owned, 0) + 1
        key = tuple(int(r["material_index"]) for r in mine)
        range_tuples[key] = range_tuples.get(key, 0) + 1
        range_empty += sum(1 for r in mine if int(r["num_elements"]) == 0)
        elements = (
            int(row["num_bricks"]) if is_voxel else int(row["num_tris"])
        )
        if (owned == 0) != (elements == 0):
            range_hollow.append(index)
        if owned == SHIPPED_RANGE_COUNT and len(set(key)) != owned:
            range_double.append(key)
        cursor = 0
        tiled = True
        for r in mine:
            if int(r["first_element"]) != cursor:
                tiled = False
                break
            cursor += int(r["num_elements"])
        if not tiled or cursor != elements:
            range_untilled.append(index)
    if mesh_range_hist != {SHIPPED_RANGE_COUNT: sum(mesh_range_hist.values())}:
        problems.append(
            "material ranges per representation row are %s on the mesh rows, the shipped law is "
            "%d on every mesh row and 0, 1 or %d on a voxel row"
            % (sorted(mesh_range_hist.items()), SHIPPED_RANGE_COUNT, SHIPPED_RANGE_COUNT)
        )
    if set(voxel_range_hist) - {0, 1, SHIPPED_RANGE_COUNT}:
        problems.append(
            "voxel rows carry %s ranges, and a shipped voxel row names none on an empty level, "
            "one on a single material source or two on a pair" % sorted(voxel_range_hist)
        )
    if range_double:
        problems.append(
            "pair rows naming %s repeat a material index, and the shipped pair names the two "
            "mask materials with two distinct ids" % sorted(set(range_double))
        )
    if range_hollow:
        problems.append(
            "rows %s hold elements with no range, or name a range over nothing: an empty row is "
            "the 0 range case and a row that holds anything tiles it with at least one non empty "
            "range" % range_hollow[:6]
        )
    if range_empty:
        problems.append("%d material ranges are empty, and no shipped row holds one" % range_empty)
    if range_untilled:
        problems.append(
            "ranges of rows %s do not tile their own elements once" % range_untilled[:6]
        )
    # The node shape law of a shipped bake, measured on the nodes this writer just made. The
    # representation range law above is a statement about ROWS; this one is the statement about
    # NODES, and the two are easy to confuse because both are read out of the same census. A shipped
    # file (docs/review/w8_ladder_shape.py, all four tiers) splits ``voxel_index_count`` by node
    # kind: a leaf stores the ladder of the archetype it draws, 5 to 9 rows in tier A and 5 or 6 in
    # tier D, and a branch node stores one row, its proxy. The value 2 names no shipped span at all.
    # Here the same three facts are measured from ``arrays["nodes"]``, which is the record that went
    # into the file, so a plan that stops laying chains out this way fails the write instead of
    # leaving the reading to a document.
    node_rows = manifest["arrays"]["nodes"]
    mesh_to_archetype = {int(row): p for p, row in enumerate(plan["mesh_rows"])}
    claim_levels = len(plan["shared_rows"])
    claim_leaves = {
        int(n) for row in plan["shared_rows"] for n in leaf_users.get(int(row), [])
    }
    claim_branches = {
        int(n) for row in plan["shared_rows"] for n in internal_users.get(int(row), [])
    }
    shape_leaf: Dict[int, int] = {}
    shape_branch: Dict[int, int] = {}
    shape_total = 0
    shape_wrong_span: List[int] = []
    shape_wrong_ladder: List[int] = []
    shape_wrong_branch: List[int] = []
    shape_empty: List[int] = []
    written_of = {int(f["node"]): [int(v) for v in f["written"]] for f in facts}
    for index in range(len(node_rows)):
        row = node_rows[index]
        count = int(row["voxel_index_count"])
        shape_total += count
        is_leaf = int(row["child0"]) == K_INVALID_INDEX
        bucket = shape_leaf if is_leaf else shape_branch
        bucket[count] = bucket.get(count, 0) + 1
        if count == 0:
            shape_empty.append(index)
            continue
        # the span the node table names and the words in the index array are one fact read twice
        if count != len(written_of.get(index, [])):
            shape_wrong_span.append(index)
        if is_leaf:
            archetype = mesh_to_archetype.get(int(row["mesh_representation_index"]))
            want = ladder_span_expectation(plan, True, archetype,
                                           claim_levels if index in claim_leaves else 0)
            if want != count:
                shape_wrong_ladder.append(index)
        else:
            want = ladder_span_expectation(plan, False, None,
                                           claim_levels if index in claim_branches else 0)
            if want != count:
                shape_wrong_branch.append(index)
    shape_indices = int(counts["voxel_representation_indices"])
    if shape_total != shape_indices:
        problems.append(
            "node spans hold %d voxel representation indices, the index array holds %d"
            % (shape_total, shape_indices)
        )
    if shape_wrong_span:
        problems.append(
            "voxel_index_count disagrees with the words its span names at nodes %s"
            % shape_wrong_span[:6]
        )
    if shape_empty:
        problems.append("nodes %s store no voxel representation index" % shape_empty[:6])
    if shape_wrong_ladder:
        problems.append(
            "leaf spans at nodes %s do not store the ladder of the archetype they draw"
            % shape_wrong_ladder[:6]
        )
    if shape_wrong_branch:
        problems.append(
            "branch node spans at nodes %s do not store %d proxy levels%s"
            % (shape_wrong_branch[:6], plan["internal_levels"],
               (" plus %d claimed rows" % claim_levels) if claim_levels else "")
        )
    if shape_leaf and min(shape_leaf) < SHIPPED_LADDER_MIN:
        problems.append(
            "the shortest leaf span is %d rows, and a ladder has to hold a fine and a coarse row"
            % min(shape_leaf)
        )
    if problems:
        raise RuntimeError("bake asset does not match its plan: " + "; ".join(problems))
    groups = [
        {
            "node": f["node"],
            "span": f["written"],
            "lod_error": g["lod_error"],
            "positions": g["positions"],
            "representations": g["representations"],
            # The ruling and the positional answer, side by side. They are the same row
            # when the pair is listed in creation order and different rows when it is not,
            # which is the only way a test can tell the two rules apart.
            "winner_by_smallest_id": min(g["representations"]),
            "first_stored": g["representations"][0],
            "ids_ascending": g["representations"] == sorted(g["representations"]),
        }
        for f in facts
        for g in f["tie_groups"]
    ]
    sample = leaves[0] if leaves else None
    return {
        "interleave": plan["interleave"],
        "archetypes": plan["archetypes"],
        "mesh_rows": mesh_ids,
        "mesh_rows_contiguous": mesh_contiguous,
        "ladder_ranges": [[r[0], r[-1]] for r in plan["ladder_rows"]],
        "ladders": plan["ladders"],
        "leaves": plan["leaves"],
        "internal_levels": plan["internal_levels"],
        "proxy_rows": (
            [plan["archetype_rows"], plan["archetype_rows"] + len(plan["proxy_rows"]) - 1]
            if plan["proxy_rows"]
            else None
        ),
        "shared_row_range": ([plan["shared_rows"][0], plan["shared_rows"][-1]] if plan["shared_rows"] else None),
        "orphan_row_range": ([plan["orphan_rows"][0], plan["orphan_rows"][-1]] if plan["orphan_rows"] else None),
        "proxies_after_ladders": after_ladders,
        # The claim census: rows no node reaches, and rows a leaf and an internal node both
        # reach with their users. Both are empty on a plain bake, which is the point: a test
        # asserts the shape it asked for rather than a shape the writer happens to make.
        "orphan_rows": [int(v) for v in plan["orphan_rows"]],
        "shared_rows": conflicts,
        "shared_row_users": [
            {"row": row, "leaf_nodes": sorted(leaf_users.get(row, [])), "internal_nodes": sorted(internal_users.get(row, []))}
            for row in conflicts
        ],
        "law_mesh_is_span_minus_one": minus_one,
        "law_mesh_is_table_row_minus_one": table_law,
        "law_mesh_is_stored_span_minus_one": position_law,
        "law_mesh_is_stored_span_minus_one_by_accident": law_by_accident,
        "layout_laws_distinguishable": laws_distinguishable,
        "law_plan": plan["expect_layout_law"],
        "counts": {k: int(counts[k]) for k in ("nodes", "representations", "voxel_representation_indices", "instances")},
        "leaf_nodes": len(leaves),
        "internal_nodes": len(internals),
        "tied_nodes": tied,
        "tie_archetypes": (sorted(int(p) for p in tie_archetypes) if tie_archetypes is not None else None),
        "tied_archetypes": tied_archetypes,
        "tie_groups": groups,
        "tie_end": tie_end,
        "tie_lod_order": tie_lod_order,
        "tie_ids_ascending": sorted({g["ids_ascending"] for g in groups}),
        # Item 5, in the two spellings a caller can mean. The reply list of a leaf is its span
        # with the mesh row appended after the last level (docs/CONTRACT.md 10.79), so a leaf
        # whose span is stored fine to coarse still has one fall, at that appended row. Here
        # ``reply_lists`` is a count and the other three names are the node lists behind them;
        # ``tests/fixtures/synth_atree.asset_layout`` and ``BAKE_EVIDENCE`` report the same four
        # names as counts over a shipped asset, which is how a test compares the two.
        "nonmonotonic_spans": nonmono,
        "nonmonotonic_reply_lists": reply_nonmono,
        "reply_lists": sum(
            1 for f in facts if f["leaf"] and f["written"] and f["mesh_row"] is not None
        ),
        "monotonic_reply_lists": reply_monotonic,
        "reply_lists_mesh_tail": reply_mesh_tail,
        "reply_lists_mesh_last_by_index": reply_mesh_last_row,
        "reply_list_sample": (
            None
            if sample is None
            else {
                "node": sample["node"],
                "list": sample["reply_list"],
                "errors": sample["reply_list_errors"],
                "descends_at": sample["reply_list_descends_at"],
                "span": sample["written"],
                "mesh_row": sample["mesh_row"],
                "mesh_row_in_span": sample["mesh_row"] in set(sample["written"])
                if sample["mesh_row"] is not None
                else False,
                "finest_by_value": sample["finest_voxel_by_value"],
                "coarsest_by_value": sample["coarsest_voxel_by_value"],
                "ends_agree": sample["ends_agree"],
            }
        ),
        "mesh_row_errors": sorted({float(rows[row]["lod_error"]) for row in plan["mesh_rows"]}),
        "representation_kinds": [
            "voxel" if int(rows[row]["type"]) == REPRESENTATION_TYPE_VOXEL else "mesh"
            for row in range(int(counts["representations"]))
        ],
        # The measured range law of this file, published so a test and the review document read
        # the same numbers the writer enforced. ``num_materials`` is the material table the mask
        # bits are cut from, so a tuple can be checked against it without reopening the names.
        # ``histogram`` is ``num_material_ranges`` over every
        # representation row, ``mesh_histogram`` and ``voxel_histogram`` are the same split by kind:
        # format 5 pins the mesh rows at ``law`` and lets a voxel row name 0 (an empty level), 1
        # (a single material source) or 2; ``material_tuples`` shows how the rows of the table split
        # their elements, ``empty_rows`` counts the voxel rows that name none, and ``tiling_breaks``
        # counts rows whose ranges do not cover their own elements exactly once. The shipped files
        # report the same numbers in docs/review/w6_fixture_shape.md next to the replica.
        "material_range_law": {
            "rows": len(rows),
            "num_materials": int(counts["material_names"]),
            "histogram": sorted(range_hist.items()),
            "mesh_histogram": sorted(mesh_range_hist.items()),
            "voxel_histogram": sorted(voxel_range_hist.items()),
            "material_tuples": sorted((list(k), v) for k, v in range_tuples.items()),
            "empty_ranges": range_empty,
            "empty_rows": voxel_range_hist.get(0, 0),
            "single_rows": voxel_range_hist.get(1, 0),
            "tiling_breaks": len(range_untilled),
            "hollow_rows": len(range_hollow),
            "ranges": int(counts["material_ranges"]),
            "law": SHIPPED_RANGE_COUNT,
        },
        # The node side of the same census, published for the same reason: the ladder length a node
        # stores is not the range count a row carries, and a review round confused the two.
        # ``leaf_histogram`` and ``internal_histogram`` are ``voxel_index_count`` over the node table
        # split by ``child0``, ``span_total`` is their sum and ``index_array`` is the header count
        # the two must equal. ``matches_shipped`` is the shipped reading (docs/review/w8_ladder_shape.py):
        # one proxy level per branch node and a ladder of two or more per leaf. ``write_shape_asset``
        # deliberately breaks the first half, so the flag is a measurement, not a promise.
        "node_shape_law": {
            "nodes": len(node_rows),
            "leaf_histogram": sorted(shape_leaf.items()),
            "internal_histogram": sorted(shape_branch.items()),
            "leaf_nodes": sum(shape_leaf.values()),
            "internal_nodes": sum(shape_branch.values()),
            "span_total": shape_total,
            "index_array": shape_indices,
            "empty_spans": len(shape_empty),
            "wrong_leaf_spans": len(shape_wrong_ladder),
            "wrong_branch_spans": len(shape_wrong_branch),
            "short_ladders": sorted(k for k in shape_leaf if k < SHIPPED_LADDER_MIN),
            "twos": shape_leaf.get(2, 0) + shape_branch.get(2, 0),
            "branch_levels": plan["internal_levels"],
            "shipped_branch_levels": SHIPPED_BRANCH_LEVELS,
            "shipped_ladder_min": SHIPPED_LADDER_MIN,
            "matches_shipped": (
                set(shape_branch) in ({SHIPPED_BRANCH_LEVELS}, set())
                and all(k >= SHIPPED_LADDER_MIN for k in shape_leaf)
                and shape_total == shape_indices
                and not shape_empty
            ),
        },
        # The span census of the file. A bake tree has no empty span and no span that
        # reaches past the index array, so a nonzero entry here is the reader's evidence that
        # a knob landed rather than a claim about the format.
        "no_levels_on_leaves": [
            n for n in manifest["faults"]["order_report"]["empty_spans"]
            if n in {f["node"] for f in leaves}
        ],
        "empty_spans": list(manifest["faults"]["order_report"]["empty_spans"]),
        "spans_reaching_past_the_array": list(
            manifest["faults"]["order_report"]["spans_reaching_past_the_array"]
        ),
        "spans_naming_a_mesh_row": list(
            manifest["faults"]["order_report"]["spans_naming_a_mesh_row"]
        ),
        "ends_agree_on_every_span": manifest["faults"]["order_report"]["ends_agree_on_every_span"],
        "ends_agree_count": sum(1 for f in facts if f["ends_agree"]),
        # Nodes where the value rule and the stored order rule answer different rows. A
        # coarse tie leaves the fine end alone and moves the coarse end, so this list is the
        # exact set of spans on which "last stored word" is not "largest lod_error".
        "ends_disagree_nodes": [f["node"] for f in facts if not f["ends_agree"]],
    }


def bake_tie_nodes(manifest, end, want=2):
    # type: (Dict[str, object], str, int) -> List[int]
    """Node indices whose written span holds a tie at ``end`` of ``want`` rows or longer.

    ``end`` is ``"coarse"`` (the run reaches the last row of the span) or ``"fine"`` (it
    starts at the first). Read off ``manifest["faults"]["chain_facts"]``, which is the
    order the bytes carry, so a caller that pins its assertions gets the node ids of the
    tie it asked for rather than a node whose tie the writer happened to reorder away.
    """
    if end not in ("coarse", "fine"):
        raise ValueError("bake_tie_nodes end must be coarse or fine, got %r" % (end,))
    out = []
    for record in manifest["faults"]["chain_facts"]:
        errors = record["lod_errors"]
        if len(errors) < want or any(v is None for v in errors):
            continue
        run = errors[-want:] if end == "coarse" else errors[:want]
        if len(set(run)) == 1:
            out.append(int(record["node"]))
    return out


def write_ladder_asset(
    path: str,
    errors=None,
    levels=5,
    mesh_row_error=None,
    tie_end=None,
    tie_pairs=2,
    tie_lod_order="created",
    descending_nodes=None,
    compress=False,
):
    # type: (Optional[str], Optional[Sequence[float]], int, object, Optional[str], int, str, Optional[Sequence[int]], bool) -> Dict[str, object]
    """The smallest tree that can state a ladder question, with the caller's error run.

    Two archetypes, each with one mesh row and ``levels`` voxel levels drawn by two leaves, under
    one internal node that carries the proxy row: the layout law of a bake (mesh row then
    levels per archetype, proxies after every archetype ladder) in the fewest rows that still have an
    internal node and two sibling ladders, because a rule about the coarse end of a ladder
    needs a node that is not a leaf, and a single archetype satisfies the layout law by accident.

    ``errors`` overrides the generated run position by position, which is how a test states
    the exact sequence it wants the reader to walk: a run that repeats, a run whose first
    two entries are equal, a run whose last entry equals its middle. The writer sorts, so a
    run passed out of order is stored in sorted order and ``manifest["faults"]["chain_deviations"]``
    says so; for a span that is *itself* stored out of order pass ``descending_nodes``.

    ``descending_nodes`` is the bake shaped descending span: the node's chain is listed
    coarse to fine, which ``core.container.validate_tree`` stage 4 refuses, so an asset that
    aims the ladder gate at a realistic tree needs no byte editing at all. Name leaf nodes
    (``ladder_case.leaf_nodes``, and every one of them has ``levels`` rows to order); a span
    of one row has no order and the writer says so rather than writing a legal file.
    """
    if errors is not None:
        levels = len(list(errors))
        if levels < 2:
            raise ValueError("a ladder of %d levels has no end to rank" % levels)
    plan_ladders = [int(levels), int(levels)]
    ladder = (
        [float(v) for v in errors]
        if errors is not None
        else [0.125 * (2.0 ** step) for step in range(levels)]
    )
    if errors is None and tie_end is not None:
        # The bake writer applies its tie only to a run it generates itself, and this function
        # always hands it a run. Doing it here keeps ``requested_errors`` in ``ladder_case`` the
        # sequence the file carries, which is the thing a ladder test states its expectation from.
        pairs = min(int(tie_pairs), levels)
        if pairs < 2:
            raise RuntimeError("a ladder of %d levels cannot hold a tie of %d" % (levels, tie_pairs))
        if tie_end == "coarse":
            ladder = ladder[: levels - pairs] + [ladder[-1]] * pairs
        else:
            ladder = [ladder[0]] * pairs + ladder[pairs:]
    # Two archetypes, both with the same ladder, so the layout laws are distinguishable (a mesh
    # row of the second archetype is not the row before its ladder under the other interleave) and
    # a caller that names a node in ``descending_nodes`` always lands on a leaf span of the
    # stated length. One branch node above them carries the proxy row the bake puts last.
    manifest = write_bake_asset(
        path,
        archetypes=2,
        ladders=[int(levels), int(levels)],
        leaves=[2, 2],
        internal_levels=1,
        interleave="bake_interleaved",
        tie_end=tie_end if errors is None else None,
        tie_pairs=tie_pairs,
        tie_lod_order=tie_lod_order,
        mesh_row_error=mesh_row_error,
        descending_nodes=descending_nodes,
        compress=compress,
        ladder_errors=ladder,
    )
    manifest["name"] = "ladder_%dlevels%s" % (levels, "_tie_" + tie_end if tie_end else "")
    manifest["ladder_case"] = {
        "requested_errors": [float(v) for v in ladder],
        "stored_errors": manifest["bake_case"]["reply_list_sample"]["errors"],
        "reply_list": manifest["bake_case"]["reply_list_sample"]["list"],
        "mesh_row_error": manifest["bake_case"]["mesh_row_errors"],
        "tie_groups": manifest["bake_case"]["tie_groups"],
        "descending_nodes": list(descending_nodes or ()),
        "span_census": {
            "empty": manifest["faults"]["order_report"]["empty_spans"],
            "past_array": manifest["faults"]["order_report"]["spans_reaching_past_the_array"],
            "naming_a_missing_row": manifest["faults"]["order_report"]["spans_naming_a_missing_row"],
        },
    }
    return manifest


def write_orphan_asset(path: str, compress: bool = False, **kw):
    # type: (str, bool, **object) -> Dict[str, object]
    """A file that carries a representation row no node reaches.

    FORMAT.md section 7 refuses an unreferenced representation because no transform rule
    applies to it, and ``core.model.space_name`` is where that answer comes from, on request
    rather than at load: ``read_container`` accepts the file. The asset therefore has to be
    loadable, and the refusal has to be asked for, which is what a test needs to know.

    ``kw["count"]`` how many orphan rows to add (default 1). They are assembly space voxel
    rows coarser than every proxy, so the only thing that separates them from a proxy is that
    no node names them. The rest of the file is a two archetype bake, which is what makes the row
    unreferenced rather than merely unused by one node: ``bake_case["orphan_rows"]`` is checked
    against the users the node table actually states.
    """
    extra = int(kw.pop("count", 1))
    if extra < 1:
        raise ValueError("an orphan asset needs at least one row, got %d" % extra)
    kw.setdefault("archetypes", 2)
    kw.setdefault("ladders", [3, 3])
    kw.setdefault("leaves", [2, 2])
    kw.setdefault("internal_levels", 1)
    manifest = write_bake_asset(path, orphan_rows=extra, compress=compress, **kw)
    case = manifest["bake_case"]
    unreferenced = [int(v) for v in case["orphan_rows"]]
    if len(unreferenced) != extra:
        raise RuntimeError("asked for %d orphan rows, the file holds %s" % (extra, unreferenced))
    manifest["name"] = "orphan_%d" % extra
    manifest["orphan_case"] = {
        "orphan_rows": unreferenced,
        "kinds": [
            "voxel" if int(manifest["arrays"]["representations"][row]["type"]) == REPRESENTATION_TYPE_VOXEL else "mesh"
            for row in unreferenced
        ],
        "lod_errors": [float(manifest["arrays"]["representations"][row]["lod_error"]) for row in unreferenced],
        "spaces": [manifest["representation_space"][row] for row in unreferenced],
        "referenced_rows": int(manifest["counts"]["representations"]) - len(unreferenced),
        "loadable": True,
        "rule": "docs/FORMAT.md 7: a representation no node reaches has no transform rule",
    }
    return manifest


def write_claim_conflict_asset(path: str, compress: bool = False, **kw):
    # type: (str, bool, **object) -> Dict[str, object]
    """One voxel row claimed by a leaf and by an internal node at the same time.

    A leaf places it with the instance transform of its placement and an internal node
    places it in assembly space, so the row has two transforms and the file is ambiguous
    (docs/CONTRACT.md 10.86). Since wave 3 that answer comes from the container itself:
    stage 6 of ``validate_tree`` walks the claims in node order and refuses on load, with
    the same sentence ``core.model`` used to give lazily. Nothing in the twelve arrays says
    which space a row belongs to, only which nodes reach it, which is why the fixture can
    still write the file and check its own claim without the product.

    ``kw["count"]`` how many rows to put in the double claim (default 1). Each is a row of its
    own, laid after every proxy in builder space ``assembly`` and coarser than every row made
    before it, so no mesh row, ladder row or span position moves and every span still reads fine
    to coarse. The conflict is therefore the only defect in the file. One leaf of the first archetype
    and the root both name each row, and ``claim_case`` reports the users, kinds and spaces it
    measured from the tables rather than what the plan asked for.
    """
    extra = int(kw.pop("count", 1))
    if extra < 1:
        raise ValueError("a claim conflict needs at least one shared row, got %d" % extra)
    kw.setdefault("archetypes", 2)
    kw.setdefault("ladders", [3, 3])
    kw.setdefault("leaves", [2, 2])
    kw.setdefault("internal_levels", 1)
    manifest = write_bake_asset(path, shared_levels=extra, compress=compress, **kw)
    case = manifest["bake_case"]
    rows = manifest["arrays"]["representations"]
    users = case["shared_row_users"]
    if [entry["row"] for entry in users] != sorted(int(v) for v in case["shared_rows"]):
        raise RuntimeError("the shared rows are %s, their users are %s" % (case["shared_rows"], users))
    for entry in users:
        if not entry["leaf_nodes"] or not entry["internal_nodes"]:
            raise RuntimeError("row %d is not claimed by both a leaf and an internal node: %s" % (entry["row"], entry))
    # The double claim has to be the only thing wrong with the file, or a test that expects an
    # ambiguity refusal gets one for the layout instead. A reply list is allowed to fall, because
    # the mesh row the format states at 0.0 is appended after every span level (CONTRACT.md 10.84);
    # a stored span is not, and neither is a tie, which would move an end of ladder.
    report = manifest["faults"]["order_report"]
    if report["nodes_with_descending_span"] or case["tie_groups"]:
        raise RuntimeError(
            "the claim asset is not a clean ladder plus a claim: falling spans %s, tie groups %d"
            % (report["nodes_with_descending_span"], len(case["tie_groups"]))
        )
    manifest["name"] = "claim_conflict_%d" % extra
    manifest["claim_case"] = {
        "rows": [entry["row"] for entry in users],
        "spaces": [manifest["representation_space"][entry["row"]] for entry in users],
        "users": {str(entry["row"]): sorted(entry["leaf_nodes"] + entry["internal_nodes"]) for entry in users},
        "leaf_users": {str(entry["row"]): entry["leaf_nodes"] for entry in users},
        "internal_users": {str(entry["row"]): entry["internal_nodes"] for entry in users},
        "lod_errors": [float(rows[entry["row"]]["lod_error"]) for entry in users],
        "kinds": [
            "voxel" if int(rows[entry["row"]]["type"]) == REPRESENTATION_TYPE_VOXEL else "mesh"
            for entry in users
        ],
        "rule": "docs/CONTRACT.md 10.86: two transforms make the space ambiguous",
    }
    return manifest


def write_empty_ladder_asset(path: str, compress: bool = False, faults=None, **kw):
    # type: (str, bool, object, **object) -> Dict[str, object]
    """A tree that names no voxel level anywhere, so the index array is empty.

    This is the shape ``vci_array_empty_but_claimed`` needs: with no voxel rows there is no
    index array to point into, and a node whose span says otherwise points past its end at
    offset zero. On its own the file is legal (a mesh only tree reads), which is why it is a
    writer and not a fault: ``write_fault_asset("vci_array_empty_but_claimed")`` builds this
    tree and turns the one knob on.
    """
    reject_bake_kwargs(write_empty_ladder_asset, kw)
    builder = AtreeBuilder(
        num_tex_coords=2, has_tangents=True, has_vertex_colors=False, faults=faults
    )
    builder.add_material("MAT_EMPTY_A")
    builder.add_material("MAT_EMPTY_B")
    meshes = [
        builder.add_mesh_representation(
            MeshSpec(CUBE_POSITIONS, CUBE_TRIANGLES, [0] * 8 + [1] * 4), space=SPACE_LOCAL
        )
        for _ in range(2)
    ]
    instances = [
        builder.add_instance(make_transform(rotation_y(0.3 * step), (1.0, 1.0, 1.0), (0.6 * step, 0.0, 0.0)))
        for step in range(2)
    ]
    builder.add_group(meshes[0], [])
    for index in range(2):
        points = builder.world_positions(meshes[index])
        builder.add_node(
            instance_index=np.uint32(instances[index]),
            mesh_representation_index=np.uint32(meshes[index]),
            voxel_representations=[],
            bounds_min=points.min(axis=0),
            bounds_max=points.max(axis=0),
            lod_sphere=_sphere(points),
            lod_error=np.float32(0.0),
            parent_lod_error=np.float32(K_ROOT_PARENT_LOD_ERROR if index == 0 else 0.0),
            mip_level=np.uint32(0),
            child0=np.uint32(1) if index == 0 else K_INVALID_INDEX,
            child1=K_INVALID_INDEX,
        )
    manifest = builder.write(path, compress=compress)
    if int(manifest["counts"]["voxel_representation_indices"]) != 0:
        raise RuntimeError("a tree with no voxel levels still wrote %d index words" % manifest["counts"]["voxel_representation_indices"])
    if int(manifest["faults"]["clean_counts"]["representations"]) != len(meshes):
        raise RuntimeError("the clean table holds %s rows, expected %d" % (manifest["faults"]["clean_counts"]["representations"], len(meshes)))
    manifest["name"] = "empty_ladder"
    rows = projection_node_table(manifest)
    manifest["empty_case"] = {
        "mesh_rows": list(meshes),
        "node_count": int(manifest["counts"]["nodes"]),
        "index_words": int(manifest["faults"]["clean_counts"]["voxel_representation_indices"]),
        "voxel_rows": int(manifest["faults"]["clean_counts"]["representations"]) - len(meshes),
        # What the honest file says about spans: every node claims nothing. A fault knob
        # on top of this tree changes one of these numbers and nothing else.
        "spans": [[row["voxel_index_offset"], row["voxel_index_count"]] for row in rows],
        "empty_spans": [row["index"] for row in rows if not row["voxel_index_count"]],
    }
    if manifest["empty_case"]["index_words"] != 0 or manifest["empty_case"]["voxel_rows"] != 0:
        raise RuntimeError("a mesh only tree still wrote voxel rows: %s" % manifest["empty_case"])
    return manifest


def write_hollow_asset(path: str, leaves: int = 3, compress: bool = False) -> Dict[str, object]:
    # type: (str, int, bool) -> Dict[str, object]
    """A tree in which every node has a chosen row and no chosen row stores anything.

    The whole-asset verb has two answers and only one kind of file tells them apart: name every
    node whose row holds vertices or voxels, or, when no node does, name the roots.  No other
    writer in this file reaches the second answer.  ``write_bake_asset`` gives each of its leaves
    a mesh row and every ladder level some bricks, and ``write_empty_ladder_asset`` is mesh only,
    so on either of them "the nodes that store" and "the whole tree" are the same set and a
    fallback case passes by accident.  Format 5 refuses neither half of a hollow tree: the mesh
    lane is optional on a leaf (``FAULT_EXPECTATIONS["leaf_without_mesh"]`` reads "accept") and a
    voxel row may name no brick at all, which is what the root's proxy row of every shipped tier
    does.  This writer takes both halves together, on the same full binary tree the bake lays its
    proxies on.

    One empty row per node, so every node has a choice to resolve and no choice holds anything:
    an assembly space proxy on each branch node, a local space level on each leaf, errors falling
    from the root down so the parent coarser than child relation of a real bake still holds.
    ``manifest["hollow_case"]`` states the tree, and the writer refuses a file whose rows turn out
    to store a vertex or a voxel, because a fallback measured on a tree that stores something is
    not a fallback.
    """
    leaf_total = int(leaves)
    if leaf_total < 2:
        raise ValueError(
            "a hollow tree needs two leaves to have a branch node above them, got %d" % leaf_total
        )
    branches: List[Tuple[int, int, int]] = []
    _emit_binary_tree(leaf_total, 0, branches)
    branch_order = sorted(branches)
    branch_children = {node: (child0, child1) for node, child0, child1 in branch_order}
    parent_of: Dict[int, int] = {}
    for node, child0, child1 in branch_order:
        parent_of[child0] = node
        parent_of[child1] = node
    total = leaf_total + len(branch_order)

    builder = AtreeBuilder(num_tex_coords=1)
    builder.add_material("MAT_HOLLOW")
    rows: Dict[int, int] = {}
    for step, (node, _child0, _child1) in enumerate(branch_order):
        error = 4.0 + 2.0 * (len(branch_order) - step)
        rows[node] = int(
            builder.add_voxel_representation(VoxelSpec(error, []), space=SPACE_ASSEMBLY)
        )
    leaf_nodes = [index for index in range(total) if index not in branch_children]
    instances: Dict[int, int] = {}
    for step, node in enumerate(leaf_nodes):
        rows[node] = int(
            builder.add_voxel_representation(VoxelSpec(0.125 * (1 + step), []), space=SPACE_LOCAL)
        )
        instances[node] = builder.add_instance(
            make_transform(rotation_y(0.3 * step), (1.0, 1.0, 1.0), (0.6 * step, 0.0, 0.0))
        )
    for index in range(total):
        row = rows[index]
        parent = parent_of.get(index)
        fields = {
            "voxel_representations": [row],
            "lod_error": np.float32(builder.voxel_specs[row].lod_error),
            "parent_lod_error": np.float32(
                K_ROOT_PARENT_LOD_ERROR if parent is None
                else builder.voxel_specs[rows[parent]].lod_error
            ),
            "mip_level": np.uint32(_subtree_height(index, branch_children)),
        }
        if index in branch_children:
            child0, child1 = branch_children[index]
            builder.add_node(child0=np.uint32(child0), child1=np.uint32(child1), **fields)
        else:
            builder.add_node(instance_index=np.uint32(instances[index]), **fields)

    manifest = builder.write(path, compress=compress)
    table = projection_representation_table(manifest)
    storing = [
        int(row["representation_index"]) for row in table
        if int(row["num_verts"]) or int(row["num_voxels"])
    ]
    if storing:
        raise RuntimeError("a hollow asset wrote rows that store geometry: %s" % storing)
    if len(table) != total:
        raise RuntimeError("the hollow tree holds %d rows, expected one per node of %d" % (len(table), total))
    claimed = sorted({node for row in table for node in row["users"]})
    unclaimed = [index for index in range(total) if index not in claimed]
    if unclaimed:
        raise RuntimeError("nodes %s name no row at all, so the file is not hollow on every node" % unclaimed)
    manifest["name"] = "hollow_tree"
    manifest["hollow_case"] = {
        "nodes": total,
        "roots": [int(branch_order[0][0])],
        "branch_nodes": [int(node) for node, _child0, _child1 in branch_order],
        "leaf_nodes": leaf_nodes,
        "rows": [int(rows[index]) for index in range(total)],
        "mesh_rows": [],
        "empty_rows": len(table),
        "store_rows": storing,
        "counts": {
            key: int(manifest["counts"][key]) for key in ("nodes", "representations", "instances")
        },
    }
    return manifest


def _bake_builder(plan, **kw):
    # type: (Dict[str, object], **object) -> AtreeBuilder
    """A builder whose mesh row error lane matches what the plan states.

    The plan is not read here: it is asserted by the caller's layout checks. Passing it in
    keeps the signature honest about which knobs a bake writer owns, and an unexpected key
    is a failure rather than a silently dropped argument.
    """
    owned = ("num_tex_coords", "has_tangents", "has_vertex_colors", "mesh_row_error", "faults")
    unknown = sorted(set(kw) - set(owned))
    if unknown:
        raise ValueError(
            "a bake builder takes %s, got %s" % (list(owned), unknown)
        )
    return AtreeBuilder(
        num_tex_coords=int(kw.pop("num_tex_coords", 2)),
        has_tangents=bool(kw.pop("has_tangents", True)),
        has_vertex_colors=bool(kw.pop("has_vertex_colors", False)),
        mesh_row_error=kw.pop("mesh_row_error", None),
        faults=kw.pop("faults", None),
    )




def bake_fault_ladder(
    path,
    end="coarse",
    chain_nodes=None,
    tie_lod_order="swapped",
    tie_pairs=2,
    archetypes=7,
    internal_levels=1,
    scale=8,
    compress=False,
    **kw
):
    # type: (str, str, Optional[Sequence[int]], str, int, int, int, int, bool, **object) -> Dict[str, object]
    """One bake shaped descending span on a tie node, with the ladder gate in mind.

    The two facts are combined deliberately: the span descends (``Faults(chain_order=
    "reversed")`` on ``chain_nodes``, which ``core.container.validate_tree`` stage 4 refuses)
    and the node it descends on is a node whose ladder carries a tie at ``end``. On a
    reversed span the tie run moves to the opposite end of the stored order, so the winner
    by "smallest LOD index" and the winner by "first row of the run" are different rows, and
    the same is true of the node's neighbours, which are untouched. ``chain_nodes=None``
    picks the tie nodes the tie writer already produced (see ``bake_tie_nodes``), so the
    default is the asset the evidence script describes: every tie node descends, every other
    node reads ascending.

    Returns the bake manifest of the file, with ``bake_case.fault_ladder`` stating which
    nodes the knob reversed and which tie groups they carry.
    """
    if chain_nodes is None and kw.get("descending_nodes"):
        # An alias, so a caller that speaks the bake writer's word still aims the knob.
        chain_nodes = [int(v) for v in kw.pop("descending_nodes")]
    if chain_nodes is None:
        probe = write_bake_asset(
            path, archetypes=archetypes, internal_levels=internal_levels, scale=scale,
            tie_end=end, tie_pairs=tie_pairs, tie_lod_order=tie_lod_order, compress=compress,
            **kw
        )
        chosen = bake_tie_nodes(probe, end, want=tie_pairs)
        if not chosen:
            raise RuntimeError("no node carries a %s tie of %d rows" % (end, tie_pairs))
    manifest = write_bake_asset(
        path,
        archetypes=archetypes,
        internal_levels=internal_levels,
        scale=scale,
        tie_end=end,
        tie_pairs=tie_pairs,
        tie_lod_order=tie_lod_order,
        descending_nodes=chain_nodes if chain_nodes is not None else chosen,
        compress=compress,
        faults=Faults.for_kind(
            "descending_chain", nodes=list(chain_nodes) if chain_nodes is not None else list(chosen)
        ),
        **kw
    )
    deviations = manifest["faults"]["chain_deviations"]
    reversed_nodes = sorted(int(d["node"]) for d in deviations if d["direction"] == "descending")
    tied = bake_tie_nodes(manifest, end, want=tie_pairs)
    case = manifest["bake_case"]
    case["fault_ladder"] = {
        "end": end,
        "requested": sorted(int(v) for v in (chain_nodes if chain_nodes is not None else chosen)),
        "descending_nodes": reversed_nodes,
        "tie_nodes": tied,
        # The tie groups that survive the reversal, and whether their ids still ascend.
        "groups_on_reversed_nodes": [g for g in case["tie_groups"] if g["node"] in reversed_nodes],
        "other_spans_ascend": not [n for n in case["nonmonotonic_spans"] if n not in reversed_nodes],
        "rule": "core.container.validate_tree stage 4 / docs/CONTRACT.md 10.82",
    }
    if case["nonmonotonic_spans"] != reversed_nodes:
        raise RuntimeError(
            "the knob descended %s, the bytes say %s" % (reversed_nodes, case["nonmonotonic_spans"])
        )
    if chain_nodes is not None and sorted(case["nonmonotonic_spans"]) != sorted(int(v) for v in chain_nodes):
        raise RuntimeError("the requested nodes are not the descended ones")
    manifest["name"] = "bake_fault_ladder_%s" % end
    return manifest


def write_fault_asset(path: str, kind: str = "tail_bytes", compress: bool = False, **kw) -> Dict[str, object]:
    # type: (str, str, bool, **object) -> Dict[str, object]
    """One asset that is exactly one of FAULT_EXPECTATIONS, and nothing else.

    Every kind builds a tree that is otherwise honest, so a reader that refuses it can
    only be refusing the one defect. ``manifest["faults"]`` carries the byte offsets;
    ``manifest["fault_expectation"]`` says whether the format calls the file corrupt.
    """
    if kind not in FAULT_EXPECTATIONS:
        raise ValueError("unknown fault %r, the kinds are %s" % (kind, sorted(FAULT_EXPECTATIONS)))
    if kind == "vci_array_empty_but_claimed":
        # The claim needs a tree that has no index array at all, so it cannot ride on the
        # default asset, where a span past the end is a different defect.
        manifest = write_empty_ladder_asset(
            path, compress=compress, faults=Faults.for_kind(kind, **kw)
        )
    elif kind in BYTE_FAULT_KINDS:
        manifest = write_default_asset(path, compress=compress, faults=Faults.for_kind(kind, **kw))
        if not manifest["faults"]["declared"]:
            raise RuntimeError("fault %r declared no knob" % kind)
    elif kind in MODEL_SHAPE_KINDS:
        manifest = (
            write_orphan_asset(path, compress=compress, **kw)
            if kind == "unreferenced_representation"
            else write_claim_conflict_asset(path, compress=compress, **kw)
        )
    elif kind == "internal_coarse_tie":
        manifest = write_shape_asset(path, internal_levels=2, internal_tie=True, compress=compress, **kw)
    elif kind in TIE_FAULT_KINDS:
        manifest = write_tie_asset(
            path,
            end=str(kw.pop("end", TIE_ENDS[kind])),
            swap=bool(kind == "tie_stable_order" or kw.pop("swap", False)),
            compress=compress,
            **kw,
        )
    else:
        if kind == "internal_two_levels":
            manifest = write_shape_asset(path, internal_levels=2, compress=compress, **kw)
        elif kind == "internal_no_levels":
            manifest = write_shape_asset(path, internal_levels=0, compress=compress, **kw)
        else:
            manifest = write_shape_asset(path, internal_levels=0, only_leaf=True, compress=compress, **kw)
    declared = manifest["faults"]["declared"]
    if kind in BYTE_FAULTS and not declared:
        raise RuntimeError("fault %r declared no knob" % kind)
    if kind in FAULT_EXPECTATIONS and FAULT_EXPECTATIONS[kind] == "refuse":
        layer, fragment = REFUSAL_TEXTS[kind]
        if layer is None or fragment is None:
            raise RuntimeError("a refuse row must state the refusal it aims at: %s" % kind)
        manifest["fault_refusal"] = {"layer": layer, "message_contains": fragment}
    if kind in FAULT_NOTES:
        manifest["fault_note"] = FAULT_NOTES[kind]
    manifest["fault_kind"] = kind
    manifest["fault_expectation"] = FAULT_EXPECTATIONS[kind]
    if manifest["faults"]["expectation"] != FAULT_EXPECTATIONS[kind] and manifest["faults"]["declared"]:
        raise RuntimeError(
            "knob %r expects %s, the table says %s"
            % (kind, manifest["faults"]["expectation"], FAULT_EXPECTATIONS[kind])
        )
    return manifest


def fault_kinds() -> List[str]:
    """Every name write_fault_asset accepts, in the order of the fault list."""
    return list(FAULT_EXPECTATIONS)


#: Every shape asset, by the name a test asks for, with the call that makes it. This is the
#: surface the round 3 goals are about: the bake layout, the tie ruling at either end, a span
#: that is not monotonic, and the two claim shapes no shipped bake carries. ``self_check`` runs
#: the whole table in both framings and checks each file against its own manifest, so a layout
#: that stops agreeing with its plan fails here rather than in a reader's test. The rule column
#: is what the shape is evidence about, for whoever reads this file instead of running it.
SHAPE_ASSETS = {
    "bake": (
        lambda path, compress: write_bake_asset(path, compress=compress),
        "mesh rows non contiguous, proxies after every ladder, one leaf per instance",
    ),
    "bake_meshes_first": (
        lambda path, compress: write_bake_asset(path, interleave="meshes_first", compress=compress),
        "the same tree with mesh rows contiguous: span[0] - 1 is not a mesh row",
    ),
    "bake_tie_coarse": (
        lambda path, compress: write_bake_asset(path, tie_end="coarse", tie_lod_order="swapped", compress=compress),
        "a coarse tie listed in the opposite creation order: smallest id wins, not first row wins",
    ),
    "bake_tie_fine": (
        lambda path, compress: write_bake_asset(path, tie_end="fine", compress=compress),
        "a tie at the fine end, which no shipped bake carries",
    ),
    "bake_tie_archetype0": (
        lambda path, compress: write_bake_asset(
            path, archetypes=3, ladders=[4, 3, 5], leaves=[6, 7, 8],
            tie_end="coarse", tie_archetypes=[0], compress=compress
        ),
        "a coarse tie on one archetype only, which is how a shipped bake states it (A on archetype 0)",
    ),
    "bake_replica_A": (
        lambda path, compress: write_bake_asset(path, compress=compress, **bake_evidence_kwargs("A")),
        "asset A's real archetype layout from BAKE_EVIDENCE alone: 7 archetypes, 56 ladder rows, "
        "proxies from 56, 94 tied leaves on archetype 0 and none elsewhere, no shipped file needed",
    ),
    "bake_descending": (
        lambda path, compress: write_bake_asset(
            path, internal_levels=2, descending_nodes=(1,), compress=compress
        ),
        "a stored span that is not fine to coarse, on a branch node that carries two levels",
    ),
    "bake_fault_ladder": (
        lambda path, compress: bake_fault_ladder(path, archetypes=2, scale=1, compress=compress),
        "a tie node whose span also descends, so the end by value and the end by position differ",
    ),
    "bake_orphans": (
        lambda path, compress: write_orphan_asset(path, compress=compress),
        "rows no node reaches, which FORMAT.md 7 refuses for want of a transform rule",
    ),
    "bake_claim_conflict": (
        lambda path, compress: write_claim_conflict_asset(path, compress=compress),
        "rows a leaf and an internal node both name, which CONTRACT.md 10.86 calls ambiguous",
    ),
    "bake_empty_ladder": (
        lambda path, compress: write_empty_ladder_asset(path, compress=compress),
        "a tree that names no voxel level, so the index array is empty",
    ),
    "ladder_ties": (
        lambda path, compress: write_ladder_asset(path, levels=6, tie_end="fine", compress=compress),
        "a long parameterised ladder tied at the fine end, where the shipped files never tie",
    ),
    "tie_both_ends": (
        lambda path, compress: write_tie_asset(path, end="both", compress=compress),
        "one ladder tied at both ends, so a span position answer and a value answer split twice",
    ),
    "shape_internal_tie": (
        lambda path, compress: write_shape_asset(
            path, internal_levels=3, internal_tie=True, compress=compress
        ),
        "a tie on an internal node span, which no shipped asset has because each carries one level",
    ),
    "shape_internal_tie_swapped": (
        lambda path, compress: write_shape_asset(
            path, internal_levels=3, internal_tie="swapped", compress=compress
        ),
        "the same tie listed in descending id order, so first row and smallest id split",
    ),
}

#: ``FAULT_EXPECTATIONS`` speaks of the format ("accept", "refuse", "unruled"); the reader column
#: of the self check speaks of what a caller can do with the file, and these are the same three
#: words in that vocabulary.
READER_EXPECTATIONS = {"accept": "load", "refuse": "refuse", "unruled": "unruled"}


def reader_detail(refusal):
    # type: (Optional[Dict[str, object]]) -> str
    """``"container:references voxel representation"`` for a refuse row, empty otherwise."""
    if not refusal:
        return ""
    return "%s:%s" % (refusal.get("layer"), refusal.get("message_contains"))


#: What a v4 reader does with each shape asset, measured by opening the written file through
#: ``atreeviewer.core.container.read_container`` and ``array_views`` on main at 93b3663. Three
#: verdicts, because the container and the display layer answer at different moments:
#:
#: ``"load"``   the file opens and the tree reads. A tie, a non contiguous mesh block and a
#:              proxy row after every ladder are all here, which is the point of the table.
#: ``"refuse"`` the container refuses during ``array_views``, so no reader ever reaches a node of
#:              the file. ``bake_claim_conflict`` is the stage 6 shape: the sentence that used to
#:              come from ``core.model`` lazily is now an on load refusal, with the same words.
#: ``"lazy"``   the file opens and only a display query refuses it, which is what an unreferenced
#:              row still is (FORMAT.md 7 has no transform rule to apply to it).
#:
#: The fragment column is the part of the message a test should match, and it is taken from
#: :data:`synth_atree.REFUSAL_TEXTS` where a fault kind states the same rule, so one change moves
#: both. This is a published claim, not a self check: the fixture never imports the product, and
#: the reader suite is what re-measures it.
SHAPE_VERDICTS = {
    "bake": ("load", None, None),
    "bake_meshes_first": ("load", None, None),
    "bake_tie_coarse": ("load", None, None),
    "bake_tie_fine": ("load", None, None),
    "bake_tie_archetype0": ("load", None, None),
    "bake_replica_A": ("load", None, None),
    "bake_descending": ("refuse", "container", REFUSAL_TEXTS["descending_chain"][1]),
    "bake_fault_ladder": ("refuse", "container", REFUSAL_TEXTS["descending_chain"][1]),
    "bake_orphans": ("lazy", "model", REFUSAL_TEXTS["unreferenced_representation"][1]),
    "bake_claim_conflict": ("refuse", "container", REFUSAL_TEXTS["space_claim_conflict"][1]),
    # The container loads an empty ladder. It also leaves a mesh row nothing reaches, because the
    # shape gives its one leaf no levels, so the display answer about that row is the lazy
    # unreferenced one. Both halves are stated here because a test that only asks the container
    # would read this as a plain load.
    "bake_empty_ladder": ("lazy", "model", REFUSAL_TEXTS["unreferenced_representation"][1]),
    "ladder_ties": ("load", None, None),
    "tie_both_ends": ("load", None, None),
    "shape_internal_tie": ("load", None, None),
    "shape_internal_tie_swapped": ("load", None, None),
}


#: Where the product's answer for a fault asset differs from what the fault's own expectation
#: implies, asset name by asset name. Two entries, both measured by opening the file the self
#: check wrote with ``atreeviewer.core.container.read_container`` at 93b3663, and both about the
#: container rather than the file:
#:
#: ``tail_bytes_lz4``
#:     loads. The trailing byte check compares the file length to ``payload_size``, which is the
#:     compressed length on this path, so bytes appended after a decoded lz4 frame are invisible.
#:     The raw sibling is refused for exactly those bytes, so the same defect has two answers and
#:     a test that wants the sentence has to name the variant.
#: ``vci_names_mesh_row_raw`` / ``_lz4``
#:     refused, but not by a rule about mesh rows. A mesh row carries ``lod_error`` 0.0, so the
#:     row appearing inside a ladder reads to stage 4 as a span that is not stored fine to coarse.
#:     The format still has no rule saying a voxel span may not name a mesh row, which is why this
#:     fault's own expectation stays ``unruled`` and only the reader column changes here: a mesh
#:     row storing a larger error would load unchanged.
FAULT_READER_VERDICTS = {
    "tail_bytes_lz4": ("load", ""),
    # The container loads an unreferenced row and the model answers about it, which is the same
    # sentence :data:`SHAPE_VERDICTS` records for ``bake_orphans``. The fault's own expectation
    # stays ``refuse`` because the format does have an answer; only the moment changes.
    "unreferenced_representation_raw": ("lazy", "model:%s" % REFUSAL_TEXTS["unreferenced_representation"][1]),
    "unreferenced_representation_lz4": ("lazy", "model:%s" % REFUSAL_TEXTS["unreferenced_representation"][1]),
    "vci_names_mesh_row_raw": ("refuse", "container:%s" % REFUSAL_TEXTS["descending_chain"][1]),
    "vci_names_mesh_row_lz4": ("refuse", "container:%s" % REFUSAL_TEXTS["descending_chain"][1]),
}


def self_check(out_dir: Optional[str] = None, verbose: bool = True) -> Dict[str, object]:
    """Write every fault kind, every shape in ``SHAPE_ASSETS`` and every honest asset, then
    check the bytes back.

    This is the fixture proving its own claims: each file must satisfy
    ``synth_atree.verify_written``, which requires the declared defect to be present at
    the recorded offset and no undeclared defect to appear, and each shape asset must agree
    with the layout plan its writer was handed. It asks nothing of a reader, so it stays
    green whatever dev6's gates do; what a reader does with each shape is the published
    ``reader`` column, taken from :data:`SHAPE_VERDICTS` for shapes and from
    ``FAULT_EXPECTATIONS`` plus ``REFUSAL_TEXTS`` for faults, and a reader test re-measures it.

    The last step compares ``BAKE_EVIDENCE`` to the shipped assets, when this machine has them,
    through :func:`verify_bake_evidence`. It prints ``SKIP`` when the directory is absent so the
    self check stays runnable on a machine without the contract assets.

    Returns ``{"kinds": name -> {"verdict", "edits", "deviations", "path"}, "problems":
    [...], "honest": {name: sha256}}``.
    """
    import hashlib

    try:  # imported as a package by the harness
        from tests.fixtures.synth_atree import verify_written
    except ImportError:  # executed with tests/fixtures on sys.path
        from synth_atree import verify_written  # type: ignore

    base = out_dir or tempfile.mkdtemp(prefix="atree_fault_platform_")
    os.makedirs(base, exist_ok=True)
    kinds: Dict[str, object] = {}
    problems: List[str] = []
    for kind in fault_kinds():
        for compress in (False, True):
            tag = "%s_%s" % (kind, "lz4" if compress else "raw")
            path = os.path.join(base, tag + ".atree")
            try:
                manifest = write_fault_asset(path, kind, compress=compress)
                info = verify_written(path, manifest)
                faults = manifest["faults"]
                # The reader column is what the product answers, which the fault's own expectation
                # only implies: two assets differ from it, and FAULT_READER_VERDICTS says which.
                override = FAULT_READER_VERDICTS.get(tag)
                kinds[tag] = {
                    "verdict": "written",
                    "expectation": manifest["fault_expectation"],
                    "reader": override[0] if override else READER_EXPECTATIONS[manifest["fault_expectation"]],
                    "reader_detail": override[1] if override else reader_detail(manifest.get("fault_refusal")),
                    "kind": kind,
                    "path": path.replace("\\", "/"),
                    "file_size": int(manifest["file_size"]),
                    "byte_edits": list(faults["byte_edits"]),
                    "chain_deviations": list(faults["chain_deviations"]),
                    "trailing_bytes": int(info["trailing_bytes"]),
                    "unknown_flag_bits": int(info["unknown_flag_bits"]),
                    "sha256": hashlib.sha256(open(path, "rb").read()).hexdigest(),
                }
            except Exception as exc:  # a knob that does not survive its own check
                kinds[tag] = {"verdict": "raise", "kind": kind, "detail": "%s: %s" % (type(exc).__name__, exc)}
                problems.append(tag)
    for tag in sorted(SHAPE_ASSETS):
        make, _rule = SHAPE_ASSETS[tag]
        for compress in (False, True):
            name = "%s_%s" % (tag, "lz4" if compress else "raw")
            path = os.path.join(base, name + ".atree")
            try:
                manifest = make(path, compress)
                verify_written(path, manifest)
                case = (
                    manifest.get("bake_case")
                    or manifest.get("ladder_case")
                    or manifest.get("shape_case")
                    or manifest.get("empty_case")
                    or manifest.get("tie_case")
                    or manifest.get("fault_ladder_case")
                )
                if case is None:
                    raise RuntimeError("%s published no case record" % tag)
                if manifest.get("shape_rule") is None:
                    # ensure_shape_asset publishes the rule on the way out; the table is the
                    # other source, and a shape without a sentence is a shape nobody can test.
                    manifest["shape_rule"] = _rule
                counts = manifest["counts"]
                if tag not in SHAPE_VERDICTS:
                    raise RuntimeError(
                        "%s has no SHAPE_VERDICTS row, so the self check cannot state what a "
                        "reader does with the file it just wrote" % tag
                    )
                verdict, layer, fragment = SHAPE_VERDICTS[tag]
                kinds[name] = {
                    "verdict": "written",
                    # What the container does with the file, which is the same question a fault
                    # row's ``fault_expectation`` answers. A shape the container loads but the
                    # model or the ladder gate answers about ("lazy") is still an accepted file,
                    # so the two columns agree here rather than contradicting each other.
                    "expectation": "refuse" if verdict == "refuse" else "accept",
                    "reader": verdict,
                    "reader_detail": ("%s:%s" % (layer, fragment)) if layer else "",
                    "kind": tag,
                    "path": path.replace("\\", "/"),
                    "file_size": int(manifest["file_size"]),
                    "byte_edits": list(manifest["faults"]["byte_edits"]),
                    "chain_deviations": list(manifest["faults"]["chain_deviations"]),
                    "counts": {k: int(counts[k]) for k in ("nodes", "representations", "voxel_representation_indices")},
                    "sha256": hashlib.sha256(open(path, "rb").read()).hexdigest(),
                }
            except Exception as exc:  # a shape that does not agree with its own plan
                kinds[name] = {"verdict": "raise", "kind": tag, "detail": "%s: %s" % (type(exc).__name__, str(exc)[:220])}
                problems.append(name)
    honest: Dict[str, str] = {}
    for tag, writer in (("default", write_default_asset), ("torture", write_torture_asset)):
        for compress in (False, True):
            name = "%s_%s" % (tag, "lz4" if compress else "raw")
            path = os.path.join(base, name + ".atree")
            manifest = writer(path, compress=compress)
            verify_written(path, manifest)
            honest[name] = hashlib.sha256(open(path, "rb").read()).hexdigest()
            kinds[name] = {
                "verdict": "written",
                "expectation": "accept",
                "reader": "load",
                "reader_detail": "",
                "path": path.replace("\\", "/"),
                "file_size": int(manifest["file_size"]),
                "byte_edits": [],
                "chain_deviations": [],
            }
    evidence: Dict[str, object] = {}
    try:
        from tests.fixtures.synth_atree import assets_dir as _assets_dir
    except ImportError:
        from synth_atree import assets_dir as _assets_dir  # type: ignore
    have_assets = os.path.isdir(_assets_dir(None)) and bool(
        [n for n in ("A", "B", "C", "D") if os.path.isfile(os.path.join(
            _assets_dir(None), "Tree_Yoshino_Cherry_01_%s.atree" % n))]
    )
    if have_assets:
        # The replica half of verify_bake_evidence writes the four shipped layouts again, and the
        # shape table already carries one of them, so the self check asks only for the measured
        # half here and leaves the rest to whoever calls the function directly.
        evidence = verify_bake_evidence(out_dir=base, write_replicas=False)
        problems.extend(evidence["problems"])
    if verbose:
        for tag in sorted(kinds):
            row = kinds[tag]
            if row["verdict"] != "written":
                print("  FAIL  %-34s %s" % (tag, row.get("detail", "")))
                continue
            edits = len(row.get("byte_edits") or [])
            devs = len(row.get("chain_deviations") or [])
            print("  ok    %-34s expect %-6s reader %-7s %-44s edits=%d chain_deviations=%d size=%d"
                  % (tag, row["expectation"], row.get("reader", "-"),
                     row.get("reader_detail") or "", edits, devs, int(row.get("file_size") or 0)))
        for tag in sorted(honest):
            print("  sha   %-34s %s" % (tag, honest[tag]))
        if evidence:
            for tag in sorted(evidence["rows"]):
                measured = evidence["rows"][tag]["measured"]
                print("  bake  %-4s measured %s reply %s" % (tag, {
                    key: measured[key] for key in (
                        "nodes", "representations", "voxel_representation_indices", "instances",
                        "internal_first_row", "runs", "tied_archetypes", "tied_nodes")},
                    {key: measured[key] for key in (
                        "reply_lists", "monotonic_reply_lists", "reply_lists_mesh_tail",
                        "reply_lists_mesh_last_by_index")}))
        else:
            print("  bake  SKIP  no shipped assets under %s" % _assets_dir(None).replace("\\", "/"))
        print("  %s (%d assets, %d problems)" % ("SELF CHECK PASSED" if not problems else "SELF CHECK FAILED",
                                                 len(kinds), len(problems)))
    return {"kinds": kinds, "problems": problems, "honest": honest, "bake_evidence": evidence,
            "dir": base.replace("\\", "/")}


def default_asset_path(cache_dir: str) -> str:
    return os.path.join(cache_dir, "tiny_tree.atree").replace("\\", "/")


def ensure_default_asset(cache_dir: str, compress: bool = False) -> Dict[str, object]:
    path = os.path.join(cache_dir, "tiny_tree_compressed.atree" if compress else "tiny_tree.atree")
    manifest = write_default_asset(path, compress=compress)
    return manifest


def ensure_torture_asset(cache_dir: str, compress: bool = True) -> Dict[str, object]:
    path = os.path.join(cache_dir, "brick_torture.atree")
    return write_torture_asset(path, compress=compress)


def bake_asset_path(cache_dir: str, name: str = "bake", compress: bool = False) -> str:
    # type: (str, str, bool) -> str
    """Where ``ensure_bake_asset`` will put ``name``, so a test can pass a path to a reader."""
    suffix = "_lz4" if compress else "_raw"
    return os.path.join(cache_dir, "%s%s.atree" % (name, suffix)).replace("\\", "/")


def ensure_bake_asset(cache_dir: str, name: str = "bake", compress: bool = False, **kw):
    # type: (str, str, bool, **object) -> Dict[str, object]
    """One bake shaped asset in ``cache_dir``, with its layout plan checked against its bytes.

    ``kw`` goes to ``write_bake_asset``, which already asserts every claim of
    ``manifest["bake_case"]`` before it returns, so a caller gets either a file whose mesh rows,
    ladder ranges, tie groups and claim census are what the manifest says, or a raise. A test
    that only needs the default asset A layout calls this with no keyword; a test that needs a
    shape names it: ``tie_end="coarse", tie_lod_order="swapped"`` for the tie ruling,
    ``descending_nodes=(1,)`` for a span that is not fine to coarse, ``orphan_rows=2`` or
    ``shared_levels=1`` for the two claim shapes.

    ``name`` picks the file name so two shapes can live in one directory, and the manifest keeps
    it, which is what makes a failure message say which asset it came from.
    """
    path = bake_asset_path(cache_dir, name, compress)
    manifest = write_bake_asset(path, compress=compress, **kw)
    if manifest.get("name") in (None, ""):
        manifest["name"] = name
    return manifest


def ensure_shape_asset(cache_dir: str, tag: str, compress: bool = False):
    # type: (str, str, bool) -> Dict[str, object]
    """The asset ``SHAPE_ASSETS[tag]`` describes, written into ``cache_dir``.

    One entry point for the whole table, so a test asks for a shape by the name this file
    documents instead of by the keyword list that produces it. An unknown tag raises with the
    names that exist.
    """
    if tag not in SHAPE_ASSETS:
        raise ValueError("unknown shape %r, the table holds %s" % (tag, sorted(SHAPE_ASSETS)))
    path = bake_asset_path(cache_dir, tag, compress)
    manifest = SHAPE_ASSETS[tag][0](path, compress)
    manifest["path"] = path.replace("\\", "/")
    manifest["shape_rule"] = SHAPE_ASSETS[tag][1]
    return manifest


if __name__ == "__main__":
    # py -X utf8 tests/fixtures/synth_assets.py [dir]
    #
    # Writes every fault kind and every honest asset, verifies each one's bytes
    # against its own manifest and prints the offsets the knobs claim. Exit status is
    # the fixture's health, not any reader's behaviour.
    result = self_check(sys.argv[1] if len(sys.argv) > 1 else None)
    sys.exit(0 if not result["problems"] else 1)
