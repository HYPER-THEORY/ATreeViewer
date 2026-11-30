"""Read only data model on top of the decoded payload arrays.

``RepresentationId`` and ``Geometry`` are the types the renderer and the UI
consume. ``HierarchyIndex`` answers the structural questions about the node tree
(which node is a leaf, what clusters a node owns, what space a cluster lives
in) once, from the node and cluster arrays, instead of re-walking the tree on
every query.

The spatial rule that matters everywhere else in the viewer: a part's mesh
clusters and a leaf node's voxel levels are in **part** space and must be pushed
through the node's instance transform, while an internal node's voxel clusters
are assembly space proxies that must be drawn with an identity transform.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from .container import CLUSTER_FLAG_VOXEL, K_INVALID_INDEX
from .errors import AtreeFormatError

SPACE_PART = "part"
SPACE_ASSEMBLY = "assembly"
KIND_MESH = "mesh"
KIND_VOXEL = "voxel"

_INVALID = np.uint32(K_INVALID_INDEX)


def is_invalid(index):
    # type: (int) -> bool
    """True for the format's absent-index sentinel."""
    return int(index) == int(K_INVALID_INDEX)


def empty_positions():
    # type: () -> np.ndarray
    return np.zeros((0, 3), dtype=np.float32)


@dataclass(frozen=True)
class RepresentationId:
    """One drawable representation of one node.

    ``label`` is unique across the whole resource, ASCII, and stable for a
    given (node, cluster) pair, because the CLI accepts it as a pick argument.

    ``lod_error`` is the geometric error of this representation: the voxel size
    of a voxel level, and ``0.0`` for a mesh, which is the exact source
    geometry. Consumers read the fields by attribute; the value is deliberately
    not a tuple, so ``for part in rep`` stays a TypeError instead of silently
    depending on field order.
    """

    node: int
    cluster: int
    kind: str
    label: str
    lod_error: float = 0.0

    @property
    def is_voxel(self):
        # type: () -> bool
        return self.kind == KIND_VOXEL


@dataclass
class Geometry:
    """Fully decoded, space local geometry of one cluster.

    ``positions`` are in the space named by ``space``; no transform is applied
    here. ``indices`` is populated for mesh clusters only and is local to this
    cluster.

    ``element_material`` holds one material id per *element*, and the element is
    the draw unit of the representation: a triangle for a mesh cluster, so the
    column length equals ``indices.size // 3`` and the value is per triangle; a
    4x4x4 brick for a voxel cluster, so the column length equals ``brick_count``
    and the value is per brick. It is never per voxel. A voxel cluster draws one
    box per occupied cell, so a renderer that needs a material per vertex must
    expand the column first -- ``np.repeat(element_material, brick_counts)``
    gives the per voxel ids, and indexing the same column with
    ``voxel_brick_index`` gives the identical result (contract 10.12). Reusing
    the per brick column as if it were per voxel is the collapse these two
    arrays exist to prevent.

    ``brick_counts`` and ``voxel_brick_index`` describe the voxel brick layout
    for voxel clusters and stay empty for meshes. ``brick_counts`` is one
    occupancy count per brick, in stored brick order; ``voxel_brick_index``
    maps every voxel, in the same order as ``positions``, back to the row of
    ``brick_counts`` that owns it. Together they let a renderer group voxels by
    brick without re-decoding the packed occupancy masks.
    """

    cluster: int
    kind: str
    space: str
    lod_error: float
    positions: np.ndarray = field(default_factory=empty_positions)
    indices: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.uint32))
    normals: np.ndarray = field(default_factory=empty_positions)
    tangents: Optional[np.ndarray] = None
    colors: Optional[np.ndarray] = None
    uv_sets: List[np.ndarray] = field(default_factory=list)
    element_material: np.ndarray = field(
        default_factory=lambda: np.zeros(0, dtype=np.uint32)
    )
    voxel_size: float = 0.0
    bounds: np.ndarray = field(
        default_factory=lambda: np.zeros((2, 3), dtype=np.float32)
    )
    brick_counts: np.ndarray = field(
        default_factory=lambda: np.zeros(0, dtype=np.int32)
    )
    voxel_brick_index: np.ndarray = field(
        default_factory=lambda: np.zeros(0, dtype=np.int64)
    )

    @property
    def vertex_count(self):
        # type: () -> int
        return int(self.positions.shape[0])

    @property
    def brick_count(self):
        # type: () -> int
        """Number of packed bricks this voxel cluster stores, zero for a mesh."""
        return int(self.brick_counts.shape[0])

    @property
    def is_voxel(self):
        # type: () -> bool
        return self.kind == KIND_VOXEL

    def to_info(self):
        # type: () -> Dict[str, object]
        return {
            "cluster": self.cluster,
            "kind": self.kind,
            "space": self.space,
            "lod_error": self.lod_error,
            "vertices": self.vertex_count,
            "indices": int(self.indices.size),
            "has_tangents": self.tangents is not None,
            "has_colors": self.colors is not None,
            "uv_sets": len(self.uv_sets),
            "elements": int(self.element_material.size),
            "voxel_size": self.voxel_size,
            "bricks": self.brick_count,
            "bounds": [[float(v) for v in row] for row in self.bounds],
        }


def instance_matrix(transform_rows):
    # type: (np.ndarray) -> np.ndarray
    """Lift an instance's 3x4 affine rows into a 4x4 float32 matrix.

    The stored rows are rows 0..2 of the part to assembly matrix, translation in
    column 3; the fourth row becomes ``0 0 0 1``. The result acts on column
    vectors, see :func:`transform_positions`.
    """
    rows = np.asarray(transform_rows, dtype=np.float32)
    if rows.shape != (3, 4):
        raise AtreeFormatError("instance transform must be 3x4, got %r" % (rows.shape,))
    out = np.zeros((4, 4), dtype=np.float32)
    out[:3, :] = rows
    out[3, 3] = np.float32(1.0)
    return out


def identity_matrix():
    # type: () -> np.ndarray
    return np.eye(4, dtype=np.float32)


def transform_positions(positions, matrix):
    # type: (np.ndarray, np.ndarray) -> np.ndarray
    """Apply a 4x4 matrix to (N, 3) points using the column vector convention.

    The matrices this package hands out (``node_transform``, and therefore the
    instance 3x4 lifted to 4x4) store the translation in the fourth column and
    have ``0 0 0 1`` as the last row, so a point maps as ``p' = M @ p``. Passing
    such a matrix to a row vector shader means uploading its transpose; use
    :func:`matrix_for_row_vectors` when a renderer wants that form.
    """
    pts = np.asarray(positions, dtype=np.float32)
    if pts.size == 0:
        return np.zeros((0, 3), dtype=np.float32)
    m = np.asarray(matrix, dtype=np.float32)
    return np.ascontiguousarray(pts[:, :3] @ m[:3, :3].T + m[:3, 3], dtype=np.float32)


def matrix_for_row_vectors(matrix):
    # type: (np.ndarray) -> np.ndarray
    """Transpose the 3x4 block of a column vector matrix into row vector form."""
    m = np.asarray(matrix, dtype=np.float32)
    out = np.zeros((4, 4), dtype=np.float32)
    out[:3, :3] = m[:3, :3].T
    out[3, :3] = m[:3, 3]
    out[3, 3] = np.float32(1.0)
    return out


def positions_bounds(positions):
    # type: (np.ndarray) -> np.ndarray
    """(2, 3) float32 min/max of a point cloud, zeros for an empty cloud."""
    pts = np.asarray(positions, dtype=np.float32)
    if pts.size == 0:
        return np.zeros((2, 3), dtype=np.float32)
    return np.stack([pts.min(axis=0), pts.max(axis=0)]).astype(np.float32)


class HierarchyIndex(object):
    """Structural queries over the node, cluster and instance arrays.

    All fields are numpy arrays indexed by node or cluster id, built in one
    vectorized pass at load time.
    """

    __slots__ = (
        "nodes",
        "clusters",
        "instances",
        "voxel_cluster_indices",
        "node_count",
        "cluster_count",
        "leaf_mask",
        "cluster_is_voxel",
        "cluster_space",
        "mesh_owner_instance",
        "mesh_owner_part",
        "cluster_owner_nodes",
    )

    def __init__(self, nodes, clusters, instances, voxel_cluster_indices):
        # type: (np.ndarray, np.ndarray, np.ndarray, np.ndarray) -> None
        self.nodes = nodes
        self.clusters = clusters
        self.instances = instances
        self.voxel_cluster_indices = voxel_cluster_indices
        self.node_count = int(nodes.shape[0])
        self.cluster_count = int(clusters.shape[0])

        self.leaf_mask = np.ascontiguousarray(nodes["child0"] == _INVALID)
        self.cluster_is_voxel = np.ascontiguousarray(
            (clusters["flags"] & np.uint32(CLUSTER_FLAG_VOXEL)) != 0
        )

        owner_instance = np.full(self.cluster_count, -1, dtype=np.int64)
        owner_part = np.full(self.cluster_count, -1, dtype=np.int64)
        owner_node = np.full(self.cluster_count, -1, dtype=np.int64)
        space = np.full(self.cluster_count, -1, dtype=np.int8)

        leaf_nodes = np.flatnonzero(self.leaf_mask)
        internal_nodes = np.flatnonzero(~self.leaf_mask)
        if leaf_nodes.size:
            # Reversed so that a mesh cluster shared by several instances of the
            # same part keeps the lowest numbered owning node, which is stable
            # across loads.
            order = np.arange(leaf_nodes.size)[::-1]
            nodes_in = leaf_nodes[order]
            mesh = nodes["mesh_cluster_index"][nodes_in].astype(np.int64)
            inst = nodes["instance_index"][nodes_in].astype(np.int64)
            valid = mesh != int(K_INVALID_INDEX)
            mesh = mesh[valid]
            inst = inst[valid]
            nodes_in = nodes_in[valid]
            # Anything that is not the absent marker has to name a real cluster.
            # Filtering an out of range reference instead would leave the file
            # loadable with a node that quietly owns no mesh, which is a wrong file
            # reading as a right one; the voxel path below already refuses the same
            # contradiction, so both halves of the tree answer the same way.
            outside = (mesh < 0) | (mesh >= self.cluster_count)
            if outside.any():
                bad = int(np.flatnonzero(outside)[0])
                raise AtreeFormatError(
                    "node %d references mesh cluster %d, past the cluster count %d"
                    % (int(nodes_in[bad]), int(mesh[bad]), self.cluster_count)
                )
            # The instance slot uses the same absent marker. It is normalised to
            # -1 here so an owner lookup reports "no instance" instead of the
            # marker as a very large index, and a number that is neither the
            # marker nor a real row is refused rather than kept.
            inst = np.where(inst == int(K_INVALID_INDEX), -1, inst)
            bad_inst = (inst < -1) | (inst >= len(instances))
            if bad_inst.any():
                bad = int(np.flatnonzero(bad_inst)[0])
                raise AtreeFormatError(
                    "node %d references instance %d, past the instance count %d"
                    % (int(nodes_in[bad]), int(inst[bad]), len(instances))
                )
            owner_instance[mesh] = inst
            owner_node[mesh] = nodes_in
            space[mesh] = 0
            good_inst = inst >= 0
            part = np.full(inst.shape, -1, dtype=np.int64)
            if good_inst.any():
                part[good_inst] = instances["part_index"][inst[good_inst]].astype(np.int64)
            owner_part[mesh] = part

        self._fill_voxel_space(space, owner_node, leaf_nodes, internal_nodes)
        self.mesh_owner_instance = owner_instance
        self.mesh_owner_part = owner_part
        self.cluster_owner_nodes = owner_node
        self.cluster_space = space

    def _fill_voxel_space(self, space, owner_node, leaf_nodes, internal_nodes):
        # type: (np.ndarray, np.ndarray, np.ndarray, np.ndarray) -> None
        indices = self.voxel_cluster_indices
        if self.node_count == 0 or indices.size == 0:
            return
        for group, value in ((leaf_nodes, 0), (internal_nodes, 1)):
            if group.size == 0:
                continue
            offsets = self.nodes["voxel_index_offset"][group].astype(np.int64)
            counts = self.nodes["voxel_index_count"][group].astype(np.int64)
            keep = counts > 0
            if not keep.any():
                continue
            offsets = offsets[keep]
            counts = counts[keep]
            group = group[keep]
            if (offsets < 0).any() or (offsets + counts > indices.size).any():
                bad = int(np.flatnonzero(offsets + counts > indices.size)[0])
                raise AtreeFormatError(
                    "node %d voxel range [%d, %d) is outside the voxel cluster "
                    "index array (%d entries)"
                    % (
                        int(group[bad]),
                        int(offsets[bad]),
                        int(offsets[bad] + counts[bad]),
                        int(indices.size),
                    )
                )
            starts = np.zeros(counts.size, dtype=np.int64)
            if counts.size > 1:
                np.cumsum(counts[:-1], out=starts[1:])
            rank = np.arange(int(counts.sum()), dtype=np.int64) - np.repeat(starts, counts)
            positions = np.repeat(offsets, counts) + rank
            clusters = indices[positions].astype(np.int64)
            nodes_of = np.repeat(group.astype(np.int64), counts)
            if (clusters >= self.cluster_count).any():
                bad = int(np.flatnonzero(clusters >= self.cluster_count)[0])
                raise AtreeFormatError(
                    "node %d references voxel cluster %d, past the cluster count %d"
                    % (int(nodes_of[bad]), int(clusters[bad]), self.cluster_count)
                )
            first = space[clusters] < 0
            space[clusters[first]] = np.int8(value)
            owner_node[clusters[first]] = nodes_of[first]
            clash = (space[clusters] != np.int8(value)) & ~first
            if clash.any():
                bad = int(np.flatnonzero(clash)[0])
                raise AtreeFormatError(
                    "cluster %d is claimed by both a leaf and an internal node, "
                    "so its space is ambiguous" % int(clusters[bad])
                )

    def space_name(self, cluster):
        # type: (int) -> str
        """``"part"`` or ``"assembly"`` for a cluster reached from the tree.

        Raises when the cluster is not referenced by any node, because then no
        transform rule applies to it and guessing would silently render the
        geometry in the wrong space.
        """
        cluster = int(cluster)
        if cluster < 0 or cluster >= self.cluster_count:
            raise AtreeFormatError("cluster index %d is out of range" % cluster)
        value = int(self.cluster_space[cluster])
        if value == 0:
            return SPACE_PART
        if value == 1:
            return SPACE_ASSEMBLY
        raise AtreeFormatError(
            "cluster %d is not referenced by any node, so its space is unknown"
            % cluster
        )

    def node_voxel_clusters(self, node):
        # type: (int) -> List[int]
        node = int(node)
        offset = int(self.nodes["voxel_index_offset"][node])
        count = int(self.nodes["voxel_index_count"][node])
        if count <= 0:
            return []
        end = min(offset + count, int(self.voxel_cluster_indices.size))
        return [int(c) for c in self.voxel_cluster_indices[offset:end]]

    def representations(self, node):
        # type: (int) -> List[RepresentationId]
        """Voxel levels coarse to fine, then the leaf's mesh if it has one.

        The container stores a node's ``voxel_cluster_indices`` already in
        descending ``lod_error`` order, so the first entry is the coarsest level
        and the last voxel entry is the finest; the stable sort below only keeps
        that order honest if a builder ever writes it differently. A leaf that
        owns a mesh gets the mesh appended after every voxel level, because a
        mesh carries no LOD error.
        """
        node = int(node)
        clusters = self.node_voxel_clusters(node)
        out = []  # type: List[RepresentationId]
        if clusters:
            ids = np.asarray(clusters, dtype=np.int64)
            errors = np.asarray(self.clusters["lod_error"][ids], dtype=np.float32)
            order = np.argsort(-errors, kind="stable")
            for rank, pos in enumerate(order):
                pos = int(pos)
                out.append(
                    RepresentationId(
                        node=node,
                        cluster=int(ids[pos]),
                        kind=KIND_VOXEL,
                        label=voxel_label(node, int(rank), float(errors[pos])),
                        lod_error=float(errors[pos]),
                    )
                )
        mesh = int(self.nodes["mesh_cluster_index"][node])
        if not is_invalid(mesh) and 0 <= mesh < self.cluster_count:
            out.append(
                RepresentationId(
                    node=node,
                    cluster=mesh,
                    kind=KIND_MESH,
                    label=mesh_label(node, int(self.clusters["num_tris"][mesh])),
                    lod_error=0.0,
                )
            )
        return out


def voxel_label(node, rank, lod_error):
    # type: (int, int, float) -> str
    """Coarse to fine rank and the voxel size, formatted as plain ASCII."""
    return "node %d voxel LOD %d (%.4f)" % (node, rank, lod_error)


def mesh_label(node, num_tris):
    # type: (int, int) -> str
    return "node %d mesh (%d tris)" % (node, num_tris)
