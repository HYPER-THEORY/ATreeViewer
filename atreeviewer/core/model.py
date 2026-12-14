"""Read only data model on top of the decoded payload arrays.

``RepresentationId`` and ``Geometry`` are the types the renderer and the UI
consume. ``HierarchyIndex`` answers the structural questions about the node tree
(which node is a leaf, what representations a node owns, what space a representation lives
in) once, from the node and representation arrays, instead of re-walking the tree on
every query.

The spatial rule that matters everywhere else in the viewer: the mesh
representation a leaf points at and that leaf's voxel levels are in **local** space, so both
must be pushed
through the node's instance transform, while an internal node's voxel representations
are assembly space proxies that must be drawn with an identity transform.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from .container import K_INVALID_INDEX, REPRESENTATION_FLAG_VOXEL
from .errors import AtreeFormatError

SPACE_LOCAL = "local"  # format 4 name; the builder calls it part space
SPACE_ASSEMBLY = "assembly"
KIND_MESH = "mesh"
KIND_VOXEL = "voxel"

#: ``HierarchyProjection.rep_kind`` values. Plain integers because the array is
#: read once per visible row by an outline view, which cannot pay for a string
#: compare; they map onto ``KIND_MESH`` / ``KIND_VOXEL`` through
#: :data:`REP_KIND_NAMES`.
REP_NONE = 0
REP_VOXEL = 1
REP_MESH = 2
REP_KIND_NAMES = {REP_NONE: None, REP_VOXEL: KIND_VOXEL, REP_MESH: KIND_MESH}

_INVALID = np.uint32(K_INVALID_INDEX)


def is_invalid(index):
    # type: (int) -> bool
    """True for the format's absent-index sentinel."""
    return int(index) == int(K_INVALID_INDEX)


def ladder_row_error(rep, position):
    # type: (object, int) -> Optional[str]
    """Why one ladder entry is unreadable, or ``None`` when it states both fields.

    The endpoint helpers below read ``is_voxel`` and ``lod_error`` as attributes, because
    contract 9.1.1 makes ``RepresentationId`` attribute-only and ruling D forbids reading an
    end off the list. A ``dict`` (the CLI and UI boundary rows), a ``numpy.void`` (a raw
    structured-array row) or a scalar therefore cannot answer, and the failure used to be
    the bare ``AttributeError: 'dict' object has no attribute 'is_voxel'``, which named
    neither the ladder it came from nor the owner that has to normalize it. Checking the two
    fields here, rather than the concrete type, keeps the door open for a test double that
    carries the same attributes; nothing else is accepted.
    """
    if rep is None:
        return "entry %d of the ladder is None" % position
    missing = [name for name in ("is_voxel", "lod_error") if not hasattr(rep, name)]
    if not missing:
        return None
    return (
        "entry %d of the representation ladder is %s, which states no %s; "
        "finest_voxel/coarsest_voxel read a RepresentationId by attribute, so the caller "
        "that holds mappings or raw table rows has to normalize them first "
        "(atreeviewer/cli/controller.py does it in _ladder_rows)"
        % (position, type(rep).__name__, " and ".join(missing))
    )


def _voxel_end_by_error(rep_ids, least):
    # type: (object, bool) -> Optional[RepresentationId]
    """One shared scan for both ends, so they cannot drift apart.

    Every entry is checked by :func:`ladder_row_error` before it is read, so a row that is
    not an attribute-shaped representation is refused by name instead of failing somewhere
    inside this loop. Mesh rows are skipped: their ``lod_error`` is ``0.0`` by definition,
    which would make every ladder look like it bottomed out on the mesh. ``least`` picks
    the smallest error, otherwise the greatest. A comparison is strict in both
    directions, so the *first* member of a tie group is kept, and the callers hand
    in the list in stored order, where the first member is the smallest LOD number.

    That is the ruling, and it is one rule for both ends rather than one per end: an
    equal-error ladder answers the *same* entry whether it is asked for its coarsest or its
    finest level. Reading the last entry on the way down (which is what naming the finest
    "the last of the list" would do) would answer a different representation on a tied
    ladder, and a tied ladder is ordinary data, not a corner: 94 of tier A's 1181
    multi-level nodes and 1 of tier B's 787 repeat their coarsest error, always as the tail
    of the ladder, while no tier repeats its finest error (``docs/FORMAT.md`` 8.1 for the
    stored order, ``docs/order_impact.md`` 50 for the measured keys ``ties_coarse_end`` and
    ``ties_fine_end``).  One rule therefore costs nothing at the fine end and is the only
    answer at the coarse one.
    """
    picked = None  # type: Optional[RepresentationId]
    for position, rep in enumerate(rep_ids):
        reason = ladder_row_error(rep, position)
        if reason is not None:
            raise TypeError(reason)
        if not rep.is_voxel:
            continue
        if picked is None:
            picked = rep
        elif least and rep.lod_error < picked.lod_error:
            picked = rep
        elif not least and rep.lod_error > picked.lod_error:
            picked = rep
    return picked


def finest_voxel(rep_ids):
    # type: (object) -> Optional[RepresentationId]
    """The voxel representation with the least ``lod_error``, ``None`` without voxels.

    This and :func:`coarsest_voxel` are the **only** legal way to name an end of a
    representation ladder. Format 4 stores a node's voxel span fine to coarse (LOD 0
    is the finest level), and a leaf's mesh row is appended after every voxel level,
    so the list is not monotonic in ``lod_error`` and neither end of the list means
    anything: the last entry is the mesh, and the first is the finest voxel only while
    the file behaves. Naming the ends by value therefore cannot rot if a future build
    changes the stored direction.

    On a tie at either end the member with the smallest LOD number wins, i.e. the
    earliest stored entry of the tie group, because that is the entry the container
    lists first; the two ends share the rule, so a ladder whose voxel errors are all
    equal has one answer, not two. The tie is real, not hypothetical: 94 of the 1181
    multi level nodes of tier A and 1 of the 787 of tier B repeat their coarsest
    ``lod_error`` (``docs/FORMAT.md`` 8.1, and the fixture's own tie control
    ``tests/fixtures/synth_assets.py:write_tie_asset``, which is also written with the
    tied pair listed the other way round to prove the answer comes from the stored order
    and not from ranking representation indices).

    The argument is a representation list in the order
    :meth:`HierarchyIndex.rep_ids` returns it, which is the container's order, and every
    entry has to be an attribute-shaped representation: a mapping or a raw table row is
    refused by :func:`ladder_row_error` as a ``TypeError`` naming the entry, because this
    function is the value-naming authority, not a place where two row shapes are guessed at.
    """
    return _voxel_end_by_error(rep_ids, least=True)


def coarsest_voxel(rep_ids):
    # type: (object) -> Optional[RepresentationId]
    """The voxel representation with the greatest ``lod_error``, earliest on a tie.

    The mirror of :func:`finest_voxel`, with the same tie-break and the same rule
    about which end of a list is meaningless. See that docstring for why the ends are
    named by value.
    """
    return _voxel_end_by_error(rep_ids, least=False)


def empty_positions():
    # type: () -> np.ndarray
    return np.zeros((0, 3), dtype=np.float32)


@dataclass(frozen=True)
class RepresentationId:
    """One drawable representation of one node.

    ``label`` is unique across the whole resource, ASCII, and stable for a
    given (node, representation) pair, because the CLI accepts it as a pick argument.

    ``lod_error`` is the geometric error of this representation: the voxel size
    of a voxel level, and ``0.0`` for a mesh, which is the exact source
    geometry. Consumers read the fields by attribute; the value is deliberately
    not a tuple, so ``for row in rep`` stays a TypeError instead of silently
    depending on field order.
    """

    node: int
    representation_index: int
    kind: str
    label: str
    lod_error: float = 0.0

    @property
    def is_voxel(self):
        # type: () -> bool
        return self.kind == KIND_VOXEL


@dataclass
class Geometry:
    """Fully decoded, space local geometry of one representation.

    ``positions`` are in the space named by ``space``; no transform is applied
    here. ``indices`` is populated for mesh representations only and is local to this
    representation.

    ``element_material`` holds one material id per *element*, and the element is
    the draw unit of the representation: a triangle for a mesh representation, so the
    column length equals ``indices.size // 3`` and the value is per triangle; a
    4x4x4 brick for a voxel representation, so the column length equals ``brick_count``
    and the value is per brick. It is never per voxel. A voxel representation draws one
    box per occupied cell, so a renderer that needs a material per vertex must
    expand the column first -- ``np.repeat(element_material, brick_counts)``
    gives the per voxel ids, and indexing the same column with
    ``voxel_brick_index`` gives the identical result (contract 10.12). Reusing
    the per brick column as if it were per voxel is the collapse these two
    arrays exist to prevent.

    ``brick_counts`` and ``voxel_brick_index`` describe the voxel brick layout
    for voxel representations and stay empty for meshes. ``brick_counts`` is one
    occupancy count per brick, in stored brick order; ``voxel_brick_index``
    maps every voxel, in the same order as ``positions``, back to the row of
    ``brick_counts`` that owns it. Together they let a renderer group voxels by
    brick without re-decoding the packed occupancy masks.

    ``brick_origin`` and ``brick_extent`` are the other two per brick arrays, and
    they are what a brick *occupies* rather than what it holds.  ``brick_origin``
    is the brick's 19 bit signed grid origin in voxel index units, the same
    ``origin`` :func:`atreeviewer.core.decode.brick_fields` answers and the same one
    ``positions`` is built from; ``brick_extent`` is ``block_max``, one row of 1..4
    per axis, so the brick's real range is
    ``origin .. origin + brick_extent``.  Both are empty for a mesh representation and both
    are indexed by the rows of ``brick_counts``, so ``voxel_brick_index`` reaches them
    per voxel too.  The two arrays exist because a renderer that draws bricks needs
    the brick's own box, and that box is not recoverable from voxel centers: rounding
    a center down to a lattice re-derives the grid from float32 arithmetic, while the
    file already stores the range.  On the shipped assets the stored origin is the
    brick's lowest occupied cell and ``block_max`` is one past its highest (10.67
    measured both on every brick of two assets), so the range is the file's answer and
    not something the renderer fits.

    ``voxel_ndf`` repeats the asset header field of the same name, and says what
    a voxel's colour A lane holds: the normal distribution's anisotropy when it
    is 1, the cell coverage when it is 0. The lane is a payload either way, so
    this is not about opacity; it decides what a *low* value means, which under
    the anisotropy reading is an isotropic distribution whose stored axis really
    is the surface normal, and under the coverage reading is simply a partly
    empty cell. Mesh records leave it at 0 because their A lane is the imported
    vertex alpha.
    """

    representation_index: int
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
        return int(self.positions.shape[0])

    @property
    def brick_count(self):
        # type: () -> int
        """Number of packed bricks this voxel representation stores, zero for a mesh."""
        return int(self.brick_counts.shape[0])

    @property
    def is_voxel(self):
        # type: () -> bool
        return self.kind == KIND_VOXEL

    def to_info(self):
        # type: () -> Dict[str, object]
        return {
            "representation_index": self.representation_index,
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

    The stored rows are rows 0..2 of the source-surface-to-assembly matrix, translation in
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
    """Structural queries over the node, representation and instance arrays.

    All fields are numpy arrays indexed by node or representation id, built in one
    vectorized pass at load time.

    Ownership is read off the node table and nowhere else. Format 4 deleted the
    ``part_index`` column of ``PackedInstance``, so the file no longer names the
    source surface a
    representation belongs to: the only thing it states is which node points at which
    row, either through a leaf's mesh slot or through the node's voxel span. Every
    owner answer below is therefore derived from those two columns (:attr:`representation_nodes`,
    :attr:`representation_owner_node`, :attr:`representation_owner_instance`), and
    nothing here walks the representation table, its runs or its array order to guess a group,
    because a leaf's voxel span is contiguous with the internal proxies of the
    same source surface in ``docs/v4_gaplist.md`` 1.6 asset C.
    """

    __slots__ = (
        "nodes",
        "representation_rows",
        "instances",
        "voxel_representation_indices",
        "node_count",
        "representation_count",
        "leaf_mask",
        "representation_is_voxel",
        "representation_space",
        "representation_node_indptr",
        "representation_node_rows",
        "representation_owner_node",
        "representation_owner_instance",
    )

    def __init__(self, nodes, representation_rows, instances, voxel_representation_indices):
        # type: (np.ndarray, np.ndarray, np.ndarray, np.ndarray) -> None
        self.nodes = nodes
        self.representation_rows = representation_rows
        self.instances = instances
        self.voxel_representation_indices = voxel_representation_indices
        self.node_count = int(nodes.shape[0])
        self.representation_count = int(representation_rows.shape[0])

        self.leaf_mask = np.ascontiguousarray(nodes["child0"] == _INVALID)
        self.representation_is_voxel = np.ascontiguousarray(
            (representation_rows["flags"] & np.uint32(REPRESENTATION_FLAG_VOXEL)) != 0
        )

        space = np.full(self.representation_count, -1, dtype=np.int8)
        leaf_nodes = np.flatnonzero(self.leaf_mask)
        internal_nodes = np.flatnonzero(~self.leaf_mask)

        # The three half pairs are the whole ownership evidence: every mesh row named by
        # a leaf, and every voxel row named by any node's span. They are concatenated
        # once and turned into a CSR, so the owner of a row is ``min`` of its node list
        # by construction rather than by a walk order that a future build could change.
        mesh_reps, mesh_nodes = self._mesh_pairs(leaf_nodes)
        instance_of_node = self._instance_column()
        leaf_reps, leaf_nodes_of = self._voxel_span_pairs(leaf_nodes)
        internal_reps, internal_nodes_of = self._voxel_span_pairs(internal_nodes)
        self._build_owner_index(
            np.concatenate((mesh_reps, leaf_reps, internal_reps)),
            np.concatenate((mesh_nodes, leaf_nodes_of, internal_nodes_of)),
            instance_of_node,
        )
        # A mesh row is local space before anything else is decided: it is a whole source
        # mesh, drawn with the owning leaf's instance transform (docs/FORMAT.md 6). Only
        # the rows a leaf actually names are marked, so a mesh slot that no leaf reaches
        # stays unreferenced and :meth:`space_name` refuses it instead of guessing.
        if mesh_reps.size:
            space[mesh_reps] = 0
        self._fill_voxel_space(
            space,
            ((leaf_reps, leaf_nodes_of, 0), (internal_reps, internal_nodes_of, 1)),
        )
        self.representation_space = space

    def _instance_column(self):
        # type: () -> np.ndarray
        """Every node's instance row, with the absent marker normalised to ``-1``.

        The marker must not survive as a huge positive index: every owner lookup tests
        for a negative value, so a leaked marker reads as a valid instance. Checking the
        whole column rather than only the leaves that own a mesh is what lets
        :meth:`_build_owner_index` answer for an internal owner too, and it is the
        strictness ``cli/_fallback.py`` already applies, so the two readers now refuse
        the same node id.
        """
        total_instances = int(self.instances.shape[0])
        raw_instance = self.nodes["instance_index"].astype(np.int64)
        instance_of_node = np.where(
            raw_instance == int(K_INVALID_INDEX), -1, raw_instance
        )
        bad_inst = (instance_of_node < -1) | (instance_of_node >= total_instances)
        if bad_inst.any():
            bad = int(np.flatnonzero(bad_inst)[0])
            raise AtreeFormatError(
                "node %d references instance %d, past the instance count %d"
                % (bad, int(instance_of_node[bad]), total_instances)
            )
        return instance_of_node

    def _mesh_pairs(self, leaf_nodes):
        # type: (np.ndarray) -> Tuple[np.ndarray, np.ndarray]
        """Leaf mesh references as ``(row, node)`` pairs.

        A mesh row is placed by leaves: an internal node has no instance to draw it
        with, so its mesh slot claims no ownership and no space, which is the same
        verdict :meth:`_fill_voxel_space` reaches for a voxel row. The id check still
        runs over *every* node, because a row the display layer ignores is a
        contradiction the file states, and ``cli/_fallback.py`` refuses it the same way.
        """
        raw_mesh = self.nodes["mesh_representation_index"].astype(np.int64)
        named = raw_mesh != int(K_INVALID_INDEX)
        # Anything that is not the absent marker has to name a real representation.
        # Filtering an out of range reference instead would leave the file loadable
        # with a node that quietly owns no mesh, which is a wrong file reading as a
        # right one; the voxel path below already refuses the same contradiction.
        outside = named & ((raw_mesh < 0) | (raw_mesh >= self.representation_count))
        if outside.any():
            bad = int(np.flatnonzero(outside)[0])
            raise AtreeFormatError(
                "node %d references mesh representation %d, past the representation count %d"
                % (bad, int(raw_mesh[bad]), self.representation_count)
            )
        rows = np.flatnonzero(named & self.leaf_mask).astype(np.int64)
        if rows.size == 0:
            return np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.int64)
        return raw_mesh[rows], rows

    def _voxel_span_pairs(self, group):
        # type: (np.ndarray) -> Tuple[np.ndarray, np.ndarray]
        """``(row, node)`` pairs for every entry of this node group's voxel spans.

        The span rule is the one :meth:`_fill_voxel_space` applies and the one
        :meth:`node_voxel_representations` repeats per node: a span that runs off the index
        array, or names a row off the representation table, is refused rather than clipped,
        so a caller cannot report a node's ladder as the levels that survived a clip.
        Returning the pairs instead of writing the table is what lets the owner CSR
        and the space table be built from one reading of the same bytes.
        """
        empty = np.zeros(0, dtype=np.int64)
        if group.size == 0:
            return empty, empty
        indices = self.voxel_representation_indices
        offsets = self.nodes["voxel_index_offset"][group].astype(np.int64)
        counts = self.nodes["voxel_index_count"][group].astype(np.int64)
        keep = counts > 0
        if not keep.any():
            return empty, empty
        offsets = offsets[keep]
        counts = counts[keep]
        group = group[keep]
        # The offsets are unsigned, so only the upper edge can be crossed.
        if (offsets + counts > indices.size).any():
            bad = int(np.flatnonzero(offsets + counts > indices.size)[0])
            raise AtreeFormatError(
                "node %d voxel range [%d, %d) is outside the voxel representation "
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
        rows = indices[positions].astype(np.int64)
        nodes_of = np.repeat(group.astype(np.int64), counts)
        if (rows >= self.representation_count).any():
            bad = int(np.flatnonzero(rows >= self.representation_count)[0])
            raise AtreeFormatError(
                "node %d references voxel representation %d, past the representation count %d"
                % (int(nodes_of[bad]), int(rows[bad]), self.representation_count)
            )
        return rows, nodes_of

    def _build_owner_index(self, rows, nodes_of, instance_of_node):
        # type: (np.ndarray, np.ndarray, np.ndarray) -> None
        """Turn the ``(row, node)`` evidence into a CSR plus the two owner columns.

        ``representation_node_rows`` is sorted by ``(row, node)``, so a row's slice is
        ascending node ids and its first entry is ``min(representation_nodes(row))``.
        That is the stable-owner promise the retired ``representation_owner_instance`` docstring
        already made ("the lowest numbered owning leaf"): lowest, not first seen, so a
        reordered payload gives the same answer. An unreferenced row keeps ``-1`` in
        both owner columns, which :meth:`space_name` refuses and the summaries report
        as ``None``.
        """
        if rows.size:
            order = np.lexsort((nodes_of, rows))
            sorted_rows = rows[order]
            sorted_nodes = nodes_of[order]
            per_row = np.bincount(sorted_rows, minlength=self.representation_count)
        else:
            sorted_rows = rows
            sorted_nodes = nodes_of
            per_row = np.zeros(self.representation_count, dtype=np.int64)
        indptr = np.zeros(self.representation_count + 1, dtype=np.int64)
        np.cumsum(per_row, out=indptr[1:])
        self.representation_node_indptr = indptr
        self.representation_node_rows = np.ascontiguousarray(sorted_nodes, dtype=np.uint32)

        owner = np.full(self.representation_count, -1, dtype=np.int64)
        claimed = per_row > 0
        if claimed.any():
            owner[claimed] = sorted_nodes[indptr[:-1][claimed]]
        self.representation_owner_node = owner

        # ``instance_of_node`` is already normalised and range checked, so the gather
        # is safe for every owner, including an internal node whose answer is "no
        # instance". A mesh row and a leaf voxel row now answer the same way because
        # the owner is a node in every case, which is the uniformity NAMING.md Q4
        # records as a behaviour change against ``representation_owner_instance``.
        owner_instance = np.full(self.representation_count, -1, dtype=np.int64)
        has_owner = owner >= 0
        if has_owner.any():
            owner_instance[has_owner] = instance_of_node[owner[has_owner]]
        self.representation_owner_instance = owner_instance

    def _fill_voxel_space(self, space, pairs):
        # type: (np.ndarray, Tuple[Tuple[np.ndarray, np.ndarray, int], ...]) -> None
        """Mark each voxel row's space from the node group that references it.

        The scan order is leaves first, then internal nodes, and the first writer wins,
        because that is the only place the two groups can be told apart: a row claimed
        by both has two transforms and is refused, not resolved by precedence. The
        owner columns come from :meth:`_build_owner_index`, which reads the same pairs,
        so the space table and the owner table cannot disagree about which rows the
        tree reaches.
        """
        for rep_indices, nodes_of, value in pairs:
            if rep_indices.size == 0:
                continue
            first = space[rep_indices] < 0
            space[rep_indices[first]] = np.int8(value)
            clash = (space[rep_indices] != np.int8(value)) & ~first
            if clash.any():
                bad = int(np.flatnonzero(clash)[0])
                raise AtreeFormatError(
                    "representation %d is claimed by both a leaf and an internal node, "
                    "so its space is ambiguous" % int(rep_indices[bad])
                )

    def representation_nodes(self, representation_index):
        # type: (int) -> List[int]
        """Every node that references this representation, ascending node id.

        A mesh representation and a leaf's voxel representations are shared by every
        leaf that draws that source surface, so this list normally has one entry per
        instance of it. An internal node's own voxel proxy is referenced once. Empty
        when the tree never reaches the row, which is a file the reader still loads but
        reports through :meth:`representation_owner_node` as ``None``.

        Backed by the CSR built once at load time in :meth:`_build_owner_index`, so the
        answer costs a slice, not a tree walk.
        """
        index = int(representation_index)
        if index < 0 or index >= self.representation_count:
            raise AtreeFormatError(
                "representation index %d out of range 0..%d" % (index, self.representation_count - 1)
            )
        start = int(self.representation_node_indptr[index])
        stop = int(self.representation_node_indptr[index + 1])
        return [int(node) for node in self.representation_node_rows[start:stop]]

    def space_name(self, representation_index):
        # type: (int) -> str
        """``"local"`` or ``"assembly"`` for a representation reached from the tree.

        Raises when the representation is not referenced by any node, because then no
        transform rule applies to it and guessing would silently render the
        geometry in the wrong space.
        """
        representation_index = int(representation_index)
        if representation_index < 0 or representation_index >= self.representation_count:
            raise AtreeFormatError(
                "representation index %d out of range 0..%d" % (representation_index, self.representation_count - 1)
            )
        value = int(self.representation_space[representation_index])
        if value == 0:
            return SPACE_LOCAL
        if value == 1:
            return SPACE_ASSEMBLY
        raise AtreeFormatError(
            "representation %d is not referenced by any node, so its space is unknown"
            % representation_index
        )

    def node_voxel_representations(self, node):
        # type: (int) -> List[int]
        """The node's voxel representation ids, in stored order.

        The span rule is the one :meth:`_fill_voxel_space` applies to the whole
        table at construction, repeated here for a caller that asks for one node:
        a span that runs off the end is refused instead of shortened, so the level
        list a viewer sees is the list the asset claims to have.
        """
        index = int(node)
        if index < 0 or index >= self.node_count:
            raise AtreeFormatError(
                "node index %d out of range 0..%d" % (index, self.node_count - 1)
            )
        offset = int(self.nodes["voxel_index_offset"][index])
        count = int(self.nodes["voxel_index_count"][index])
        if count <= 0:
            return []
        size = int(self.voxel_representation_indices.size)
        end = offset + count
        # ``_fill_voxel_space`` refuses the same out of range span across the whole
        # table, and clamping it here would report a node's representation list as if
        # the asset had only ever held the levels that survived the clip (10.71).
        if offset < 0 or end > size:
            raise AtreeFormatError(
                "node %d voxel range [%d, %d) is outside the voxel representation index "
                "array (%d entries)" % (index, offset, end, size)
            )
        return [int(c) for c in self.voxel_representation_indices[offset:end]]

    def representations(self, node):
        # type: (int) -> List[RepresentationId]
        """The node's representations in the order the container stores them.

        Format 4 stores a node's ``voxel_representation_indices`` span **fine to coarse**, so
        entry 0 is LOD 0, the finest voxel level, and the largest error is last
        (``docs/FORMAT.md`` 8.1). The stored order is non-decreasing in ``lod_error``
        but not strictly so: two levels can share an error, and the LOD number is the
        stored position, which no sort of the errors can recover. There is therefore no
        sort here, and none may be added: a caller that wants an end of the ladder
        takes it by value through :func:`finest_voxel` or :func:`coarsest_voxel`.

        A leaf that owns a mesh gets that mesh appended after every voxel level, which
        is why the returned list is deliberately not monotonic in ``lod_error``: a mesh
        is exact, so its error is ``0.0`` and it is the finest thing the node has, yet
        it sits at the end. The last entry of the list is therefore never "the finest
        voxel", and the first is only the finest voxel while the file keeps its
        direction.
        """
        node = int(node)
        voxel_ids = self.node_voxel_representations(node)
        out = []  # type: List[RepresentationId]
        if voxel_ids:
            ids = np.asarray(voxel_ids, dtype=np.int64)
            errors = np.asarray(self.representation_rows["lod_error"][ids], dtype=np.float32)
            for lod_index, pos in enumerate(ids):
                pos = int(pos)
                out.append(
                    RepresentationId(
                        node=node,
                        representation_index=pos,
                        kind=KIND_VOXEL,
                        label=voxel_label(node, int(lod_index), float(errors[lod_index])),
                        lod_error=float(errors[lod_index]),
                    )
                )
        mesh = int(self.nodes["mesh_representation_index"][node])
        if not is_invalid(mesh) and 0 <= mesh < self.representation_count:
            out.append(
                RepresentationId(
                    node=node,
                    representation_index=mesh,
                    kind=KIND_MESH,
                    label=mesh_label(node, int(self.representation_rows["num_tris"][mesh])),
                    lod_error=0.0,
                )
            )
        return out


class HierarchyProjection(object):
    """The whole node tree projected once into arrays a view reads directly.

    The Hierarchy tab has to fill one row per node on every rebuild. The per node
    accessors on :class:`~atreeviewer.core.resource.AtreeResource` are correct but
    each one allocates a dict, a list of ``RepresentationId`` and a run of numpy
    scalar reads: one sweep of the 2361 rows of tier A through
    ``controller.node_info()`` measures 88 to 95 ms on the development machine, and
    the phase 15 report put the whole ``hierarchy_graph.rebuild()`` that wraps such a
    sweep at 332.89 ms. Building this class for the same tree measures about 0.8 ms.
    This class answers the same questions in **one call**: every attribute below is a
    numpy array indexed by *row*, and a model builds thousands of rows with no Python
    loop over nodes and no per node allocation.

    Row order
        Depth first, children left to right (``child0`` before ``child1``), roots
        in ascending node order. That is the order an outline view displays, and it
        makes ``docs/FORMAT.md`` ("a subtree occupies the contiguous range") a
        property of the arrays: ``subtree_rows(row)`` is
        ``[row, row + subtree_size[row])``. The order is computed from the child
        links, not read off the payload, so a file whose node table is not stored
        in preorder still projects correctly; ``node_at_row`` and ``row_of_node``
        translate between node ids and rows.

    Absent indices
        Every index array is ``uint32`` and uses the container's own marker
        ``K_INVALID_INDEX`` (``0xFFFFFFFF``): ``parent_row`` at a root,
        ``rep_index`` for a node that carries no geometry, ``child_rows`` only
        inside the ranges named by ``child_indptr``. No array here substitutes ``0``
        for "absent" -- ``0`` is the root's id and a fake there would read as a
        real edge.

    Refused input
        A child id outside the node array, a node named by two parents, a node
        that names itself, and nodes unreachable from any root (which is what a
        cycle looks like) all raise :class:`AtreeFormatError`, the same way
        :meth:`HierarchyIndex.__init__` refuses an out of range mesh reference
        instead of quietly dropping it: a wrong file must not read as a right one.
        A single child in ``child1`` with ``child0`` absent is refused too, because
        :attr:`HierarchyIndex.leaf_mask` defines a leaf by ``child0`` and would
        otherwise report a leaf that has a child.

    Static versus mutable
        Everything here is a function of ``nodes``, ``representation_rows`` and
        ``voxel_representation_indices`` alone. None of those tables change during a
        session -- visibility, selection, the chosen representation and the LOD
        state live in ``atreeviewer/ui/facade.py`` and
        ``atreeviewer/cli/controller.py`` -- so the projection is computed once per
        resource and nothing in the viewer invalidates it. The one per node value
        that *is* mutable is which representation a node is currently showing, and
        it is deliberately not stored here: keep a ``uint32`` vector of representation ids
        (seed it from :attr:`rep_index`), and refresh every visible count with one
        gather against :attr:`representation_triangles` / :attr:`representation_voxels` /
        :attr:`representation_elements`. If a future edit path ever replaces the node table
        wholesale, :meth:`~atreeviewer.core.resource.AtreeResource.invalidate_hierarchy_projection`
        is the documented hook.
    """

    __slots__ = (
        "row_count", "node_at_row", "row_of_node", "depth", "parent_row",
        "child_indptr", "child_rows", "subtree_size", "leaf", "interior",
        "root_rows", "max_depth", "rep_index", "rep_kind",
        "reps_own", "triangles_own", "voxels_own", "elements_own",
        "reps_subtree", "triangles_subtree", "voxels_subtree",
        "elements_subtree", "representation_triangles", "representation_voxels",
        "representation_bricks", "representation_elements", "representation_is_voxel",
    )

    def __init__(self, nodes, representation_rows, voxel_representation_indices=None):
        # type: (np.ndarray, np.ndarray, Optional[np.ndarray]) -> None
        nodes = np.asarray(nodes)
        representation_rows = np.asarray(representation_rows)
        if nodes.ndim != 1:
            raise AtreeFormatError(
                "hierarchy projection needs a 1-D node array, got %d dimensions"
                % int(nodes.ndim)
            )
        count = int(nodes.shape[0])
        child0 = nodes["child0"]
        child1 = nodes["child1"]
        has0 = child0 != _INVALID
        has1 = child1 != _INVALID

        lone = np.flatnonzero(~has0 & has1)
        if lone.size:
            raise AtreeFormatError(
                "node %d names child1 %d while child0 is absent, but the node table"
                " spells a leaf as child0 == 0xFFFFFFFF"
                % (int(lone[0]), int(child1[lone[0]]))
            )

        self.row_count = count
        self._build_representation_arrays(representation_rows)
        if count == 0:
            self._set_empty()
            return

        parent = self._derive_parent(child0, child1, has0, has1, count)
        depth, roots, max_depth = self._derive_depth(parent, child0, child1, count)
        self.max_depth = int(max_depth)
        size = self._derive_subtree_size(depth, parent, max_depth, count)
        rank = self._derive_rows(depth, parent, child0, child1, has1, roots, size, max_depth, count)

        node_at_row = np.empty(count, dtype=np.uint32)
        node_at_row[rank] = np.arange(count, dtype=np.uint32)
        rows = node_at_row.astype(np.int64)
        self.node_at_row = node_at_row
        self.row_of_node = np.ascontiguousarray(rank, dtype=np.uint32)
        self.depth = np.ascontiguousarray(depth[rows], dtype=np.uint32)

        parent_of_row = parent[rows]
        has_parent = parent_of_row != _INVALID
        parent_row = np.full(count, K_INVALID_INDEX, dtype=np.uint32)
        parent_row[has_parent] = rank[parent_of_row[has_parent].astype(np.int64)]
        self.parent_row = np.ascontiguousarray(parent_row, dtype=np.uint32)
        self.root_rows = np.flatnonzero(~has_parent).astype(np.uint32)

        leaf = np.ascontiguousarray(child0[rows] == _INVALID)
        self.leaf = leaf
        self.interior = np.ascontiguousarray(~leaf)
        # ``size`` is derived in node order, so it has to be gathered the same way
        # ``depth`` and ``parent_row`` are. Every array of this class is indexed by
        # row, and a stored table that is not in DFS preorder (which the shipped
        # assets happen to be, hiding the difference) would otherwise report the
        # subtree width of some other node.
        self.subtree_size = np.ascontiguousarray(size[rows], dtype=np.uint32)
        self._build_children(leaf, child0, child1, rows, count)

        mesh = nodes["mesh_representation_index"][rows]
        has_mesh = np.ascontiguousarray(mesh != _INVALID)
        offsets = nodes["voxel_index_offset"][rows].astype(np.int64)
        levels = nodes["voxel_index_count"][rows].astype(np.int64)
        flat = self._voxel_flat(voxel_representation_indices, offsets, levels, count)
        self._build_counts(flat, offsets, levels, mesh, has_mesh, leaf, count)
        self._build_representatives(flat, offsets, levels, mesh, has_mesh, leaf, representation_rows, count)
        self._roll_up(count)

    # ------------------------------------------------------------------ setup
    def _voxel_flat(self, voxel_representation_indices, offsets, levels, count):
        # type: (Optional[np.ndarray], np.ndarray, np.ndarray, int) -> np.ndarray
        if voxel_representation_indices is None:
            voxel_representation_indices = np.zeros(0, dtype=np.uint32)
        flat = np.asarray(voxel_representation_indices).astype(np.int64).ravel()
        beyond = np.flatnonzero(offsets + levels > flat.size)
        if beyond.size:
            row = int(beyond[0])
            raise AtreeFormatError(
                "row %d voxel range [%d, %d) is outside the voxel representation index"
                " array (%d entries)"
                % (row, int(offsets[row]), int(offsets[row] + levels[row]), int(flat.size))
            )
        if flat.size and bool((flat < 0).any()):
            # Signedness comes from the caller, never from a file: ``array_dtypes`` makes
            # this column an unsigned read in both readers, so the cast above cannot go
            # negative for anything a container hands over. A caller that builds the array
            # in process can, and silently: without this refusal the value lands in a
            # uint32 result column, wraps to the invalid marker, and the node then reports
            # no representation and no voxels instead of failing. The range check keeps
            # priority above this one because a span that runs past the array is the
            # actionable finding whatever the entries hold.
            raise AtreeFormatError("voxel representation index array holds a negative entry")
        return flat

    def _set_empty(self):
        # type: () -> None
        empty = np.zeros(0, dtype=np.uint32)
        zero_i = np.zeros(0, dtype=np.int64)
        self.node_at_row = empty
        self.row_of_node = empty.copy()
        self.depth = empty.copy()
        self.parent_row = empty.copy()
        self.child_indptr = np.zeros(1, dtype=np.uint32)
        self.child_rows = empty.copy()
        self.subtree_size = empty.copy()
        self.leaf = np.zeros(0, dtype=bool)
        self.interior = np.zeros(0, dtype=bool)
        self.root_rows = empty.copy()
        self.max_depth = -1
        self.rep_index = empty.copy()
        self.rep_kind = np.zeros(0, dtype=np.uint8)
        self.reps_own = zero_i
        self.triangles_own = zero_i.copy()
        self.voxels_own = zero_i.copy()
        self.elements_own = zero_i.copy()
        self.reps_subtree = zero_i.copy()
        self.triangles_subtree = zero_i.copy()
        self.voxels_subtree = zero_i.copy()
        self.elements_subtree = zero_i.copy()

    def _build_representation_arrays(self, representation_rows):
        # type: (np.ndarray) -> None
        """Per representation element counts, so a mutable choice costs one gather.

        ``representation_elements`` follows the contract 3 rule :meth:`
        AtreeResource.representation_summary` documents for ``Geometry.element_material``:
        one entry per brick for a voxel representation, one per triangle for a mesh
        representation. ``docs/FORMAT.md`` says the unused payload of a representation is zero,
        so the triangle and voxel columns are already honest without a mask.
        """
        rows = int(representation_rows.shape[0]) if representation_rows.ndim == 1 else 0
        if representation_rows.ndim == 1 and representation_rows.dtype.names:
            flags = representation_rows["flags"]
            triangles = representation_rows["num_tris"].astype(np.int64)
            voxels = representation_rows["num_voxels"].astype(np.int64)
            bricks = representation_rows["num_bricks"].astype(np.int64)
        else:
            flags = np.zeros(rows, dtype=np.uint32)
            triangles = np.zeros(rows, dtype=np.int64)
            voxels = np.zeros(rows, dtype=np.int64)
            bricks = np.zeros(rows, dtype=np.int64)
        is_voxel = np.ascontiguousarray((flags & np.uint32(REPRESENTATION_FLAG_VOXEL)) != 0)
        self.representation_is_voxel = is_voxel
        self.representation_triangles = np.ascontiguousarray(triangles)
        self.representation_voxels = np.ascontiguousarray(voxels)
        self.representation_bricks = np.ascontiguousarray(bricks)
        self.representation_elements = np.ascontiguousarray(np.where(is_voxel, bricks, triangles))

    # ------------------------------------------------------------- derivation
    def _derive_parent(self, child0, child1, has0, has1, count):
        # type: (np.ndarray, np.ndarray, np.ndarray, np.ndarray, int) -> np.ndarray
        parent = np.full(count, K_INVALID_INDEX, dtype=np.uint32)
        kids = np.concatenate(
            (child0[has0].astype(np.int64), child1[has1].astype(np.int64))
        )
        src = np.concatenate((np.flatnonzero(has0), np.flatnonzero(has1)))
        if kids.size == 0:
            return parent
        outside = np.flatnonzero((kids < 0) | (kids >= count))
        if outside.size:
            bad = int(outside[0])
            raise AtreeFormatError(
                "node %d names child %d, outside the node array of %d nodes"
                % (int(src[bad]), int(kids[bad]), count)
            )
        loops = np.flatnonzero(kids == src)
        if loops.size:
            bad = int(loops[0])
            raise AtreeFormatError(
                "node %d names itself as its own child, so the hierarchy has no root"
                % int(src[bad])
            )
        refs = np.bincount(kids, minlength=count)
        shared = np.flatnonzero(refs > 1)
        if shared.size:
            node = int(shared[0])
            owners = src[kids == node]
            raise AtreeFormatError(
                "node %d is named as a child by %d nodes (%d and %d), so the"
                " hierarchy is not a tree"
                % (node, int(refs[node]), int(owners[0]), int(owners[1]))
            )
        parent[kids] = src.astype(np.uint32)
        return parent

    def _derive_depth(self, parent, child0, child1, count):
        # type: (np.ndarray, np.ndarray, np.ndarray, int) -> Tuple[np.ndarray, np.ndarray, int]
        roots = np.flatnonzero(parent == _INVALID)
        depth = np.full(count, K_INVALID_INDEX, dtype=np.uint32)
        if roots.size == 0:
            raise AtreeFormatError(
                "the node table has no root: every node is named as a child by"
                " another node, so the hierarchy contains a cycle"
            )
        depth[roots] = 0
        frontier = roots
        level = 0
        while frontier.size and level <= count:
            left = frontier[child0[frontier] != _INVALID]
            right = frontier[child1[frontier] != _INVALID]
            pieces = []
            if left.size:
                pieces.append(child0[left].astype(np.int64))
            if right.size:
                pieces.append(child1[right].astype(np.int64))
            level += 1
            if not pieces:
                break
            kids = np.concatenate(pieces)
            fresh = kids[depth[kids] == _INVALID]
            depth[fresh] = level
            frontier = fresh
        unreached = np.flatnonzero(depth == _INVALID)
        if unreached.size:
            raise AtreeFormatError(
                "%d node(s) are not reachable from any root, the first being node"
                " %d, so the hierarchy is a cycle or a forest with a broken edge"
                % (int(unreached.size), int(unreached[0]))
            )
        return depth, roots, int(depth.max())

    def _derive_subtree_size(self, depth, parent, max_depth, count):
        # type: (np.ndarray, np.ndarray, int, int) -> np.ndarray
        """One scatter per depth level, deepest first, so children settle first.

        The loop runs ``max_depth`` times over whole levels; it is never a loop
        over nodes, which is what the phase 15 build could not afford.
        """
        size = np.ones(count, dtype=np.int64)
        parents = parent.astype(np.int64)
        for level in range(max_depth, 0, -1):
            at = np.flatnonzero(depth == level)
            if at.size == 0:
                continue
            np.add.at(size, parents[at], size[at])
        return size

    def _derive_rows(self, depth, parent, child0, child1, has1, roots, size, max_depth, count):
        # type: (np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, int, int) -> np.ndarray
        """DFS preorder rank, one vector pass per level.

        A first child takes the row right after its parent; a second child takes
        the row after the whole subtree of the first. Both follow from preorder,
        so one forward sweep over the levels fixes every rank without recursion.
        """
        rank = np.full(count, K_INVALID_INDEX, dtype=np.uint32)
        starts = np.zeros(roots.size, dtype=np.int64)
        if roots.size > 1:
            np.cumsum(size[roots][:-1], out=starts[1:])
        rank[roots] = starts.astype(np.uint32)
        for level in range(0, max_depth):
            at = np.flatnonzero(depth == level)
            if at.size == 0:
                continue
            left = at[child0[at] != _INVALID]
            if left.size:
                rank[child0[left].astype(np.int64)] = rank[left] + 1
            right = at[has1[at]]
            if right.size:
                first = child0[right].astype(np.int64)
                rank[child1[right].astype(np.int64)] = rank[right] + 1 + size[first]
        missing = np.flatnonzero(rank == _INVALID)
        if missing.size:
            raise AtreeFormatError(
                "node %d got no DFS row, which means a child link skips a level"
                % int(missing[0])
            )
        clash = np.flatnonzero(np.bincount(rank.astype(np.int64), minlength=count) > 1)
        if clash.size:
            raise AtreeFormatError(
                "two nodes both project to DFS row %d, so the child links are not"
                " a tree" % int(clash[0])
            )
        return rank

    def _build_children(self, leaf, child0, child1, rows, count):
        # type: (np.ndarray, np.ndarray, np.ndarray, np.ndarray, int) -> None
        """Children as CSR, holding *row* numbers so no conversion is needed.

        ``child_rows`` is read with ``child_indptr``: the children of row ``i``
        are ``child_rows[child_indptr[i]:child_indptr[i + 1]]``, left to right. The
        entries are the ranks of the child nodes themselves, so the CSR cannot drift
        away from ``node_at_row`` -- it is the same map applied to the same edges.
        """
        padded = np.full((count, 2), K_INVALID_INDEX, dtype=np.uint32)
        left = np.flatnonzero(~leaf)
        right = np.flatnonzero(child1[rows] != _INVALID)
        if left.size:
            padded[left, 0] = self.row_of_node[child0[rows[left]].astype(np.int64)]
        if right.size:
            padded[right, 1] = self.row_of_node[child1[rows[right]].astype(np.int64)]
        counts = np.zeros(count, dtype=np.int64)
        counts[left] += 1
        counts[right] += 1
        indptr = np.zeros(count + 1, dtype=np.int64)
        np.cumsum(counts, out=indptr[1:])
        flat = padded.ravel()
        self.child_indptr = np.ascontiguousarray(indptr, dtype=np.uint32)
        self.child_rows = np.ascontiguousarray(flat[flat != _INVALID], dtype=np.uint32)

    def _build_counts(self, flat, offsets, levels, mesh, has_mesh, leaf, count):
        # type: (np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, int) -> None
        """Own representation_rows, triangles, voxels and elements per row, by range sum.

        ``voxel_representation_indices`` is one contiguous range per node, so a node's
        voxel totals are a prefix-sum difference: four numpy calls for the whole
        tree, no per node work at all.
        """
        tris = self.representation_triangles
        vox = self.representation_voxels
        bricks = self.representation_bricks
        if flat.size:
            outside = np.flatnonzero(flat >= tris.size)
            if outside.size:
                raise AtreeFormatError(
                    "voxel representation index array names representation %d, past the representation"
                    " table of %d rows" % (int(flat[outside[0]]), int(tris.size))
                )
        mesh_representation = np.where(has_mesh, mesh.astype(np.int64), 0)
        mesh_tri = np.zeros(count, dtype=np.int64)
        if has_mesh.any():
            over = np.flatnonzero(mesh_representation >= tris.size)
            if over.size:
                raise AtreeFormatError(
                    "row %d names mesh representation %d, past the representation table of %d rows"
                    % (int(over[0]), int(mesh[over[0]]), int(tris.size))
                )
            mesh_tri[has_mesh] = tris[mesh_representation[has_mesh]]
        self.reps_own = levels + has_mesh.astype(np.int64)
        self.triangles_own = _segment_sum(tris[flat], offsets, levels) + mesh_tri
        self.voxels_own = _segment_sum(vox[flat], offsets, levels)
        self.elements_own = _segment_sum(bricks[flat], offsets, levels) + mesh_tri
        del mesh_representation

    def _build_representatives(self, flat, offsets, levels, mesh, has_mesh, leaf, representation_rows, count):
        # type: (np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, int) -> None
        """The representation each row shows, by the rule in
        :meth:`~atreeviewer.core.resource.AtreeResource.default_representation`.

        Kept in one place and read by the same priority list, so the batch answer and
        the per node answer cannot drift: an internal node with voxel levels gets its
        coarsest, any node with a mesh and no voxel level gets the mesh, a leaf gets its
        mesh when it owns one and otherwise its finest voxel level.

        Both ends are named by ``lod_error``, never by a position, because format 4
        stores a span fine to coarse and appends the mesh last, so neither end of the
        stored list means anything. The scan walks the span in stored order and compares
        strictly on both sides, which makes the *earliest* member of a tie group win,
        the same tie-break :func:`finest_voxel` and :func:`coarsest_voxel` apply to a
        representation list: the smallest LOD number, one rule for both ends. The two are
        then provably the same entry for every node, including a ladder whose coarsest
        value repeats, which is 94 of the 1181 multi level nodes of tier A and 1 of the
        787 of tier B (measured on the shipped bytes; tier C and tier D have none). The
        scan runs once per LOD level (13 on tier A), never once per node.
        """
        coarse = np.full(count, K_INVALID_INDEX, dtype=np.uint32)
        fine = np.full(count, K_INVALID_INDEX, dtype=np.uint32)
        coarse_err = np.full(count, -np.inf, dtype=np.float64)
        fine_err = np.full(count, np.inf, dtype=np.float64)
        errors = representation_rows["lod_error"].astype(np.float64) if flat.size else np.zeros(0, dtype=np.float64)
        max_levels = int(levels.max()) if count else 0
        for step in range(max_levels):
            at = np.flatnonzero(levels > step)
            if at.size == 0:
                continue
            representation_index = flat[offsets[at] + step]
            err = errors[representation_index]
            higher = err > coarse_err[at]
            if higher.any():
                picked = at[higher]
                coarse[picked] = representation_index[higher]
                coarse_err[picked] = err[higher]
            lower = err < fine_err[at]
            if lower.any():
                picked = at[lower]
                fine[picked] = representation_index[lower]
                fine_err[picked] = err[lower]
        has_voxels = levels > 0
        rep = np.full(count, K_INVALID_INDEX, dtype=np.uint32)
        kind = np.zeros(count, dtype=np.uint8)
        first = ~leaf & has_voxels
        second = ~first & has_mesh
        third = ~first & ~second & has_voxels
        rep[first] = coarse[first]
        kind[first] = REP_VOXEL
        rep[second] = mesh[second]
        kind[second] = REP_MESH
        rep[third] = fine[third]
        kind[third] = REP_VOXEL
        self.rep_index = np.ascontiguousarray(rep, dtype=np.uint32)
        self.rep_kind = np.ascontiguousarray(kind, dtype=np.uint8)

    def _roll_up(self, count):
        # type: (int) -> None
        self.reps_subtree = self.subtree_rollup(self.reps_own)
        self.triangles_subtree = self.subtree_rollup(self.triangles_own)
        self.voxels_subtree = self.subtree_rollup(self.voxels_own)
        self.elements_subtree = self.subtree_rollup(self.elements_own)

    # ------------------------------------------------------------- accessors
    def subtree_rollup(self, values):
        # type: (np.ndarray) -> np.ndarray
        """Sum a per row vector over each row's subtree, in two numpy calls.

        Preorder makes a subtree the contiguous range ``[row, row + size)``, so the
        rollup is a prefix-sum difference. Use it for anything mutable the view
        owns: visible node counts, selected totals, per material sums.
        """
        values = np.asarray(values)
        if values.shape[0] != self.row_count:
            raise AtreeFormatError(
                "subtree rollup expects %d rows, got %d" % (self.row_count, int(values.shape[0]))
            )
        kind = values.dtype.kind
        if kind not in "biufc":
            raise AtreeFormatError(
                "subtree rollup needs a numeric column, got %s" % values.dtype
            )
        # A count stays a count: widening a bool or an unsigned column to float64
        # would make the rollup of a row count print as "3.0", and an unsigned total
        # above 2**53 would silently round. Signed and unsigned each get the widest
        # integer of their own sign, floats and complex keep their own kind.
        if kind == "u":
            dtype = np.dtype(np.uint64)
        elif kind in "bi":
            dtype = np.dtype(np.int64)
        else:
            dtype = np.promote_types(values.dtype, np.float64)
        prefix = np.zeros(self.row_count + 1, dtype=dtype)
        np.cumsum(values, out=prefix[1:])
        rows = np.arange(self.row_count, dtype=np.int64)
        out = prefix[rows + self.subtree_size.astype(np.int64)] - prefix[rows]
        return np.ascontiguousarray(out)

    def subtree_rows(self, row):
        # type: (int) -> Tuple[int, int]
        """Half open row range of the subtree rooted at ``row``, itself included."""
        index = self._check_row(row)
        return index, index + int(self.subtree_size[index])

    def children(self, row):
        # type: (int) -> np.ndarray
        """Row numbers of a row's children, left to right (empty for a leaf)."""
        index = self._check_row(row)
        start = int(self.child_indptr[index])
        stop = int(self.child_indptr[index + 1])
        return self.child_rows[start:stop]

    def descendants(self, row):
        # type: (int) -> np.ndarray
        """Every row of a subtree, in display order, the row itself first."""
        start, stop = self.subtree_rows(row)
        return np.arange(start, stop, dtype=np.uint32)

    def ancestors(self, row):
        # type: (int) -> np.ndarray
        """Row numbers from the parent up to the root, nearest first."""
        index = self._check_row(row)
        chain = []
        guard = 0
        while guard <= self.row_count:
            parent = int(self.parent_row[index])
            if parent == int(K_INVALID_INDEX):
                return np.asarray(chain, dtype=np.uint32)
            chain.append(parent)
            index = parent
            guard += 1
        raise AtreeFormatError(
            "row %d has more ancestors than there are rows, so parent_row is cyclic"
            % index
        )

    def rep_kind_name(self, row):
        # type: (int) -> Optional[str]
        """``"mesh"``, ``"voxel"`` or ``None`` for the row's representative."""
        return REP_KIND_NAMES[int(self.rep_kind[self._check_row(row)])]

    def _check_row(self, row):
        # type: (int) -> int
        index = int(row)
        if index < 0 or index >= self.row_count:
            # The bound is the inclusive admissible range, which is the truth for every
            # projection that has a row. An empty projection has no such range, so the
            # clamped lower edge prints "0..0" and names a row zero that does not exist:
            # the refusal is right, the sentence is only misleading, and the wording is
            # inside the outward copy freeze. tests/test_refusal_surfaces.py pins it as it
            # reads and docs/review/w6_refusal_surfaces.md carries the change request.
            raise AtreeFormatError(
                "row %d out of range 0..%d" % (index, max(0, self.row_count - 1))
            )
        return index

    def __repr__(self):
        # type: () -> str
        return "HierarchyProjection(rows=%d, max_depth=%d, leaves=%d)" % (
            self.row_count, self.max_depth, int(self.leaf.sum())
        )


def _segment_sum(values, offsets, lengths):
    # type: (np.ndarray, np.ndarray, np.ndarray) -> np.ndarray
    """Per range totals of a contiguous CSR, as a prefix-sum difference."""
    out = np.zeros(offsets.shape[0], dtype=np.int64)
    if values.size == 0:
        return out
    prefix = np.zeros(values.size + 1, dtype=np.int64)
    np.cumsum(values, out=prefix[1:])
    return prefix[offsets + lengths] - prefix[offsets]


def voxel_label(node, lod_index, lod_error):
    # type: (int, int, float) -> str
    """The node's LOD index and the voxel size, formatted as plain ASCII.

    ``lod_index`` is the position in the container's stored span, so ``LOD 0`` is the
    **finest** level of that node and the largest error is the last one. The string
    format is unchanged from the coarse-first reader, only what the number counts.
    """
    return "node %d voxel LOD %d (%.4f)" % (node, lod_index, lod_error)


def mesh_label(node, num_tris):
    # type: (int, int) -> str
    return "node %d mesh (%d tris)" % (node, num_tris)
