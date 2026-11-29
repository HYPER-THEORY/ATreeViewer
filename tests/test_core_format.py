"""Tests for the .atree container, decoder and data model (owner: dev1).

Run directly, no pytest needed::

    python tests/test_core_format.py

Assertions run against the shipped assets resolved through
``atreeviewer._deps.assets_dir`` plus hand computed bit level expectations.
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from atreeviewer import _deps  # noqa: E402
from atreeviewer.core import container as C  # noqa: E402
from atreeviewer.core import decode as D  # noqa: E402
from atreeviewer.core import materials as M  # noqa: E402
from atreeviewer.core.camera import OrbitCamera  # noqa: E402
from atreeviewer.core.errors import (  # noqa: E402
    AtreeError,
    AtreeFormatError,
    AtreeIoError,
)
from atreeviewer.core.materials import (  # noqa: E402
    DEFAULT_ALPHA_CLIP,
    MaterialParams,
    MaterialTable,
)
from atreeviewer.core.model import Geometry, RepresentationId  # noqa: E402
from atreeviewer.core.resource import AtreeResource, find_assets  # noqa: E402

ASSETS = _deps.assets_dir()
FILES = {
    "A": "Tree_Yoshino_Cherry_01_A.atree",
    "B": "Tree_Yoshino_Cherry_01_B.atree",
    "C": "Tree_Yoshino_Cherry_01_C.atree",
    "D": "Tree_Yoshino_Cherry_01_D.atree",
}

# Ground truth measured from the builder output and confirmed by the project
# manager; a mismatch means the parser is wrong, not the asset.
TRUTH = {
    "A": {"instances": 1181, "nodes": 2361, "clusters": 1237},
    "B": {"instances": 787, "nodes": 1573, "clusters": 843},
    "C": {"instances": 618, "nodes": 1235, "clusters": 639},
    "D": {"instances": 146, "nodes": 291, "clusters": 167},
}

_TIMINGS = []  # type: list

LZ4_FRAME_MAGIC = b"\x04\x22\x4d\x18"


def _record(label, seconds):
    # type: (str, float) -> None
    _TIMINGS.append((label, float(seconds)))


def assets_ready():
    # type: () -> bool
    return all((ASSETS / name).is_file() for name in FILES.values())


_CACHE = {}  # type: dict


def loaded(key):
    # type: (str) -> AtreeResource
    """One shared resource per asset, so the suite stays inside its time budget."""
    if key not in _CACHE:
        start = time.perf_counter()
        _CACHE[key] = AtreeResource.load(str(ASSETS / FILES[key]))
        _record("load %s" % key, time.perf_counter() - start)
    return _CACHE[key]


def fresh(key):
    # type: (str) -> AtreeResource
    start = time.perf_counter()
    res = AtreeResource.load(str(ASSETS / FILES[key]))
    _record("fresh load %s" % key, time.perf_counter() - start)
    return res


def patched(path, mutate):
    # type: (Path, object) -> bytes
    """Whole file bytes with the header patched, for failure path tests."""
    raw = bytearray(path.read_bytes())
    mutate(raw)
    return bytes(raw)


@unittest.skipUnless(assets_ready(), "test assets are not present")
class HeaderLayoutTest(unittest.TestCase):
    def test_header_is_exactly_240_bytes(self):
        # type: () -> None
        self.assertEqual(C.HEADER_DTYPE.itemsize, 240)
        self.assertEqual(C.HEADER_SIZE, 240)
        self.assertEqual(C.MAGIC, b"ATRE")
        self.assertEqual(C.CONTAINER_VERSION, 2)
        self.assertEqual(C.SUPPORTED_FORMAT_VERSIONS, (3,))

    def test_documented_field_offsets(self):
        # type: () -> None
        for name, offset in C.DOCUMENTED_OFFSETS.items():
            self.assertEqual(C.HEADER_FIELD_OFFSETS[name], offset, "offset of " + name)
        self.assertEqual(C.HEADER_FIELD_OFFSETS["tail_pad"], 236)

    def test_element_sizes_match_structured_dtypes(self):
        # type: () -> None
        self.assertEqual(C.ARRAY_ELEMENT_SIZES[0], 1)
        self.assertEqual(C.ARRAY_ELEMENT_SIZES[1], C.INSTANCE_DTYPE.itemsize)
        self.assertEqual(C.ARRAY_ELEMENT_SIZES[2], C.NODE_DTYPE.itemsize)
        self.assertEqual(C.ARRAY_ELEMENT_SIZES[4], C.CLUSTER_DTYPE.itemsize)
        self.assertEqual(C.ARRAY_ELEMENT_SIZES[5], C.MATERIAL_RANGE_DTYPE.itemsize)
        self.assertEqual(C.ARRAY_ELEMENT_SIZES[6], C.DECODE_INFO_DTYPE.itemsize)
        self.assertEqual(C.ARRAY_ELEMENT_SIZES[10], C.BRICK_DTYPE.itemsize)
        self.assertEqual(C.ARRAY_ELEMENT_SIZES[7], 12)
        self.assertEqual(C.ARRAY_ELEMENT_SIZES[3], 4)
        self.assertEqual(C.ARRAY_ELEMENT_SIZES[8], 4)

    def test_attribute_stride_formulas(self):
        # type: () -> None
        res = loaded("D")
        header = res.header
        self.assertEqual(header.mesh_attribute_stride, 4 + 4 * header.num_tex_coords)
        self.assertEqual(
            header.voxel_attribute_stride, 4 + 4 + 4 * header.num_tex_coords
        )
        for cluster in range(res.cluster_count()):
            rec = res.clusters[cluster]
            if res.is_voxel_cluster(cluster):
                self.assertEqual(int(rec["voxel_attribute_stride"]), 12)
            else:
                self.assertEqual(int(rec["attribute_stride"]), 8)

    def test_attribute_dtype_shapes(self):
        # type: () -> None
        plain = C.attribute_dtype(8, False, False, 1, 16)
        self.assertEqual(list(plain.names), ["normal", "uv0"])
        self.assertEqual(plain.itemsize, 8)
        self.assertEqual(plain.fields["normal"][0].shape, (2,))
        full = C.attribute_dtype(28, True, True, 4, 16)
        self.assertEqual(
            list(full.names),
            ["normal", "tangent", "color", "uv0", "uv1", "uv2", "uv3"],
        )
        self.assertEqual(full.itemsize, 28)
        self.assertEqual(full.fields["tangent"][0].shape, (3,))
        self.assertEqual(full.fields["color"][0].shape, (4,))
        self.assertEqual(full.fields["uv3"][0].shape, (2,))
        offsets = [full.fields[name][1] for name in full.names]
        self.assertEqual(offsets, [0, 4, 8, 12, 16, 20, 24])
        # A stride that cannot hold the requested fields is refused, not padded.
        with self.assertRaises(AtreeFormatError):
            C.attribute_dtype(24, True, True, 4, 16)
        with self.assertRaises(AtreeFormatError):
            C.attribute_dtype(8, False, False, 5, 16)
        with self.assertRaises(AtreeFormatError):
            C.attribute_dtype(8, False, False, 1, 8)

    def test_array_spans_tile_the_payload(self):
        # type: () -> None
        for key in FILES:
            res = loaded(key)
            spans = res.header.spans
            self.assertEqual(len(spans), 12)
            cursor = 0
            for span in spans:
                self.assertEqual(span.byte_offset, cursor, span.name)
                self.assertEqual(span.byte_end, cursor + span.byte_size)
                cursor = span.byte_end
            self.assertEqual(cursor, res.payload_size, key)
            self.assertEqual([s.name for s in spans], list(C.ARRAY_NAMES))


@unittest.skipUnless(assets_ready(), "test assets are not present")
class ContainerLoadTest(unittest.TestCase):
    def test_all_assets_load_and_match_their_headers(self):
        # type: () -> None
        for key in FILES:
            res = loaded(key)
            header = res.header
            file_bytes = (ASSETS / FILES[key]).read_bytes()
            self.assertEqual(header.compressed, file_bytes[240:244] == LZ4_FRAME_MAGIC)
            self.assertEqual(res._payload.size, header.payload_size, key)
            self.assertEqual(len(header.counts), 12)
            for span in header.spans:
                self.assertEqual(int(span.count), int(header.counts[span.index]), span.name)
            self.assertEqual(len(res.material_names), header.num_materials)
            self.assertEqual(res.nodes.shape[0], int(header.counts[2]), "nodes " + key)
            self.assertEqual(res.clusters.shape[0], int(header.counts[4]), "clusters " + key)
            self.assertEqual(res.instances.shape[0], int(header.counts[1]), "instances " + key)
            self.assertEqual(res.voxel_cluster_indices.size, int(header.counts[3]))
            self.assertEqual(res.material_ranges.shape[0], int(header.counts[5]))
            self.assertEqual(res.decode_infos.shape[0], int(header.counts[6]))
            self.assertEqual(res.mesh_positions.shape[0], int(header.counts[7]))
            self.assertEqual(res.mesh_indices.size, int(header.counts[8]))
            self.assertEqual(res.mesh_attributes.size, int(header.counts[9]))
            self.assertEqual(res.bricks.shape[0], int(header.counts[10]))
            self.assertEqual(res.voxel_attributes.size, int(header.counts[11]))

    def test_arrays_are_zero_copy_views_of_the_payload(self):
        # type: () -> None
        res = loaded("D")
        base = int(res._payload.__array_interface__["data"][0])
        for index in (8, 10):
            span = res.header.spans[index]
            name = span.name
            view = getattr(res, name)
            address = int(view.__array_interface__["data"][0])
            self.assertEqual(address, base + span.byte_offset, name)

    def test_measured_truths(self):
        # type: () -> None
        d = loaded("D")
        self.assertEqual(d.instance_count(), 146)
        self.assertEqual(d.node_count(), 291)
        self.assertEqual(d.cluster_count(), 167)
        self.assertEqual(d.num_materials, 2)
        self.assertEqual(d.num_tex_coords, 1)
        self.assertFalse(d.has_tangents)
        self.assertFalse(d.has_vertex_colors)
        self.assertEqual(d.format_version, 3)
        self.assertEqual(d.container_version, 2)
        self.assertEqual(d.normal_bits, 8)
        self.assertEqual(d.uv_bits, 16)
        a = loaded("A")
        self.assertEqual(a.instance_count(), 1181)
        self.assertEqual(a.node_count(), 2361)
        self.assertEqual(a.cluster_count(), 1237)
        self.assertEqual(a.material_names[0], "/Tree_Yoshino_Cherry_01_A/Materials/TwoSided_Material")
        self.assertEqual(a.material_names[1], "/Tree_Yoshino_Cherry_01_A/Materials/Tileable_Material")
        for key, truth in TRUTH.items():
            res = loaded(key)
            self.assertEqual(res.instance_count(), truth["instances"], key)
            self.assertEqual(res.node_count(), truth["nodes"], key)
            self.assertEqual(res.cluster_count(), truth["clusters"], key)
            self.assertEqual(res.num_materials, 2, key)

    def test_summary_is_json_friendly(self):
        # type: () -> None
        res = loaded("D")
        text = json.dumps(res.summary(), sort_keys=True)
        parsed = json.loads(text)
        self.assertEqual(parsed["nodes"], 291)
        self.assertEqual(parsed["leaf_nodes"], 146)
        self.assertEqual(parsed["internal_nodes"], 145)
        self.assertEqual(parsed["instances"], 146)
        self.assertEqual(parsed["clusters"], 167)
        self.assertEqual(parsed["voxels"], 198670)
        self.assertEqual(parsed["materials"], res.material_names)
        self.assertEqual(parsed["counts"]["instances"], 146)
        self.assertEqual(len(parsed["arrays"]), 12)
        self.assertTrue(all(ord(ch) < 128 for ch in text))
        self.assertEqual(json.loads(res.to_json()), parsed)
        pretty = res.to_json(indent=2)
        self.assertEqual(json.loads(pretty), parsed)
        self.assertTrue(all(ord(ch) < 128 for ch in pretty))


@unittest.skipUnless(assets_ready(), "test assets are not present")
class StructureTest(unittest.TestCase):
    def test_leaf_and_internal_fields(self):
        # type: () -> None
        identity = np.eye(4, dtype=np.float32)
        for key in ("D", "C"):
            res = loaded(key)
            invalid = int(C.K_INVALID_INDEX)
            for node in range(res.node_count()):
                rec = res.nodes[node]
                if res.is_leaf(node):
                    self.assertEqual(int(rec["child0"]), invalid)
                    self.assertEqual(int(rec["child1"]), invalid)
                    self.assertNotEqual(int(rec["instance_index"]), invalid)
                    self.assertNotEqual(int(rec["mesh_cluster_index"]), invalid)
                    self.assertLess(int(rec["instance_index"]), res.instance_count())
                    self.assertLess(int(rec["mesh_cluster_index"]), res.cluster_count())
                    self.assertEqual(len(res.node_children(node)), 0)
                    self.assertIsNotNone(res.node_instance(node))
                else:
                    self.assertEqual(int(rec["instance_index"]), invalid)
                    self.assertEqual(int(rec["mesh_cluster_index"]), invalid)
                    self.assertNotEqual(int(rec["child0"]), invalid)
                    self.assertIsNone(res.node_instance(node))
                    self.assertIsNone(res.node_mesh_cluster(node))
                    children = res.node_children(node)
                    self.assertIn(len(children), (1, 2))
                    np.testing.assert_array_equal(res.node_transform(node), identity)

    def test_nodes_are_dfs_preorder_with_contiguous_subtrees(self):
        # type: () -> None
        res = loaded("D")
        count = res.node_count()
        for node in range(count):
            for child in res.node_children(node):
                self.assertGreater(child, node, "child of node %d" % node)
        size = np.ones(count, dtype=np.int64)
        for node in range(count - 1, -1, -1):
            for child in res.node_children(node):
                size[node] += size[child]
        self.assertEqual(int(size[0]), count, "the subtree of the root is not everything")
        visited = np.zeros(count, dtype=bool)
        visited[0] = True
        stack = [0]
        while stack:
            node = stack.pop()
            for child in res.node_children(node):
                self.assertLess(child, node + int(size[node]))
                if not visited[child]:
                    visited[child] = True
                    stack.append(child)
        self.assertTrue(bool(visited.all()), "node 0 does not reach every node")

    def test_representations_are_coarse_to_fine_with_mesh_last(self):
        # type: () -> None
        res = loaded("D")
        labels = []  # type: list
        for node in range(res.node_count()):
            reps = res.representations(node)
            self.assertTrue(reps, "node %d has no representation" % node)
            for rep in reps:
                self.assertIsInstance(rep, RepresentationId)
                self.assertEqual(rep.node, node)
                self.assertIn(rep.kind, ("mesh", "voxel"))
                self.assertTrue(rep.label.isascii(), rep.label)
                self.assertFalse(any(ord(ch) > 127 for ch in rep.label))
                labels.append(rep.label)
            voxel = [rep for rep in reps if rep.kind == "voxel"]
            errors = [float(res.clusters["lod_error"][rep.cluster]) for rep in voxel]
            self.assertTrue(
                all(a >= b for a, b in zip(errors, errors[1:])),
                "node %d voxel levels are not coarse to fine" % node,
            )
            stored = res.node_voxel_clusters(node)
            self.assertEqual(
                [rep.cluster for rep in voxel], stored, "node %d reordered the file" % node
            )
            if res.is_leaf(node):
                self.assertEqual(reps[-1].kind, "mesh", "node %d mesh must be last" % node)
                self.assertEqual(reps[-1].cluster, res.node_mesh_cluster(node))
            else:
                self.assertTrue(all(rep.kind == "voxel" for rep in reps))
        self.assertEqual(len(labels), len(set(labels)), "representation labels must be unique")

    def test_voxels_have_error_and_mesh_does_not(self):
        # type: () -> None
        for key in FILES:
            res = loaded(key)
            for cluster in range(res.cluster_count()):
                rec = res.clusters[cluster]
                if res.is_voxel_cluster(cluster):
                    self.assertGreater(float(rec["lod_error"]), 0.0, key)
                    self.assertGreater(int(rec["num_bricks"]), 0, key)
                    self.assertEqual(int(rec["num_tris"]), 0, key)
                else:
                    self.assertEqual(float(rec["lod_error"]), 0.0, key)
                    self.assertGreater(int(rec["num_tris"]), 0, key)
                    self.assertEqual(int(rec["num_bricks"]), 0, key)
                    self.assertGreater(int(rec["num_verts"]), 0, key)

    def test_brick_masks_and_vertex_offsets(self):
        # type: () -> None
        res = loaded("D")
        stride = int(res.header.voxel_attribute_stride)
        checked = 0
        for cluster in range(res.cluster_count()):
            if not res.is_voxel_cluster(cluster):
                continue
            rec = res.clusters[cluster]
            bricks = res.bricks[
                int(rec["brick_offset"]) : int(rec["brick_offset"]) + int(rec["num_bricks"])
            ]
            mask = D.brick_voxel_mask64(
                bricks["voxel_mask"][:, 0], bricks["voxel_mask"][:, 1]
            )
            counts = D.brick_voxel_counts(mask)
            self.assertEqual(
                int(counts.sum()), int(rec["num_voxels"]), "cluster %d mask popcount" % cluster
            )
            base = int(rec["voxel_attribute_offset"]) // stride
            offsets = bricks["vertex_offset"].astype(np.int64)
            self.assertEqual(int(offsets[0]), base, "cluster %d first brick" % cluster)
            self.assertTrue(bool(np.all(np.diff(offsets) > 0)), "cluster %d order" % cluster)
            self.assertTrue(bool(np.all(offsets >= base)), "cluster %d lower bound" % cluster)
            self.assertTrue(
                bool(np.all(offsets + counts - 1 < base + int(rec["num_voxels"]))),
                "cluster %d brick exceeds its own range" % cluster,
            )
            self.assertTrue(bool(np.all(counts > 0)), "cluster %d has an empty brick" % cluster)
            self.assertTrue(bool(np.all(counts <= 64)), "cluster %d brick overflows 4x4x4" % cluster)
            checked += 1
        self.assertEqual(checked, 164)

    def test_cluster_spaces(self):
        # type: () -> None
        res = loaded("D")
        self.assertTrue(
            bool(np.all(res.hierarchy.cluster_space >= 0)),
            "every cluster must be reachable from the node tree",
        )
        root_clusters = res.node_voxel_clusters(0)
        self.assertTrue(root_clusters, "the root should own proxy levels")
        for cluster in root_clusters:
            self.assertEqual(res.cluster_space(cluster), "assembly")
        leaf_count = 0
        for node in range(res.node_count()):
            if not res.is_leaf(node):
                continue
            leaf_count += 1
            mesh = res.node_mesh_cluster(node)
            self.assertEqual(res.cluster_space(mesh), "part")
            instance = res.node_instance(node)
            self.assertEqual(
                res.part_of_mesh_cluster(mesh), int(res.instances["part_index"][instance])
            )
            for cluster in res.node_voxel_clusters(node):
                self.assertEqual(res.cluster_space(cluster), "part")
        self.assertEqual(leaf_count, 146)
        with self.assertRaises(AtreeFormatError):
            res.cluster_space(res.cluster_count())

    def test_mesh_clusters_are_shared_per_part(self):
        # type: () -> None
        res = loaded("D")
        mesh = [c for c in range(res.cluster_count()) if not res.is_voxel_cluster(c)]
        self.assertEqual(len(mesh), 3)
        owners = {}  # type: dict
        for node in range(res.node_count()):
            if not res.is_leaf(node):
                continue
            owners.setdefault(res.node_mesh_cluster(node), []).append(node)
        self.assertEqual(sorted(owners), sorted(mesh))
        for cluster, nodes in owners.items():
            first_leaf = min(nodes)
            # The owner is the lowest numbered leaf that references the cluster,
            # so the reported instance and part are stable across loads.
            self.assertEqual(res.instance_of_cluster(cluster), res.node_instance(first_leaf))
            self.assertEqual(
                int(res.hierarchy.cluster_owner_nodes[cluster]), first_leaf
            )
            parts = set(int(res.instances["part_index"][res.node_instance(n)]) for n in nodes)
            self.assertEqual(len(parts), 1, "a shared mesh cluster maps to one part")
            self.assertEqual(res.part_of_mesh_cluster(cluster), parts.pop())
            self.assertGreater(len(nodes), 1, "cluster %d should be shared" % cluster)
        self.assertEqual(len(set(res.part_of_mesh_cluster(c) for c in mesh)), 3)
        voxel_cluster = next(c for c in range(res.cluster_count()) if res.is_voxel_cluster(c))
        self.assertIsNone(res.instance_of_cluster(voxel_cluster))
        self.assertIsNone(res.part_of_mesh_cluster(voxel_cluster))

    def test_material_ranges_cover_elements(self):
        # type: () -> None
        res = loaded("D")
        for cluster in range(res.cluster_count()):
            ids = res.material_ids_of_cluster(cluster)
            rec = res.clusters[cluster]
            expected = (
                int(rec["num_bricks"]) if res.is_voxel_cluster(cluster) else int(rec["num_tris"])
            )
            self.assertEqual(ids.dtype, np.dtype("uint32"))
            self.assertEqual(ids.size, expected, "cluster %d element ids" % cluster)
            self.assertTrue(bool(np.all(ids < res.num_materials)))
            ranges = res._material_ranges_of(cluster)
            self.assertEqual(len(ranges), int(rec["num_material_ranges"]))
            self.assertGreater(len(ranges), 0, "cluster %d has no material range" % cluster)

    def test_material_ids_match_cached_geometry(self):
        # type: () -> None
        res = loaded("D")
        for cluster in (0, 1, 5, res.cluster_count() - 1):
            geo = res.geometry(cluster)
            np.testing.assert_array_equal(geo.element_material, res.material_ids_of_cluster(cluster))


@unittest.skipUnless(assets_ready(), "test assets are not present")
class NumericTest(unittest.TestCase):
    def test_mesh_instances_land_inside_resource_bounds(self):
        # type: () -> None
        for key in FILES:
            res = loaded(key)
            lo = res.bounds_min.astype(np.float64)
            hi = res.bounds_max.astype(np.float64)
            extent = np.maximum(hi - lo, 1e-6)
            slack = 0.02 * extent
            checked = 0
            for node in range(res.node_count()):
                if not res.is_leaf(node):
                    continue
                mesh = res.node_mesh_cluster(node)
                points = res.transformed_positions(node, mesh).astype(np.float64)
                step = max(1, points.shape[0] // 2000)
                sampled = points[::step]
                self.assertTrue(bool(np.all(sampled >= lo - slack)), "%s node %d low" % (key, node))
                self.assertTrue(bool(np.all(sampled <= hi + slack)), "%s node %d high" % (key, node))
                checked += 1
            self.assertGreater(checked, 100)

    def test_normals_are_unit_length(self):
        # type: () -> None
        res = loaded("D")
        worst = 0.0
        for cluster in range(res.cluster_count()):
            geo = res.geometry(cluster)
            self.assertEqual(geo.normals.dtype, np.dtype("float32"))
            self.assertEqual(geo.normals.shape, (geo.vertex_count, 3))
            length = np.linalg.norm(geo.normals, axis=1)
            worst = max(worst, float(np.abs(length - 1.0).max()))
            self.assertTrue(
                bool(np.all(np.abs(length - 1.0) <= 1e-3)), "cluster %d normals" % cluster
            )
        self.assertLess(worst, 1e-3)

    def test_uvs_stay_in_the_dequantized_range(self):
        # type: () -> None
        res = loaded("D")
        for cluster in range(res.cluster_count()):
            geo = res.geometry(cluster)
            info = res.decode_info(cluster)
            self.assertEqual(len(geo.uv_sets), res.num_tex_coords)
            for index, uv in enumerate(geo.uv_sets):
                self.assertEqual(uv.dtype, np.dtype("float32"))
                self.assertEqual(uv.shape, (geo.vertex_count, 2))
                bias = np.asarray(info["uv_bias"][index], dtype=np.float32)
                scale = np.asarray(info["uv_scale"][index], dtype=np.float32)
                low = np.minimum(bias, bias + scale * 65535.0)
                high = np.maximum(bias, bias + scale * 65535.0)
                eps = np.float32(1e-3) * np.maximum(np.abs(high), np.float32(1.0))
                self.assertTrue(bool(np.all(uv >= low - eps)), "cluster %d uv low" % cluster)
                self.assertTrue(bool(np.all(uv <= high + eps)), "cluster %d uv high" % cluster)

    def test_colors_in_zero_one(self):
        # type: () -> None
        res = loaded("D")
        voxels = [c for c in range(res.cluster_count()) if res.is_voxel_cluster(c)]
        self.assertTrue(voxels)
        for cluster in voxels:
            geo = res.geometry(cluster)
            self.assertIsNotNone(geo.colors, "voxels always carry a color")
            self.assertEqual(geo.colors.dtype, np.dtype("float32"))
            self.assertEqual(geo.colors.shape, (geo.vertex_count, 4))
            self.assertTrue(bool(np.all(geo.colors >= 0.0)))
            self.assertTrue(bool(np.all(geo.colors <= 1.0)))
        for cluster in range(res.cluster_count()):
            if not res.is_voxel_cluster(cluster):
                self.assertIsNone(res.geometry(cluster).colors)
                self.assertIsNone(res.geometry(cluster).tangents)

    def test_geometry_fields_are_consistent(self):
        # type: () -> None
        res = loaded("D")
        geo = res.geometry(0)
        self.assertIsInstance(geo, Geometry)
        self.assertEqual(geo.kind, "mesh")
        self.assertEqual(geo.cluster, 0)
        self.assertEqual(geo.space, "part")
        self.assertEqual(geo.lod_error, 0.0)
        self.assertEqual(geo.voxel_size, 0.0)
        self.assertEqual(geo.indices.dtype, np.dtype("uint32"))
        self.assertEqual(geo.indices.size % 3, 0)
        self.assertLess(int(geo.indices.max()), geo.vertex_count)
        self.assertEqual(geo.tangents, None)
        np.testing.assert_allclose(geo.bounds[0], geo.positions.min(axis=0), rtol=1e-5)
        np.testing.assert_allclose(geo.bounds[1], geo.positions.max(axis=0), rtol=1e-5)
        self.assertEqual(geo.bounds.dtype, np.dtype("float32"))
        self.assertEqual(geo.bounds.shape, (2, 3))
        self.assertEqual(geo.to_info()["vertices"], geo.vertex_count)

        voxel_cluster = next(c for c in range(res.cluster_count()) if res.is_voxel_cluster(c))
        vgeo = res.geometry(voxel_cluster)
        self.assertEqual(vgeo.kind, "voxel")
        self.assertEqual(vgeo.indices.size, 0)
        self.assertEqual(vgeo.voxel_size, vgeo.lod_error)
        self.assertGreater(vgeo.voxel_size, 0.0)
        self.assertEqual(int(res.clusters["num_voxels"][voxel_cluster]), vgeo.vertex_count)
        self.assertEqual(vgeo.element_material.size, int(res.clusters["num_bricks"][voxel_cluster]))

    def test_geometry_cache_returns_the_same_object(self):
        # type: () -> None
        res = loaded("D")
        first = res.geometry(3)
        self.assertIs(res.geometry(3), first)
        self.assertIs(res.geometry(3), first)
        res.clear_geometry_cache()
        second = res.geometry(3)
        self.assertIsNot(second, first)
        np.testing.assert_array_equal(second.positions, first.positions)
        np.testing.assert_array_equal(second.normals, first.normals)

    def test_voxel_centers_follow_the_brick_formula(self):
        # type: () -> None
        res = loaded("D")
        cluster = next(c for c in range(res.cluster_count()) if res.is_voxel_cluster(c))
        rec = res.clusters[cluster]
        geo = res.geometry(cluster)
        bricks = res.bricks[
            int(rec["brick_offset"]) : int(rec["brick_offset"]) + int(rec["num_bricks"])
        ]
        origin, _block_max, offsets = D.unpack_brick(
            bricks["voxel_mask"][:, 0],
            bricks["voxel_mask"][:, 1],
            bricks["position_and_max"][:, 0],
            bricks["position_and_max"][:, 1],
        )
        counts = D.brick_voxel_counts(
            D.brick_voxel_mask64(bricks["voxel_mask"][:, 0], bricks["voxel_mask"][:, 1])
        )
        stride = int(rec["voxel_attribute_stride"])
        base = int(rec["voxel_attribute_offset"]) // stride
        lod = float(rec["lod_error"])
        first_brick = int(counts[0])
        manual = (origin[0].astype(np.float32) + offsets[:first_brick].astype(np.float32) + 0.5) * np.float32(lod)
        start = int(bricks["vertex_offset"][0]) - base
        np.testing.assert_allclose(geo.positions[start : start + first_brick], manual, rtol=1e-5, atol=1e-6)

    def test_transformed_positions_apply_the_instance_matrix(self):
        # type: () -> None
        res = loaded("D")
        node = next(n for n in range(res.node_count()) if res.is_leaf(n))
        mesh = res.node_mesh_cluster(node)
        matrix = res.node_transform(node).astype(np.float64)
        local = res.geometry(mesh).positions.astype(np.float64)
        sample = local[:: max(1, local.shape[0] // 400)]
        homo = np.hstack([sample, np.ones((sample.shape[0], 1))])
        expected = (homo @ matrix.T)[:, :3]
        got = res.transformed_positions(node, mesh).astype(np.float64)[:: max(1, local.shape[0] // 400)]
        np.testing.assert_allclose(got, expected, rtol=1e-4, atol=1e-5)


@unittest.skipUnless(assets_ready(), "test assets are not present")
class DecodeUnitTest(unittest.TestCase):
    def test_octahedron_known_vectors(self):
        # type: () -> None
        x = [0, 255, 128, 128, 0, 128]
        y = [128, 128, 0, 255, 0, 128]
        decoded = D.octahedron_decode_xy(x, y, 8)
        expected = [
            [-1.0, 0.0, 0.0],
            [1.0, 0.0, 0.0],
            [0.0, -1.0, 0.0],
            [0.0, 1.0, 0.0],
            [0.0, 0.0, -1.0],
            [0.0, 0.0, 1.0],
        ]
        self.assertEqual(decoded.dtype, np.dtype("float32"))
        self.assertEqual(decoded.shape, (6, 3))
        np.testing.assert_allclose(decoded, expected, atol=1e-2)
        length = np.linalg.norm(decoded, axis=1)
        np.testing.assert_allclose(length, np.ones(6), atol=1e-6)

    def test_octahedron_scalar_and_shapes(self):
        # type: () -> None
        single = D.octahedron_decode_xy(0, 0, 8)
        self.assertEqual(single.shape, (1, 3))
        np.testing.assert_allclose(single[0], [0.0, 0.0, -1.0], atol=1e-6)
        grid = np.zeros((4, 4), dtype=np.uint8)
        out = D.octahedron_decode_xy(grid, grid, 8)
        self.assertEqual(out.shape, (4, 4, 3))
        with self.assertRaises(AtreeFormatError):
            D.octahedron_decode_xy([0, 1], [0], 8)
        with self.assertRaises(AtreeFormatError):
            D.octahedron_decode_xy([0], [0], 0)

    def test_bitreverse32_matches_scalar_reference(self):
        # type: () -> None
        def reference(value):
            out = 0
            for bit in range(32):
                if value & (1 << bit):
                    out |= 1 << (31 - bit)
            return out

        values = [0, 1, 2, 0x80000000, 0xDEADBEEF, 0x12345678, 0xFFFFFFFF, 0x00FF00FF]
        got = D.bitreverse32(np.array(values, dtype=np.uint32))
        self.assertEqual([int(v) for v in got], [reference(v) for v in values])
        self.assertEqual(D.bitreverse32(0x12345678).dtype, np.dtype("uint32"))

    def test_brick_voxel_mask64_and_counts(self):
        # type: () -> None
        # mask0 reversed must be the high half, mask1 reversed the low half.
        def reference(value):
            out = 0
            for bit in range(32):
                if value & (1 << bit):
                    out |= 1 << (31 - bit)
            return out

        mask64 = (np.uint64(reference(0x00000001)) << np.uint64(32)) | np.uint64(
            reference(0x80000000)
        )
        got = D.brick_voxel_mask64([0x00000001], [0x80000000])
        self.assertEqual(int(got[0]), int(mask64))
        self.assertEqual(int(D.brick_voxel_counts(got)[0]), 2)
        grid = D.unpack_brick_mask([0x00000001], [0x80000000])
        self.assertEqual(grid.shape, (1, 64))
        self.assertTrue(bool(grid[0][0]), "mask1 reversed puts bit 0 at index 0")
        self.assertTrue(bool(grid[0][63]), "mask0 reversed is the high half")
        self.assertEqual(int(np.count_nonzero(grid)), 2)

    def test_brick_voxels_order(self):
        # type: () -> None
        mask = (np.uint64(1) << np.uint64(0)) | (np.uint64(1) << np.uint64(5))
        offsets, brick_index, counts = D.brick_voxels(mask)
        np.testing.assert_array_equal(offsets, [[0, 0, 0], [1, 1, 0]])
        np.testing.assert_array_equal(brick_index, [0, 0])
        self.assertEqual(int(counts[0]), 2)
        two = np.array([mask, np.uint64(0)], dtype=np.uint64)
        offsets, brick_index, counts = D.brick_voxels(two)
        np.testing.assert_array_equal(counts, [2, 0])
        np.testing.assert_array_equal(brick_index, [0, 0])
        self.assertEqual(offsets.shape, (2, 3))

    def test_tangent_sign_flag(self):
        # type: () -> None
        packed = np.array([[128, 128, 0xFF], [128, 128, 0x00], [128, 128, 0x7F]], dtype=np.uint8)
        tangents = D.decode_tangents(packed, 8)
        self.assertEqual(tangents.shape, (3, 4))
        self.assertEqual(tangents.dtype, np.dtype("float32"))
        np.testing.assert_allclose(tangents[:, 3], [1.0, -1.0, -1.0])
        np.testing.assert_allclose(tangents[0, :3], [0.0, 0.0, 1.0], atol=1e-2)
        with self.assertRaises(AtreeFormatError):
            D.decode_tangents(np.zeros((2, 2), dtype=np.uint8), 8)

    def test_rgba8_conversion(self):
        # type: () -> None
        out = D.rgba8_to_float32(np.array([[0, 85, 170, 255]], dtype=np.uint8))
        self.assertEqual(out.dtype, np.dtype("float32"))
        np.testing.assert_allclose(out[0], [0.0, 85 / 255.0, 170 / 255.0, 1.0], rtol=1e-6)
        with self.assertRaises(AtreeFormatError):
            D.rgba8_to_float32(np.zeros((1, 3), dtype=np.uint8))

    def test_uv_dequantize_and_range(self):
        # type: () -> None
        uv = D.dequantize_uvs(
            np.array([[0, 65535]], dtype=np.uint16),
            np.array([2.0, 1.0], dtype=np.float32),
            np.array([-1.0, 0.25], dtype=np.float32),
        )
        np.testing.assert_allclose(uv[0], [-1.0, 0.25 + 65535.0], rtol=1e-4)
        low, high = D.decode_uv_range([0.5, 1.0], [0.25, 0.0], 16)
        np.testing.assert_allclose(low, [0.25, 0.0])
        np.testing.assert_allclose(high, [0.25 + 0.5 * 65535.0, 65535.0], rtol=1e-4)

    def test_element_material_expansion(self):
        # type: () -> None
        ranges = np.array(
            [(0, 3, 1), (3, 2, 0)],
            dtype=[("first_element", "u4"), ("num_elements", "u4"), ("material_index", "u4")],
        )
        out = D.element_material_from_ranges(ranges, 5)
        np.testing.assert_array_equal(out, [1, 1, 1, 0, 0])
        np.testing.assert_array_equal(D.element_material_from_ranges(ranges[:0], 4), [0, 0, 0, 0])
        gap = np.array(
            [(0, 1, 0), (2, 1, 1)],
            dtype=ranges.dtype,
        )
        with self.assertRaises(AtreeFormatError):
            D.element_material_from_ranges(gap, 3)
        short = np.array([(0, 2, 0)], dtype=ranges.dtype)
        with self.assertRaises(AtreeFormatError):
            D.element_material_from_ranges(short, 3)

    def test_decode_attributes_handles_empty_records(self):
        # type: () -> None
        dtype = C.attribute_dtype(8, False, False, 1, 16)
        empty = np.zeros(0, dtype=dtype)
        scale = np.zeros((4, 2), dtype=np.float32)
        bias = np.zeros((4, 2), dtype=np.float32)
        normals, tangents, colors, uv_sets = D.decode_attributes(
            empty, scale, bias, 1, False, False, 8
        )
        self.assertEqual(normals.shape, (0, 3))
        self.assertIsNone(tangents)
        self.assertIsNone(colors)
        self.assertEqual(len(uv_sets), 1)
        self.assertEqual(uv_sets[0].shape, (0, 2))


@unittest.skipUnless(assets_ready(), "test assets are not present")
class BrickRoundTripTest(unittest.TestCase):
    """Fixed point checks against the shifts that packBrick writes in C++."""

    POS_MASK = (1 << 19) - 1

    @staticmethod
    def reverse32(value):
        # type: (int) -> int
        out = 0
        for bit in range(32):
            if value & (1 << bit):
                out |= 1 << (31 - bit)
        return out

    def cpp_pack(self, origin, block_max, mask64, vertex_offset):
        # type: (tuple, tuple, int, int) -> tuple
        """The literal bit layout from Encode/AssemblyTreeEncode.cpp packBrick."""
        xu = origin[0] & self.POS_MASK
        yu = origin[1] & self.POS_MASK
        zu = origin[2] & self.POS_MASK
        low = (
            (block_max[0] - 1)
            | ((block_max[1] - 1) << 2)
            | ((block_max[2] - 1) << 4)
            | ((xu << 6) & 0xFFFFFFFF)
            | ((yu << 25) & 0xFFFFFFFF)
        ) & 0xFFFFFFFF
        high = (((yu >> 7) & self.POS_MASK) | ((zu << 12) & 0xFFFFFFFF)) & 0xFFFFFFFF
        mask0 = self.reverse32((mask64 >> 32) & 0xFFFFFFFF)
        mask1 = self.reverse32(mask64 & 0xFFFFFFFF)
        return (mask0, mask1, low, high, vertex_offset)

    def test_synthetic_round_trip(self):
        # type: () -> None
        # Brick origins are 19 bit signed, so every component must stay inside
        # -262144..262143 or the stored bits cannot represent it.
        cases = [
            ((0, 0, 0), (1, 1, 1), 1),
            ((-3, 262143, -1), (4, 2, 3), (1 << 63) | (1 << 0) | (1 << 21)),
            ((-262144, 262143, -131072), (3, 4, 1), (1 << 5) | (1 << 42) | (1 << 63)),
            ((7, -8, 9), (2, 2, 2), (1 << 63) | (1 << 31) | (1 << 30) | (1 << 0)),
        ]
        for origin, block_max, mask64 in cases:
            packed = self.cpp_pack(origin, block_max, mask64, 77)
            got_origin, got_max, got_offsets = D.unpack_brick(*packed[:4])
            np.testing.assert_array_equal(got_origin, np.array(origin, dtype=np.int32))
            np.testing.assert_array_equal(got_max, np.array(block_max, dtype=np.int32))
            bits = [bit for bit in range(64) if (mask64 >> bit) & 1]
            expected = np.array(
                [[bit & 3, (bit >> 2) & 3, (bit >> 4) & 3] for bit in bits], dtype=np.uint8
            )
            np.testing.assert_array_equal(got_offsets, expected)
            # Decoding then re-packing must give the original four words back.
            repacked = self.cpp_pack(
                tuple(int(v) for v in got_origin),
                tuple(int(v) for v in got_max),
                mask64,
                77,
            )
            self.assertEqual(repacked, packed)

    def test_batch_matches_scalar(self):
        # type: () -> None
        origins = [(-1, 2, 3), (0, 0, 0), (123456, -130033, 7)]
        block_maxes = [(1, 2, 3), (4, 4, 4), (2, 1, 4)]
        masks = [(1 << 0), (1 << 63) | (1 << 40), (1 << 3) | (1 << 17) | (1 << 55)]
        packed = [
            self.cpp_pack(o, b, m, i)
            for i, (o, b, m) in enumerate(zip(origins, block_maxes, masks))
        ]
        m0 = np.array([p[0] for p in packed], dtype=np.uint32)
        m1 = np.array([p[1] for p in packed], dtype=np.uint32)
        p0 = np.array([p[2] for p in packed], dtype=np.uint32)
        p1 = np.array([p[3] for p in packed], dtype=np.uint32)
        origin, block_max, offsets = D.unpack_brick(m0, m1, p0, p1)
        self.assertEqual(origin.shape, (3, 3))
        self.assertEqual(block_max.shape, (3, 3))
        expected_rows = []  # type: list
        for index, single in enumerate(packed):
            one_origin, one_max, one_offsets = D.unpack_brick(*single[:4])
            np.testing.assert_array_equal(origin[index], one_origin)
            np.testing.assert_array_equal(block_max[index], one_max)
            expected_rows.append(one_offsets)
        np.testing.assert_array_equal(offsets, np.concatenate(expected_rows, axis=0))

    def test_real_bricks_match_hand_computation(self):
        # type: () -> None
        res = loaded("D")
        stride = int(res.header.voxel_attribute_stride)
        picks = [c for c in range(res.cluster_count()) if res.is_voxel_cluster(c)][:3]
        self.assertEqual(len(picks), 3)
        checked = 0
        for cluster in picks:
            rec = res.clusters[cluster]
            bricks = res.bricks[
                int(rec["brick_offset"]) : int(rec["brick_offset"]) + int(rec["num_bricks"])
            ]
            base = int(rec["voxel_attribute_offset"]) // stride
            lod = float(rec["lod_error"])
            positions = res.geometry(cluster).positions
            for local in (0, bricks.shape[0] // 2, int(bricks.shape[0]) - 1):
                brick = bricks[local]
                m0 = int(brick["voxel_mask"][0])
                m1 = int(brick["voxel_mask"][1])
                pm0 = int(brick["position_and_max"][0])
                pm1 = int(brick["position_and_max"][1])
                origin, block_max, offsets = D.unpack_brick(m0, m1, pm0, pm1)

                self.assertEqual(int(block_max[0]), (pm0 & 3) + 1)
                self.assertEqual(int(block_max[1]), ((pm0 >> 2) & 3) + 1)
                self.assertEqual(int(block_max[2]), ((pm0 >> 4) & 3) + 1)

                x = (pm0 >> 6) & self.POS_MASK
                y = ((pm0 >> 25) | ((pm1 << 7) & 0xFFFFFFFF)) & self.POS_MASK
                z = (pm1 >> 12) & self.POS_MASK

                def sign(value):
                    # type: (int) -> int
                    return value - (1 << 19) if value & (1 << 18) else value

                hand_origin = np.array([sign(x), sign(y), sign(z)], dtype=np.int32)
                np.testing.assert_array_equal(origin, hand_origin)

                mask64 = (self.reverse32(m0) << 32) | self.reverse32(m1)
                bits = [bit for bit in range(64) if (mask64 >> bit) & 1]
                hand_offsets = np.array(
                    [[bit & 3, (bit >> 2) & 3, (bit >> 4) & 3] for bit in bits], dtype=np.uint8
                )
                np.testing.assert_array_equal(offsets, hand_offsets)

                center = np.array(
                    [
                        (int(hand_origin[0]) + int(hand_offsets[0][0]) + 0.5) * lod,
                        (int(hand_origin[1]) + int(hand_offsets[0][1]) + 0.5) * lod,
                        (int(hand_origin[2]) + int(hand_offsets[0][2]) + 0.5) * lod,
                    ],
                    dtype=np.float32,
                )
                index = int(brick["vertex_offset"]) - base
                np.testing.assert_allclose(
                    positions[index], center, rtol=1e-5, atol=1e-6,
                    err_msg="cluster %d brick %d" % (cluster, local),
                )
                # Re-packing the decoded brick must reproduce the stored words.
                again = self.cpp_pack(
                    (int(origin[0]), int(origin[1]), int(origin[2])),
                    (int(block_max[0]), int(block_max[1]), int(block_max[2])),
                    mask64,
                    int(brick["vertex_offset"]),
                )
                self.assertEqual(again[:4], (m0, m1, pm0, pm1))
                checked += 1
        self.assertEqual(checked, 9)


@unittest.skipUnless(assets_ready(), "test assets are not present")
class PerformanceTest(unittest.TestCase):
    def test_d_all_voxels_decode_budget(self):
        # type: () -> None
        res = fresh("D")
        start = time.perf_counter()
        voxels = 0
        clusters = 0
        for cluster in range(res.cluster_count()):
            if res.is_voxel_cluster(cluster):
                voxels += res.geometry(cluster).vertex_count
                clusters += 1
        elapsed = time.perf_counter() - start
        _record("D geometry: %d voxel clusters, %d voxels" % (clusters, voxels), elapsed)
        self.assertEqual(clusters, 164)
        self.assertEqual(voxels, 198670)
        self.assertEqual(int(res.clusters["num_bricks"].astype(np.int64).sum()), 34897)
        self.assertLess(elapsed, 1.5, "D geometry decode exceeded 1.5 s: %.3f s" % elapsed)

    def test_a_all_mesh_decode_budget(self):
        # type: () -> None
        res = fresh("A")
        mesh = [c for c in range(res.cluster_count()) if not res.is_voxel_cluster(c)]
        tris = int(res.clusters["num_tris"][mesh].astype(np.int64).sum())
        self.assertGreater(tris, 1900000, "A should carry about 1.9 M mesh triangles")
        start = time.perf_counter()
        verts = 0
        for cluster in mesh:
            verts += res.geometry(cluster).vertex_count
        elapsed = time.perf_counter() - start
        _record("A geometry: %d mesh clusters, %d tris" % (len(mesh), tris), elapsed)
        # Every mesh cluster slices the shared position array, so the summed
        # vertex count cannot be smaller than the array it reads from.
        self.assertGreaterEqual(verts, int(res.mesh_positions.shape[0]))
        self.assertEqual(verts, int(res.clusters["num_verts"][mesh].astype(np.int64).sum()))
        self.assertLess(elapsed, 4.0, "A mesh geometry decode exceeded 4 s: %.3f s" % elapsed)

    def test_a_voxels_decode_reasonably(self):
        # type: () -> None
        res = fresh("A")
        voxel_clusters = [c for c in range(res.cluster_count()) if res.is_voxel_cluster(c)]
        start = time.perf_counter()
        voxels = sum(res.geometry(c).vertex_count for c in voxel_clusters)
        elapsed = time.perf_counter() - start
        _record("A geometry: %d voxel clusters, %d voxels" % (len(voxel_clusters), voxels), elapsed)
        self.assertEqual(voxels, 1574331)
        self.assertLess(elapsed, 4.0, "A voxel geometry decode: %.3f s" % elapsed)


class FailurePathTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # type: () -> None
        if not assets_ready():
            raise unittest.SkipTest("test assets are not present")
        cls.sample = ASSETS / FILES["D"]

    def setUp(self):
        # type: () -> None
        self._tmp = tempfile.TemporaryDirectory(prefix="atree_test_")
        self.addCleanup(self._tmp.cleanup)

    def write_tmp(self, data, name):
        # type: (bytes, str) -> Path
        path = Path(self._tmp.name) / name
        path.write_bytes(data)
        return path

    def assert_single_line_ascii(self, error):
        # type: (Exception) -> None
        text = str(error)
        self.assertNotIn("\n", text)
        self.assertNotIn("\r", text)
        self.assertTrue(text)
        for ch in text:
            self.assertLessEqual(ord(ch), 127, "non ASCII in: %r" % text)

    def load_expect_format_error(self, data, name):
        # type: (bytes, str) -> str
        path = self.write_tmp(data, name)
        with self.assertRaises(AtreeFormatError) as caught:
            AtreeResource.load(str(path))
        self.assert_single_line_ascii(caught.exception)
        return str(caught.exception)

    def test_missing_file_is_an_io_error(self):
        # type: () -> None
        with self.assertRaises(AtreeIoError) as caught:
            AtreeResource.load(str(Path(self._tmp.name) / "nope.atree"))
        self.assert_single_line_ascii(caught.exception)

    def test_directory_instead_of_file(self):
        # type: () -> None
        with self.assertRaises(AtreeIoError):
            AtreeResource.load(self._tmp.name)

    def test_truncated_header(self):
        # type: () -> None
        message = self.load_expect_format_error(
            self.sample.read_bytes()[:100], "trunc.atree"
        )
        self.assertIn("too short", message)

    def test_empty_file(self):
        # type: () -> None
        self.load_expect_format_error(b"", "empty.atree")

    def test_bad_magic(self):
        # type: () -> None
        def mutate(raw):
            raw[0:4] = b"XXXX"

        message = self.load_expect_format_error(patched(self.sample, mutate), "magic.atree")
        self.assertIn("magic", message)

    def test_bad_container_version(self):
        # type: () -> None
        def mutate(raw):
            raw[4:8] = (3).to_bytes(4, "little")

        message = self.load_expect_format_error(patched(self.sample, mutate), "cont.atree")
        self.assertIn("container version", message)

    def test_bad_format_version(self):
        # type: () -> None
        def mutate(raw):
            raw[8:12] = (2).to_bytes(4, "little")

        message = self.load_expect_format_error(patched(self.sample, mutate), "fmt.atree")
        self.assertIn("format version", message)

    def test_array_table_contradicts_payload_size(self):
        # type: () -> None
        def mutate(raw):
            raw[16:24] = (12345).to_bytes(8, "little")

        message = self.load_expect_format_error(patched(self.sample, mutate), "size.atree")
        self.assertIn("payload_size", message)

    def test_bogus_tex_coord_count(self):
        # type: () -> None
        def mutate(raw):
            raw[132:136] = (9).to_bytes(4, "little")

        self.load_expect_format_error(patched(self.sample, mutate), "uv.atree")

    def test_short_payload(self):
        # type: () -> None
        raw = self.sample.read_bytes()
        self.load_expect_format_error(raw[: len(raw) - 5000], "short.atree")

    def test_corrupt_lz4_stream(self):
        # type: () -> None
        raw = bytearray(self.sample.read_bytes())
        self.assertEqual(bytes(raw[240:244]), LZ4_FRAME_MAGIC)
        raw[240:244] = b"NOTLZ4"
        message = self.load_expect_format_error(bytes(raw), "corrupt.atree")
        self.assertIn("lz4", message)

    def test_uncompressed_payload_is_accepted(self):
        # type: () -> None
        header, payload = C.read_container(str(self.sample))
        self.assertTrue(header.compressed)
        raw = bytearray(self.sample.read_bytes()[: C.HEADER_SIZE])
        raw[12:16] = (0).to_bytes(4, "little")
        path = self.write_tmp(bytes(raw) + payload.tobytes(), "raw.atree")
        res = AtreeResource.load(str(path))
        self.assertFalse(res.compressed)
        self.assertEqual(res.node_count(), 291)
        self.assertEqual(res.cluster_count(), 167)
        reference = loaded("D")
        self.assertEqual(res.geometry(0).vertex_count, reference.geometry(0).vertex_count)
        np.testing.assert_array_equal(
            res.geometry(0).positions, reference.geometry(0).positions
        )
        self.assertEqual(res.material_names, reference.material_names)

    def test_error_types_share_a_base(self):
        # type: () -> None
        self.assertTrue(issubclass(AtreeFormatError, AtreeError))
        self.assertTrue(issubclass(AtreeIoError, AtreeError))
        self.assertTrue(issubclass(AtreeError, Exception))
        self.assertEqual(str(AtreeError("line\nbreak")), "line break")
        self.assertEqual(str(AtreeError("unicode " + chr(0xE9) + " stays")), "unicode stays")


class DepsTest(unittest.TestCase):
    def test_assets_dir_is_discovered_not_hardcoded(self):
        # type: () -> None
        path = _deps.assets_dir()
        self.assertTrue(str(path).endswith(os.path.join("assets", "yoshino_cherry_01")))
        self.assertTrue(path.is_dir())
        for name in FILES.values():
            self.assertTrue((path / name).is_file(), name)

    def test_assets_dir_honours_the_environment(self):
        # type: () -> None
        keep = os.environ.get("ATREEVIEWER_ASSETS")
        os.environ["ATREEVIEWER_ASSETS"] = "Z:/somewhere/else"
        try:
            # assets_dir returns a Path, so compare resolved forms.
            self.assertEqual(Path(_deps.assets_dir()), Path("Z:/somewhere/else"))
        finally:
            if keep is None:
                os.environ.pop("ATREEVIEWER_ASSETS", None)
            else:
                os.environ["ATREEVIEWER_ASSETS"] = keep

    def test_lz4_is_importable(self):
        # type: () -> None
        frame = _deps.ensure_lz4()
        self.assertTrue(hasattr(frame, "decompress"))
        self.assertTrue(_deps.lz4_available())

    def test_pydeps_candidates_are_ancestors(self):
        # type: () -> None
        dirs = [str(p) for p in _deps.pydeps_dirs()]
        self.assertTrue(any(d.endswith(os.path.join("cache", "pydeps")) for d in dirs), dirs)

    def test_find_assets(self):
        # type: () -> None
        names = [p.name for p in find_assets()]
        self.assertEqual(len(names), 4)
        self.assertTrue(all(n.endswith(".atree") for n in names))


@unittest.skipUnless(assets_ready(), "test assets are not present")
class MaterialsTest(unittest.TestCase):
    def test_defaults_and_validation(self):
        # type: () -> None
        params = MaterialParams()
        self.assertEqual(params.alpha_clip, DEFAULT_ALPHA_CLIP)
        self.assertIsNone(params.base_color_map_path)
        self.assertIsNone(params.normal_map_path)
        self.assertEqual(params.map_path("base_color"), None)
        with self.assertRaises(AtreeFormatError):
            params.alpha_clip = 1.5
        with self.assertRaises(AtreeFormatError):
            params.alpha_clip = -0.1
        with self.assertRaises(AtreeFormatError):
            params.alpha_clip = "wide"
        with self.assertRaises(AtreeFormatError):
            MaterialParams(base_color_map_path="bad\x01name.tga")
        with self.assertRaises(AtreeFormatError):
            params.set_map_path("roughness", "x.tga")
        with self.assertRaises(AtreeFormatError):
            MaterialParams.from_dict(["not", "a", "dict"])

    def test_table_roundtrip_and_windows_paths(self):
        # type: () -> None
        res = loaded("D")
        table = MaterialTable.from_resource(res)
        self.assertEqual(len(table), 2)
        self.assertEqual(table.names, res.material_names)
        self.assertEqual(table.short_names(), ["TwoSided_Material", "Tileable_Material"])
        windows = "C:\\assets\\Material\\Wood_Tile_01.TGA"
        table.set_map(0, "base_color", windows)
        table.set_map(0, "normal", windows)
        table.set_alpha_clip(0, 0.25)
        clone = MaterialTable.from_dict(json.loads(json.dumps(table.to_dict())))
        self.assertEqual(clone, table)
        self.assertEqual(clone.base_color_map_path(0), windows)
        self.assertEqual(clone.normal_map_path(0), windows)
        self.assertEqual(clone.alpha_clip(0), 0.25)
        self.assertEqual(clone.alpha_clip(1), DEFAULT_ALPHA_CLIP)
        self.assertIsNone(clone.base_color_map_path(1))
        with self.assertRaises(AtreeFormatError):
            table.params(9)
        with self.assertRaises(AtreeFormatError):
            table.set_map(-1, "base_color", "x.tga")

    def test_preset_file_is_ascii_and_roundtrips(self):
        # type: () -> None
        res = loaded("D")
        table = MaterialTable.from_resource(res)
        table.set_map(1, "normal", "Material\\Stone_Normal.TGA")
        table.set_map(1, "base_color", "C:\\Temp\\Stone Base Color.TGA")
        table.set_alpha_clip(1, 0.75)
        with tempfile.TemporaryDirectory(prefix="atree_preset_") as tmp:
            path = Path(tmp) / "m.json"
            written = table.save_preset(path)
            self.assertEqual(Path(written), path)
            raw = path.read_bytes()
            for byte in raw:
                self.assertLessEqual(byte, 127, "preset byte %d is not ASCII" % byte)
            self.assertIn(b"Stone_Normal.TGA", raw)
            self.assertIn(b"TwoSided_Material", raw)
            reloaded = MaterialTable.load_preset(path)
            self.assertEqual(reloaded, table)
            self.assertEqual(reloaded.names, table.names)
            self.assertEqual(reloaded.base_color_map_path(1), "C:\\Temp\\Stone Base Color.TGA")
            self.assertEqual(reloaded.alpha_clip(1), 0.75)

    def test_bad_preset_rejected(self):
        # type: () -> None
        with tempfile.TemporaryDirectory(prefix="atree_preset_") as tmp:
            path = Path(tmp) / "bad.json"
            path.write_text("not json at all", encoding="ascii")
            with self.assertRaises(AtreeFormatError):
                MaterialTable.load_preset(path)
            path.write_text(
                json.dumps({"atreeviewer_material_preset": 99, "materials": []}),
                encoding="ascii",
            )
            with self.assertRaises(AtreeFormatError):
                MaterialTable.load_preset(path)
            with self.assertRaises(AtreeIoError):
                MaterialTable.load_preset(Path(tmp) / "missing.json")

    def test_normal_map_convention(self):
        # type: () -> None
        np.testing.assert_allclose(M.normal_from_rg([0.0, 0.0]), [0.0, 0.0, 1.0], atol=1e-6)
        out = M.normal_from_rg([[0.6, 0.0], [0.0, -0.8]])
        self.assertEqual(out.shape, (2, 3))
        self.assertEqual(out.dtype, np.dtype("float32"))
        np.testing.assert_allclose(out[0, :2], [0.6, 0.0])
        np.testing.assert_allclose(out[0, 2], 0.8, atol=1e-6)
        np.testing.assert_allclose(out[1, 2], 0.6, atol=1e-6)
        np.testing.assert_allclose(np.linalg.norm(out, axis=1), [1.0, 1.0], atol=1e-6)
        # Z is rebuilt from XY, so a longer XY pair clamps Z to zero.
        clamped = M.normal_from_rg([[1.4, 0.0]])
        self.assertLessEqual(abs(float(clamped[0, 2])), 1e-6)
        np.testing.assert_allclose(M.normal_z_from_xy([0.0, 0.6], [0.0, 0.0]), [1.0, 0.8], atol=1e-6)
        with self.assertRaises(AtreeFormatError):
            M.normal_from_rg(np.zeros((3, 2), dtype=np.float32).T)

    def test_rgba_helper(self):
        # type: () -> None
        np.testing.assert_allclose(
            M.rgba_to_float32([255, 0, 128, 255]), [1.0, 0.0, 128 / 255.0, 1.0], rtol=1e-6
        )

    def test_params_copy_and_repr(self):
        # type: () -> None
        params = MaterialParams("a.tga", "b.tga", 0.5)
        clone = params.copy()
        self.assertEqual(clone, params)
        clone.alpha_clip = 0.9
        self.assertEqual(params.alpha_clip, 0.5)
        self.assertIn("a.tga", repr(params))


@unittest.skipUnless(assets_ready(), "test assets are not present")
class CameraTest(unittest.TestCase):
    def test_fit_uses_resource_bounds(self):
        # type: () -> None
        res = loaded("D")
        cam = OrbitCamera()
        returned = cam.fit(res.bounds)
        self.assertIs(returned, cam)
        expected = (res.bounds_min.astype(np.float64) + res.bounds_max.astype(np.float64)) / 2.0
        np.testing.assert_allclose(cam.target, expected, rtol=1e-5)
        diagonal = float(np.linalg.norm(res.bounds_max - res.bounds_min))
        self.assertAlmostEqual(cam.distance, diagonal * 1.7, places=3)
        cam.fit((res.bounds_min, res.bounds_max))
        np.testing.assert_allclose(cam.target, expected, rtol=1e-5)
        cam.fit(np.concatenate([res.bounds_min, res.bounds_max]))
        np.testing.assert_allclose(cam.target, expected, rtol=1e-5)
        geo = res.geometry(0)
        cam.fit(geo.bounds)
        self.assertTrue(bool(np.all(np.isfinite(cam.target))))
        with self.assertRaises(AtreeFormatError):
            cam.fit(np.zeros((3, 3), dtype=np.float32))

    def test_up_axis_is_y(self):
        # type: () -> None
        cam = OrbitCamera()
        np.testing.assert_allclose(cam.up, [0.0, 1.0, 0.0])
        cam.set_up([0.0, 0.0, 2.0])
        np.testing.assert_allclose(cam.up, [0.0, 0.0, 1.0])
        with self.assertRaises(AtreeFormatError):
            cam.set_up([float("nan"), 0.0, 0.0])

    def test_wheel_zoom_direction(self):
        # type: () -> None
        cam = OrbitCamera()
        cam.distance = 10.0
        cam.zoom(1)
        self.assertLess(cam.distance, 10.0)
        self.assertAlmostEqual(cam.distance, 9.0, places=9)
        cam.zoom(-1)
        self.assertGreater(cam.distance, 9.0)
        self.assertAlmostEqual(cam.distance, 9.9, places=6)
        cam.distance = 1.0
        for _ in range(4000):
            cam.zoom(1)
        self.assertGreaterEqual(cam.distance, 1e-5)
        cam.distance = 1.0
        for _ in range(4000):
            cam.zoom(-1)
        self.assertLessEqual(cam.distance, 1e7)

    def test_rotate_and_pan_change_state(self):
        # type: () -> None
        res = loaded("D")
        cam = OrbitCamera()
        cam.fit(res.bounds)
        yaw0, pitch0, distance0, target0 = cam.yaw, cam.pitch, cam.distance, cam.target.copy()
        cam.rotate(120.0, -40.0)
        self.assertAlmostEqual(cam.yaw, yaw0 + 1.2, places=9)
        self.assertAlmostEqual(cam.pitch, pitch0 - 0.4, places=9)
        cam.pan(200.0, 50.0)
        self.assertFalse(bool(np.allclose(cam.target, target0)))
        self.assertEqual(cam.distance, distance0)
        self.assertNotEqual(float(np.linalg.norm(cam.target - target0)), 0.0)
        for _ in range(400):
            cam.rotate(0.0, 100.0)
        self.assertLessEqual(cam.pitch, 1.45)
        for _ in range(400):
            cam.rotate(0.0, -100.0)
        self.assertGreaterEqual(cam.pitch, -1.45)
        moved = cam.target.copy()
        cam.pan(0.0, 0.0)
        np.testing.assert_allclose(cam.target, moved)

    def test_view_matrix_maps_target_to_minus_z(self):
        # type: () -> None
        res = loaded("D")
        cam = OrbitCamera()
        cam.fit(res.bounds)
        view = cam.view_matrix()
        self.assertEqual(view.dtype, np.dtype("float32"))
        self.assertEqual(view.shape, (4, 4))
        np.testing.assert_allclose(view[3], [0.0, 0.0, 0.0, 1.0], atol=1e-6)
        double = view.astype(np.float64)
        mapped = double @ np.append(cam.target, 1.0)
        np.testing.assert_allclose(mapped[:2], [0.0, 0.0], atol=1e-3)
        self.assertAlmostEqual(float(mapped[2]), -cam.distance, places=2)
        eye = double @ np.append(cam.eye, 1.0)
        np.testing.assert_allclose(eye[:3], [0.0, 0.0, 0.0], atol=1e-2)
        linear = double[:3, :3]
        np.testing.assert_allclose(linear @ linear.T, np.eye(3), atol=1e-5)
        self.assertAlmostEqual(abs(float(np.linalg.det(linear))), 1.0, places=4)

    def test_camera_basis_helpers(self):
        # type: () -> None
        cam = OrbitCamera()
        cam.fit(loaded("D").bounds)
        self.assertEqual(cam.forward().shape, (3,))
        self.assertAlmostEqual(float(np.linalg.norm(cam.forward())), 1.0, places=9)
        self.assertAlmostEqual(float(np.linalg.norm(cam.right())), 1.0, places=9)
        self.assertAlmostEqual(float(np.linalg.norm(cam.eye_dir())), 1.0, places=9)
        np.testing.assert_allclose(cam.forward(), -cam.eye_dir(), atol=1e-12)
        self.assertEqual(cam.eye.shape, (3,))
        self.assertAlmostEqual(float(np.linalg.norm(cam.eye - cam.target)), cam.distance, places=6)

    def test_state_serialisation(self):
        # type: () -> None
        cam = OrbitCamera()
        cam.fit(loaded("D").bounds)
        cam.rotate(10, 20)
        state = cam.to_dict()
        text = json.dumps(state)
        self.assertTrue(all(ord(ch) < 128 for ch in text))
        other = OrbitCamera()
        other.apply_dict(json.loads(text))
        self.assertAlmostEqual(other.distance, cam.distance, places=9)
        self.assertAlmostEqual(other.yaw, cam.yaw, places=9)
        self.assertAlmostEqual(other.pitch, cam.pitch, places=9)
        np.testing.assert_allclose(other.target, cam.target)
        np.testing.assert_allclose(other.view_matrix(), cam.view_matrix(), atol=1e-6)

    def test_node_transform_matches_instance_rows(self):
        # type: () -> None
        res = loaded("D")
        leaf = next(n for n in range(res.node_count()) if res.is_leaf(n))
        instance = res.node_instance(leaf)
        matrix = res.node_transform(leaf)
        np.testing.assert_allclose(matrix[:3, :], res.instances["transform"][instance])
        np.testing.assert_allclose(matrix[3], [0.0, 0.0, 0.0, 1.0])
        self.assertEqual(matrix.dtype, np.dtype("float32"))
        self.assertEqual(matrix.shape, (4, 4))


class HygieneTest(unittest.TestCase):
    """Rules that hold without loading any asset."""

    def owned_files(self):
        # type: () -> list
        root = ROOT / "atreeviewer"
        files = [p for p in sorted(root.glob("**/*.py")) if p.parent.name == "core"]
        for extra in (root / "_deps.py", root / "__init__.py"):
            if extra.is_file():
                files.append(extra)
        return files

    def test_core_files_exist(self):
        # type: () -> None
        names = {p.name for p in self.owned_files()}
        for expected in (
            "__init__.py",
            "container.py",
            "resource.py",
            "decode.py",
            "model.py",
            "materials.py",
            "camera.py",
            "errors.py",
        ):
            self.assertIn(expected, names)
        self.assertGreaterEqual(len(self.owned_files()), 8)

    def test_all_owned_sources_are_ascii(self):
        # type: () -> None
        targets = self.owned_files() + [Path(__file__)]
        targets += [
            doc for doc in sorted((ROOT / "docs").glob("*.md")) if doc.is_file()
        ]
        for path in targets:
            raw = path.read_bytes()
            bad = [index for index, byte in enumerate(raw) if byte > 127]
            if bad:
                self.fail(
                    "%s holds %d non ASCII bytes, first at offset %d"
                    % (path.name, len(bad), bad[0])
                )
            raw.decode("ascii")

    def test_every_module_uses_future_annotations(self):
        # type: () -> None
        for path in self.owned_files():
            text = path.read_text(encoding="ascii")
            self.assertIn(
                "from __future__ import annotations", text, path.name
            )

    def test_core_never_imports_qt_or_wgpu(self):
        # type: () -> None
        banned = {"PySide6", "PyQt5", "PyQt6", "qtpy", "wgpu", "rendercanvas", "lz4"}
        for path in self.owned_files():
            tree = ast.parse(path.read_text(encoding="ascii"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    roots = [alias.name.split(".")[0] for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    roots = [(node.module or "").split(".")[0]]
                else:
                    continue
                for module_root in roots:
                    self.assertNotIn(
                        module_root,
                        banned,
                        "%s imports %s at the module level" % (path.name, module_root),
                    )
        # lz4 must only be reachable through the _deps bootstrap.
        from atreeviewer._deps import ensure_lz4

        self.assertTrue(hasattr(ensure_lz4(), "decompress"))

    def test_lz4_is_only_reachable_through_the_bootstrap(self):
        # type: () -> None
        for path in self.owned_files():
            text = path.read_text(encoding="ascii")
            self.assertNotIn("import lz4", text, "%s imports lz4 directly" % path.name)
        container = (ROOT / "atreeviewer" / "core" / "container.py").read_text(encoding="ascii")
        self.assertIn("from .._deps import ensure_lz4", container)
        self.assertIn("frame.decompress(tail)", container)

    def test_no_python_311_only_syntax(self):
        # type: () -> None
        # Parsing with feature_version=(3, 10) rejects the grammar additions of
        # 3.11 and 3.12 (except*, PEP 695 type parameters) while still accepting
        # everything the 3.10 baseline allows.
        for path in self.owned_files() + [Path(__file__)]:
            text = path.read_text(encoding="ascii")
            try:
                tree = ast.parse(text, filename=str(path), feature_version=(3, 10))
            except SyntaxError as exc:
                self.fail("%s is not 3.10 parsable: %s" % (path.name, exc))
            for node in ast.walk(tree):
                try_star = getattr(ast, "TryStar", None)
                if try_star is not None:
                    self.assertNotIsInstance(node, try_star, "%s uses except star" % path.name)
        for path in self.owned_files():
            text = path.read_text(encoding="ascii")
            for token in ("tomllib", "StrEnum", "TaskGroup", "typing.Self", "ExceptionGroup"):
                self.assertNotIn(token, text, "%s references %s" % (path.name, token))

    def test_package_imports_with_qt_absent(self):
        # type: () -> None
        code = (
            "import sys\n"
            "for name in ('PySide6', 'wgpu', 'rendercanvas', 'PySide6.QtCore'):\n"
            "    sys.modules[name] = None\n"
            "import atreeviewer\n"
            "import atreeviewer.core as core\n"
            "from atreeviewer.core.resource import AtreeResource\n"
            "print('OK', atreeviewer.__version__, core.__name__)\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(ROOT),
            env=dict(os.environ, PYTHONPATH=str(ROOT)),
            capture_output=True,
            timeout=120,
        )
        self.assertEqual(
            result.returncode, 0, result.stderr.decode("ascii", "replace")
        )
        self.assertIn(b"OK", result.stdout)

    def test_no_absolute_asset_paths_in_sources(self):
        # type: () -> None
        needle = "yoshino_cherry_01"
        offenders = []
        for path in self.owned_files():
            text = path.read_text(encoding="ascii")
            for line in text.splitlines():
                if needle in line and (":\\\\" in line or "C:/" in line.lower()):
                    offenders.append("%s: %s" % (path.name, line.strip()))
        self.assertEqual(offenders, [])


def main():
    # type: () -> int
    start = time.perf_counter()
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    elapsed = time.perf_counter() - start
    print("")
    print("measured steps:")
    for label, seconds in sorted(_TIMINGS, key=lambda item: -item[1]):
        print("  %-48s %8.3f s" % (label, seconds))
    print("total test wall time: %.2f s" % elapsed)
    if elapsed >= 15.0:
        print("FAIL: the core suite must stay under 15 s")
        return 1
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
