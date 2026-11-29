"""End to end CLI tests (owner dev4, contract sections 2, 3, 6).

Everything runs through the real process boundary: ``python -m atreeviewer.cli
--json-stdio`` is spawned, commands are written to its stdin and the JSON reply is
parsed back. A handful of behavioural checks run in process against the same
HeadlessController, because those assert on callbacks and object state rather than
on the wire format.

The shipped asset D is the reference for the measured truth table; the synthetic
asset from tests/fixtures is the reference for the code paths the shipped assets do
not carry (tangents, vertex colors, UV1..UV3, multi material ranges).
"""

from __future__ import annotations

import json
import os
import struct
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for entry in (ROOT, HERE, os.path.join(ROOT, "tests", "fixtures")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import harness  # noqa: E402
import synth_assets  # noqa: E402
from atreeviewer.cli import protocol  # noqa: E402
from tests.fixtures.synth_atree import ELEMENT_SIZES  # noqa: E402

SKIP_ASSETS = os.environ.get("ATREEVIEWER_SKIP_ASSETS", "") == "1"
CLI_ARGS = ["--stub-renderer"]

# Ground truth measured from the shipped container by the project owner.
ASSET_D = {
    "container_version": 2,
    "format_version": 3,
    "compressed": True,
    "num_tex_coords": 1,
    "has_tangents": False,
    "has_vertex_colors": False,
    "voxel_materials_mask": 0x3,
    "num_materials": 2,
    "instances": 146,
    "nodes": 291,
    "clusters": 167,
    "bricks": 34897,
    "voxels": 198670,
    "mesh_vertices": 151558,
    "mesh_triangles": 213065,
}


def synthetic(name: str = "default_lz4") -> str:
    return harness.synthetic_assets()[name].replace("\\", "/")


def reply_value(reply: dict, *keys):
    node = reply.get("data", {})
    for key in keys:
        node = node[key]
    return node


class EnvelopeTest(unittest.TestCase):
    """Wire format rules that hold before any asset exists."""

    def test_ping_and_preload(self):
        replies, code, stderr = harness.run_cli(["ping", "quit"], args=CLI_ARGS)
        self.assertEqual(code, 0, "clean session must exit 0, stderr: %s" % stderr)
        self.assertEqual(stderr, "", "nothing may be written to stderr: %s" % stderr)
        self.assertEqual(replies[0]["cmd"], "ping")
        self.assertTrue(replies[0]["ok"])
        self.assertIn("pong", replies[0]["data"])

    def test_commands_before_load_are_rejected(self):
        lines = ["info", "nodes", "representations 0", "select 0", "pick 0", "channel shade", "camera fit", "render 8 8", "material list"]
        replies, code, _stderr = harness.run_cli(lines + ["quit"])
        for line, reply in zip(lines, replies):
            self.assertFalse(reply["ok"], "%s should fail before load" % line)
            self.assertIn("load", reply["err"], "%s must point at the missing load" % line)
        self.assertEqual(code, 1, "a failing command must show in the exit code")

    def test_state_only_commands_work_without_an_asset(self):
        replies, code, stderr = harness.run_cli(
            ["tab list", "tab new viewport extra", "tab hide 0", "tab show 0", "layout grid", "stats", "quit"]
        )
        self.assertTrue(all(reply["ok"] for reply in replies), stderr)
        self.assertEqual(reply_value(replies[1], "tabs")[-1]["title"], "extra")
        self.assertFalse(reply_value(replies[2], "tabs")[0]["visible"])
        self.assertEqual(reply_value(replies[4], "layout"), "grid")

    def test_one_shot_command_form(self):
        proc = harness.run_python_code(
            "import runpy, sys;"
            "sys.argv=['atreeviewer.cli','--command','ping'];"
            "sys.exit(runpy.run_module('atreeviewer.cli', run_name='__main__'))"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reply = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(reply["ok"])
        self.assertEqual(reply["cmd"], "ping")

    def test_load_flag_preloads(self):
        script = (
            "import runpy, sys;"
            "sys.argv=['atreeviewer.cli','--json-stdio','--load','%s'];"
            "sys.exit(runpy.run_module('atreeviewer.cli', run_name='__main__'))" % synthetic()
        )
        proc = harness.run_python_code(script)
        lines = [line for line in proc.stdout.splitlines() if line.strip()]
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(lines)
        first = json.loads(lines[0])
        self.assertEqual(first["cmd"], "load")
        self.assertTrue(first["ok"], first["err"])

    def test_replies_are_single_line_json(self):
        replies, _code, _stderr = harness.run_cli(["ping", "load %s" % synthetic(), "info", "nodes 2", "stats", "quit"])
        self.assertEqual(len(replies), 6)
        for reply in replies:
            self.assertEqual(set(reply), set(protocol.ENVELOPE_KEYS))
            self.assertGreaterEqual(reply["ms"], 0.0)


class GrammarErrorTest(unittest.TestCase):
    """Bad input produces an error line, never a crash or a silent success."""

    @classmethod
    def setUpClass(cls):
        cls.lines = [
            ("load /no/such/file.atree", "no such file"),
            ("load %s" % synthetic(), ""),
            ("select 999999", "out of range"),
            ("representations 999999", "out of range"),
            ("channel uv7", "unknown channel"),
            ("channel nonexistent", "unknown channel"),
            ("camera twist 1 2", "expected fit|orbit|pan|zoom"),
            ("camera orbit", "needs 2"),
            ("camera orbit a b", "must be numbers"),
            ("render 0 0", "out of range"),
            ("layout diagonal", "unknown layout"),
            ("tab new nonsense", "unknown tab kind"),
            ("tab show 77", "no tab"),
            ("material 99 alpha_clip 0.5", "out of range"),
            ("material 0 alpha_clip 4", "0..1"),
            ("material 0 map bc /no/such.png", "no such image"),
            ("material 0 warp x", "unknown material subcommand"),
            ("unbalanced \"quote", "quote"),
            ("frobnicate", "unknown command"),
        ]

    def test_each_error_path(self):
        with harness.CliProcess(args=CLI_ARGS) as proc:
            for line, needle in self.lines:
                reply = proc.send(line)
                if needle == "" and line.startswith("load"):
                    self.assertTrue(reply["ok"], "%s failed: %s" % (line, reply["err"]))
                    continue
                self.assertFalse(reply["ok"], "%s unexpectedly succeeded" % line)
                if needle:
                    self.assertIn(
                        needle.lower(),
                        reply["err"].lower(),
                        "%s error %r should mention %r" % (line, reply["err"], needle),
                    )
                self.assertTrue(reply["err"].isascii(), "errors must stay ASCII")
                self.assertTrue(reply["err"].strip(), "a failed reply needs a message")
            self.assertEqual(proc.stderr_text(), "", "the REPL must not write to stderr")

    def test_process_survives_errors(self):
        with harness.CliProcess(args=CLI_ARGS) as proc:
            for line, _needle in self.lines:
                proc.send(line)
            final = proc.send("stats")
            self.assertTrue(final["ok"])
            self.assertGreater(final["data"]["errors"], 0)
            self.assertIsNone(proc.returncode, "the child must still be running")


class SyntheticSessionTest(unittest.TestCase):
    """The full documented command sequence against the generated asset."""

    def test_full_chain(self):
        lines = [
            "ping",
            "load %s" % synthetic(),
            "info",
            "nodes 3",
            "representations 2",
            "select 2",
            "pick 2 0",
            "channel vertex_normal",
            "camera fit",
            "camera orbit 12 -6",
            "camera pan 2 1",
            "camera zoom 0.4",
            "render 64 64",
            "material list",
            "material 0 alpha_clip 0.5",
            "tab new hierarchy side",
            "tab hide 1",
            "layout split_v",
            "stats",
            "unselect 2",
            "quit",
        ]
        with harness.CliProcess(args=CLI_ARGS) as proc:
            for line in lines:
                reply = proc.send(line)
                self.assertTrue(reply["ok"], "%s failed: %s" % (line, reply["err"]))
            self.assertEqual(proc.stderr_text(), "")
            self.assertEqual(len(proc.errors), 0)

    def test_selection_and_representation_rules(self):
        with harness.CliProcess(args=CLI_ARGS) as proc:
            proc.send("load %s" % synthetic())
            reps = harness.assert_ok(proc.send("representations 2"), "representations")["items"]
            self.assertEqual([rep["kind"] for rep in reps], ["voxel", "voxel", "voxel", "mesh"])
            errors = [rep["lod_error"] for rep in reps if rep["kind"] == "voxel"]
            self.assertEqual(errors, sorted(errors, reverse=True), "voxel levels must be listed coarse to fine")
            self.assertEqual([rep["index"] for rep in reps], list(range(len(reps))))
            pick = harness.assert_ok(proc.send("pick 2 0"), "pick")
            self.assertEqual(pick["cluster"], reps[0]["cluster"])
            by_label = harness.assert_ok(proc.send('pick 2 "%s"' % reps[-1]["label"]), "pick by label")
            self.assertEqual(by_label["cluster"], reps[-1]["cluster"])
            self.assertEqual(by_label["kind"], "mesh")
            # A bare integer is a list index first, so cluster lookups only reach
            # the fallback branch when the number is not a valid list position.
            ambiguous = harness.assert_ok(proc.send("pick 2 3"), "index beats cluster")
            self.assertEqual(ambiguous["cluster"], reps[3]["cluster"])
            self.assertNotEqual(ambiguous["cluster"], 3)
            unknown = harness.assert_failed(proc.send("pick 2 77"), "does not belong", "pick")
            self.assertIn("node 2", unknown)
            selected = harness.assert_ok(proc.send("select 2 3 4"), "select")["selected"]
            self.assertEqual(selected, [2, 3, 4])
            again = harness.assert_ok(proc.send("select 4"), "select replaces")["selected"]
            self.assertEqual(again, [4])
            harness.assert_ok(proc.send("select 2 3"), "reselect")
            after = harness.assert_ok(proc.send("unselect 2"), "unselect")["selected"]
            self.assertEqual(after, [3])
            cleared = harness.assert_ok(proc.send("select"), "empty select clears")["selected"]
            self.assertEqual(cleared, [])

    def test_channel_availability_follows_the_asset(self):
        with harness.CliProcess(args=CLI_ARGS) as proc:
            proc.send("load %s" % synthetic())
            data = harness.assert_ok(proc.send("channel"), "channel read")
            self.assertIn("uv3", data["available"], "the fixture carries four uv sets")
            self.assertIn("vertex_tangent", data["available"])
            self.assertIn("vertex_color", data["available"])
            self.assertEqual(set(data["all"]), set(protocol.CHANNELS))
            for name in data["available"]:
                self.assertTrue(harness.assert_ok(proc.send("channel %s" % name), name)["channel"] == name)

    def test_render_writes_a_png_and_reflects_the_channel(self):
        first = harness.unique_path("synth_shade.png", "png")
        second = harness.unique_path("synth_normal.png", "png")
        with harness.CliProcess(args=CLI_ARGS) as proc:
            proc.send("load %s" % synthetic())
            proc.send("select 2 3 4")
            proc.send("camera fit")
            proc.send("channel shade")
            one = harness.assert_ok(proc.send("render 64 64 %s" % first.replace("\\", "/")), "render shade")
            self.assertTrue(os.path.isfile(first))
            self.assertEqual(one["items"], 3)
            proc.send("channel vertex_normal")
            two = harness.assert_ok(proc.send("render 64 64 %s" % second.replace("\\", "/")), "render normal")
            self.assertGreater(two["ms"], 0.0)
        import numpy as np

        a = np.asarray(_png(first))
        b = np.asarray(_png(second))
        self.assertEqual(a.shape, (64, 64, 4))
        self.assertEqual(b.shape, (64, 64, 4))
        self.assertFalse(np.array_equal(a[..., :3], b[..., :3]), "a different channel must change pixels")
        self.assertGreater(int((a[..., :3] != a[0, 0, :3]).any(axis=2).sum()), 16, "the frame must contain geometry")

    def test_documented_acceptance_chain(self):
        """The exact sequence the project manager asked for, all replies ok."""
        png = harness.unique_path("acceptance.png", "png")
        lines = [
            "load %s" % synthetic(),
            "select 0",
            "representations 0",
            "pick",
            "channel vertex_normal",
            "render 64 64 %s" % png.replace("\\", "/"),
            "stats",
        ]
        with harness.CliProcess(args=CLI_ARGS) as proc:
            replies = []
            for line in lines:
                replies.append(proc.send(line))
            for line, reply in zip(lines, replies):
                self.assertTrue(reply["ok"], "%s failed: %s" % (line, reply["err"]))
            self.assertTrue(os.path.isfile(png), "render must write the png")
            stats = replies[-1]["data"]
            self.assertEqual(stats["renders"], 1)
            self.assertEqual(stats["selected"], [0])
            self.assertEqual(stats["backends"]["resource"], "fallback")
            self.assertTrue(all(isinstance(reply["ms"], float) and reply["ms"] >= 0.0 for reply in replies))

    def test_pick_defaults_to_the_selected_node(self):
        with harness.CliProcess(args=CLI_ARGS) as proc:
            proc.send("load %s" % synthetic())
            refused = harness.assert_failed(proc.send("pick"), "selected node", "pick")
            self.assertIn("select", refused)
            proc.send("select 0")
            reps = harness.assert_ok(proc.send("representations 0"), "representations")["items"]
            bare = harness.assert_ok(proc.send("pick"), "bare pick")
            self.assertEqual(bare["cluster"], reps[-1]["cluster"], "the default is the finest level")
            self.assertFalse(bare["changed"], "the default was already the effective choice")
            proc.send("select 2")
            multi = harness.assert_ok(proc.send("representations 2"), "representations")["items"]
            self.assertGreater(len(multi), 1, "node 2 must carry several levels")
            moved = harness.assert_ok(proc.send("pick 0"), "explicit index pick")
            self.assertEqual(moved["cluster"], multi[0]["cluster"])
            self.assertTrue(moved["changed"], "coarser than the default is a real change")
            kept = harness.assert_ok(proc.send("pick"), "bare pick keeps the stored choice")
            self.assertEqual(kept["cluster"], multi[0]["cluster"])
            self.assertFalse(kept["changed"])

    def test_stats_reports_the_active_backends(self):
        with harness.CliProcess(args=CLI_ARGS) as proc:
            proc.send("load %s" % synthetic())
            data = harness.assert_ok(proc.send("stats"), "stats")
            self.assertEqual(data["backends"]["resource"], "fallback")
            self.assertEqual(data["backends"]["renderer"], "stub")
            self.assertEqual(data["renders"], 0)
            self.assertGreaterEqual(data["loads"], 1)
            self.assertIn("load", data["command_peak_ms"])
            self.assertEqual(sorted(data["selected"]), [])


class RealAssetTest(unittest.TestCase):
    """Measured facts of the shipped asset D, container and hierarchy."""

    @classmethod
    def setUpClass(cls):
        if SKIP_ASSETS:
            raise unittest.SkipTest("ATREEVIEWER_SKIP_ASSETS=1, shipped assets are not read")
        if not harness.has_asset("D"):
            raise unittest.SkipTest("assets/yoshino_cherry_01 is not present in this checkout")
        cls.path = harness.asset_file("D").replace("\\", "/")

    def test_container_truth_table(self):
        with harness.CliProcess() as proc:
            data = harness.assert_ok(proc.send("load %s" % self.path), "load D")
            self.assertEqual(data["nodes"], ASSET_D["nodes"])
            self.assertEqual(data["clusters"], ASSET_D["clusters"])
            self.assertEqual(data["instances"], ASSET_D["instances"])
            self.assertEqual(data["leaf_nodes"], ASSET_D["instances"])
            self.assertEqual(data["container_version"], ASSET_D["container_version"])
            self.assertEqual(data["format_version"], ASSET_D["format_version"])
            self.assertEqual(data["compressed"], ASSET_D["compressed"])
            self.assertEqual(data["num_tex_coords"], ASSET_D["num_tex_coords"])
            self.assertFalse(data["has_tangents"])
            self.assertFalse(data["has_vertex_colors"])
            self.assertEqual(len(data["materials"]), ASSET_D["num_materials"])
            self.assertTrue(any(name.endswith("TwoSided_Material") for name in data["materials"]))
            self.assertTrue(any(name.endswith("Tileable_Material") for name in data["materials"]))

    def test_header_counts_and_arrays(self):
        with open(harness.asset_file("D"), "rb") as handle:
            header = handle.read(240)
        self.assertEqual(header[0:4], b"ATRE")
        container, version, flags = struct.unpack_from("<III", header, 4)
        self.assertEqual((container, version, flags), (2, 3, 1))
        payload_size, mask = struct.unpack_from("<QQ", header, 16)
        self.assertEqual(mask, ASSET_D["voxel_materials_mask"])
        counts = struct.unpack_from("<12I", header, 188)
        self.assertEqual(counts[1], ASSET_D["instances"], "instances")
        self.assertEqual(counts[2], ASSET_D["nodes"], "nodes")
        self.assertEqual(counts[4], ASSET_D["clusters"], "clusters")
        self.assertEqual(counts[10], ASSET_D["bricks"], "bricks")
        sizes = ELEMENT_SIZES
        self.assertEqual(sum(c * s for c, s in zip(counts, sizes)), payload_size)
        voxel_stride = 4 + 4 * int(ASSET_D["has_tangents"]) + 4 + 4 * ASSET_D["num_tex_coords"]
        self.assertEqual(counts[11] // voxel_stride, ASSET_D["voxels"], "voxel attribute records")
        mesh_stride = 4 + 4 * int(ASSET_D["has_tangents"]) + 4 * ASSET_D["num_tex_coords"]
        self.assertEqual(counts[9] // mesh_stride, ASSET_D["mesh_vertices"], "mesh attribute records")
        self.assertEqual(counts[7], ASSET_D["mesh_vertices"], "mesh positions")
        self.assertEqual(counts[8] // 3, ASSET_D["mesh_triangles"], "mesh indices")
        self.assertEqual(counts[0] % 4, 0, "the material name blob is padded to four bytes")
        self.assertEqual(counts[6], counts[4], "one decode info per cluster")
        self.assertGreaterEqual(counts[5], counts[4], "at least one material range per cluster")
        self.assertEqual(counts[3], 922, "voxel cluster index table")

    def test_hierarchy_semantics(self):
        from atreeviewer.cli import _fallback

        resource = _fallback.FallbackResource.load(harness.asset_file("D"))
        nodes = resource.nodes
        self.assertEqual(int(nodes[0]["child0"]), 1)
        self.assertEqual(int(nodes[0]["parent_lod_error"]), int(1e10), "the root carries the sentinel error")
        leaves = sum(1 for row in nodes if int(row["child0"]) == 0xFFFFFFFF)
        self.assertEqual(leaves, ASSET_D["instances"])
        internal = len(nodes) - leaves
        self.assertEqual(internal, ASSET_D["nodes"] - ASSET_D["instances"])
        self.assertEqual(internal + leaves, len(nodes))
        for index in range(len(nodes)):
            children = resource.node_children(index)
            self.assertIn(len(children), (0, 2), "the tree is binary")
            if children:
                self.assertTrue(all(child > index for child in children), "node %d is not preorder" % index)
        voxel_clusters = [index for index in range(len(resource.clusters)) if resource.is_voxel_cluster(index)]
        mesh_clusters = [index for index in range(len(resource.clusters)) if not resource.is_voxel_cluster(index)]
        self.assertEqual(len(mesh_clusters), 3, "the shipped part count is three meshes")
        self.assertEqual(len(voxel_clusters), ASSET_D["clusters"] - 3)
        for cluster in mesh_clusters:
            row = resource.clusters[cluster]
            self.assertEqual(float(row["lod_error"]), 0.0)
            self.assertEqual(resource.cluster_space(cluster), "part")
        proxy = [index for index in voxel_clusters if resource.cluster_space(index) == "assembly"]
        self.assertTrue(proxy, "the BVH must carry assembly space proxies")
        self.assertEqual(resource.part_of_mesh_cluster(mesh_clusters[0]), 0)

    def test_selection_of_real_nodes_renders(self):
        png = harness.unique_path("asset_d.png", "png")
        with harness.CliProcess(args=CLI_ARGS) as proc:
            harness.assert_ok(proc.send("load %s" % self.path), "load")
            nodes = harness.assert_ok(proc.send("nodes 24"), "nodes")["items"]
            self.assertEqual(len(nodes), 24)
            leaf = next(row for row in nodes if row["leaf"])
            internal = next(row for row in nodes if not row["leaf"])
            reps = harness.assert_ok(proc.send("representations %d" % leaf["node"]), "representations")["items"]
            self.assertTrue(reps)
            self.assertEqual(reps[-1]["kind"], "mesh")
            self.assertEqual(reps[0]["kind"], "voxel")
            harness.assert_ok(proc.send("select %d %d" % (leaf["node"], internal["node"])), "select")
            harness.assert_ok(proc.send("pick %d 0" % internal["node"]), "pick proxy")
            data = harness.assert_ok(proc.send("camera fit"), "camera fit")
            self.assertGreater(data["camera"]["distance"], 0.0)
            frame = harness.assert_ok(proc.send("render 72 48 %s" % png.replace("\\", "/")), "render")
            self.assertEqual(frame["items"], 2)
            self.assertTrue(os.path.isfile(png))
            stats = harness.assert_ok(proc.send("stats"), "stats")
            self.assertEqual(stats["renders"], 1)
            self.assertLess(stats["command_ms"]["render"], 5000.0)
            self.assertGreater(stats["command_ms"]["render"], 0.0)
            self.assertIn("load", stats["command_peak_ms"])
            self.assertEqual(stats["commands"]["render"], 1)

    def test_channels_absent_from_the_asset_are_reported(self):
        with harness.CliProcess() as proc:
            harness.assert_ok(proc.send("load %s" % self.path), "load")
            available = harness.assert_ok(proc.send("channel"), "channel read")["available"]
            self.assertNotIn("vertex_tangent", available, "D stores no tangents")
            self.assertNotIn("vertex_color", available, "D stores no vertex colors")
            self.assertIn("base_color", available)
            for name in ("vertex_tangent", "uv1"):
                err = harness.assert_failed(proc.send("channel %s" % name), "not available", "channel")
                self.assertIn(name, err)
            self.assertEqual(harness.assert_ok(proc.send("channel base_color"), "base_color")["channel"], "base_color")

    def test_axis_and_transform_convention(self):
        import numpy as np

        from atreeviewer.cli import _fallback

        resource = _fallback.FallbackResource.load(harness.asset_file("D"))
        minimum = np.asarray(resource.bounds_min, dtype=np.float64)
        maximum = np.asarray(resource.bounds_max, dtype=np.float64)
        self.assertTrue(np.all(np.isfinite(minimum)) and np.all(np.isfinite(maximum)))
        span = maximum - minimum
        self.assertTrue(np.all(span > 0.0), span)
        # The container carries no axis field. Y is the vertical axis because the
        # authored model stands on the y = 0 ground plane: its lowest point is
        # above zero while X and Z straddle it.
        self.assertGreater(float(minimum[1]), 0.0, "Y is up, nothing sits below the ground plane")
        self.assertLess(float(minimum[0]), 0.0)
        self.assertLess(float(minimum[2]), 0.0)
        # PackedInstance.transform is row major 3x4: the fourth column is the
        # assembly space translation and the first three columns are rotation and
        # scale. Every instance must therefore land inside the root bounds.
        block = np.asarray(resource.instances["transform"], dtype=np.float64)
        translation = block[:, :, 3]
        inside = np.all((translation >= minimum - 1e-3) & (translation <= maximum + 1e-3), axis=1)
        self.assertEqual(int(inside.sum()), translation.shape[0], "instances escaped the root bounds")
        linear = block[:, :3, :3]
        norms = np.linalg.norm(linear, axis=1)
        self.assertTrue(np.all(norms > 0.01), "a zero scale column makes the part invisible")
        max_scale = np.asarray(resource.instances["max_scale"], dtype=np.float64)
        self.assertTrue(np.all(norms.max(axis=1) <= max_scale + 1e-4), "max_scale must bound the linear part")
        self.assertTrue(np.all(np.abs(np.linalg.det(linear)) > 1e-6), "a mirroring or degenerate basis cannot render")
        camera = resource.summary()
        self.assertIn("nodes", camera)

    @unittest.skipIf(SKIP_ASSETS, "shipped assets are not read")
    def test_other_tiers_load(self):
        from atreeviewer.cli import _fallback

        expected = {
            "C": (618, 1235, 639),
            "B": (787, 1573, 843),
            "A": (1181, 2361, 1237),
        }
        if os.environ.get("ATREEVIEWER_FULL") != "1":
            raise unittest.SkipTest("only asset D is loaded by default, pass --full for A/B/C")
        for tier, (instances, nodes, clusters) in expected.items():
            if not harness.has_asset(tier):
                continue
            resource = _fallback.FallbackResource.load(harness.asset_file(tier))
            self.assertEqual(len(resource.instances), instances, tier)
            self.assertEqual(resource.node_count(), nodes, tier)
            self.assertEqual(len(resource.clusters), clusters, tier)


class ControllerBehaviourTest(unittest.TestCase):
    """In process checks on the facade the GUI reuses."""

    def setUp(self):
        from atreeviewer.cli._stub_renderer import StubRenderer
        from atreeviewer.cli.controller import HeadlessController

        self.controller = HeadlessController(renderer=StubRenderer(None, "rgba8unorm", 32, 32))
        self.controller.renderer_backend = "stub"
        self.events = []
        self.controller.add_listener(lambda event, payload: self.events.append((event, payload)))
        self.path = synthetic()

    def tearDown(self):
        self.controller.dispose()

    def test_listeners_fire_for_every_state_change(self):
        self.controller.load(self.path)
        self.controller.set_selection([2, 3])
        self.controller.choose(2, 0)
        self.controller.set_channel("shade")
        self.controller.drive_camera("fit", [])
        self.controller.new_tab("viewport", "v2")
        self.controller.set_layout("grid")
        self.controller.render(32, 32)
        kinds = [event for event, _payload in self.events]
        for wanted in ("loaded", "selection", "pick", "channel", "camera", "tabs", "layout", "rendered"):
            self.assertIn(wanted, kinds, "the GUI needs a %s notification" % wanted)

    def test_a_broken_listener_does_not_break_a_command(self):
        def bad(event, payload):
            raise RuntimeError("listener is broken")

        self.controller.load(self.path)
        self.events[:] = []
        self.controller.add_listener(bad)
        data = self.controller.set_selection([2])
        self.assertEqual(data["selected"], [2])
        self.assertEqual(self.controller.stats()["commands"].get("listener_errors", 0), 1)
        self.assertTrue(self.controller.last_error.startswith("listener raised"))
        self.controller.remove_listener(bad)

    def test_render_without_a_renderer_reports_a_reason(self):
        from atreeviewer.cli.controller import HeadlessController
        from atreeviewer.cli.protocol import CommandError

        lonely = HeadlessController()
        lonely.load(self.path)
        lonely.set_selection([2])
        try:
            lonely.render(16, 16)
        except CommandError as exc:
            self.assertIn("renderer", str(exc))
        else:
            self.fail("render must report why it cannot draw")
        self.assertTrue(lonely.stats()["loads"] == 1)
        lonely.dispose()

    def test_render_items_use_part_transforms_only_for_part_space(self):
        import numpy as np

        self.controller.load(self.path)
        self.controller.set_selection([2, 1])
        items = self.controller.render_items()
        self.assertEqual(len(items), 2)
        for item in items:
            if item["space"] == "part":
                self.assertFalse(np.allclose(item["transform"], np.eye(4)))
            else:
                self.assertTrue(np.allclose(item["transform"], np.eye(4)))

    def test_voxel_geometry_centres_match_the_brick_formula(self):
        import numpy as np

        from atreeviewer.cli import _fallback

        resource = _fallback.FallbackResource.load(self.path)
        voxel_cluster = next(index for index in range(len(resource.clusters)) if resource.is_voxel_cluster(index))
        geo = resource.geometry(voxel_cluster)
        row = resource.clusters[voxel_cluster]
        lod = float(row["lod_error"])
        brick = resource.bricks[int(row["brick_offset"])]
        unpacked = _fallback.unpack_brick(
            int(brick["voxel_mask"][0]),
            int(brick["voxel_mask"][1]),
            int(brick["position_and_max"][0]),
            int(brick["position_and_max"][1]),
        )
        self.assertEqual(unpacked["count"], len(unpacked["bits"]))
        self.assertGreaterEqual(geo.positions.shape[0], unpacked["count"])
        self.assertTrue(all(1 <= v <= 4 for v in unpacked["block_max"]), unpacked["block_max"])
        origin = np.array(unpacked["position"], dtype=np.float32)
        off = np.array(unpacked["offsets"][0], dtype=np.float32)
        expected = (origin + off + np.float32(0.5)) * np.float32(lod)
        self.assertTrue(
            np.allclose(geo.positions[0], expected, atol=1e-4),
            "%s vs %s (bit %d, lod %s)" % (geo.positions[0], expected, unpacked["bits"][0], lod),
        )

    def test_material_editing_persists(self):
        self.controller.load(self.path)
        row = self.controller.material_list()["items"][0]
        self.assertAlmostEqual(row["alpha_clip"], 0.333, places=3)
        self.controller.set_alpha_clip(0, 0.75)
        self.assertAlmostEqual(self.controller.material_list()["items"][0]["alpha_clip"], 0.75, places=6)
        with self.assertRaises(Exception):
            self.controller.set_alpha_clip(0, 3.0)

    def test_info_survives_a_resource_without_a_summary(self):
        """dev1 may ship AtreeResource without summary(); info must not change shape."""
        from atreeviewer.cli import _fallback
        from atreeviewer.cli.controller import HeadlessController
        from atreeviewer.cli.protocol import Command

        class CoreLike(object):
            """Delegates everything except summary, like a plain data resource."""

            def __init__(self, inner):
                self._inner = inner

            def __getattr__(self, name):
                if name == "summary":
                    raise AttributeError(name)
                return getattr(self._inner, name)

        inner = _fallback.FallbackResource.load(self.path)
        lonely = HeadlessController()
        try:
            lonely.resource = CoreLike(inner)
            lonely.resource_backend = "core"
            lonely.path = inner.path
            lonely._materials = lonely._build_materials(lonely.resource)
            info = lonely.execute(Command("info", [], "info"))
            for key, value in sorted(inner.summary().items()):
                if key in ("path", "backend"):
                    continue
                self.assertIn(key, info, "info lost %s without a resource summary" % key)
                if key in ("counts", "material_names", "bounds_min", "bounds_max"):
                    self.assertEqual(list(info[key][:4] if isinstance(info[key], (list, tuple)) else sorted(info[key].items())[:4]),
                                     list(value[:4] if isinstance(value, (list, tuple)) else sorted(value.items())[:4]),
                                     key)
                elif isinstance(value, (int, float, bool, str)):
                    self.assertEqual(info[key], value, key)
            self.assertEqual(info["backend"], "core")
            loaded_shape = set(info)
            self.assertTrue({"nodes", "clusters", "leaf_nodes", "instances"} <= loaded_shape)
        finally:
            lonely.dispose()

    def test_command_surface_is_complete(self):
        from atreeviewer.cli import protocol

        missing = []
        for name, _usage, _doc in protocol.COMMANDS:
            if name == "quit":
                continue
            command = protocol.Command(name, [], name)
            try:
                self.controller.execute(command)
            except protocol.CommandError as exc:
                text = str(exc)
                if "not implemented" in text or "no attribute" in text:
                    missing.append("%s: %s" % (name, text))
            except Exception as exc:  # any other failure is still a dispatch
                if "not implemented" in str(exc):
                    missing.append("%s: %s" % (name, exc))
        self.assertFalse(missing, "commands without a dispatch:" + os.linesep + os.linesep.join(missing))


class PackageEntryTest(unittest.TestCase):
    """python -m atreeviewer must reach the same controller without the cli module name."""

    def _run(self, argv_repr: str):
        return harness.run_python_code(
            "import runpy, sys;"
            "sys.argv=['atreeviewer'] + %s;"
            "sys.exit(runpy.run_module('atreeviewer', run_name='__main__'))" % argv_repr
        )

    def test_version_flag(self):
        proc = self._run("['--version']")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("atreeviewer", proc.stdout)

    def test_cli_flag_forwards(self):
        proc = self._run("['--cli', '--command', 'ping']")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reply = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(reply["ok"])
        self.assertEqual(reply["cmd"], "ping")

    def test_selftest_flag_forwards_arguments(self):
        proc = self._run("['--selftest', '--list']")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("suites", proc.stdout)
        self.assertIn("test_cli_end_to_end", proc.stdout)

    def test_unknown_argument_is_a_usage_error(self):
        proc = self._run("['--nonsense']")
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn("unrecognized", proc.stderr)


class MalformedContainerTest(unittest.TestCase):
    """A file that looks close enough must be refused with a precise reason."""

    def _copy_with(self, name: str, offset: int, raw: bytes) -> str:
        source = harness.synthetic_assets()[name]
        with open(source, "rb") as handle:
            blob = bytearray(handle.read())
        blob[offset : offset + len(raw)] = raw
        target = harness.unique_path(name, "broken")
        with open(target, "wb") as handle:
            handle.write(bytes(blob))
        return target.replace("\\", "/")

    def test_bad_magic(self):
        path = self._copy_with("default_raw", 0, b"XXXX")
        with harness.CliProcess() as proc:
            err = harness.assert_failed(proc.send("load %s" % path), "magic", "load")
            self.assertIn("assembly tree", err.lower())

    def test_wrong_container_version(self):
        path = self._copy_with("default_raw", 4, struct.pack("<I", 7))
        with harness.CliProcess() as proc:
            err = harness.assert_failed(proc.send("load %s" % path), "container version", "load")
            self.assertIn("7", err)

    def test_wrong_format_version(self):
        path = self._copy_with("default_raw", 8, struct.pack("<I", 1))
        with harness.CliProcess() as proc:
            err = harness.assert_failed(proc.send("load %s" % path), "format version", "load")
            self.assertIn("1", err)

    def test_truncated_file(self):
        target = harness.unique_path("truncated.atree", "broken")
        with open(harness.synthetic_assets()["default_raw"], "rb") as source:
            blob = source.read(120)
        with open(target, "wb") as handle:
            handle.write(blob)
        with harness.CliProcess() as proc:
            harness.assert_failed(proc.send("load %s" % target.replace("\\", "/")), "header", "load")

    def test_payload_larger_than_the_file(self):
        target = harness.unique_path("short_payload.atree", "broken")
        source = harness.synthetic_assets()["default_raw"]
        size = os.path.getsize(source)
        with open(source, "rb") as handle:
            blob = bytearray(handle.read(240))
        struct.pack_into("<Q", blob, 16, size * 4)
        with open(target, "wb") as handle:
            handle.write(bytes(blob))
        with harness.CliProcess() as proc:
            err = harness.assert_failed(proc.send("load %s" % target.replace("\\", "/")), "32064", "load")
            self.assertIn("bytes", err)

    def test_payload_cut_short(self):
        source = harness.synthetic_assets()["default_raw"]
        target = harness.unique_path("cut_payload.atree", "broken")
        with open(source, "rb") as handle:
            blob = handle.read()
        with open(target, "wb") as handle:
            handle.write(blob[: 240 + (len(blob) - 240) // 2])
        with harness.CliProcess() as proc:
            harness.assert_failed(proc.send("load %s" % target.replace("\\", "/")), "promises", "load")

    def test_inconsistent_array_table(self):
        target = harness.unique_path("bad_table.atree", "broken")
        with open(harness.synthetic_assets()["default_raw"], "rb") as handle:
            blob = bytearray(handle.read())
        struct.pack_into("<I", blob, 188 + 4 * 1, 9999)
        with open(target, "wb") as handle:
            handle.write(bytes(blob))
        with harness.CliProcess() as proc:
            harness.assert_failed(proc.send("load %s" % target.replace("\\", "/")), "bytes", "load")

    def test_empty_file(self):
        target = harness.unique_path("empty.atree", "broken")
        with open(target, "wb") as handle:
            handle.write(b"")
        with harness.CliProcess() as proc:
            harness.assert_failed(proc.send("load %s" % target.replace("\\", "/")), "", "load")


def _png(path: str):
    from PIL import Image

    with Image.open(path) as image:
        return image.convert("RGBA")


if __name__ == "__main__":  # pragma: no cover
    unittest.main(verbosity=2)
