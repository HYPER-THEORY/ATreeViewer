"""Does :mod:`tools.gpu_frame_time` actually measure GPU time? (FULL tier only).

This suite tests the INSTRUMENT, never the product's frame budget. The 5 ms ceiling the
owner stated is checked by ``tools/gpu_frame_time.py`` at its exit code, and deliberately
not here: a unit test that asserted it would go red on a slower GPU, on a machine whose
driver does not advertise ``timestamp-query``, or under a remote desktop session, and a red
suite that means "this machine is slower" is worse than no suite.

What is asserted instead:

1. the probe reads real wgpu timestamp queries and returns a positive frame span;
2. the measurement is monotone in work -- an empty frame is cheaper than a frame that
   holds every leaf node, and a handful of nodes sits between them. Each rung holds its
   set ``AMPLIFY`` times so that a light asset cannot pass by being on the fixed
   submission floor at both ends;
3. repeated frames of one state land inside a stated spread, so a median is worth quoting;
4. per pass spans never exceed the frame span that contains them;
5. bracketing a frame with timestamps does not move a single pixel, which is the promise
   that this instrument is a measurement and not a render change;
6. the asset's ``.T3D`` materials reach the right TABLE ROWS. The container stores material
   names only and the ``.T3D`` files carry different names of their own, so nothing matches
   by name and alphabetical order pairs bark with the leaf row. The role heuristic is what
   the owner verified by eye, and a test is the only place that verdict can be pinned;
7. a frame that got no textures is REFUSED (exit 5) rather than reported, and a frame that
   got them but was drawn under a non-colour channel is not sold as an acceptance picture;
8. the two swept voxel levers refuse a misspelling at the option parser (exit 1) instead of
   running one picture four times under four labels, and they are validated against the lists
   the render layer owns rather than a copy this file could outlive;
9. every cell carries the evidence that it drew what its row claims -- the tokens the CLI
   accepted, the tokens the renderer reports it used, the node and voxel counts behind the
   frame, and a picture grading of the frame itself -- and a cell that lacks any of it is
   reported invalid and cannot pass, which is exit 6 rather than a renumbered exit 3;
10. an arm that has no lever gets one row, not a fake sweep.

Everything GPU-side is skipped when the tier is not ``--full`` or the device cannot be
asked for timestamps. A device without ``timestamp-query`` is a capability the instrument
needs and does not have, so that case says so out loud rather than passing on nothing.
"""

from __future__ import annotations

import importlib.util
import json
import os
import statistics
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for _entry in (HERE, os.path.join(HERE, "fixtures"), os.path.join(ROOT, "tools")):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

from tests import harness  # noqa: E402

FULL = os.environ.get("ATREEVIEWER_FULL", "") == "1"

#: Spread a median may claim on a shared desktop. The shipped tier D voxel frames move by
#: a few per cent run to run; a third is the loosest bound that still catches an
#: instrument reporting noise or zeroes.
STABILITY_TOLERANCE = 0.35

#: An empty frame has to be this much cheaper than the full one for the number to be
#: tracking drawn work rather than fixed submission overhead.
MIN_WORK_RATIO = 1.5

#: How many instances of each rung's set one timed frame holds. The lightest available
#: asset has to be amplified for the ratio above to mean anything; see the monotone test.
AMPLIFY = 8


def _load_tool():
    path = os.path.join(ROOT, "tools", "gpu_frame_time.py")
    spec = importlib.util.spec_from_file_location("gpu_frame_time", path)
    if spec is None or spec.loader is None:
        raise AssertionError("could not load %s" % path.replace("\\", "/"))
    module = importlib.util.module_from_spec(spec)
    sys.modules["gpu_frame_time"] = module
    spec.loader.exec_module(module)
    return module


def _skip_if_no_vram(exc):
    """Skip when the card is full, re-raise anything else.

    Another process holding the whole frame buffer pool is a missing capability of this
    machine right now, not a broken instrument, and a red suite that means "the GPU is
    busy" teaches nobody anything. An upload failure with any other reason still lands as
    a real error.
    """
    if "not enough memory" in str(exc).lower():
        raise unittest.SkipTest("the GPU would not take the frame's buffers: %s"
                                % " ".join(str(exc).split())[:160])
    raise exc


def _quiet_main(tool, argv):
    """Run the tool's entry point with its report captured, and hand back (code, text).

    A usage refusal prints to stderr; left attached to the terminal it looks like a failing test's
    own noise, which is the one thing a suite whose whole job is honest reporting must not do.
    """
    import contextlib
    import io

    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
        code = tool.main(argv)
    return code, buffer.getvalue()


class _ProbeCase(unittest.TestCase):
    """Shared device, controller and renderer for one class of probe assertions."""

    tool = None

    @classmethod
    def setUpClass(cls) -> None:
        if not FULL:
            raise unittest.SkipTest("GPU timing needs the full tier (ATREEVIEWER_FULL=1)")
        cls.tool = _load_tool()
        try:
            adapter, device, queue = cls.tool.timestamped_device()
        except Exception as exc:
            raise unittest.SkipTest(
                "this device cannot answer GPU timestamp queries: %s: %s"
                % (type(exc).__name__, exc))
        cls.device = device
        cls.adapter = adapter
        cls.assets = cls._pick_asset()
        if cls.assets is None:
            raise unittest.SkipTest("no .atree to time: no shipped tier and no replica writer")

    @classmethod
    def _pick_asset(cls):
        """(path, origin) -- the shipped tier D when it is checked out, else its replica."""
        try:
            if harness.has_asset("D"):
                return harness.asset_file("D"), "shipped"
        except Exception:
            pass
        try:
            return cls.tool.build_replica("D"), "replica"
        except Exception:
            return None


# -----------------------------------------------------------------------------
# the instrument on its own, with no scene at all
# -----------------------------------------------------------------------------


class ProbePlumbingTest(unittest.TestCase):
    """The probe's query accounting, which is where this instrument can silently lie."""

    def test_resolve_range_covers_only_written_queries(self) -> None:
        """An unwritten query inside a resolved range loses the wgpu device outright.

        ``resolve_query_set`` must be handed exactly the slots something stamped. This is
        not a style point: the first version of this tool resolved its whole query set and
        every measured frame died with "Parent device is lost".
        """
        tool = _load_tool()
        try:
            _adapter, device, _queue = tool.timestamped_device()
        except Exception as exc:
            raise unittest.SkipTest("no timestamp-capable device: %s" % exc)
        probe = tool.FrameProbe(device)
        self.assertEqual(probe._next, 0, "a fresh probe has written no queries")
        self.assertEqual(probe._written, 0)
        pair = probe._alloc("encoder", "atree-frame")
        self.assertIsNotNone(pair)
        second = probe._alloc("pass", "atree-voxel-raster")
        self.assertIsNotNone(second)
        # Slots are handed out in disjoint increasing pairs, so a resolve of ``_next``
        # cannot name a slot that no writer was told about.
        self.assertEqual(second[0], pair[1] + 1)
        self.assertEqual(probe._next, 4)


# -----------------------------------------------------------------------------
# the instrument on a real scene
# -----------------------------------------------------------------------------


class GpuFrameTimeTest(_ProbeCase):

    #: Every monotonicity assertion runs on the arm that carries real payload, so a
    #: frame that drew nothing cannot pass by being cheap on both sides.
    HEAVY_ARM = "voxel0"

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        from atreeviewer.cli import controller as controller_module
        from atreeviewer.render.offscreen import make_renderer

        path, origin = cls.assets
        controller = controller_module.HeadlessController()
        controller.load(path)
        cls.controller = controller
        cls.origin = origin
        cls.leaves = cls.tool.leaf_nodes(controller)
        if not cls.leaves:
            raise unittest.SkipTest("the timed asset names no leaf nodes")
        cls.renderer = make_renderer(320, 240, device=cls.device)
        cls.png_dir = harness.cache_dir("gpu_frame_time_test")

    def _timings(self, nodes, arm, samples=5, warmup=2, repeat=1):
        """Time one frame state and return the tool's timing block."""
        chosen, skipped = self.tool.arm_rows(self.controller, nodes, arm)
        for node, rep in chosen.items():
            self.controller.choose(int(node), {"representation_index": int(rep)})
        self.controller.draw_nodes(sorted(chosen))
        self.renderer.resize(640, 360)
        try:
            return self.tool.time_frames(self.controller, self.renderer, 640, 360,
                                         samples, warmup, self.png_dir,
                                         "probe_%s_%d" % (arm, len(chosen)), repeat=repeat)
        except Exception as exc:
            _skip_if_no_vram(exc)

    def test_timestamps_measure_a_real_frame(self) -> None:
        """The instrument reports a positive span and a frame PNG with content."""
        from atreeviewer.render.offscreen import color_histogram

        timing = self._timings(self.leaves, self.HEAVY_ARM)
        self.assertGreater(len(self.controller.render_items()), 0,
                           "the draw set must hold nodes for the number to mean anything")
        median = float(timing["gpu_ms_median"])
        self.assertGreater(median, 0.0, "gpu_ms_median came back zero")
        self.assertLess(median, 1.0e4, "gpu_ms_median is not a millisecond scale number")
        self.assertEqual(timing["samples"], 5)
        pngs = sorted(row["png"] for row in timing["frames"] if "png" in row)
        self.assertTrue(pngs, "no frame PNG was written")
        pixels = harness.load_png(pngs[0])
        self.assertEqual(tuple(pixels.shape[:2]), (360, 640))
        self.assertGreaterEqual(len(color_histogram(pixels, 8)), 2,
                                "the timed frame holds no colors at all")

    def test_measurement_is_monotone_in_work(self) -> None:
        """Nothing drawn is cheaper than a few nodes, which is cheaper than everything.

        Every rung of the ladder multiplies its set by ``AMPLIFY`` instances, because the
        shape replica is a light asset: one pass of its 146 leaves costs a few
        microseconds and sits inside the fixed per frame floor, which would let a probe
        that only ever reported the submission overhead look monotone. Amplifying holds
        the floor constant and scales only the drawn instances, so the ratio below is a
        measurement of work and not of submit cost.
        """
        empty = self._timings([], self.HEAVY_ARM, samples=4, warmup=2, repeat=AMPLIFY)
        few = self._timings(self.leaves[:4], self.HEAVY_ARM,
                            samples=4, warmup=2, repeat=AMPLIFY)
        wide = self._timings(self.leaves, self.HEAVY_ARM,
                             samples=4, warmup=2, repeat=AMPLIFY)
        low, mid, high = (float(empty["gpu_ms_median"]), float(few["gpu_ms_median"]),
                          float(wide["gpu_ms_median"]))
        self.assertGreater(high, 0.0)
        self.assertLess(low, high,
                        "an empty frame (%.4f ms) was not cheaper than the wide one "
                        "(%.4f ms), so the probe is not tracking drawn work" % (low, high))
        self.assertGreaterEqual(high, low * MIN_WORK_RATIO,
                                "the wide frame is only %.2fx the empty frame, which is "
                                "not a measurement of work" % (high / max(low, 1e-9)))
        self.assertLessEqual(mid, high * (1.0 + STABILITY_TOLERANCE),
                             "four nodes measured above every node")

    def test_median_is_stable_within_a_stated_tolerance(self) -> None:
        """Repeated frames of one state agree, so the median is worth reporting."""
        timing = self._timings(self.leaves[:8], self.HEAVY_ARM,
                               samples=7, warmup=3)
        values = [float(row["gpu_ms"]) for row in timing["frames"]]
        self.assertEqual(len(values), 7)
        median = statistics.median(values)
        self.assertGreater(median, 0.0)
        spread = (max(values) - min(values)) / median
        self.assertLessEqual(spread, STABILITY_TOLERANCE,
                             "frame spread %.3f exceeds the %.3f tolerance: %s"
                             % (spread, STABILITY_TOLERANCE, values))
        self.assertLessEqual(float(timing["gpu_ms_min"]), float(timing["gpu_ms_median"]))
        self.assertLessEqual(float(timing["gpu_ms_median"]), float(timing["gpu_ms_max"]))

    def test_pass_spans_fit_inside_the_frame_span(self) -> None:
        """Per pass attribution cannot exceed the bracket that contains it."""
        timing = self._timings(self.leaves[:6], self.HEAVY_ARM,
                               samples=3, warmup=2)
        first = timing["frames"][0]
        frame = float(first["gpu_ms"])
        passes = first["pass_ms"]
        self.assertTrue(passes, "no pass was stamped, so the probe sees no passes at all")
        for name, ms in passes.items():
            self.assertGreaterEqual(ms, 0.0, "%s came back negative" % name)
            self.assertLessEqual(ms, frame * (1.0 + 1e-6),
                                 "%s (%.4f ms) exceeded the frame span (%.4f ms)"
                                 % (name, ms, frame))
        self.assertIn("atree-frame", first["encoder_ms"],
                      "the frame encoder was not bracketed; saw %s"
                      % sorted(first["encoder_ms"]))

    def test_stamping_a_frame_does_not_move_a_pixel(self) -> None:
        """The instrument is a measurement.

        An MSAA frame with 4x samples resolves hundreds of blended edge colors, so a
        change to the pass structure is visible bit for bit. If bracketing a frame with
        timestamps altered what it drew, this would fail, and the whole point of the tool
        -- reporting the shipped pipeline's cost -- would be void.
        """
        chosen, _skipped = self.tool.arm_rows(self.controller, self.leaves[:6],
                                              self.HEAVY_ARM)
        for node, rep in chosen.items():
            self.controller.choose(int(node), {"representation_index": int(rep)})
        self.controller.draw_nodes(sorted(chosen))
        items = self.controller.render_items()
        self.renderer.resize(320, 180)
        try:
            self.controller._push_to_renderer(self.renderer, items, 320, 180)
            self.renderer.render()
            plain = self.renderer.read_pixels()
            timing = self.tool.time_frames(self.controller, self.renderer, 320, 180,
                                           1, 0, None, "probe_pixel_identity")
            stamped = self.renderer.read_pixels()
        except Exception as exc:
            _skip_if_no_vram(exc)
        self.assertEqual(plain.tobytes(), stamped.tobytes(),
                         "timing the frame changed the pixels (median %.4f ms, passes %s)"
                         % (float(timing["gpu_ms_median"]), sorted(timing["pass_ms_median"])))
        self.assertEqual(self.renderer.stats().get("msaa_samples"),
                         self.renderer.stats().get("msaa_requested"),
                         "the timed renderer fell back off its requested sample count")


# -----------------------------------------------------------------------------
# material binding: the harness must texture the frame, or say that it did not
# -----------------------------------------------------------------------------


class MaterialBindingTest(unittest.TestCase):
    """The asset's materials must reach the frame, and a bare run must be refused.

    None of this needs a GPU. ``HeadlessController.load_material`` fills the ``MaterialTable``
    with paths and parameters on the host; the render layer decodes the images later. So the
    mapping assertions run everywhere, which matters, because the wrong pairing (bark on the
    leaf row) is invisible in a millisecond figure and only shows up in the picture.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    @classmethod
    def _shipped_asset(cls):
        """Tier D's shipped bake, but only when its ``Material/`` sidecars are checked out."""
        try:
            if not harness.has_asset("D"):
                return None
            path = harness.asset_file("D")
        except Exception:
            return None
        return path if cls.tool.material_files(path) else None

    def _controller(self, path):
        from atreeviewer.cli import controller as controller_module

        controller = controller_module.HeadlessController()
        controller.load(path)
        return controller

    def test_default_binding_is_by_role_not_by_filename_order(self) -> None:
        """Row 0 (the double sided leaf row) gets the FOLIAGE material, row 1 gets BARK.

        The container stores material names only, and the ``.T3D`` files carry their own names
        (``MI_Yoshino_Cherry_01_Foliage``), which match nothing in the table -- so there is no
        auto match to blame and no ordering to trust. Sorting the sidecar folder alphabetically
        puts ``MI_Yoshino_Cherry_01_Bark`` FIRST, which is exactly the wrong row 0. This test
        states the alphabetical order and then asserts the binding contradicts it.
        """
        path = self._shipped_asset()
        if path is None:
            raise unittest.SkipTest("no shipped tier D with a Material/ folder checked out")
        files = self.tool.material_files(path)
        self.assertIn("Bark", os.path.basename(files[0]),
                      "the fixture moved: alphabetical order no longer starts with Bark, "
                      "so this test's premise needs restating rather than deleting")

        controller = self._controller(path)
        report = self.tool.bind_materials(controller, path)
        self.assertEqual(report["errors"], [], "a sidecar failed to apply: %s" % report["errors"])
        self.assertEqual(report["materials_bound"], 2,
                         "the role heuristic should bind both rows of tier D: %s" % report["notes"])
        self.assertTrue(report["acceptance_picture"])

        by_index = {int(row["index"]): row for row in report["bound"]}
        self.assertIn("Foliage", os.path.basename(by_index[0]["source"]),
                      "row 0 is the double sided leaf material and must not wear bark")
        self.assertIn("Bark", os.path.basename(by_index[1]["source"]),
                      "row 1 is the tileable bark material and must not wear foliage")

        items = {int(row["index"]): row for row in controller.material_list()["items"]}
        self.assertIn("Foliage", items[0]["base_color_map"],
                      "the table's row 0 base colour map is not the foliage atlas")
        self.assertIn("Bark", items[1]["base_color_map"],
                      "the table's row 1 base colour map is not the bark texture")
        # Applying the leaf material must not quietly cancel the row's own shading.
        self.assertTrue(items[0]["double_sided"], "row 0 stopped being double sided")
        self.assertFalse(items[1]["double_sided"], "row 1 became double sided")

    def test_explicit_materials_override_the_heuristic_and_are_honoured(self) -> None:
        """``--materials INDEX=PATH`` decides the row, including when it decides it wrongly.

        Deliberately inverted here: if the explicit mapping were ignored, or applied by name
        rather than index, this would come back with the sensible pairing and hide the bug.
        """
        path = self._shipped_asset()
        if path is None:
            raise unittest.SkipTest("no shipped tier D with a Material/ folder checked out")
        files = self.tool.material_files(path)
        bark = next(f for f in files if "Bark" in os.path.basename(f))
        foliage = next(f for f in files if "Foliage" in os.path.basename(f))

        mapping = self.tool.parse_material_specs(["0=%s" % bark, "1=%s" % foliage])
        self.assertEqual(sorted(mapping), [0, 1])
        controller = self._controller(path)
        report = self.tool.bind_materials(controller, path, mapping)
        by_index = {int(row["index"]): row for row in report["bound"]}
        self.assertEqual(os.path.basename(by_index[0]["source"]), os.path.basename(bark))
        self.assertEqual(os.path.basename(by_index[1]["source"]), os.path.basename(foliage))
        items = {int(row["index"]): row for row in controller.material_list()["items"]}
        self.assertIn("Bark", items[0]["base_color_map"],
                      "the explicit index was not what reached the table")

    def test_maps_resolved_is_counted_not_assumed(self) -> None:
        """A ``.T3D`` that names textures the folder does not hold must report fewer, not 2."""
        path = self._shipped_asset()
        if path is None:
            raise unittest.SkipTest("no shipped tier D with a Material/ folder checked out")
        controller = self._controller(path)
        report = self.tool.bind_materials(controller, path)
        for row in report["bound"]:
            self.assertEqual(row["maps_resolved"], 2,
                             "row %d resolved %d of its maps: %s"
                             % (row["index"], row["maps_resolved"], row["maps"]))
            for one in row["maps"].values():
                self.assertTrue(os.path.isfile(one), "%s does not exist" % one)

    def test_ambiguous_or_unroled_names_are_left_unbound(self) -> None:
        """A name claiming both surfaces claims nothing; the tool refuses instead of guessing."""
        self.assertEqual(self.tool.role_of("MI_Plant_Foliage"), "foliage")
        self.assertEqual(self.tool.role_of("Tileable_Material"), "bark")
        self.assertIsNone(self.tool.role_of("MI_Yoshino_Cherry_01"))
        self.assertIsNone(self.tool.role_of("Bark_Leaves_Atlas"),
                          "a name that claims bark and leaf must not be guessed")

    def test_parse_material_specs_accepts_repeatable_and_comma_forms(self) -> None:
        tool = self.tool
        one = tool.parse_material_specs(["0=a/atlas.T3D", "1=a/skin.T3D"])
        two = tool.parse_material_specs(["0=a/atlas.T3D,1=a/skin.T3D"])
        self.assertEqual(one, two)
        self.assertEqual(sorted(one), [0, 1])
        for bad in ("atlas.T3D", "x=a.T3D", "-1=a.T3D", "0=", "0"):
            with self.assertRaises(tool.ProbeError, msg=repr(bad)):
                tool.parse_material_specs([bad])
        with self.assertRaises(tool.ProbeError):
            tool.parse_material_specs(["0=a.T3D,0=b.T3D"])

    def test_run_is_refused_when_nothing_is_bound(self) -> None:
        """The untextured guard: a bake with no ``Material/`` beside it exits 5, not 0.

        The whole tier D argument is argued over pictures, and a texture-less PNG is not the
        picture. Refusing is the point, so this asserts the exit code and that the tool named
        the rows it left bare. It runs before any device is created.
        """
        import shutil
        import tempfile

        source = None
        try:
            if harness.has_asset("D"):
                source = harness.asset_file("D")
        except Exception:
            source = None
        if source is None:
            raise unittest.SkipTest("no shipped tier D to hold out of reach of its materials")

        staging = tempfile.mkdtemp(prefix="atree_gpu_frame_time_untextured_")
        bare = os.path.join(staging, os.path.basename(source))
        shutil.copyfile(source, bare)
        self.assertFalse(self.tool.material_files(bare),
                         "the copy accidentally kept a Material/ folder")
        out = os.path.join(staging, "record.json")

        import io
        import contextlib

        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
            code = self.tool.main(["--asset", bare, "--arm", "mesh", "--sizes", "320x180",
                                   "--samples", "1", "--warmup", "0", "--no-control",
                                   "--json", out])
        text = buffer.getvalue()
        self.assertEqual(code, self.tool.EXIT_NO_MATERIALS,
                         "an untextured run was allowed through:\n%s" % text)
        self.assertIn("NOT BOUND", text)
        self.assertIn("--allow-untextured", text)
        self.assertFalse(os.path.exists(out), "a refused run must not write a record")

    def test_allow_untextured_escapes_the_guard(self) -> None:
        """The escape hatch escapes; it does not also claim to be textured."""
        import shutil
        import tempfile

        source = None
        try:
            if harness.has_asset("D"):
                source = harness.asset_file("D")
        except Exception:
            source = None
        if source is None:
            raise unittest.SkipTest("no shipped tier D to measure untextured")

        staging = tempfile.mkdtemp(prefix="atree_gpu_frame_time_hatch_")
        bare = os.path.join(staging, os.path.basename(source))
        shutil.copyfile(source, bare)

        import io
        import contextlib

        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
            code = self.tool.main(["--asset", bare, "--arm", "mesh", "--sizes", "320x180",
                                   "--samples", "1", "--warmup", "0", "--no-control",
                                   "--allow-untextured",
                                   "--json", os.path.join(staging, "record.json")])
        text = buffer.getvalue()
        self.assertNotEqual(code, self.tool.EXIT_NO_MATERIALS,
                            "--allow-untextured still hit the guard:\n%s" % text)
        self.assertIn("NOT BOUND", text, "the escape hatch must still name the bare rows")
        self.assertIn("acceptance picture", text.lower(),
                      "the escape hatch must still disclaim the picture")


class ChannelReadbackTest(unittest.TestCase):
    """Binding textures is not enough; the frame has to be drawn where colour is visible.

    ``atreeviewer/render/channels.DEFAULT_CHANNEL`` is ``vertex_normal`` -- normals packed into
    RGB. A tier D frame rendered that way shows no material colour at all, so the tool's
    ``acceptance_picture`` flag has to depend on the channel as well as on the binding, and it
    has to depend on what the renderer REPORTS, not on what the request replied with.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def test_channel_state_prefers_the_renderer_and_names_the_fallback(self) -> None:
        class Owner:
            def __init__(self, name):
                self._name = name

            def channel(self):
                return self._name

        state = self.tool.channel_state(Owner("base_color"), Owner("vertex_normal"))
        self.assertEqual(state["controller"], "base_color")
        self.assertEqual(state["renderer"], "vertex_normal")
        self.assertEqual(state["drawn_as"], "vertex_normal",
                         "the renderer decides what was drawn, not the session state")

    def test_channel_state_reports_a_missing_or_raising_accessor(self) -> None:
        class Boom:
            @property
            def channel(self):
                raise RuntimeError("no channel here")

        state = self.tool.channel_state(None, Boom())
        self.assertIsNone(state["controller"], "an owner with no channel accessor reads None")
        self.assertTrue(str(state["renderer"]).startswith("unreadable"),
                        "a raising accessor must be reported, not raised through the probe")

    def test_a_non_colour_channel_is_not_an_acceptance_picture(self) -> None:
        """The guard end to end: materials bound, wrong channel, picture claim withdrawn.

        This needs a device, so it is a full tier case. It asserts the record itself, not a
        reconstruction of the condition: two rows textured, and still no acceptance picture.
        """
        if not FULL:
            raise unittest.SkipTest("needs a device to draw a frame under a named channel")
        path = None
        try:
            if harness.has_asset("D"):
                path = harness.asset_file("D")
        except Exception:
            path = None
        if path is None or not self.tool.material_files(path):
            raise unittest.SkipTest("no shipped tier D with a Material/ folder checked out")

        import io
        import contextlib
        import tempfile

        staging = tempfile.mkdtemp(prefix="atree_gpu_frame_time_channel_")
        out = os.path.join(staging, "record.json")
        buffer = io.StringIO()
        try:
            with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
                code = self.tool.main(["--asset", path, "--arm", "mesh", "--sizes", "320x180",
                                       "--samples", "2", "--warmup", "1", "--no-control",
                                       "--channel", "vertex_normal", "--json", out])
        except Exception as exc:
            _skip_if_no_vram(exc)
            raise
        text = buffer.getvalue()
        if code == self.tool.EXIT_NO_ROOM:
            raise unittest.SkipTest("the GPU would not take the frame's buffers")
        self.assertIn("NOT AN ACCEPTANCE PICTURE", text,
                      "a normals frame was allowed to claim the picture:\n%s" % text)
        if not os.path.exists(out):
            raise unittest.SkipTest("no record written: %s" % " ".join(text.split())[:160])
        with open(out, encoding="utf-8") as handle:
            record = json.load(handle)
        self.assertEqual(record["materials_bound"], 2,
                         "the guard fired for the wrong reason -- nothing was textured")
        self.assertFalse(record["acceptance_picture"],
                         "vertex_normal was recorded as an acceptance picture")
        self.assertEqual(record["machine"]["channel_effective"], "vertex_normal")


class TextureReportingTest(unittest.TestCase):
    """The material state must be visible in the table and the record, not just the notes."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def _record(self, bound, rows, textures):
        return {"arm": "mesh", "arp": "off", "node_set": "leaves", "items": 146, "rows": 3,
                "triangles": 10, "voxels": 0, "materials_bound": bound,
                "timings": [{"width": 640, "height": 360, "gpu_ms_median": 1.0,
                             "gpu_ms_min": 0.9, "gpu_ms_max": 1.1, "gpu_ms_p95": 1.05,
                             "cpu_render_ms_median": 3.0, "pass_ms_median": {},
                             "wall_ms_per_frame": 2.0, "materials_bound": bound,
                             "material_rows": rows, "gpu_textures": textures}]}

    def test_tex_column_distinguishes_bound_from_bare(self) -> None:
        tool = self.tool
        textured = tool.format_table([self._record(2, 2, 4)], 5.0)
        bare = tool.format_table([self._record(0, 2, 0)], 5.0)
        self.assertIn("2/2+4", textured)
        self.assertIn("0/2+0", bare)
        self.assertNotIn("2/2+4", bare)
        self.assertEqual(textured.count("2/2+4"), bare.count("0/2+0"))

    def test_unrecorded_material_state_says_so(self) -> None:
        """A timing from before this field existed must read 'unrecorded', never '2/2'."""
        self.assertEqual(self.tool._tex_cell({}), "unrecorded")

    def test_material_lines_name_the_row_the_file_and_the_maps(self) -> None:
        report = {
            "how": "explicit --materials", "rows_total": 2, "materials_bound": 1,
            "bound": [{"index": 0, "row_name": "TwoSided_Material",
                       "source": "M/MI_Yoshino_Cherry_01_Foliage.T3D",
                       "t3d_name": "MI_Yoshino_Cherry_01_Foliage", "model": "megaplant_leaves",
                       "maps": {"base_color": "M/T_Foliage_CA.TGA", "normal": ""},
                       "maps_resolved": 1, "ignored": ["Season Color 1"],
                       "double_sided": True}],
            "unbound_rows": [{"index": 1, "name": "Tileable_Material", "role": "bark"}],
            "errors": [], "notes": ["row 0 <- Foliage"], "acceptance_picture": True,
        }
        text = self.tool.material_lines(report)
        self.assertIn("row 0 (TwoSided_Material) <- MI_Yoshino_Cherry_01_Foliage.T3D", text)
        self.assertIn("maps resolved 1", text)
        self.assertIn("normal=none", text)
        self.assertIn("row 1 (Tileable_Material) NOT BOUND", text)
        self.assertIn("Season Color 1", text)


class ToolContractTest(unittest.TestCase):
    """The parts of the tool a caller reads, which must not drift silently."""

    def test_ceiling_is_enforced_by_the_exit_code_not_a_test(self) -> None:
        """A run over the ceiling returns the over-ceiling status."""
        tool = _load_tool()
        record = {"arm": "mesh", "node_set": "leaves", "items": 146, "rows": 3,
                  "triangles": 10, "voxels": 0,
                  "timings": [{"width": 640, "height": 360, "gpu_ms_median": 9.0,
                               "gpu_ms_min": 8.0, "gpu_ms_max": 10.0, "gpu_ms_p95": 9.5,
                               "cpu_render_ms_median": 3.0, "pass_ms_median": {}}]}
        table = tool.format_table([record], 5.0)
        self.assertIn("NO", table)
        self.assertIn("gpu ms", table)
        self.assertNotIn("yes", table)

    def test_arm_rows_names_lod0_as_the_stored_first_voxel_row(self) -> None:
        """``voxel0`` is the stored order's first voxel row, not a minimum error guess."""
        if not FULL or not harness.has_asset("A"):
            raise unittest.SkipTest("needs the shipped tier A to state a stored ladder")
        tool = _load_tool()
        from atreeviewer.cli import controller as controller_module

        controller = controller_module.HeadlessController()
        controller.load(harness.asset_file("A"))
        leaves = tool.leaf_nodes(controller)
        chosen, skipped = tool.arm_rows(controller, leaves, "voxel0")
        self.assertFalse(skipped, "every leaf of a shipped bake has a voxel ladder")
        for node, rep in list(chosen.items())[:12]:
            rows = [r for r in controller.representations(int(node)) if r.get("is_voxel")]
            self.assertEqual(int(rows[0]["representation_index"]), int(rep),
                             "node %d's LOD0 must be the first voxel row stored" % node)


# -----------------------------------------------------------------------------
# the swept levers: an option list that cannot lie about what it asked for
# -----------------------------------------------------------------------------


class VoxelSwitchGrammarTest(unittest.TestCase):
    """The two new axes refuse a misspelling instead of measuring the default twice.

    ``voxel_granularity`` takes ``voxel_brick``. A caller who types ``brick`` is refused by the
    CLI, which records nothing and leaves ``voxel`` in place -- and a sweep that then reports four
    "granularity" cells has measured one picture four times at four different clock states. That
    produced a fake 2x lever in this project once already (3.306 against 3.138, 5.332 against
    2.832), so the option parser has to stop the run and name the accepted spellings.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def test_accepted_tokens_parse_in_order(self) -> None:
        tool = self.tool
        self.assertEqual(tool.parse_token_list("voxel,voxel_brick", tool.GRANULARITY_TOKENS,
                                              "voxel granularity"),
                         ["voxel", "voxel_brick"])
        self.assertEqual(tool.parse_token_list(" COMPUTE , hardware ", tool.BACKEND_TOKENS,
                                              "voxel backend"),
                         ["compute", "hardware"])
        self.assertEqual(tool.parse_token_list("voxel,voxel", tool.GRANULARITY_TOKENS,
                                              "voxel granularity"),
                         ["voxel"], "a repeated token must not double the cell count")

    def test_brick_is_refused_and_names_the_real_token(self) -> None:
        tool = self.tool
        with self.assertRaises(tool.UsageError) as caught:
            tool.parse_token_list("voxel,brick", tool.GRANULARITY_TOKENS, "voxel granularity",
                                  tool.GRANULARITY_FOOTGUNS)
        message = str(caught.exception)
        self.assertIn("voxel_brick", message, "the refusal must print the spelling that works")
        self.assertIn("'brick'", message, "the refusal must name what was rejected")
        self.assertEqual(len(message.splitlines()), 1, "a usage refusal is one line")
        self.assertTrue(message.isascii(), "a usage refusal is ASCII")

    def test_unknown_token_refuses_even_when_a_good_one_is_present(self) -> None:
        """A half valid list is a typo, and a typo must not quietly run the good half."""
        tool = self.tool
        for spec, name, accepted in (("hardware,naive", "voxel backend", tool.BACKEND_TOKENS),
                                     ("voxel_brick,bricks", "voxel granularity",
                                      tool.GRANULARITY_TOKENS)):
            with self.subTest(spec=spec):
                with self.assertRaises(tool.UsageError) as caught:
                    tool.parse_token_list(spec, accepted, name)
                self.assertIn(name, str(caught.exception))

    def test_empty_list_refuses_instead_of_running_no_cells(self) -> None:
        tool = self.tool
        for spec in ("", " , ", ",,"):
            with self.subTest(spec=spec):
                with self.assertRaises(tool.UsageError):
                    tool.parse_token_list(spec, tool.GRANULARITY_TOKENS, "voxel granularity")

    def test_main_returns_usage_before_touching_the_device(self) -> None:
        """Exit 1 with the named spellings, and no device, asset or frame involved."""
        tool = self.tool
        cases = ([["--granularity", "brick"], "voxel_brick"],
                 [["--backend", "boxes"], "hardware"],
                 [["--granularity", ""], "expected one or more of"])
        for argv, hint in cases:
            with self.subTest(argv=argv):
                code, text = _quiet_main(tool, argv)
                self.assertEqual(code, tool.EXIT_USAGE)
                self.assertIn(hint, text, "the refusal must print the spelling that works")
                self.assertEqual(len(text.strip().splitlines()), 1,
                                 "a usage refusal is one line: %r" % text)
                self.assertTrue(text.strip().isascii(), "and it is ASCII")

    def test_offered_names_follow_the_render_layer(self) -> None:
        """The tool validates against the owner of the names, not a copy it could outlive."""
        tool = self.tool
        self.assertEqual(tool.offered_names("voxel_granularities", ("nope",)),
                         list(tool.GRANULARITY_TOKENS))
        self.assertEqual(tool.offered_names("voxel_backends", ("nope",)),
                         list(tool.BACKEND_TOKENS))
        self.assertEqual(tool.offered_names("not_a_getter", ("fallback",)), ["fallback"])

    def test_a_module_level_sequence_is_read_too(self) -> None:
        """``ALL_CHANNELS`` is a list in ``channels.py``, not a getter, and it is the authority."""
        from atreeviewer.render import channels as channels_module

        self.assertEqual(self.tool.offered_names("ALL_CHANNELS", ("nope",)),
                         [str(name) for name in channels_module.ALL_CHANNELS])

    def test_the_channel_list_comes_from_the_channel_owner(self) -> None:
        tool = self.tool
        names = tool.offered_channels()
        self.assertIn("vertex_normal", names, "the session's own default must be askable")
        self.assertIn("base_color", names, "the albedo view is the only material a PNG can show")

    def test_a_retired_channel_name_is_refused_with_the_name_that_works(self) -> None:
        """``shade`` was deleted from the channel table; a sweep must not run on a ghost."""
        tool = self.tool
        self.assertNotIn("shade", tool.offered_channels())
        with self.assertRaises(tool.UsageError) as caught:
            tool.parse_token_list("shade", tool.offered_channels(), "visualization channel",
                                  tool.CHANNEL_FOOTGUNS)
        message = str(caught.exception)
        self.assertIn("base_color", message)
        self.assertEqual(len(message.splitlines()), 1)
        code, text = _quiet_main(tool, ["--channel", "shade"])
        self.assertEqual(code, tool.EXIT_USAGE)
        self.assertIn("base_color", text)

    def test_the_channel_group_names_what_a_png_can_show(self) -> None:
        """An attribute channel has no material in it, and that is a fact the tool must know."""
        tool = self.tool
        self.assertEqual(tool.channel_group("vertex_normal"), "attribute")
        self.assertEqual(tool.channel_group("base_color"), "material")
        self.assertEqual(tool.channel_group("no_such_channel"), "unknown")
        self.assertEqual(tool.channel_group(None), "unknown")


class SweepShapeTest(unittest.TestCase):
    """A row per picture, not a row per label a caller happened to type.

    The mesh arm cannot move a voxel switch, so crossing it anyway would print identical rows as
    if they were four measurements -- the same shape as the refused-token sweep, arriving from the
    other side. The voxel arm gets the real cross product and every cell has to bring back the
    token it asked for.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def test_the_mesh_arm_is_not_crossed_with_the_voxel_switches(self) -> None:
        tool = self.tool
        self.assertEqual(tool.sweep_axes("mesh", list(tool.BACKEND_TOKENS),
                                         list(tool.GRANULARITY_TOKENS)), [(None, None)])

    def test_the_voxel_arm_gets_the_full_cross_product(self) -> None:
        tool = self.tool
        cells = tool.sweep_axes("voxel0", list(tool.BACKEND_TOKENS),
                               list(tool.GRANULARITY_TOKENS))
        self.assertEqual(cells, [("hardware", "voxel"), ("hardware", "voxel_brick"),
                                ("compute", "voxel"), ("compute", "voxel_brick")])

    def test_a_one_token_axis_stays_one_cell_per_arm(self) -> None:
        tool = self.tool
        self.assertEqual(tool.sweep_axes("voxel0", ["compute"], ["voxel"]), [("compute", "voxel")])
        self.assertEqual(len(tool.sweep_axes("voxel0", ["compute"],
                                             list(tool.GRANULARITY_TOKENS))), 2)

    def test_the_table_prints_the_token_asked_and_the_token_used(self) -> None:
        """Both spellings of "this lever moved" have to be visible without opening the JSON."""
        tool = self.tool
        record = {"arm": "voxel0", "arp": "off", "backend": "hardware",
                  "granularity": "voxel_brick", "node_set": "leaves", "items": 146, "rows": 2,
                  "nodes_skipped_by_arm": 0, "triangles": 0, "voxels": 2336559,
                  "settings": {"voxel_granularity": {"requested": "voxel_brick",
                                                     "accepted": True, "applied": True,
                                                     "pending": False, "error": ""}},
                  "timings": [{"width": 640, "height": 360, "gpu_ms_median": 1.0,
                               "gpu_ms_min": 0.9, "gpu_ms_max": 1.1, "gpu_ms_p95": 1.05,
                               "cpu_render_ms_median": 2.0, "pass_ms_median": {},
                               "wall_ms_per_frame": 2.0,
                               "renderer_state": {"available": True, "voxel_backend": "hardware",
                                                  "voxel_granularity": "voxel_brick"}}]}
        table = tool.format_table([record], 5.0)
        self.assertIn("hardware", table)
        self.assertIn("voxel_brick", table, "the token the cell asked for must be on the row")
        self.assertIn("hardware+voxel_brick", table,
                      "the frame-used column must echo the renderer, not the request")
        self.assertEqual(tool._setting_cell(record), "accepted")
        self.assertEqual(tool._used_cell(record["timings"][0]), "hardware+voxel_brick")

    def test_a_refused_verb_shows_in_its_own_column(self) -> None:
        tool = self.tool
        record = {"arm": "voxel0", "backend": "compute", "granularity": "voxel_brick",
                  "settings": {"voxel_granularity": {"requested": "voxel_brick",
                                                     "accepted": False, "applied": False,
                                                     "pending": False,
                                                     "error": "unknown value"}}}
        self.assertEqual(tool._setting_cell(record), "REFUSED:voxel_granularity")
        record["settings"]["voxel_granularity"].update({"accepted": True, "applied": False,
                                                        "pending": False})
        self.assertEqual(tool._setting_cell(record), "NOT REACHED:voxel_granularity")
        self.assertEqual(tool._used_cell({}), "unreported")

    def test_a_row_that_drew_no_voxels_says_so_in_the_used_column(self) -> None:
        """The mesh arm sweeps nothing, so its renderer's voxel tokens are not a confirmation.

        A mesh frame still has a renderer sitting in the default voxel state, and echoing
        "hardware+voxel" on that row is the same shape of lie as the sweep that printed the token it
        asked for: it reads as a lever that agreed with itself. The row drew no voxels at all, so the
        column has to say that instead of implying a switch was taken and honoured.
        """
        tool = self.tool
        record = {"arm": "mesh", "arp": "off", "backend": "n/a", "granularity": "n/a",
                  "node_set": "leaves", "items": 146, "rows": 3, "triangles": 8074793,
                  "voxels": 0, "nodes_skipped_by_arm": 0, "settings": {},
                  "timings": [{"width": 640, "height": 360, "gpu_ms_median": 1.8,
                               "gpu_ms_min": 1.7, "gpu_ms_max": 2.0, "gpu_ms_p95": 1.9,
                               "cpu_render_ms_median": 2.0, "pass_ms_median": {},
                               "wall_ms_per_frame": 2.2,
                               "renderer_state": {"available": True, "voxel_backend": "hardware",
                                                  "voxel_granularity": "voxel"}}]}
        table = tool.format_table([record], 5.0)
        self.assertIn("hardware+voxel (no voxels)", table,
                      "the mesh row echoed the renderer's voxel state as if it had swept it")
        self.assertEqual(tool._used_label(record, record["timings"][0]),
                         "hardware+voxel (no voxels)")
        voxel = dict(record, arm="voxel0", voxels=2336559)
        self.assertEqual(tool._used_label(voxel, voxel["timings"][0]), "hardware+voxel",
                         "a row that did draw voxels keeps the bare token as its proof")


# -----------------------------------------------------------------------------
# driving the session verbs, which is the only way a lever can be proved accepted
# -----------------------------------------------------------------------------


class _SwitchSession(object):
    """A session that answers the setting verbs the way the CLI does, with no renderer inside.

    The reply shape is the real one: ``(accepted, name, reply, seconds, error)`` with ``applied``
    and ``pending`` inside the reply, because those two flags are the difference between "the
    session stored it" and "the object that will draw this frame took it".
    """

    def __init__(self, refusals=(), applied=True, pending=False, channel_reply=None):
        self.lines = []
        self.refusals = set(refusals)
        self.applied = applied
        self.pending = pending
        self.channel_reply = channel_reply

    def run_line(self, line):
        self.lines.append(line)
        words = line.split()
        verb = words[0]
        if verb in self.refusals:
            return [(False, verb, {}, 0.0,
                     "unknown value '%s' for %s" % (words[-1], verb))]
        if verb == "arp":
            value = words[-1] == "true"
            return [(True, "arp", {"applied": self.applied, "pending": self.pending,
                                   "enabled": value, "renderer": "ViewerRenderer"}, 0.0, "")]
        if verb == "channel":
            if self.channel_reply is not None:
                return [(True, "channel", {"applied": True, "pending": False,
                                           "channel": self.channel_reply}, 0.0, "")]
            return [(True, "channel", {"applied": self.applied, "pending": self.pending,
                                       "channel": words[-1]}, 0.0, "")]
        return [(True, verb, {"applied": self.applied, "pending": self.pending,
                              verb: words[-1], "renderer": "ViewerRenderer"}, 0.0, "")]


class SessionSwitchDriveTest(unittest.TestCase):
    """Every swept setting goes through the typed grammar and records the answer verbatim."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def test_every_verb_goes_through_the_cli_grammar(self) -> None:
        session = _SwitchSession()
        lanes = self.tool.drive_session_switches(session, "compute", "voxel_brick",
                                                False, "base_color")
        self.assertEqual(session.lines, ["voxel_backend compute",
                                        "voxel_granularity voxel_brick",
                                        "arp enable false", "channel base_color"],
                         "the sweep has to drive the same lines a person would type")
        self.assertEqual(sorted(lanes), ["arp_enable", "channel", "voxel_backend",
                                        "voxel_granularity"])
        for verb in ("voxel_backend", "voxel_granularity"):
            self.assertEqual(lanes[verb]["requested"],
                             "compute" if verb == "voxel_backend" else "voxel_brick")
            self.assertTrue(lanes[verb]["accepted"], lanes)
            self.assertTrue(lanes[verb]["applied"], "a verb that never reached a renderer is a "
                                                   "cell measuring the default")
            self.assertEqual(lanes[verb]["reply_value"], lanes[verb]["requested"])

    def test_the_arp_verb_is_the_session_switch_not_a_renderer_member(self) -> None:
        """``_finish_renderer_push`` replays the session flag, so only the CLI verb is a setting.

        Writing ``renderer.set_arp_enabled`` here was main's earlier behaviour and it silently
        lost: the next push overwrote the choice with the session's value, so an "arp on" row
        timed an arp-off frame.
        """
        session = _SwitchSession()
        lanes = self.tool.drive_session_switches(session, arp_mode=True)
        self.assertIn("arp enable true", session.lines)
        self.assertEqual(lanes["arp_enable"]["requested"], "true")
        self.assertTrue(lanes["arp_enable"]["accepted"])
        self.assertEqual(lanes["arp_enable"]["reply_value"], "True")
        self.assertEqual(self.tool.drive_session_switches(session), {},
                         "an arp_mode of None means this cell asks for no ARP move")
        self.assertEqual(session.lines, ["arp enable true"], "no verb was invented for it")

    def test_a_refusal_is_recorded_with_the_sentence_that_refused_it(self) -> None:
        session = _SwitchSession(refusals=("voxel_granularity",))
        lanes = self.tool.drive_session_switches(session, "hardware", "voxel_brick")
        self.assertTrue(lanes["voxel_backend"]["accepted"])
        self.assertFalse(lanes["voxel_granularity"]["accepted"],
                         "a refused token leaves the default in place, so the cell is a lie")
        self.assertIn("unknown value 'voxel_brick'", lanes["voxel_granularity"]["error"])
        self.assertEqual(len(lanes["voxel_granularity"]["error"].splitlines()), 1)

    def test_an_unbound_renderer_reports_pending_not_applied(self) -> None:
        """``pending`` is what an unbound session says, and the renderer readback outranks it.

        A CLI reply only ever names the session. The cell's proof is what the renderer that draws
        the frame reports, so a lane that merely says "queued" while the renderer answers a
        different token is a defect, and a lane that reached nothing at all is one on its own.
        """
        tool = self.tool
        session = _SwitchSession(applied=False, pending=True)
        lanes = tool.drive_session_switches(session, "compute", "voxel")
        for lane in lanes.values():
            self.assertFalse(lane["applied"])
            self.assertTrue(lane["pending"],
                            "an unbound session says pending, never applied")
        record = {"arm": "voxel0", "arp": "off", "node_set": "leaves", "items": 146,
                  "rows": 2, "triangles": 0, "voxels": 100, "nodes_skipped_by_arm": 0,
                  "materials": {}, "settings": lanes,
                  "backend": "compute", "granularity": "voxel"}
        stale = _clean_timing(tool, "hardware", "voxel")
        defects = tool.cell_defects(record, stale)
        self.assertTrue(any("backend 'hardware'" in line for line in defects),
                        "a queued verb over a renderer on the old token is the silent default: %s"
                        % defects)
        record["settings"]["voxel_granularity"].update({"applied": False, "pending": False})
        self.assertTrue(any("never reached a renderer" in line
                            for line in tool.cell_defects(record, stale)))

    def test_a_mesh_cell_drives_no_voxel_verbs(self) -> None:
        session = _SwitchSession()
        lanes = self.tool.drive_session_switches(session, None, None, False, "base_color")
        self.assertEqual(sorted(lanes), ["arp_enable", "channel"])
        self.assertEqual(session.lines, ["arp enable false", "channel base_color"])

    def test_binding_a_renderer_needs_a_session_that_has_one(self) -> None:
        """Without the bind, ``applied`` can only ever say pending -- so say so loudly."""
        tool = self.tool

        class _NoMember(object):
            pass

        with self.assertRaises(tool.ProbeError):
            tool.bind_renderer(_NoMember(), object())

        class _HasMember(object):
            renderer = None

        holder = _HasMember()
        marker = object()
        tool.bind_renderer(holder, marker)
        self.assertIs(holder.renderer, marker)


class ExitCodeContractTest(unittest.TestCase):
    """The verdict door grew a state; the six codes it already had keep their numbers."""

    def test_the_new_code_extends_the_contract_without_renumbering(self) -> None:
        tool = _load_tool()
        self.assertEqual([tool.EXIT_OK, tool.EXIT_USAGE, tool.EXIT_INTERNAL,
                         tool.EXIT_OVER_CEILING, tool.EXIT_NO_ROOM, tool.EXIT_NO_MATERIALS,
                         tool.EXIT_INVALID_CELLS], [0, 1, 2, 3, 4, 5, 6])
        codes = [tool.EXIT_OK, tool.EXIT_USAGE, tool.EXIT_INTERNAL, tool.EXIT_OVER_CEILING,
                 tool.EXIT_NO_ROOM, tool.EXIT_NO_MATERIALS, tool.EXIT_INVALID_CELLS]
        self.assertEqual(len(set(codes)), len(codes),
                         "a caller reads these numbers, so two states may not share one")

    def test_the_swept_tokens_are_the_grammar_the_product_ships(self) -> None:
        """These two tuples are a claim about the CLI, and a stale copy must be caught here."""
        tool = _load_tool()
        self.assertEqual(tool.BACKEND_TOKENS,
                         tuple(tool.offered_names("voxel_backends", tool.BACKEND_TOKENS)))
        self.assertEqual(tool.GRANULARITY_TOKENS,
                         tuple(tool.offered_names("voxel_granularities",
                                                  tool.GRANULARITY_TOKENS)))
        self.assertNotIn("brick", tool.GRANULARITY_TOKENS)


def _lane(value, accepted=True, applied=True, pending=False):
    """One setting lane in the shape :func:`drive_session_switches` writes."""
    return {"requested": value, "accepted": accepted, "applied": applied, "pending": pending,
            "error": "" if accepted else "the grammar refused that token"}


def _clean_timing(tool, backend, granularity):
    """A timing whose every evidence lane agrees with the cell that asks for it."""
    return {"width": 1280, "height": 720, "gpu_ms_median": 1.5, "gpu_ms_min": 1.4,
            "gpu_ms_max": 1.6, "gpu_ms_p95": 1.55, "cpu_render_ms_median": 2.0,
            "wall_ms_per_frame": 2.0, "pass_ms_median": {},
            "renderer_state": {"available": True, "voxel_backend": backend,
                               "voxel_granularity": granularity},
            "renderer_declines": {"voxel_fallbacks": 0},
            "channel_drawn": {"drawn_as": "base_color"},
            "picture": {"coverage": 0.2, "covered_pixels": 184320,
                        "distinct_rgb_levels": 900, "black_fraction": 0.0,
                        "all_one_colour": False, "png": "frame.png"}}


class RowValidityTest(unittest.TestCase):
    """A cell that drew nothing, or whose setting was refused, cannot satisfy the ceiling.

    Both false passes this project already produced came out of the same hole: the number was
    real and the frame was not the scene. One sweep forgot ``draw_nodes`` and reported a
    beautiful, consistent 0.2 ms for a draw set that held nothing; another asked for "brick",
    was refused, and read four copies of the ``voxel`` picture as a 2x lever. These tests hold
    the rules that close those two holes on hand built records, so they run with no GPU at all.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def _cell(self, record_over=None, timing_over=None):
        """A clean ``hardware + voxel_brick`` cell, with the caller's overrides applied."""
        record = {"arm": "voxel0", "arp": "off", "backend": "hardware",
                  "granularity": "voxel_brick", "node_set": "leaves", "nodes_named": 146,
                  "nodes_arm_can_draw": 146, "nodes_skipped_by_arm": 0, "items": 146, "rows": 3,
                  "triangles": 0, "voxels": 2336559, "materials": {},
                  "settings": {"voxel_backend": _lane("hardware"),
                               "voxel_granularity": _lane("voxel_brick"),
                               "channel": _lane("base_color")}}
        timing = _clean_timing(self.tool, "hardware", "voxel_brick")
        record.update(record_over or {})
        timing.update(timing_over or {})
        return record, timing

    def test_a_clean_cell_certifies_the_ceiling(self) -> None:
        record, timing = self._cell()
        self.assertEqual(self.tool.cell_defects(record, timing), [])
        self.assertTrue(self.tool.cell_certified(record, timing, 5.0))

    def test_a_slow_clean_cell_is_a_breach_not_a_defect(self) -> None:
        """The two states must stay separate: one is a measured failure, the other no answer."""
        record, timing = self._cell(None, {"gpu_ms_median": 6.8})
        self.assertEqual(self.tool.cell_defects(record, timing), [])
        self.assertFalse(self.tool.cell_certified(record, timing, 5.0))
        table = self.tool.format_table([dict(record, timings=[timing])], 5.0)
        self.assertIn("NO", table)
        self.assertNotIn("invalid", table.split("arm ")[-1])

    def test_an_empty_draw_cannot_certify_however_fast_the_frame_is(self) -> None:
        """The 0.2 ms sweep: fast because nothing was drawn, so the speed means nothing."""
        for over in ({"items": 0}, {"nodes_skipped_by_arm": 150}):
            with self.subTest(over=sorted(over)):
                record, timing = self._cell(over)
                defects = self.tool.cell_defects(record, timing)
                self.assertTrue(defects, "an empty or partial draw set must report a defect")
                self.assertFalse(self.tool.cell_certified(record, timing, 5.0))
                table = self.tool.format_table([dict(record, timings=[timing])], 5.0)
                self.assertNotIn("yes", table,
                                 "the verdict column must not read as a pass: %s" % table)

    def test_a_frame_that_holds_no_geometry_is_a_defect(self) -> None:
        """Coverage is graded against the background model, so an empty frame says so."""
        for picture in ({"coverage": 0.0}, {"coverage": 0.5, "all_one_colour": True},
                        {"error": "readback failed"}):
            with self.subTest(picture=sorted(picture)):
                record, timing = self._cell(None, {"picture": picture})
                self.assertTrue(self.tool.cell_defects(record, timing))
                self.assertFalse(self.tool.cell_certified(record, timing, 5.0))

    def test_a_refused_setting_is_a_defect_and_is_named(self) -> None:
        record, timing = self._cell({"settings": {
            "voxel_backend": _lane("hardware"),
            "voxel_granularity": _lane("voxel_brick", accepted=False, applied=False)}})
        defects = self.tool.cell_defects(record, timing)
        self.assertTrue(any("voxel_granularity was refused" in line for line in defects),
                        "the refusal has to name the verb: %s" % defects)
        self.assertFalse(self.tool.cell_certified(record, timing, 5.0))
        table = self.tool.format_table([dict(record, timings=[timing])], 5.0)
        self.assertIn("REFUSED:voxel_granularity", table)

    def test_the_frame_used_must_be_the_one_the_cell_asked_for(self) -> None:
        """``renderer.stats()`` outranks the CLI reply, which only ever names the session."""
        record, timing = self._cell(None, {"renderer_state": {
            "available": True, "voxel_backend": "hardware", "voxel_granularity": "voxel"}})
        defects = self.tool.cell_defects(record, timing)
        self.assertTrue(any("granularity 'voxel'" in line for line in defects), defects)
        self.assertFalse(self.tool.cell_certified(record, timing, 5.0))
        table = self.tool.format_table([dict(record, timings=[timing])], 5.0)
        self.assertIn("hardware+voxel ", table,
                      "the table prints the granularity the frame used, not the one asked for")
        self.assertNotIn("yes", table)

    def test_declined_voxel_ranges_invalidate_the_voxel_arm_only(self) -> None:
        """A compute frame that refused its ranges is cheap because it did not draw them."""
        record, timing = self._cell(None, {"renderer_declines": {"voxel_fallbacks": 9}})
        self.assertTrue(self.tool.cell_defects(record, timing))
        self.assertFalse(self.tool.cell_certified(record, timing, 5.0))
        mesh, mesh_timing = self._cell({"arm": "mesh", "backend": "n/a",
                                       "granularity": "n/a", "triangles": 400000, "voxels": 0,
                                       "settings": {"channel": _lane("base_color")}},
                                      {"renderer_declines": {"voxel_fallbacks": 9}})
        self.assertEqual(self.tool.cell_defects(mesh, mesh_timing), [],
                         "a mesh frame draws no voxels, so a voxel decline is not its defect")

    def test_a_black_readback_certifies_nothing(self) -> None:
        """An ARP-on frame of this target reads 98% black, and the sky model calls that covered.

        Measured, not theorised: the ARP-on mesh frame came back with ``coverage`` 1.0000 because
        every pixel, including the missing gradient sky, differs from the background model. Only
        opening the PNG showed a near black image with a faint tree in it, so the darkness has to
        be its own rule or the lit pipeline's cells pass on a number that means the opposite.
        """
        tool = self.tool
        self.assertGreaterEqual(tool.MAX_BLACK_FRACTION, 0.9)
        record, timing = self._cell(None, {"picture": {"coverage": 1.0, "black_fraction": 0.98,
                                                      "distinct_rgb_levels": 4000,
                                                      "all_one_colour": False,
                                                      "png": "frame.png"}})
        defects = tool.cell_defects(record, timing)
        self.assertTrue(any("black" in line for line in defects), defects)
        self.assertTrue(any("cannot photograph" in line for line in defects),
                        "the cell has to report an instrument limit, not a scene fact: %s"
                        % defects)
        self.assertFalse(tool.cell_certified(record, timing, 5.0))
        table = tool.format_table([dict(record, timings=[timing])], 5.0)
        self.assertNotIn("yes", table)
        self.assertEqual(tool._black_cell(timing), "98.0%")
        self.assertEqual(tool._black_cell({}), "?")

    def test_a_channel_the_session_did_not_take_is_a_defect(self) -> None:
        """A cell that asked for the albedo view and was drawn in normals is not its own picture."""
        record, timing = self._cell(None, {"channel_drawn": {"drawn_as": "vertex_normal"}})
        defects = self.tool.cell_defects(record, timing)
        self.assertTrue(any("channel 'vertex_normal'" in line for line in defects), defects)
        self.assertFalse(self.tool.cell_certified(record, timing, 5.0))

    def test_an_unreadable_channel_disqualifies_nothing(self) -> None:
        """Only a module that answers with a name can contradict the cell that asked."""
        record, timing = self._cell(None, {"channel_drawn": None})
        self.assertEqual(self.tool.cell_defects(record, timing), [])
        record, timing = self._cell(None, {"channel_drawn": {"drawn_as": None}})
        self.assertEqual(self.tool.cell_defects(record, timing), [])

    def test_a_refused_material_row_is_a_defect(self) -> None:
        record, timing = self._cell({"materials": {"0": {"accepted": False,
                                                        "error": "no such material file"}}})
        self.assertTrue(any("material row 0" in line
                            for line in self.tool.cell_defects(record, timing)))
        self.assertFalse(self.tool.cell_certified(record, timing, 5.0))

    def test_a_cell_that_was_never_read_back_is_not_a_measurement(self) -> None:
        """A renderer that will not report its switches means the sweep proved nothing."""
        record, timing = self._cell(None, {"renderer_state": {"available": False,
                                                             "error": "stats() raised"}})
        defects = self.tool.cell_defects(record, timing)
        self.assertTrue(any("cannot report" in line for line in defects), defects)
        self.assertFalse(self.tool.cell_certified(record, timing, 5.0))

    def test_the_defect_list_is_printed_in_words(self) -> None:
        """A blank a reader skims past is not a verdict; the reason has to be a sentence."""
        tool = self.tool
        record, timing = self._cell({"items": 0})
        text = tool.defect_lines([dict(record, timings=[timing])])
        self.assertIn("draw set held no node", text)
        clean, clean_timing = self._cell()
        quiet = tool.defect_lines([dict(clean, timings=[clean_timing])])
        self.assertIn("no defect", quiet)
        self.assertIn("cell validity", quiet)


class RendererReadbackTest(unittest.TestCase):
    """The readback lane, which is the only proof a lever moved inside the renderer."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def test_state_reports_names_declines_and_arp(self) -> None:
        class _Renderer(object):
            def stats(self):
                return {"voxel_backend": "compute", "voxel_granularity": "voxel_brick",
                        "voxel_fallbacks": 3, "voxel_refused_ranges": 1,
                        "voxel_witness_ranges": 2, "msaa_samples": 4, "channel": "base_color",
                        "arp": {"enabled": True, "active": True, "reason": ""},
                        "notes": ["a note"], "voxel_compute": {"ranges": 146}}

        state = self.tool.renderer_voxel_state(_Renderer())
        self.assertTrue(state["available"])
        self.assertEqual(state["voxel_backend"], "compute")
        self.assertEqual(state["voxel_granularity"], "voxel_brick")
        self.assertEqual(state["voxel_fallbacks"], 3)
        self.assertEqual(state["raster_ranges"], 146)
        self.assertEqual(state["channel"], "base_color")
        self.assertTrue(state["arp_enabled"])

    def test_a_getter_answers_when_stats_has_no_lane(self) -> None:
        class _Lean(object):
            def stats(self):
                return {}

            def voxel_granularity(self):
                return "voxel_brick"

        state = self.tool.renderer_voxel_state(_Lean())
        self.assertTrue(state["available"])
        self.assertEqual(state["voxel_granularity"], "voxel_brick")
        self.assertIsNone(state["voxel_backend"])

    def test_declines_are_counted_over_one_cell_not_over_the_renderer_life(self) -> None:
        """One renderer serves every cell, so an absolute counter would blame the wrong row."""
        tool = self.tool
        delta = tool._decline_delta({"voxel_fallbacks": 5, "voxel_refused_ranges": 2,
                                    "voxel_witness_ranges": 1},
                                    {"voxel_fallbacks": 8, "voxel_refused_ranges": 2,
                                     "voxel_witness_ranges": 4})
        self.assertEqual(delta, {"voxel_fallbacks": 3, "voxel_refused_ranges": 0,
                                "voxel_witness_ranges": 3})
        self.assertEqual(tool._decline_delta({"voxel_fallbacks": 9}, {})["voxel_fallbacks"], 0,
                         "a reading that went down is a reset, not a negative decline")

    def test_a_renderer_that_cannot_answer_is_reported_as_unavailable(self) -> None:
        class _Blind(object):
            def stats(self):
                raise RuntimeError("no stats here")

        self.assertFalse(self.tool.renderer_voxel_state(_Blind())["available"])

    def test_an_attribute_channel_says_the_picture_cannot_show_a_material(self) -> None:
        """The session opens on ``vertex_normal``, so a look judgement needs ARP, not a PNG.

        A reader who is promised "one graded picture per cell" and then sees a cyan-green tree
        concludes the asset is broken. The channel lane has to turn that into a stated fact.
        """
        tool = self.tool

        def records_for(drawn):
            return [{"arm": "voxel0", "arp": "off", "backend": "hardware",
                     "granularity": "voxel", "node_set": "leaves",
                     "timings": [{"channel_drawn": {"drawn_as": drawn}}]}]

        text = tool.channel_lines(records_for("vertex_normal"))
        self.assertIn("vertex_normal", text)
        self.assertIn("geometry", text, "the notice has to say what the picture can settle")
        self.assertNotIn("yes", text)
        lit = tool.channel_lines(records_for("base_color"))
        self.assertIn("base_color", lit)
        self.assertNotIn("settle geometry questions only", lit)
        blind = tool.channel_lines(records_for(None))
        self.assertIn("unreported", blind)


class RunVerdictTest(unittest.TestCase):
    """The door has three states: a measured breach, a cell that cannot certify, or a pass.

    ``main`` used to derive its exit code from the millisecond column alone, which is how a
    texture-less or empty frame could leave the run with 0. Every case here builds cells by hand and
    reads the code back, so the exit status, the table's verdict column and the defect list cannot
    drift apart without a test noticing.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def _verdict(self, tool, cells, ceiling=5.0):
        """The run code for hand built cells, computed exactly as ``main`` computes it."""
        return tool.run_verdict([(rec, tim, tool.cell_defects(rec, tim))
                                 for rec, tim in cells], ceiling)

    def _voxel_cell(self, tool, median=1.5, items=146):
        record = {"arm": "voxel0", "arp": "off", "backend": "hardware",
                  "granularity": "voxel_brick", "node_set": "leaves", "items": items,
                  "rows": 3, "triangles": 0, "voxels": 2336559, "nodes_named": 146,
                  "nodes_skipped_by_arm": 0, "materials": {},
                  "settings": {"voxel_backend": _lane("hardware"),
                               "voxel_granularity": _lane("voxel_brick"),
                               "channel": _lane("base_color")}}
        timing = _clean_timing(tool, "hardware", "voxel_brick")
        timing["gpu_ms_median"] = median
        return record, timing

    def test_a_certified_fast_cell_is_the_only_way_to_leave_zero(self) -> None:
        tool = _load_tool()
        code, breach, invalid = self._verdict(tool, [self._voxel_cell(tool)])
        self.assertEqual((code, breach, invalid), (tool.EXIT_OK, [], []))

    def test_a_certified_slow_cell_returns_the_ceiling_code(self) -> None:
        tool = _load_tool()
        code, breach, invalid = self._verdict(tool, [self._voxel_cell(tool, median=6.82)])
        self.assertEqual(code, tool.EXIT_OVER_CEILING)
        self.assertEqual(len(breach), 1)
        self.assertIn("6.820 ms", breach[0])
        self.assertIn("voxel_brick", breach[0], "the breach names the cell that broke it")
        self.assertEqual(invalid, [])

    def test_an_empty_cell_is_never_reported_as_a_ceiling_breach(self) -> None:
        """A 0.2 ms frame that drew nothing is an invalid cell, not a fast one and not a failure."""
        tool = _load_tool()
        code, breach, invalid = self._verdict(tool, [self._voxel_cell(tool, median=0.2,
                                                                     items=0)])
        self.assertEqual(code, tool.EXIT_INVALID_CELLS)
        self.assertEqual(breach, [], "an empty draw set has no milliseconds worth quoting")
        self.assertEqual(len(invalid), 1)
        self.assertIn("draw set held no node", invalid[0])

    def test_a_measured_breach_outranks_a_defective_cell(self) -> None:
        """Both states at once: the real failure is the actionable one, and the defect is printed."""
        tool = _load_tool()
        cells = [self._voxel_cell(tool, median=6.0), self._voxel_cell(tool, median=1.0,
                                                                     items=0)]
        code, breach, invalid = self._verdict(tool, cells)
        self.assertEqual(code, tool.EXIT_OVER_CEILING)
        self.assertEqual(len(breach), 1)
        self.assertEqual(len(invalid), 1)

    def test_a_run_that_measured_nothing_cannot_leave_zero(self) -> None:
        tool = _load_tool()
        code, _breach, invalid = self._verdict(tool, [])
        self.assertEqual(code, tool.EXIT_INVALID_CELLS)
        self.assertEqual(invalid, [])

    def test_a_real_run_exits_with_the_breach_it_measured(self) -> None:
        """``main`` once raised a traceback here instead of reporting its over-ceiling cells.

        A ceiling of 0.001 ms makes every certified cell a breach, which is the only way to reach
        that branch of the exit path from a test without waiting on a genuinely slow frame. The
        assertion is on the code, so a crash leaving 1 and a verdict left at 0 both fail it.
        """
        if not FULL:
            raise unittest.SkipTest("needs a device to measure a frame at all")
        path = None
        try:
            if harness.has_asset("D"):
                path = harness.asset_file("D")
        except Exception:
            path = None
        if path is None:
            raise unittest.SkipTest("no shipped tier D checked out")
        import tempfile

        staging = tempfile.mkdtemp(prefix="atree_gpu_frame_time_verdict_")
        code, text = _quiet_main(self.tool, ["--asset", path, "--arm", "mesh",
                                            "--sizes", "320x180", "--samples", "2",
                                            "--warmup", "1", "--no-control",
                                            "--ceiling", "0.001",
                                            "--json", os.path.join(staging, "record.json")])
        if code == self.tool.EXIT_NO_ROOM or "no room left" in text:
            raise unittest.SkipTest("the GPU would not take the frame's buffers")
        self.assertNotIn("Traceback", text, "the exit path itself crashed:\n%s" % text[-600:])
        self.assertEqual(code, self.tool.EXIT_OVER_CEILING,
                         "an over-ceiling cell has to leave the ceiling code:\n%s" % text[-600:])
        self.assertIn("CEILING EXCEEDED", text)
        self.assertIn("mesh arp=off", text, "the breach line names the cell that broke it")


class PicturePairTest(unittest.TestCase):
    """Which two cells get put side by side, and what the tool is allowed to conclude from it.

    The pairing has to be against the UNSET cell, not against whatever label sorted first: the
    question a sweep asks is whether a lever deleted geometry, and a comparison of two levers
    against each other cannot answer that. Stubbed here so the rule is pinned without a GPU; the
    numbers it prints are checked against the real PNGs by opening them.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def _records(self):
        out = []
        for backend in ("hardware", "compute"):
            for granularity in ("voxel", "voxel_brick"):
                out.append({"arm": "voxel0", "arp": "off", "node_set": "leaves",
                            "backend": backend, "granularity": granularity,
                            "timings": [{"width": 640, "height": 360,
                                         "picture": {"png": "%s-%s.png" % (backend, granularity),
                                                     "coverage": 0.03}}]})
        return out

    def test_every_cell_is_measured_against_the_unswitched_default(self) -> None:
        import unittest.mock

        seen = []

        def _fake(left, right, left_camera=None, right_camera=None):
            seen.append((left, right))
            return {"coverage_left": 0.031, "coverage_right": 0.029, "coverage_delta": 0.002,
                    "silhouette_mismatch": 0.003, "centre_mean_abs_diff": 4.0, "max_abs_diff": 226}

        with unittest.mock.patch.object(self.tool.harness, "compare_frames", _fake):
            text = self.tool.picture_pair_lines(self._records())
        self.assertEqual(seen, [("hardware-voxel.png", name) for name in
                               ("compute-voxel.png", "compute-voxel_brick.png",
                                "hardware-voxel_brick.png")],
                         "each lever is compared against hardware+voxel, once, and never "
                         "against another lever")
        self.assertIn("hardware+voxel vs compute+voxel", text)
        self.assertIn("silhouette mismatch 0.00300", text)
        self.assertIn("never a substitute", text)

    def test_a_lone_cell_is_not_paired_with_itself(self) -> None:
        import unittest.mock

        with unittest.mock.patch.object(self.tool.harness, "compare_frames",
                                        lambda *a, **k: {}):
            self.assertEqual(self.tool.picture_pair_lines(self._records()[:1]), "",
                             "one cell says nothing about any lever")

    def test_the_mesh_arm_is_not_paired(self) -> None:
        """A mesh frame has no voxel switches, so it has no pair to draw against."""
        import unittest.mock

        mesh = [{"arm": "mesh", "arp": "off", "node_set": "leaves", "backend": "n/a",
                 "granularity": "n/a", "timings": [{"width": 640, "height": 360,
                                                    "picture": {"png": "m.png"}}]}]
        with unittest.mock.patch.object(self.tool.harness, "compare_frames",
                                        lambda *a, **k: self.fail("mesh was paired")):
            self.assertEqual(self.tool.picture_pair_lines(mesh + self._records()[:1]), "")


# -----------------------------------------------------------------------------
# the picture grading lane, on hand built pixels (no device needed)
# -----------------------------------------------------------------------------


class PictureEvidenceTest(unittest.TestCase):
    """The darkness guard is a rule about pixels, so it is tested against pixels.

    ``MAX_BLACK_FRACTION`` exists because a readback that cleared to black scores FULLY covered
    against a sky-and-ground background model: every pixel differs from the gradient, including the
    gradient that is not there. The rule therefore has to be its own lane, and an unreadable frame
    has to report that rather than a coverage.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def test_a_black_frame_is_measured_as_black(self) -> None:
        import numpy as np

        class _Session(object):
            def camera_matrices(self, width, height):
                eye = np.eye(4)
                return eye, eye, eye

        pixels = np.zeros((8, 8, 4), dtype=np.uint8)
        pic = self.tool.picture_evidence(_Session(), None, 8, 8, pixels=pixels)
        self.assertGreaterEqual(pic["black_fraction"], self.tool.MAX_BLACK_FRACTION)
        self.assertTrue(pic["all_one_colour"])

    def test_a_frame_with_a_tree_in_it_is_not_black(self) -> None:
        import numpy as np

        class _Session(object):
            def camera_matrices(self, width, height):
                eye = np.eye(4)
                return eye, eye, eye

        pixels = np.zeros((8, 8, 4), dtype=np.uint8)
        pixels[:, :, 0] = 120
        pixels[:, :, 1] = 160
        pixels[3:5, 3:5, 2] = 220
        pic = self.tool.picture_evidence(_Session(), None, 8, 8, pixels=pixels)
        self.assertLess(pic["black_fraction"], self.tool.MAX_BLACK_FRACTION)
        self.assertFalse(pic["all_one_colour"])

    def test_a_failed_readback_is_an_error_lane_not_a_zero(self) -> None:
        """A grading that could not run must not read as "the frame was empty"."""
        class _Blind(object):
            def camera_matrices(self, width, height):
                raise RuntimeError("no camera")

        pic = self.tool.picture_evidence(_Blind(), None, 8, 8, pixels=None)
        self.assertIn("error", pic)
        self.assertNotIn("coverage", pic)
        record = {"arm": "voxel0", "arp": "off", "node_set": "leaves", "items": 146,
                  "rows": 3, "triangles": 0, "voxels": 10, "nodes_skipped_by_arm": 0,
                  "materials": {}, "settings": {}, "backend": "hardware",
                  "granularity": "voxel"}
        timing = _clean_timing(self.tool, "hardware", "voxel")
        timing["picture"] = pic
        defects = self.tool.cell_defects(record, timing)
        self.assertTrue(any("could not be graded" in line for line in defects), defects)


if __name__ == "__main__":
    unittest.main()
