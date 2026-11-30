"""Tests for the .atree container, decoder and data model (owner: dev1).

Run directly, no pytest needed::

    python tests/test_core_format.py

Assertions run against the shipped assets resolved through
``atreeviewer._deps.assets_dir`` plus hand computed bit level expectations. The
shipped files carry no tangents, one UV set and no vertex colors, so the
attribute combinations the viewer has to survive come from dev4's synthetic
asset writer in ``tests/fixtures``, which is consumed here as a black box.
"""

from __future__ import annotations

import ast
import dataclasses
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
FIXTURES_DIR = ROOT / "tests" / "fixtures"
if str(FIXTURES_DIR) not in sys.path:
    sys.path.insert(0, str(FIXTURES_DIR))

import numpy as np  # noqa: E402

from atreeviewer import _deps  # noqa: E402
from atreeviewer.core import container as C  # noqa: E402
from atreeviewer.core.container import K_INVALID_INDEX  # noqa: E402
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
from atreeviewer.core.model import (  # noqa: E402
    Geometry,
    HierarchyIndex,
    RepresentationId,
    transform_positions,
)
from atreeviewer.core.resource import (  # noqa: E402
    AtreeResource,
    find_assets,
    representation_dict,
)

ASSETS = _deps.assets_dir()
FILES = {
    "A": "Tree_Yoshino_Cherry_01_A.atree",
    "B": "Tree_Yoshino_Cherry_01_B.atree",
    "C": "Tree_Yoshino_Cherry_01_C.atree",
    "D": "Tree_Yoshino_Cherry_01_D.atree",
}

# The node summary keys are viewer contract: adding a key is allowed, renaming or
# dropping one breaks the UI inspector and the CLI describe output.
NODE_SUMMARY_KEYS = {
    "node",
    "leaf",
    "child0",
    "child1",
    "instance",
    "part",
    "mesh_cluster",
    "voxel_clusters",
    "voxel_levels",
    "mip_level",
    "lod_error",
    "parent_lod_error",
    "bounds",
    "lod_sphere",
    "representations",
    "representation_labels",
    "default_representation",
    "space",
}

# The cluster summary follows the sibling key set rule of contract 10.6. Two of
# the counts are easy to confuse, so they are pinned by name here: ``elements`` is
# the length of ``Geometry.element_material``, one entry per triangle for a mesh
# cluster and one entry per 4x4x4 brick for a voxel cluster (contract 3 and
# 10.12), so it is NOT the voxel count. ``material_runs`` is the number of
# ``material_ranges`` records of the cluster; ``materials`` is the deduplicated id
# list those runs reference.
CLUSTER_SUMMARY_KEYS = {
    "cluster",
    "node",
    "label",
    "kind",
    "space",
    "lod_error",
    "vertices",
    "triangles",
    "indices",
    "voxels",
    "bricks",
    "elements",
    "attribute_stride",
    "owner_node",
    "owner_instance",
    "materials",
    "material_runs",
    "material_names",
    "has_tangents",
    "has_vertex_colors",
    "has_colors",
    "num_tex_coords",
    "uv_scale",
    "uv_bias",
}

REPRESENTATION_KEYS = {
    "node",
    "cluster",
    "kind",
    "label",
    "lod_error",
    "is_voxel",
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

# Wall clock ceiling for this module, from the stage 2 acceptance criteria. It is a
# hard assertion in main(), because a core suite nobody waits for never gets run.
SUITE_BUDGET_SECONDS = 10.0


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


def synth():
    # type: () -> object
    """``(synth_assets, synth_atree)`` from dev4's fixture writer, or ``None``.

    The shipped assets have no tangents, one UV set and no vertex colors, so the
    attribute matrix and the hierarchy edge cases are only reachable through the
    synthetic writer. It is consumed as a black box and never modified here.
    """
    try:
        import synth_assets
        import synth_atree
    except ImportError:
        return None
    return synth_assets, synth_atree


SYNTH = synth()
NeedsSynth = unittest.skipIf(SYNTH is None, "synthetic asset writer is not present")


def write_combo_asset(synth_assets, synth_atree, directory, num_tex_coords, has_tangents,
                      has_vertex_colors, compress=True):
    # type: (object, object, Path, int, bool, bool, bool) -> object
    """One leaf with a mesh and two part voxel levels, in a given attribute mix.

    Returns ``(path, builder)``. Four UV sets, zero UV sets, missing tangents and
    missing vertex colors are the combinations the shipped files never show.
    """
    builder = synth_atree.AtreeBuilder(
        num_tex_coords=num_tex_coords,
        has_tangents=has_tangents,
        has_vertex_colors=has_vertex_colors,
    )
    builder.add_material("MAT_PROBE_BARK")
    builder.add_material("MAT_PROBE_TWOSIDED_LEAF")
    mesh = builder.add_mesh_cluster(
        synth_atree.MeshSpec(
            synth_assets.CUBE_POSITIONS,
            synth_assets.CUBE_TRIANGLES,
            [0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 0],
            part_index=0,
        )
    )
    levels = [
        builder.add_voxel_cluster(
            synth_atree.VoxelSpec(0.5, synth_assets.pattern_bricks(2, 2, 0)), space="part"
        ),
        builder.add_voxel_cluster(
            synth_atree.VoxelSpec(0.125, synth_assets.pattern_bricks(3, 2, 2)), space="part"
        ),
    ]
    part = builder.add_part(mesh, levels)
    instance = builder.add_instance(
        part, synth_assets.make_transform(np.eye(3), (1.0, 2.0, 1.0), (0.5, 0.0, -0.25))
    )
    points = builder.world_positions(mesh)
    node = builder.add_node(
        instance_index=np.uint32(instance),
        mesh_cluster_index=np.uint32(mesh),
        voxel_clusters=list(levels),
        bounds_min=points.min(axis=0),
        bounds_max=points.max(axis=0),
        lod_sphere=np.array([0.0, 0.0, 0.0, 1.2], dtype=np.float32),
        lod_error=np.float32(0.5),
        parent_lod_error=np.float32(2.0),
        mip_level=np.uint32(0),
    )
    path = Path(directory) / ("combo_uv%d_t%d_c%d.atree" % (
        num_tex_coords, int(has_tangents), int(has_vertex_colors)))
    manifest = builder.write(str(path), compress=compress)
    manifest["node"] = int(node)
    manifest["mesh"] = int(mesh)
    manifest["levels"] = [int(v) for v in levels]
    return path, manifest


def write_rules_asset(synth_assets, synth_atree, directory, compress=False):
    # type: (object, object, Path, bool) -> object
    """A tree holding every ``default_representation`` case at once.

    Node 0 is a branch with one assembly proxy, node 1 a branch with no geometry,
    node 2 a leaf owning a mesh plus two voxel levels, node 3 a leaf with voxel
    levels only and node 4 a leaf with nothing. Returns ``(path, ids)``.
    """
    builder = synth_atree.AtreeBuilder(
        num_tex_coords=1, has_tangents=False, has_vertex_colors=False
    )
    builder.add_material("MAT_RULES")
    mesh = builder.add_mesh_cluster(
        synth_atree.MeshSpec(
            synth_assets.TETRA_POSITIONS,
            synth_assets.TETRA_TRIANGLES,
            [0, 0, 0, 0],
            part_index=0,
        )
    )
    fine = builder.add_voxel_cluster(
        synth_atree.VoxelSpec(0.1, synth_assets.pattern_bricks(1, 1, 1)), space="part"
    )
    coarse = builder.add_voxel_cluster(
        synth_atree.VoxelSpec(0.8, synth_assets.pattern_bricks(1, 1, 4)), space="part"
    )
    proxy = builder.add_voxel_cluster(
        synth_atree.VoxelSpec(2.0, synth_assets.pattern_bricks(1, 1, 5)), space="assembly"
    )
    part = builder.add_part(mesh, [coarse, fine])
    instance = builder.add_instance(
        part, synth_assets.make_transform(np.eye(3), (1.0, 1.0, 1.0), (0.0, 0.0, 0.0))
    )
    points = builder.world_positions(mesh)
    box = {"bounds_min": points.min(axis=0), "bounds_max": points.max(axis=0)}
    root = builder.add_node(
        child0=np.uint32(1),
        child1=np.uint32(4),
        voxel_clusters=[proxy],
        lod_error=np.float32(2.0),
        parent_lod_error=np.float32(1e10),
        **box
    )
    bare = builder.add_node(
        child0=np.uint32(2),
        child1=np.uint32(3),
        lod_error=np.float32(0.8),
        parent_lod_error=np.float32(2.0),
        **box
    )
    mesh_leaf = builder.add_node(
        instance_index=np.uint32(instance),
        mesh_cluster_index=np.uint32(mesh),
        voxel_clusters=[coarse, fine],
        lod_error=np.float32(0.8),
        parent_lod_error=np.float32(0.8),
        **box
    )
    voxel_leaf = builder.add_node(
        instance_index=np.uint32(instance),
        voxel_clusters=[coarse, fine],
        lod_error=np.float32(0.8),
        parent_lod_error=np.float32(0.8),
        **box
    )
    empty_leaf = builder.add_node(
        lod_error=np.float32(0.0), parent_lod_error=np.float32(0.8), **box
    )
    path = Path(directory) / "default_rules.atree"
    builder.write(str(path), compress=compress)
    ids = {
        "root": root,
        "bare": bare,
        "mesh_leaf": mesh_leaf,
        "voxel_leaf": voxel_leaf,
        "empty_leaf": empty_leaf,
        "mesh": mesh,
        "coarse": coarse,
        "fine": fine,
        "proxy": proxy,
    }
    return path, ids


@unittest.skipUnless(assets_ready(), "test assets are not present")
def cluster_has_brick(res, cluster, brick_row):
    # type: (AtreeResource, int, int) -> bool
    """True when one global brick row falls inside the cluster's packed brick span.

    The brick array is shared by every cluster of the resource, so a per cluster
    check has to translate the cluster's ``brick_offset`` first; reading the table
    directly is the only way to know which rows a cluster owns.
    """
    rec = res.clusters[cluster]
    start = int(rec["brick_offset"])
    return start <= int(brick_row) < start + int(rec["num_bricks"])


def cluster_material_ranges(res, cluster):
    # type: (AtreeResource, int) -> np.ndarray
    """The material_ranges rows one cluster owns, read from the public views.

    ``cluster_summary`` reports the deduplicated ids and, since this round, the run
    count. The run records are only reachable through the array views, and they are
    the independent witness for the element count: contract 3 requires the ranges
    of a cluster to tile its element column exactly, so summing ``num_elements``
    must reproduce ``elements`` in the units of the representation (triangles for a
    mesh, bricks for a voxel).
    """
    rec = res.clusters[cluster]
    first = int(rec["first_material_range"])
    count = int(rec["num_material_ranges"])
    return res.material_ranges[first : first + count]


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
        # Every leaf of every asset is checked, with the instance matrix applied to a
        # slice of the cluster's own vertices. Slicing happens before the transform,
        # which is what keeps this affordable: transforming a whole cluster once per
        # leaf measured 5.0 s on the 1.9 million triangle asset, more than half the
        # wall clock budget of the whole core suite, for no extra guarantee.
        for key in FILES:
            res = loaded(key)
            lo = res.bounds_min.astype(np.float64)
            hi = res.bounds_max.astype(np.float64)
            slack = 0.02 * np.maximum(hi - lo, 1e-6)
            checked = 0
            for node in range(res.node_count()):
                if not res.is_leaf(node):
                    continue
                mesh = res.node_mesh_cluster(node)
                if mesh is None:
                    continue
                geo = res.geometry(mesh)
                step = max(1, geo.vertex_count // 2000)
                placed = transform_positions(
                    geo.positions[::step], res.node_transform(node)
                ).astype(np.float64)
                self.assertTrue(bool(np.all(placed >= lo - slack)), "%s node %d low" % (key, node))
                self.assertTrue(bool(np.all(placed <= hi + slack)), "%s node %d high" % (key, node))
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


class RepresentationApiTest(unittest.TestCase):
    """The RepresentationId shape consumers are allowed to depend on.

    The contract freezes this to attribute access on purpose: a renderer or a CLI
    that unpacks the record positionally breaks the moment a field is appended.
    """

    def test_field_order_defaults_and_positional_compatibility(self):
        # type: () -> None
        plain = RepresentationId(3, 7, "voxel", "node 3 voxel LOD 0 (0.5000)")
        self.assertEqual(plain.node, 3)
        self.assertEqual(plain.cluster, 7)
        self.assertEqual(plain.kind, "voxel")
        self.assertEqual(plain.label, "node 3 voxel LOD 0 (0.5000)")
        self.assertEqual(plain.lod_error, 0.0)
        self.assertTrue(plain.is_voxel)
        filled = RepresentationId(3, 7, "mesh", "label", 0.25)
        self.assertEqual(filled.lod_error, 0.25)
        self.assertFalse(filled.is_voxel)
        self.assertEqual(
            filled, RepresentationId(node=3, cluster=7, kind="mesh", label="label", lod_error=0.25)
        )

    def test_stays_a_record_not_a_sequence(self):
        # type: () -> None
        rep = RepresentationId(1, 2, "mesh", "label", 0.0)
        self.assertFalse(hasattr(rep, "__iter__"))
        with self.assertRaises(TypeError):
            list(rep)
        with self.assertRaises(TypeError):
            node, cluster, kind, label, error = rep
        with self.assertRaises(Exception):
            rep.node = 9
        self.assertEqual(len({rep, RepresentationId(1, 2, "mesh", "label", 0.0)}), 1)

    def test_representation_dict_is_the_shared_serialisation(self):
        # type: () -> None
        rep = RepresentationId(1, 2, "voxel", "l", 0.5)
        data = representation_dict(rep)
        self.assertEqual(set(data), REPRESENTATION_KEYS)
        self.assertIs(type(data["node"]), int)
        self.assertIs(type(data["lod_error"]), float)
        self.assertIs(type(data["is_voxel"]), bool)
        self.assertEqual(json.loads(json.dumps(data))["label"], "l")
        self.assertIsNone(representation_dict(None))


@unittest.skipUnless(assets_ready(), "test assets are not present")
class DefaultRepresentationTest(unittest.TestCase):
    """The one place the viewer decides what a node shows first."""

    def test_rule_over_every_node_of_the_shipped_assets(self):
        # type: () -> None
        for key in ("C", "D"):
            res = loaded(key)
            for node in range(res.node_count()):
                reps = res.representations(node)
                chosen = res.default_representation(node)
                self.assertIsNotNone(chosen, "%s node %d has no representation" % (key, node))
                self.assertIn(chosen, reps, "%s node %d default is not one of its reps" % (key, node))
                voxels = [rep for rep in reps if rep.kind == "voxel"]
                if not res.is_leaf(node):
                    self.assertEqual(chosen.cluster, voxels[0].cluster, "%s node %d" % (key, node))
                    self.assertEqual(chosen.lod_error, max(r.lod_error for r in voxels))
                elif res.node_mesh_cluster(node) is not None:
                    self.assertEqual(chosen.kind, "mesh", "%s node %d" % (key, node))
                    self.assertEqual(chosen.cluster, res.node_mesh_cluster(node))
                    self.assertEqual(chosen.lod_error, 0.0)
                else:
                    self.assertEqual(chosen.cluster, voxels[-1].cluster, "%s node %d" % (key, node))
                    self.assertEqual(chosen.lod_error, min(r.lod_error for r in voxels))

    def test_out_of_range_nodes_are_refused(self):
        # type: () -> None
        res = loaded("D")
        for node in (-1, res.node_count(), res.node_count() + 25):
            with self.assertRaises(AtreeFormatError):
                res.default_representation(node)
            with self.assertRaises(AtreeFormatError):
                res.node_summary(node)

    def test_lod_error_of_every_representation_matches_its_cluster(self):
        # type: () -> None
        res = loaded("D")
        for node in range(res.node_count()):
            for rep in res.representations(node):
                stored = float(res.clusters["lod_error"][rep.cluster])
                if rep.kind == "voxel":
                    self.assertEqual(rep.lod_error, stored, rep.label)
                    self.assertIn("%.4f" % stored, rep.label)
                else:
                    self.assertEqual(rep.lod_error, 0.0, rep.label)
                    self.assertEqual(stored, 0.0, rep.label)


@unittest.skipUnless(assets_ready(), "test assets are not present")
class SummaryContractTest(unittest.TestCase):
    """node_summary and cluster_summary are shared by the UI and the CLI."""

    def test_node_summary_fields_and_values(self):
        # type: () -> None
        res = loaded("D")
        for node in range(res.node_count()):
            data = res.node_summary(node)
            self.assertEqual(set(data), NODE_SUMMARY_KEYS)
            text = json.dumps(data, sort_keys=True)
            self.assertTrue(text.isascii(), "node summary is not ASCII")
            self.assertEqual(data["node"], node)
            self.assertEqual(data["leaf"], res.is_leaf(node))
            self.assertEqual(data["voxel_clusters"], res.node_voxel_clusters(node))
            self.assertEqual(data["voxel_levels"], len(data["voxel_clusters"]))
            self.assertEqual(data["mesh_cluster"], res.node_mesh_cluster(node))
            self.assertEqual(data["instance"], res.node_instance(node))
            self.assertEqual(data["representations"], len(res.representations(node)))
            self.assertEqual(
                data["representation_labels"], [rep.label for rep in res.representations(node)]
            )
            self.assertEqual(
                data["default_representation"],
                representation_dict(res.default_representation(node)),
            )
            children = res.node_children(node)
            self.assertEqual(data["child0"], children[0] if children else None)
            self.assertEqual(data["child1"], children[1] if len(children) > 1 else None)
            if data["instance"] is None:
                self.assertIsNone(data["part"])
            else:
                self.assertEqual(
                    data["part"], int(res.instances["part_index"][data["instance"]])
                )
            if data["default_representation"] is None:
                self.assertIsNone(data["space"])
            else:
                self.assertEqual(
                    data["space"],
                    res.cluster_space(data["default_representation"]["cluster"]),
                )
            self.assertEqual(len(data["bounds"]), 2)
            self.assertEqual(len(data["lod_sphere"]), 4)

    def test_node_summary_agrees_with_the_stored_records(self):
        # type: () -> None
        res = loaded("D")
        rec = res.nodes[4]
        data = res.node_summary(4)
        self.assertEqual(data["mip_level"], int(rec["mip_level"]))
        self.assertEqual(data["lod_error"], float(rec["lod_error"]))
        self.assertEqual(data["parent_lod_error"], float(rec["parent_lod_error"]))
        self.assertEqual(data["bounds"][0], [float(v) for v in rec["bounds_min"]])
        self.assertEqual(data["bounds"][1], [float(v) for v in rec["bounds_max"]])
        self.assertEqual(data["lod_sphere"], [float(v) for v in rec["lod_sphere"]])

    def test_cluster_summary_from_representation_and_from_index(self):
        # type: () -> None
        res = loaded("D")
        seen = set()
        for node in (0, 1, res.node_count() - 1):
            for rep in res.representations(node):
                by_rep = res.cluster_summary(rep)
                by_index = res.cluster_summary(rep.cluster)
                self.assertEqual(set(by_rep), CLUSTER_SUMMARY_KEYS)
                self.assertEqual(set(by_index), CLUSTER_SUMMARY_KEYS)
                text = json.dumps(by_rep, sort_keys=True)
                self.assertTrue(text.isascii(), "cluster summary is not ASCII")
                json.loads(text)
                self.assertEqual(by_rep["label"], rep.label)
                self.assertEqual(by_rep["lod_error"], rep.lod_error)
                self.assertIsNone(by_index["label"])
                self.assertIsNone(by_index["node"])
                self.assertEqual(by_rep["node"], node)
                base = dict(by_rep)
                base.pop("label")
                base.pop("node")
                other = dict(by_index)
                other.pop("label")
                other.pop("node")
                self.assertEqual(base, other)
                rec = res.clusters[rep.cluster]
                voxel = rep.kind == "voxel"
                self.assertEqual(by_rep["kind"], rep.kind)
                self.assertEqual(by_rep["space"], res.cluster_space(rep.cluster))
                self.assertEqual(by_rep["vertices"], int(rec["num_verts"]))
                self.assertEqual(by_rep["triangles"], int(rec["num_tris"]))
                self.assertEqual(by_rep["indices"], int(rec["num_tris"]) * 3)
                self.assertEqual(by_rep["voxels"], int(rec["num_voxels"]))
                self.assertEqual(by_rep["bricks"], int(rec["num_bricks"]))
                self.assertEqual(
                    by_rep["elements"],
                    by_rep["bricks"] if voxel else by_rep["triangles"],
                    rep.label,
                )
                self.assertEqual(
                    by_rep["material_runs"],
                    len(cluster_material_ranges(res, rep.cluster)),
                    rep.label,
                )
                self.assertEqual(
                    by_rep["attribute_stride"],
                    int(rec["voxel_attribute_stride"] if voxel else rec["attribute_stride"]),
                )
                self.assertEqual(
                    by_rep["has_colors"],
                    res.geometry(rep.cluster).colors is not None,
                    rep.label,
                )
                self.assertEqual(
                    len(by_rep["uv_scale"]), min(4, res.num_tex_coords), rep.label
                )
                seen.add(rep.cluster)
        self.assertGreaterEqual(len(seen), 3)

    def test_cluster_summary_matches_decoded_geometry(self):
        # type: () -> None
        res = loaded("D")
        for cluster in (0, 1, 15, 20):
            data = res.cluster_summary(cluster)
            geo = res.geometry(cluster)
            info = geo.to_info()
            self.assertEqual(data["bricks"], info["bricks"])
            self.assertEqual(data["kind"], info["kind"])
            self.assertEqual(data["space"], info["space"])
            self.assertEqual(data["lod_error"], info["lod_error"])
            self.assertEqual(data["materials"], sorted(set(int(m) for m in geo.element_material)))
            self.assertEqual(
                data["material_names"], [res.material_names[i] for i in data["materials"]]
            )
            self.assertTrue(data["materials"], "cluster %d names no material" % cluster)
            self.assertLess(max(data["materials"]), res.num_materials)
            self.assertEqual(data["has_tangents"], res.has_tangents)
            self.assertEqual(data["has_vertex_colors"], res.has_vertex_colors)
            # The element count is the granularity 10.12 turns on: one entry per
            # triangle for a mesh, one entry per brick for a voxel, so for a voxel
            # cluster it matches ``bricks`` and never the box count.
            voxel = data["kind"] == "voxel"
            self.assertEqual(
                data["elements"],
                data["bricks"] if voxel else data["triangles"],
                "cluster %d element count picked the wrong unit" % cluster,
            )
            self.assertEqual(data["elements"], info["elements"], cluster)
            self.assertEqual(data["elements"], int(geo.element_material.size), cluster)
            runs = cluster_material_ranges(res, cluster)
            self.assertEqual(data["material_runs"], len(runs), cluster)
            self.assertGreaterEqual(data["material_runs"], len(data["materials"]), cluster)
            if len(runs):
                self.assertEqual(
                    int(np.sum(runs["num_elements"])), data["elements"], cluster
                )
            else:
                self.assertEqual(data["materials"], [], cluster)

    def test_cluster_summary_refuses_out_of_range(self):
        # type: () -> None
        res = loaded("D")
        for cluster in (-1, -9, res.cluster_count(), res.cluster_count() + 3):
            with self.assertRaises(AtreeFormatError):
                res.cluster_summary(cluster)


@unittest.skipUnless(assets_ready(), "test assets are not present")
class VoxelBrickIndexTest(unittest.TestCase):
    """brick_counts and voxel_brick_index must agree with the packed masks."""

    def test_brick_arrays_are_consistent_for_every_voxel_cluster(self):
        # type: () -> None
        res = loaded("D")
        checked = 0
        for cluster in range(res.cluster_count()):
            if not res.is_voxel_cluster(cluster):
                continue
            geo = res.geometry(cluster)
            rec = res.clusters[cluster]
            self.assertEqual(geo.brick_counts.dtype, np.int32, cluster)
            self.assertEqual(geo.voxel_brick_index.dtype, np.int64, cluster)
            self.assertEqual(geo.brick_count, int(rec["num_bricks"]), cluster)
            self.assertEqual(int(geo.brick_counts.sum()), geo.vertex_count, cluster)
            self.assertEqual(geo.voxel_brick_index.size, geo.vertex_count, cluster)
            self.assertEqual(geo.element_material.size, geo.brick_count, cluster)
            self.assertTrue(np.all(np.diff(geo.voxel_brick_index) >= 0), cluster)
            self.assertGreaterEqual(int(geo.brick_counts.min()), 1, cluster)
            self.assertLessEqual(int(geo.brick_counts.max()), 64, cluster)
            np.testing.assert_array_equal(
                np.bincount(geo.voxel_brick_index, minlength=geo.brick_count),
                geo.brick_counts,
                err_msg="cluster %d" % cluster,
            )
            np.testing.assert_array_equal(
                np.repeat(np.arange(geo.brick_count, dtype=np.int64), geo.brick_counts),
                geo.voxel_brick_index,
                err_msg="cluster %d" % cluster,
            )
            checked += 1
        self.assertEqual(checked, res.cluster_count() - 3, "D has three mesh clusters")

    def test_brick_index_matches_the_bit_reversed_occupancy_mask(self):
        # type: () -> None
        res = loaded("D")
        for cluster in (0, 15, 20, 24):
            if not res.is_voxel_cluster(cluster):
                continue
            rec = res.clusters[cluster]
            geo = res.geometry(cluster)
            bricks = res.bricks[
                int(rec["brick_offset"]) : int(rec["brick_offset"]) + geo.brick_count
            ]
            mask = D.brick_voxel_mask64(
                bricks["voxel_mask"][:, 0], bricks["voxel_mask"][:, 1]
            )
            grid = D.occupancy_grid(mask)
            np.testing.assert_array_equal(
                grid.sum(axis=1).astype(np.int32), geo.brick_counts, err_msg=str(cluster)
            )
            origin, block_max, offsets, brick_index, _counts, _mask = D.brick_fields(
                bricks["voxel_mask"][:, 0],
                bricks["voxel_mask"][:, 1],
                bricks["position_and_max"][:, 0],
                bricks["position_and_max"][:, 1],
            )
            np.testing.assert_array_equal(brick_index, geo.voxel_brick_index)
            lod_error = float(rec["lod_error"])
            for brick in range(min(4, geo.brick_count)):
                bits = np.flatnonzero(grid[brick])
                local = np.empty((bits.size, 3), dtype=np.float32)
                local[:, 0] = bits & 3
                local[:, 1] = (bits >> 2) & 3
                local[:, 2] = (bits >> 4) & 3
                expected = (origin[brick].astype(np.float32) + local + 0.5) * np.float32(
                    lod_error
                )
                owned = geo.positions[geo.voxel_brick_index == brick]
                self.assertEqual(owned.shape, expected.shape, "%s/%d" % (cluster, brick))
                np.testing.assert_allclose(owned, expected, atol=1e-5, rtol=0)
                start = int(geo.brick_counts[:brick].sum())
                np.testing.assert_array_equal(
                    np.flatnonzero(geo.voxel_brick_index == brick),
                    np.arange(start, start + owned.shape[0]),
                    err_msg="cluster %d brick %d voxel run" % (cluster, brick),
                )

    def test_mesh_geometry_has_empty_brick_arrays(self):
        # type: () -> None
        res = loaded("D")
        mesh = [c for c in range(res.cluster_count()) if not res.is_voxel_cluster(c)]
        self.assertTrue(mesh)
        for cluster in mesh:
            geo = res.geometry(cluster)
            self.assertEqual(geo.brick_counts.size, 0, cluster)
            self.assertEqual(geo.voxel_brick_index.size, 0, cluster)
            self.assertEqual(geo.brick_count, 0, cluster)
            self.assertEqual(geo.to_info()["bricks"], 0, cluster)
            self.assertGreater(geo.indices.size, 0, cluster)

    def test_geometry_fields_are_the_declared_set(self):
        # type: () -> None
        names = [field.name for field in dataclasses.fields(Geometry)]
        self.assertEqual(
            names,
            [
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
                "brick_counts",
                "voxel_brick_index",
            ],
        )
        self.assertEqual(
            set(Geometry(cluster=1, kind="voxel", space="part", lod_error=0.5).to_info()),
            {
                "cluster",
                "kind",
                "space",
                "lod_error",
                "vertices",
                "indices",
                "has_tangents",
                "has_colors",
                "uv_sets",
                "elements",
                "voxel_size",
                "bricks",
                "bounds",
            },
        )


@NeedsSynth
class SyntheticAttributeTest(unittest.TestCase):
    """Attribute mixes the shipped assets never show, from dev4's writer."""

    @classmethod
    def setUpClass(cls):
        # type: () -> None
        cls.tmp = tempfile.TemporaryDirectory(prefix="atree_synth_")
        cls.dir = Path(cls.tmp.name)
        synth_assets, synth_atree = SYNTH
        cls.assets = {}  # type: dict
        for num_uv, tang, colors in (
            (4, True, True),
            (2, True, False),
            (1, False, False),
            (0, False, True),
        ):
            start = time.perf_counter()
            path, manifest = write_combo_asset(
                synth_assets, synth_atree, cls.dir, num_uv, tang, colors, compress=True
            )
            _record("synth write uv%d" % num_uv, time.perf_counter() - start)
            start = time.perf_counter()
            res = AtreeResource.load(str(path))
            _record("synth load uv%d" % num_uv, time.perf_counter() - start)
            cls.assets[(num_uv, tang, colors)] = (path, manifest, res)

    @classmethod
    def tearDownClass(cls):
        # type: () -> None
        cls.tmp.cleanup()

    def test_header_flags_round_trip(self):
        # type: () -> None
        for (num_uv, tang, colors), (_path, manifest, res) in self.assets.items():
            self.assertEqual(res.num_tex_coords, num_uv)
            self.assertEqual(res.has_tangents, tang)
            self.assertEqual(res.has_vertex_colors, colors)
            self.assertEqual(manifest["has_tangents"], tang)
            self.assertEqual(manifest["num_tex_coords"], num_uv)
            self.assertEqual(res.compressed, True)
            self.assertEqual(res.material_names, manifest["material_names"])

    def test_mesh_geometry_follows_the_flags(self):
        # type: () -> None
        for (num_uv, tang, colors), (_path, manifest, res) in self.assets.items():
            cluster = manifest["mesh"]
            rec = res.clusters[cluster]
            geo = res.geometry(cluster)
            self.assertEqual(int(rec["attribute_stride"]), manifest["mesh_attribute_stride"])
            self.assertEqual(
                manifest["mesh_attribute_stride"],
                4 + (4 if tang else 0) + (4 if colors else 0) + 4 * num_uv,
            )
            self.assertEqual(geo.tangents is not None, tang)
            self.assertEqual(geo.colors is not None, colors)
            self.assertEqual(len(geo.uv_sets), num_uv)
            self.assertEqual(geo.normals.shape, (geo.vertex_count, 3))
            if tang:
                self.assertEqual(geo.tangents.shape, (geo.vertex_count, 4))
                w = np.unique(np.round(np.asarray(geo.tangents)[:, 3], 6))
                self.assertTrue(set(w).issubset({-1.0, 1.0}), w)
            if colors:
                self.assertEqual(geo.colors.shape, (geo.vertex_count, 4))
                self.assertGreaterEqual(float(geo.colors.min()), 0.0)
                self.assertLessEqual(float(geo.colors.max()), 1.0)
            for uv in geo.uv_sets:
                self.assertEqual(uv.shape, (geo.vertex_count, 2))

    def test_voxel_geometry_always_carries_a_color_slot(self):
        # type: () -> None
        for (num_uv, tang, _colors), (_path, manifest, res) in self.assets.items():
            for cluster in manifest["levels"]:
                rec = res.clusters[cluster]
                geo = res.geometry(cluster)
                self.assertEqual(
                    int(rec["voxel_attribute_stride"]), manifest["voxel_attribute_stride"]
                )
                self.assertEqual(
                    manifest["voxel_attribute_stride"],
                    4 + (4 if tang else 0) + 4 + 4 * num_uv,
                )
                self.assertIsNotNone(geo.colors, "voxel color slot vanished at uv%d" % num_uv)
                self.assertEqual(geo.colors.shape, (geo.vertex_count, 4))
                self.assertEqual(geo.tangents is not None, tang)
                self.assertEqual(len(geo.uv_sets), num_uv)
                self.assertEqual(geo.brick_count, int(rec["num_bricks"]))
                self.assertEqual(int(geo.brick_counts.sum()), geo.vertex_count)
                summary = res.cluster_summary(cluster)
                self.assertTrue(summary["has_colors"])
                self.assertEqual(summary["kind"], "voxel")
                self.assertEqual(summary["space"], "part")
                self.assertEqual(summary["has_vertex_colors"], res.has_vertex_colors)

    def test_vertex_color_flag_is_the_header_answer(self):
        # type: () -> None
        for (_num_uv, _tang, colors), (_path, _manifest, res) in self.assets.items():
            self.assertEqual(res.has_vertex_colors, colors)
            mesh = [
                c for c in range(res.cluster_count()) if not res.is_voxel_cluster(c)
            ][0]
            summary = res.cluster_summary(mesh)
            self.assertEqual(summary["has_vertex_colors"], colors)
            self.assertEqual(summary["has_colors"], colors)
            self.assertEqual(res.geometry(mesh).colors is not None, colors)

    def test_tangent_and_uv_values_survive_the_round_trip(self):
        # type: () -> None
        _path, manifest, res = self.assets[(4, True, True)]
        geo = res.geometry(manifest["mesh"])
        self.assertEqual(len(geo.uv_sets), 4)
        info = res.decode_info(manifest["mesh"])
        for index, uv in enumerate(geo.uv_sets):
            low, high = D.decode_uv_range(
                info["uv_scale"][index], info["uv_bias"][index], res.uv_bits
            )
            self.assertGreaterEqual(float(uv[:, 0].min()), float(low[0]) - 1e-5)
            self.assertLessEqual(float(uv[:, 1].max()), float(high[1]) + 1e-5)
        self.assertLess(int(geo.indices.max()), geo.vertex_count)
        length = np.linalg.norm(np.asarray(geo.normals), axis=1)
        self.assertLess(float(np.abs(length - 1.0).max()), 1e-3)

@NeedsSynth
class SyntheticHierarchyTest(unittest.TestCase):
    """Hierarchy order, default picks and the brick torture asset.

    The shipped files only carry one or two voxel levels per leaf, so the
    coarse to fine rule and the empty geometry cases are checked against trees
    built by dev4's writer, which is the only asset source with a leaf that owns
    no mesh and a branch that owns no proxy.
    """

    @classmethod
    def setUpClass(cls):
        # type: () -> None
        cls.tmp = tempfile.TemporaryDirectory(prefix="atree_tree_")
        cls.dir = Path(cls.tmp.name)
        synth_assets, synth_atree = SYNTH
        start = time.perf_counter()
        cls.tiny = cls.dir / "tiny_tree.atree"
        cls.tiny_manifest = synth_assets.write_default_asset(str(cls.tiny), compress=True)
        cls.rules, cls.rule_ids = write_rules_asset(
            synth_assets, synth_atree, cls.dir, compress=False
        )
        cls.torture = cls.dir / "brick_torture.atree"
        cls.torture_manifest = synth_assets.write_torture_asset(
            str(cls.torture), compress=True
        )
        _record("synth write trees", time.perf_counter() - start)
        start = time.perf_counter()
        cls.tiny_res = AtreeResource.load(str(cls.tiny))
        cls.rules_res = AtreeResource.load(str(cls.rules))
        cls.torture_res = AtreeResource.load(str(cls.torture))
        _record("synth load trees", time.perf_counter() - start)

    @classmethod
    def tearDownClass(cls):
        # type: () -> None
        cls.tmp.cleanup()

    def test_stored_voxel_order_is_coarse_to_fine(self):
        # type: () -> None
        for res in (self.tiny_res, self.torture_res, self.rules_res):
            for node in range(res.node_count()):
                stored = res.node_voxel_clusters(node)
                reps = res.representations(node)
                voxels = [rep for rep in reps if rep.kind == "voxel"]
                self.assertEqual([rep.cluster for rep in voxels], stored)
                errors = [rep.lod_error for rep in voxels]
                self.assertTrue(
                    all(a > b for a, b in zip(errors, errors[1:])),
                    "%s node %d levels are not strictly coarse to fine: %s"
                    % (res, node, errors),
                )
                for rank, rep in enumerate(voxels):
                    self.assertEqual(
                        rep.label,
                        "node %d voxel LOD %d (%.4f)" % (node, rank, rep.lod_error),
                    )
                    self.assertEqual(
                        rep.lod_error, float(res.clusters["lod_error"][rep.cluster])
                    )
                if res.is_leaf(node) and res.node_mesh_cluster(node) is not None:
                    self.assertEqual(reps[-1].kind, "mesh")
                    self.assertEqual(reps[-1].cluster, res.node_mesh_cluster(node))
                    self.assertEqual(reps[-1].lod_error, 0.0)
                    self.assertEqual(len(voxels), len(reps) - 1)
                else:
                    self.assertEqual(len(voxels), len(reps))

    def test_default_representation_of_a_built_tree(self):
        # type: () -> None
        res = self.rules_res
        ids = self.rule_ids
        root = res.default_representation(ids["root"])
        self.assertEqual(root.cluster, ids["proxy"])
        self.assertEqual(root.kind, "voxel")
        self.assertEqual(res.cluster_space(root.cluster), "assembly")
        self.assertIsNone(res.default_representation(ids["bare"]))
        mesh_leaf = res.default_representation(ids["mesh_leaf"])
        self.assertEqual(mesh_leaf.cluster, ids["mesh"])
        self.assertEqual(mesh_leaf.kind, "mesh")
        self.assertEqual(res.cluster_space(mesh_leaf.cluster), "part")
        voxel_leaf = res.default_representation(ids["voxel_leaf"])
        self.assertEqual(voxel_leaf.cluster, ids["fine"])
        self.assertEqual(voxel_leaf.kind, "voxel")
        self.assertIsNone(res.default_representation(ids["empty_leaf"]))
        self.assertEqual(self.rules_res.node_summary(ids["bare"])["default_representation"], None)
        self.assertEqual(self.rules_res.node_summary(ids["bare"])["representations"], 0)
        self.assertEqual(self.rules_res.node_summary(ids["bare"])["space"], None)
        self.assertFalse(res.is_leaf(ids["root"]))
        self.assertFalse(res.is_leaf(ids["bare"]))
        for leaf in (ids["mesh_leaf"], ids["voxel_leaf"], ids["empty_leaf"]):
            self.assertTrue(res.is_leaf(leaf))
            self.assertEqual(res.node_children(leaf), [])
        self.assertEqual(res.node_children(ids["root"]), [ids["bare"], ids["empty_leaf"]])
        self.assertEqual(res.node_children(ids["bare"]), [ids["mesh_leaf"], ids["voxel_leaf"]])
        self.assertEqual(
            res.node_summary(ids["mesh_leaf"])["voxel_clusters"],
            [ids["coarse"], ids["fine"]],
        )
        self.assertEqual(res.node_summary(ids["root"])["space"], "assembly")
        self.assertEqual(res.node_summary(ids["mesh_leaf"])["space"], "part")

    def test_a_branch_without_geometry_reports_none(self):
        # type: () -> None
        res = self.rules_res
        summary = res.node_summary(self.rule_ids["empty_leaf"])
        self.assertEqual(set(summary), NODE_SUMMARY_KEYS)
        self.assertTrue(summary["leaf"])
        self.assertEqual(summary["voxel_clusters"], [])
        self.assertEqual(summary["voxel_levels"], 0)
        self.assertIsNone(summary["mesh_cluster"])
        self.assertEqual(summary["representation_labels"], [])
        self.assertEqual(json.loads(json.dumps(summary, sort_keys=True)), summary)
        geometry = res.geometry(self.rule_ids["fine"])
        self.assertTrue(geometry.is_voxel)
        self.assertEqual(geometry.space, "part")

    def test_shared_mesh_keeps_the_lowest_owner_node(self):
        # type: () -> None
        res = self.tiny_res
        mesh = self.tiny_manifest["nodes"][2]["mesh_cluster_index"]
        owners = [
            node for node in range(res.node_count()) if res.node_mesh_cluster(node) == int(mesh)
        ]
        self.assertEqual(len(owners), 2)
        summary = res.cluster_summary(int(mesh))
        self.assertEqual(summary["owner_node"], min(owners))
        for node in owners:
            rep = res.default_representation(node)
            self.assertEqual(rep.cluster, int(mesh))
            self.assertEqual(res.cluster_summary(rep)["node"], node)
            self.assertEqual(res.cluster_summary(rep)["label"], rep.label)

    def test_brick_torture_counts_and_extreme_origins(self):
        # type: () -> None
        res = self.torture_res
        self.assertEqual(res.num_tex_coords, 2)
        self.assertTrue(res.has_tangents)
        self.assertFalse(res.has_vertex_colors)
        full = None
        for cluster in range(res.cluster_count()):
            if not res.is_voxel_cluster(cluster):
                continue
            geo = res.geometry(cluster)
            self.assertEqual(geo.brick_count, res.cluster_summary(cluster)["bricks"])
            self.assertEqual(int(geo.brick_counts.sum()), geo.vertex_count)
            self.assertEqual(
                np.repeat(np.arange(geo.brick_count, dtype=np.int64), geo.brick_counts).size,
                geo.voxel_brick_index.size,
            )
            if int(geo.brick_counts.max()) == 64:
                full = cluster
        self.assertIsNotNone(full, "no fully occupied brick survived the round trip")
        rec = res.clusters[full]
        geo = res.geometry(full)
        bricks = res.bricks[
            int(rec["brick_offset"]) : int(rec["brick_offset"]) + geo.brick_count
        ]
        row = int(np.flatnonzero(np.asarray(geo.brick_counts) == 64)[0])
        mask = D.brick_voxel_mask64(
            bricks["voxel_mask"][row][0], bricks["voxel_mask"][row][1]
        )
        self.assertEqual(int(np.asarray(mask).item()), (1 << 64) - 1)
        start = int(np.asarray(geo.brick_counts)[:row].sum())
        block = geo.positions[start : start + 64]
        origin = D.brick_fields(
            bricks["voxel_mask"][row][0],
            bricks["voxel_mask"][row][1],
            bricks["position_and_max"][row][0],
            bricks["position_and_max"][row][1],
        )[0]
        # Storage order inside a brick is ascending mask bit, and the bit index is
        # ``x | y << 2 | z << 4``, so x cycles fastest and z changes last.
        grid = np.stack(
            [
                np.tile(np.arange(4, dtype=np.float32), 16),
                np.tile(np.repeat(np.arange(4, dtype=np.float32), 4), 4),
                np.repeat(np.arange(4, dtype=np.float32), 16),
            ],
            axis=1,
        )
        expected = (origin.astype(np.float32) + grid + 0.5) * np.float32(
            float(rec["lod_error"])
        )
        np.testing.assert_allclose(block, expected, atol=1e-5, rtol=0)

    def test_torture_positions_cross_the_sign_boundary(self):
        # type: () -> None
        res = self.torture_res
        origin = D.brick_fields(
            res.bricks["voxel_mask"][:, 0],
            res.bricks["voxel_mask"][:, 1],
            res.bricks["position_and_max"][:, 0],
            res.bricks["position_and_max"][:, 1],
        )[0]
        self.assertLessEqual(int(origin.min()), -262144)
        self.assertGreaterEqual(int(origin.max()), 262143)
        extreme = int(np.flatnonzero(np.asarray(origin).min(axis=1) <= -262144)[0])
        leaf = [n for n in range(res.node_count()) if res.is_leaf(n)][0]
        for cluster in range(res.cluster_count()):
            if not res.is_voxel_cluster(cluster):
                continue
            geo = res.geometry(cluster)
            self.assertEqual(geo.vertex_count, int(res.clusters["num_voxels"][cluster]))
            self.assertTrue(np.all(np.isfinite(geo.positions)))
            if cluster_has_brick(res, cluster, extreme):
                self.assertGreater(
                    float(np.abs(geo.positions).max()), 1e4, "sign boundary lost"
                )
                self.assertEqual(
                    res.assembly_bounds(leaf, cluster).shape, (2, 3)
                )

    def test_summary_fields_hold_for_synthetic_assets(self):
        # type: () -> None
        res = self.tiny_res
        for node in range(res.node_count()):
            summary = res.node_summary(node)
            self.assertEqual(set(summary), NODE_SUMMARY_KEYS)
            json.dumps(summary, sort_keys=True)
            rep = res.default_representation(node)
            self.assertEqual(
                summary["default_representation"], representation_dict(rep)
            )
            cluster = res.cluster_summary(rep)
            self.assertEqual(set(cluster), CLUSTER_SUMMARY_KEYS)
            self.assertEqual(cluster["cluster"], rep.cluster)
            self.assertEqual(cluster["kind"], rep.kind)
            geometry = res.geometry(rep.cluster)
            self.assertEqual(cluster["bricks"], geometry.brick_count)
            self.assertEqual(cluster["has_colors"], geometry.colors is not None)
            self.assertEqual(cluster["num_tex_coords"], len(geometry.uv_sets))
            self.assertEqual(cluster["has_tangents"], geometry.tangents is not None)
            self.assertEqual(cluster["elements"], len(geometry.element_material))
            self.assertEqual(cluster["elements"], geometry.to_info()["elements"])
            self.assertEqual(
                cluster["elements"],
                cluster["bricks"] if rep.is_voxel else cluster["triangles"],
            )
            rows = cluster_material_ranges(res, rep.cluster)
            self.assertEqual(cluster["material_runs"], len(rows))
            self.assertGreaterEqual(cluster["material_runs"], len(cluster["materials"]))
            if len(rows):
                self.assertEqual(int(np.sum(rows["num_elements"])), cluster["elements"])
                self.assertLessEqual(cluster["material_runs"], cluster["elements"])

    def test_material_table_of_a_synthetic_resource(self):
        # type: () -> None
        res = self.tiny_res
        table = MaterialTable.from_resource(res)
        self.assertEqual(table.names, res.material_names)
        self.assertEqual(len(table), 3)
        self.assertEqual(
            [table.double_sided(i) for i in range(len(table))], [False, False, False]
        )
        self.assertTrue(all(isinstance(p, MaterialParams) for p in table.materials))
        self.assertEqual(list(table), table.materials)


class ErrorWordingTest(unittest.TestCase):
    """Contract 9.1: a size disagreement must say bytes and show both numbers.

    The three messages live in different parts of the reader, so each is provoked
    on its own: an array table that contradicts the promised payload size, a file
    shorter than the header promises, and a payload that cannot hold every declared
    array. The wording is a contract, so the whole sentence is compared, not a
    keyword, and the filename prefix must stay.
    """

    def setUp(self):
        # type: () -> None
        if SYNTH is None:
            raise unittest.SkipTest("synthetic asset writer is not present")
        self.tmp = tempfile.TemporaryDirectory(prefix="atree_words_")
        self.addCleanup(self.tmp.cleanup)
        synth_assets, _synth_atree = SYNTH
        self.base = Path(self.tmp.name) / "words_base.atree"
        synth_assets.write_default_asset(str(self.base), compress=False)
        self.raw = self.base.read_bytes()

    def write_case(self, name, mutate=None):
        # type: (str, Optional[object]) -> Path
        raw = bytearray(self.raw)
        if mutate is not None:
            mutate(raw)
        path = Path(self.tmp.name) / name
        path.write_bytes(bytes(raw))
        return path

    def message_of(self, path):
        # type: (Path) -> str
        with self.assertRaises(AtreeFormatError) as caught:
            AtreeResource.load(str(path))
        return str(caught.exception)

    def test_array_table_contradiction_names_bytes(self):
        # type: () -> None
        promised = int(np.frombuffer(bytes(self.raw[16:24]), dtype="<Q")[0])

        def mutate(raw):
            raw[188 + 4 : 188 + 8] = (9999).to_bytes(4, "little")

        message = self.message_of(self.write_case("bad_table_4.atree", mutate))
        self.assertTrue(message.startswith("bad_table_4.atree: "), message)
        self.assertIn("payload_size %d bytes" % promised, message)
        self.assertIn("does not match the array table, which needs ", message)
        self.assertRegex(message, r"needs \d+ bytes$")

    def test_the_contract_sentence_is_exact(self):
        # type: () -> None
        promised = self.base.stat().st_size * 4

        def mutate(raw):
            raw[16:24] = int(promised).to_bytes(8, "little")

        self.assertEqual(
            self.message_of(self.write_case("short_payload_4.atree", mutate)),
            "short_payload_4.atree: payload_size %d bytes does not match the array "
            "table, which needs %d bytes"
            % (promised, self.base.stat().st_size - C.HEADER_SIZE),
        )

    def test_truncated_payload_keeps_the_promises_wording(self):
        # type: () -> None
        path = self.write_case("cut_payload_4.atree")
        path.write_bytes(self.raw[: C.HEADER_SIZE + (len(self.raw) - C.HEADER_SIZE) // 2])
        # This one is raised while the payload is being sized, before any filename is
        # attached, so only the sentence itself is contract.
        self.assertRegex(
            self.message_of(path),
            r"^payload holds \d+ bytes, header promises \d+ bytes$",
        )

    def test_array_span_message_names_bytes(self):
        # type: () -> None
        header, payload = C.read_container(str(self.base))
        with self.assertRaises(AtreeFormatError) as caught:
            C.array_views(payload[: C.HEADER_SIZE], header)
        self.assertRegex(
            str(caught.exception),
            r"^array \w+ needs \d+ bytes at offset \d+, the payload holds \d+ bytes$",
        )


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
        self.assertIn("bytes", message)
        self.assertRegex(message, r"payload_size 12345 bytes .* needs \d+ bytes$")

    def test_bogus_tex_coord_count(self):
        # type: () -> None
        def mutate(raw):
            raw[132:136] = (9).to_bytes(4, "little")

        self.load_expect_format_error(patched(self.sample, mutate), "uv.atree")

    def test_short_payload(self):
        # type: () -> None
        raw = self.sample.read_bytes()
        cut = raw[: len(raw) - 5000]
        compressed = self.load_expect_format_error(cut, "cut.atree")
        self.assertIn("payload", compressed)
        # The shipped file is lz4 framed, so a compressed cut fails inside the frame.
        # The header promise check is provoked on the same asset rewritten raw, where
        # the shortfall is plain bytes.
        header, payload = C.read_container(str(self.sample))
        base = bytearray(raw[: C.HEADER_SIZE])
        base[12:16] = (0).to_bytes(4, "little")
        message = self.load_expect_format_error(
            bytes(base) + payload.tobytes()[: payload.nbytes // 2], "short.atree"
        )
        self.assertRegex(message, r"^payload holds \d+ bytes, header promises \d+ bytes$")
        self.assertIn("header promises %d bytes" % header.payload_size, message)
        self.assertIn("payload holds %d bytes" % (payload.nbytes // 2), message)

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


class ReaderStrictnessTest(unittest.TestCase):
    """The silent-guess sweep: a wrong file must not be readable as a right one.

    Every case feeds the reader a shape that used to degrade into a default value
    and asserts it is refused with a one line ASCII message instead. These need no
    asset, so they run even when the shipped files are absent.
    """

    def assert_one_line(self, error):
        # type: (Exception) -> None
        text = str(error)
        self.assertNotIn("\n", text)
        self.assertNotIn("\r", text)
        self.assertTrue(text)
        self.assertTrue(all(ord(ch) <= 0x7E for ch in text), repr(text))

    def test_material_name_bytes_are_not_laundered(self):
        # type: () -> None
        clean = np.frombuffer(b"alpha\x00beta gamma\x00", dtype=np.uint8)
        self.assertEqual(C.split_material_names(clean, 2), ["alpha", "beta gamma"])
        # A printable non ASCII letter is asset data, kept as it is.
        accented = np.frombuffer("cafe\u0301\x00".encode("utf-8") + b"\x00", dtype=np.uint8)
        self.assertEqual(len(C.split_material_names(accented, 1)[0]), 5)
        broken = np.frombuffer(b"caf\xffe\x00", dtype=np.uint8)
        with self.assertRaises(AtreeFormatError) as caught:
            C.split_material_names(broken, 1)
        self.assertIn("not valid UTF-8", str(caught.exception))
        self.assert_one_line(caught.exception)
        control = np.frombuffer(b"line1\nline2\x00", dtype=np.uint8)
        with self.assertRaises(AtreeFormatError) as caught:
            C.split_material_names(control, 1)
        self.assertIn("control characters", str(caught.exception))
        self.assert_one_line(caught.exception)

    def test_material_id_outside_the_table_is_refused(self):
        # type: () -> None
        dtype = C.MATERIAL_RANGE_DTYPE
        ranges = np.array([(0, 2, 7), (2, 3, 0)], dtype=dtype)
        # Without a table size the expansion stays a pure reshape of the ranges.
        np.testing.assert_array_equal(D.element_material_from_ranges(ranges, 5), [7, 7, 0, 0, 0])
        with self.assertRaises(AtreeFormatError) as caught:
            D.element_material_from_ranges(ranges, 5, 2)
        self.assertIn("the material table has 2 entries", str(caught.exception))
        self.assert_one_line(caught.exception)
        # The id is checked before the tiling, so a bad id is reported even when
        # the ranges would not have fitted anyway.
        with self.assertRaises(AtreeFormatError):
            D.element_material_from_ranges(np.array([(0, 9, 3)], dtype=dtype), 5, 3)
        D.element_material_from_ranges(np.array([(0, 5, 1)], dtype=dtype), 5, 2)

    def test_preset_without_a_materials_list_is_refused(self):
        # type: () -> None
        with tempfile.TemporaryDirectory(prefix="atree_preset_") as tmp:
            path = Path(tmp) / "no_materials.json"
            path.write_text(
                json.dumps({"atreeviewer_material_preset": M.PRESET_FORMAT_VERSION}),
                encoding="ascii",
            )
            with self.assertRaises(AtreeFormatError) as caught:
                MaterialTable.load_preset(path)
            self.assertIn("no materials list", str(caught.exception))
            # An explicitly empty list is still an honest empty table.
            path.write_text(
                json.dumps({"atreeviewer_material_preset": M.PRESET_FORMAT_VERSION,
                            "materials": []}),
                encoding="ascii",
            )
            self.assertEqual(len(MaterialTable.load_preset(path)), 0)


class FallbackTextDecodingTest(unittest.TestCase):
    """Contract 10.24: the fallback oracle decides text exactly as the reader does.

    ``atreeviewer/cli/_fallback.py`` used ``decode("ascii", "replace")`` for the two
    text fields it owns, which is wrong in both directions at once: a corrupt byte
    became U+FFFD instead of being refused, and a legal printable accent became U+FFFD
    instead of being kept. The production rule is
    ``atreeviewer/core/container.py::_material_name`` (strict UTF-8, then no control
    characters, printable non ASCII kept) plus ``_decode_cstring`` for the fixed width
    header fields. Importing them is not available to the fallback -- the package
    ``__init__`` pulls in ``atreeviewer.core.resource``, the very module this oracle
    replaces -- so the rule is mirrored there and pinned from here: same bytes in, same
    verdict out. Non ASCII test bytes are escapes, per requirement 7.1.
    """

    @classmethod
    def setUpClass(cls):
        # type: () -> None
        if SYNTH is None:
            raise unittest.SkipTest("synthetic asset writer is not present")
        from atreeviewer.cli import _fallback

        cls.FB = _fallback
        synth_assets, _synth_atree = SYNTH
        cls._tmp = tempfile.TemporaryDirectory(prefix="atree_text_")
        cls.addClassCleanup(cls._tmp.cleanup)
        cls._seq = 0
        base = synth_assets.write_default_asset(
            str(Path(cls._tmp.name) / "base.atree"), compress=False
        )
        cls.path = str(base["path"])
        cls.clean_names = list(base["material_names"])
        header, payload = C.read_container(cls.path)
        cls.num_materials = int(header.num_materials)
        # material_names is array 0 of the table, so its blob is the payload head.
        cls.blob = payload.tobytes()[: int(header.counts[0])]

    # -- helpers --------------------------------------------------------------

    @staticmethod
    def verdict(call):
        # type: (object) -> tuple
        """('ok', value) or ('refused', exception name, message): what a reader answers."""
        try:
            return ("ok", call())
        except Exception as exc:
            return ("refused", type(exc).__name__, str(exc))

    def core_names(self, blob, count):
        # type: (bytes, int) -> object
        return lambda: C.split_material_names(np.frombuffer(blob, dtype=np.uint8), count)

    def fallback_names(self, blob, count):
        # type: (bytes, int) -> object
        read = self.FB.FallbackResource._read_material_names
        return lambda: read(blob, 0, len(blob), count)

    def assert_one_line_ascii(self, text, allow_empty=False):
        # type: (str, bool) -> None
        if not allow_empty:
            self.assertTrue(text)
        self.assertNotIn("\n", text)
        self.assertNotIn("\r", text)
        for ch in text:
            self.assertLessEqual(ord(ch), 127, "non ASCII in: %r" % text)

    def write_case(self, mutate):
        # type: (object) -> str
        """The base container with its name blob mutated, as a file both readers open."""
        blob = bytearray(self.blob)
        mutate(blob)
        raw = bytearray(Path(self.path).read_bytes())
        raw[C.HEADER_SIZE : C.HEADER_SIZE + len(self.blob)] = blob
        self._seq += 1
        path = str(Path(self._tmp.name) / ("case_%d.atree" % self._seq))
        Path(path).write_bytes(bytes(raw))
        return path

    # -- the byte classes, at the helper level --------------------------------

    def test_name_blob_verdicts_are_identical_at_the_helper_level(self):
        # type: () -> None
        cases = (
            ("valid ascii", b"alpha\x00beta gamma\x00", 2),
            ("printable non ascii", b"caf\xc3\xa9\x00", 1),
            ("invalid continuation", b"caf\xffe\x00", 1),
            ("tab", b"line1\x09line2\x00", 1),
            ("delete", b"odd\x7fname\x00", 1),
            # An embedded NUL is the separator, so the reachable shape of a lost
            # terminator is a truncated table, which both readers must refuse.
            ("no terminator", b"alpha beta gamma", 1),
        )
        for label, blob, count in cases:
            with self.subTest(label=label):
                mine = self.verdict(self.core_names(blob, count))
                other = self.verdict(self.fallback_names(blob, count))
                self.assertEqual(
                    mine[0], other[0], "%s: one reader accepted, the other refused" % label
                )
                if mine[0] == "refused":
                    self.assert_one_line_ascii(mine[2])
                    self.assert_one_line_ascii(other[2])
                if mine[0] == "ok":
                    self.assertEqual(mine[1], other[1], "%s: the decoded names differ" % label)
                    continue
                # Both refused. The exception name is what the CLI prints (controller.py
                # :421), so it has to match; the wording may, and the truncation message
                # does not, because this oracle is written from the bytes up.
                self.assertEqual(mine[1], other[1], "%s: exception types differ" % label)

    def test_refusal_wording_agrees_where_the_rule_is_the_same_rule(self):
        # type: () -> None
        for blob, reason in (
            (b"caf\xffe\x00", "material 0 name is not valid UTF-8"),
            (b"line1\x0aline2\x00", "material 0 name contains control characters"),
        ):
            with self.subTest(reason=reason):
                mine = self.verdict(self.core_names(blob, 1))
                other = self.verdict(self.fallback_names(blob, 1))
                self.assertEqual(mine, other, "the refusal is reported differently")
                self.assertIn(reason, mine[2])

    def test_printable_non_ascii_is_kept_not_laundered(self):
        # type: () -> None
        blob = b"caf\xc3\xa9\x00"
        names = self.FB.FallbackResource._read_material_names(blob, 0, len(blob), 1)
        self.assertEqual(names, ["caf\u00e9"])
        self.assertNotIn("\ufffd", names[0], "U+FFFD survived the fallback decode")

    def test_an_invalid_byte_is_refused_not_replaced(self):
        # type: () -> None
        blob = b"caf\xffe\x00"
        with self.assertRaises(self.FB.AtreeFormatError) as caught:
            self.FB.FallbackResource._read_material_names(blob, 0, len(blob), 1)
        self.assertIn("not valid UTF-8", str(caught.exception))
        self.assertNotIn("\ufffd", str(caught.exception))

    # -- the fixed width header field ----------------------------------------

    def test_builder_version_is_normalized_the_same_way(self):
        # type: () -> None
        fields = (
            b"ARP AssemblyTree Builder 2.0.0",
            b"set\x00and padded padding padding",
            b"caf\xc3\xa9\x00padding",
            b"line1\nline2\x00padding",
            b"\xff\xfe\x00padding",
            b"\x00" * 8,
            b"",
        )
        for field in fields:
            with self.subTest(field=repr(field)):
                mine = C._decode_cstring(field)
                other = self.FB._decode_cstring(field)
                self.assertEqual(mine, other)
                self.assert_one_line_ascii(other, allow_empty=True)
                self.assertNotIn("\ufffd", other)

    def test_a_header_field_cannot_put_replacement_text_into_the_envelope(self):
        # type: () -> None
        """The regression: the fallback used to hand U+FFFD to summary()['builder_version']."""
        field = b"builder \xc3\xa9\xff\n\tv1"
        self.assertIn("\ufffd", field.decode("ascii", "replace"))
        cleaned = self.FB._decode_cstring(field)
        self.assertNotIn("\ufffd", cleaned)
        self.assertEqual(cleaned, C._decode_cstring(field))

    def test_a_fallback_error_message_cannot_break_the_envelope(self):
        # type: () -> None
        """The third site of the same class: the oracle's error text had no sanitizer."""
        loud = self.FB.AtreeIoError("no such file: /tmp/caf\u00e9\n\tand more")
        # single_line_ascii drops every byte outside printable ASCII, so the accent goes
        # away rather than becoming U+FFFD. That is what production does (core/errors.py
        # :12-26) and it is why an err line can be pasted into a JSON envelope.
        self.assertEqual(str(loud), "no such file: /tmp/caf and more")
        self.assertNotIn("\ufffd", str(loud))
        message = "no such file: /tmp/caf\u00e9\n\tand more"
        self.assertEqual(str(loud), str(AtreeIoError(message)), "the two readers report a path differently")
        self.assert_one_line_ascii(str(loud))
        self.assertEqual(type(loud).__name__, "AtreeIoError")
        self.assertTrue(issubclass(self.FB.AtreeFormatError, Exception))

    # -- through real containers ---------------------------------------------

    def test_both_readers_decide_a_poisoned_name_blob_the_same_way(self):
        # type: () -> None
        fallback_resource = self.FB.FallbackResource
        cases = (
            ("clean", None),
            ("accent", lambda blob: blob.__setitem__(slice(0, 3), b"M\xc3\xa9")),
            ("invalid byte", lambda blob: blob.__setitem__(0, 0xFF)),
            ("newline", lambda blob: blob.__setitem__(0, 0x0A)),
            ("lost terminator", lambda blob: blob.__setitem__(slice(0, 34), b"x" * 34)),
        )
        for label, mutate in cases:
            with self.subTest(label=label):
                path = self.write_case(mutate) if mutate else self.path
                mine = self.verdict(lambda p=path: AtreeResource.load(p).material_names)
                other = self.verdict(lambda p=path: fallback_resource.load(p).material_names)
                self.assertEqual(
                    mine[0], other[0], "%s: readers disagree on accept or refuse" % label
                )
                if mine[0] == "ok":
                    self.assertEqual(mine[1], other[1], "%s: the decoded names differ" % label)
                    self.assertNotIn("\ufffd", "".join(other[1]))
                else:
                    self.assertEqual(mine[1], other[1], "%s: exception types differ" % label)
                    self.assert_one_line_ascii(other[2])

    def test_the_clean_container_reports_the_names_the_file_holds(self):
        # type: () -> None
        self.assertEqual(self.clean_names, self.FB.FallbackResource.load(self.path).material_names)
        self.assertEqual(self.clean_names, AtreeResource.load(self.path).material_names)
        self.assertEqual(3, self.num_materials)

    # -- through the CLI envelope --------------------------------------------

    def test_the_cli_refuses_the_same_asset_on_both_backends(self):
        # type: () -> None
        """Outside in: the err line is the same text whichever reader served the load."""
        from atreeviewer.cli import controller as cli_controller

        path = self.write_case(lambda blob: blob.__setitem__(0, 0xFF))
        plain = cli_controller.HeadlessController(stub_renderer=True)
        try:
            core_error = self.verdict(lambda: plain.load(path))
        finally:
            plain.dispose()
        self.assertEqual(core_error[0], "refused")
        # The fallback is reached only when the core reader cannot be resolved, which is
        # what hiding the collaborator role reproduces (test_static_rules.py:974).
        original = cli_controller._optional
        degraded = cli_controller.HeadlessController(stub_renderer=True, fallback_reader=True)

        def hidden(role, _original=original):
            # type: (str) -> object
            return None if role == "resource" else _original(role)

        cli_controller._optional = hidden
        try:
            fallback_error = self.verdict(lambda: degraded.load(path))
            served_by = degraded.resource_backend
            left = degraded.resource
        finally:
            cli_controller._optional = original
            degraded.dispose()
        self.assertEqual(left, None, "a refused load must not leave a resource behind")
        self.assertEqual(served_by, "atreeviewer.cli._fallback", "the fallback never served it")
        self.assertEqual(fallback_error, core_error, "the two backends answer differently")
        self.assertIn("AtreeFormatError: material 0 name is not valid UTF-8", core_error[2])
        self.assert_one_line_ascii(core_error[2])


@unittest.skipUnless(assets_ready(), "test assets are not present")
class HierarchyReferenceTest(unittest.TestCase):
    """Node references are either the absent marker or a real row, never a guess."""

    @staticmethod
    def build(res, poison=None):
        # type: (AtreeResource, object) -> object
        nodes = res.nodes.copy()
        clusters = res.clusters.copy()
        if poison is not None:
            poison(nodes, clusters)
        return HierarchyIndex(
            nodes, clusters, res.instances.copy(), res.voxel_cluster_indices.copy()
        )

    def test_dangling_mesh_reference_is_refused(self):
        # type: () -> None
        res = loaded("D")
        leaf = int(np.flatnonzero(res.hierarchy.leaf_mask)[0])
        past = res.cluster_count() + 7

        def poison(nodes, clusters):
            # type: (np.ndarray, np.ndarray) -> None
            nodes["mesh_cluster_index"][leaf] = past

        with self.assertRaises(AtreeFormatError) as caught:
            self.build(res, poison)
        text = str(caught.exception)
        self.assertIn("references mesh cluster %d, past the cluster count" % past, text)
        self.assertNotIn("\n", text)

    def test_absent_mesh_reference_stays_legal(self):
        # type: () -> None
        """The absent marker means "this node owns no mesh", it is not an error.

        Only one leaf is poisoned in the other cases because a mesh cluster can be
        shared by several instances, so its owner survives. Here every leaf drops its
        mesh, which is the state where the marker must be accepted.
        """
        res = loaded("D")
        leaves = np.flatnonzero(res.hierarchy.leaf_mask)
        mesh = [c for c in range(res.cluster_count()) if not res.is_voxel_cluster(c)]

        def poison(nodes, clusters):
            # type: (np.ndarray, np.ndarray) -> None
            nodes["mesh_cluster_index"][leaves] = K_INVALID_INDEX

        index = self.build(res, poison)
        for cluster in mesh:
            self.assertEqual(int(index.cluster_space[cluster]), -1, cluster)
            self.assertEqual(int(index.cluster_owner_nodes[cluster]), -1, cluster)
        for cluster in range(res.cluster_count()):
            if res.is_voxel_cluster(cluster):
                self.assertEqual(
                    int(index.cluster_space[cluster]),
                    int(res.hierarchy.cluster_space[cluster]),
                    cluster,
                )

    def test_dangling_instance_reference_is_refused(self):
        # type: () -> None
        res = loaded("D")
        leaf = int(np.flatnonzero(res.hierarchy.leaf_mask)[0])
        past = res.instance_count() + 3

        def poison(nodes, clusters):
            # type: (np.ndarray, np.ndarray) -> None
            nodes["instance_index"][leaf] = past

        with self.assertRaises(AtreeFormatError) as caught:
            self.build(res, poison)
        self.assertIn("past the instance count", str(caught.exception))

    def test_absent_instance_reference_becomes_minus_one(self):
        # type: () -> None
        # The marker must not survive as a huge positive index: every owner lookup
        # tests for a negative value, so a leaked marker reads as a valid instance.
        res = loaded("D")
        leaf = int(np.flatnonzero(res.hierarchy.leaf_mask)[0])
        cluster = int(res.nodes["mesh_cluster_index"][leaf])

        def poison(nodes, clusters):
            # type: (np.ndarray, np.ndarray) -> None
            nodes["instance_index"][leaf] = K_INVALID_INDEX

        index = self.build(res, poison)
        self.assertEqual(int(index.mesh_owner_instance[cluster]), -1)
        self.assertEqual(int(index.mesh_owner_part[cluster]), -1)
        self.assertEqual(int(index.cluster_space[cluster]), 0)

    def test_a_clean_copy_still_builds_the_same_space_table(self):
        # type: () -> None
        res = loaded("D")
        index = self.build(res)
        np.testing.assert_array_equal(index.cluster_space, res.hierarchy.cluster_space)
        np.testing.assert_array_equal(
            index.mesh_owner_instance, res.hierarchy.mesh_owner_instance
        )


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

    def test_double_sided_is_unspecified_until_something_answers_it(self):
        # type: () -> None
        unset = MaterialParams()
        self.assertIsNone(unset.double_sided)
        self.assertIs(unset.resolve_double_sided("/Tree/Materials/Tileable_TwoSided"), True)
        self.assertIs(unset.double_sided, True)
        # Resolving is idempotent and never re-reads the name, so a later call with
        # a different name cannot undo the first answer.
        self.assertIs(unset.resolve_double_sided("/Tree/Materials/Bark"), True)
        self.assertIs(unset.copy().double_sided, True)
        self.assertIs(unset.to_dict()["double_sided"], True)
        single = MaterialParams(double_sided=False)
        self.assertIs(single.resolve_double_sided("/Tree/Materials/TwoSided_Leaf"), False)
        self.assertIs(MaterialParams(double_sided=True).resolve_double_sided("/Tree/Bark"), True)
        self.assertIsNone(MaterialParams.from_dict({"alpha_clip": 0.5}).double_sided)
        self.assertIs(
            MaterialParams(double_sided=np.bool_(True)).double_sided,
            True,
            "numpy bool must be accepted",
        )
        for value in ("yes", [True], {"v": 1}):
            with self.assertRaises(AtreeFormatError):
                MaterialParams(double_sided=value)
            with self.assertRaises(AtreeFormatError):
                MaterialParams().double_sided = value
        for name, expected in (
            ("MAT_TWOSIDED_LEAF", True),
            ("Materials/twoSided_leaf", True),
            ("Materials/Two_Sided_Leaf", False),
            ("Bark", False),
            (None, False),
        ):
            self.assertIs(M.double_sided_from_name(name), expected)

    def test_table_is_the_only_place_the_name_rule_runs(self):
        # type: () -> None
        names = ["/Tree/Materials/Bark", "/Tree/Materials/TwoSided_Leaf", "/Tree/Tileable_TwoSided"]
        table = MaterialTable(
            names, [MaterialParams(), MaterialParams(double_sided=False), MaterialParams()]
        )
        # The unset rows take the answer of their own name, the explicit False wins
        # over the name, and readers always see a plain bool.
        self.assertEqual([table.double_sided(i) for i in range(3)], [False, False, True])
        self.assertTrue(all(row.double_sided is not None for row in table.materials))
        self.assertEqual([p.double_sided for p in table], [False, False, True])
        self.assertIs(table[0], table.params(0))
        self.assertIs(table.materials[0], table.params(0))
        self.assertIs(table.params(0), table[0])
        late = MaterialParams()
        table.set_params(2, late)
        self.assertIs(late.double_sided, True, "a set installed later must also be resolved")
        table.set_params(1, MaterialParams())
        self.assertEqual([table.double_sided(i) for i in range(3)], [False, True, True])
        with self.assertRaises(AtreeFormatError):
            table.set_params(0, "TwoSided")
        with self.assertRaises(AtreeFormatError):
            MaterialTable(names, [MaterialParams(), MaterialParams()])
        with self.assertRaises(AtreeFormatError):
            MaterialTable(names, ["TwoSided", "a", "b"])
        # A name only table resolves too, and the resolved bool is what a preset
        # stores, so the decision survives the file.
        again = MaterialTable.from_dict(json.loads(json.dumps(table.to_dict())))
        self.assertEqual([again.double_sided(i) for i in range(3)], [False, True, True])
        bare = MaterialTable.from_resource(loaded("D"))
        self.assertEqual(
            [bare.double_sided(i) for i in range(len(bare))],
            [name.lower().count("twosided") > 0 for name in bare.names],
        )
        self.assertEqual(bare.double_sided(0), True)

    def test_double_sided_survives_a_preset_round_trip(self):
        # type: () -> None
        table = MaterialTable(["/M/Bark", "/M/TwoSided_Leaf"])
        table.set_params(0, MaterialParams(double_sided=True))
        with tempfile.TemporaryDirectory(prefix="atree_ds_") as tmp:
            path = table.save_preset(Path(tmp) / "ds.json")
            text = path.read_text(encoding="ascii")
            self.assertIn('"double_sided": true', text)
            reloaded = MaterialTable.load_preset(path)
            self.assertEqual([reloaded.double_sided(i) for i in range(2)], [True, True])
            self.assertEqual(reloaded, table)

    def test_set_double_sided_is_the_edit_entry_point(self):
        # type: () -> None
        names = ["/Tree/Materials/TwoSided_Material", "/Tree/Materials/Tileable_Material"]
        table = MaterialTable(names)
        self.assertEqual([table.double_sided(i) for i in range(2)], [True, False])
        # The CLI verb and the UI checkbox must be able to turn a name derived True
        # off, and the name rule must never bring it back.
        self.assertIs(table.set_double_sided(0, False), False)
        self.assertIs(table.double_sided(0), False)
        self.assertIs(table.materials[0].double_sided, False)
        self.assertIs(list(table)[0].double_sided, False)
        self.assertIs(table.params(0).double_sided, False)
        self.assertIs(table[0], table.params(0))
        self.assertIs(table.set_double_sided(1, True), True)
        self.assertIs(table.double_sided(1), True)
        self.assertIs(table.materials[1].double_sided, True)
        # The stored value is explicit, so neither a rebuild over the same names nor a
        # preset round trip can lose the edit, and a neighbouring set_params leaves it.
        rebuilt = MaterialTable.from_dict(json.loads(json.dumps(table.to_dict())))
        self.assertEqual([rebuilt.double_sided(i) for i in range(2)], [False, True])
        self.assertEqual(rebuilt, table)
        table.set_params(0, MaterialParams())
        self.assertEqual([table.double_sided(i) for i in range(2)], [True, True])
        self.assertIs(table.set_double_sided(0, False), False)
        with tempfile.TemporaryDirectory(prefix="atree_ds_set_") as tmp:
            again = MaterialTable.load_preset(table.save_preset(Path(tmp) / "ds.json"))
            self.assertEqual([again.double_sided(i) for i in range(2)], [False, True])
        # Clearing the answer hands the row back to the name rule.
        self.assertIs(table.set_double_sided(0, None), True)
        self.assertIs(table.double_sided(0), True)
        # A numpy bool is the same answer, because a caller may read one out of a
        # structured array before handing it over.
        self.assertIs(table.set_double_sided(1, np.bool_(False)), False)
        self.assertEqual([table.double_sided(i) for i in range(2)], [True, False])
        for index in (2, -1, 99):
            with self.assertRaises(AtreeFormatError) as caught:
                table.set_double_sided(index, True)
            message = str(caught.exception)
            self.assertTrue(message.isascii(), message)
            self.assertNotIn("\n", message)
            self.assertEqual(message, "material index %d out of range 0..1" % index)
        for value in ("on", [True], {"v": 1}):
            with self.assertRaises(AtreeFormatError):
                table.set_double_sided(0, value)
        # Nothing was damaged by the refused calls, and the table stays iterable in the
        # exact size dev2 uploads, which is the surviving guarantee of contract 10.4.
        self.assertEqual([table.double_sided(i) for i in range(2)], [True, False])
        self.assertEqual(len(table), len(list(table)))
        self.assertEqual(len(table), len(table.materials))
        self.assertEqual(len(table), len(names))

    def test_from_dicts_accepts_every_key_alias(self):
        # type: () -> None
        rows = [
            {
                "name": "A/Materials/TwoSided_Bark",
                "base_color_map": "bc.TGA",
                "normal_map": "n.TGA",
                "alpha_clip": 0.4,
            },
            {
                "name": "A/Materials/Skin",
                "diffuse_texture": "d.TGA",
                "normal_texture": "t.TGA",
                "is_two_sided": True,
            },
            {"name": "A/Materials/Leaf", "base_color_map_path": "p.TGA", "two_sided": False},
        ]
        table = MaterialTable.from_dicts(rows)
        self.assertEqual(table.names, [row["name"] for row in rows])
        self.assertEqual(
            [table.base_color_map_path(i) for i in range(3)], ["bc.TGA", "d.TGA", "p.TGA"]
        )
        self.assertEqual([table.normal_map_path(i) for i in range(3)], ["n.TGA", "t.TGA", None])
        self.assertEqual(
            [table.alpha_clip(i) for i in range(3)], [0.4, DEFAULT_ALPHA_CLIP, DEFAULT_ALPHA_CLIP]
        )
        self.assertEqual([table.double_sided(i) for i in range(3)], [True, True, False])
        # A null alias is skipped, so a row that carries both spellings of a slot
        # still reads the one that holds a path.
        mixed = MaterialTable.from_dicts(
            [{"name": "M", "base_color_map_path": None, "base_color_map": "x.TGA"}]
        )
        self.assertEqual(mixed.base_color_map_path(0), "x.TGA")
        with self.assertRaises(AtreeFormatError):
            MaterialTable.from_dicts(["not a row"])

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

    #: The documents written by this branch. The repo wide ASCII rule belongs to
    #: ``tools/check_ascii.py``, which the integration gate runs over every text file,
    #: so this suite only has to guard its own sources: another owner's document must
    #: not turn the core tests red here, and a widened set only costs wall clock.
    OWNED_DOCS = ("ARCHITECTURE.md", "FORMAT.md")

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
            ROOT / "docs" / name
            for name in self.OWNED_DOCS
            if (ROOT / "docs" / name).is_file()
        ]
        for path in targets:
            raw = path.read_bytes()
            # max() is the C level scan, so a clean file costs one pass. Only a file
            # that actually fails pays for locating the offending byte.
            if max(raw, default=0) > 127:
                offset = next(i for i, b in enumerate(raw) if b > 127)
                self.fail(
                    "%s holds %d non ASCII bytes, first at offset %d line %d"
                    % (
                        path.name,
                        sum(1 for b in raw if b > 127),
                        offset,
                        raw.count(b"\n", 0, offset) + 1,
                    )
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
    print("total test wall time: %.2f s (%d ms)" % (elapsed, round(elapsed * 1000.0)))
    # The suite budget is a contract: the whole core layer must be checkable often
    # enough that it stays in a developer's loop, so the wall clock is asserted, not
    # just reported.
    print(
        "SUMMARY ran=%d failures=%d errors=%d skipped=%d wall_ms=%d budget_ms=%d"
        % (
            result.testsRun,
            len(result.failures),
            len(result.errors),
            len(getattr(result, "skipped", [])),
            round(elapsed * 1000.0),
            round(SUITE_BUDGET_SECONDS * 1000.0),
        )
    )
    if elapsed >= SUITE_BUDGET_SECONDS:
        print("FAIL: the core suite must stay under %g s" % SUITE_BUDGET_SECONDS)
        return 1
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
