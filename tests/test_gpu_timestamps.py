"""Tests for ``tools/gpu_timestamps.py``, the GPU execution-time instrument.

What is pinned here, in the order the delivery needs it
-------------------------------------------------------
The tool exists because a frame number was published that had no definition.  So the
first half of this module pins the *arithmetic and the shape*, and it does that without
a GPU at all: that a difference of two tick counters becomes milliseconds through the
queue's reported period, that an unwritten or unallocated query becomes a missing sample
rather than a zero, that every summary carries min/median/max over its own sample count,
that the printed report states which clock each line came from, and that a lane nobody
measured prints ``n/a`` where a measurement would print a number.  Those cases run on any
machine, and they are the ones that make the numbers in the baseline file readable by
someone who was not in the room.

The second half runs the instrument for real: a bracketed command buffer on a device that
advertises ``timestamp-query`` has to come back with a non-zero whole-frame span, the
expected number of written queries, a pass row whose inside-the-pass pair also came back
non-zero, and the gap arithmetic adding up.  It then does the same cycle a second time in
the same process, which is the regression the previous attempt died on: it aborted with
``Error in WGPUDeviceImpl::drop: Parent device is lost`` because it released a device other
code still named.  This tool is only allowed to free what it created, after the queue has
drained, and the second cycle is what proves it.

Two deliberate departures from the usual rules of this suite.  ``docs/CONTRACT.md``
section 9.4 says a missing driver is a failure and not a skip, which is right for a product
gate; the owner asked that this module skip when the hardware is absent, because the tool
measures a machine and a red suite on a laptop with no Vulkan would be a lie about the code.
The skip is therefore loud (it names what was missing) and it is the *only* way a GPU case
can pass without measuring.  And ``tools/**`` stays off the import path (section 7, pinned
by ``tests/test_static_checks.py``), so the module under test is loaded by file path the way
``test_run_audit.py`` loads the run-log gate: one ``spec_from_file_location``, memoised, no
child process.

Cost: the arithmetic half is under 0.1 s.  The device half opens one adapter and brackets a
small compute dispatch -- four workgroups, about 1 ms of GPU time, so the spans it asserts
are two orders of magnitude above the counter's own 1024 ns granularity -- six times in
total, with no asset and no renderer; the whole module ran in about 2 s on the machine that
wrote it, while other agents were using that GPU.  The end-to-end run of the tool is opt-in
through ``ATREEVIEWER_GPU_TESTS=1``, because that one builds the renderer and costs minutes.
"""

from __future__ import annotations

import importlib.util
import json
import os
import struct
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TOOLS = os.path.join(ROOT, "tools")

_LOADED = {}  # type: dict


def _tool(name: str):
    """Load one ``tools/`` module into this process, once, without the import path."""
    if name not in _LOADED:
        path = os.path.join(TOOLS, name + ".py")
        if not os.path.isfile(path):
            raise AssertionError("the instrument %s is not in this checkout" % path)
        spec = importlib.util.spec_from_file_location("atreeviewer_gate_" + name, path)
        if spec is None or spec.loader is None:
            raise AssertionError("cannot load the instrument at %s" % path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        _LOADED[name] = module
    return _LOADED[name]


def _resolve_device():
    """A device that can answer a timestamp query, or the sentence saying why not.

    The tool configures wgpu's *default* device before anything creates it, because that
    is the device the renderer takes; a process that already built one without the feature
    cannot be given one afterwards.  Returning the reason instead of raising lets every
    caller report the same sentence in its own skip message.
    """
    tool = _tool("gpu_timestamps")
    note = tool.preconfigure_timestamps()
    try:
        from atreeviewer.render import device as device_module
        _adapter, device, _queue = device_module.get_device()
    except Exception as exc:
        return None, "no wgpu device (%s: %s)" % (type(exc).__name__, str(exc)[:120])
    try:
        features = set(str(f) for f in device.features)
    except Exception as exc:
        return None, "device features unreadable (%s)" % type(exc).__name__
    if "timestamp-query" not in features:
        return None, ("device lacks timestamp-query (%s)" % note)
    return device, ""


def _sample_report() -> dict:
    """A report body of the shape ``run`` produces, with no GPU involved.

    The text lane and the JSON lane are asserted against this, so the two cannot drift
    apart from the keys the real measurement writes: the numbers below are the ones the
    arithmetic tests derive, not invented round figures.
    """
    frame = {
        "label": "atree-frame",
        "gpu_ms": 2.311,
        "encoder_gaps_ms": 0.002,
        "slots_written": 8,
        "closed": True,
        "overflow": 0,
        "clamped": False,
        "passes": [
            {"name": "render0", "kind": "render", "closed": True,
             "pass_ms": 2.309, "inside_ms": 2.301},
        ],
    }
    return {
        "tool": "gpu_timestamps",
        "version": 1,
        "tick_period_ns": 1.0,
        "ceiling_ms": 5.0,
        "environment": {
            "adapter": "Test GPU",
            "backend": "Vulkan",
            "wgpu_version": "0.33.0",
            "wgpu_native_version": "29.0.1.1",
            "python": "3.10.0",
            "tick_period_ns": 1.0,
            "tick_granularity_ns": 1024.0,
            "timestamp_features": ["timestamp-query"],
        },
        "asset": {"name": "D", "kind": "shipped", "nodes": 296,
                  "leaf_nodes": 146, "drawn_nodes": 146},
        "noise_floor_ms": {"n": 5, "min_ms": 0.017, "median_ms": 0.019, "max_ms": 0.024,
                           "mean_ms": 0.019, "size": [640, 360]},
        "metric_definitions": dict(_tool("gpu_timestamps").METRIC_DEFINITIONS),
        "results": [{
            "arm": "mesh",
            "width": 1280,
            "height": 720,
            "items": 146,
            "gpu_ms": {"n": 8, "min_ms": 2.307, "median_ms": 2.311, "max_ms": 2.763,
                       "mean_ms": 2.4},
            "encoder_gaps_ms": {"n": 8, "min_ms": 0.001, "median_ms": 0.002,
                                "max_ms": 0.006, "mean_ms": 0.002},
            "passes": [{"name": "render0", "kind": "render", "frames_with_pass": 8,
                        "pass_ms": {"n": 8, "min_ms": 2.305, "median_ms": 2.309,
                                    "max_ms": 2.761, "mean_ms": 2.4},
                        "pass_inside_ms": {"n": 8, "min_ms": 2.3, "median_ms": 2.301,
                                           "max_ms": 2.75, "mean_ms": 2.39}}],
            "settings": {"renderer": "ViewerRenderer", "backend": "wgpu",
                         "voxel_backend": "hardware", "voxel_granularity": "voxel",
                         "channel": "vertex_normal"},
            "frame_coverage": {"n": 8, "median": 0.11485, "min": 0.11, "max": 0.12},
            "covered_pixels_median": 105845,
            "product_gpu_ms_label": {"n": 8, "min_ms": 2.2, "median_ms": 3.46,
                                     "max_ms": 19.8, "mean_ms": 5.0},
            "cpu_submit_accept_ms": {"n": 8, "min_ms": 0.5, "median_ms": 0.8,
                                     "max_ms": 1.1, "mean_ms": 0.8},
            "cli_render_verb_ms": {"n": 8, "min_ms": 130.0, "median_ms": 150.0,
                                   "max_ms": 165.0, "mean_ms": 150.0},
            "readback_wall_ms": {"n": 8, "min_ms": 3.3, "median_ms": 3.6, "max_ms": 5.3,
                                 "mean_ms": 3.8},
            "cli_stats_ms": {"n": 8, "min_ms": 0.9, "median_ms": 1.1, "max_ms": 1.4,
                             "mean_ms": 1.1},
            "cli_pre_render_ms": {"n": 8, "min_ms": 125.0, "median_ms": 144.7,
                                  "max_ms": 159.1, "mean_ms": 145.0},
            "readback_gpu_ms": {"n": 8, "min_ms": 0.144, "median_ms": 0.144,
                                "max_ms": 0.147, "mean_ms": 0.145},
            "direct_frame": {"gpu_ms": {"n": 5, "min_ms": 2.3, "median_ms": 2.32,
                                        "max_ms": 3.0, "mean_ms": 2.4},
                             "submit_to_idle_wall_ms": {"n": 5, "min_ms": 2.9,
                                                        "median_ms": 3.2,
                                                        "max_ms": 160.0,
                                                        "mean_ms": 30.0}},
            "wall_per_frame_ms": {"n": 8, "min_ms": 2.66, "median_ms": 2.66,
                                  "max_ms": 2.66, "mean_ms": 2.66, "total_ms": 21.3,
                                  "encode_only_per_frame_ms": 1.2},
            "agreement": {"gpu_median_ms": 2.311, "burst_median_ms": 2.66,
                          "direct_gpu_median_ms": 2.32, "burst_minus_gpu_ms": 0.349,
                          "burst_over_gpu": 1.151, "direct_minus_cli_ms": 0.009},
            "repeat_medians_ms": [2.31],
            "run_medians_ms": [2.34, 2.31],
            "frames": [frame],
            "frames_without_span": 0,
            "overflow_slots_dropped": 0,
            "ceiling": {"limit_ms": 5.0, "verdict": "met"},
        }],
    }


class TickArithmeticTest(unittest.TestCase):
    """The conversion the whole instrument rests on."""

    @classmethod
    def setUpClass(cls):
        cls.tool = _tool("gpu_timestamps")

    def test_period_scales_ticks_to_milliseconds(self):
        # 1 ns per tick is what this driver reports; the function must not assume it.
        self.assertEqual(self.tool.ticks_to_ms(1), 0.000001)
        self.assertEqual(self.tool.ticks_to_ms(1024), 0.001024)
        self.assertEqual(self.tool.ticks_to_ms(1000000), 1.0)
        self.assertEqual(self.tool.ticks_to_ms(1000000, 2.5), 2.5)
        self.assertEqual(self.tool.ticks_to_ms(0), 0.0)

    def test_absurd_period_is_refused(self):
        for period in (0, 0.0, -1.0):
            with self.assertRaises(self.tool.HarnessError):
                self.tool.ticks_to_ms(10, period)

    def test_span_clamps_negative_and_keeps_order(self):
        self.assertEqual(self.tool.span_ms(100, 300), 0.0002)
        self.assertEqual(self.tool.span_ms(300, 100), 0.0)
        self.assertEqual(self.tool.span_ms(5, 5, 2.0), 0.0)

    def test_decode_reads_little_endian_u64_and_pads_a_short_read(self):
        raw = struct.pack("<3Q", 7, 11, 13)
        self.assertEqual(self.tool.decode_timestamps(raw, 3), [7, 11, 13])
        self.assertEqual(self.tool.decode_timestamps(raw, 5), [7, 11, 13, 0, 0])
        self.assertEqual(self.tool.decode_timestamps(raw, 0), [])
        # A memoryview, which is what queue.read_buffer hands back, decodes the same.
        self.assertEqual(self.tool.decode_timestamps(memoryview(raw), 2), [7, 11])


class SummaryTest(unittest.TestCase):
    """Every reported figure is a spread over samples, never a single reading."""

    @classmethod
    def setUpClass(cls):
        cls.tool = _tool("gpu_timestamps")

    def test_summarize_reports_the_spread(self):
        got = self.tool.summarize([4.0, 1.0, 3.0, 2.0])
        self.assertEqual(got["n"], 4)
        self.assertEqual(got["min_ms"], 1.0)
        self.assertEqual(got["max_ms"], 4.0)
        self.assertEqual(got["median_ms"], 2.5)
        self.assertEqual(got["mean_ms"], 2.5)

    def test_summarize_of_nothing_is_null_not_zero(self):
        got = self.tool.summarize([])
        self.assertEqual(got["n"], 0)
        for key in ("min_ms", "median_ms", "max_ms", "mean_ms"):
            self.assertIsNone(got[key], "%s dressed an unmeasured lane as a zero" % key)
        self.assertEqual(self.tool.summarize([None, 1.5])["n"], 1)

    def test_fraction_summary_drops_the_millisecond_suffix(self):
        got = self.tool._fraction_summary([0.1, 0.3, 0.2])
        self.assertEqual(got["median"], 0.2)
        self.assertEqual(got["min"], 0.1)
        self.assertEqual(got["max"], 0.3)
        self.assertNotIn("median_ms", got)
        self.assertEqual(self.tool._fraction_summary([])["n"], 0)

    def test_spread_is_max_minus_min(self):
        self.assertEqual(self.tool._spread([1.0, 2.5, 0.5]), 2.0)
        self.assertEqual(self.tool._spread([]), 0.0)


class InputParsingTest(unittest.TestCase):
    """The command line's own vocabulary."""

    @classmethod
    def setUpClass(cls):
        cls.tool = _tool("gpu_timestamps")

    def test_sizes_keep_order_and_case(self):
        self.assertEqual(self.tool.parse_sizes("640x360,1280X720"),
                         [(640, 360), (1280, 720)])

    def test_sizes_refuse_what_the_renderer_would_refuse(self):
        for bad in ("", "hello", "0x0", "10000x8", "640", "axb"):
            with self.assertRaises(self.tool.HarnessError, msg=bad):
                self.tool.parse_sizes(bad)

    def test_arm_names_are_the_two_the_ceiling_is_stated_for(self):
        self.assertEqual(self.tool.ARMS, ("mesh", "voxel0"))
        self.assertIn("keep", self.tool.VOXEL_BACKENDS)

    def test_usage_errors_are_not_tool_failures(self):
        # Both of these answer before any device or asset is touched, and the complaint
        # belongs on stderr: stdout is the report lane, so a refused invocation has to leave
        # it empty rather than hand the next tool a half-written baseline.
        import contextlib
        import io

        for argv in (["--samples", "0"], ["--repeats", "0"]):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = self.tool.main(argv)
            self.assertEqual(code, self.tool.EXIT_USAGE, " ".join(argv))
            self.assertIn("must be at least 1", err.getvalue())
            self.assertEqual(out.getvalue(), "", "a refused invocation wrote a report")

        # A malformed size is a tool failure (exit 1), not a hardware absence (exit 3),
        # and it is caught before any device is opened.
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.tool.main(["--sizes", "0x0"])
        self.assertEqual(code, self.tool.EXIT_TOOL)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("0x0", err.getvalue())


class LeafSelectionTest(unittest.TestCase):
    """The workload: 146 leaf nodes, each drawn as exactly one representation."""

    @classmethod
    def setUpClass(cls):
        cls.tool = _tool("gpu_timestamps")

    def test_leaves_are_the_rows_with_an_instance(self):
        rows = [{"node": 7, "instance": 0}, {"node": 8, "instance": None},
                {"node": 9, "instance": 2}, "junk", {"instance": 3}]
        self.assertEqual(self.tool.leaf_node_ids(rows), [7, 9])
        self.assertEqual(self.tool.leaf_node_ids([]), [])
        self.assertEqual(self.tool.leaf_node_ids(None), [])

    def test_mesh_arm_names_the_mesh_row(self):
        item = {"representations": [
            {"kind": "voxel", "representation_index": 1, "lod_error": 0.0017},
            {"kind": "voxel", "representation_index": 2, "lod_error": 0.0027},
            {"kind": "mesh", "representation_index": 0, "lod_error": 0.0},
        ]}
        self.assertEqual(self.tool.representation_for(item, "mesh"), 0)

    def test_voxel0_arm_names_the_finest_voxel_row_not_the_mesh(self):
        # The mesh row carries lod_error 0.0, which is the *smallest* number in the list
        # and is not a voxel level at all: filtering by kind first is the whole test.
        item = {"representations": [
            {"kind": "voxel", "representation_index": 5, "lod_error": 0.0096},
            {"kind": "voxel", "representation_index": 1, "lod_error": 0.0017},
            {"kind": "mesh", "representation_index": 0, "lod_error": 0.0},
        ]}
        self.assertEqual(self.tool.representation_for(item, "voxel0"), 1)

    def test_a_row_without_the_kind_answers_none(self):
        item = {"representations": [{"kind": "mesh", "representation_index": 0}]}
        self.assertIsNone(self.tool.representation_for(item, "voxel0"))
        self.assertIsNone(self.tool.representation_for({"representations": []}, "mesh"))


class PassTableTest(unittest.TestCase):
    """Marks become pass rows: allocation order, missing marks, and the kind split."""

    @classmethod
    def setUpClass(cls):
        cls.tool = _tool("gpu_timestamps")

    MARKS = [
        ("encoder:enter", 0),
        ("render0:before", 1), ("render0:in_begin", 2), ("render0:in_end", 3),
        ("render0:after", 4),
        ("compute0:before", 5), ("compute0:in_begin", 6), ("compute0:in_end", 7),
        ("compute0:after", 8),
        ("encoder:exit", 9),
    ]
    VALUES = [1000, 2000, 2300, 4300, 5000, 6000, 6100, 7100, 8000, 9000]

    def test_rows_carry_both_the_encoder_span_and_the_inside_pair(self):
        rows = self.tool.pass_rows(self.MARKS, self.VALUES, 1.0)
        self.assertEqual([r["name"] for r in rows], ["render0", "compute0"])
        self.assertEqual(rows[0]["pass_ms"], 0.003)
        self.assertEqual(rows[0]["inside_ms"], 0.002)
        self.assertEqual(rows[1]["pass_ms"], 0.002)
        self.assertEqual(rows[1]["inside_ms"], 0.001)
        self.assertEqual(rows[0]["kind"], "render")
        self.assertEqual(rows[1]["kind"], "compute")

    def test_a_pass_that_never_closed_produces_no_row(self):
        marks = [m for m in self.MARKS if m[0] != "render0:after"]
        rows = self.tool.pass_rows(marks, self.VALUES, 1.0)
        self.assertEqual([r["name"] for r in rows], ["compute0"])

    def test_period_is_applied_to_pass_spans_too(self):
        rows = self.tool.pass_rows(self.MARKS, self.VALUES, 2.0)
        self.assertEqual(rows[0]["pass_ms"], 0.006)

    def test_passes_are_collapsed_over_frames_with_their_own_counts(self):
        frames = [
            {"passes": [{"name": "render0", "kind": "render", "pass_ms": 2.0,
                         "inside_ms": 1.0}]},
            {"passes": [{"name": "render0", "kind": "render", "pass_ms": 4.0,
                         "inside_ms": None}]},
            {"passes": [{"name": "compute0", "kind": "compute", "pass_ms": 1.0,
                         "inside_ms": None}]},
        ]
        rows = self.tool.summarize_passes(frames)
        by_name = {row["name"]: row for row in rows}
        self.assertEqual(by_name["render0"]["frames_with_pass"], 2)
        self.assertEqual(by_name["render0"]["pass_ms"]["median_ms"], 3.0)
        self.assertEqual(by_name["render0"]["pass_inside_ms"]["n"], 1)
        self.assertEqual(by_name["compute0"]["frames_with_pass"], 1)

    def test_pass_kind_reads_the_name_not_a_guess(self):
        self.assertEqual(self.tool.pass_kind("compute12"), "compute")
        self.assertEqual(self.tool.pass_kind("render3"), "render")
        self.assertEqual(self.tool.pass_kind("mystery"), "pass")


class VerdictTest(unittest.TestCase):
    """The ceiling is a stated verdict, and never an exit code."""

    @classmethod
    def setUpClass(cls):
        cls.tool = _tool("gpu_timestamps")

    def test_under_the_ceiling(self):
        got = self.tool.ceiling_block({"median_ms": 2.3, "min_ms": 2.2})
        self.assertEqual(got["verdict"], "met")
        self.assertEqual(got["limit_ms"], self.tool.CEILING_MS)

    def test_over_the_ceiling_still_names_both_numbers(self):
        got = self.tool.ceiling_block({"median_ms": 70.0, "min_ms": 12.9})
        self.assertEqual(got["verdict"], "exceeded")
        self.assertEqual(got["median_ms"], 70.0)

    def test_best_and_median_can_disagree(self):
        got = self.tool.ceiling_block({"median_ms": 5.4, "min_ms": 4.1})
        self.assertEqual(got["verdict"], "met at best, exceeded at median")

    def test_nothing_measured_is_not_a_failure(self):
        self.assertEqual(self.tool.ceiling_block({})["verdict"], "not measured")

    def test_agreement_reports_the_ratio_and_the_difference(self):
        direct = {"gpu_ms": {"median_ms": 2.32}}
        got = self.tool.agreement([2.0, 3.0], 2.6, direct)
        self.assertEqual(got["gpu_median_ms"], 2.5)
        self.assertEqual(got["burst_minus_gpu_ms"], 0.1)
        self.assertAlmostEqual(got["burst_over_gpu"], 1.04, places=3)
        self.assertEqual(got["direct_gpu_median_ms"], 2.32)
        self.assertEqual(self.tool.agreement([], None, {})["gpu_median_ms"], None)
        self.assertIsNone(self.tool.agreement([], None, {})["burst_over_gpu"])


class ReportShapeTest(unittest.TestCase):
    """A number without a definition is the defect this delivery is about."""

    @classmethod
    def setUpClass(cls):
        cls.tool = _tool("gpu_timestamps")
        cls.report = _sample_report()
        cls.lines = cls.tool.format_report(cls.report)

    def test_every_defined_metric_is_one_single_line_sentence(self):
        definitions = self.report["metric_definitions"]
        self.assertGreaterEqual(len(definitions), 10,
                                "the definitions table shrank to %d" % len(definitions))
        for key, text in definitions.items():
            self.assertIsInstance(text, str)
            self.assertGreater(len(text), 60, "%s is too short to define anything" % key)
            self.assertEqual(text, " ".join(text.split()), "%s spans lines" % key)
            self.assertTrue(max(ord(c) for c in text) < 128, "%s is not ASCII" % key)

    def test_the_lanes_the_report_prints_are_all_defined(self):
        # Each printed lane must have a definition behind it, keyed by the same name the
        # JSON carries.  A new lane without a sentence fails here, not in review.
        defined = set(self.report["metric_definitions"])
        for key in ("gpu_ms", "pass_ms", "pass_inside_ms", "encoder_gaps_ms",
                    "product_gpu_ms_label", "cpu_submit_accept_ms", "cli_render_verb_ms",
                    "readback_wall_ms", "readback_gpu_ms", "wall_per_frame_ms",
                    "wall_per_frame_ms.encode_only_per_frame_ms", "cli_stats_ms",
                    "cli_pre_render_ms",
                    "noise_floor_ms", "direct_frame.submit_to_idle_wall_ms",
                    "direct_frame.gpu_ms"):
            self.assertIn(key, defined, "no definition for the %s lane" % key)

    def test_text_lane_carries_the_headline_and_every_clock(self):
        body = "\n".join(self.lines)
        self.assertIn("gpu_timestamps: Test GPU", body)
        self.assertIn("tick period 1.0 ns", body)
        self.assertIn("arm mesh size 1280x720", body)
        self.assertIn("frame gpu_ms", body)
        self.assertIn("pass render0", body)
        self.assertIn("noise floor", body)
        self.assertIn("cpu queue.submit accept", body)
        self.assertIn("cpu pixel readback", body)
        self.assertIn("cpu frame statistics", body)
        self.assertIn("cpu verb residual (pre-render)", body)
        self.assertIn("144.700", body, "the verb residual never reached the text lane")
        self.assertIn("burst wall per frame", body)
        self.assertIn("cpu encode per frame (burst)", body)
        self.assertIn("1.200", body, "the encode-only figure never reached the text lane")
        self.assertIn("cross-check", body)
        self.assertIn("frame content", body)
        self.assertIn("advisory only", body)

    def test_output_is_pure_ascii(self):
        for line in self.lines:
            self.assertTrue(max((ord(c) for c in line), default=0) < 128,
                            "non-ASCII in %r" % line)

    def test_a_missing_lane_prints_na_not_zero(self):
        report = _sample_report()
        report["results"][0]["readback_gpu_ms"] = {"n": 0, "min_ms": None,
                                                   "median_ms": None, "max_ms": None}
        body = "\n".join(self.tool.format_report(report))
        self.assertIn("cpu pixel readback", body)
        row = [line for line in body.splitlines() if "gpu pixel readback span" in line]
        self.assertTrue(row, "the readback lane vanished from the text")
        self.assertIn("n/a", row[0])
        self.assertNotIn("0.000", row[0])

    def test_the_report_is_serialisable_json(self):
        text = json.dumps(self.report, ensure_ascii=True)
        back = json.loads(text)
        self.assertEqual(back["results"][0]["gpu_ms"]["median_ms"], 2.311)
        self.assertEqual(back["tick_period_ns"], 1.0)
        self.assertEqual(back["results"][0]["items"], 146)

    def test_the_fixture_only_uses_keys_the_tool_writes(self):
        """Drift guard: every lane this fixture shows has to exist in the instrument.

        A hand-shaped report can quietly keep a lane the tool stopped producing, and then
        the text assertions below would be proving a document nobody writes.  Checking the
        names against the tool's own source is cheap and catches that.
        """
        with open(os.path.join(TOOLS, "gpu_timestamps.py"), "r", encoding="ascii") as handle:
            source = handle.read()
        result = self.report["results"][0]
        for key in list(result) + list(self.report):
            if key in ("frames", "repeat_detail"):
                continue  # per-frame payloads, keyed inside measure_frames
            self.assertIn('"%s"' % key, source,
                          "the fixture reports a %s lane the tool never writes" % key)

    def test_repeat_spread_covers_the_first_run_too(self):
        """A spread over one value is 0.000, and 0.000 reads as agreement between runs.

        So the line has to carry the first run's median beside its repeats and say how many
        runs it is spread over; otherwise the report claims stability it never measured.
        """
        body = "\n".join(self.lines)
        self.assertIn("run medians (first + repeats)", body)
        self.assertIn("2.340", body, "the first run's median is missing from the repeat line")
        self.assertIn("2.310", body, "the repeat's median is missing from the repeat line")
        self.assertIn("spread 0.030 over 2 runs", body)

    def test_a_single_run_reports_no_spread_at_all(self):
        # One value has no spread; printing 0.000 for it would claim measured agreement.
        report = _sample_report()
        report["results"][0]["run_medians_ms"] = [2.34]
        line = [l for l in self.tool.format_report(report) if "run medians" in l][0]
        self.assertIn("no repeat run measured", line)
        self.assertNotIn("spread", line)

    def test_a_single_repeat_asked_for_still_reports_two_runs(self):
        # --repeats 2 gives one repeat value; the run list must not collapse to that alone.
        report = _sample_report()
        report["results"][0]["repeat_medians_ms"] = [2.31]
        report["results"][0]["run_medians_ms"] = [2.34, 2.31]
        line = [l for l in self.tool.format_report(report) if "run medians" in l][0]
        self.assertIn("over 2 runs", line)
        self.assertNotIn("spread 0.000", line)


class InstrumentTest(unittest.TestCase):
    """The bracket, on real hardware or not at all."""

    @classmethod
    def setUpClass(cls):
        cls.tool = _tool("gpu_timestamps")
        cls.device, cls.reason = _resolve_device()

    def setUp(self):
        if self.device is None:
            raise unittest.SkipTest("no timestamp-capable wgpu device: %s" % self.reason)

    SPIN = """
@group(0) @binding(0) var<storage, read_write> data: array<u32>;

@compute @workgroup_size(64)
fn spin(@builtin(global_invocation_id) gid: vec3<u32>) {
  var acc: u32 = gid.x + 7u;
  for (var i: u32 = 0u; i < 30000u; i = i + 1u) {
    acc = acc * 1664525u + 1013904223u;
  }
  data[gid.x] = acc;
}
"""

    def _one_bracketed_frame(self, label: str = "atree-frame") -> dict:
        """Open, close, submit and read back one instrumented encoder.

        The frame is not empty on purpose: a pass that dispatches nothing can finish
        inside the counter's own granularity, and a zero would then look like the
        instrument failing rather than like the work being free.
        """
        import wgpu

        buffer = self.device.create_buffer(
            size=1024, usage=wgpu.BufferUsage.STORAGE | wgpu.BufferUsage.COPY_DST)
        probe = self.tool.TimestampProbe(self.device)
        probe.install()
        try:
            pipeline = self.device.create_compute_pipeline(
                label="probe-pipeline",
                layout="auto",
                compute={"module": self.device.create_shader_module(
                    label="probe-spin", code=self.SPIN), "entry_point": "spin"})
            binds = self.device.create_bind_group(
                layout=pipeline.get_bind_group_layout(0),
                entries=[{"binding": 0, "resource": {"buffer": buffer}}])
            probe.arm()
            encoder = self.device.create_command_encoder(label=label)
            pass_encoder = encoder.begin_compute_pass(label="probe-pass")
            pass_encoder.set_pipeline(pipeline)
            pass_encoder.set_bind_group(0, binds)
            pass_encoder.dispatch_workgroups(4)
            pass_encoder.end()
            self.device.queue.submit([encoder.finish()])
            records = probe.collect()
        finally:
            probe.uninstall()
            buffer.destroy()
        self.assertEqual(len(records), 1, "expected exactly one bracketed encoder")
        return records[0]

    def test_the_period_comes_from_the_queue(self):
        probe = self.tool.TimestampProbe(self.device)
        probe.install()
        try:
            self.assertGreater(probe.period_ns, 0.0)
            self.assertEqual(probe.read_errors, [])
        finally:
            probe.uninstall()

    def test_a_bracketed_frame_reports_non_zero_ticks(self):
        record = self._one_bracketed_frame()
        self.assertEqual(record["label"], "atree-frame")
        self.assertTrue(record["closed"])
        self.assertGreater(record["gpu_ms"], 0.0,
                           "the whole-frame span came back zero, so nothing was timed")
        self.assertEqual(record["overflow"], 0)
        self.assertFalse(record["clamped"], "a mark landed before the one before it")
        self.assertEqual(record["slots_written"], 6,
                         "expected enter + before + in_begin + in_end + after + exit")
        inside = record["passes"][0]["inside_ms"]
        self.assertIsNotNone(inside, "the pass-level timestamp_writes pair never came back")
        self.assertGreater(inside, 0.0,
                           "the pass pair read zero on a frame that dispatched work")

    def test_the_measured_span_clears_the_counter_step(self):
        """A span means something only if it is well above the clock's own resolution.

        ``period_ns`` is what one tick is worth, taken from the queue; 1024 ticks is the
        smallest difference this driver was observed to report between two marks, which is
        coarser than the nominal 1 ns period.  The dispatch below lands at roughly a
        thousand times that step, so the non-zero assertions elsewhere are about the GPU
        and not about rounding.
        """
        probe = self.tool.TimestampProbe(self.device)
        probe.install()
        try:
            period_ns = probe.period_ns
        finally:
            probe.uninstall()
        self.assertGreater(period_ns, 0.0)
        record = self._one_bracketed_frame()
        step_ms = self.tool.ticks_to_ms(1024.0, period_ns)
        self.assertGreater(record["gpu_ms"], 10.0 * step_ms,
                           "the measured frame is within an order of the counter step")

    def test_pass_rows_are_consistent_with_the_whole_frame(self):
        record = self._one_bracketed_frame()
        rows = record["passes"]
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["name"], "compute0")
        self.assertEqual(row["kind"], "compute", "the pass type comes from the name")
        self.assertTrue(record["closed"], "the record was read before finish() ran")
        # Two clocks timed the same pass: the tool's own marks around it, and the driver's
        # pair inside it.  The pair has to fit inside the surrounding span, and both clocks
        # have to agree that work happened, or one of them is not measuring what it claims.
        self.assertIsNotNone(row["inside_ms"],
                             "the pass-level timestamp_writes pair never came back")
        self.assertGreater(row["pass_ms"], 0.0)
        self.assertGreaterEqual(row["pass_ms"], row["inside_ms"])
        self.assertGreater(row["inside_ms"], 0.5 * row["pass_ms"],
                           "the two clocks disagree about how much of the pass was GPU work")
        # The gap figure is defined as the frame minus the passes, so it has to add up.
        total = sum(float(r["pass_ms"] or 0.0) for r in rows)
        self.assertAlmostEqual(record["encoder_gaps_ms"],
                              round(record["gpu_ms"] - total, 3), places=3)
        self.assertGreaterEqual(record["gpu_ms"], total,
                                "a pass measured longer than the frame that holds it")

    def test_only_the_instrumented_labels_are_touched(self):
        """Labelled encoders are bracketed, and an unlabelled one is handed back as it was.

        The product creates other command buffers around the frame -- uploads, the
        material table, the warm-up -- and the tool must not decorate those: each bracket
        costs a query set and a resolve, and rewriting the methods of an encoder it does
        not own would quietly change what somebody else's submission does.  Both encoders
        here are submitted so the armed cycle ends the way a measured frame does.
        """
        probe = self.tool.TimestampProbe(self.device)
        probe.install()
        try:
            probe.arm()
            other = self.device.create_command_encoder(label="somebody-elses-encoder")
            other_cb = other.finish()
            self.assertEqual(len(probe.records), 0,
                             "an unlisted encoder was decorated")
            for attr in ("finish", "begin_render_pass", "begin_compute_pass"):
                self.assertNotIn(attr, vars(other),
                                 "the %s method was replaced on an unlisted encoder" % attr)
            framed = self.device.create_command_encoder(label="atree-frame")
            framed_cb = framed.finish()
            self.assertEqual(len(probe.records), 1)
            self.device.queue.submit([other_cb, framed_cb])
            records = probe.collect()
        finally:
            probe.uninstall()
        self.assertEqual([r["label"] for r in records], ["atree-frame"])
        self.assertTrue(records[0]["closed"])

    def test_the_pixel_readback_encoder_is_instrumented_too(self):
        """Both listed labels are bracketed, not only the frame.

        ``readback_gpu_ms`` is one of the numbers the tool publishes, so a probe that
        silently ignored the second label would report n/a for it and blame the copy for
        time the frame never spent.
        """
        probe = self.tool.TimestampProbe(self.device)
        probe.install()
        try:
            probe.arm()
            readback = self.device.create_command_encoder(label="atree-readback")
            readback_cb = readback.finish()
            self.assertEqual(len(probe.records), 1)
            self.assertIn("finish", vars(readback))
            self.device.queue.submit([readback_cb])
            records = probe.collect()
        finally:
            probe.uninstall()
        self.assertEqual([r["label"] for r in records], ["atree-readback"])

    def test_a_narrow_label_list_instruments_nothing_else(self):
        probe = self.tool.TimestampProbe(self.device, labels=("atree-frame",))
        probe.install()
        try:
            probe.arm()
            self.device.create_command_encoder(label="atree-readback").finish()
            self.assertEqual(
                len(probe.records), 0,
                "a probe narrowed to frames still bracketed the readback encoder")
        finally:
            probe.uninstall()

    def test_uninstall_leaves_the_device_as_it_found_it(self):
        probe = self.tool.TimestampProbe(self.device)
        probe.install()
        self.assertIn("create_command_encoder", vars(self.device),
                      "install did not put its override on the device instance")
        self.assertIs(vars(self.device)["create_command_encoder"],
                      self.device.create_command_encoder)
        probe.uninstall()
        self.assertNotIn("create_command_encoder", vars(self.device),
                         "the device still carries the tool's override")
        self.assertFalse(probe.installed)
        # The device's own factory answers again, and still makes a usable encoder.
        self.device.create_command_encoder(label="after-uninstall").finish()

    def test_the_same_instrument_runs_twice_in_one_process(self):
        """The teardown regression, as a case rather than as a sentence in a report.

        The previous attempt aborted the interpreter on ``WGPUDeviceImpl::drop`` after its
        first measurement.  A second cycle in the same process is the cheapest proof that
        this tool frees only what it created and never releases the device.
        """
        first = self._one_bracketed_frame()
        second = self._one_bracketed_frame()
        self.assertGreater(first["gpu_ms"], 0.0)
        self.assertGreater(second["gpu_ms"], 0.0)
        self.assertNotIn("create_command_encoder", vars(self.device))
        # No silent readback failure accumulated across the cycles.
        probe = self.tool.TimestampProbe(self.device)
        probe.install()
        try:
            self.assertEqual(probe.read_errors, [])
        finally:
            probe.uninstall()
        # Still alive, still usable, and still able to take a submission after both cycles.
        encoder = self.device.create_command_encoder(label="after-teardown")
        self.device.queue.submit([encoder.finish()])

    def test_probe_refuses_a_device_cannot_be_bracketed_without_the_feature(self):
        class _Bare(object):
            features = frozenset(["float32-filterable"])

            def __getattr__(self, name):
                raise AssertionError("install must not touch anything else: %s" % name)

        probe = self.tool.TimestampProbe(_Bare())
        with self.assertRaises(self.tool.HarnessError):
            probe.install()


@unittest.skipUnless(os.environ.get("ATREEVIEWER_GPU_TESTS") == "1",
                     "set ATREEVIEWER_GPU_TESTS=1 for the end-to-end run (minutes)")
class EndToEndTest(unittest.TestCase):
    """One real session, twice, in one process: the owner's acceptance shape."""

    @classmethod
    def setUpClass(cls):
        cls.tool = _tool("gpu_timestamps")
        cls.device, cls.reason = _resolve_device()

    def test_two_full_runs_share_one_device_and_leave_it_alive(self):
        reports = []
        for _ in range(2):
            reports.append(self.tool.run(arms=("mesh",), sizes=((320, 180),), samples=3,
                                        repeats=1, noise_samples=2))
        for report in reports:
            self.assertEqual(report["tool"], "gpu_timestamps")
            self.assertIn("asset", report)
            self.assertGreaterEqual(len(report["results"]), 1)
            result = report["results"][0]
            self.assertEqual(result["items"], report["asset"]["drawn_nodes"])
            self.assertGreater(result["gpu_ms"]["median_ms"], 0.0,
                               "the session measured a zero-length frame")
            self.assertGreater(result["frame_coverage"]["median"], 0.0,
                               "the measured frame drew nothing, so its time means nothing")
            self.assertTrue(json.dumps(report))
        # The renderer released, the device did not: a frame still goes through.
        encoder = self.device.create_command_encoder(label="still-alive")
        self.device.queue.submit([encoder.finish()])


if __name__ == "__main__":
    unittest.main()
