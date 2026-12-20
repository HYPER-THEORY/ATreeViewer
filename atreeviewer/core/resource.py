"""``AtreeResource``: the loaded .atree file as a queryable object.

The resource owns the uncompressed payload buffer and exposes every array as a
numpy view over it, so loading costs one lz4 decompression and no per element
work. Geometry decoding is deferred to :meth:`AtreeResource.geometry`, which
caches one :class:`Geometry` per representation; a representation is shared by every leaf that
references it, so the cache is what keeps repeated selection cheap.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Union

import numpy as np

from . import decode as D
from .container import (
    ARRAY_NAMES,
    REPRESENTATION_TYPE_VOXEL,
    K_INVALID_INDEX,
    array_views,
    attribute_dtype,
    read_container,
    split_material_names,
)
from .errors import AtreeFormatError
from .model import (
    KIND_MESH,
    KIND_VOXEL,
    SPACE_LOCAL,
    Geometry,
    HierarchyIndex,
    HierarchyProjection,
    RepresentationId,
    coarsest_voxel,
    finest_voxel,
    identity_matrix,
    instance_matrix,
    is_invalid,
    positions_bounds,
    transform_positions,
)

ASSET_GLOB = "*.atree"

# The decode info array stores four UV pairs even when the asset uses fewer.
DECODE_UV_SETS = 4


def _optional_index(value):
    # type: (object) -> Optional[int]
    """The container's absent sentinel as ``None``, anything else as an int."""
    return None if is_invalid(value) else int(value)


def representation_dict(rep):
    # type: (Optional[RepresentationId]) -> Optional[Dict[str, object]]
    """Plain dict view of a :class:`RepresentationId`, ``None`` passed through.

    The UI inspector and the CLI both serialize representations; one helper keeps
    their key names identical, which is what makes a picked label round trip.
    """
    if rep is None:
        return None
    return {
        "node": int(rep.node),
        "representation_index": int(rep.representation_index),
        "kind": rep.kind,
        "label": rep.label,
        "lod_error": float(rep.lod_error),
        "is_voxel": bool(rep.is_voxel),
    }


def _check_decode_infos(representation_rows, decode_infos):
    # type: (np.ndarray, np.ndarray) -> None
    """Refuse a representation table whose decode info index has no row to point at.

    The index is a per representation foreign key into a separate array, so nothing in the
    header arithmetic can notice that it runs off the end: the array table adds up,
    the payload decompresses, and the first sign of trouble is an index error from
    deep inside a geometry decode. Checked once here, in the same vectorized form
    the rest of the index tables use, because the rows are the payload the UV scale
    and bias are read from.
    """
    rows = int(decode_infos.shape[0])
    if representation_rows.shape[0] == 0:
        return
    index = representation_rows["decode_info_index"].astype(np.int64)
    past = np.flatnonzero(index >= rows)
    if past.size:
        first = int(past[0])
        raise AtreeFormatError(
            "representation %d references decode info %d, past the decode info count %d"
            % (first, int(index[first]), rows)
        )


class AtreeResource(object):
    """A decoded .atree container plus the derived hierarchy indexes."""

    def __init__(self, header, payload, views, material_names, path=None):
        # type: (object, np.ndarray, Dict[str, np.ndarray], List[str], Optional[Union[str, Path]]) -> None
        self._header = header
        self._payload = payload
        self._views = views
        self._geometry_cache = {}  # type: Dict[int, Geometry]
        self._attr_dtype_cache = {}  # type: Dict[Tuple[int, bool], np.dtype]
        self._hierarchy_projection = None  # type: Optional[HierarchyProjection]

        self.path = str(path) if path is not None else None
        self.material_names = list(material_names)

        self.nodes = views["nodes"]
        self.representation_rows = views["representations"]
        self.instances = views["instances"]
        self.material_ranges = views["material_ranges"]
        self.decode_infos = views["decode_infos"]
        self.voxel_representation_indices = views["voxel_representation_indices"]
        self.mesh_positions = views["mesh_positions"]
        self.mesh_indices = views["mesh_indices"]
        # Format 5 holds one attribute stream for both representation types; a
        # representation reaches its own records through its ``attribute_offset`` and
        # ``attribute_stride``, which is the only place the split is recorded.
        self.attributes = views["attributes"]
        self.bricks = views["bricks"]
        self.material_name_blob = views["material_names"]
        _check_decode_infos(self.representation_rows, self.decode_infos)

        self.hierarchy = HierarchyIndex(
            self.nodes, self.representation_rows, self.instances, self.voxel_representation_indices
        )

    # ------------------------------------------------------------------
    # loading
    # ------------------------------------------------------------------
    @staticmethod
    def load(path):
        # type: (Union[str, Path]) -> AtreeResource
        """Read and parse a ``.atree`` file.

        Raises :class:`atreeviewer.core.errors.AtreeFormatError` for a bad
        magic, an unsupported container or format version, a header whose array
        table contradicts ``payload_size`` or declares a bit width the record
        layout cannot hold, a representation whose decode info row is missing, or a
        short payload.
        """
        header, payload = read_container(path)
        views = array_views(payload, header)
        names = split_material_names(views["material_names"], header.num_materials)
        if len(names) != header.num_materials:
            raise AtreeFormatError(
                "material table holds %d names, header says %d"
                % (len(names), header.num_materials)
            )
        return AtreeResource(header, payload, views, names, path)

    # ------------------------------------------------------------------
    # header scalars
    # ------------------------------------------------------------------
    @property
    def header(self):
        # type: () -> object
        return self._header

    @property
    def format_version(self):
        # type: () -> int
        return int(self._header.format_version)

    @property
    def container_version(self):
        # type: () -> int
        return int(self._header.container_version)

    @property
    def flags(self):
        # type: () -> int
        return int(self._header.flags)

    @property
    def compressed(self):
        # type: () -> bool
        return self._header.compressed

    @property
    def payload_size(self):
        # type: () -> int
        return int(self._header.payload_size)

    @property
    def voxel_materials_mask(self):
        # type: () -> int
        return int(self._header.voxel_materials_mask)

    @property
    def voxel_ndf(self):
        # type: () -> int
        """Whether the builder wrote a normal distribution into the voxel records.

        1 means a voxel's colour A lane carries that distribution's anisotropy,
        where a low value is the isotropic case and its stored axis really is the
        surface normal; 0 means the lane carries cell coverage, where the same low
        value only says the cell is partly empty and says nothing about the axis.
        Decoded voxel records repeat the value so a renderer can tell which of the
        two it is looking at.
        """
        return int(self._header.voxel_ndf)

    @property
    def num_tex_coords(self):
        # type: () -> int
        return int(self._header.num_tex_coords)

    @property
    def normal_bits(self):
        # type: () -> int
        return int(self._header.normal_bits)

    @property
    def uv_bits(self):
        # type: () -> int
        return int(self._header.uv_bits)

    @property
    def has_tangents(self):
        # type: () -> bool
        return bool(self._header.has_tangents)

    @property
    def has_vertex_colors(self):
        # type: () -> bool
        return bool(self._header.has_vertex_colors)

    @property
    def num_materials(self):
        # type: () -> int
        return len(self.material_names)

    @property
    def bounds_min(self):
        # type: () -> np.ndarray
        return self._header.mesh_bounds_min

    @property
    def bounds_max(self):
        # type: () -> np.ndarray
        return self._header.mesh_bounds_max

    @property
    def bounds(self):
        # type: () -> np.ndarray
        """(2, 3) float32 assembly space min and max, ready for camera fit."""
        return np.stack([self.bounds_min, self.bounds_max]).astype(np.float32)

    @property
    def lod_sphere(self):
        # type: () -> np.ndarray
        return self._header.mesh_sphere

    # ------------------------------------------------------------------
    # hierarchy
    # ------------------------------------------------------------------
    def node_count(self):
        # type: () -> int
        return int(self.nodes.shape[0])

    def representation_count(self):
        # type: () -> int
        return int(self.representation_rows.shape[0])

    def instance_count(self):
        # type: () -> int
        return int(self.instances.shape[0])

    def is_leaf(self, node):
        # type: (int) -> bool
        """True when the node names an instance instead of two children."""
        return bool(self.hierarchy.leaf_mask[self._check_node(node)])

    def node_children(self, node):
        # type: (int) -> List[int]
        node = self._check_node(node)
        children = []  # type: List[int]
        for field in ("child0", "child1"):
            value = int(self.nodes[field][node])
            if value != int(K_INVALID_INDEX):
                children.append(value)
        return children

    def node_instance(self, node):
        # type: (int) -> Optional[int]
        value = int(self.nodes["instance_index"][self._check_node(node)])
        return None if is_invalid(value) else value

    def node_mesh_representation(self, node):
        # type: (int) -> Optional[int]
        value = int(self.nodes["mesh_representation_index"][self._check_node(node)])
        return None if is_invalid(value) else value

    def node_voxel_representations(self, node):
        # type: (int) -> List[int]
        return self.hierarchy.node_voxel_representations(self._check_node(node))

    def node_transform(self, node):
        # type: (int) -> np.ndarray
        """Local to assembly matrix of a leaf's instance, identity for internal nodes."""
        instance = self.node_instance(self._check_node(node))
        if instance is None:
            return identity_matrix()
        return instance_matrix(self.instances["transform"][instance])

    def representations(self, node):
        # type: (int) -> List[RepresentationId]
        return self.hierarchy.representations(self._check_node(node))

    def _check_node(self, node):
        # type: (int) -> int
        index = int(node)
        if index < 0 or index >= self.node_count():
            raise AtreeFormatError(
                "node index %d out of range 0..%d" % (index, self.node_count() - 1)
            )
        return index

    def default_representation(self, node):
        # type: (int) -> Optional[RepresentationId]
        """The representation a viewer should show first for one node.

        The rule is fixed by the contract, so neither the UI nor the CLI may
        re-implement it: an internal node gets its coarsest voxel level, because
        a branch is only ever approximated by proxies; a leaf that owns a mesh
        gets the mesh, because the mesh is exact; any other node gets its finest
        voxel level. ``None`` only when the node carries no geometry at all.

        The shipped assets give every internal node exactly one voxel level, so a branch's
        coarsest answer is its only level there. No branch of this method
        depends on that: the rule is stated by value, so an internal node that carries a
        ladder gets the coarsest member of it, and the root is not
        special in either direction.

        The ends are named by ``lod_error`` through :func:`~atreeviewer.core.model.finest_voxel`
        and :func:`~atreeviewer.core.model.coarsest_voxel`, never by a list position.
        A node's voxel span is stored with strictly increasing ``lod_error``, fine to coarse,
        and :meth:`HierarchyIndex.representations` appends the mesh last, so the first
        entry is the coarsest answer only by accident and the last entry is the mesh;
        reading an end of the list is the failure the two helpers exist to make
        impossible, and it is why the batch twin
        :meth:`HierarchyProjection._build_representatives` scans the same values with the
        same tie-break instead of indexing either end.

        An answer is not a promise of cells. A voxel row is allowed to hold nothing, and
        the shipped assets carry 6 / 2 / 2 / 2 such rows, each of them the only level of an
        internal node -- the root's own proxy among them -- never a rung of a leaf's ladder.
        The root therefore answers with a :class:`RepresentationId` whose ``Geometry`` has
        zero positions, which is the file's statement about that node rather than a gap this
        method could fill by picking a different rung.
        """
        index = self._check_node(node)
        reps = self.hierarchy.representations(index)
        if not reps:
            return None
        if not bool(self.hierarchy.leaf_mask[index]):
            coarse = coarsest_voxel(reps)
            if coarse is not None:
                return coarse
            # An internal node that carries no voxel level has nothing to approximate
            # with, so it falls through to the mesh branch instead of inventing an end.
        for rep in reps:
            if rep.kind == KIND_MESH:
                return rep
        return finest_voxel(reps)

    def _check_representation(self, representation_index):
        # type: (int) -> int
        """Representation index as an int, refused when the table has no such row.

        Every representation taking accessor goes through this. A structured array happily
        accepts a negative index and reads the far end of the table, which hands a
        caller another representation's record instead of an error, so both directions are
        refused here rather than at each call site.
        """
        index = int(representation_index)
        if index < 0 or index >= self.representation_count():
            raise AtreeFormatError(
                "representation index %d out of range 0..%d" % (index, self.representation_count() - 1)
            )
        return index

    def representation_space(self, representation_index):
        # type: (int) -> str
        """``"local"`` or ``"assembly"``; see ``docs/FORMAT.md`` for the rule."""
        return self.hierarchy.space_name(self._check_representation(representation_index))

    def representation_nodes(self, representation_index):
        # type: (int) -> List[int]
        """Every node that references this representation, ascending node id.

        A mesh representation and a leaf's voxel representations are shared by every
        leaf that draws that source surface, so this list normally has one entry per
        instance of it. An internal node's own voxel proxy is referenced once. Empty
        when the tree never reaches the row, which is a file the reader still loads but
        reports through :meth:`representation_owner_node` as ``None``.

        This is the only ownership evidence the container leaves. ``PackedInstance`` is a
        transform and a scale, so "which source mesh is this?" is answered by the node
        records, and nothing else: neither the run structure of the representation table nor
        the array order separates one surface's levels from the neighbouring BVH proxies.
        Rows are shared outright, both kinds: asset C draws its 618 leaves from 3 mesh
        representations, asset A its 1181 from 7, and C's 2804 leaf voxel references land on
        14 rows, the widest of which stands for 286 leaves.
        """
        return self.hierarchy.representation_nodes(self._check_representation(representation_index))

    def representation_owner_node(self, representation_index):
        # type: (int) -> Optional[int]
        """``min(representation_nodes(representation))``, ``None`` when the row is unreferenced.

        Lowest, not first seen, so the answer is stable across loads and across a
        reordered payload. It matters most for a mesh row, which several leaves share and
        which therefore has no single owning node to name.
        """
        owner = int(self.hierarchy.representation_owner_node[self._check_representation(representation_index)])
        return None if owner < 0 else owner

    def representation_owner_instance(self, representation_index):
        # type: (int) -> Optional[int]
        """The instance row of :meth:`representation_owner_node`, ``None`` without one.

        The owner is a node in every case, so the answer is uniform: an internal node's voxel
        proxy has no instance and returns ``None``, which is the correct statement about an
        assembly space proxy rather than a gap, and a leaf's voxel row answers with that
        leaf's instance.
        """
        owner = int(self.hierarchy.representation_owner_instance[self._check_representation(representation_index)])
        return None if owner < 0 else owner

    def representation_type(self, representation_index):
        # type: (int) -> int
        """The stored kind of a row: ``REPRESENTATION_TYPE_MESH`` or ``..._VOXEL``.

        Format 5 puts the discriminator in a field of its own, so nothing here has to
        know which bit of what used to be a flag word meant a voxel.
        """
        return int(
            self.representation_rows["type"][self._check_representation(representation_index)]
        )

    def is_voxel_representation(self, representation_index):
        # type: (int) -> bool
        return (
            self.representation_type(representation_index) == REPRESENTATION_TYPE_VOXEL
        )

    def representation(self, index):
        # type: (int) -> np.void
        return self.representation_rows[self._check_representation(index)]

    def decode_info(self, representation_index):
        # type: (int) -> np.void
        index = self._check_representation(representation_index)
        row = int(self.representation_rows["decode_info_index"][index])
        rows = int(self.decode_infos.shape[0])
        if not 0 <= row < rows:
            # ``load`` refuses a representation table whose index runs past this array
            # (``_check_decode_infos``), so reaching here means a caller changed the table
            # after loading. This is not the absent marker: the 0xFFFFFFFF a spare field
            # carries is past the row count too and is refused by that check, which is why
            # this branch cannot be reached from a file and is kept as the table's own
            # invariant instead.
            raise AtreeFormatError(
                "representation %d asks for decode info %d, the container has %d of them"
                % (index, row, rows)
            )
        return self.decode_infos[row]

    def material_ids_of_representation(self, representation_index):
        # type: (int) -> np.ndarray
        """One uint32 material index per triangle, or per brick for voxels.

        Every id names a row of :attr:`material_names`: the range table is checked
        against the material count while it is expanded, so a caller may index the
        table with any value this returns.
        """
        representation_index = self._check_representation(representation_index)
        rec = self.representation_rows[representation_index]
        ranges = self._material_ranges_of(representation_index)
        element_count = (
            int(rec["num_bricks"]) if self.is_voxel_representation(representation_index) else int(rec["num_tris"])
        )
        return D.element_material_from_ranges(
            ranges, element_count, self.num_materials
        )

    def _material_ranges_of(self, representation_index):
        # type: (int) -> np.ndarray
        rec = self.representation_rows[self._check_representation(representation_index)]
        first = int(rec["first_material_range"])
        count = int(rec["num_material_ranges"])
        if first + count > self.material_ranges.shape[0]:
            # numpy would clip the slice and hand back a short list, which the
            # tiling check below then reports as a representation that does not cover its
            # elements; the range table is the thing that is actually wrong.
            raise AtreeFormatError(
                "representation %d material ranges [%d, %d) exceed the %d stored ranges"
                % (representation_index, first, first + count, self.material_ranges.shape[0])
            )
        return self.material_ranges[first : first + count]

    # ------------------------------------------------------------------
    # geometry
    # ------------------------------------------------------------------
    def geometry(self, representation_index):
        # type: (int) -> Geometry
        """Decode one representation, caching the result so repeats return one object."""
        representation_index = self._check_representation(representation_index)
        cached = self._geometry_cache.get(representation_index)
        if cached is not None:
            return cached
        geo = self._decode_voxel_representation(representation_index) if self.is_voxel_representation(representation_index) else self._decode_mesh_representation(representation_index)
        self._geometry_cache[representation_index] = geo
        return geo

    def _representation_attribute_dtype(self, stride, has_tangents):
        # type: (int, bool) -> np.dtype
        """One record layout for the whole stream, at the width a record claims.

        ``has_colors`` is not part of the key and is passed on as ``True`` because format 5
        writes the color field for every record of either type
        (``Encode/AssemblyTreeEncode.cpp:709`` and ``:738``): the header flag says where the
        bytes came from, not whether they are there, so spelling the layout out beats
        inferring it from a flag that does not control it.
        """
        key = (int(stride), bool(has_tangents))
        dtype = self._attr_dtype_cache.get(key)
        if dtype is None:
            dtype = attribute_dtype(
                stride, has_tangents, True, self.num_tex_coords, self.uv_bits
            )
            self._attr_dtype_cache[key] = dtype
        return dtype

    def _attribute_records(self, stride, count, offset):
        # type: (int, int, int) -> np.ndarray
        """``count`` records of one representation, from the single shared stream."""
        if stride <= 0:
            raise AtreeFormatError("attribute stride %d is not a record width" % int(stride))
        dtype = self._representation_attribute_dtype(stride, self.has_tangents)
        if count == 0:
            return np.zeros(0, dtype=dtype)
        if offset < 0 or offset + count * stride > self.attributes.nbytes:
            raise AtreeFormatError(
                "attribute range [%d, %d) is outside the %d byte stream"
                % (offset, offset + count * stride, self.attributes.nbytes)
            )
        if offset % stride:
            raise AtreeFormatError(
                "attributes start at byte %d, mid record of a %d byte stride"
                % (offset, stride)
            )
        return np.frombuffer(self.attributes, dtype=dtype, count=count, offset=offset)

    def _decode_mesh_representation(self, representation_index):
        # type: (int) -> Geometry
        rec = self.representation_rows[representation_index]
        num_verts = int(rec["num_verts"])
        num_tris = int(rec["num_tris"])
        pos_off = int(rec["position_offset"])
        idx_off = int(rec["index_offset"])
        stride = int(rec["attribute_stride"])
        want = self._header.attribute_stride
        if stride != want:
            raise AtreeFormatError(
                "representation %d declares an attribute stride of %d, the header "
                "flags make it %d" % (representation_index, stride, want)
            )
        if pos_off + num_verts > self.mesh_positions.shape[0]:
            raise AtreeFormatError(
                "representation %d positions [%d, %d) exceed the mesh position array"
                % (representation_index, pos_off, pos_off + num_verts)
            )
        if idx_off + num_tris * 3 > self.mesh_indices.size:
            raise AtreeFormatError(
                "representation %d indices [%d, %d) exceed the mesh index array"
                % (representation_index, idx_off, idx_off + num_tris * 3)
            )
        positions = np.array(
            self.mesh_positions[pos_off : pos_off + num_verts], dtype=np.float32
        )
        indices = np.array(
            self.mesh_indices[idx_off : idx_off + num_tris * 3], dtype=np.uint32
        )
        info = self.decode_info(representation_index)
        normals, tangents, colors, uv_sets = D.decode_attributes(
            self._attribute_records(
                stride, num_verts, int(rec["attribute_offset"])
            ),
            info["uv_scale"],
            info["uv_bias"],
            self.num_tex_coords,
            self.has_tangents,
            self.has_vertex_colors,
            self.normal_bits,
        )
        return Geometry(
            representation_index=representation_index,
            kind=KIND_MESH,
            space=self.representation_space(representation_index),
            lod_error=float(rec["lod_error"]),
            positions=positions,
            indices=indices,
            normals=normals,
            tangents=tangents,
            colors=colors,
            uv_sets=uv_sets,
            element_material=D.element_material_from_ranges(
                self._material_ranges_of(representation_index), num_tris, self.num_materials
            ),
            voxel_size=0.0,
            bounds=positions_bounds(positions),
        )

    def _decode_voxel_representation(self, representation_index):
        # type: (int) -> Geometry
        rec = self.representation_rows[representation_index]
        num_bricks = int(rec["num_bricks"])
        num_voxels = int(rec["num_voxels"])
        brick_off = int(rec["brick_offset"])
        if brick_off + num_bricks > self.bricks.shape[0]:
            raise AtreeFormatError(
                "representation %d bricks [%d, %d) exceed the brick array"
                % (representation_index, brick_off, brick_off + num_bricks)
            )
        bricks = self.bricks[brick_off : brick_off + num_bricks]
        mask0 = bricks["voxel_mask"][:, 0]
        mask1 = bricks["voxel_mask"][:, 1]
        origin, block_max, offsets, brick_index, counts, _mask = D.brick_fields(
            mask0, mask1, bricks["position_and_max"][:, 0], bricks["position_and_max"][:, 1]
        )
        if int(counts.sum()) != num_voxels:
            raise AtreeFormatError(
                "representation %d brick masks hold %d voxels, its header says %d"
                % (representation_index, int(counts.sum()), num_voxels)
            )
        # A brick whose mask holds nothing has no cell to place. The renderer expands one
        # box per occupied cell and averages the brick's attributes over them, so an empty
        # row of ``brick_counts`` reaches it as a brick box that describes nothing
        # (render/voxel.py checks the same shape again because it may be handed a
        # ``Geometry`` from anywhere). The builder never writes one: it opens a brick only
        # after it has found a voxel to put in it (``Representation.cpp:601``). A row that
        # holds no bricks at all is a different thing and is legal -- the coarsest rung of
        # an internal node can voxelize to nothing -- and decodes to an empty ``Geometry``.
        empty = np.flatnonzero(counts == 0)
        if empty.size:
            at = int(empty[0])
            raise AtreeFormatError(
                "representation %d brick %d holds no voxel" % (representation_index, at)
            )
        stride = int(rec["attribute_stride"])
        want = self._header.attribute_stride
        if stride != want:
            # The record layout comes from the header flags, so a representation that
            # claims a different stride describes a record this file cannot hold:
            # reading it at the claimed width lands every field on the wrong bytes.
            raise AtreeFormatError(
                "representation %d declares an attribute stride of %d, the header "
                "flags make it %d" % (representation_index, stride, want)
            )
        attr_off = int(rec["attribute_offset"])
        if attr_off % stride:
            raise AtreeFormatError(
                "representation %d attributes start at byte %d, mid record of a %d byte "
                "stride" % (representation_index, attr_off, stride)
            )
        # The two ordering rules of ``docs/FORMAT.md`` section 4, stated before the landing check
        # below and worded as the CLI oracle words them so both readers refuse one corrupt brick
        # table with one sentence. The builder fills ``vertex_offset`` with the voxel count already
        # emitted for that representation (``Representation.cpp:582``), which is what makes the
        # first brick start at 0 and every later brick advance by exactly its predecessor's
        # occupancy -- measured on all four shipped assets over 180974 / 169142 / 37004 / 21401
        # bricks without exception. A file that breaks either rule has a brick table and an
        # attribute range that do not describe each other, and naming the invariant the builder
        # guarantees says which of the two stopped being true; the row arithmetic below can only
        # report where a voxel ended up.
        vertex_offsets = bricks["vertex_offset"]
        if num_bricks:
            first = int(vertex_offsets[0])
            if first != 0:
                raise AtreeFormatError(
                    "representation %d starts its bricks at voxel %d, a vertex offset counts from "
                    "the representation's own first voxel" % (representation_index, first)
                )
            if num_bricks > 1:
                gaps = np.diff(vertex_offsets.astype(np.int64))
                misplaced_gap = np.flatnonzero(gaps != counts[:-1].astype(np.int64))
                if misplaced_gap.size:
                    at = int(misplaced_gap[0])
                    raise AtreeFormatError(
                        "representation %d brick %d starts %d voxels after brick %d, which holds %d"
                        % (
                            representation_index,
                            at + 1,
                            int(gaps[at]),
                            at,
                            int(counts[at]),
                        )
                    )
        base = attr_off // stride
        # Format 5 states ``vertexOffset`` against the representation, not against the
        # stream: "the index, relative to the representation's first voxel in attributes,
        # of the brick's first voxel" (``AssemblyTreeResources.h:129-131``), and the builder
        # fills it with the voxel count already emitted for that representation
        # (``Representation.cpp:582``). The row a voxel's record occupies is therefore the
        # base this representation's own ``attribute_offset`` names, plus its brick's
        # relative offset, plus its rank in the mask -- and because mesh vertices are appended
        # to the same stream ahead of them (``Encode/AssemblyTreeEncode.cpp:696`` for a mesh
        # row, ``:725`` for a voxel one), an offset read as a stream wide index would land
        # every attribute of a leaf's fine levels on some mesh vertex's bytes.
        rows = D.voxel_attribute_rows(bricks["vertex_offset"], counts, base)
        # The rows must also be consecutive, since that is what lets the records be read as
        # one slice below. An exactly increasing gap is not enough: a jump of three extra
        # voxels shifts every later record away from the voxel it describes while still
        # decoding, and a repeated one silently borrows a neighbour's attributes.
        misplaced = np.flatnonzero(rows != base + np.arange(num_voxels))
        if misplaced.size:
            at = int(misplaced[0])
            brick = int(brick_index[at])
            rank = at - int(counts[:brick].sum())
            raise AtreeFormatError(
                "representation %d voxel %d of its mask order lands on row %d instead of "
                "the reserved row %d (brick %d offset %d plus rank %d)"
                % (
                    representation_index,
                    at,
                    int(rows[at]),
                    int(base) + at,
                    brick,
                    int(bricks["vertex_offset"][brick]),
                    rank,
                )
            )
        lod_error = float(rec["lod_error"])
        # ``lod_error`` is the voxel edge: it scales both the centers below and the box
        # side the renderer expands from them, and it is the only pitch the container
        # stores, so the ``voxel_size`` this representation's ``Geometry`` carries is a copy of
        # this number rather than a measurement of its own. A zero or
        # negative value collapses the whole representation onto one point, and a representation that
        # no longer occupies the volume its bricks describe is a decode error rather
        # than an empty look.
        if not lod_error > 0.0:
            raise AtreeFormatError(
                "voxel representation %d has lod_error %g, which is not a positive voxel edge"
                % (representation_index, lod_error)
            )
        positions = np.empty((offsets.shape[0], 3), dtype=np.float32)
        positions[:] = (
            origin[brick_index].astype(np.float32) + offsets.astype(np.float32) + 0.5
        ) * np.float32(lod_error)

        info = self.decode_info(representation_index)
        # A voxel representation's color is real data even in an asset whose
        # ``has_vertex_colors`` is off: the builder forces the format on the voxel
        # representation (``Representation.cpp:151``, ``AssemblyTree.cpp:340``) and derives
        # the header flag from the mesh surfaces alone, so the lane carries ray-baked
        # shading and the NDF anisotropy rather than the white a mesh record holds.
        normals, tangents, colors, uv_sets = D.decode_attributes(
            self._attribute_records(stride, num_voxels, attr_off),
            info["uv_scale"],
            info["uv_bias"],
            self.num_tex_coords,
            self.has_tangents,
            True,
            self.normal_bits,
        )
        return Geometry(
            representation_index=representation_index,
            kind=KIND_VOXEL,
            space=self.representation_space(representation_index),
            lod_error=lod_error,
            positions=positions,
            indices=np.zeros(0, dtype=np.uint32),
            normals=normals,
            tangents=tangents,
            colors=colors,
            uv_sets=uv_sets,
            element_material=D.element_material_from_ranges(
                self._material_ranges_of(representation_index), num_bricks, self.num_materials
            ),
            voxel_size=lod_error,
            bounds=positions_bounds(positions),
            brick_counts=np.ascontiguousarray(counts, dtype=np.int32),
            voxel_brick_index=np.ascontiguousarray(brick_index, dtype=np.int64),
            brick_origin=np.ascontiguousarray(origin, dtype=np.int32),
            brick_extent=np.ascontiguousarray(block_max, dtype=np.int32),
            voxel_ndf=1 if self.voxel_ndf else 0,
        )

    def clear_geometry_cache(self):
        # type: () -> None
        self._geometry_cache.clear()

    def hierarchy_projection(self):
        # type: () -> HierarchyProjection
        """The node tree as row indexed arrays, built once and cached.

        This is the batch twin of :meth:`node_summary`, :meth:`node_children`,
        :meth:`is_leaf` and :meth:`default_representation`: one call returns the
        parent link, the children CSR, the depth, the DFS row order, the
        representative representation and the representation, triangle, voxel and element
        counts of every node, all as numpy arrays in display row order. A view that
        paints one row per node should read this instead of calling the per node
        accessors, which cost a dict and a representation list each: the 2361 rows of
        tier A are about 90 ms swept one node at a time and about 1 ms built here.

        The projection depends only on ``nodes``, ``representations`` and
        ``voxel_representation_indices``, none of which a viewer mutates, so it is computed
        on first use and reused for the life of the resource. Visibility, selection,
        the chosen representation and the LOD state are *not* part of it: keep those
        in the caller and use :meth:`HierarchyProjection.subtree_rollup` or the
        ``representation_*`` arrays to combine them with the static structure. Call this
        after :meth:`invalidate_hierarchy_projection` only if the node table itself
        was replaced.
        """
        projection = self._hierarchy_projection
        if projection is None:
            projection = HierarchyProjection(
                self.nodes, self.representation_rows, self.voxel_representation_indices
            )
            self._hierarchy_projection = projection
        return projection

    def invalidate_hierarchy_projection(self):
        # type: () -> None
        """Drop the cached projection, for a caller that changed the node table.

        Separate from :meth:`clear_geometry_cache` on purpose: a geometry cache miss
        costs a decode, a projection miss costs a full rebuild of every row, so the
        two must not be tied together.
        """
        self._hierarchy_projection = None

    def transformed_positions(self, node, representation_index):
        # type: (int, int) -> np.ndarray
        """Assembly space positions of one representation of one node.

        local space representations are pushed through the node's instance transform;
        assembly space proxies are returned as they are, because applying an
        instance matrix to them would double transform the scene. The array may
        alias the cached geometry, so treat it as read only.
        """
        geo = self.geometry(representation_index)
        if geo.space == SPACE_LOCAL:
            return transform_positions(geo.positions, self.node_transform(node))
        return geo.positions

    def assembly_bounds(self, node, representation_index):
        # type: (int, int) -> np.ndarray
        """(2, 3) float32 bounds of a representation in assembly space."""
        return positions_bounds(self.transformed_positions(node, representation_index))

    # ------------------------------------------------------------------
    # reporting
    # ------------------------------------------------------------------
    def summary(self):
        # type: () -> Dict[str, object]
        """JSON friendly description of the file, used by the CLI ``info``.

        No key answers "which builder wrote this": format 5's 168 byte header carries no
        build string, and the slot a reader once put a version stamp in holds ``num_rays``.
        Nor does one say which source surface a representation came from, because
        ``PackedInstance`` is a transform and a scale and nothing else; a caller that wants
        "how many distinct surfaces does this asset instance" reads ``mesh_representations``,
        which the type split already computes, and a caller that wants which nodes reach one
        row reads :meth:`representation_nodes`.

        ``counts`` and ``arrays`` are keyed and ordered by ``ARRAY_NAMES``, so they name the
        one merged attribute stream rather than a mesh and a voxel stream.
        """
        voxels = (
            int(self.representation_rows["num_voxels"].astype(np.int64).sum())
            if self.representation_count()
            else 0
        )
        voxel_mask = self.representation_rows["type"] == REPRESENTATION_TYPE_VOXEL
        tris = int(self.representation_rows["num_tris"].astype(np.int64).sum())
        leaf = int(np.count_nonzero(self.hierarchy.leaf_mask))
        return {
            "path": self.path,
            "container_version": self.container_version,
            "format_version": self.format_version,
            "flags": self.flags,
            "compressed": self.compressed,
            "payload_size": self.payload_size,
            "voxel_materials_mask": self.voxel_materials_mask,
            "normal_bits": self.normal_bits,
            "uv_bits": self.uv_bits,
            "num_tex_coords": self.num_tex_coords,
            "has_tangents": self.has_tangents,
            "has_vertex_colors": self.has_vertex_colors,
            "bounds_min": [float(v) for v in self.bounds_min],
            "bounds_max": [float(v) for v in self.bounds_max],
            "lod_sphere": [float(v) for v in self.lod_sphere],
            "materials": list(self.material_names),
            "counts": {name: int(c) for name, c in zip(ARRAY_NAMES, self._header.counts)},
            "arrays": [span.to_dict() for span in self._header.spans],
            "nodes": self.node_count(),
            "leaf_nodes": leaf,
            "internal_nodes": self.node_count() - leaf,
            "instances": self.instance_count(),
            "representations": self.representation_count(),
            "voxel_representations": int(np.count_nonzero(voxel_mask)),
            "mesh_representations": self.representation_count() - int(np.count_nonzero(voxel_mask)),
            "triangles": tris,
            "voxels": voxels,
            "bricks": int(self.bricks.shape[0]),
        }

    def node_summary(self, node):
        # type: (int) -> Dict[str, object]
        """JSON safe description of one node, shared by the UI inspector and CLI.

        The key names are viewer contract and never change. ``representations``
        is the number of drawable representations of the node (their pickable
        labels, in the order the container stores the node's voxel span -- LOD 0
        is the finest level -- with the mesh last, under
        ``representation_labels``), and ``default_representation`` is the plain
        dict form of :meth:`default_representation`, ``None`` for a node without
        geometry. ``child0``, ``child1``, ``instance`` and ``mesh_representation`` are
        ``None`` when the container marks them absent. No key names a source surface,
        because ``PackedInstance`` carries no such column; the node-derived answer to
        "which node reaches this representation" is
        :meth:`representation_owner_node`.

        ``lod_error`` and ``parent_lod_error`` stay two keys with two meanings: the first
        is the error of this node's **coarsest** representation, the second is the
        **finest** error of its parent's representations (``1e10`` at the root). On the
        shipped assets a child's ``parent_lod_error`` equals its parent's ``lod_error`` on
        every one of the 2366 / 1578 / 1239 / 295 parent links, bit for bit, because every
        internal node carries exactly one voxel level there, so the finest and the coarsest
        of that ladder are the same row. That is a property of this build of the baker, not a
        definition: neither key is derived from the other and neither is an alias for it.
        """
        index = self._check_node(node)
        rec = self.nodes[index]
        voxels = self.hierarchy.node_voxel_representations(index)
        reps = self.hierarchy.representations(index)
        default = self.default_representation(index)
        return {
            "node": index,
            "leaf": bool(self.hierarchy.leaf_mask[index]),
            "child0": _optional_index(rec["child0"]),
            "child1": _optional_index(rec["child1"]),
            "instance": self.node_instance(index),
            "mesh_representation": self.node_mesh_representation(index),
            "voxel_representations": voxels,
            "voxel_levels": len(voxels),
            "mip_level": int(rec["mip_level"]),
            "lod_error": float(rec["lod_error"]),
            "parent_lod_error": float(rec["parent_lod_error"]),
            "bounds": [
                [float(v) for v in rec["bounds_min"]],
                [float(v) for v in rec["bounds_max"]],
            ],
            "lod_sphere": [float(v) for v in rec["lod_sphere"]],
            "representations": len(reps),
            "representation_labels": [rep.label for rep in reps],
            "default_representation": representation_dict(default),
            "space": None if default is None else self.representation_space(default.representation_index),
        }

    def representation_summary(self, rep):
        # type: (Union[RepresentationId, int]) -> Dict[str, object]
        """JSON safe description of one representation, without decoding any geometry.

        Accepts a :class:`RepresentationId` or a bare representation index, so the
        inspector can describe the picked representation and the CLI can describe
        a representation it only knows by number. Everything comes from the representation
        record, its material ranges and the header flags, which keeps the call
        cheap enough to run on hover. ``kind`` is the record's own ``type`` field and
        ``attribute_stride`` is the single width every representation shares, so the two
        answer for a mesh row and a voxel row in the same terms.

        ``has_colors`` is the flag the decoded :class:`Geometry` obeys: the color field is in
        every record of either type, but a mesh whose asset left ``has_vertex_colors`` off
        holds the white the builder substituted, and reporting that as a vertex color would
        tint the surface with nothing. A voxel's color is always real, because its alpha lane
        carries the NDF anisotropy or the coverage.

        ``elements`` is the element count of :attr:`Geometry.element_material`
        under the contract 3 rule for that array: one entry per triangle for a
        mesh representation (so it equals ``triangles`` there) and one entry per 4x4x4
        brick for a voxel representation (so it equals ``bricks``, not ``voxels``). The
        renderer expands it to a per voxel column before drawing; this summary
        reports the stored granularity because that is what a reader of the
        container can verify without decoding. ``material_runs`` is the number of
        ``material_ranges`` entries of the representation and can exceed ``len(materials)``
        when one material is assigned in several runs; ``materials`` stays the
        deduplicated id list the material editor needs.

        ``owner_node`` and ``owner_instance`` are read from the node table, through
        :meth:`representation_owner_node` and :meth:`representation_owner_instance`, so
        they answer for a voxel row exactly as they answer for a mesh row: the lowest
        numbered node that references it, and that node's instance when it has one. An
        internal node's proxy therefore reports its own node id and no instance, and a
        row the tree never reaches reports ``None`` for both.
        """
        if isinstance(rep, RepresentationId):
            representation_index = int(rep.representation_index)
            node = int(rep.node)
            label = rep.label
        else:
            representation_index = int(rep)
            node = -1
            label = None
        representation_index = self._check_representation(representation_index)
        rec = self.representation_rows[representation_index]
        voxel = int(rec["type"]) == REPRESENTATION_TYPE_VOXEL
        ranges = self._material_ranges_of(representation_index)
        materials = sorted(set(int(row["material_index"]) for row in ranges))
        owner = int(self.hierarchy.representation_owner_node[representation_index])
        instance = int(self.hierarchy.representation_owner_instance[representation_index])
        info = self.decode_info(representation_index)
        uv_sets = max(0, min(int(DECODE_UV_SETS), self.num_tex_coords))
        triangles = int(rec["num_tris"])
        bricks = int(rec["num_bricks"])
        return {
            "representation_index": representation_index,
            "node": node if node >= 0 else None,
            "label": label,
            "kind": KIND_VOXEL if voxel else KIND_MESH,
            "space": self.representation_space(representation_index),
            "lod_error": float(rec["lod_error"]),
            "vertices": int(rec["num_verts"]),
            "triangles": triangles,
            "indices": triangles * 3,
            "voxels": int(rec["num_voxels"]),
            "bricks": bricks,
            "elements": bricks if voxel else triangles,
            "attribute_stride": int(rec["attribute_stride"]),
            "owner_node": owner if owner >= 0 else None,
            "owner_instance": instance if instance >= 0 else None,
            "materials": materials,
            "material_runs": len(ranges),
            "material_names": [
                self.material_names[i] for i in materials if 0 <= i < len(self.material_names)
            ],
            "has_tangents": self.has_tangents,
            "has_vertex_colors": self.has_vertex_colors,
            "has_colors": bool(self.has_vertex_colors) or voxel,
            "num_tex_coords": self.num_tex_coords,
            "uv_scale": [[float(v) for v in info["uv_scale"][i]] for i in range(uv_sets)],
            "uv_bias": [[float(v) for v in info["uv_bias"][i]] for i in range(uv_sets)],
        }

    def to_json(self, indent=None):
        # type: (Optional[int]) -> str
        return json.dumps(self.summary(), indent=indent, sort_keys=True)

    def __repr__(self):
        # type: () -> str
        return "AtreeResource(%s nodes=%d representations=%d instances=%d)" % (
            Path(self.path).name if self.path else "memory",
            self.node_count(),
            self.representation_count(),
            self.instance_count(),
        )


def load(path):
    # type: (Union[str, Path]) -> AtreeResource
    """Module level shortcut for :meth:`AtreeResource.load`."""
    return AtreeResource.load(path)


def find_assets(directory=None):
    # type: (Optional[Union[str, Path]]) -> List[Path]
    """Sorted ``.atree`` files in an asset directory (defaults to ``assets_dir``)."""
    if directory is None:
        from .._deps import assets_dir

        directory = assets_dir()
    return sorted(Path(directory).glob(ASSET_GLOB))
