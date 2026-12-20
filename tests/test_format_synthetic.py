"""Synthetic asset generator tests (owner dev4, contract section 2).

The writer in tests/fixtures is independent of dev/1's reader on purpose: the two
implementations only agree if the byte layout described in the contract really is
the layout the builder produces. These tests therefore check the container from
the raw bytes with struct, spot check the brick bit fields against values computed
by hand, and cross read the result with the CLI fallback reader.

The shipped assets are not used here; they belong to the CLI suite.
"""

from __future__ import annotations

import os
import struct
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FIXTURES = os.path.join(ROOT, "tests", "fixtures")
for entry in (ROOT, FIXTURES):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import synth_assets  # noqa: E402  (path is prepared above)
import synth_atree  # noqa: E402
from synth_atree import (  # noqa: E402
    ARRAY_NAMES,
    CONTAINER_VERSION,
    ELEMENT_SIZES,
    FLAG_COMPRESSED,
    FORMAT_VERSION,
    HEADER_SIZE,
    MAGIC,
    pack_brick,
    read_back,
    unpack_brick_words,
    verify_written,
)

OUT_DIR = os.path.join(ROOT, "cache", "selftest", "format")
K_INVALID = 0xFFFFFFFF

#: The two space tags the fixture writes. This suite deliberately never imports
#: ``atreeviewer`` (the writer and the reader have to agree by construction, not by
#: sharing a constant), so the tags are named once here. A09/Q1 is settled and the
#: value is ``"local"`` (A114/A115 landed with the wave 2 integration), so a file
#: that still writes the retired tag is a broken fixture rather than a legal file.
SPACE_ASSEMBLY = "assembly"
LOCAL_SPACE = "local"

# ---------------------------------------------------------------------------
# v5 wire names (docs/NAMING.md A01, A02, A122)
#
# The retired representation vocabulary was renamed in round 3, and the fixture writer
# carries the same table (A123/A124), so this suite addresses the renamed PackedNode
# field by dtype position and the arrays by the reader's own attribute names. The
# payload order and the record layout are what docs/FORMAT.md defines; the identifiers
# are not, and a test that has to be re-edited when a name improves proves nothing
# about the bytes.
# ---------------------------------------------------------------------------
#: Slot 4 of ``ARRAY_NAMES`` is labelled ``representations``, which on the reader is the
#: ``representations(node)`` method; the row table itself is the attribute
#: ``representation_rows`` (NAMING A43/A14). Label and attribute are different names, so
#: the attribute is spelled here and the slot is not consulted.
REPRESENTATION_ROWS = "representation_rows"
VOXEL_ROW_ID_RUN = ARRAY_NAMES[3]        # A02: voxel_representation_indices -> ..._representation_indices
NODE_MESH_FIELD = synth_atree.NODE_DTYPE.names[9]   # A122: mesh_representation_index -> ...


def rep_rows(resource):
    # type: (object) -> object
    """The representation row table of a loaded resource, by reader attribute name."""
    return getattr(resource, REPRESENTATION_ROWS)


def path_for(name: str) -> str:
    os.makedirs(OUT_DIR, exist_ok=True)
    return os.path.join(OUT_DIR, name)


def brick_words(row) -> list:
    """The five u32 words of a packed brick row, as plain ints."""
    return [
        int(row["voxel_mask"][0]),
        int(row["voxel_mask"][1]),
        int(row["position_and_max"][0]),
        int(row["position_and_max"][1]),
        int(row["vertex_offset"]),
    ]


class ContainerLayoutTest(unittest.TestCase):
    """Header offsets and the array table, straight from the bytes."""

    @classmethod
    def setUpClass(cls):
        cls.path = path_for("layout_default.atree")
        cls.manifest = synth_assets.write_default_asset(cls.path, compress=False)
        cls.info = read_back(cls.path)

    def test_element_sizes_match_the_contract_table(self):
        # FORMAT 5 record widths (docs/FORMAT.md 4, cross read from the shipped
        # files' array table): ``PackedInstance`` is 52 because the v3 u32 ``part_index``
        # ahead of the transform matrix is gone, PackedNode is 76 as before, and
        # ``PackedRepresentation`` is 56: the v4 64 byte record carried a ``flags`` word plus
        # both attribute stream bases, and format 5 replaced all three with one plain
        # ``type`` column and one shared stream. The brick array moved up a slot when the
        # second stream went, so the small arrays keep their byte counts. dev4's
        # writer declares the same table (synth_atree.ELEMENT_SIZES), which is why
        # this is checkable without the production reader at all.
        self.assertEqual(ELEMENT_SIZES, (1, 52, 76, 4, 56, 12, 64, 12, 4, 20, 1))
        self.assertEqual(len(ARRAY_NAMES), 11)
        self.assertEqual(HEADER_SIZE, 168)
        self.assertEqual(FORMAT_VERSION, 5)
        self.assertEqual(CONTAINER_VERSION, 2)

    def test_header_fields_sit_at_their_offsets(self):
        with open(self.path, "rb") as handle:
            header = handle.read(HEADER_SIZE)
        self.assertEqual(len(header), HEADER_SIZE)
        self.assertEqual(header[0:4], MAGIC)
        container, version, flags = struct.unpack_from("<III", header, 4)
        self.assertEqual(container, CONTAINER_VERSION)
        self.assertEqual(version, FORMAT_VERSION)
        self.assertEqual(flags, 0)
        payload_size, mask = struct.unpack_from("<QQ", header, 16)
        self.assertEqual(payload_size, self.manifest["payload_size"])
        self.assertEqual(mask, self.manifest["voxel_materials_mask"])
        # Offsets from docs/FORMAT.md 2: the two 64 bit words at 16 and 24 pushed
        # everything behind them down by 72 bytes, so the format 3 trio at 132/136/140
        # is num_tex_coords/has_tangents/has_vertex_colors at 64/68/72 here. The
        # synthetic asset is written with four UV sets, tangents and vertex colors.
        self.assertEqual(struct.unpack_from("<I", header, 64)[0], 4)
        self.assertNotEqual(struct.unpack_from("<I", header, 68)[0], 0)
        self.assertNotEqual(struct.unpack_from("<I", header, 72)[0], 0)
        # Format 3 closed the header with a pad word at 236 and format 4 ended it with the
        # twelve counts at 168. Format 5 has eleven counts that close at byte 164 with four
        # bytes past them belonging to no field, so the last count word sits at 160 and the
        # pad is the structural fact the count table has to leave alone.
        self.assertEqual(120 + 4 * len(ARRAY_NAMES), 164)
        self.assertEqual(HEADER_SIZE - 164, 4)
        self.assertEqual(
            struct.unpack_from("<I", header, 160)[0],
            int(self.info["counts"][ARRAY_NAMES[10]]),
            "the attribute byte count is the last entry of a format 5 array table",
        )
        self.assertEqual(header[164:HEADER_SIZE], b"\x00\x00\x00\x00")

    def test_array_table_is_self_consistent(self):
        counts = [int(self.info["counts"][name]) for name in ARRAY_NAMES]
        total = sum(count * size for count, size in zip(counts, ELEMENT_SIZES))
        self.assertEqual(total, self.info["payload_size"])
        with open(self.path, "rb") as handle:
            header = handle.read(HEADER_SIZE)
        # FORMAT 2: the count table begins at byte 120 (it began at 188 of 240) and runs
        # for one word per array, which is 164 bytes in and four bytes of pad out.
        table = struct.unpack_from("<11I", header, 120)
        self.assertEqual(list(table), counts)

    def test_ranges_tile_the_payload_without_gaps(self):
        cursor = 0
        for name, size in zip(ARRAY_NAMES, ELEMENT_SIZES):
            start, length = self.info["ranges"][name]
            self.assertEqual(start, cursor, "array %s does not follow the previous one" % name)
            self.assertEqual(length, self.info["counts"][name] * size)
            cursor += length
        self.assertEqual(cursor, self.info["payload_size"])

    def test_material_names_are_nul_terminated_and_padded(self):
        start, length = self.info["ranges"]["material_names"]
        blob = self.info["payload"][start : start + length]
        self.assertEqual(len(blob) % 4, 0, "the name blob must be padded to 4 bytes")
        self.assertEqual(len(self.info["material_names"]), self.info["num_materials"])
        self.assertGreaterEqual(len(self.info["material_names"]), 3)
        self.assertEqual(blob.count(0), len(self.info["material_names"]))
        self.assertTrue(all(name and "\x00" not in name for name in self.info["material_names"]))

    def test_bounds_and_sphere_are_written(self):
        minimum = [float(v) for v in self.manifest["bounds_min"]]
        maximum = [float(v) for v in self.manifest["bounds_max"]]
        self.assertTrue(all(maximum[i] >= minimum[i] for i in range(3)))
        header_min = [float(v) for v in self.info["bounds_min"]]
        header_max = [float(v) for v in self.info["bounds_max"]]
        self.assertEqual([round(v, 5) for v in header_min], [round(v, 5) for v in minimum])
        self.assertEqual([round(v, 5) for v in header_max], [round(v, 5) for v in maximum])
        sphere = [float(v) for v in self.info["lod_sphere"]]
        self.assertGreater(sphere[3], 0.0)
        self.assertTrue(all(minimum[i] - 1e-3 <= sphere[i] <= maximum[i] + 1e-3 for i in range(3)))

    def test_one_stride_covers_both_kinds(self):
        # type: () -> None
        """FORMAT 5 derives one record width from the header and gives it to every row.

        The v4 writer published a mesh stride and a voxel stride, because the two kinds had
        two streams and the mesh lane could skip the colour field. One stream and one
        unconditional colour lane later there is one width, and the row's own ``type`` column
        is the only thing that separates the two kinds.
        """
        derived = 4 + 4 + 4 + 4 * self.info["num_tex_coords"]
        representations = self.manifest["arrays"][ARRAY_NAMES[4]]
        mesh = [row for row in representations if int(row["type"]) == 0]
        voxel = [row for row in representations if int(row["type"]) == 1]
        self.assertTrue(mesh and voxel)
        for row in mesh:
            self.assertEqual(int(row["attribute_stride"]), derived)
            self.assertEqual(float(row["lod_error"]), 0.0)
        for row in voxel:
            self.assertEqual(int(row["attribute_stride"]), derived)
            self.assertGreater(float(row["lod_error"]), 0.0)
        self.assertEqual(self.manifest["attribute_stride"], derived)


class BrickBitFieldTest(unittest.TestCase):
    """The 19 bit signed position and 2 bit blockMax fields, checked by hand."""

    def test_hand_computed_words(self):
        mask = (1 << synth_atree.voxel_bit_index(1, 2, 3)) | (1 << synth_atree.voxel_bit_index(0, 0, 0))
        words = pack_brick(mask, (4, 5, 6), (2, 3, 4), 17)
        self.assertEqual(words[4], 17)
        self.assertEqual(words[0], synth_atree.bitreverse32(mask >> 32))
        self.assertEqual(words[1], synth_atree.bitreverse32(mask & 0xFFFFFFFF))
        expected_low = (2 - 1) | ((3 - 1) << 2) | ((4 - 1) << 4) | (4 << 6) | ((5 << 25) & 0xFFFFFFFF)
        self.assertEqual(words[2], expected_low & 0xFFFFFFFF)
        self.assertEqual(words[3], (5 >> 7) | (6 << 12))

    def test_round_trip_over_the_signed_range(self):
        cases = [
            (0, 0, 0),
            (-1, -1, -1),
            (262143, 262143, 262143),
            (-262144, -262144, -262144),
            (0, 128, 0),
            (0, -129, 0),
            (300, -300, 7),
            (-262144, 262143, 0),
        ]
        for position in cases:
            mask = (1 << 0) | (1 << 21)
            words = pack_brick(mask, position, (1, 1, 1), 3)
            back = unpack_brick_words(words)
            self.assertEqual(back["position"], position, "position %s did not survive the pack" % (position,))
            self.assertEqual(back["block_max"], (1, 1, 1))
            self.assertEqual(back["vertex_offset"], 3)
            self.assertEqual(back["mask"], mask)

    def test_block_max_all_combinations(self):
        mask = synth_atree.mask_of_offsets([(0, 0, 0), (1, 1, 1), (2, 2, 2)])
        expected = synth_atree.block_bounds(mask)
        for bx in range(1, 5):
            for by in range(1, 5):
                for bz in range(1, 5):
                    words = pack_brick(mask, (5, -5, 9), (bx, by, bz), 0)
                    self.assertEqual(unpack_brick_words(words)["block_max"], (bx, by, bz))
        self.assertEqual(expected, (3, 3, 3))

    def test_mask_order_is_ascending_bit_index(self):
        offsets = [(3, 1, 2), (0, 0, 0), (2, 2, 2), (1, 0, 3)]
        mask = synth_atree.mask_of_offsets(offsets)
        ordered = synth_atree.offsets_in_mask_order(mask)
        self.assertEqual(ordered, sorted(offsets, key=lambda item: synth_atree.voxel_bit_index(*item)))
        self.assertEqual(synth_atree.block_bounds(mask), (4, 3, 4))

    def test_written_bricks_unpack_back(self):
        path = path_for("bricks_default.atree")
        manifest = synth_assets.write_default_asset(path, compress=False)
        expected = manifest["bricks"]
        self.assertTrue(expected)
        info = read_back(path)
        start, length = info["ranges"]["bricks"]
        payload = info["payload"]
        for index, record in enumerate(expected):
            row = struct.unpack_from("<5I", payload, start + index * 20)
            unpacked = unpack_brick_words(list(row))
            self.assertEqual(unpacked["mask"], record["mask"], "brick %d mask" % index)
            self.assertEqual(unpacked["position"], tuple(record["position"]), "brick %d position" % index)
            self.assertEqual(unpacked["block_max"], tuple(record["block_max"]), "brick %d blockMax" % index)
            self.assertEqual(unpacked["vertex_offset"], record["vertex_offset"], "brick %d vertex offset" % index)


class TortureAssetTest(unittest.TestCase):
    """The brick torture asset exercises every blockMax and the 19 bit edges."""

    @classmethod
    def setUpClass(cls):
        cls.path = path_for("torture.atree")
        cls.manifest = synth_assets.write_torture_asset(cls.path, compress=True)
        cls.raw_path = path_for("torture_raw.atree")
        synth_assets.write_torture_asset(cls.raw_path, compress=False)

    def test_written_container_verifies(self):
        info = verify_written(self.path, self.manifest)
        self.assertEqual(info["counts"]["bricks"], self.manifest["counts"]["bricks"])
        self.assertEqual(info["payload_size"], self.manifest["payload_size"])

    def test_compression_flag_and_smaller_file(self):
        info = read_back(self.path)
        self.assertEqual(info["flags"] & FLAG_COMPRESSED, FLAG_COMPRESSED)
        self.assertEqual(info["payload_size"], read_back(self.raw_path)["payload_size"])
        self.assertLess(os.path.getsize(self.path), os.path.getsize(self.raw_path))
        self.assertEqual(read_back(self.raw_path)["flags"] & FLAG_COMPRESSED, 0)

    def test_extreme_positions_present(self):
        positions = [tuple(record["position"]) for record in self.manifest["bricks"]]
        for wanted in [(0, 128, 0), (0, -129, 0), (0, 300, -300), (-262144, 262143, -262144), (262143, -262144, 0)]:
            self.assertIn(wanted, positions)

    def test_every_block_max_combination_present(self):
        combos = {tuple(record["block_max"]) for record in self.manifest["bricks"]}
        self.assertEqual(len(combos), 64, "expected the full 4x4x4x4 blockMax sweep")

    def test_full_brick_and_attribute_accounting(self):
        # type: () -> None
        """The one stream holds mesh vertices and voxels together.

        FORMAT 4 could balance the voxel stream on its own because it was a separate array;
        with the streams merged the byte count only closes when the mesh rows are added in,
        so this is where a writer that still emits two runs shows up.
        """
        counts = [len(record["offsets"]) for record in self.manifest["bricks"]]
        self.assertIn(64, counts)
        stride = self.manifest["attribute_stride"]
        rows = self.manifest["arrays"][ARRAY_NAMES[4]]
        verts = sum(int(row["num_verts"]) for row in rows if int(row["type"]) == 0)
        self.assertGreater(verts, 0, "the torture asset carries no mesh vertices")
        self.assertEqual((sum(counts) + verts) * stride, self.manifest["counts"]["attributes"])
        self.assertEqual(self.manifest["counts"]["bricks"], len(counts))
        for record in self.manifest["bricks"]:
            self.assertEqual(len(record["offsets"]), bin(int(record["mask"])).count("1"))


class AttributeStreamTest(unittest.TestCase):
    """Byte layout inside one vertex or voxel record."""

    @classmethod
    def setUpClass(cls):
        cls.path = path_for("attrs_default.atree")
        cls.manifest = synth_assets.write_default_asset(cls.path, compress=False)
        cls.info = read_back(cls.path)

    def test_record_spot_check(self):
        # type: () -> None
        records = self.manifest["attributes"]
        self.assertTrue(records)
        base = self.info["ranges"]["attributes"][0]
        for record in records[:8]:
            start = base + int(record["offset"])
            blob = self.info["payload"][start : start + int(record["stride"])]
            self.assertEqual(len(blob), record["stride"])
            self.assertEqual(blob, bytes(record["bytes"]), "record for %s differs on disk" % record["kind"])

    def test_mesh_and_voxel_records_share_one_layout(self):
        # type: () -> None
        """One stream means one record: normal, tangent?, colour, then the UV sets.

        The v4 writer had a mesh layout without a colour lane, so this test used to compare
        two different shapes. Format 5 gives both kinds the same width and the same lane
        order, and only the data in the colour lane separates them.
        """
        mesh = next(r for r in self.manifest["attributes"] if r["kind"] == "mesh")
        voxel = next(r for r in self.manifest["attributes"] if r["kind"] == "voxel")
        uv_bytes = 4 * self.info["num_tex_coords"]
        width = 4 + 4 + 4 + uv_bytes
        self.assertEqual(int(mesh["stride"]), int(voxel["stride"]))
        self.assertEqual(int(mesh["stride"]), width)
        self.assertEqual(self.manifest["attribute_stride"], width)
        for record in (mesh, voxel):
            blob = bytes(record["bytes"])
            self.assertEqual(len(blob), width)
            self.assertEqual(blob[2:4], b"\x00\x00", "the octahedral normal carries two pad bytes")
            self.assertIn(blob[7], (0x00, 0xFF), "the tangent sign byte must be 0x00 or 0xFF")
            self.assertEqual(len(blob) - 12, uv_bytes, "uv sets start after normal, tangent and color")
            self.assertNotEqual(blob[8:12], b"\x00\x00\x00\x00", "vertex colors are enabled in this fixture")

    def test_the_sampled_records_all_live_in_one_array(self):
        # type: () -> None
        """Every spot check offsets from the same base, which is what a merged stream means.

        ``manifest["attributes"]`` is a sample, one record per representation, so this cannot
        look for the absence of gaps. What it can do is require that the mesh samples and the
        voxel samples are drawn from a single address space whose length is the row count of
        both kinds times the one stride.
        """
        stride = self.manifest["attribute_stride"]
        offsets = [int(record["offset"]) for record in self.manifest["attributes"]]
        self.assertTrue(offsets)
        self.assertEqual(len(set(offsets)), len(offsets), "two records claim one slot")
        self.assertTrue(all(entry % stride == 0 for entry in offsets), "an offset is mid record")
        rows = self.manifest["arrays"][ARRAY_NAMES[4]]
        total = sum(
            int(row["num_verts"]) if int(row["type"]) == 0 else int(row["num_voxels"])
            for row in rows
        )
        self.assertEqual(total * stride, self.manifest["counts"]["attributes"])
        self.assertLessEqual(max(offsets) + stride, self.manifest["counts"]["attributes"])
        _start, length = self.info["ranges"]["attributes"]
        self.assertEqual(length, self.manifest["counts"]["attributes"])

    def test_decode_infos_hold_the_bias_and_scale(self):
        entries = self.manifest["decode_infos"]
        self.assertTrue(entries)
        start, length = self.info["ranges"]["decode_infos"]
        payload = self.info["payload"]
        self.assertEqual(length, self.manifest["counts"]["decode_infos"] * 64)
        flat = [value for entry in entries for row in entry["scale"] for value in row]
        self.assertTrue(any(value > 0.0 for value in flat), "the fixture promises a real uv scale")
        self.assertTrue(all(value != 1.0 for value in flat if value > 0.0), "scale must stay normalized by 65535")
        for entry in entries[:4]:
            base = start + entry["representation_index"] * 64
            scale = struct.unpack_from("<8f", payload, base)
            bias = struct.unpack_from("<8f", payload, base + 32)
            for axis in range(2):
                self.assertAlmostEqual(scale[axis], entry["scale"][0][axis], places=6)
                self.assertAlmostEqual(bias[axis], entry["bias"][0][axis], places=6)
            record = next(r for r in self.manifest["attributes"] if r["kind"] == entry["kind"])
            blob = bytes(record["bytes"])
            uv_start = record["stride"] - 4 * self.info["num_tex_coords"]
            quantized = struct.unpack_from("<2H", blob, uv_start)
            for axis in range(2):
                decoded = bias[axis] + quantized[axis] * scale[axis]
                self.assertTrue(-4.0 < decoded < 5.0, "uv dequantized out of a sane range: %s" % decoded)


class HierarchySemanticsTest(unittest.TestCase):
    """Nodes, representations and instance transforms as the contract describes them."""

    @classmethod
    def setUpClass(cls):
        cls.path = path_for("hierarchy_default.atree")
        cls.manifest = synth_assets.write_default_asset(cls.path, compress=False)
        cls.arrays = cls.manifest["arrays"]

    def test_nodes_are_dfs_preorder_with_root_first(self):
        nodes = self.arrays["nodes"]
        self.assertEqual(int(nodes[0]["child0"]), 1)
        self.assertEqual(int(nodes[0]["child1"]), len(nodes) - 1)
        for index, row in enumerate(nodes):
            for child in (int(row["child0"]), int(row["child1"])):
                if child != K_INVALID:
                    self.assertGreater(child, index, "node %d child %d is not a descendant" % (index, child))

    def test_leaf_and_internal_fields(self):
        for index, row in enumerate(self.arrays["nodes"]):
            leaf = int(row["child0"]) == K_INVALID
            self.assertEqual(int(row["child1"]) == K_INVALID, leaf)
            if leaf:
                self.assertNotEqual(int(row["instance_index"]), K_INVALID)
                self.assertNotEqual(int(row[NODE_MESH_FIELD]), K_INVALID)
                self.assertEqual(int(row["mip_level"]), 0)
            else:
                self.assertEqual(int(row["instance_index"]), K_INVALID)
                self.assertEqual(int(row[NODE_MESH_FIELD]), K_INVALID)
                self.assertGreaterEqual(int(row["mip_level"]), 1)

    def test_brick_offsets_are_relative_to_their_own_row(self):
        # type: () -> None
        """FORMAT 5 changed the meaning of ``vertex_offset``: it counts from the row, not the stream.

        A v4 writer could put the attribute base in this column and stay consistent with the
        global row formula the viewer used; format 5 must see 0 first and a strictly increasing
        run that never leaves ``num_voxels``. The writer is the only place that decides, so this
        is where the rule is caught before the production reader has to guess.
        """
        rows = self.arrays[ARRAY_NAMES[4]]
        bricks = self.arrays[ARRAY_NAMES[9]]
        self.assertTrue(len(rows), "the fixture writes no representations")
        self.assertTrue(len(bricks), "the fixture writes no bricks")
        checked = 0
        for index, row in enumerate(rows):
            if int(row["type"]) != 1:
                continue
            slot = int(row["brick_offset"])
            span = bricks[slot : slot + int(row["num_bricks"])]
            self.assertGreater(len(span), 0, "voxel row %d has no bricks" % index)
            offsets = [int(entry["vertex_offset"]) for entry in span]
            self.assertEqual(
                offsets[0], 0,
                "voxel row %d starts at %d, not at its own first voxel" % (index, offsets[0]),
            )
            self.assertTrue(
                all(low < high for low, high in zip(offsets, offsets[1:])),
                "voxel row %d brick offsets are not strictly increasing: %s" % (index, offsets),
            )
            filled = [
                bin(int(entry["voxel_mask"][0])).count("1") + bin(int(entry["voxel_mask"][1])).count("1")
                for entry in span
            ]
            self.assertTrue(
                all(offset + n - 1 < int(row["num_voxels"]) for offset, n in zip(offsets, filled)),
                "voxel row %d has a brick past its own range" % index,
            )
            checked += 1
        self.assertGreater(checked, 1, "one voxel row proves nothing about the base")

    def test_instances_carry_rotation_and_anisotropic_scale(self):
        scales = []
        rotated = 0
        for row in self.arrays["instances"]:
            matrix = [[float(row["transform"][r][c]) for c in range(4)] for r in range(3)]
            axis = [sum(matrix[r][c] * matrix[r][c] for r in range(3)) ** 0.5 for c in range(3)]
            scales.append(axis)
            if abs(axis[0] - axis[1]) > 1e-4 or abs(axis[1] - axis[2]) > 1e-4:
                rotated += 1
            self.assertAlmostEqual(float(row["max_scale"]), max(axis), places=4)
        self.assertEqual(len(scales), 3, "the fixture places three instances")
        self.assertGreaterEqual(rotated, 2, "at least two placements must be anisotropic")
        self.assertGreater(max(max(s) for s in scales), 1.0)
        self.assertLess(min(min(s) for s in scales), 1.0)
        first = [[float(v) for v in row] for row in self.arrays["instances"][0]["transform"]]
        self.assertGreater(abs(first[0][2]), 1e-3, "the first instance must be rotated")

    def test_local_levels_get_coarser_and_proxies_are_assembly_space(self):
        # type: () -> None
        """Stored order is LOD0 first, and the space follows who references the row.

        The v3 build of this test collected the file's voxel errors into a set and
        compared it to its own sort, which is true whatever the file holds. The claim the
        contract makes is per node: docs/FORMAT.md 4 says ``voxel_index_count`` rows are
        "ordered fine to coarse: LOD0 is the finest", so the span read out of the payload
        in stored order must be non decreasing in ``lod_error``, with equal steps legal
        (decision E) and a descent corrupt. The space half comes from the fixture's own
        bookkeeping: a row an internal node references is an assembly proxy, a row only
        leaves reference is a source-mesh level.
        """
        rows = self.arrays[ARRAY_NAMES[4]]
        ids = self.arrays[ARRAY_NAMES[3]]
        nodes = self.arrays["nodes"]
        spaces = self.manifest["representation_space"]
        self.assertIn(SPACE_ASSEMBLY, spaces)
        self.assertIn(LOCAL_SPACE, spaces)
        self.assertEqual(len(spaces), self.manifest["counts"][ARRAY_NAMES[4]])
        chains = []
        interior_rows, leaf_rows = set(), set()
        for node in range(len(nodes)):
            start = int(nodes[node]["voxel_index_offset"])
            count = int(nodes[node]["voxel_index_count"])
            self.assertGreater(count, 0, "node %d owns no level" % node)
            span = [float(rows[int(ids[start + step])]["lod_error"]) for step in range(count)]
            self.assertTrue(
                all(low <= high for low, high in zip(span, span[1:])),
                "node %d stores %s, which is not fine to coarse" % (node, span),
            )
            chains.append(span)
            for step in range(count):
                (leaf_rows if int(nodes[node]["child0"]) == K_INVALID else interior_rows).add(
                    int(ids[start + step])
                )
        self.assertGreater(max(len(chain) for chain in chains), 1)
        self.assertGreater(
            len({error for chain in chains for error in chain}),
            2,
            "the fixture must carry a multi level voxel chain",
        )
        self.assertFalse(interior_rows & leaf_rows, "a row is both a proxy and a source-mesh level")
        for row in interior_rows:
            self.assertEqual(spaces[row], SPACE_ASSEMBLY, "row %d" % row)
        for row in leaf_rows:
            self.assertEqual(spaces[row], LOCAL_SPACE, "row %d" % row)
        for row in range(len(rows)):
            if int(rows[row]["type"]) == 1:
                self.assertGreater(float(rows[row]["lod_error"]), 0.0, "row %d" % row)
            else:
                self.assertEqual(float(rows[row]["lod_error"]), 0.0, "row %d" % row)

    def test_one_mesh_representation_per_source_and_decode_info_per_representation(self):
        representations = self.arrays[ARRAY_NAMES[4]]
        mesh = [row for row in representations if int(row["type"]) == 0]
        self.assertEqual(len(mesh), 2, "the fixture has two mesh rows")
        decode_indices = [int(row["decode_info_index"]) for row in representations]
        self.assertEqual(decode_indices, list(range(len(representations))))
        self.assertEqual(len(representations), self.manifest["counts"]["decode_infos"])

    def test_material_ranges_have_multiple_segments(self):
        ranges = self.arrays["material_ranges"]
        self.assertGreater(len(ranges), 3)
        used = {int(row["material_index"]) for row in ranges}
        self.assertGreaterEqual(len(used), 3)
        self.assertTrue(all(int(row["num_elements"]) > 0 for row in ranges))
        for index, representation in enumerate(self.arrays[ARRAY_NAMES[4]]):
            first = int(representation["first_material_range"])
            owned = [int(row["first_element"]) for row in ranges[first : first + int(representation["num_material_ranges"])]]
            self.assertEqual(owned, sorted(owned), "row %d ranges are not ordered by first_element" % index)
            self.assertTrue(all(entry >= 0 for entry in owned), "row %d has a negative first_element" % index)

    def test_voxel_materials_mask_covers_the_voxel_ranges(self):
        mask = int(self.manifest["voxel_materials_mask"])
        representations = self.arrays[ARRAY_NAMES[4]]
        ranges = self.arrays["material_ranges"]
        used = set()
        for index, row in enumerate(representations):
            if int(row["type"]) == 0:
                continue
            first = int(row["first_material_range"])
            for offset in range(int(row["num_material_ranges"])):
                used.add(int(ranges[first + offset]["material_index"]))
        self.assertTrue(used)
        for material in used:
            self.assertTrue((mask >> material) & 1, "material %d is used by voxels but missing from the mask" % material)


class CrossReaderTest(unittest.TestCase):
    """The fixture writer and the CLI fallback reader are separate code paths."""

    @classmethod
    def setUpClass(cls):
        cls.path = path_for("cross_default.atree")
        cls.manifest = synth_assets.write_default_asset(cls.path, compress=True)

    def test_fallback_reader_matches_the_manifest(self):
        from atreeviewer.cli import _fallback

        resource = _fallback.FallbackResource.load(self.path)
        self.assertEqual(resource.node_count(), len(self.manifest["arrays"]["nodes"]))
        self.assertEqual(resource.counts[ARRAY_NAMES[4]], len(self.manifest["arrays"][ARRAY_NAMES[4]]))
        self.assertEqual(resource.material_names, self.manifest["material_names"])
        self.assertEqual(
            [int(v) for v in resource.bricks["vertex_offset"]],
            [int(record["vertex_offset"]) for record in self.manifest["bricks"]],
        )
        self.assertEqual(resource.num_tex_coords, 4)
        self.assertTrue(resource.has_tangents)
        self.assertTrue(resource.has_vertex_colors)
        self.assertEqual(resource.counts, self.manifest["counts"])

    def test_geometry_decodes_from_the_synthetic_file(self):
        from atreeviewer.cli import _fallback

        resource = _fallback.FallbackResource.load(self.path)
        mesh_representation = next(index for index in range(len(rep_rows(resource))) if not resource.is_voxel_representation(index))
        geo = resource.geometry(mesh_representation)
        self.assertEqual(geo.kind, "mesh")
        self.assertEqual(int(geo.indices.max()), len(geo.positions) - 1, "mesh indices are local to the representation")
        self.assertEqual(geo.tangents.shape[1], 4)
        self.assertEqual(geo.colors.shape[1], 4)
        self.assertEqual(len(geo.uv_sets), 4)
        length = (geo.normals * geo.normals).sum(axis=1) ** 0.5
        self.assertAlmostEqual(float(length.min()), 1.0, places=4)
        self.assertAlmostEqual(float(length.max()), 1.0, places=4)
        self.assertEqual(set(int(v) for v in geo.element_material), {0, 1, 2})

    def test_writer_size_stays_small(self):
        size = os.path.getsize(self.path)
        self.assertLess(size, 64 * 1024)
        self.assertGreater(size, 1024)


if __name__ == "__main__":  # pragma: no cover
    unittest.main(verbosity=2)
