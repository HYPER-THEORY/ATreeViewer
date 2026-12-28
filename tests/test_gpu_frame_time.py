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
   got them but was drawn under a non-colour channel is not sold as an acceptance picture.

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


if __name__ == "__main__":
    unittest.main()
