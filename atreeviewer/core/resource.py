"""``AtreeResource``: the loaded .atree file as a queryable object.

The resource owns the uncompressed payload buffer and exposes every array as a
numpy view over it, so loading costs one lz4 decompression and no per element
work. Geometry decoding is deferred to :meth:`AtreeResource.geometry`, which
caches one :class:`Geometry` per cluster; clusters are shared between sibling
nodes of the same part, so the cache is what keeps repeated selection cheap.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Union

import numpy as np

from . import decode as D
from .container import (
    ARRAY_NAMES,
    CLUSTER_FLAG_VOXEL,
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
    SPACE_PART,
    Geometry,
    HierarchyIndex,
    RepresentationId,
    identity_matrix,
    instance_matrix,
    positions_bounds,
    transform_positions,
)

ASSET_GLOB = "*.atree"


class AtreeResource(object):
    """A decoded .atree container plus the derived hierarchy indexes."""

    def __init__(self, header, payload, views, material_names, path=None):
        # type: (object, np.ndarray, Dict[str, np.ndarray], List[str], Optional[Union[str, Path]]) -> None
        self._header = header
        self._payload = payload
        self._views = views
        self._geometry_cache = {}  # type: Dict[int, Geometry]
        self._attr_dtype_cache = {}  # type: Dict[Tuple[int, bool, bool], np.dtype]

        self.path = str(path) if path is not None else None
        self.material_names = list(material_names)

        self.nodes = views["nodes"]
        self.clusters = views["clusters"]
        self.instances = views["instances"]
        self.material_ranges = views["material_ranges"]
        self.decode_infos = views["decode_infos"]
        self.voxel_cluster_indices = views["voxel_cluster_indices"]
        self.mesh_positions = views["mesh_positions"]
        self.mesh_indices = views["mesh_indices"]
        self.mesh_attributes = views["mesh_attributes"]
        self.bricks = views["bricks"]
        self.voxel_attributes = views["voxel_attributes"]
        self.material_name_blob = views["material_names"]

        self.hierarchy = HierarchyIndex(
            self.nodes, self.clusters, self.instances, self.voxel_cluster_indices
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
        table contradicts ``payload_size``, or a short payload.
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
    def builder_version(self):
        # type: () -> str
        return self._header.builder_version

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

    def cluster_count(self):
        # type: () -> int
        return int(self.clusters.shape[0])

    def instance_count(self):
        # type: () -> int
        return int(self.instances.shape[0])

    def is_leaf(self, node):
        # type: (int) -> bool
        """True when the node names an instance instead of two children."""
        node = int(node)
        if node < 0 or node >= self.node_count():
            raise AtreeFormatError("node index %d out of range" % node)
        return bool(self.hierarchy.leaf_mask[node])

    def node_children(self, node):
        # type: (int) -> List[int]
        node = int(node)
        children = []  # type: List[int]
        for field in ("child0", "child1"):
            value = int(self.nodes[field][node])
            if value != int(K_INVALID_INDEX):
                children.append(value)
        return children

    def node_instance(self, node):
        # type: (int) -> Optional[int]
        value = int(self.nodes["instance_index"][int(node)])
        return None if value == int(K_INVALID_INDEX) else value

    def node_mesh_cluster(self, node):
        # type: (int) -> Optional[int]
        value = int(self.nodes["mesh_cluster_index"][int(node)])
        return None if value == int(K_INVALID_INDEX) else value

    def node_voxel_clusters(self, node):
        # type: (int) -> List[int]
        return self.hierarchy.node_voxel_clusters(node)

    def node_transform(self, node):
        # type: (int) -> np.ndarray
        """Part to assembly matrix of a leaf's instance, identity for internal nodes."""
        node = int(node)
        instance = self.node_instance(node)
        if instance is None:
            return identity_matrix()
        return instance_matrix(self.instances["transform"][instance])

    def representations(self, node):
        # type: (int) -> List[RepresentationId]
        return self.hierarchy.representations(node)

    def cluster_space(self, cluster):
        # type: (int) -> str
        """``"part"`` or ``"assembly"``; see ``docs/FORMAT.md`` for the rule."""
        return self.hierarchy.space_name(cluster)

    def instance_of_cluster(self, cluster):
        # type: (int) -> Optional[int]
        owner = int(self.hierarchy.mesh_owner_instance[int(cluster)])
        return None if owner < 0 else owner

    def part_of_mesh_cluster(self, cluster):
        # type: (int) -> Optional[int]
        part = int(self.hierarchy.mesh_owner_part[int(cluster)])
        return None if part < 0 else part

    def is_voxel_cluster(self, cluster):
        # type: (int) -> bool
        return bool(self.hierarchy.cluster_is_voxel[int(cluster)])

    def cluster(self, index):
        # type: (int) -> np.void
        return self.clusters[int(index)]

    def decode_info(self, cluster):
        # type: (int) -> np.void
        return self.decode_infos[int(self.clusters["decode_info_index"][int(cluster)])]

    def material_ids_of_cluster(self, cluster):
        # type: (int) -> np.ndarray
        """One uint32 material index per triangle, or per brick for voxels."""
        cluster = int(cluster)
        rec = self.clusters[cluster]
        ranges = self._material_ranges_of(cluster)
        element_count = (
            int(rec["num_bricks"]) if self.is_voxel_cluster(cluster) else int(rec["num_tris"])
        )
        return D.element_material_from_ranges(ranges, element_count)

    def _material_ranges_of(self, cluster):
        # type: (int) -> np.ndarray
        rec = self.clusters[int(cluster)]
        first = int(rec["first_material_range"])
        count = int(rec["num_material_ranges"])
        return self.material_ranges[first : first + count]

    # ------------------------------------------------------------------
    # geometry
    # ------------------------------------------------------------------
    def geometry(self, cluster):
        # type: (int) -> Geometry
        """Decode one cluster, caching the result so repeats return one object."""
        cluster = int(cluster)
        cached = self._geometry_cache.get(cluster)
        if cached is not None:
            return cached
        if cluster < 0 or cluster >= self.cluster_count():
            raise AtreeFormatError("cluster index %d out of range" % cluster)
        geo = self._decode_voxel_cluster(cluster) if self.is_voxel_cluster(cluster) else self._decode_mesh_cluster(cluster)
        self._geometry_cache[cluster] = geo
        return geo

    def _cluster_attribute_dtype(self, stride, has_tangents, has_colors):
        # type: (int, bool, bool) -> np.dtype
        key = (int(stride), bool(has_tangents), bool(has_colors))
        dtype = self._attr_dtype_cache.get(key)
        if dtype is None:
            dtype = attribute_dtype(
                stride, has_tangents, has_colors, self.num_tex_coords, self.uv_bits
            )
            self._attr_dtype_cache[key] = dtype
        return dtype

    def _attribute_records(self, stream, stride, count, offset, has_colors):
        # type: (np.ndarray, int, int, int, bool) -> np.ndarray
        dtype = self._cluster_attribute_dtype(stride, self.has_tangents, has_colors)
        if count == 0:
            return np.zeros(0, dtype=dtype)
        if offset < 0 or offset + count * stride > stream.nbytes:
            raise AtreeFormatError(
                "attribute range [%d, %d) is outside the %d byte stream"
                % (offset, offset + count * stride, stream.nbytes)
            )
        return np.frombuffer(stream, dtype=dtype, count=count, offset=offset)

    def _decode_mesh_cluster(self, cluster):
        # type: (int) -> Geometry
        rec = self.clusters[cluster]
        num_verts = int(rec["num_verts"])
        num_tris = int(rec["num_tris"])
        pos_off = int(rec["position_offset"])
        idx_off = int(rec["index_offset"])
        if pos_off + num_verts > self.mesh_positions.shape[0]:
            raise AtreeFormatError(
                "cluster %d positions [%d, %d) exceed the mesh position array"
                % (cluster, pos_off, pos_off + num_verts)
            )
        if idx_off + num_tris * 3 > self.mesh_indices.size:
            raise AtreeFormatError(
                "cluster %d indices [%d, %d) exceed the mesh index array"
                % (cluster, idx_off, idx_off + num_tris * 3)
            )
        positions = np.array(
            self.mesh_positions[pos_off : pos_off + num_verts], dtype=np.float32
        )
        indices = np.array(
            self.mesh_indices[idx_off : idx_off + num_tris * 3], dtype=np.uint32
        )
        info = self.decode_info(cluster)
        normals, tangents, colors, uv_sets = D.decode_attributes(
            self._attribute_records(
                self.mesh_attributes,
                int(rec["attribute_stride"]),
                num_verts,
                int(rec["attribute_offset"]),
                self.has_vertex_colors,
            ),
            info["uv_scale"],
            info["uv_bias"],
            self.num_tex_coords,
            self.has_tangents,
            self.has_vertex_colors,
            self.normal_bits,
        )
        return Geometry(
            cluster=cluster,
            kind=KIND_MESH,
            space=self.cluster_space(cluster),
            lod_error=float(rec["lod_error"]),
            positions=positions,
            indices=indices,
            normals=normals,
            tangents=tangents,
            colors=colors,
            uv_sets=uv_sets,
            element_material=D.element_material_from_ranges(
                self._material_ranges_of(cluster), num_tris
            ),
            voxel_size=0.0,
            bounds=positions_bounds(positions),
        )

    def _decode_voxel_cluster(self, cluster):
        # type: (int) -> Geometry
        rec = self.clusters[cluster]
        num_bricks = int(rec["num_bricks"])
        num_voxels = int(rec["num_voxels"])
        brick_off = int(rec["brick_offset"])
        if brick_off + num_bricks > self.bricks.shape[0]:
            raise AtreeFormatError(
                "cluster %d bricks [%d, %d) exceed the brick array"
                % (cluster, brick_off, brick_off + num_bricks)
            )
        bricks = self.bricks[brick_off : brick_off + num_bricks]
        mask0 = bricks["voxel_mask"][:, 0]
        mask1 = bricks["voxel_mask"][:, 1]
        origin, block_max, offsets, brick_index, counts, _mask = D.brick_fields(
            mask0, mask1, bricks["position_and_max"][:, 0], bricks["position_and_max"][:, 1]
        )
        if int(counts.sum()) != num_voxels:
            raise AtreeFormatError(
                "cluster %d brick masks hold %d voxels, its header says %d"
                % (cluster, int(counts.sum()), num_voxels)
            )
        stride = int(rec["voxel_attribute_stride"])
        if stride <= 0:
            raise AtreeFormatError("cluster %d has a zero voxel attribute stride" % cluster)
        base = int(rec["voxel_attribute_offset"]) // stride
        first = int(bricks["vertex_offset"][0]) if num_bricks else 0
        if first != base:
            raise AtreeFormatError(
                "cluster %d starts at voxel %d but its attribute stream starts at %d"
                % (cluster, first, base)
            )
        local = bricks["vertex_offset"].astype(np.int64) - base
        if num_bricks and not bool(np.all(np.diff(local) > 0)):
            raise AtreeFormatError("cluster %d brick vertex offsets are not increasing" % cluster)

        lod_error = float(rec["lod_error"])
        positions = np.empty((offsets.shape[0], 3), dtype=np.float32)
        positions[:] = (
            origin[brick_index].astype(np.float32) + offsets.astype(np.float32) + 0.5
        ) * np.float32(lod_error)

        info = self.decode_info(cluster)
        normals, tangents, colors, uv_sets = D.decode_attributes(
            self._attribute_records(
                self.voxel_attributes,
                stride,
                num_voxels,
                int(rec["voxel_attribute_offset"]),
                True,
            ),
            info["uv_scale"],
            info["uv_bias"],
            self.num_tex_coords,
            self.has_tangents,
            True,
            self.normal_bits,
        )
        return Geometry(
            cluster=cluster,
            kind=KIND_VOXEL,
            space=self.cluster_space(cluster),
            lod_error=lod_error,
            positions=positions,
            indices=np.zeros(0, dtype=np.uint32),
            normals=normals,
            tangents=tangents,
            colors=colors,
            uv_sets=uv_sets,
            element_material=D.element_material_from_ranges(
                self._material_ranges_of(cluster), num_bricks
            ),
            voxel_size=lod_error,
            bounds=positions_bounds(positions),
        )

    def clear_geometry_cache(self):
        # type: () -> None
        self._geometry_cache.clear()

    def transformed_positions(self, node, cluster):
        # type: (int, int) -> np.ndarray
        """Assembly space positions of one representation of one node.

        Part space clusters are pushed through the node's instance transform;
        assembly space proxies are returned as they are, because applying an
        instance matrix to them would double transform the scene. The array may
        alias the cached geometry, so treat it as read only.
        """
        geo = self.geometry(cluster)
        if geo.space == SPACE_PART:
            return transform_positions(geo.positions, self.node_transform(node))
        return geo.positions

    def assembly_bounds(self, node, cluster):
        # type: (int, int) -> np.ndarray
        """(2, 3) float32 bounds of a representation in assembly space."""
        return positions_bounds(self.transformed_positions(node, cluster))

    # ------------------------------------------------------------------
    # reporting
    # ------------------------------------------------------------------
    def summary(self):
        # type: () -> Dict[str, object]
        """JSON friendly description of the file, used by the CLI ``info``."""
        voxels = (
            int(self.clusters["num_voxels"].astype(np.int64).sum())
            if self.cluster_count()
            else 0
        )
        voxel_mask = self.hierarchy.cluster_is_voxel
        tris = int(self.clusters["num_tris"].astype(np.int64).sum())
        leaf = int(np.count_nonzero(self.hierarchy.leaf_mask))
        return {
            "path": self.path,
            "container_version": self.container_version,
            "format_version": self.format_version,
            "builder_version": self.builder_version,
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
            "clusters": self.cluster_count(),
            "voxel_clusters": int(np.count_nonzero(voxel_mask)),
            "mesh_clusters": self.cluster_count() - int(np.count_nonzero(voxel_mask)),
            "triangles": tris,
            "voxels": voxels,
            "bricks": int(self.bricks.shape[0]),
            "parts": self._part_ids(),
        }

    def _part_ids(self):
        # type: () -> List[int]
        if self.instances.shape[0] == 0:
            return []
        return sorted(set(int(p) for p in self.instances["part_index"]))

    def to_json(self, indent=None):
        # type: (Optional[int]) -> str
        return json.dumps(self.summary(), indent=indent, sort_keys=True)

    def __repr__(self):
        # type: () -> str
        return "AtreeResource(%s nodes=%d clusters=%d instances=%d)" % (
            Path(self.path).name if self.path else "memory",
            self.node_count(),
            self.cluster_count(),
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
