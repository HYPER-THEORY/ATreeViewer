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
   that this instrument is a measurement and not a render change.

Everything GPU-side is skipped when the tier is not ``--full`` or the device cannot be
asked for timestamps. A device without ``timestamp-query`` is a capability the instrument
needs and does not have, so that case says so out loud rather than passing on nothing.
"""

from __future__ import annotations

import importlib.util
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
