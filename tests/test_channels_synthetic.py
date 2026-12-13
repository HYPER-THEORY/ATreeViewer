"""Decoder layer facts behind the visualization channels (owner dev1).

Requirement 4.5 promises a channel list that adapts to what an asset really
carries, and contract 9.2/9.3 turns that promise into rules. The GPU side of
those rules lives in ``tests/test_render_channels.py``; the CLI side feeds hand
made objects in ``tests/test_cli_protocol.py``. What nothing covered so far is
the layer both of them sit on: what ``AtreeResource.geometry`` actually decodes
for an attribute mix the four shipped assets never show.

This module builds synthetic assets with dev4's writer (consumed as a black box,
never modified) and proves, record by record:

* A1 the number of UV sets a cluster decodes equals ``num_tex_coords``, and the
  decode rows above it are genuinely empty instead of silently reused.
* A2 decoded vertex colors equal the written RGBA bytes, channel by channel.
* A3 decoded tangents equal the written octahedral pair and the sign flag keeps
  the parity the builder derived it from.
* A4 a voxel cluster always has a readable color lane (stride 12) even when the
  asset declares no vertex colors, while a mesh at stride 8 has none.
* A5 per brick material attribution at the core layer: one id per brick, plus
  the ``brick_counts`` / ``voxel_brick_index`` expansion into per voxel ids.
* A6 ``render.channels.available_channels`` returns the contract list for those
  assets, for both cluster kinds.

Deliberately NOT asserted here: ``render.geometry.element_ranges``. That is not
because the split is unproven -- dev2's expansion landed in phase 6, and
``tests/test_material_columns.py`` compares ``element_ranges`` against the core
columns for every cluster of both shipped assets. It is because this module
imports nothing but ``atreeviewer.core`` and ``atreeviewer.render.channels`` on
purpose, so it stays an independent oracle of the decode layer: A5 proves the
core side (one id per brick, and the ``brick_counts`` / ``voxel_brick_index``
expansion into per voxel ids) without borrowing the renderer's own arithmetic.

The writer's byte layout is already proven byte exact by
``tests/test_format_synthetic.py``; equality with what the writer intended is
therefore evidence about the decoder, not about the writer.

Run standalone: ``python tests/test_channels_synthetic.py``
"""

from __future__ import annotations

import os
import sys
import time
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FIXTURES = os.path.join(ROOT, "tests", "fixtures")
for entry in (ROOT, FIXTURES):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from atreeviewer.core.container import attribute_dtype  # noqa: E402
from atreeviewer.core import container as C  # noqa: E402
from atreeviewer.core import model as MODEL  # noqa: E402
from atreeviewer.core.resource import AtreeResource  # noqa: E402
from atreeviewer.render import channels  # noqa: E402

try:  # dev4's writers; the suite skips itself when they are absent
    import synth_assets  # noqa: E402
    import synth_atree  # noqa: E402
except ImportError:  # pragma: no cover - environment dependent
    synth_assets = None
    synth_atree = None

CACHE_DIR = os.path.join(ROOT, "cache", "selftest", "channels")

#: Wall clock ceiling for this module, from the phase 6 brief (core envelope).
SUITE_BUDGET_SECONDS = 2.0

MATERIAL_NAMES = ("MAT_CHAN_BARK", "MAT_CHAN_LEAF", "MAT_CHAN_TWOSIDED")

#: Per triangle material ids, deliberately non monotonic so the range encoding
#: has to emit several runs instead of one.
MESH_MATERIALS = (0, 0, 1, 2, 2, 0, 1, 1, 2, 0, 2, 1)

# ---------------------------------------------------------------------------
# v4 wire names (docs/NAMING.md A01, A02)
#
# dev6 renames the two payload arrays this suite reads as raw tables. Payload slot 4
# is the representation row table and slot 3 the voxel representation id run: the
# slot is the format fact (docs/FORMAT.md 2), the identifier is dev6's to improve, so
# the helper below is what the suite uses instead of the attribute name.
# ---------------------------------------------------------------------------
REPRESENTATION_ROWS = C.ARRAY_NAMES[4]
VOXEL_ROW_ID_RUN = C.ARRAY_NAMES[3]        # A02


def rep_rows(resource):
    # type: (object) -> np.ndarray
    """The representation row table of a loaded resource, by payload array index."""
    return getattr(resource, REPRESENTATION_ROWS)


def voxel_ids(resource):
    # type: (object) -> np.ndarray
    """The node span ids address this run (A02), reached by payload slot."""
    return getattr(resource, VOXEL_ROW_ID_RUN)


#: NAMING A09/Q1 has not settled the *spelling* of the part space value (A114/A115 move
#: the fixture default with it), so the two tags handed to the asset writer are read from
#: the module that defines them instead of being repeated as literals here.
PART_SPACE = next(getattr(MODEL, _n) for _n in ("SPACE_LOCAL", "SPACE_REPRESENTATION", "SPACE_PART") if hasattr(MODEL, _n))
ASSEMBLY_SPACE = MODEL.SPACE_ASSEMBLY


#: (brick position, occupied offsets, material). Occupancy counts differ per
#: brick (4, 1, 8, 16, 64) so a wrong expansion length cannot hide.
BRICK_PLAN = (    ((0, 0, 0), ((0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 1)), 0),
    ((2, -1, 3), ((1, 2, 3),), 1),
    (
        (-3, 2, -2),
        (
            (0, 0, 0), (1, 1, 1), (2, 2, 2), (3, 3, 3),
            (0, 3, 1), (3, 0, 2), (1, 0, 3), (2, 1, 0),
        ),
        2,
    ),
    ((1, 1, -3), tuple((x, y, z) for z in range(2) for y in range(2) for x in range(4)), 1),
    ((-1, 4, -4), tuple((x, y, z) for z in range(4) for y in range(4) for x in range(4)), 0),
)

#: num_tex_coords 1..4 with every attribute present, plus the bare mix whose
#: mesh stride is 8 and voxel stride is 12 (contract 9.3).
ASSET_PLAN = (
    ("uv4_full", 4, True, True),
    ("uv3_full", 3, True, True),
    ("uv2_full", 2, True, True),
    ("uv1_full", 1, True, True),
    ("uv1_bare", 1, False, False),
)

_TIMINGS = []  # type: list


def _record(label, seconds):
    # type: (str, float) -> None
    _TIMINGS.append((label, float(seconds)))


def _sphere(points):
    # type: (np.ndarray) -> np.ndarray
    pts = np.asarray(points, dtype=np.float64)
    center = pts.mean(axis=0)
    radius = float(np.sqrt(((pts - center) ** 2).sum(axis=1)).max()) if len(pts) else 0.0
    return np.array([center[0], center[1], center[2], radius * 1.01 + 1e-3], dtype=np.float32)


def _runs(values):
    # type: (list) -> int
    """Number of contiguous equal-value runs, i.e. the material ranges expected."""
    return sum(1 for index, value in enumerate(values) if index == 0 or value != values[index - 1])


def _write_asset(tag, num_tex_coords, has_tangents, has_vertex_colors):
    # type: (str, int, bool, bool) -> dict
    """One leaf-heavy tree: a mesh, two part voxel levels and an assembly proxy."""
    builder = synth_atree.AtreeBuilder(
        num_tex_coords=num_tex_coords,
        has_tangents=has_tangents,
        has_vertex_colors=has_vertex_colors,
    )
    for name in MATERIAL_NAMES:
        builder.add_material(name)

    mesh = builder.add_mesh_cluster(
        synth_atree.MeshSpec(
            synth_assets.CUBE_POSITIONS,
            synth_assets.CUBE_TRIANGLES,
            list(MESH_MATERIALS),
        )
    )

    def voxel_cluster(rows, lod_error, space):
        bricks = [
            synth_atree.BrickSpec(position, offsets, material=material)
            for position, offsets, material in rows
        ]
        index = builder.add_voxel_cluster(synth_atree.VoxelSpec(lod_error, bricks), space=space)
        return index, [row[2] for row in rows], [len(row[1]) for row in rows]

    coarse, coarse_materials, coarse_counts = voxel_cluster(BRICK_PLAN[:3], 0.5, PART_SPACE)
    fine, fine_materials, fine_counts = voxel_cluster(BRICK_PLAN, 0.125, PART_SPACE)
    proxy, proxy_materials, proxy_counts = voxel_cluster(BRICK_PLAN[3:], 2.0, ASSEMBLY_SPACE)

    part = builder.add_part(mesh, [coarse, fine])
    # A v4 instance is a placement only: docs/FORMAT.md 4 retired the part index, so
    # add_instance takes the matrix and nothing else. ``part`` above stays as the
    # fixture's own group bookkeeping.
    instance = builder.add_instance(
        synth_assets.make_transform(np.eye(3), (1.0, 2.0, 1.0), (0.5, 0.0, -0.25))
    )

    all_points = np.concatenate(
        [builder.world_positions(cluster) for cluster in range(len(builder.mesh_specs))], axis=0
    )
    box = {"bounds_min": all_points.min(axis=0), "bounds_max": all_points.max(axis=0)}
    sphere = _sphere(all_points)

    root = builder.add_node(
        child0=np.uint32(1),
        child1=np.uint32(2),
        voxel_clusters=[proxy],
        lod_error=np.float32(2.0),
        parent_lod_error=np.float32(1e10),
        mip_level=np.uint32(1),
        lod_sphere=sphere,
        **box
    )
    leaf_a = builder.add_node(
        instance_index=np.uint32(instance),
        mesh_cluster_index=np.uint32(mesh),
        voxel_clusters=[coarse, fine],
        lod_error=np.float32(0.5),
        parent_lod_error=np.float32(2.0),
        lod_sphere=sphere,
        **box
    )
    leaf_b = builder.add_node(
        instance_index=np.uint32(instance),
        voxel_clusters=[fine],
        lod_error=np.float32(0.125),
        parent_lod_error=np.float32(0.5),
        lod_sphere=sphere,
        **box
    )
    if (root, leaf_a, leaf_b) != (0, 1, 2):
        raise RuntimeError("nodes were not emitted in DFS preorder")

    os.makedirs(CACHE_DIR, exist_ok=True)
    path = os.path.join(CACHE_DIR, "%s.atree" % tag)
    start = time.perf_counter()
    manifest = builder.write(path, compress=False)
    _record("write %s" % tag, time.perf_counter() - start)
    start = time.perf_counter()
    resource = AtreeResource.load(path)
    _record("load %s" % tag, time.perf_counter() - start)

    return {
        "tag": tag,
        "path": path,
        "manifest": manifest,
        "res": resource,
        "num_tex_coords": num_tex_coords,
        "has_tangents": has_tangents,
        "has_vertex_colors": has_vertex_colors,
        "color_lane": 4 + (4 if has_tangents else 0),
        "mesh": int(mesh),
        "root": int(root),
        "leaf_a": int(leaf_a),
        "leaf_b": int(leaf_b),
        "voxel": {
            int(coarse): (coarse_materials, coarse_counts),
            int(fine): (fine_materials, fine_counts),
            int(proxy): (proxy_materials, proxy_counts),
        },
        "mesh_clusters": [int(mesh)],
        "voxel_clusters": [int(coarse), int(fine), int(proxy)],
        "clusters": [int(mesh), int(coarse), int(fine), int(proxy)],
        # The lists above are the order this helper was called with. docs/FORMAT.md 4
        # stores a node's span fine to coarse, which is the opposite of (coarse, fine),
        # so anything that has to name a level by position asks the builder what it
        # emitted (synth_atree.chain_of_node writes the same list pack() puts on disk)
        # instead of reading the argument order back off the manifest.
        "stored_levels": {
            int(root): [int(value) for value in builder.chain_of_node(root)],
            int(leaf_a): [int(value) for value in builder.chain_of_node(leaf_a)],
            int(leaf_b): [int(value) for value in builder.chain_of_node(leaf_b)],
        },
    }


_ASSETS = {}  # type: dict


def assets():
    # type: () -> dict
    """Build and load every synthetic asset once for the whole module."""
    if not _ASSETS:
        for tag, num_tex_coords, has_tangents, has_vertex_colors in ASSET_PLAN:
            _ASSETS[tag] = _write_asset(tag, num_tex_coords, has_tangents, has_vertex_colors)
    return _ASSETS


def record_view(asset, cluster):
    # type: (dict, int) -> tuple
    """``(records, stride, count, base)`` from the raw attribute stream.

    Built with the public layout helper and the cluster's own stride and offset,
    so it is an independent witness of the bytes the decoder was handed.
    """
    res = asset["res"]
    rec = rep_rows(res)[int(cluster)]
    voxel = res.is_voxel_cluster(int(cluster))
    stride = int(rec["voxel_attribute_stride"] if voxel else rec["attribute_stride"])
    offset = int(rec["voxel_attribute_offset"] if voxel else rec["attribute_offset"])
    count = int(rec["num_voxels"] if voxel else rec["num_verts"])
    stream = res.voxel_attributes if voxel else res.mesh_attributes
    has_colors = True if voxel else asset["has_vertex_colors"]
    dtype = attribute_dtype(
        stride, asset["has_tangents"], has_colors, asset["num_tex_coords"], res.uv_bits
    )
    records = np.frombuffer(stream, dtype=dtype, count=count, offset=offset)
    return records, stride, count, offset // stride


def _expected_channel_list(num_tex_coords, has_tangents, has_vertex_colors, voxel):
    # type: (int, bool, bool, bool) -> list
    """Contract 9.2/9.3 restated independently of ``channels``.

    ``vertex_normal`` and ``material_id`` are unconditional, ``vertex_tangent`` needs
    the header flag, ``vertex_color`` needs the flag *or* a voxel cluster, ``uvN`` needs
    ``num_tex_coords > N``, and the six material channels stay because contract 5 degrades
    a missing map to the constant color or the vertex normal instead of hiding the channel.
    The list is spelled out in dropdown order and never assembled from the module's own
    tuples, so a reordered ``ALL_CHANNELS`` fails here instead of moving with it.
    """
    out = ["vertex_normal"]
    if has_tangents:
        out.append("vertex_tangent")
    if has_vertex_colors or voxel:
        out.append("vertex_color")
    out.extend("uv%d" % index for index in range(num_tex_coords))
    out.append("material_id")
    out.extend(
        ["base_color", "world_normal", "roughness", "metallic", "specular", "subsurface_color"]
    )
    return out


NeedsSynth = unittest.skipIf(
    synth_assets is None or synth_atree is None, "synthetic asset writer is not present"
)


class SynthCase(unittest.TestCase):
    """Shared fixtures for the synthetic asset cases."""

    @classmethod
    def setUpClass(cls):
        # type: () -> None
        cls.A = assets()

    def geom(self, asset, cluster):
        # type: (dict, int) -> object
        return asset["res"].geometry(int(cluster))

    def ids(self, geo_or_array):
        # type: (object) -> np.ndarray
        value = getattr(geo_or_array, "element_material", geo_or_array)
        return np.asarray(value, dtype=np.int64)

    def assertIdsEqual(self, got, want, msg):
        # type: (object, object, str) -> None
        np.testing.assert_array_equal(
            self.ids(got), np.asarray(list(want), dtype=np.int64), err_msg=msg
        )


@NeedsSynth
class UvSetDecodeTest(SynthCase):
    """A1: the UV set count is the header count, and absent sets are absent."""

    def test_uv_set_count_matches_num_tex_coords(self):
        # type: () -> None
        for tag, num_tex_coords, _tangents, _colors in ASSET_PLAN:
            asset = self.A[tag]
            self.assertEqual(asset["res"].num_tex_coords, num_tex_coords, tag)
            for cluster in asset["clusters"]:
                geo = self.geom(asset, cluster)
                self.assertEqual(len(geo.uv_sets), num_tex_coords, "%s/%d" % (tag, cluster))
                for index, uv in enumerate(geo.uv_sets):
                    values = np.asarray(uv, dtype=np.float32)
                    self.assertEqual(values.shape, (geo.vertex_count, 2), "%s/%d/uv%d" % (tag, cluster, index))
                    self.assertTrue(bool(np.all(np.isfinite(values))), "%s/%d/uv%d" % (tag, cluster, index))
                summary = asset["res"].cluster_summary(cluster)
                self.assertEqual(summary["num_tex_coords"], num_tex_coords, "%s/%d" % (tag, cluster))
                self.assertEqual(geo.to_info()["uv_sets"], num_tex_coords, "%s/%d" % (tag, cluster))
                # The summary only describes the sets the decoder can fill.
                self.assertEqual(len(summary["uv_scale"]), num_tex_coords, "%s/%d" % (tag, cluster))
                self.assertEqual(len(summary["uv_bias"]), num_tex_coords, "%s/%d" % (tag, cluster))
                if num_tex_coords:
                    self.assertTrue(
                        all(float(row[0]) > 0.0 for row in summary["uv_scale"]), "%s/%d" % (tag, cluster)
                    )

    def test_sets_above_the_count_have_no_decode_range(self):
        # type: () -> None
        for tag, num_tex_coords, _tangents, _colors in ASSET_PLAN:
            asset = self.A[tag]
            for cluster in asset["clusters"]:
                info = asset["res"].decode_info(cluster)
                scale = np.asarray(info["uv_scale"], dtype=np.float32)
                bias = np.asarray(info["uv_bias"], dtype=np.float32)
                self.assertEqual(scale.shape, (4, 2), "%s/%d" % (tag, cluster))
                self.assertEqual(bias.shape, (4, 2), "%s/%d" % (tag, cluster))
                for index in range(num_tex_coords):
                    self.assertTrue(bool(np.all(scale[index] > 0.0)), "%s/%d live uv%d" % (tag, cluster, index))
                for index in range(num_tex_coords, 4):
                    self.assertTrue(
                        bool(np.all(scale[index] == 0.0)), "%s/%d uv%d scale is not dead" % (tag, cluster, index)
                    )
                    self.assertTrue(
                        bool(np.all(bias[index] == 0.0)), "%s/%d uv%d bias is not dead" % (tag, cluster, index)
                    )

    def test_uv_values_equal_the_quantized_lane(self):
        # type: () -> None
        for tag in ("uv4_full", "uv1_bare"):
            asset = self.A[tag]
            for cluster in asset["clusters"]:
                geo = self.geom(asset, cluster)
                records, _stride, _count, _base = record_view(asset, cluster)
                info = asset["res"].decode_info(cluster)
                for index in range(asset["num_tex_coords"]):
                    quantized = np.asarray(records["uv%d" % index], dtype=np.float32)
                    scale = np.asarray(info["uv_scale"][index], dtype=np.float32)
                    bias = np.asarray(info["uv_bias"][index], dtype=np.float32)
                    np.testing.assert_allclose(
                        np.asarray(geo.uv_sets[index], dtype=np.float32),
                        quantized * scale + bias,
                        rtol=0.0,
                        atol=1e-7,
                        err_msg="%s/%d uv%d payload" % (tag, cluster, index),
                    )


@NeedsSynth
class VertexColorDecodeTest(SynthCase):
    """A2: decoded RGBA equals the written bytes channel by channel."""

    def test_mesh_colors_equal_the_written_rgba(self):
        # type: () -> None
        asset = self.A["uv4_full"]
        cluster = asset["mesh"]
        geo = self.geom(asset, cluster)
        self.assertIsNotNone(geo.colors)
        self.assertTrue(geo.to_info()["has_colors"])
        decoded = np.asarray(geo.colors, dtype=np.float32)
        records, _stride, count, _base = record_view(asset, cluster)
        raw = np.asarray(records["color"], dtype=np.uint8)
        self.assertEqual(raw.shape, (count, 4), "mesh color lane width")
        self.assertEqual(decoded.shape, (count, 4))
        np.testing.assert_allclose(
            decoded, raw.astype(np.float32) * np.float32(1.0 / 255.0), rtol=0.0, atol=1e-7
        )
        self.assertEqual(np.rint(decoded * 255.0).astype(np.uint8).tolist(), raw.tolist())
        self.assertGreater(int(len(np.unique(raw))), 1, "colors must vary, not a flat fill")
        for channel in range(4):
            self.assertGreater(
                int(len(np.unique(raw[:, channel]))), 1, "color channel %d is constant" % channel
            )
        self.assertGreaterEqual(float(decoded.min()), 0.0)
        self.assertLessEqual(float(decoded.max()), 1.0)

    def test_first_record_matches_the_bytes_the_writer_reported(self):
        # type: () -> None
        asset = self.A["uv4_full"]
        lane = asset["color_lane"]
        by_cluster = {}
        for entry in asset["manifest"]["attributes"]:
            by_cluster[int(entry["cluster"])] = entry
        self.assertEqual(sorted(by_cluster), sorted(asset["clusters"]))
        for cluster in asset["clusters"]:
            written = list(by_cluster[cluster]["bytes"][lane : lane + 4])
            self.assertEqual(len(written), 4, "cluster %s record has no color lane" % cluster)
            decoded = np.asarray(self.geom(asset, cluster).colors, dtype=np.float32)[0]
            self.assertEqual(
                np.rint(decoded * 255.0).astype(np.uint8).tolist(),
                written,
                "cluster %s first decoded color" % cluster,
            )

    def test_voxel_colors_equal_the_written_rgba(self):
        # type: () -> None
        asset = self.A["uv4_full"]
        for cluster in asset["voxel_clusters"]:
            geo = self.geom(asset, cluster)
            self.assertIsNotNone(geo.colors, "voxel %d lost its colors" % cluster)
            decoded = np.asarray(geo.colors, dtype=np.float32)
            records, _stride, count, _base = record_view(asset, cluster)
            raw = np.asarray(records["color"], dtype=np.uint8)
            self.assertEqual(raw.shape, (count, 4), "voxel %d color lane width" % cluster)
            self.assertEqual(decoded.shape, (count, 4), "voxel %d" % cluster)
            np.testing.assert_allclose(
                decoded, raw.astype(np.float32) * np.float32(1.0 / 255.0),
                rtol=0.0, atol=1e-7, err_msg="voxel cluster %d colors" % cluster,
            )
            self.assertEqual(int(len(np.unique(raw, axis=0))), int(count), "voxel %d colors are a flat fill" % cluster)

    def test_colors_absent_for_a_mesh_without_the_flag(self):
        # type: () -> None
        asset = self.A["uv1_bare"]
        self.assertFalse(asset["has_vertex_colors"])
        self.assertFalse(asset["res"].has_vertex_colors)
        geo = self.geom(asset, asset["mesh"])
        self.assertIsNone(geo.colors)
        self.assertFalse(geo.to_info()["has_colors"])


@NeedsSynth
class TangentDecodeTest(SynthCase):
    """A3: decoded tangents equal the written pair and keep the parity lane."""

    def test_tangent_direction_matches_the_writers_reference_decode(self):
        # type: () -> None
        for tag in ("uv4_full", "uv1_full"):
            asset = self.A[tag]
            bits = asset["res"].normal_bits
            self.assertEqual(bits, synth_atree.NORMAL_BITS, tag)
            for cluster in asset["clusters"]:
                geo = self.geom(asset, cluster)
                self.assertIsNotNone(geo.tangents, "%s/%d" % (tag, cluster))
                decoded = np.asarray(geo.tangents, dtype=np.float32)
                records, _stride, count, _base = record_view(asset, cluster)
                self.assertEqual(decoded.shape, (count, 4), "%s/%d" % (tag, cluster))
                pair = np.asarray(records["tangent"], dtype=np.uint8)[:, :2]
                reference = np.stack(
                    [synth_atree.octahedron_decode_xy(int(x), int(y), bits) for x, y in pair]
                ).astype(np.float32)
                np.testing.assert_allclose(
                    decoded[:, :3], reference, rtol=0.0, atol=1e-6,
                    err_msg="%s/%d tangent direction" % (tag, cluster),
                )
                length = np.linalg.norm(decoded[:, :3], axis=1)
                self.assertLess(float(np.abs(length - 1.0).max()), 1e-5, "%s/%d" % (tag, cluster))

    def test_tangent_parity_is_the_sign_flag(self):
        # type: () -> None
        for tag in ("uv4_full", "uv1_full"):
            asset = self.A[tag]
            for cluster in asset["clusters"]:
                geo = self.geom(asset, cluster)
                records, _stride, count, base = record_view(asset, cluster)
                flag = np.asarray(records["tangent"], dtype=np.uint8)[:, 2]
                parity = (np.arange(count, dtype=np.int64) + int(base)) % 2
                np.testing.assert_array_equal(
                    flag,
                    np.where(parity == 0, np.uint8(0xFF), np.uint8(0x00)),
                    err_msg="%s/%d tangent flag byte" % (tag, cluster),
                )
                w = np.asarray(geo.tangents, dtype=np.float32)[:, 3]
                np.testing.assert_array_equal(
                    w,
                    np.where(parity == 0, np.float32(1.0), np.float32(-1.0)),
                    err_msg="%s/%d tangent handedness" % (tag, cluster),
                )
                self.assertGreater(int(np.count_nonzero(w > 0.0)), 0, "%s/%d lost positive w" % (tag, cluster))
                self.assertGreater(int(np.count_nonzero(w < 0.0)), 0, "%s/%d lost negative w" % (tag, cluster))
                self.assertTrue(bool(np.all(np.abs(w) == 1.0)), "%s/%d w is not a sign" % (tag, cluster))

    def test_tangent_is_not_the_uv_lane_of_a_four_uv_asset(self):
        # type: () -> None
        asset = self.A["uv4_full"]
        self.assertEqual(asset["num_tex_coords"], 4)
        for cluster in asset["clusters"]:
            geo = self.geom(asset, cluster)
            self.assertEqual(len(geo.uv_sets), 4, cluster)
            tangent = np.asarray(geo.tangents, dtype=np.float32)
            uv3 = np.asarray(geo.uv_sets[3], dtype=np.float32)
            self.assertTrue(bool(np.any(tangent[:, :3] < 0.0)), "%s tangent has no sign" % cluster)
            self.assertTrue(bool(np.all(uv3 >= 0.0)), "%s uv3 went negative" % cluster)
            self.assertFalse(
                bool(np.array_equal(tangent[:, :2], uv3)),
                "cluster %d reads the same values for tangent and uv3" % cluster,
            )

    def test_asset_without_tangents_decodes_none(self):
        # type: () -> None
        asset = self.A["uv1_bare"]
        self.assertFalse(asset["res"].has_tangents)
        for cluster in asset["clusters"]:
            self.assertIsNone(self.geom(asset, cluster).tangents, "cluster %d" % cluster)
            self.assertFalse(self.geom(asset, cluster).to_info()["has_tangents"], "cluster %d" % cluster)
            rec = rep_rows(asset["res"])[int(cluster)]
            voxel = asset["res"].is_voxel_cluster(int(cluster))
            # Exactly the flags the decoder is allowed to pass for this cluster:
            # a voxel cluster always has a color lane, a mesh has the header flag.
            names = attribute_dtype(
                int(rec["voxel_attribute_stride"] if voxel else rec["attribute_stride"]),
                False,
                bool(voxel),
                1,
                asset["res"].uv_bits,
            ).names
            self.assertNotIn("tangent", names, "cluster %d invented a tangent lane" % cluster)
            self.assertEqual("color" in names, bool(voxel), "cluster %d color lane" % cluster)


@NeedsSynth
class VoxelColorSlotTest(SynthCase):
    """A4: stride 12 voxels keep a readable color lane, stride 8 meshes do not."""

    def test_bare_asset_uses_the_documented_strides(self):
        # type: () -> None
        asset = self.A["uv1_bare"]
        manifest = asset["manifest"]
        self.assertEqual(manifest["mesh_attribute_stride"], 8)
        self.assertEqual(manifest["voxel_attribute_stride"], 12)
        self.assertEqual(manifest["num_tex_coords"], 1)
        self.assertFalse(manifest["has_tangents"])
        self.assertFalse(manifest["has_vertex_colors"])
        for cluster in asset["mesh_clusters"]:
            self.assertEqual(int(rep_rows(asset["res"])[cluster]["attribute_stride"]), 8, cluster)
            self.assertEqual(asset["res"].cluster_summary(cluster)["attribute_stride"], 8, cluster)
        for cluster in asset["voxel_clusters"]:
            self.assertEqual(int(rep_rows(asset["res"])[cluster]["voxel_attribute_stride"]), 12, cluster)
            self.assertEqual(asset["res"].cluster_summary(cluster)["attribute_stride"], 12, cluster)
        records, _stride, _count, _base = record_view(asset, asset["mesh_clusters"][0])
        self.assertEqual(records.dtype.itemsize, 8, "mesh record is not 8 bytes")
        records, _stride, _count, _base = record_view(asset, asset["voxel_clusters"][0])
        self.assertEqual(records.dtype.itemsize, 12, "voxel record is not 12 bytes")

    def test_voxel_color_lane_exists_and_is_readable(self):
        # type: () -> None
        asset = self.A["uv1_bare"]
        for cluster in asset["voxel_clusters"]:
            geo = self.geom(asset, cluster)
            records, _stride, count, _base = record_view(asset, cluster)
            self.assertIn("color", records.dtype.names, cluster)
            raw = np.asarray(records["color"], dtype=np.uint8)
            self.assertEqual(raw.shape, (count, 4), cluster)
            np.testing.assert_array_equal(raw, np.full((count, 4), 255, np.uint8))
            decoded = np.asarray(geo.colors, dtype=np.float32)
            self.assertEqual(decoded.shape, (count, 4), cluster)
            np.testing.assert_allclose(
                decoded, np.ones((count, 4), np.float32), rtol=0.0, atol=1e-6,
                err_msg="cluster %d color slot is not readable" % cluster,
            )
            self.assertTrue(asset["res"].cluster_summary(cluster)["has_colors"], cluster)
            self.assertTrue(geo.to_info()["has_colors"], cluster)

    def test_mesh_color_lane_is_absent_at_stride_eight(self):
        # type: () -> None
        asset = self.A["uv1_bare"]
        cluster = asset["mesh"]
        self.assertNotIn(
            "color",
            attribute_dtype(8, False, False, 1, asset["res"].uv_bits).names,
            "a stride 8 mesh dtype invented a color lane",
        )
        self.assertIn(
            "color",
            attribute_dtype(12, False, True, 1, asset["res"].uv_bits).names,
            "a stride 12 voxel dtype has no color lane",
        )
        records, _stride, _count, _base = record_view(asset, cluster)
        self.assertNotIn("color", records.dtype.names, cluster)
        self.assertIsNone(self.geom(asset, cluster).colors, cluster)
        self.assertFalse(asset["res"].cluster_summary(cluster)["has_colors"], cluster)

    def test_bare_voxel_still_offers_the_vertex_color_channel(self):
        # type: () -> None
        asset = self.A["uv1_bare"]
        mesh_channels = channels.available_channels(asset["res"], asset["mesh"])
        self.assertNotIn(channels.VERTEX_COLOR, mesh_channels)
        for cluster in asset["voxel_clusters"]:
            self.assertIn(
                channels.VERTEX_COLOR,
                channels.available_channels(asset["res"], cluster),
                "voxel cluster %d hid vertex_color" % cluster,
            )


@NeedsSynth
class PerBrickMaterialTest(SynthCase):
    """A5: one material id per brick, and the per voxel expansion is exact."""

    def test_material_ids_are_per_brick(self):
        # type: () -> None
        for tag in ("uv4_full", "uv1_bare"):
            asset = self.A[tag]
            for cluster, (materials, counts) in asset["voxel"].items():
                geo = self.geom(asset, cluster)
                self.assertTrue(geo.is_voxel, "%s/%d" % (tag, cluster))
                self.assertEqual(geo.brick_count, len(materials), "%s/%d" % (tag, cluster))
                self.assertEqual(geo.element_material.size, geo.brick_count, "%s/%d" % (tag, cluster))
                self.assertEqual(np.asarray(geo.brick_counts).tolist(), counts, "%s/%d" % (tag, cluster))
                self.assertEqual(int(geo.brick_counts.sum()), geo.vertex_count, "%s/%d" % (tag, cluster))
                self.assertEqual(geo.voxel_brick_index.size, geo.vertex_count, "%s/%d" % (tag, cluster))
                self.assertIdsEqual(geo, materials, "%s/%d element_material" % (tag, cluster))
                self.assertIdsEqual(
                    asset["res"].material_ids_of_cluster(cluster),
                    materials,
                    "%s/%d material_ids_of_cluster" % (tag, cluster),
                )
                summary = asset["res"].cluster_summary(cluster)
                self.assertEqual(summary["bricks"], len(materials), "%s/%d" % (tag, cluster))
                self.assertEqual(summary["voxels"], int(sum(counts)), "%s/%d" % (tag, cluster))
                self.assertEqual(summary["materials"], sorted(set(materials)), "%s/%d" % (tag, cluster))

    def test_ranges_tile_the_bricks(self):
        # type: () -> None
        asset = self.A["uv4_full"]
        for cluster, (materials, _counts) in asset["voxel"].items():
            rec = rep_rows(asset["res"])[cluster]
            first = int(rec["first_material_range"])
            count = int(rec["num_material_ranges"])
            self.assertEqual(count, _runs(materials), "cluster %d range count" % cluster)
            ranges = asset["res"].material_ranges[first : first + count]
            covered = sum(int(row["num_elements"]) for row in ranges)
            self.assertEqual(covered, len(materials), "cluster %d ranges do not tile the bricks" % cluster)
            cursor = 0
            for row in ranges:
                start = int(row["first_element"])
                length = int(row["num_elements"])
                material = int(row["material_index"])
                self.assertEqual(start, cursor, "cluster %d range order" % cluster)
                self.assertEqual(
                    materials[start : start + length],
                    [material] * length,
                    "cluster %d range %d..%d is not material %d" % (cluster, start, start + length, material),
                )
                cursor += length
            self.assertEqual(cursor, len(materials), "cluster %d ranges stop early" % cluster)

    def test_per_brick_expands_to_per_voxel(self):
        # type: () -> None
        for tag in ("uv4_full", "uv1_bare"):
            asset = self.A[tag]
            for cluster, (materials, counts) in asset["voxel"].items():
                geo = self.geom(asset, cluster)
                per_brick = self.ids(geo)
                brick_counts = np.asarray(geo.brick_counts, dtype=np.int64)
                brick_index = np.asarray(geo.voxel_brick_index, dtype=np.int64)
                repeated = np.repeat(per_brick, brick_counts)
                gathered = per_brick[brick_index]
                np.testing.assert_array_equal(
                    repeated, gathered, err_msg="%s/%d repeat and gather disagree" % (tag, cluster)
                )
                expected = np.repeat(
                    np.asarray(materials, dtype=np.int64), np.asarray(counts, dtype=np.int64)
                )
                np.testing.assert_array_equal(
                    repeated, expected, err_msg="%s/%d per voxel material expectation" % (tag, cluster)
                )
                self.assertEqual(repeated.size, geo.vertex_count, "%s/%d" % (tag, cluster))
                starts = np.concatenate(([0], np.cumsum(brick_counts)[:-1]))
                for brick in range(len(materials)):
                    run = repeated[int(starts[brick]) : int(starts[brick]) + int(brick_counts[brick])]
                    self.assertEqual(run.size, int(counts[brick]), "%s/%d brick %d" % (tag, cluster, brick))
                    self.assertTrue(
                        bool(np.all(run == int(materials[brick]))),
                        "%s/%d brick %d spans two materials" % (tag, cluster, brick),
                    )

    def test_mesh_materials_are_per_triangle(self):
        # type: () -> None
        asset = self.A["uv4_full"]
        geo = self.geom(asset, asset["mesh"])
        self.assertIdsEqual(geo, list(MESH_MATERIALS), "mesh element_material")
        self.assertEqual(geo.element_material.size, geo.indices.size // 3)
        self.assertEqual(asset["res"].cluster_summary(asset["mesh"])["triangles"], len(MESH_MATERIALS))
        self.assertEqual(geo.brick_count, 0)
        self.assertEqual(geo.brick_counts.size, 0)
        self.assertEqual(geo.voxel_brick_index.size, 0)

    def test_material_ids_point_at_real_materials(self):
        # type: () -> None
        asset = self.A["uv4_full"]
        names = list(asset["manifest"]["material_names"])
        self.assertEqual(names, list(MATERIAL_NAMES))
        self.assertEqual(list(asset["res"].material_names), names)
        expected_sets = {
            cluster: sorted({int(value) for value in materials})
            for cluster, (materials, _counts) in asset["voxel"].items()
        }
        self.assertEqual(sorted(expected_sets), sorted(asset["voxel_clusters"]))
        for cluster, expected in sorted(expected_sets.items()):
            ids = np.asarray(asset["res"].material_ids_of_cluster(cluster), dtype=np.int64)
            self.assertTrue(bool(np.all(ids >= 0)), "cluster %d names a negative material" % cluster)
            self.assertTrue(bool(np.all(ids < len(names))), "cluster %d names a missing material" % cluster)
            self.assertEqual(sorted({int(value) for value in ids}), expected, "cluster %d" % cluster)
            summary = asset["res"].cluster_summary(cluster)
            self.assertEqual(summary["material_names"], [names[i] for i in expected], cluster)


@NeedsSynth
class ChannelAvailabilityTest(SynthCase):
    """A6: the channel list each asset gets to show, from the decoded facts."""

    def test_expected_helper_matches_the_contract_literal(self):
        # type: () -> None
        self.assertEqual(
            _expected_channel_list(4, True, True, True),
            [
                "vertex_normal",
                "vertex_tangent",
                "vertex_color",
                "uv0",
                "uv1",
                "uv2",
                "uv3",
                "material_id",
                "base_color",
                "world_normal",
                "roughness",
                "metallic",
                "specular",
                "subsurface_color",
            ],
        )
        self.assertEqual(
            _expected_channel_list(1, False, False, False),
            [
                "vertex_normal",
                "uv0",
                "material_id",
                "base_color",
                "world_normal",
                "roughness",
                "metallic",
                "specular",
                "subsurface_color",
            ],
        )
        self.assertEqual(
            _expected_channel_list(1, False, False, True)[:4],
            ["vertex_normal", "vertex_color", "uv0", "material_id"],
        )
        self.assertEqual(
            _expected_channel_list(2, True, False, False)[:6],
            ["vertex_normal", "vertex_tangent", "uv0", "uv1", "material_id", "base_color"],
        )

    def test_available_channels_per_asset_and_kind(self):
        # type: () -> None
        for tag, num_tex_coords, has_tangents, has_colors in ASSET_PLAN:
            asset = self.A[tag]
            for cluster in asset["clusters"]:
                voxel = asset["res"].is_voxel_cluster(cluster)
                expected = _expected_channel_list(num_tex_coords, has_tangents, has_colors, voxel)
                self.assertEqual(
                    channels.available_channels(asset["res"], cluster),
                    expected,
                    "%s cluster %d (%s)" % (tag, cluster, "voxel" if voxel else "mesh"),
                )

    def test_full_asset_offers_every_channel(self):
        # type: () -> None
        asset = self.A["uv4_full"]
        self.assertEqual(channels.UV_CHANNELS, ("uv0", "uv1", "uv2", "uv3"))
        self.assertEqual(
            channels.ALL_CHANNELS[-6:],
            ["base_color", "world_normal", "roughness", "metallic", "specular", "subsurface_color"],
        )
        self.assertEqual(channels.VERTEX_CHANNELS, tuple(channels.ALL_CHANNELS[:8]))
        for cluster in asset["clusters"]:
            self.assertEqual(channels.available_channels(asset["res"], cluster), channels.ALL_CHANNELS)
        codes = [channels.channel_code(name) for name in channels.ALL_CHANNELS]
        self.assertEqual(sorted(codes), list(range(len(codes))))
        self.assertEqual(
            [channels.channel_name(code) for code in codes], channels.ALL_CHANNELS
        )

    def test_uv_sets_are_gated_one_by_one(self):
        # type: () -> None
        for tag, num_tex_coords, _tangents, _colors in ASSET_PLAN:
            asset = self.A[tag]
            for cluster in asset["clusters"]:
                got = channels.available_channels(asset["res"], cluster)
                for index in range(num_tex_coords):
                    self.assertIn("uv%d" % index, got, "%s/%d hides a live uv set" % (tag, cluster))
                for index in range(num_tex_coords, 4):
                    self.assertNotIn(
                        "uv%d" % index, got, "%s/%d offers uv%d it cannot decode" % (tag, cluster, index)
                    )

    def test_cluster_argument_decides_vertex_color(self):
        # type: () -> None
        asset = self.A["uv1_bare"]
        self.assertNotIn(channels.VERTEX_COLOR, channels.available_channels(asset["res"]))
        voxel = asset["voxel_clusters"][0]
        self.assertIn(channels.VERTEX_COLOR, channels.available_channels(asset["res"], voxel))
        self.assertIn(
            channels.VERTEX_COLOR,
            channels.available_channels(asset["res"], self.geom(asset, voxel)),
            "a Geometry argument must read as a voxel cluster",
        )
        self.assertNotIn(
            channels.VERTEX_COLOR,
            channels.available_channels(asset["res"], self.geom(asset, asset["mesh"])),
            "a mesh Geometry must not inherit the voxel color slot",
        )
        for cluster in asset["voxel_clusters"]:
            self.assertTrue(channels.cluster_is_voxel(asset["res"], cluster), cluster)
        self.assertFalse(channels.cluster_is_voxel(asset["res"], asset["mesh"]))
        self.assertIsNone(channels.cluster_is_voxel(asset["res"], None))
        self.assertTrue(channels.cluster_is_voxel(asset["res"], self.geom(asset, voxel)))

    def test_describe_channels_explains_what_it_hid(self):
        # type: () -> None
        asset = self.A["uv1_bare"]
        rows = {row["name"]: row for row in channels.describe_channels(asset["res"], asset["mesh"])}
        self.assertEqual(sorted(rows), sorted(channels.ALL_CHANNELS))
        self.assertFalse(rows["vertex_tangent"]["available"])
        self.assertEqual(rows["vertex_tangent"]["reason"], "asset stream carries no tangents")
        self.assertFalse(rows["vertex_color"]["available"])
        self.assertEqual(rows["vertex_color"]["reason"], "asset stream carries no vertex colors")
        for name in ("uv1", "uv2", "uv3"):
            self.assertFalse(rows[name]["available"], name)
            self.assertEqual(rows[name]["reason"], "asset has only 1 UV set(s)", name)
        for name in ("material_id", "vertex_normal", "uv0"):
            self.assertTrue(rows[name]["available"], name)
            self.assertEqual(rows[name]["reason"], "", name)
            self.assertEqual(rows[name]["code"], channels.channel_code(name), name)
        voxel_rows = {
            row["name"]: row for row in channels.describe_channels(asset["res"], asset["voxel_clusters"][0])
        }
        self.assertTrue(voxel_rows["vertex_color"]["available"])
        self.assertEqual(voxel_rows["vertex_color"]["reason"], "")
        self.assertIs(voxel_rows["material_id"]["voxel_cluster"], True)
        mesh_rows = rows
        self.assertIs(mesh_rows["material_id"]["voxel_cluster"], False)
        self.assertEqual(
            [row["name"] for row in voxel_rows.values() if row["group"] == "material"],
            list(channels.MATERIAL_CHANNELS),
        )

    def test_material_channels_stay_and_map_presence_tells_the_truth(self):
        # type: () -> None
        """Contract 5 degraded instead of vanishing, which is now provable.

        An untextured table used to hide ``base_color``/``detailed_normal`` out of the
        dropdown. With a shading model the channel is the model's output rather than a
        texture slot, so all six material channels are offered whatever the table says and
        the "there is no map behind this" information moved to ``map_presence``: the overlay
        can say "flat constant" next to a channel that still paints something.
        """
        asset = self.A["uv4_full"]
        mesh_geo = self.geom(asset, asset["mesh"])
        voxel_geo = self.geom(asset, asset["voxel_clusters"][0])
        untextured = {
            "has_tangents": True,
            "has_vertex_colors": True,
            "num_tex_coords": 4,
            "materials": [{"name": "MAT_CHAN_BARK"}, {"name": "MAT_CHAN_LEAF"}],
        }
        textured = {
            "has_tangents": True,
            "has_vertex_colors": True,
            "num_tex_coords": 4,
            "materials": [
                {"name": "MAT_CHAN_BARK", "base_color_map_path": "textures/bark.png"},
                {"name": "MAT_CHAN_LEAF", "normal_map_path": "textures/leaf.png"},
            ],
        }
        for table in (untextured, textured):
            self.assertEqual(
                channels.available_channels(table, mesh_geo),
                channels.ALL_CHANNELS,
                "a table must not remove a shading model output from the dropdown",
            )
            self.assertEqual(
                {
                    row["name"]: row["reason"]
                    for row in channels.describe_channels(table, mesh_geo)
                    if row["name"] in channels.MATERIAL_CHANNELS
                },
                {name: "" for name in channels.MATERIAL_CHANNELS},
            )
        self.assertEqual(
            channels.map_presence(untextured, mesh_geo), (False, False, True), "known but untextured"
        )
        self.assertEqual(
            channels.map_presence(textured, mesh_geo), (True, True, True), "both maps assigned"
        )
        self.assertEqual(
            channels.map_presence({"has_tangents": True, "num_tex_coords": 4}, mesh_geo)[2],
            False,
            "no table at all must report the maps as unknown",
        )
        self.assertEqual(
            channels.available_channels({"has_tangents": True, "num_tex_coords": 4}, mesh_geo),
            _expected_channel_list(4, True, False, False),
            "an unknown table keeps every material channel and hides only the color slot",
        )
        self.assertIn(channels.VERTEX_COLOR, channels.available_channels(textured, voxel_geo))


def main():
    # type: () -> int
    """Standalone runner: prints the timings and holds the module budget."""
    start = time.perf_counter()
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    total = time.perf_counter() - start
    print("")
    for label, seconds in _TIMINGS:
        print("  %-24s %8.1f ms" % (label, seconds * 1000.0))
    print("  %-24s %8.1f ms" % ("module total", total * 1000.0))
    if total > SUITE_BUDGET_SECONDS:
        print("  BUDGET EXCEEDED: %.2fs over the %.2fs ceiling" % (total, SUITE_BUDGET_SECONDS))
    return 0 if result.wasSuccessful() and total <= SUITE_BUDGET_SECONDS else 1


if __name__ == "__main__":
    sys.exit(main())
