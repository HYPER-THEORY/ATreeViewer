"""Ready made synthetic assets built with tests.fixtures.synth_atree.

Owner: dev4. ``write_default_asset`` produces a small but fully featured tree
(about a dozen kilobytes) that exercises every attribute and hierarchy rule the
shipped assets do not carry: tangents, vertex colors, four UV sets, three
materials, multi level part voxel chains, assembly space BVH proxies and
non trivial instance transforms.

``write_torture_asset`` concentrates on the packed brick bit fields: all 64
blockMax combinations, fully occupied masks and 19 bit signed positions that
cross the sign boundary and the two word split of the Y component.

Both write container format 4. A node's voxel levels are listed here fine to
coarse, which is the order format 4 stores them in; the writer reorders a chain
that arrives the other way round, so the level lists below are documentation
rather than a second place the rule has to be remembered.
"""

from __future__ import annotations

import os
from typing import Dict, List, Sequence, Tuple

import numpy as np

try:  # imported as a package by the harness
    from tests.fixtures.synth_atree import AtreeBuilder, BrickSpec, MeshSpec, VoxelSpec
except ImportError:  # executed with tests/fixtures on sys.path
    from synth_atree import AtreeBuilder, BrickSpec, MeshSpec, VoxelSpec  # type: ignore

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
    """Row major 3x4 part to assembly matrix that acts on column vectors."""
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


def _leaf_node(builder: AtreeBuilder, instance: int, mesh_cluster: int, voxel_clusters: Sequence[int]) -> int:
    points = builder.world_positions(mesh_cluster)
    levels = [int(v) for v in voxel_clusters]
    # PackedNode::lodError is the error of the node's coarsest representation, so
    # the last entry of the fine to coarse chain. Taking the largest error keeps
    # that true whatever order the levels are listed in.
    lod = max((builder.voxel_specs[level].lod_error for level in levels), default=0.0)
    return builder.add_node(
        instance_index=np.uint32(instance),
        mesh_cluster_index=np.uint32(mesh_cluster),
        voxel_clusters=levels,
        bounds_min=points.min(axis=0),
        bounds_max=points.max(axis=0),
        lod_sphere=_sphere(points),
        lod_error=np.float32(lod),
        mip_level=np.uint32(0),
    )


def write_default_asset(path: str, compress: bool = False) -> Dict[str, object]:
    """Write the standard tree: 5 nodes, 2 source parts, 3 instances, 9 clusters."""
    builder = AtreeBuilder(num_tex_coords=4, has_tangents=True, has_vertex_colors=True)
    builder.add_material("MAT_BARK_A")
    builder.add_material("MAT_LEAF_CA")
    builder.add_material("MAT_BRANCH_N")

    cube_mesh = builder.add_mesh_cluster(
        MeshSpec(CUBE_POSITIONS, CUBE_TRIANGLES, [0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2])
    )
    # Fine to coarse, the order format 4 stores a node's levels in.
    branch_levels = [
        builder.add_voxel_cluster(VoxelSpec(0.125, pattern_bricks(4, 3, 4)), space="part"),
        builder.add_voxel_cluster(VoxelSpec(0.25, pattern_bricks(3, 3, 2)), space="part"),
        builder.add_voxel_cluster(VoxelSpec(0.5, pattern_bricks(2, 3, 0)), space="part"),
    ]
    part_branch = builder.add_part(cube_mesh, branch_levels)

    leaf_mesh = builder.add_mesh_cluster(
        MeshSpec(TETRA_POSITIONS, TETRA_TRIANGLES, [2, 2, 1, 1])
    )
    leaf_levels = [
        builder.add_voxel_cluster(VoxelSpec(0.2, pattern_bricks(2, 3, 5)), space="part"),
        builder.add_voxel_cluster(VoxelSpec(0.4, pattern_bricks(1, 3, 1)), space="part"),
    ]
    part_leaf = builder.add_part(leaf_mesh, leaf_levels)

    # An instance is a placement only: format 4 carries no part index on it, so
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
    if (part_branch, part_leaf) != (0, 1):
        raise RuntimeError("unexpected group ordering")

    proxy_root = builder.add_voxel_cluster(VoxelSpec(1.0, pattern_bricks(2, 3, 3)), space="assembly")
    proxy_inner = builder.add_voxel_cluster(VoxelSpec(0.8, pattern_bricks(1, 3, 6)), space="assembly")

    # Emitted in DFS preorder: 0 root, 1 inner, 2 leaf, 3 leaf, 4 leaf.
    root = builder.add_node(
        child0=np.uint32(1),
        child1=np.uint32(4),
        voxel_clusters=[proxy_root],
        parent_lod_error=np.float32(1e10),
    )
    inner = builder.add_node(
        child0=np.uint32(2),
        child1=np.uint32(3),
        voxel_clusters=[proxy_inner],
        parent_lod_error=np.float32(1e10),
    )
    leaf_a = _leaf_node(builder, instance_a, cube_mesh, branch_levels)
    leaf_b = _leaf_node(builder, instance_b, cube_mesh, branch_levels)
    leaf_c = _leaf_node(builder, instance_c, leaf_mesh, leaf_levels)
    if (root, inner, leaf_a, leaf_b, leaf_c) != (0, 1, 2, 3, 4):
        raise RuntimeError("nodes were not emitted in DFS preorder")

    # Ownership is only knowable once the leaves exist: v4 has no part index on an
    # instance, so the leaf nodes that name it are what says what it draws.
    for instance, mesh, levels in (
        (instance_a, cube_mesh, branch_levels),
        (instance_b, cube_mesh, branch_levels),
        (instance_c, leaf_mesh, leaf_levels),
    ):
        uses = builder.representations_of_instance(instance)
        if uses["mesh_clusters"] != [mesh]:
            raise RuntimeError("instance %d does not resolve to one mesh representation" % instance)
        if sorted(uses["voxel_clusters"]) != sorted(int(v) for v in levels):
            raise RuntimeError("instance %d does not resolve to its voxel levels" % instance)

    all_points = np.concatenate(
        [builder.world_positions(cluster) for cluster in range(len(builder.mesh_specs))], axis=0
    )
    for node, children in ((inner, (leaf_a, leaf_b)), (root, (inner, leaf_c))):
        spec = builder.nodes[node]
        spec["bounds_min"] = all_points.min(axis=0)
        spec["bounds_max"] = all_points.max(axis=0)
        spec["lod_sphere"] = _sphere(all_points)
        spec["lod_error"] = np.float32(
            max(builder.voxel_specs[int(v)].lod_error for v in spec["voxel_clusters"])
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

    mesh = builder.add_mesh_cluster(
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
    fine = builder.add_voxel_cluster(VoxelSpec(0.0625, blocks), space="part")
    coarse = builder.add_voxel_cluster(VoxelSpec(0.5, edges), space="part")
    proxy = builder.add_voxel_cluster(
        VoxelSpec(1.0, [BrickSpec((4, -5, 6), ((0, 0, 0), (1, 1, 1)), material=1)]),
        space="assembly",
    )
    # fine to coarse, as format 4 stores the chain
    builder.add_part(mesh, [fine, coarse])

    instance_a = builder.add_instance(
        make_transform(rotation_y(1.0), (2.0, 0.5, 1.0), (0.0, 0.0, 0.0))
    )
    instance_b = builder.add_instance(
        make_transform(np.eye(3), (1.0, 1.0, 1.0), (0.02, 0.03, 0.01))
    )

    root = builder.add_node(
        child0=np.uint32(1),
        child1=np.uint32(2),
        voxel_clusters=[proxy],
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


def default_asset_path(cache_dir: str) -> str:
    return os.path.join(cache_dir, "tiny_tree.atree").replace("\\", "/")


def ensure_default_asset(cache_dir: str, compress: bool = False) -> Dict[str, object]:
    path = os.path.join(cache_dir, "tiny_tree_compressed.atree" if compress else "tiny_tree.atree")
    manifest = write_default_asset(path, compress=compress)
    return manifest


def ensure_torture_asset(cache_dir: str, compress: bool = True) -> Dict[str, object]:
    path = os.path.join(cache_dir, "brick_torture.atree")
    return write_torture_asset(path, compress=compress)
