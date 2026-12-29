"""The frame catalogue tool is checked on a fixture it writes, never on the shipped asset.

Owner task 2026-12-27: ``tools/repro_catalogue.py`` exists because a delivery was accepted on the
render reply's ``coverage`` alone and the PNGs under that number were black.  A test that only
re-asserted the reply would repeat the mistake, so this module reads the files the tool wrote and
decodes them, and it drives the tool against a synthetic bake rather than tier D so the suite stays
machine-independent: the rescued asset is gitignored, and a worktree does not receive ``assets/``.

Two tiers, split the way ``tests/test_advrender_acceptance.py`` splits its own:

* ``CatalogueContractTest`` needs no device and no asset.  It pins the arm table (the rescued
  numbering, including the deliberate gap where ``08`` would sit), the record that
  :func:`blank_record` writes before anything has been measured, the honest timing lanes, the
  ``--sizes`` parser, and the two usage exits that :func:`main` reaches before it touches a
  renderer.  It also reads the printed table back, because the table is the report a run leaves
  behind and the CPU number must not be able to appear in the ``gpu_ms`` column.
* ``CatalogueRunTest`` runs :func:`main` end to end on
  ``synth_assets.write_bake_asset`` at 80x60 and asserts the shape of the JSON, that every arm
  decoded its own frame, that ``gpu_ms`` came out ``null`` while ``ms`` came out a number, that
  ``png_read`` is false everywhere until ``--mark-read`` says otherwise, that a ``--verdict`` lands
  only on the arm it names, and that a catalogue nobody has judged yet still exits ``EXIT_OK``.
  Gated on ``ATREEVIEWER_FULL=1`` in ``setUpClass`` so the default tier never pays for a device; a
  gated run with no adapter is a failure, not a skip, per contract 9.4, which is what
  :func:`harness.require_gpu` enforces.

No case reads tier D, no case is ``expectedFailure``, and no case writes outside
``cache/repro_catalogue_test``.  The tool is loaded by path exactly the way
``tests/test_run_audit.py`` loads ``tools/_run_audit.py``: ``tools/**`` stays off the import path
(contract section 7), so one ``spec_from_file_location``, memoised, no child process.

Measured cost: the contract tier is a dozen cases of dict reads and one source scan, well under a
second. The run tier is four fresh sessions plus one preflight of a five node bake at 80x60.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TOOLS = os.path.join(ROOT, "tools")
for entry in (ROOT, HERE, os.path.join(ROOT, "tests", "fixtures")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import harness  # noqa: E402
import synth_assets as A  # noqa: E402

FULL = os.environ.get("ATREEVIEWER_FULL", "") == "1"

_LOADED = {}  # type: dict

#: The cheapest bake that still gives the tool something to pick: three leaf nodes carrying a
#: mesh row, one branch carrying a proxy, and a root, so ``09_single_leaf`` has an instanced leaf
#: to name and ``scope="all"`` has more than one node to draw.  Same plan
#: ``tests/test_cli_draw_proxy.py`` writes.
BAKE_PLAN = {
    "archetypes": 2,
    "ladders": [2, 2],
    "leaves": [2, 1],
    "internal_levels": 1,
    "compress": False,
}

#: The fixture run's arms: the shipped mesh lane, the ARP lane, the single-leaf lane and the
#: subtree lane.  The last two are the scoped draws, which are the arms whose node choice the
#: tool derives from the asset instead of naming, so they have to be run somewhere.
FIXTURE_ARMS = ("01_mesh_all", "04_mesh_arp", "09_single_leaf", "11_parent_subtree")
FIXTURE_SIZE = "80x60"
FIXTURE_SIZE_WH = [80, 60]


def _tool(name="repro_catalogue"):
    # type: (str) -> object
    """Load one ``tools/`` module into this process, once, without starting a child."""
    if name not in _LOADED:
        path = os.path.join(TOOLS, name + ".py")
        if not os.path.isfile(path):
            raise AssertionError("%s is not in this checkout, so the catalogue it is supposed to "
                                 "reproduce has nothing to reproduce it with" % path)
        spec = importlib.util.spec_from_file_location("atreeviewer_tool_" + name, path)
        if spec is None or spec.loader is None:
            raise AssertionError("cannot load the tool at %s" % path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        _LOADED[name] = module
    return _LOADED[name]


def _run(module, argv):
    # type: (object, list) -> tuple
    """Call the tool as a function with its report captured, and hand back (code, printed text)."""
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = module.main(list(argv))
    return code, buffer.getvalue()


class CatalogueContractTest(unittest.TestCase):
    """What the tool promises before it has opened a renderer or a file."""

    @classmethod
    def setUpClass(cls):
        cls.tool = _tool()

    def test_arm_table_keeps_the_rescued_numbering(self):
        """Ids are the join key between the two catalogues, so the set is pinned, not the count."""
        ids = self.tool.ARM_IDS
        self.assertEqual(len(ids), len(set(ids)), "two arms share an id, so results cannot be "
                                                 "compared row by row")
        for required in ("01_mesh_all", "02_vox_hw", "03_vox_cmp", "04_mesh_arp",
                         "05_vox_hw_arp", "06_vox_cmp_arp", "09_single_leaf",
                         "10_single_leaf_arp", "11_parent_subtree", "12_parent_subtree_arp",
                         "13_arp_max_exposure", "14_arp_bright_light"):
            self.assertIn(required, ids, "the rescued catalogue has %s and this one does not"
                                         % required)
        self.assertEqual([name for name in ids if name.startswith("08")], [],
                         "the rescued run has no 08; inventing one breaks the row alignment "
                         "the numbering exists for")
        self.assertEqual(
            sorted(name for name in ids if name.startswith("07_")),
            sorted("07_arp_off_%s_enable" % key.split(".")[0]
                   for key in self.tool.ARP_FEATURE_KEYS),
            "the single-effect ARP arms do not match ARP_FEATURE_KEYS")

    def test_quick_subset_is_a_proper_subset_of_the_full_table(self):
        quick = self.tool.QUICK_ARM_IDS
        self.assertTrue(quick)
        self.assertTrue(set(quick) <= set(self.tool.ARM_IDS), "--quick names an arm the table "
                                                              "does not have")
        self.assertLess(len(quick), len(self.tool.ARM_IDS),
                        "--quick covers every arm, so it is not a faster tier")
        self.assertEqual(quick, tuple(name for name in self.tool.ARM_IDS if name in quick),
                         "the quick subset left the declaration order of ARM_IDS")
        for arm in self.tool.ARMS:
            if arm.arp:
                continue
            self.assertIsInstance(arm.note, str)
            self.assertTrue(arm.note, "arm %s has no description of what it frames" % arm.arm)
            self.assertIn(arm.scope, ("all", "leaf", "subtree"))

    def test_blank_record_leaves_gpu_time_blank_and_the_picture_unread(self):
        """The two fields the rescued catalogue lacked, checked on a row nothing has run yet."""
        arm = self.tool.ARMS[0]
        row = self.tool.blank_record(arm, 64, 48, os.path.join("out", "x.png"))
        self.assertIsNone(row["gpu_ms"], "a pre-run row already carries a GPU number")
        self.assertIn("CPU", row["gpu_ms_note"],
                      "gpu_ms_note does not say the render path reports CPU milliseconds")
        self.assertIn("ViewerRenderer.render", row["gpu_ms_note"])
        self.assertIs(row[self.tool.PNG_READ_FIELD], False,
                      "png_read must start false: the tool decoded the file, it did not look")
        self.assertIn("image", row["png_read_note"].lower())
        self.assertEqual(row["picture_verdict"], "")
        self.assertIs(row["ok"], False)
        self.assertEqual(row["draw_nodes"], [])
        self.assertIsNone(row["subtree_members"])
        self.assertIn("cpu", row["ms_kind"])
        self.assertEqual(row["width"], 64)
        self.assertEqual(row["height"], 48)
        self.assertEqual(row["size_label"], "64x48")

    def test_blank_record_carries_every_rescued_field(self):
        """Row alignment is the point of the tool, so a dropped rescued key is a silent regression."""
        row = self.tool.blank_record(self.tool.ARMS[0], 64, 48, "out/x.png")
        missing = [key for key in self.tool.RESCUE_KEYS if key not in row]
        self.assertEqual(missing, [], "the rescued catalogue reports %s and this tool does not"
                                      % ", ".join(missing))
        self.assertNotIn("arp_enabled", row,
                         "arp_enabled restated arp, which is why it was dropped; the full "
                         "switch table lives in arp_state instead")

    def test_every_arm_declares_a_state_the_protocol_accepts(self):
        """An arm id is a claim about the session, so the row behind it has to make that claim.

        ``01b_mesh_all_basecolor`` is the case this pins: it was written with the default channel,
        so the arm framed the same bytes as ``01_mesh_all`` and the catalogue reported a base colour
        lane nobody asked the renderer for.  The channel and backend names are read from the
        protocol's own tables rather than from a list copied here.
        """
        from atreeviewer.cli import protocol
        self.assertIn("base_color", protocol.CHANNELS)
        for arm in self.tool.ARMS:
            self.assertIn(arm.channel, protocol.CHANNELS,
                          "arm %s sets a channel the verb cannot name" % arm.arm)
            if arm.voxel_backend:
                self.assertIn(arm.voxel_backend, protocol.VOXEL_BACKENDS)
            for key in list(arm.arp_sets) + ([arm.arp_feature] if arm.arp_feature else []):
                self.assertIn(key, protocol.ARP_KEYS,
                              "arm %s drives a parameter ARP does not have" % arm.arm)
            self.assertEqual("arp" in arm.arm, arm.arp,
                             "arm %s is named for ARP and does not enable it, or the other way"
                             % arm.arm)
            if "basecolor" in arm.arm:
                self.assertEqual(arm.channel, "base_color")
            if "_vox_hw" in arm.arm:
                self.assertEqual(arm.voxel_backend, "hardware")
            if "_vox_cmp" in arm.arm:
                self.assertEqual(arm.voxel_backend, "compute")

    def test_choose_nodes_names_a_leaf_and_the_smallest_branch_that_reaches_one(self):
        """The scoped arms derive their node from the asset, so the derivation is pinned here.

        Returning the branch id rather than its member list is what makes ``node draw N subtree``
        a command at all, and the smallest-subtree rule is what keeps ``11_parent_subtree`` the
        same arm on a tree with a thousand branches.
        """
        items = [
            {"node": 0, "instance": None, "children": [1, 2]},
            {"node": 1, "instance": None, "children": [3, 4]},
            {"node": 2, "instance": 0, "children": []},
            {"node": 3, "instance": 0, "children": []},
            {"node": 4, "instance": 1, "children": []},
        ]
        leaf, branch, members = self.tool.choose_nodes(items)
        self.assertEqual(leaf, 2, "the lowest instanced node is 2")
        self.assertEqual(branch, 1, "node 1 is the smallest branch that still reaches a leaf")
        self.assertEqual(members, 3, "the subtree of 1 is 1, 3 and 4")
        self.assertEqual(self.tool.choose_nodes([{"node": 0, "instance": 0, "children": []}]),
                         (0, None, 0), "a tree with no branch answers with a subtree anyway")

    def test_parse_size_takes_both_separators_and_refuses_rubble(self):
        self.assertEqual(self.tool.parse_size("1280x720"), (1280, 720))
        self.assertEqual(self.tool.parse_size("640*360"), (640, 360))
        self.assertEqual(self.tool.parse_size(" 80 X 60 "), (80, 60))
        for bad in ("1280", "1280x", "axb", "4x4", "9000x9000"):
            with self.assertRaises(ValueError, msg="parse_size accepted %r" % bad):
                self.tool.parse_size(bad)

    def test_a_missing_asset_exits_before_any_renderer_is_touched(self):
        """``EXIT_NO_ASSET`` is reachable without a device, which is what makes it testable here."""
        gone = os.path.join(harness.cache_dir(), "no_such_asset_for_this_case.atree")
        self.assertFalse(os.path.exists(gone))
        code, text = _run(self.tool, ["--asset", gone])
        self.assertEqual(code, self.tool.EXIT_NO_ASSET)
        self.assertIn("no asset", text)

    def test_a_verdict_needs_the_mark_read_that_names_its_arm(self):
        """Reachable with no device: the guard sits ahead of asset resolution in :func:`main`."""
        code, text = _run(self.tool, ["--out", harness.cache_dir("repro_catalogue_usage"),
                                      "--verdict", "01_mesh_all::looked at it"])
        self.assertEqual(code, self.tool.EXIT_USAGE)
        self.assertIn("--mark-read", text)

    def test_marking_an_absent_catalogue_is_a_usage_error(self):
        empty = os.path.join(harness.cache_dir("repro_catalogue_usage"), "not_written")
        code, text = _run(self.tool, ["--out", empty, "--mark-read", "01_mesh_all"])
        self.assertEqual(code, self.tool.EXIT_USAGE)
        self.assertIn("no catalogue", text)
        self.assertFalse(os.path.isdir(empty),
                         "--mark-read creates output; it is a reader's annotation, not a run")

    def test_the_printed_table_cannot_pass_a_cpu_number_off_as_gpu_time(self):
        """The table is the report a run leaves on the terminal, so the blank lane is checked here."""
        rows = [self.tool.blank_record(arm, 64, 48, "out/%s.png" % arm.arm)
                for arm in self.tool.ARMS[:3]]
        for index, row in enumerate(rows):
            row["ok"] = True
            row["ms"] = 1234.5 + index
            row["coverage"] = 1.0
            row["foreground_levels"] = 15
            row["seconds"] = 2.0
            row["items"] = 296
            row["vertices"] = 6503891
            row["top_row_rgb"] = [0, 0, 0]
            row["png_pixels"] = {"readable": True, "black_fraction": 1.0,
                                 "top_row_rgb": [0, 0, 0]}
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            self.tool.print_table(rows, [self.tool.QUICK_SIZE])
        text = buffer.getvalue()
        self.assertIn("gpu_ms", text)
        self.assertNotIn("1234", text,
                         "the CPU milliseconds reached the table next to a gpu_ms column")
        self.assertIn("black%", text, "the table does not show the picture lane it exists to show")
        self.assertIn("NO", text, "an unopened frame is not marked unread in the table")
        rows[0][self.tool.PNG_READ_FIELD] = True
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            self.tool.print_table(rows, [self.tool.QUICK_SIZE])
        self.assertIn("yes", buffer.getvalue())

    def test_defaults_stay_inside_the_checkout(self):
        """No machine path is baked in: the default output hangs off ``REPO_ROOT`` and ``cache``."""
        tool = self.tool
        self.assertEqual(os.path.dirname(tool.DEFAULT_OUT),
                         os.path.join(tool.REPO_ROOT, "cache"))
        self.assertEqual(tool.CATALOGUE_NAME, "frames.json")
        self.assertEqual(tool.DEFAULT_SIZE, (1280, 720))
        self.assertEqual(tool.QUICK_SIZE, (640, 360))
        self.assertEqual(tool.TIER, "D")
        with open(os.path.join(TOOLS, "repro_catalogue.py"), "r", encoding="utf-8") as handle:
            source = handle.read()
        self.assertIsNone(re.search(r"[A-Za-z]:[\\/]", source),
                          "the tool carries a drive-letter path, so it only runs on one machine")
        self.assertIsNone(re.search(r"/(home|Users|mnt)/", source),
                          "the tool carries a posix home path, so it only runs on one machine")
        self.assertIn("from tests import harness", source,
                      "the default asset is not resolved through tests.harness")


class CatalogueRunTest(unittest.TestCase):
    """The tool as a whole, on a five node bake the fixture layer writes in milliseconds."""

    @classmethod
    def setUpClass(cls):
        if not FULL:
            raise unittest.SkipTest("frames need ATREEVIEWER_FULL=1")
        harness.require_gpu("the repro_catalogue fixture frames")
        cls.tool = _tool()
        cls.out = harness.cache_dir("repro_catalogue_test")
        cls.asset = harness.unique_path("repro_fixture.atree", "repro_catalogue_test")
        A.write_bake_asset(cls.asset, **BAKE_PLAN)
        cls.json_path = os.path.join(cls.out, cls.tool.CATALOGUE_NAME)
        if os.path.isfile(cls.json_path):
            os.remove(cls.json_path)
        cls.code, cls.output = _run(cls.tool, [
            "--asset", cls.asset, "--out", cls.out,
            "--sizes", FIXTURE_SIZE, "--only", ",".join(FIXTURE_ARMS)])
        with open(cls.json_path, "r", encoding="utf-8") as handle:
            cls.catalogue = json.load(handle)
        cls.rows = {row["arm"]: row for row in cls.catalogue["arms"]}

    def test_the_run_completed_and_left_both_kinds_of_output(self):
        self.assertEqual(self.code, self.tool.EXIT_OK,
                         "the fixture run did not complete: %s" % self.output[-400:])
        self.assertEqual(self.catalogue["missing"], [])
        self.assertEqual(self.catalogue["tool"], "tools/repro_catalogue.py")
        self.assertEqual(self.catalogue["sizes"], [FIXTURE_SIZE_WH])
        self.assertEqual(self.catalogue["arm_ids"], list(FIXTURE_ARMS))
        self.assertEqual(self.catalogue["asset"]["resolved_via"], "--asset")
        self.assertEqual(self.catalogue["asset"]["bytes"], os.path.getsize(self.asset))
        self.assertEqual(sorted(self.rows), sorted(FIXTURE_ARMS))
        for arm, row in self.rows.items():
            self.assertTrue(os.path.isfile(row["png"]), "%s recorded a png that is not there" % arm)

    def test_every_written_arm_decoded_the_frame_it_claims_to_have_written(self):
        """A row whose PNG cannot be read is the failure this tool was written against."""
        for arm, row in self.rows.items():
            pixels = row["png_pixels"]
            self.assertIsNotNone(pixels, "%s has no pixel block" % arm)
            self.assertTrue(pixels["readable"], "%s: %s" % (arm, pixels.get("error")))
            self.assertEqual(pixels["size"], FIXTURE_SIZE_WH,
                             "%s was framed at a size the run did not ask for" % arm)
            self.assertEqual(row["width"], FIXTURE_SIZE_WH[0])
            self.assertEqual(len(pixels["sha256"]), 64)
            self.assertGreater(pixels["bytes"], 0)
            for lane in ("mean_rgb", "top_row_rgb", "bottom_row_rgb", "row_span",
                         "black_fraction", "nonblack_fraction", "uniform",
                         "distinct_colours_quantised"):
                self.assertIn(lane, pixels, "%s png block has no %s" % (arm, lane))
            self.assertAlmostEqual(pixels["black_fraction"] + pixels["nonblack_fraction"], 1.0,
                                   places=4)

    def test_gpu_time_stays_null_while_the_cpu_number_is_measured(self):
        for arm, row in self.rows.items():
            self.assertIsNone(row["gpu_ms"], "%s reports a GPU time the shared device cannot take"
                                             % arm)
            self.assertEqual(row["gpu_ms_note"], self.tool.GPU_MS_NOTE)
            self.assertIsInstance(row["ms"], (int, float),
                                  "%s lost the CPU measurement it does have" % arm)
            self.assertGreater(row["ms"], 0.0)
            self.assertEqual(row["ms_kind"], self.tool.MS_KIND)

    def test_png_read_is_false_for_every_arm_until_somebody_marks_it(self):
        for arm, row in self.rows.items():
            self.assertIs(row[self.tool.PNG_READ_FIELD], False,
                          "%s reports itself opened by a tool that only decoded it" % arm)
            self.assertEqual(row["picture_verdict"], "")
        reading = self.catalogue["reading"]
        self.assertEqual(reading["arms"], len(FIXTURE_ARMS))
        self.assertEqual(reading["png_read"], 0)
        self.assertEqual(sorted(reading["unread"]), sorted(FIXTURE_ARMS))
        self.assertIn("0 of %d" % len(FIXTURE_ARMS), self.output)

    def test_the_arp_lane_and_the_shipped_lane_are_told_apart(self):
        shipped = self.rows["01_mesh_all"]
        arp = self.rows["04_mesh_arp"]
        self.assertIs(shipped["arp"], False)
        self.assertEqual(shipped["arp_off"], [])
        self.assertIs(arp["arp"], True)
        self.assertIsInstance(arp["arp_state"], dict,
                              "the ARP arm recorded no switch table to read back")
        self.assertEqual(arp["channel"], shipped["channel"])
        leaf = self.rows["09_single_leaf"]
        self.assertIsInstance(leaf["draw_nodes"], list)
        self.assertEqual(len(leaf["draw_nodes"]), 1,
                         "the single leaf arm drew %d nodes, so it is not the arm its id names"
                         % len(leaf["draw_nodes"]))
        self.assertEqual(leaf["scope"], "leaf")
        self.assertIsNone(leaf["subtree_members"],
                          "a leaf-only arm recorded a subtree width it never asked for")
        subtree = self.rows["11_parent_subtree"]
        self.assertEqual(subtree["scope"], "subtree")
        self.assertEqual(len(subtree["draw_nodes"]), 1,
                         "the subtree arm names %d roots, and only one node was meant to be "
                         "the thing asked to draw" % len(subtree["draw_nodes"]))
        self.assertGreaterEqual(subtree["subtree_members"], 2,
                                "subtree_members says the chosen branch has no subtree, so the "
                                "arm cannot separate a node from its children")
        self.assertGreater(subtree["drawn_count"], leaf["drawn_count"],
                           "drawing a branch with its subtree drew no more nodes than one leaf")
        for arm, row in self.rows.items():
            self.assertIsInstance(row["steps"], list)
            self.assertTrue(row["steps"], "%s recorded no command trail" % arm)
            self.assertIsNone(row["error"])
            self.assertIsInstance(row["nodes_without_row"], int)

    def test_an_unjudged_catalogue_still_exits_zero(self):
        """The lesson of the rejected delivery: a picture verdict is a field, never an exit code.

        The ARP arm of this fixture is expected to download a near black frame, the same thing the
        rescued tier D frames did.  That must not turn the run red, and it must not turn the run
        green either: the code says the catalogue is complete, and the rows say nobody has looked.
        """
        self.assertEqual(self.code, self.tool.EXIT_OK)
        self.assertIn("picture verdict is not this exit code", self.output)
        black = [arm for arm, row in self.rows.items()
                 if (row["png_pixels"] or {}).get("black_fraction", 0.0) > 0.5]
        for arm in black:
            self.assertIs(self.rows[arm][self.tool.PNG_READ_FIELD], False,
                          "%s is dark and the run still claims somebody read it" % arm)

    def _scratch_catalogue(self, name):
        """A private copy of the run's manifest, so two cases can annotate without racing."""
        target = os.path.join(self.out, name + ".json")
        with open(self.json_path, "r", encoding="utf-8") as handle:
            text = handle.read()
        with open(target, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        return target

    @staticmethod
    def _rows(path):
        with open(path, "r", encoding="utf-8") as handle:
            catalogue = json.load(handle)
        return catalogue, {row["arm"]: row for row in catalogue["arms"]}

    def test_mark_read_records_the_reader_and_leaves_the_rest_unread(self):
        scratch = self._scratch_catalogue("mark_one")
        code, text = _run(self.tool, ["--out", self.out, "--json", scratch,
                                      "--mark-read", "01_mesh_all",
                                      "--seen-by", "tests.test_repro_catalogue"])
        self.assertEqual(code, self.tool.EXIT_OK, text)
        marked, rows = self._rows(scratch)
        self.assertIs(rows["01_mesh_all"][self.tool.PNG_READ_FIELD], True)
        self.assertEqual(rows["01_mesh_all"]["png_read_by"], "tests.test_repro_catalogue")
        self.assertGreater(len(rows["01_mesh_all"]["png_read_at"]), 0)
        for arm in FIXTURE_ARMS[1:]:
            self.assertIs(rows[arm][self.tool.PNG_READ_FIELD], False,
                          "--mark-read flipped an arm it did not name")
            self.assertEqual(rows[arm]["picture_verdict"], "")
        self.assertEqual(marked["reading"]["png_read"], 1)
        self.assertEqual(marked["reading"]["unread"], sorted(FIXTURE_ARMS[1:]))
        code, text = _run(self.tool, ["--out", self.out, "--json", scratch,
                                      "--mark-read", "no_such_arm"])
        self.assertEqual(code, self.tool.EXIT_USAGE)
        self.assertIn("does not have", text)

    def test_a_written_verdict_lands_on_the_named_arm_and_on_nothing_else(self):
        """The judgement lane: a string in the JSON, with no code path that reads it back."""
        scratch = self._scratch_catalogue("mark_verdicts")
        code, text = _run(self.tool, [
            "--out", self.out, "--json", scratch, "--mark-read", "04_mesh_arp,09_single_leaf",
            "--seen-by", "dev2",
            "--verdict", "04_mesh_arp::tree silhouette intact, unlit, background gone",
            "--verdict", "09_single_leaf::one leaf cluster over the shipped gradient"])
        self.assertEqual(code, self.tool.EXIT_OK, text)
        marked, rows = self._rows(scratch)
        self.assertEqual(rows["04_mesh_arp"]["picture_verdict"],
                         "tree silhouette intact, unlit, background gone")
        self.assertEqual(rows["04_mesh_arp"]["picture_verdict_by"], "dev2")
        self.assertGreater(len(rows["04_mesh_arp"]["picture_verdict_at"]), 0)
        self.assertEqual(rows["09_single_leaf"]["picture_verdict"],
                         "one leaf cluster over the shipped gradient")
        self.assertIs(rows["09_single_leaf"][self.tool.PNG_READ_FIELD], True,
                      "a verdict was written for an arm the file still claims nobody opened")
        self.assertEqual(rows["01_mesh_all"]["picture_verdict"], "",
                         "--verdict judged an arm nobody named")
        self.assertIs(rows["01_mesh_all"][self.tool.PNG_READ_FIELD], False)
        self.assertEqual(marked["reading"]["png_read"], 2)
        for argv in (["--mark-read", "01_mesh_all", "--verdict", "no_separator"],
                     ["--mark-read", "01_mesh_all", "--verdict", "no_such_arm::text"],
                     ["--mark-read", "01_mesh_all", "--verdict", "01_mesh_all::"]):
            code, text = _run(self.tool, ["--out", self.out, "--json", scratch] + argv)
            self.assertEqual(code, self.tool.EXIT_USAGE, "%s was accepted" % argv[-1])


if __name__ == "__main__":
    unittest.main()
