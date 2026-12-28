"""The transparent-hole gate, pinned on BOTH harnesses, with no monitor, no GPU and no resize.

Owner decision (2026-12-28, standing on merge ``02d1de9`` and the ``b061974`` / ``7fb7c8a`` pair it
merged): a frame that leaves texels at alpha 0 -- an ARP frame that still paints the PREVIOUS
viewport, which every RGB lane in this repository reads as healthy -- has to make both tools the
project gates on leave non zero.  ``tools/gpu_frame_time.py`` does it through ``cell_defects`` and
``EXIT_INVALID_CELLS`` (6); ``tools/visual_acceptance.py`` does it through the growth lane of
``Capture.step_arp_pair`` and ``EXIT_BASELINE_DRIFT`` (7).  Both at 0.1% of the frame.  The rule
underneath is the one this file exists to keep: *a check that cannot fail is not a check*, and the
only evidence that a check can fail is a run that fails it.

``7fb7c8a`` pinned the timing harness device-free, on hand built arrays, in both directions, and
that pin still stands (``tests/test_gpu_frame_time.py``, ``TransparentTexelGuardTest``).  What had no
pin was the capture harness: ``ARP_GROW_MAX_TRANSPARENT``, ``transparent_texels`` and the two check
rows the growth lane prints appeared nowhere under ``tests/``, so the ceiling could be widened, the
comparison flipped, or the whole lane demoted to a printed note, and the delivered suite would have
said nothing.  This file is that pin, and it is deliberately a PAIR pin: one frame, both tools, one
answer.

Four claims, none of which needs a device, a monitor or the shipped asset:

1. one ceiling -- ``ARP_GROW_MAX_TRANSPARENT`` and ``MAX_TRANSPARENT_FRACTION`` are the same 0.001,
   and one hand built frame rounds to the same share in both readers;
2. both directions -- a share under the ceiling produces no defect, and a share at or over one
   produces a defect that names the frame, its texel count and its percentage;
3. the wiring -- read back out of the tool with ``ast``, so the gate cannot be edited into dead code
   whose name keeps printing: the lane answers its two checks from ``transparent_hole_defects``,
   records them as drift, and ``Capture.run`` derives its number from ``checks_exit_code``;
4. the exit codes -- a breach leaves both tools non zero (6 and 7) and a painted frame leaves both
   at zero, with the timing ceiling deliberately absurd so the millisecond column cannot be what
   moved it.

Neither tool is launched: contract section 7 keeps ``tools/**`` out of the self test path, which
``tests/test_static_checks.py`` asserts, so each is loaded once by ``spec_from_file_location``,
memoised, no child process -- the way ``tests/test_repro_catalogue.py`` loads its own.  No product
module is imported or needed, and nothing here reports a millisecond.
"""

from __future__ import annotations

import ast
import contextlib
import importlib.util
import io
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TOOLS = os.path.join(ROOT, "tools")
for _entry in (ROOT, HERE, os.path.join(HERE, "fixtures")):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

#: The grown frame of the capture lane: ``ARP_GROW_TO`` is 640x480, so 307 200 texels -- the number
#: a shipped run prints in ``armed_grown 0/307200 transparent 0.0000%``.  Defect fixtures are counted
#: in texels at that extent, because the tool counts texels and a fixture has to be a frame the tool
#: could actually have measured: 0.1% of 307 200 is 307.2, which no picture can hold.
GROWN_TEXELS = 640 * 480

#: The extent of the shared hand built frame below.  Chosen so that the ceiling itself is an integer
#: number of texels (320 of 320 000), which is the only way to put a frame exactly ON a 0.1%
#: threshold in front of both tools and ask them the same question.
FRAME_W, FRAME_H = 800, 400
FRAME_TEXELS = FRAME_W * FRAME_H

#: The two check rows the growth lane prints, by the part of their name that is stable.
ARMED_NEEDLE = "an ARP frame that grows the viewport leaves no transparent texels"
SHIPPED_NEEDLE = "the shipped ARP-off frame that grows the viewport leaves no transparent"

ARMED_FRAMES = ("armed_base", "armed_grown", "armed_grown_again")
CONTROL_FRAMES = ("shipped_base", "shipped_grown")

_LOADED = {}  # type: dict


def _load(name: str):
    """Load one tool by path: one ``spec_from_file_location``, memoised, no child process."""
    if name not in _LOADED:
        path = os.path.join(TOOLS, name + ".py")
        spec = importlib.util.spec_from_file_location("atreeviewer_tool_" + name, path)
        if spec is None or spec.loader is None:
            raise AssertionError("cannot load the tool at " + path.replace("\\", "/"))
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        _LOADED[name] = module
    return _LOADED[name]


def _tool_source(name: str) -> str:
    with open(os.path.join(TOOLS, name + ".py"), "r", encoding="utf-8") as handle:
        return handle.read()


def _growth_row(holes: int, pixels: int = GROWN_TEXELS, size=(640, 480)) -> dict:
    """One growth frame in exactly the shape ``transparent_texels`` returns.

    A texel COUNT in, and the share derived by the same rounding the reader uses, so no fixture can
    claim a fraction the tool is incapable of printing.
    """
    holes = int(holes)
    share = round(float(holes) / pixels, 6) if pixels else 1.0
    return {"size": [int(size[0]), int(size[1])], "pixels": pixels, "transparent": holes,
            "transparent_black": holes, "share": share,
            "bbox": [221, 167, 410, 325] if holes else []}


def _growth_lane(holes: int = 0, name: str = "armed_grown") -> dict:
    """The lane's five frames, all painted, with ``holes`` punched into one of them."""
    lane = dict((frame, _growth_row(0)) for frame in ARMED_FRAMES + CONTROL_FRAMES)
    lane[name] = _growth_row(holes)
    return lane


def _capture_defects(va, lane: dict, names=ARMED_FRAMES, scene_lit: bool = True) -> list:
    return va.transparent_hole_defects(lane, names, va.ARP_GROW_MAX_TRANSPARENT,
                                       scene_lit=scene_lit)


class _FixedCameraSession(object):
    """The one thing ``picture_evidence`` asks a controller: two matrices to score against."""

    def camera_matrices(self, width, height):
        import numpy as np

        eye = np.eye(4)
        return eye, eye, eye


def _rgba_frame(holes: int):
    """A ``(H, W, 4)`` frame with ``holes`` texels at alpha 0 and a real picture everywhere else.

    Built so that the timing harness cannot fail it for any reason other than alpha: the painted part
    is varied in all three channels, so it is neither flat nor dark, and it holds enough non
    background pixels to clear the coverage floor.  The holes are the leading texels in row order, so
    they read as the band a bypass leaves outside the extent it last knew, and their count is exact --
    a fixture that punched 800 holes when asked for 320 would be measuring a different frame than the
    one the capture lane is handed.
    """
    import numpy as np

    rng = np.random.default_rng(20261228)
    pixels = np.zeros((FRAME_H, FRAME_W, 4), dtype=np.uint8)
    pixels[:, :, 0] = 140
    pixels[:, :, 1] = np.tile((np.arange(FRAME_W) * 7 % 240).astype(np.uint8), (FRAME_H, 1))
    pixels[:, :, 2] = rng.integers(30, 250, (FRAME_H, FRAME_W), dtype=np.uint8)
    pixels[:, :, 3] = 255
    if holes:
        flat = pixels[:, :, 3].reshape(-1)
        flat[:holes] = 0
    return pixels


class _SharedFrame(object):
    """One frame, measured by both tools' own readers.

    This is the anti-drift case.  Each side is asked through the function the shipped run uses: the
    capture lane gets the ``(holes, pixels)`` pair as the dict its PNG reader emits, the timing lane
    gets the array itself and runs its real ``picture_evidence`` over it, and the verdicts -- plus the
    rounding of the share, which is where the two files were free to disagree -- have to match.
    """

    @classmethod
    def measure(cls, gpu, va, holes: int) -> dict:
        array = _rgba_frame(holes)
        pic = gpu.picture_evidence(_FixedCameraSession(), None, FRAME_W, FRAME_H, pixels=array)
        row = _growth_row(holes, FRAME_TEXELS, (FRAME_W, FRAME_H))
        lane = dict((name, _growth_row(0, FRAME_TEXELS, (FRAME_W, FRAME_H)))
                    for name in ARMED_FRAMES)
        lane["armed_grown"] = row
        record, timing = _gpu_cell(gpu, pic["transparent_fraction"], pic["transparent_pixels"])
        return {"gpu_picture": pic, "gpu_lines": [line for line
                                                 in gpu.cell_defects(record, timing)
                                                 if "alpha 0" in line],
                "va_row": row, "va_lines": _capture_defects(va, lane, ("armed_grown",))}


def _gpu_cell(gpu, transparent_fraction, transparent_pixels) -> tuple:
    """A timing cell clean on every picture lane except the caller's alpha reading.

    The shape is what ``picture_evidence`` really emits, and it matters: the three picture lanes of
    ``cell_defects`` are an ``elif`` chain, so a cell that trips darkness, emptiness or flatness never
    reaches the alpha wording, and the agreement asserted below would then hold for the wrong reason.
    """
    record = {"arm": "voxel0", "arp": "off", "backend": "hardware",
              "granularity": "voxel_brick", "node_set": "leaves", "items": 146,
              "rows": 3, "triangles": 0, "voxels": 2336559, "nodes_named": 146,
              "nodes_skipped_by_arm": 0, "materials": {},
              "settings": {"voxel_backend": _gpu_lane("hardware"),
                           "voxel_granularity": _gpu_lane("voxel_brick"),
                           "channel": _gpu_lane("base_color")}}
    timing = {"width": FRAME_W, "height": FRAME_H, "gpu_ms_median": 1.5, "gpu_ms_min": 1.4,
              "gpu_ms_max": 1.6, "gpu_ms_p95": 1.55, "cpu_render_ms_median": 2.0,
              "wall_ms_per_frame": 2.0, "pass_ms_median": {},
              "renderer_state": {"available": True, "voxel_backend": "hardware",
                                 "voxel_granularity": "voxel_brick"},
              "renderer_declines": {"voxel_fallbacks": 0},
              "channel_drawn": {"drawn_as": "base_color"},
              "picture": {"coverage": 0.2, "covered_pixels": 61440,
                          "distinct_rgb_levels": 900, "black_fraction": 0.0,
                          "all_one_colour": False, "png": "frame.png",
                          "transparent_fraction": transparent_fraction,
                          "transparent_pixels": transparent_pixels}}
    return record, timing


def _gpu_lane(value):
    """One setting lane in the shape ``drive_session_switches`` writes: accepted and applied."""
    return {"requested": value, "accepted": True, "applied": True, "pending": False, "error": ""}


def _bare_capture(va):
    """A ``Capture`` carrying nothing but the manifest ``check`` and the exit tail read.

    ``object.__new__`` rather than ``__init__`` on purpose: ``Capture.__init__`` wants an argument
    namespace and a deadline, and the door behind them wants a monitor.  The two methods under test
    touch ``manifest`` and nothing else, which is the reason they are functions and not steps.
    """
    cap = object.__new__(va.Capture)
    cap.manifest = {"checks": [], "warnings": [], "errors": [], "missing": []}
    return cap


class TransparentHoleCeilingTest(unittest.TestCase):
    """The capture lane's own decision, both sides of the number, on hand built frames."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.va = _load("visual_acceptance")
        cls.gpu = _load("gpu_frame_time")

    def test_both_tools_declare_one_tenth_of_a_percent(self) -> None:
        """Two constants in two files is the duplication; this is the sentence that they agree.

        Widening either one to turn a red run green fails here rather than going through as an edit,
        and the number is the room left to a rounding, not a defect allowed to stand: the shipped
        defect measured 1.65 to 1.88 per cent of the frame in the timing sweep and 3.91 to 3.94 per
        cent in this lane, while every frame that does not grow an armed viewport reads zero.
        """
        self.assertEqual(self.va.ARP_GROW_MAX_TRANSPARENT, 0.001)
        self.assertEqual(self.gpu.MAX_TRANSPARENT_FRACTION, 0.001)
        self.assertEqual(self.va.ARP_GROW_MAX_TRANSPARENT, self.gpu.MAX_TRANSPARENT_FRACTION,
                         "the two harnesses no longer share one transparent-hole ceiling")

    def test_the_lane_refuses_at_the_ceiling_and_only_at_it(self) -> None:
        """Both directions, in texels, at the extent the lane really measures.

        307 unpainted texels of 307 200 is 0.0999% and stays a rounding; 308 is 0.1003% and is the
        first count the ceiling refuses. 12 108 is the shipped defect.  The last case is a frame
        whose share is exactly 0.001 at a size where that is an integer, which is the half the pair
        used to disagree on: this lane read ``share <= ceiling`` while the timing harness read
        ``fraction >= ceiling``, so a frame sitting exactly on the line passed one tool and failed
        the other.
        """
        for holes, pixels, refused in ((0, GROWN_TEXELS, False),
                                        (307, GROWN_TEXELS, False),
                                        (308, GROWN_TEXELS, True),
                                        (12108, GROWN_TEXELS, True),
                                        (307200, GROWN_TEXELS, True),
                                        (319, FRAME_TEXELS, False),
                                        (320, FRAME_TEXELS, True)):
            with self.subTest(holes=holes, pixels=pixels):
                lane = _growth_lane(0)
                lane["armed_grown"] = _growth_row(holes, pixels)
                defects = _capture_defects(self.va, lane)
                self.assertEqual(bool(defects), refused,
                                 "%d of %d texels at alpha 0: %s" % (holes, pixels, defects))
                if refused:
                    self.assertIn("armed_grown", defects[0])
                    self.assertIn("alpha 0", defects[0],
                                  "the refusal has to name the channel, not just the verdict")
                    self.assertIn("%d of %d texels" % (holes, pixels), defects[0],
                                  "the refusal carries its count: %s" % defects[0])
                else:
                    self.assertEqual(defects, [])

    def test_a_frame_that_could_not_be_measured_is_a_defect_not_a_zero(self) -> None:
        """An unreadable PNG is not a clean frame: the guard never ran, so it may not pass.

        ``transparent_texels`` answers ``{"error": ...}`` for a file it cannot decode.  The old inline
        reading turned that into a share of one, which failed the run; the function keeps the failure
        and says the reason, because a lane that reports nothing about a frame it never opened is the
        same false pass the ceiling exists to stop.
        """
        for broken in ({"error": "unreadable image: arp_grow_up.png"}, {}):
            with self.subTest(broken=broken):
                lane = _growth_lane(0)
                lane["armed_grown_again"] = broken
                defects = _capture_defects(self.va, lane)
                self.assertEqual(len(defects), 1, defects)
                self.assertIn("armed_grown_again", defects[0])
                self.assertIn("did not run", defects[0])

    def test_an_empty_picture_cannot_pass_by_having_no_holes(self) -> None:
        """The scene claim, and the one arm that is graded without it.

        A frame of nothing at all has no alpha-0 texels to count, so the armed arm is held to still
        carrying the tree -- measured, not assumed: with the draw set cleared both halves of the pair
        read lit fraction 0.0.  The ARP-off arm is the control for that claim and is graded on alpha
        alone, which is what ``scene_lit=None`` states.
        """
        clean = _growth_lane(0)
        self.assertEqual(len(_capture_defects(self.va, clean, ("armed_grown",),
                                             scene_lit=False)), 1,
                         "a grown frame with no scene in it cannot certify the bypass")
        self.assertEqual(_capture_defects(self.va, clean, ("armed_grown",), scene_lit=True), [])
        self.assertEqual(self.va.transparent_hole_defects(clean, CONTROL_FRAMES,
                                                         self.va.ARP_GROW_MAX_TRANSPARENT), [],
                         "the control arm states no scene claim, so it cannot be failed by one")

    def test_the_reading_a_shipped_run_produces_has_no_defects(self) -> None:
        """The pass direction at the numbers the fixed product really prints: 0.0000% down the lane."""
        self.assertEqual(_capture_defects(self.va, _growth_lane(0)), [])
        # The control arm as the step asks for it: the ceiling named, and no scene claim at all.
        self.assertEqual(self.va.transparent_hole_defects(_growth_lane(0), CONTROL_FRAMES,
                                                          self.va.ARP_GROW_MAX_TRANSPARENT), [])


class HarnessPairTest(unittest.TestCase):
    """One frame, both harnesses, one answer -- and a non zero exit from each of them."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.va = _load("visual_acceptance")
        cls.gpu = _load("gpu_frame_time")

    def test_one_frame_reaches_both_gates_with_the_same_number(self) -> None:
        """The rounding is part of the threshold, and it used to be free to differ.

        ``picture_evidence`` rounds the share to five places and the capture lane to six, so a frame
        of 307 unpainted texels in 307 200 was 0.001 to one tool and 0.000999 to the other: the same
        picture refused by the timing harness and passed by the capture harness.  Both round to six
        places now, and this is the case that says so -- a five place round fails it on the
        ``0.001`` boundary row before it ever reaches a verdict.
        """
        for holes in (0, 320, 321, 12608, FRAME_TEXELS):
            with self.subTest(holes=holes):
                seen = _SharedFrame.measure(self.gpu, self.va, holes)
                self.assertEqual(seen["gpu_picture"]["transparent_fraction"],
                                 seen["va_row"]["share"],
                                 "one frame, two shares: %s" % seen)
                self.assertEqual(seen["gpu_picture"]["transparent_pixels"],
                                 seen["va_row"]["transparent"])

    def test_both_gates_answer_the_same_frame_the_same_way(self) -> None:
        """No share may be a hole for one instrument and a rounding for the other.

        Each verdict is the tool's own: ``cell_defects`` for the timing harness, restricted to its
        alpha lane so the two older picture lanes cannot be what speaks, and
        ``transparent_hole_defects`` for the capture harness.
        """
        for holes in (0, 319, 320, 321, 12608, FRAME_TEXELS // 2, FRAME_TEXELS):
            with self.subTest(holes=holes):
                seen = _SharedFrame.measure(self.gpu, self.va, holes)
                self.assertEqual(bool(seen["va_lines"]), bool(seen["gpu_lines"]),
                                 "%d unpainted texels: capture says %s, timing says %s"
                                 % (holes, seen["va_lines"], seen["gpu_lines"]))

    def test_a_holey_frame_leaves_both_runs_non_zero(self) -> None:
        """The ruling as a number, both tools, on the same defect.

        ``main`` in the timing tool returns what ``run_verdict`` reads off the defect lists and the
        module ends in ``sys.exit(main())``; ``run`` in the capture tool ends in
        ``checks_exit_code``, called here with a check the real ``Capture.check`` recorded.  The
        millisecond ceiling is 1e9 because the card is shared with other agents today and a timing is
        worth nothing while one is held -- ``breach`` staying empty is the proof that the alpha defect
        was the only thing that could move the exit code.
        """
        cells = [_gpu_cell(self.gpu, 0.0165, 5280), _gpu_cell(self.gpu, 0.0394, 12608)]
        verdicts = [(rec, tim, self.gpu.cell_defects(rec, tim)) for rec, tim in cells]
        code, breach, invalid = self.gpu.run_verdict(verdicts, 1e9)
        self.assertEqual(code, self.gpu.EXIT_INVALID_CELLS)
        self.assertNotEqual(code, self.gpu.EXIT_OK)
        self.assertEqual(breach, [], "a defective cell never becomes a ceiling breach")
        self.assertEqual(len(invalid), 2, "both grown cells are reported, not just the first")
        self.assertIn("alpha 0", invalid[0])

        defects = _capture_defects(self.va, _growth_lane(12608), ("armed_grown",))
        self.assertTrue(defects)
        cap = _bare_capture(self.va)
        with contextlib.redirect_stdout(io.StringIO()) as held:
            self.va.Capture.check(cap, "13 " + ARMED_NEEDLE, not defects,
                                  "; ".join(defects), drift=True)
        self.assertIn("FAIL", held.getvalue(), "the refusal is not printed as a refusal")
        self.assertEqual(self.va.checks_exit_code(cap.manifest["checks"],
                                                  cap.manifest["errors"]),
                         self.va.EXIT_BASELINE_DRIFT)

    def test_a_painted_frame_leaves_both_runs_at_zero(self) -> None:
        """The other half: a gate that cannot pass is not measuring anything either.

        This is the reading both harnesses ship with -- 0.00% down the alpha column and
        ``armed_grown 0/307200 transparent 0.0000%`` -- so a green run here means the same thing as a
        green run there.
        """
        code, breach, invalid = self.gpu.run_verdict(
            [(rec, tim, self.gpu.cell_defects(rec, tim))
             for rec, tim in [_gpu_cell(self.gpu, 0.0, 0)]], 1e9)
        self.assertEqual((code, breach, invalid), (self.gpu.EXIT_OK, [], []))

        cap = _bare_capture(self.va)
        with contextlib.redirect_stdout(io.StringIO()):
            for name in (ARMED_NEEDLE, SHIPPED_NEEDLE):
                self.va.Capture.check(cap, "13 " + name, True,
                                      "0/307200 transparent 0.0000%", drift=True)
        self.assertEqual(self.va.checks_exit_code(cap.manifest["checks"],
                                                  cap.manifest["errors"]), self.va.EXIT_OK)

    def test_an_unrun_lane_is_not_let_through_as_a_pass(self) -> None:
        """A missing alpha reading is ``?`` in the timing table and a defect in the capture lane.

        The two tools differ here on purpose and the difference is stated, not hidden.
        ``ViewerRenderer.read_pixels`` is contracted to a contiguous ``(H, W, 4)`` array, so the
        timing lane can only be unrun on pixels that did not come from that door, and its column
        prints ``?`` rather than selling an unmeasured guard as a clean zero.  The capture lane reads
        a file a person could have deleted, so it fails closed.
        """
        record, timing = _gpu_cell(self.gpu, 0.0, 0)
        timing["picture"]["transparent_fraction"] = None
        timing["picture"]["transparent_pixels"] = None
        self.assertEqual([line for line in self.gpu.cell_defects(record, timing)
                          if "alpha 0" in line], [],
                         "an unrunnable lane is not evidence of a defect either")
        self.assertEqual(self.gpu._alpha_cell(timing), "?",
                         "the column says it did not run instead of printing a tidy zero")
        broken = _growth_lane(0)
        broken["armed_grown"] = {"error": "unreadable image"}
        self.assertEqual(len(_capture_defects(self.va, broken, ("armed_grown",))), 1,
                         "and the capture lane does not read an unreadable frame as a clean one")


class GrowthLaneWiringTest(unittest.TestCase):
    """The gate is the function, the checks answer the gate, and a failure of it is drift.

    Asserted against the parse tree rather than against a substring, because the shape is the whole
    claim: an inline ``share <= ARP_GROW_MAX_TRANSPARENT`` put back into the step, or a check row
    driven by some other local, keeps every string a grep could look for while turning the cases
    above into tests of dead code.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.source = _tool_source("visual_acceptance")
        cls.tree = ast.parse(cls.source)

    def _function(self, name: str):
        for node in ast.walk(self.tree):
            if isinstance(node, ast.FunctionDef) and node.name == name:
                return node
        raise AssertionError("no function named %s in the capture tool" % name)

    def test_the_lane_answers_both_checks_from_the_gate(self) -> None:
        step = self._function("step_arp_pair")
        gate_targets = set()
        for node in ast.walk(step):
            if not (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)
                    and isinstance(node.value.func, ast.Name)
                    and node.value.func.id == "transparent_hole_defects"):
                continue
            written = ast.get_source_segment(self.source, node.value) or ""
            self.assertIn("ARP_GROW_MAX_TRANSPARENT", written,
                          "a growth call that does not pass the pinned ceiling: %s" % written)
            for target in node.targets:
                if isinstance(target, ast.Name):
                    gate_targets.add(target.id)
        self.assertEqual(len(gate_targets), 2,
                         "the lane grades an armed arm and a shipped control, so it has to ask the "
                         "gate twice: %s" % sorted(gate_targets))
        clean_names = set()
        for node in ast.walk(step):
            if not (isinstance(node, ast.Assign) and isinstance(node.value, ast.UnaryOp)
                    and isinstance(node.value.op, ast.Not)
                    and isinstance(node.value.operand, ast.Name)
                    and node.value.operand.id in gate_targets):
                continue
            for target in node.targets:
                if isinstance(target, ast.Name):
                    clean_names.add(target.id)
        self.assertEqual(len(clean_names), 2,
                         "nothing in the step is the absence of a gate defect, so the check rows are "
                         "answering something else: %s" % sorted(gate_targets))
        for needle in (ARMED_NEEDLE, SHIPPED_NEEDLE):
            calls = [node for node in ast.walk(step)
                     if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                     and node.func.attr == "check" and node.args
                     and isinstance(node.args[0], ast.Constant)
                     and isinstance(node.args[0].value, str)
                     and needle in node.args[0].value]
            self.assertEqual(len(calls), 1, "the lane lost an alpha check row: %s" % needle)
            ok = calls[0].args[1]
            self.assertIsInstance(ok, ast.Name,
                                  "the %r check no longer answers the gate directly" % needle)
            self.assertIn(ok.id, clean_names,
                          "the %r check is driven by %s, which is not the alpha gate"
                          % (needle, getattr(ok, "id", "?")))
            drift = [kw for kw in calls[0].keywords if kw.arg == "drift"]
            self.assertTrue(drift and getattr(drift[0].value, "value", None) is True,
                            "the %r check is not recorded as drift: a failure of it would leave the "
                            "run on the broken-capture branch, which a reader cannot tell apart from "
                            "a crash" % needle)

    def test_run_derives_its_number_from_the_pinned_function(self) -> None:
        run = self._function("run")
        calls = [call for call in ast.walk(run) if isinstance(call, ast.Call)
                 and isinstance(call.func, ast.Name) and call.func.id == "checks_exit_code"]
        self.assertEqual(len(calls), 1,
                         "Capture.run no longer asks checks_exit_code, so the tail this file pins is "
                         "not the tail a run leaves by")
        written = ast.get_source_segment(self.source, run) or ""
        self.assertIn("EXIT_BASELINE_DRIFT", written,
                      "the run no longer prints the drift answer it returns")


class ChecksExitCodeTest(unittest.TestCase):
    """The tail of ``Capture.run`` on its own: three answers, and which failure earns which."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.va = _load("visual_acceptance")

    def _record(self, name: str, ok: bool, drift: bool):
        cap = _bare_capture(self.va)
        with contextlib.redirect_stdout(io.StringIO()) as held:
            self.va.Capture.check(cap, name, ok, "detail for " + name, drift=drift)
        return cap, held.getvalue()

    def test_a_failed_drift_check_answers_seven(self) -> None:
        cap, printed = self._record("13 " + ARMED_NEEDLE, False, True)
        self.assertIn("FAIL", printed, "a refusal that does not print as one is not a gate")
        self.assertEqual(self.va.checks_exit_code(cap.manifest["checks"],
                                                  cap.manifest["errors"]),
                         self.va.EXIT_BASELINE_DRIFT)
        self.assertNotEqual(self.va.EXIT_BASELINE_DRIFT, self.va.EXIT_OK)

    def test_a_clean_lane_answers_zero(self) -> None:
        cap, printed = self._record("13 " + ARMED_NEEDLE, True, True)
        self.assertIn("PASS", printed)
        self.assertEqual(self.va.checks_exit_code(cap.manifest["checks"],
                                                  cap.manifest["errors"]), self.va.EXIT_OK)

    def test_a_broken_capture_stays_six(self) -> None:
        """A non-drift failure, or a drift failure beside a recorded error, is not a moved picture."""
        cap, _printed = self._record("90 pixel baseline archived", False, False)
        self.assertEqual(self.va.checks_exit_code(cap.manifest["checks"],
                                                  cap.manifest["errors"]),
                         self.va.EXIT_CAPTURE_FAILED)
        drift, _other = self._record("13 " + ARMED_NEEDLE, False, True)
        drift.manifest["errors"] = [{"step": "12", "error": "raised RuntimeError"}]
        self.assertEqual(self.va.checks_exit_code(drift.manifest["checks"],
                                                  drift.manifest["errors"]),
                         self.va.EXIT_CAPTURE_FAILED)

    def test_no_checks_at_all_is_not_a_pass_this_function_invents(self) -> None:
        """The tail answers 0 for an empty list, and it is ``run`` that refuses to reach it blind.

        Pinned as a fact rather than hidden: a run that recorded no check has proved nothing, which is
        what ``--only`` of a filtered-out step does, and the manifest line a person reads carries the
        shot and step counts for exactly that reason.
        """
        self.assertEqual(self.va.checks_exit_code([], []), self.va.EXIT_OK)


if __name__ == "__main__":
    unittest.main()
