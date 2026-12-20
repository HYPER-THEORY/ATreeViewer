"""Decoder layer facts behind the visualization channels (owner dev1).

Requirement 4.5 promises a channel list that adapts to what an asset really
carries, and contract 9.2/9.3 turns that promise into rules. The GPU side of
those rules lives in ``tests/test_render_channels.py``; the CLI side feeds hand
made objects in ``tests/test_cli_protocol.py``. What nothing covered so far is
the layer both of them sit on: what ``AtreeResource.geometry`` actually decodes
for an attribute mix the four shipped assets never show.

This module builds synthetic assets with dev4's writer (consumed as a black box,
never modified) and proves, record by record:

* A1 the number of UV sets a representation decodes equals ``num_tex_coords``, and the
  decode rows above it are genuinely empty instead of silently reused.
* A2 decoded vertex colors equal the written RGBA bytes, channel by channel.
* A3 decoded tangents equal the written octahedral pair and the sign flag keeps
  the parity the builder derived it from.
* A4 the merged format 5 stream lays a colour field into every record of both kinds:
  a voxel always decodes a readable colour lane (when the header enables the NDF its
  alpha carries that payload even on an asset without vertex colours), while a mesh of
  such an asset holds the builder's white fill in the field and reports no decoded
  colours -- the flag answers the data, not the field.
* A5 per brick material attribution at the core layer: one id per brick, plus
  the ``brick_counts`` / ``voxel_brick_index`` expansion into per voxel ids.
* A6 ``render.channels.available_channels`` returns the contract list for those
  assets, for both representation kinds.

Deliberately NOT asserted here: ``render.geometry.element_ranges``. That is not
because the split is unproven -- dev2's expansion landed in phase 6, and
``tests/test_material_columns.py`` compares ``element_ranges`` against the core
columns for every representation of both shipped assets. It is because this module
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
from atreeviewer.core.errors import AtreeFormatError  # noqa: E402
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
# v4 wire names (docs/NAMING.md A01, A02, A43)
#
# The row table the channels are packed from is payload slot 4 and the voxel id run is
# slot 3: the slots are the format facts docs/FORMAT.md 2 states, the identifiers are
# the reader's. Slot 4 is labelled ``representations``, which is the ``representations
# (node)`` method, while the table itself is the attribute ``representation_rows``, so
# the attribute is spelled and the slot is only recorded here as the reason it exists.
# ---------------------------------------------------------------------------
REPRESENTATION_ROWS = "representation_rows"
VOXEL_ROW_ID_RUN = C.ARRAY_NAMES[3]        # A02


def rep_rows(resource):
    # type: (object) -> np.ndarray
    """The representation row table of a loaded resource, by reader attribute name."""
    return getattr(resource, REPRESENTATION_ROWS)


def voxel_ids(resource):
    # type: (object) -> np.ndarray
    """The node span ids address this run (A02), reached through its payload slot."""
    return getattr(resource, VOXEL_ROW_ID_RUN)


#: NAMING A09/Q1 has not settled the *spelling* of the local space value (A114/A115 move
#: the fixture default with it), so the two tags handed to the asset writer are read from
#: the module that defines them instead of being repeated as literals here.
LOCAL_SPACE = MODEL.SPACE_LOCAL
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
    """One leaf-heavy tree: a mesh, two local space voxel levels and an assembly proxy."""
    builder = synth_atree.AtreeBuilder(
        num_tex_coords=num_tex_coords,
        has_tangents=has_tangents,
        has_vertex_colors=has_vertex_colors,
    )
    for name in MATERIAL_NAMES:
        builder.add_material(name)

    mesh = builder.add_mesh_representation(
        synth_atree.MeshSpec(
            synth_assets.CUBE_POSITIONS,
            synth_assets.CUBE_TRIANGLES,
            list(MESH_MATERIALS),
        )
    )

    def voxel_representation(rows, lod_error, space):
        bricks = [
            synth_atree.BrickSpec(position, offsets, material=material)
            for position, offsets, material in rows
        ]
        index = builder.add_voxel_representation(synth_atree.VoxelSpec(lod_error, bricks), space=space)
        return index, [row[2] for row in rows], [len(row[1]) for row in rows]

    coarse, coarse_materials, coarse_counts = voxel_representation(BRICK_PLAN[:3], 0.5, LOCAL_SPACE)
    fine, fine_materials, fine_counts = voxel_representation(BRICK_PLAN, 0.125, LOCAL_SPACE)
    proxy, proxy_materials, proxy_counts = voxel_representation(BRICK_PLAN[3:], 2.0, ASSEMBLY_SPACE)

    group_id = builder.add_group(mesh, [coarse, fine])
    # A v4 instance is a placement only: docs/FORMAT.md 4 retired the source index, so
    # add_instance takes the matrix and nothing else. ``group_id`` above is the
    # fixture's own grouping bookkeeping, which is what the builder means by a
    # source mesh.
    instance = builder.add_instance(
        synth_assets.make_transform(np.eye(3), (1.0, 2.0, 1.0), (0.5, 0.0, -0.25))
    )

    all_points = np.concatenate(
        [builder.world_positions(representation) for representation in range(len(builder.mesh_specs))], axis=0
    )
    box = {"bounds_min": all_points.min(axis=0), "bounds_max": all_points.max(axis=0)}
    sphere = _sphere(all_points)

    root = builder.add_node(
        child0=np.uint32(1),
        child1=np.uint32(2),
        voxel_representations=[proxy],
        lod_error=np.float32(2.0),
        parent_lod_error=np.float32(1e10),
        mip_level=np.uint32(1),
        lod_sphere=sphere,
        **box
    )
    leaf_a = builder.add_node(
        instance_index=np.uint32(instance),
        mesh_representation_index=np.uint32(mesh),
        voxel_representations=[coarse, fine],
        lod_error=np.float32(0.5),
        parent_lod_error=np.float32(2.0),
        lod_sphere=sphere,
        **box
    )
    leaf_b = builder.add_node(
        instance_index=np.uint32(instance),
        voxel_representations=[fine],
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
        "mesh_representations": [int(mesh)],
        "voxel_representations": [int(coarse), int(fine), int(proxy)],
        "representations": [int(mesh), int(coarse), int(fine), int(proxy)],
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
    """Build and load every synthetic asset once for the whole module.

    The whole suite reads format through dev4's writer. While that writer still emits a
    container the merged reader refuses (it is being ported to format 5 on the fixture
    lane), the bake is not a property of any case here: stop the class with a greppable
    BLOCKED skip rather than an error, so the debt is counted and the suite stays honest
    (contract 9.4). Once the v5 writer lands the bake loads and every case runs.
    """
    if not _ASSETS:
        try:
            for tag, num_tex_coords, has_tangents, has_vertex_colors in ASSET_PLAN:
                _ASSETS[tag] = _write_asset(tag, num_tex_coords, has_tangents, has_vertex_colors)
        except AtreeFormatError as error:
            _ASSETS.clear()
            raise unittest.SkipTest(
                "BLOCKED(owner dev4, tests/fixtures/synth_atree v5 writer): "
                "the synthetic bake is refused by the reader: %s" % error
            )
    return _ASSETS


def record_view(asset, representation_index):
    # type: (dict, int) -> tuple
    """``(records, stride, count, base)`` from the raw attribute stream.

    Built with the public layout helper and the representation's own offset, so it is an
    independent witness of the bytes the decoder was handed. FORMAT 5 has one stream and one
    stride, so the only choice this helper makes per representation is whether the row count
    is triangles' vertices or voxels.
    """
    res = asset["res"]
    rec = rep_rows(res)[int(representation_index)]
    voxel = res.is_voxel_representation(int(representation_index))
    stride = int(rec["attribute_stride"])
    offset = int(rec["attribute_offset"])
    count = int(rec["num_voxels"] if voxel else rec["num_verts"])
    stream = res.attributes
    dtype = attribute_dtype(
        stride, asset["has_tangents"], asset["has_vertex_colors"],
        asset["num_tex_coords"], res.uv_bits,
    )
    records = np.frombuffer(stream, dtype=dtype, count=count, offset=offset)
    return records, stride, count, offset // stride


def _expected_channel_list(num_tex_coords, has_tangents, has_vertex_colors, voxel):
    # type: (int, bool, bool, bool) -> list
    """Contract 9.2 and 10.41 ruling 3 restated independently of ``channels``.

    FORMAT 5 merged the two attribute streams, so every record of either kind carries a
    colour field -- that is a byte fact the reader never denies. What the flags decide is
    whether the field is *offered* as a channel: ``vertex_normal`` and ``material_id`` are
    unconditional, ``vertex_color`` is offered for every voxel (its lane holds the baked
    colour with the NDF payload in alpha) and for a mesh only when ``has_vertex_colors``
    says the bytes are source data, because a mesh of an asset without the flag holds the
    white fill and the channel would paint the placeholder (contract 9.2, 10.41 ruling 3).
    ``vertex_tangent`` needs the header flag, ``uvN`` needs ``num_tex_coords > N``, and the
    six material channels stay because contract 5 degrades a missing map to the constant
    color or the vertex normal instead of hiding the channel.
    The list is spelled out in dropdown order (docs/CONTRACT.md section 4: normal, tangent,
    color, uv0..uv3, material) and never assembled from the module's own tuples, so a
    reordered ``ALL_CHANNELS`` fails here instead of moving with it.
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

    def geom(self, asset, representation_index):
        # type: (dict, int) -> object
        return asset["res"].geometry(int(representation_index))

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
            for representation in asset["representations"]:
                geo = self.geom(asset, representation)
                self.assertEqual(len(geo.uv_sets), num_tex_coords, "%s/%d" % (tag, representation))
                for index, uv in enumerate(geo.uv_sets):
                    values = np.asarray(uv, dtype=np.float32)
                    self.assertEqual(values.shape, (geo.vertex_count, 2), "%s/%d/uv%d" % (tag, representation, index))
                    self.assertTrue(bool(np.all(np.isfinite(values))), "%s/%d/uv%d" % (tag, representation, index))
                summary = asset["res"].representation_summary(representation)
                self.assertEqual(summary["num_tex_coords"], num_tex_coords, "%s/%d" % (tag, representation))
                self.assertEqual(geo.to_info()["uv_sets"], num_tex_coords, "%s/%d" % (tag, representation))
                # The summary only describes the sets the decoder can fill.
                self.assertEqual(len(summary["uv_scale"]), num_tex_coords, "%s/%d" % (tag, representation))
                self.assertEqual(len(summary["uv_bias"]), num_tex_coords, "%s/%d" % (tag, representation))
                if num_tex_coords:
                    self.assertTrue(
                        all(float(row[0]) > 0.0 for row in summary["uv_scale"]), "%s/%d" % (tag, representation)
                    )

    def test_sets_above_the_count_have_no_decode_range(self):
        # type: () -> None
        for tag, num_tex_coords, _tangents, _colors in ASSET_PLAN:
            asset = self.A[tag]
            for representation in asset["representations"]:
                info = asset["res"].decode_info(representation)
                scale = np.asarray(info["uv_scale"], dtype=np.float32)
                bias = np.asarray(info["uv_bias"], dtype=np.float32)
                self.assertEqual(scale.shape, (4, 2), "%s/%d" % (tag, representation))
                self.assertEqual(bias.shape, (4, 2), "%s/%d" % (tag, representation))
                for index in range(num_tex_coords):
                    self.assertTrue(bool(np.all(scale[index] > 0.0)), "%s/%d live uv%d" % (tag, representation, index))
                for index in range(num_tex_coords, 4):
                    self.assertTrue(
                        bool(np.all(scale[index] == 0.0)), "%s/%d uv%d scale is not dead" % (tag, representation, index)
                    )
                    self.assertTrue(
                        bool(np.all(bias[index] == 0.0)), "%s/%d uv%d bias is not dead" % (tag, representation, index)
                    )

    def test_uv_values_equal_the_quantized_lane(self):
        # type: () -> None
        for tag in ("uv4_full", "uv1_bare"):
            asset = self.A[tag]
            for representation in asset["representations"]:
                geo = self.geom(asset, representation)
                records, _stride, _count, _base = record_view(asset, representation)
                info = asset["res"].decode_info(representation)
                for index in range(asset["num_tex_coords"]):
                    quantized = np.asarray(records["uv%d" % index], dtype=np.float32)
                    scale = np.asarray(info["uv_scale"][index], dtype=np.float32)
                    bias = np.asarray(info["uv_bias"][index], dtype=np.float32)
                    np.testing.assert_allclose(
                        np.asarray(geo.uv_sets[index], dtype=np.float32),
                        quantized * scale + bias,
                        rtol=0.0,
                        atol=1e-7,
                        err_msg="%s/%d uv%d payload" % (tag, representation, index),
                    )


@NeedsSynth
class VertexColorDecodeTest(SynthCase):
    """A2: decoded RGBA equals the written bytes channel by channel."""

    def test_mesh_colors_equal_the_written_rgba(self):
        # type: () -> None
        asset = self.A["uv4_full"]
        representation_index = asset["mesh"]
        geo = self.geom(asset, representation_index)
        self.assertIsNotNone(geo.colors)
        self.assertTrue(geo.to_info()["has_colors"])
        decoded = np.asarray(geo.colors, dtype=np.float32)
        records, _stride, count, _base = record_view(asset, representation_index)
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
        by_representation = {}
        for entry in asset["manifest"]["attributes"]:
            by_representation[int(entry["representation_index"])] = entry
        self.assertEqual(sorted(by_representation), sorted(asset["representations"]))
        for representation in asset["representations"]:
            written = list(by_representation[representation]["bytes"][lane : lane + 4])
            self.assertEqual(len(written), 4, "representation %s record has no color lane" % representation)
            decoded = np.asarray(self.geom(asset, representation).colors, dtype=np.float32)[0]
            self.assertEqual(
                np.rint(decoded * 255.0).astype(np.uint8).tolist(),
                written,
                "representation %s first decoded color" % representation,
            )

    def test_voxel_colors_equal_the_written_rgba(self):
        # type: () -> None
        """The decoded lane equals the written bytes at both ends of every voxel row.

        Format 5 gives the voxel white rgb with the NDF anisotropy in alpha when the
        header enables it, so distinct RGBA tuples are bounded by the 128 alpha values
        the builder's payload range holds: a per-voxel-uniqueness demand is a format 4
        memory (there the mesh lane could carry per-vertex rgb). What "equal the written
        rgba" means now is anchored on the bytes the writer reported: first record and
        last record of each row, plus the alpha lane answering per record.
        """
        asset = self.A["uv4_full"]
        lane = asset["color_lane"]
        by_representation = {}
        for entry in asset["manifest"]["attributes"]:
            by_representation[int(entry["representation_index"])] = entry
        for representation in asset["voxel_representations"]:
            geo = self.geom(asset, representation)
            self.assertIsNotNone(geo.colors, "voxel %d lost its colors" % representation)
            decoded = np.asarray(geo.colors, dtype=np.float32)
            records, _stride, count, _base = record_view(asset, representation)
            raw = np.asarray(records["color"], dtype=np.uint8)
            self.assertEqual(raw.shape, (count, 4), "voxel %d color lane width" % representation)
            self.assertEqual(decoded.shape, (count, 4), "voxel %d" % representation)
            np.testing.assert_allclose(
                decoded, raw.astype(np.float32) * np.float32(1.0 / 255.0),
                rtol=0.0, atol=1e-7, err_msg="voxel representation %d colors" % representation,
            )
            entry = by_representation[representation]
            self.assertEqual(
                raw[0].tolist(), list(entry["bytes"][lane : lane + 4]),
                "voxel %d first color is not the byte the writer reported" % representation,
            )
            self.assertEqual(
                raw[count - 1].tolist(), list(entry["last_bytes"][lane : lane + 4]),
                "voxel %d last color is not the byte the writer reported" % representation,
            )
            self.assertEqual(
                int(len(np.unique(raw, axis=0))), int(len(np.unique(raw[:, 3]))),
                "voxel %d rgb lane is not the constant the alpha payload rides in" % representation,
            )
            self.assertGreater(
                int(len(np.unique(raw[:, 3]))), 1,
                "voxel %d alpha is a flat fill, not the NDF payload" % representation,
            )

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
            for representation in asset["representations"]:
                geo = self.geom(asset, representation)
                self.assertIsNotNone(geo.tangents, "%s/%d" % (tag, representation))
                decoded = np.asarray(geo.tangents, dtype=np.float32)
                records, _stride, count, _base = record_view(asset, representation)
                self.assertEqual(decoded.shape, (count, 4), "%s/%d" % (tag, representation))
                pair = np.asarray(records["tangent"], dtype=np.uint8)[:, :2]
                reference = np.stack(
                    [synth_atree.octahedron_decode_xy(int(x), int(y), bits) for x, y in pair]
                ).astype(np.float32)
                np.testing.assert_allclose(
                    decoded[:, :3], reference, rtol=0.0, atol=1e-6,
                    err_msg="%s/%d tangent direction" % (tag, representation),
                )
                length = np.linalg.norm(decoded[:, :3], axis=1)
                self.assertLess(float(np.abs(length - 1.0).max()), 1e-5, "%s/%d" % (tag, representation))

    def test_tangent_parity_is_the_sign_flag(self):
        # type: () -> None
        for tag in ("uv4_full", "uv1_full"):
            asset = self.A[tag]
            for representation in asset["representations"]:
                geo = self.geom(asset, representation)
                records, _stride, count, base = record_view(asset, representation)
                flag = np.asarray(records["tangent"], dtype=np.uint8)[:, 2]
                parity = (np.arange(count, dtype=np.int64) + int(base)) % 2
                np.testing.assert_array_equal(
                    flag,
                    np.where(parity == 0, np.uint8(0xFF), np.uint8(0x00)),
                    err_msg="%s/%d tangent flag byte" % (tag, representation),
                )
                w = np.asarray(geo.tangents, dtype=np.float32)[:, 3]
                np.testing.assert_array_equal(
                    w,
                    np.where(parity == 0, np.float32(1.0), np.float32(-1.0)),
                    err_msg="%s/%d tangent handedness" % (tag, representation),
                )
                self.assertGreater(int(np.count_nonzero(w > 0.0)), 0, "%s/%d lost positive w" % (tag, representation))
                self.assertGreater(int(np.count_nonzero(w < 0.0)), 0, "%s/%d lost negative w" % (tag, representation))
                self.assertTrue(bool(np.all(np.abs(w) == 1.0)), "%s/%d w is not a sign" % (tag, representation))

    def test_tangent_is_not_the_uv_lane_of_a_four_uv_asset(self):
        # type: () -> None
        asset = self.A["uv4_full"]
        self.assertEqual(asset["num_tex_coords"], 4)
        for representation in asset["representations"]:
            geo = self.geom(asset, representation)
            self.assertEqual(len(geo.uv_sets), 4, representation)
            tangent = np.asarray(geo.tangents, dtype=np.float32)
            uv3 = np.asarray(geo.uv_sets[3], dtype=np.float32)
            self.assertTrue(bool(np.any(tangent[:, :3] < 0.0)), "%s tangent has no sign" % representation)
            self.assertTrue(bool(np.all(uv3 >= 0.0)), "%s uv3 went negative" % representation)
            self.assertFalse(
                bool(np.array_equal(tangent[:, :2], uv3)),
                "representation %d reads the same values for tangent and uv3" % representation,
            )

    def test_asset_without_tangents_decodes_none(self):
        # type: () -> None
        asset = self.A["uv1_bare"]
        self.assertFalse(asset["res"].has_tangents)
        for representation in asset["representations"]:
            self.assertIsNone(self.geom(asset, representation).tangents, "representation %d" % representation)
            self.assertFalse(self.geom(asset, representation).to_info()["has_tangents"], "representation_index %d" % representation)
            rec = rep_rows(asset["res"])[int(representation)]
            # Exactly the flags the decoder is allowed to pass for this representation: the
            # colour lane is unconditional, the tangent lane follows the header flag only.
            names = attribute_dtype(
                int(rec["attribute_stride"]), False, False, 1, asset["res"].uv_bits
            ).names
            self.assertNotIn("tangent", names, "representation %d invented a tangent lane" % representation)
            self.assertIn("color", names, "representation %d lost its colour lane" % representation)


@NeedsSynth
class ColorLaneTest(SynthCase):
    """A4: one stride for both kinds, and the colour lane is there even when it is white.

    This class used to be ``VoxelColorSlotTest``, because in FORMAT 4 a voxel row had a colour
    lane a mesh row of the same asset did not: two streams with two strides. FORMAT 5 merged
    them, so the interesting case moved -- it is now whether a viewer can tell a lane that
    carries source colours from a lane the builder filled with white, which is what
    ``has_vertex_colors`` is for.
    """

    def test_bare_asset_uses_one_documented_stride(self):
        # type: () -> None
        asset = self.A["uv1_bare"]
        manifest = asset["manifest"]
        self.assertEqual(manifest["num_tex_coords"], 1)
        self.assertFalse(manifest["has_tangents"])
        self.assertFalse(manifest["has_vertex_colors"])
        self.assertEqual(manifest["attribute_stride"], 12)
        for representation in asset["representations"]:
            self.assertEqual(
                int(rep_rows(asset["res"])[representation]["attribute_stride"]), 12, representation
            )
            self.assertEqual(
                asset["res"].representation_summary(representation)["attribute_stride"], 12, representation
            )
            records, _stride, _count, _base = record_view(asset, representation)
            self.assertEqual(records.dtype.itemsize, 12, "representation %d record is not 12 bytes" % representation)

    def test_voxel_color_lane_exists_and_is_readable(self):
        # type: () -> None
        """A bare asset's voxels still answer: white rgb carrying the per voxel NDF in alpha.

        The field is physically present in every record (the merged stream), and for a
        voxel it holds data even when ``has_vertex_colors`` is off: the builder writes the
        material colour in rgb and the NDF anisotropy in alpha when the header enables it,
        which is what the shipped v5 assets measure (``AssemblyTreeResources.h`` states
        "A is the NDF anisotropy ... white when the input has no colors").
        """
        asset = self.A["uv1_bare"]
        for representation in asset["voxel_representations"]:
            geo = self.geom(asset, representation)
            records, _stride, count, _base = record_view(asset, representation)
            self.assertIn("color", records.dtype.names, representation)
            raw = np.asarray(records["color"], dtype=np.uint8)
            self.assertEqual(raw.shape, (count, 4), representation)
            np.testing.assert_array_equal(
                raw[:, :3], np.full((count, 3), 255, np.uint8),
                err_msg="representation %d voxel rgb is not the white default" % representation,
            )
            if asset["res"].voxel_ndf:
                self.assertGreater(
                    int(len(np.unique(raw[:, 3]))), 1,
                    "representation %d alpha carries no NDF payload" % representation,
                )
            else:
                np.testing.assert_array_equal(
                    raw[:, 3], np.full(count, 255, np.uint8),
                    err_msg="representation %d invented an alpha the header does not ask for" % representation,
                )
            decoded = np.asarray(geo.colors, dtype=np.float32)
            self.assertEqual(decoded.shape, (count, 4), representation)
            np.testing.assert_allclose(
                decoded, raw.astype(np.float32) * np.float32(1.0 / 255.0),
                rtol=0.0, atol=1e-6,
                err_msg="representation %d color slot is not readable" % representation,
            )
            self.assertTrue(
                asset["res"].representation_summary(representation)["has_colors"],
                "a voxel colour is data even in an asset without the flag",
            )

    def test_mesh_color_lane_exists_and_is_the_white_default(self):
        # type: () -> None
        """``has_vertex_colors`` is 0 here: the field is in every record and holds white.

        The lane is a byte fact of the merged stream, so this proves it at the record
        level with ``attribute_dtype`` and the raw stream. The decoded ``Geometry`` then
        answers the *data* question, not the field question: a mesh whose asset declared
        no vertex colours holds the builder's ``kWhite`` substitution, and reporting those
        255s as a vertex colour would tint the surface with nothing (contract 9.2; the
        same law ``tests/test_render_channels.py`` pins for the renderer).
        """
        asset = self.A["uv1_bare"]
        representation_index = asset["mesh"]
        self.assertIn("color", attribute_dtype(12, False, False, 1, asset["res"].uv_bits).names)
        records, _stride, count, _base = record_view(asset, representation_index)
        self.assertIn("color", records.dtype.names, representation_index)
        np.testing.assert_array_equal(
            np.asarray(records["color"], dtype=np.uint8), np.full((count, 4), 255, np.uint8)
        )
        geo = self.geom(asset, representation_index)
        self.assertIsNone(
            geo.colors,
            "the white fill is not a decoded vertex colour stream (contract 9.2)",
        )
        self.assertFalse(
            asset["res"].representation_summary(representation_index)["has_vertex_colors"],
            "the summary says this asset carries source colours, and it does not",
        )
        self.assertFalse(
            asset["res"].representation_summary(representation_index)["has_colors"],
            "has_vertex_colors is 0 and the mesh lane holds only the white fill, "
            "so the geometry reports no colours",
        )

    def test_both_kinds_offer_the_vertex_color_channel(self):
        # type: () -> None
        """Both kinds carry the colour field in the stream; the dropdown follows the data.

        On an asset that carries source colours the channel is offered for the mesh and
        the voxel alike. On a bare asset the merged stream still gives both kinds a colour
        field -- the byte-level fact the first loop proves -- and only the voxel, whose
        field holds baked colour and the NDF payload, keeps ``vertex_color`` in its list;
        the mesh whose field is the white fill is hidden (contract 9.2, 10.41 ruling 3).
        """
        full = self.A["uv4_full"]
        self.assertIn(
            channels.VERTEX_COLOR, channels.available_channels(full["res"], full["mesh"])
        )
        for representation in full["voxel_representations"]:
            self.assertIn(
                channels.VERTEX_COLOR,
                channels.available_channels(full["res"], representation),
                "voxel representation %d hid vertex_color" % representation,
            )
        bare = self.A["uv1_bare"]
        self.assertFalse(bare["res"].has_vertex_colors)
        for representation in bare["representations"]:
            records, _stride, _count, _base = record_view(bare, representation)
            self.assertIn(
                "color", records.dtype.names,
                "representation %d of the merged stream lost its colour field" % representation,
            )
        self.assertNotIn(
            channels.VERTEX_COLOR, channels.available_channels(bare["res"], bare["mesh"]),
            "the white fill is offered as a colour the viewer cannot show",
        )
        for representation in bare["voxel_representations"]:
            self.assertIn(
                channels.VERTEX_COLOR, channels.available_channels(bare["res"], representation),
                "voxel representation %d hid its NDF lane" % representation,
            )

    def test_the_colour_flag_answers_the_data_not_the_field(self):
        # type: () -> None
        """The field is in every record of both assets; only the data decides what decodes.

        A bare asset and a coloured one share the stride, so ``attribute_dtype`` names
        ``color`` for every representation of both. What differs is whether the decoder
        reports the lane: a mesh answers the header flag, a voxel always answers because
        its field carries the baked colour and the NDF payload.
        """
        bare = self.A["uv1_bare"]
        full = self.A["uv4_full"]
        self.assertFalse(bare["manifest"]["has_vertex_colors"])
        self.assertTrue(full["manifest"]["has_vertex_colors"])
        for asset in (bare, full):
            for representation in asset["representations"]:
                records, _stride, _count, _base = record_view(asset, representation)
                self.assertIn(
                    "color", records.dtype.names,
                    "%s/%d lost the colour field the merged stream must carry"
                    % (asset["tag"], representation),
                )
                voxel = asset["res"].is_voxel_representation(representation)
                decoded = self.geom(asset, representation).colors
                self.assertEqual(
                    decoded is not None, voxel or asset["has_vertex_colors"],
                    "%s/%d reported colours %r for a lane the flag says is %r"
                    % (asset["tag"], representation, decoded is not None,
                       voxel or asset["has_vertex_colors"]),
                )
        for asset in (bare, full):
            summary = asset["res"].representation_summary(asset["mesh"])
            self.assertEqual(summary["has_vertex_colors"], asset["manifest"]["has_vertex_colors"])


@NeedsSynth
class PerBrickMaterialTest(SynthCase):
    """A5: one material id per brick, and the per voxel expansion is exact."""

    def test_material_ids_are_per_brick(self):
        # type: () -> None
        for tag in ("uv4_full", "uv1_bare"):
            asset = self.A[tag]
            for representation, (materials, counts) in asset["voxel"].items():
                geo = self.geom(asset, representation)
                self.assertTrue(geo.is_voxel, "%s/%d" % (tag, representation))
                self.assertEqual(geo.brick_count, len(materials), "%s/%d" % (tag, representation))
                self.assertEqual(geo.element_material.size, geo.brick_count, "%s/%d" % (tag, representation))
                self.assertEqual(np.asarray(geo.brick_counts).tolist(), counts, "%s/%d" % (tag, representation))
                self.assertEqual(int(geo.brick_counts.sum()), geo.vertex_count, "%s/%d" % (tag, representation))
                self.assertEqual(geo.voxel_brick_index.size, geo.vertex_count, "%s/%d" % (tag, representation))
                self.assertIdsEqual(geo, materials, "%s/%d element_material" % (tag, representation))
                self.assertIdsEqual(
                    asset["res"].material_ids_of_representation(representation),
                    materials,
                    "%s/%d material_ids_of_representation" % (tag, representation),
                )
                summary = asset["res"].representation_summary(representation)
                self.assertEqual(summary["bricks"], len(materials), "%s/%d" % (tag, representation))
                self.assertEqual(summary["voxels"], int(sum(counts)), "%s/%d" % (tag, representation))
                self.assertEqual(summary["materials"], sorted(set(materials)), "%s/%d" % (tag, representation))

    def test_ranges_tile_the_bricks(self):
        # type: () -> None
        asset = self.A["uv4_full"]
        for representation, (materials, _counts) in asset["voxel"].items():
            rec = rep_rows(asset["res"])[representation]
            first = int(rec["first_material_range"])
            count = int(rec["num_material_ranges"])
            self.assertEqual(count, _runs(materials), "representation %d range count" % representation)
            ranges = asset["res"].material_ranges[first : first + count]
            covered = sum(int(row["num_elements"]) for row in ranges)
            self.assertEqual(covered, len(materials), "representation %d ranges do not tile the bricks" % representation)
            cursor = 0
            for row in ranges:
                start = int(row["first_element"])
                length = int(row["num_elements"])
                material = int(row["material_index"])
                self.assertEqual(start, cursor, "representation %d range order" % representation)
                self.assertEqual(
                    materials[start : start + length],
                    [material] * length,
                    "representation %d range %d..%d is not material %d" % (representation, start, start + length, material),
                )
                cursor += length
            self.assertEqual(cursor, len(materials), "representation %d ranges stop early" % representation)

    def test_per_brick_expands_to_per_voxel(self):
        # type: () -> None
        for tag in ("uv4_full", "uv1_bare"):
            asset = self.A[tag]
            for representation, (materials, counts) in asset["voxel"].items():
                geo = self.geom(asset, representation)
                per_brick = self.ids(geo)
                brick_counts = np.asarray(geo.brick_counts, dtype=np.int64)
                brick_index = np.asarray(geo.voxel_brick_index, dtype=np.int64)
                repeated = np.repeat(per_brick, brick_counts)
                gathered = per_brick[brick_index]
                np.testing.assert_array_equal(
                    repeated, gathered, err_msg="%s/%d repeat and gather disagree" % (tag, representation)
                )
                expected = np.repeat(
                    np.asarray(materials, dtype=np.int64), np.asarray(counts, dtype=np.int64)
                )
                np.testing.assert_array_equal(
                    repeated, expected, err_msg="%s/%d per voxel material expectation" % (tag, representation)
                )
                self.assertEqual(repeated.size, geo.vertex_count, "%s/%d" % (tag, representation))
                starts = np.concatenate(([0], np.cumsum(brick_counts)[:-1]))
                for brick in range(len(materials)):
                    run = repeated[int(starts[brick]) : int(starts[brick]) + int(brick_counts[brick])]
                    self.assertEqual(run.size, int(counts[brick]), "%s/%d brick %d" % (tag, representation, brick))
                    self.assertTrue(
                        bool(np.all(run == int(materials[brick]))),
                        "%s/%d brick %d spans two materials" % (tag, representation, brick),
                    )

    def test_mesh_materials_are_per_triangle(self):
        # type: () -> None
        asset = self.A["uv4_full"]
        geo = self.geom(asset, asset["mesh"])
        self.assertIdsEqual(geo, list(MESH_MATERIALS), "mesh element_material")
        self.assertEqual(geo.element_material.size, geo.indices.size // 3)
        self.assertEqual(asset["res"].representation_summary(asset["mesh"])["triangles"], len(MESH_MATERIALS))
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
            representation: sorted({int(value) for value in materials})
            for representation, (materials, _counts) in asset["voxel"].items()
        }
        self.assertEqual(sorted(expected_sets), sorted(asset["voxel_representations"]))
        for representation, expected in sorted(expected_sets.items()):
            ids = np.asarray(asset["res"].material_ids_of_representation(representation), dtype=np.int64)
            self.assertTrue(bool(np.all(ids >= 0)), "representation %d names a negative material" % representation)
            self.assertTrue(bool(np.all(ids < len(names))), "representation %d names a missing material" % representation)
            self.assertEqual(sorted({int(value) for value in ids}), expected, "representation %d" % representation)
            summary = asset["res"].representation_summary(representation)
            self.assertEqual(summary["material_names"], [names[i] for i in expected], representation)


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
            for representation in asset["representations"]:
                voxel = asset["res"].is_voxel_representation(representation)
                expected = _expected_channel_list(num_tex_coords, has_tangents, has_colors, voxel)
                self.assertEqual(
                    channels.available_channels(asset["res"], representation),
                    expected,
                    "%s representation %d (%s)" % (tag, representation, "voxel" if voxel else "mesh"),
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
        for representation in asset["representations"]:
            self.assertEqual(channels.available_channels(asset["res"], representation), channels.ALL_CHANNELS)
        codes = [channels.channel_code(name) for name in channels.ALL_CHANNELS]
        self.assertEqual(sorted(codes), list(range(len(codes))))
        self.assertEqual(
            [channels.channel_name(code) for code in codes], channels.ALL_CHANNELS
        )

    def test_uv_sets_are_gated_one_by_one(self):
        # type: () -> None
        for tag, num_tex_coords, _tangents, _colors in ASSET_PLAN:
            asset = self.A[tag]
            for representation in asset["representations"]:
                got = channels.available_channels(asset["res"], representation)
                for index in range(num_tex_coords):
                    self.assertIn("uv%d" % index, got, "%s/%d hides a live uv set" % (tag, representation))
                for index in range(num_tex_coords, 4):
                    self.assertNotIn(
                        "uv%d" % index, got, "%s/%d offers uv%d it cannot decode" % (tag, representation, index)
                    )

    def test_representation_argument_decides_vertex_color(self):
        # type: () -> None
        asset = self.A["uv1_bare"]
        self.assertNotIn(channels.VERTEX_COLOR, channels.available_channels(asset["res"]))
        voxel = asset["voxel_representations"][0]
        self.assertIn(channels.VERTEX_COLOR, channels.available_channels(asset["res"], voxel))
        self.assertIn(
            channels.VERTEX_COLOR,
            channels.available_channels(asset["res"], self.geom(asset, voxel)),
            "a Geometry argument must read as a voxel representation",
        )
        self.assertNotIn(
            channels.VERTEX_COLOR,
            channels.available_channels(asset["res"], self.geom(asset, asset["mesh"])),
            "a mesh Geometry must not inherit the voxel color slot",
        )
        for representation in asset["voxel_representations"]:
            self.assertTrue(channels.representation_is_voxel(asset["res"], representation), representation)
        self.assertFalse(channels.representation_is_voxel(asset["res"], asset["mesh"]))
        self.assertIsNone(channels.representation_is_voxel(asset["res"], None))
        self.assertTrue(channels.representation_is_voxel(asset["res"], self.geom(asset, voxel)))

    def test_describe_channels_explains_what_it_hid(self):
        # type: () -> None
        asset = self.A["uv1_bare"]
        rows = {row["name"]: row for row in channels.describe_channels(asset["res"], asset["mesh"])}
        self.assertEqual(sorted(rows), sorted(channels.ALL_CHANNELS))
        self.assertFalse(rows["vertex_tangent"]["available"])
        self.assertEqual(rows["vertex_tangent"]["reason"], "asset stream carries no tangents")
        self.assertFalse(rows["vertex_color"]["available"])
        self.assertEqual(
            rows["vertex_color"]["reason"],
            "asset declares no vertex colors, the mesh color field holds the white fill",
        )
        for name in ("uv1", "uv2", "uv3"):
            self.assertFalse(rows[name]["available"], name)
            self.assertEqual(rows[name]["reason"], "asset has only 1 UV set(s)", name)
        for name in ("material_id", "vertex_normal", "uv0"):
            self.assertTrue(rows[name]["available"], name)
            self.assertEqual(rows[name]["reason"], "", name)
            self.assertEqual(rows[name]["code"], channels.channel_code(name), name)
        voxel_rows = {
            row["name"]: row for row in channels.describe_channels(asset["res"], asset["voxel_representations"][0])
        }
        self.assertTrue(voxel_rows["vertex_color"]["available"])
        self.assertEqual(voxel_rows["vertex_color"]["reason"], "")
        self.assertIs(voxel_rows["material_id"]["voxel_representation"], True)
        mesh_rows = rows
        self.assertIs(mesh_rows["material_id"]["voxel_representation"], False)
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
        voxel_geo = self.geom(asset, asset["voxel_representations"][0])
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
