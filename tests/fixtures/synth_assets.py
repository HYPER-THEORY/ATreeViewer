"""Ready made synthetic assets built with tests.fixtures.synth_atree.

Owner: dev4. ``write_default_asset`` produces a small but fully featured tree
(about a dozen kilobytes) that exercises every attribute and hierarchy rule the
shipped assets do not carry: tangents, vertex colors, four UV sets, three
materials, multi level local voxel chains, assembly space BVH proxies and
non trivial instance transforms.

``write_torture_asset`` concentrates on the packed brick bit fields: all 64
blockMax combinations, fully occupied masks and 19 bit signed positions that
cross the sign boundary and the two word split of the Y component.

Both write container format 4. A node's voxel levels are listed here fine to
coarse, which is the order format 4 stores them in; the writer reorders a chain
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
"""

from __future__ import annotations

import os
import sys
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

try:  # imported as a package by the harness
    from tests.fixtures.synth_atree import (
        FAULT_EXPECTATIONS,
        K_INVALID_INDEX,
        AtreeBuilder,
        BrickSpec,
        Faults,
        MeshSpec,
        VoxelSpec,
    )
except ImportError:  # executed with tests/fixtures on sys.path
    from synth_atree import (  # type: ignore
        FAULT_EXPECTATIONS,
        K_INVALID_INDEX,
        AtreeBuilder,
        BrickSpec,
        Faults,
        MeshSpec,
        VoxelSpec,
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
    # Fine to coarse, the order format 4 stores a node's levels in.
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

    # An instance is a placement only: format 4 carries no source index on it, so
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

    # Ownership is only knowable once the leaves exist: v4 has no source index on an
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
    # fine to coarse, as format 4 stores the chain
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

#: Every knob of write_fault_asset that is a byte or chain edit of the default tree.
TIE_ENDS = {"coarse_tie": "coarse", "fine_tie": "fine", "both_ties": "both", "tie_stable_order": "both"}
BYTE_FAULT_KINDS = ("tail_bytes", "unknown_flag_bits", "descending_chain", "mask_bits_above_num_materials")
TIE_FAULT_KINDS = ("coarse_tie", "fine_tie", "both_ties", "tie_stable_order")
SHAPE_FAULT_KINDS = ("internal_two_levels", "internal_no_levels", "single_instance_no_internal")


def write_tie_asset(
    path: str, end: str = "coarse", swap: bool = False, compress: bool = False
) -> Dict[str, object]:
    """A leaf whose voxel ladder contains steps of equal lod_error.

    ``end`` picks where the equal steps sit:

    ``"coarse"``  0.125, 0.5, 1.0, 1.0   the shape every shipped v4 asset carries
                                          (order_impact.md section 0 counted the ties)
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
    # Each is created in ladder order, which makes the representation index the natural LOD
    # number and the swap argument the only way to break that coincidence.
    fine_a = builder.add_voxel_representation(VoxelSpec(0.125, pattern_bricks(2, 1, 0)), space="local")
    fine_b = builder.add_voxel_representation(VoxelSpec(0.125, pattern_bricks(2, 1, 2)), space="local")
    mid = builder.add_voxel_representation(VoxelSpec(0.5, pattern_bricks(1, 1, 4)), space="local")
    top_a = builder.add_voxel_representation(VoxelSpec(1.0, pattern_bricks(1, 1, 6)), space="local")
    top_b = builder.add_voxel_representation(VoxelSpec(1.0, pattern_bricks(3, 1, 3)), space="local")

    if end == "coarse":
        ladder = [fine_a, mid, top_a, top_b]
    elif end == "fine":
        ladder = [fine_a, fine_b, mid]
    else:
        ladder = [fine_a, fine_b, mid, top_a, top_b]
    if swap:
        ladder = [
            fine_b if v == fine_a else fine_a if v == fine_b else
            top_b if v == top_a else top_a if v == top_b else v
            for v in ladder
        ]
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
    path: str, internal_levels: int = 1, only_leaf: bool = False, compress: bool = False
) -> Dict[str, object]:
    """A tree whose internal node does not carry exactly one voxel level.

    Every shipped v4 asset has exactly one assembly space proxy on each internal
    node and at least one level plus a mesh on each leaf (order_impact.md section 0).
    Nothing in FORMAT.md section 7 requires that, so these are legal shapes a reader
    that assumes them breaks on:

    ``internal_levels=0``  the root names no voxel level at all, so its
                           ``voxel_index_count`` is zero and its chain span is empty
    ``internal_levels=2``  the root names two levels, whose errors must still be
                           non-decreasing, so a reader that reads one entry and stops
                           silently drops a level
    ``only_leaf=True``     a single node tree: no internal node, one instance, the root
                           is the leaf

    ``manifest["shape_case"]`` states what the file claims to be.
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

    proxies = [
        builder.add_voxel_representation(
            VoxelSpec(1.0 + 2.0 * step, [BrickSpec((step, -step, 0), ((0, 0, 0), (2, 2, 2)), material=step % 2)]),
            space="assembly",
        )
        for step in range(internal_levels)
    ]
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
            voxel_representations=list(proxies),
            parent_lod_error=np.float32(1e10),
            bounds_min=np.array([-2.0, -2.0, -2.0], dtype=np.float32),
            bounds_max=np.array([2.0, 2.0, 2.0], dtype=np.float32),
            lod_sphere=np.array([0.0, 0.0, 0.0, 4.0], dtype=np.float32),
            lod_error=np.float32(builder.voxel_specs[proxies[-1]].lod_error if proxies else 0.0),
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
    manifest["name"] = "shape_internal_%d" % internal_levels if not only_leaf else "shape_leaf_only"
    manifest["shape_case"] = {
        "internal_levels": int(internal_levels),
        "only_leaf": bool(only_leaf),
        "root_node": root,
        "leaf_node": leaf,
        "root_chain": list(root_record["written"]),
        "root_lod_errors": list(root_record["lod_errors"]),
        "leaf_chain": list(leaf_record["written"]),
        "leaf_lod_errors": list(leaf_record["lod_errors"]),
        "node_count": int(manifest["counts"]["nodes"]),
        "instance_count": int(manifest["counts"]["instances"]),
        "root_mesh_index": int(mesh_lane),
        "shipped_invariant": "every internal node carries exactly one voxel level",
    }
    return manifest


def write_fault_asset(path: str, kind: str = "tail_bytes", compress: bool = False, **kw) -> Dict[str, object]:
    """One asset that is exactly one of FAULT_EXPECTATIONS, and nothing else.

    Every kind builds a tree that is otherwise honest, so a reader that refuses it can
    only be refusing the one defect. ``manifest["faults"]`` carries the byte offsets;
    ``manifest["fault_expectation"]`` says whether the format calls the file corrupt.
    """
    if kind not in FAULT_EXPECTATIONS:
        raise ValueError("unknown fault %r, the kinds are %s" % (kind, sorted(FAULT_EXPECTATIONS)))
    if kind in BYTE_FAULT_KINDS:
        manifest = write_default_asset(path, compress=compress, faults=Faults.for_kind(kind, **kw))
        if not manifest["faults"]["declared"]:
            raise RuntimeError("fault %r declared no knob" % kind)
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


def self_check(out_dir: Optional[str] = None, verbose: bool = True) -> Dict[str, object]:
    """Write every fault kind and every honest asset, then check the bytes back.

    This is the fixture proving its own claims: each file must satisfy
    ``synth_atree.verify_written``, which requires the declared defect to be present at
    the recorded offset and no undeclared defect to appear. It asks nothing of a
    reader, so it stays green whatever dev6's gates do; ``cache/probe_faults_dev4.py``
    is the one that compares against the product readers.

    Returns ``{"kinds": name -> {"verdict", "edits", "deviations", "path"}, "problems":
    [...], "honest": {name: sha256}}``.
    """
    import hashlib
    import tempfile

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
                kinds[tag] = {
                    "verdict": "written",
                    "expectation": manifest["fault_expectation"],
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
                "path": path.replace("\\", "/"),
                "file_size": int(manifest["file_size"]),
                "byte_edits": [],
                "chain_deviations": [],
            }
    if verbose:
        for tag in sorted(kinds):
            row = kinds[tag]
            if row["verdict"] != "written":
                print("  FAIL  %-34s %s" % (tag, row.get("detail", "")))
                continue
            edits = len(row.get("byte_edits") or [])
            devs = len(row.get("chain_deviations") or [])
            print("  ok    %-34s expect %-6s edits=%d chain_deviations=%d size=%d"
                  % (tag, row["expectation"], edits, devs, int(row.get("file_size") or 0)))
        for tag in sorted(honest):
            print("  sha   %-34s %s" % (tag, honest[tag]))
        print("  %s (%d assets, %d problems)" % ("SELF CHECK PASSED" if not problems else "SELF CHECK FAILED",
                                                 len(kinds), len(problems)))
    return {"kinds": kinds, "problems": problems, "honest": honest, "dir": base.replace("\\", "/")}


def default_asset_path(cache_dir: str) -> str:
    return os.path.join(cache_dir, "tiny_tree.atree").replace("\\", "/")


def ensure_default_asset(cache_dir: str, compress: bool = False) -> Dict[str, object]:
    path = os.path.join(cache_dir, "tiny_tree_compressed.atree" if compress else "tiny_tree.atree")
    manifest = write_default_asset(path, compress=compress)
    return manifest


def ensure_torture_asset(cache_dir: str, compress: bool = True) -> Dict[str, object]:
    path = os.path.join(cache_dir, "brick_torture.atree")
    return write_torture_asset(path, compress=compress)


if __name__ == "__main__":
    # py -X utf8 tests/fixtures/synth_assets.py [dir]
    #
    # Writes every fault kind and every honest asset, verifies each one's bytes
    # against its own manifest and prints the offsets the knobs claim. Exit status is
    # the fixture's health, not any reader's behaviour.
    result = self_check(sys.argv[1] if len(sys.argv) > 1 else None)
    sys.exit(0 if not result["problems"] else 1)
