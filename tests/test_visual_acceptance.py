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

A fifth claim lives at the end of this file, and it is not a gate claim: the subject colour lane of
``tools/visual_acceptance.py`` -- ``subject_stats``, ``subject_verdict`` and ``Capture.chroma_lane`` --
is pinned there on synthetic PNGs, because that lane is the harness's only account of whether a frame
kept its material colour, and it ships deliberately advisory.  What is asserted is the advisory
contract as much as the arithmetic: a lane full of flagged frames leaves ``checks_exit_code`` at zero,
adds no check row, no ``missing`` row and no shot, and is reached from ``finish`` through a guard that
cannot decide anything.  Promoting it to a gate is a separate owner edit, and the pin that fails first
when somebody makes it silently is ``ChromaLaneAdvisoryTest``.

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



# ---------------------------------------------------------------------------
# the subject colour lane
# ---------------------------------------------------------------------------

#: The extent of every synthetic frame below.  43 200 texels, which is under
#: ``CHROMA_SAMPLE_CAP``, so the lane reads the whole picture instead of a stride of it: a fixture
#: the tool had to subsample would be pinning the subsampling rather than the colour.
LANE_W, LANE_H = 240, 180

#: The subject box the lane grades: 80x60 of those 43 200 texels, which is 11.1% of the frame, in the
#: middle of the graded mask band, so a verdict here is a colour finding rather than an artefact of
#: where the mask floors and ceiling sit.  ``LANE_WIDE`` is the same paint over a box three times the
#: size -- still inside that band, because a subject that fills two thirds of the frame is a frame the
#: lane has said it cannot grade, not a frame it graded wrong.
LANE_SUBJECT = (80, 60, 160, 120)
LANE_WIDE = (40, 40, 200, 130)

#: The four subjects, named by the two things the lane keeps apart: did the material albedo reach the
#: output, and was the subject lit at all.  The two dark arms are the same depth (luminance median 18
#: and 20) and the two lit arms the same lightness (151 and 158), so each pair differs in exactly one
#: of the two things the lane measures, and one of each pair is a breach while the other is not.
LANE_NEUTRAL_DARK = "neutral_dark"
LANE_NEUTRAL_LIT = "neutral_lit"
LANE_CHROMATIC_DARK = "chromatic_dark"
LANE_CHROMATIC_LIT = "chromatic_lit"
LANE_PALETTE_THIN = "palette_thin"
LANE_INK_ON_CHROMATIC = "ink_on_chromatic"
LANE_SWAMP = "swamp"
LANE_UNPAINTED = "unpainted"
LANE_FIXTURES = (LANE_NEUTRAL_DARK, LANE_NEUTRAL_LIT, LANE_CHROMATIC_DARK, LANE_CHROMATIC_LIT,
                 LANE_PALETTE_THIN, LANE_INK_ON_CHROMATIC, LANE_SWAMP, LANE_UNPAINTED)

#: The ARP-on reading the lane was written against, kept here so the synthetic cases aim at the defect
#: that shipped rather than at an invented one: colour gone (chroma median 6), light gone (luminance
#: median 16, 91% of the subject under the floor), palette down to 14 buckets, a mask that found
#: 4.7% of the frame, and a whole-frame ``max R - max B`` of four.  ``subject_verdict`` is handed this
#: dict directly, with no picture to reopen.
COLLAPSED_RECORD = {"rgb_zero_share": 0.0, "mask_share": 0.047, "chroma_median": 6.0,
                    "achromatic_share": 0.19105, "luminance_median": 16.42,
                    "luminance_below_floor_share": 0.910, "subject_buckets": 14}


def _lane_sky(warm: bool = False):
    """A backdrop with chroma in it and no hard edge: the ``(H, W, 3)`` field every fixture paints on.

    The lane derives its subject mask from each frame's *own* border ring, so a fixture needs a
    background a palette can explain -- and the background has to be colourful, because "the sky kept
    its colour and the tree did not" is half of what the collapse detector claims.  ``warm`` turns the
    ramp red-leaning, which is the other half of that test: the same subject under a different sky has
    to be graded the same way, because nothing in the lane is allowed to remember a sky colour.
    """
    import numpy as np

    ramp = np.linspace(0.0, 1.0, LANE_H)[:, None] * np.ones((1, LANE_W))
    base = 70.0 + 60.0 * ramp
    out = np.zeros((LANE_H, LANE_W, 3), dtype=np.uint8)
    for index, weight in enumerate((1.45, 0.80, 0.70) if warm else (0.72, 1.10, 1.45)):
        out[:, :, index] = np.rint(base * weight).clip(0, 255).astype(np.uint8)
    return out


def _lane_body(name: str, rows: int, cols: int):
    """The subject patch of one fixture as a ``(rows, cols, 3)`` array, by the failure it stands for.

    ``neutral_*`` is a six value grey band -- the channels wobble by two, so every texel is achromatic
    under ``CHROMA_SATURATION_EPSILON`` -- which is the albedo-free paint the defect rendered.
    ``chromatic_*`` moves each channel on its own grid, so its texels are saturated.  The last two are
    not lightness arms at all: ``palette_thin`` is six saturated stripes, colourful and nearly
    colourless at once, and ``ink_on_chromatic`` is the lit body with one texel in 28 pushed to pure
    white, which is what HUD text does to a whole-frame channel ceiling.  The extent is an argument
    because the mask case paints the same body twice, at two sizes.
    """
    import numpy as np

    y, x = np.mgrid[0:rows, 0:cols]
    wobble = (x * 3 + y * 5) % 6
    if name in (LANE_NEUTRAL_DARK, LANE_NEUTRAL_LIT):
        base = 15 if name == LANE_NEUTRAL_DARK else 148
        return np.stack([base + wobble, base + wobble + 1, base + wobble - 1],
                        axis=2).astype(np.uint8)
    if name == LANE_CHROMATIC_DARK:
        return np.stack([8 + (x * 5) % 10, 6 + (y * 3) % 10, 90 + ((x + y) * 7) % 120],
                        axis=2).astype(np.uint8)
    if name in (LANE_CHROMATIC_LIT, LANE_INK_ON_CHROMATIC):
        body = np.stack([112 + (x * 7) % 96, 110 + (y * 11) % 110, 88 + ((x + y) * 13) % 96],
                        axis=2).astype(np.uint8)
        if name == LANE_INK_ON_CHROMATIC:
            flat = body.reshape(-1, 3)
            flat[::28] = 255
        return body
    if name == LANE_PALETTE_THIN:
        palette = ((220, 40, 60), (60, 200, 70), (70, 90, 230), (230, 200, 40), (60, 190, 200),
                   (200, 90, 220))
        body = np.zeros((rows, cols, 3), dtype=np.uint8)
        for index, colour in enumerate(palette):
            body[:, index * cols // len(palette):(index + 1) * cols // len(palette)] = colour
        return body
    raise AssertionError("no such synthetic subject: %s" % name)


def _lane_array(name: str, warm: bool = False, box=None):
    """One whole fixture as the lane will decode it: ``(H, W, 4)``, alpha and all.

    ``LANE_SWAMP`` is the patterned field with no background to subtract -- every texel differs from
    its neighbour, so the border ring cannot explain the frame and the mask eats it -- and
    ``LANE_UNPAINTED`` is the texel no pass ever wrote, ``(0, 0, 0, 0)`` everywhere, which is the shape
    that DISPLAYS as white in a chat viewer and as mid grey once the lane flattens it.
    """
    import numpy as np

    if name == LANE_UNPAINTED:
        return np.zeros((LANE_H, LANE_W, 4), dtype=np.uint8)
    if name == LANE_SWAMP:
        y, x = np.mgrid[0:LANE_H, 0:LANE_W]
        rgb = np.stack([x * 7 % 200 + 30, y * 11 % 180 + 40, (x + y) * 5 % 210 + 20],
                       axis=2).astype(np.uint8)
        return np.dstack([rgb, np.full((LANE_H, LANE_W), 255, dtype=np.uint8)])
    rgb = _lane_sky(warm=warm)
    top, left, right, bottom = box or LANE_SUBJECT
    rgb[left:bottom, top:right] = _lane_body(name, bottom - left, right - top)
    return np.dstack([rgb, np.full((LANE_H, LANE_W), 255, dtype=np.uint8)])


def _lane_png(directory: str, name: str, tag: str = "", **kwargs) -> str:
    """Write one fixture into ``directory`` and answer its path, through PIL rather than by hand.

    ``tag`` exists so a case can hand the lane the same picture twice under two names, which is what a
    manifest does with an ARP pair and its growth frames, and what makes the frame count checkable.
    """
    from PIL import Image

    path = os.path.join(directory, "%s%s.png" % (name, ("_" + tag) if tag else ""))
    Image.fromarray(_lane_array(name, **kwargs), "RGBA").save(path)
    return path


class SubjectColourLaneTest(unittest.TestCase):
    """The lane's measurements on hand built frames, with no device, no monitor and no shipped asset.

    Every case is handed to the tool's own reader -- :func:`subject_stats` opens the PNG with PIL and
    derives the mask from the frame it was given -- so a threshold moved inside the tool moves the
    expectation here, which is the only way a pin like this means anything.  Nothing is asserted
    against a number this file computed by hand: the fixtures are built so that each verdict is
    unambiguous, and the verdict is what is read back.

    The eight frames are a set rather than eight examples of one thing.  Two are the same failure at two
    lightnesses, two are the same lightness at two albedos, and four are the ways a frame can be *not
    gradeable* instead of wrong: a mask that ate the picture, a palette gone thin, white ink that makes
    the whole-frame channel ceiling useless on its own, and a canvas nobody painted.
    """

    @classmethod
    def setUpClass(cls) -> None:
        import shutil
        import tempfile

        cls.va = _load("visual_acceptance")
        cls.dir = tempfile.mkdtemp(prefix="atree_chroma_lane_")
        cls.addClassCleanup(shutil.rmtree, cls.dir, True)

    def _stats(self, name: str, **kwargs) -> dict:
        tag = kwargs.pop("tag", "")
        return self.va.subject_stats(_lane_png(self.dir, name, tag=tag or name, **kwargs))

    def test_a_colourless_subject_that_is_also_dark_is_a_chroma_collapse(self) -> None:
        """The 2026-12-28 shape rebuilt, and it has to be named: no albedo and no light."""
        stats = self._stats(LANE_NEUTRAL_DARK)
        self.assertFalse(stats.get("error"), stats.get("error"))
        self.assertEqual(stats["verdict"], "CHROMA_COLLAPSE")
        self.assertIn(stats["verdict"], self.va.CHROMA_FLAGGED,
                      "the token a collapsed frame answers with is not in the flagged set, so a run "
                      "would print it and gate nothing")
        self.assertTrue(stats["chroma_collapse"])
        self.assertTrue(stats["dark_collapse"])
        self.assertLessEqual(stats["chroma_median"], self.va.CHROMA_NEUTRAL_MEDIAN)
        self.assertGreaterEqual(stats["achromatic_share"], self.va.CHROMA_NEUTRAL_ACHROMATIC_SHARE)
        self.assertLess(stats["luminance_median"], self.va.CHROMA_DARK_MEDIAN_LUMINANCE)
        self.assertGreaterEqual(stats["luminance_below_floor_share"], self.va.CHROMA_DARK_BELOW_SHARE)
        self.assertLess(stats["mask_share"], self.va.CHROMA_MASK_MAX_SHARE,
                        "this verdict arrived through the mask complaint, not the colour one")

    def test_a_colourful_subject_at_the_same_lightness_is_clean(self) -> None:
        """The other half of the lit pair: same lightness, albedo present, and no finding at all.

        This is the case that proves the collapse detector is not a brightness test wearing a colour
        name.  Both frames are far above the luminance floor and within a few units of each other, and
        only the chroma numbers disagree, so the disagreement is what moved the verdict.
        """
        dull = self._stats(LANE_NEUTRAL_LIT, tag="dull")
        alive = self._stats(LANE_CHROMATIC_LIT, tag="alive")
        self.assertLess(abs(dull["luminance_median"] - alive["luminance_median"]), 10.0,
                        "the fixtures stopped being an equivalent-luminance pair, so this case no "
                        "longer separates lightness from colour: %s against %s"
                        % (dull["luminance_median"], alive["luminance_median"]))
        self.assertGreater(alive["luminance_median"], self.va.CHROMA_LUMINANCE_FLOOR)
        self.assertEqual(alive["verdict"], "OK")
        self.assertNotIn(alive["verdict"], self.va.CHROMA_FLAGGED)
        self.assertFalse(alive["chroma_collapse"])
        self.assertFalse(alive["dark_collapse"])
        self.assertGreater(alive["chroma_median"], 2 * self.va.CHROMA_NEUTRAL_MEDIAN)
        self.assertLess(alive["achromatic_share"], self.va.CHROMA_NEUTRAL_ACHROMATIC_SHARE)
        self.assertEqual(dull["verdict"], "NEUTRAL_SUBJECT")

    def test_a_dark_subject_that_kept_its_colour_is_a_different_finding(self) -> None:
        """Deep and saturated is a lighting problem, and the token has to say so.

        Both dark frames are equally unlit -- the lane agrees, and both are flagged -- but only the grey
        one lost its albedo.  A reviewer sent to the shading stage because a shadowed tree was dark is
        the cost of merging the two tokens, which is why they are two fields and not one.
        """
        grey = self._stats(LANE_NEUTRAL_DARK, tag="grey")
        deep = self._stats(LANE_CHROMATIC_DARK, tag="deep")
        self.assertEqual(grey["verdict"], "CHROMA_COLLAPSE")
        self.assertEqual(deep["verdict"], "DARK_COLLAPSE")
        self.assertIn(deep["verdict"], self.va.CHROMA_FLAGGED)
        self.assertTrue(deep["dark_collapse"])
        self.assertFalse(deep["chroma_collapse"],
                         "a saturated subject was called colourless: chroma median %s"
                         % deep["chroma_median"])
        self.assertGreater(deep["chroma_median"], 2 * grey["chroma_median"])
        self.assertLess(abs(grey["luminance_median"] - deep["luminance_median"]), 8.0,
                        "the two dark fixtures are no longer the same depth, so they no longer tell "
                        "darkness apart from colourlessness")

    def test_a_colourless_subject_at_reading_light_is_a_finding_and_not_a_breach(self) -> None:
        """Colourless, bright, and deliberately not flagged: a grey panel is not the defect.

        The detector halves are exposed as fields precisely so this case can say what a single token
        cannot: the chroma evidence fired, the verdict stayed out of the flagged set, and the frame is
        listed among the ones to look at rather than among the failures.
        """
        stats = self._stats(LANE_NEUTRAL_LIT, tag="panel")
        self.assertTrue(stats["chroma_collapse"])
        self.assertFalse(stats["dark_collapse"])
        self.assertEqual(stats["verdict"], "NEUTRAL_SUBJECT")
        self.assertNotIn(stats["verdict"], self.va.CHROMA_FLAGGED,
                         "a bright grey subject is now a breach, which would make every panel in the "
                         "run red and get the whole lane ignored")
        self.assertIn(stats["verdict"], self.va.CHROMA_UNGRADED)

    def test_a_neutral_whole_frame_ceiling_is_printed_but_does_not_decide_alone(self) -> None:
        """Why ``max R - max B`` is a reported signal and not the gate.

        The defect's own headline number -- 201, 201, 197, a spread of four -- is what a frame with any
        pure white ink in it looks like, because white text makes the red and blue ceilings equal all by
        itself.  Roughly thirty of the shipped UI grabs would fail a gate built on that number, so the
        lane prints it and lets the *subject* decide.  This case is that reasoning pinned rather than
        asserted: same ceiling, colourful subject, clean verdict.
        """
        stats = self._stats(LANE_INK_ON_CHROMATIC, tag="ink")
        self.assertEqual(stats["channel_spread"], 0,
                         "the fixture no longer reproduces the neutral ceiling real white ink makes: "
                         "%s" % stats["channel_spread"])
        self.assertEqual(stats["max_rgb"], [255, 255, 255])
        self.assertGreater(stats["distinct_colours"], 2000)
        self.assertEqual(stats["verdict"], "OK",
                         "a colourful subject was flagged because HUD ink balanced two channels")
        self.assertIn("spread=+0", self.va.chroma_line("ink", stats))

    def test_a_subject_that_kept_hue_but_collapsed_its_palette_is_flagged(self) -> None:
        """Six saturated stripes: chromatic, lit, and not a render anyone would ship.

        The whole-frame colour count is the third row of evidence the defect carried (3693 down to
        1075).  This subject keeps its hue at every texel while losing everything between the bands, so
        it is the case the palette floor exists for -- and it is only reachable once colour and light
        have both passed, which is why it is a separate token.
        """
        alive = self._stats(LANE_CHROMATIC_LIT, tag="full")
        thin = self._stats(LANE_PALETTE_THIN, tag="thin")
        self.assertGreater(alive["subject_buckets"], self.va.CHROMA_PALETTE_FLOOR)
        self.assertLessEqual(thin["subject_buckets"], self.va.CHROMA_PALETTE_FLOOR)
        self.assertEqual(thin["verdict"], "PALETTE_COLLAPSE")
        self.assertIn(thin["verdict"], self.va.CHROMA_FLAGGED)
        self.assertFalse(thin["chroma_collapse"])
        self.assertFalse(thin["dark_collapse"])

    def test_the_subject_mask_is_derived_from_the_frames_own_background(self) -> None:
        """One paint, two skies and two subject sizes: the mask tracks the picture, not a colour.

        A mask built from a remembered sky colour would fail here in the quiet direction -- it would
        still print a tidy verdict for every shipped frame on the day the background changed, which is
        the exact class of hole this lane was written to close.
        """
        cool = self._stats(LANE_CHROMATIC_LIT, tag="cool")
        warm = self._stats(LANE_CHROMATIC_LIT, tag="warm", warm=True)
        wide = self._stats(LANE_CHROMATIC_LIT, tag="wide", box=LANE_WIDE)
        box = (LANE_SUBJECT[2] - LANE_SUBJECT[0]) * (LANE_SUBJECT[3] - LANE_SUBJECT[1])
        share = box / float(LANE_W * LANE_H)
        for name, stats, expected in (("blue sky", cool, share), ("red sky", warm, share),
                                      ("wide box", wide, ((LANE_WIDE[2] - LANE_WIDE[0])
                                                          * (LANE_WIDE[3] - LANE_WIDE[1]))
                                                          / float(LANE_W * LANE_H))):
            self.assertEqual(stats["verdict"], "OK", name)
            self.assertGreaterEqual(stats["mask_palette_cover"], 0.5,
                                    "%s: the border ring cannot explain itself as a background" % name)
            self.assertLess(abs(stats["mask_share"] - expected), 0.5 * expected,
                            "%s: the mask is %s of the frame, the painted subject is %s"
                            % (name, round(stats["mask_share"], 3), round(expected, 3)))
            self.assertGreater(stats["luminance_median"], 100.0,
                               "%s: the background leaked into the subject" % name)
        self.assertGreater(wide["mask_share"], 2.0 * cool["mask_share"],
                           "a subject three times the size measured the same mask, so the share is not "
                           "coming from the picture")

    def test_a_mask_that_ate_the_frame_reports_its_share_instead_of_a_verdict(self) -> None:
        """A frame the mask cannot separate is a finding about the mask, and it says how bad it was.

        The fixture is colourful and lit, so a lane that graded colour numbers alone would call it
        healthy.  The mask took the whole picture instead, and the lane answers with its share -- in the
        token, in the percentage on the same line, and in the record -- because "I could not see a
        subject" is not the same sentence as "the subject is fine".
        """
        stats = self._stats(LANE_SWAMP, tag="swamp")
        self.assertGreaterEqual(stats["mask_share"], self.va.CHROMA_MASK_MAX_SHARE)
        self.assertGreater(stats["chroma_median"], self.va.CHROMA_NEUTRAL_MEDIAN)
        self.assertEqual(stats["verdict"], "MASK_SWAMP")
        self.assertNotIn(stats["verdict"], self.va.CHROMA_FLAGGED)
        self.assertNotIn(stats["verdict"], ("OK", "UNMEASURED"))
        line = self.va.chroma_line("swamp", stats)
        self.assertIn("MASK_SWAMP", line)
        self.assertIn("the mask took", line)
        self.assertIn("%.1f%%" % (100.0 * stats["mask_share"]), line)

    def test_an_unpainted_frame_is_named_and_its_alpha_is_printed(self) -> None:
        """``RGBA(0, 0, 0, 0)`` means nothing was drawn, and this file refuses to read it as white.

        The lesson the defect taught twice: a viewer composites a transparent texel over white, so a
        frame that never got a picture looks healthy to an eye and bright to a naive reader.  The lane
        flattens over ``CHROMA_FLATTEN_GREY`` -- one colour here, and it is mid grey, not white -- and
        reports the raw alpha and RGB shares next to the verdict.
        """
        stats = self._stats(LANE_UNPAINTED, tag="blank")
        self.assertEqual(stats["alpha_zero_share"], 1.0)
        self.assertEqual(stats["rgb_zero_share"], 1.0)
        self.assertEqual(stats["alpha_zero_and_rgb_zero_share"], 1.0)
        self.assertEqual(stats["distinct_colours"], 1)
        self.assertEqual(stats["max_rgb"], [self.va.CHROMA_FLATTEN_GREY] * 3,
                         "a transparent frame was measured over white rather than over mid grey")
        self.assertEqual(stats["verdict"], "BLACK_FRAME")
        self.assertIn(stats["verdict"], self.va.CHROMA_FLAGGED)
        line = self.va.chroma_line("unpainted", stats)
        self.assertIn("BLACK_FRAME", line)
        self.assertIn("nothing was painted", line)

    def test_a_frame_that_cannot_be_opened_is_unmeasured_and_not_clean(self) -> None:
        """A path the run named and no pass wrote is reported as a gap, not as a zero.

        ``UNMEASURED`` sits outside the flagged set because it is a different complaint -- the harness
        failed to photograph -- and outside ``OK`` for the obvious reason: the alternative is a lane that
        passes the frames it cannot read.
        """
        stats = self.va.subject_stats(os.path.join(self.dir, "never_written.png"))
        self.assertTrue(stats.get("error"), stats)
        self.assertEqual(stats["verdict"], "UNMEASURED")
        self.assertNotIn(stats["verdict"], self.va.CHROMA_FLAGGED)
        self.assertNotEqual(stats["verdict"], "OK")
        self.assertIsNone(stats["chroma_collapse"])
        self.assertIsNone(stats["dark_collapse"])
        self.assertIn("UNMEASURED", self.va.chroma_line("gone", stats))


class SubjectVerdictVocabularyTest(unittest.TestCase):
    """The tokens, their precedence, and the fact that a stored record re-grades without any art.

    A vocabulary a run can emit and a reader cannot look up is a vocabulary that gets widened in place,
    so the set is pinned, the flagged half is pinned as a subset of it, and the order the verdicts are
    decided in is pinned by handing :func:`subject_verdict` records rather than pictures.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.va = _load("visual_acceptance")

    def test_the_vocabulary_is_closed_and_only_part_of_it_is_a_breach(self) -> None:
        tokens = self.va.CHROMA_VERDICTS
        self.assertEqual(len(tokens), len(set(tokens)), "a verdict token appears twice")
        for token in tokens:
            self.assertIsInstance(token, str)
            self.assertTrue(token.replace("_", "").isupper(),
                            "a verdict token is not an uppercase ASCII tag: %s" % token)
            self.assertEqual(token, token.encode("ascii", "strict").decode("ascii"))
        self.assertTrue(set(self.va.CHROMA_FLAGGED).issubset(set(tokens)),
                        "a flagged token is not in the published vocabulary")
        self.assertTrue(set(self.va.CHROMA_UNGRADED).issubset(set(tokens)))
        self.assertFalse(set(self.va.CHROMA_FLAGGED) & set(self.va.CHROMA_UNGRADED),
                         "a token is both a breach and something the lane cannot judge")
        self.assertIn("OK", tokens)
        self.assertNotIn("OK", self.va.CHROMA_FLAGGED)
        self.assertNotIn("OK", self.va.CHROMA_UNGRADED)
        for token in ("BLACK_FRAME", "CHROMA_COLLAPSE", "DARK_COLLAPSE", "PALETTE_COLLAPSE"):
            self.assertIn(token, self.va.CHROMA_FLAGGED)
        for token in ("MASK_SWAMP", "NO_SUBJECT", "UNMEASURED", "NEUTRAL_SUBJECT"):
            self.assertIn(token, self.va.CHROMA_UNGRADED)

    def test_the_record_from_the_real_defect_answers_chroma_collapse_without_a_picture(self) -> None:
        """The frame whose passing run this lane exists for, re-graded from its own numbers.

        These are the readings the shipped ``arp_on`` frame carries -- chroma median 6.0, achromatic
        share 0.19105, luminance median 16.42, 91% of the subject under the floor, 14 buckets over a
        4.7% mask -- so this is the run that passed being graded by the lane written after it, with no
        PNG reopened, which is what :func:`subject_verdict` being a separate function is for.
        """
        self.assertEqual(self.va.subject_verdict(dict(COLLAPSED_RECORD)), "CHROMA_COLLAPSE")
        self.assertEqual(self.va.subject_flags(COLLAPSED_RECORD), (True, True))
        healthy = dict(COLLAPSED_RECORD, chroma_median=63.0, achromatic_share=0.002,
                       luminance_median=169.9, luminance_below_floor_share=0.0,
                       subject_buckets=940)
        self.assertEqual(self.va.subject_verdict(healthy), "OK")
        self.assertEqual(self.va.subject_flags(healthy), (False, False))

    def test_the_precedence_answers_the_frame_problem_before_the_colour_numbers(self) -> None:
        """Nothing painted beats a mask that failed, which beats a mask too thin to grade.

        Each record below is *also* colourless, and also unlit, on purpose: the order is the claim that
        a reader is told which measurement they are looking at.  An all-black canvas graded from colour
        numbers would blame the shading stage for a file that was never written.
        """
        blank = dict(COLLAPSED_RECORD, rgb_zero_share=0.97, mask_share=0.9)
        self.assertEqual(self.va.subject_verdict(blank), "BLACK_FRAME")
        swamped = dict(COLLAPSED_RECORD, rgb_zero_share=0.0, mask_share=0.75)
        self.assertEqual(self.va.subject_verdict(swamped), "MASK_SWAMP")
        empty = dict(COLLAPSED_RECORD, rgb_zero_share=0.0, mask_share=0.001)
        self.assertEqual(self.va.subject_verdict(empty), "NO_SUBJECT")
        self.assertEqual(self.va.subject_verdict({"error": "no such file"}), "UNMEASURED")
        self.assertEqual(self.va.subject_verdict(None), "UNMEASURED")

    def test_a_record_carries_every_number_the_lane_reasons_with(self) -> None:
        """The manifest is the deliverable, so the fields the ceilings read have to be in it.

        A dropped field reads as a zero through the ``or 0.0`` defaults below, which is the quiet way a
        colour lane starts calling everything healthy, so the names are listed rather than sampled.  The
        line is checked in the same pass because it is the other half of the record's audience.
        """
        import shutil
        import tempfile

        required = ("file", "size", "pixels", "max_rgb", "min_rgb", "channel_spread",
                    "distinct_colours", "colour_buckets", "alpha_zero_share", "rgb_zero_share",
                    "alpha_zero_and_rgb_zero_share", "mask_share", "mask_palette_cover",
                    "subject_pixels", "sampled", "sample_stride", "chroma_median", "chroma_p95",
                    "achromatic_share", "luminance_median", "luminance_p05",
                    "luminance_below_floor_share", "warm_share", "subject_distinct_colours",
                    "subject_buckets", "chroma_collapse", "dark_collapse", "verdict")
        directory = tempfile.mkdtemp(prefix="atree_chroma_fields_")
        try:
            stats = self.va.subject_stats(_lane_png(directory, LANE_CHROMATIC_LIT, tag="fields"))
        finally:
            shutil.rmtree(directory, ignore_errors=True)
        self.assertEqual([key for key in required if key not in stats], [],
                         "the record lost its fields: %s" % [key for key in required
                                                             if key not in stats])
        self.assertEqual(stats["verdict"], self.va.subject_verdict(stats),
                         "the stored verdict and a re-grade of the stored numbers disagree")
        self.assertEqual(stats["pixels"], LANE_W * LANE_H)
        self.assertEqual(stats["size"], [LANE_W, LANE_H])
        self.assertEqual(stats["sample_stride"], 1, "a whole-frame fixture should not be strided")
        line = self.va.chroma_line("fields", stats)
        self.assertEqual(line, line.encode("ascii", "strict").decode("ascii"))
        for needle in ("mask=", "chroma=", "achro=", "lum=", "below=", "spread=", "colours=",
                       "alpha=", "black="):
            self.assertIn(needle, line, "the table lost a column: %s" % needle)


class ChromaLaneAdvisoryTest(unittest.TestCase):
    """The lane as a method: what it prints, what it writes, and the exit code it must not move.

    The advisory half is the part a reader would otherwise take on faith from a comment, so it is
    checked twice over -- once by running :meth:`Capture.chroma_lane` over hand built frames and asking
    the real ``checks_exit_code`` what a run would answer, and once from the parse tree of the tool,
    which is where a stray ``self.check`` or a new step number would show up.
    """

    @classmethod
    def setUpClass(cls) -> None:
        import shutil
        import tempfile

        cls.va = _load("visual_acceptance")
        cls.source = _tool_source("visual_acceptance")
        cls.tree = ast.parse(cls.source)
        cls.dir = tempfile.mkdtemp(prefix="atree_chroma_advisory_")
        cls.addClassCleanup(shutil.rmtree, cls.dir, True)

    def _manifest(self, shots: list, extra: dict) -> dict:
        """A manifest in the shape ``finish`` hands the lane: shots, an ARP pair, growth frames.

        Only the paths matter to the lane, and every path here is a file this case wrote, so the table
        is a real one rather than a stand-in: a ``shot`` row carries the ``id`` the capture line printed
        and the ``png`` the picture landed at, and the growth rows carry theirs for the same reason.
        """
        return {"shots": shots, "checks": [], "warnings": [], "errors": [], "missing": [],
                "arp_pair": extra, "budget": {"exceeded": False}}

    def _run(self, manifest: dict) -> tuple:
        cap = _bare_capture(self.va)
        cap.manifest = manifest
        with contextlib.redirect_stdout(io.StringIO()) as held:
            block = self.va.Capture.chroma_lane(cap)
        return block, held.getvalue()

    def _function(self, name: str):
        for node in ast.walk(self.tree):
            if isinstance(node, ast.FunctionDef) and node.name == name:
                return node
        raise AssertionError("no function named %s in the capture tool" % name)

    def test_the_lane_grades_every_frame_the_manifest_names_and_adds_no_shot(self) -> None:
        """The enumeration comes out of the manifest, so the shot table cannot grow under it.

        ``shots 66 ok / 0 failed / 0 blocked`` is the number the run is judged on and the pixel archive
        is keyed by, which is why the lane walks the manifest for PNG paths instead of registering a step
        or borrowing a shot -- and why the frames it grades include the ARP pair and the growth arms,
        which were never shots at all.
        """
        shots = [{"id": "01_%s" % LANE_NEUTRAL_DARK, "png": _lane_png(self.dir, LANE_NEUTRAL_DARK,
                                                                     tag="shot"), "ok": True},
                 {"id": "02_%s" % LANE_CHROMATIC_LIT, "png": _lane_png(self.dir, LANE_CHROMATIC_LIT,
                                                                       tag="shot"), "ok": True}]
        extra = {"off": {"png": _lane_png(self.dir, LANE_CHROMATIC_LIT, tag="off")},
                 "on": {"png": _lane_png(self.dir, LANE_NEUTRAL_DARK, tag="on")},
                 "reference": {"png": _lane_png(self.dir, LANE_CHROMATIC_LIT, tag="reference")},
                 "grow": {"frames": {
                     "armed_base": dict(self.va.transparent_texels(
                         _lane_png(self.dir, LANE_NEUTRAL_DARK, tag="armed")),
                         png=_lane_png(self.dir, LANE_NEUTRAL_DARK, tag="armed")),
                     "shipped_base": dict(self.va.transparent_texels(
                         _lane_png(self.dir, LANE_CHROMATIC_LIT, tag="shipped")),
                         png=_lane_png(self.dir, LANE_CHROMATIC_LIT, tag="shipped"))}}}
        manifest = self._manifest(shots, extra)
        block, printed = self._run(manifest)
        self.assertEqual(len(manifest["shots"]), 2, "the lane added a shot to the table")
        self.assertNotIn("shots", block)
        self.assertEqual(block["frames"], 7,
                         "the lane graded %d frames: 2 shots, the 3 ARP pair members and the 2 growth "
                         "arms" % block["frames"])
        self.assertEqual(len(block["subject_stats"]), block["frames"])
        self.assertEqual(sum(block["verdicts"].values()), block["frames"],
                         "a frame was measured and not counted")
        labels = sorted(row["label"] for row in block["subject_stats"])
        joined = " ".join(labels)
        self.assertIn("shots.01_%s" % LANE_NEUTRAL_DARK, joined,
                      "a shot lost the id the capture table printed for it: %s" % labels)
        self.assertIn("arp_pair.on", joined)
        self.assertIn("arp_pair.grow.frames.armed_base", joined,
                      "the growth frames carry no path of their own, so the frame the armed bypass "
                      "leaves unpainted is the one frame the lane cannot grade")
        self.assertEqual(block["verdicts"]["CHROMA_COLLAPSE"], 3,
                         "the collapsed shot, the ARP-on frame and its armed growth arm are three "
                         "views of one defect and all three have to answer: %s" % block["verdicts"])
        self.assertIn("chroma tally", printed)

    def test_a_lane_full_of_breaches_still_leaves_the_exit_answer_alone(self) -> None:
        """The claim the whole design rests on, checked against the function that produces the code.

        Four of the eight fixtures below are flagged, which is more colour loss than a healthy run has
        ever reported, and the number ``Capture.run`` returns from is the one it would have returned
        with the lane deleted: the gate strings are the harness's only voice, and a second voice that
        could shout would have got this one muted instead of read.
        """
        shots = [{"id": "%02d_%s" % (index + 1, name), "png": _lane_png(self.dir, name, tag="all"),
                  "ok": True} for index, name in enumerate(LANE_FIXTURES)]
        manifest = self._manifest(shots, {})
        block, _printed = self._run(manifest)
        self.assertGreaterEqual(block["flagged_count"], 4,
                                "the flagged set moved without this file: %s" % block["flagged"])
        self.assertEqual([row["verdict"] for row in block["flagged"]].count("CHROMA_COLLAPSE"), 1)
        self.assertFalse(block["ok"])
        self.assertEqual(manifest["checks"], [], "the lane recorded a check row, so it is a gate")
        self.assertEqual(manifest["errors"], [])
        self.assertEqual(manifest["missing"], [])
        self.assertEqual(self.va.checks_exit_code(manifest["checks"], manifest["errors"]),
                         self.va.EXIT_OK,
                         "a colour finding moved the exit code, which is the one thing this lane was "
                         "promised it would not do")
        self.assertEqual(block["role"], "advisory")
        for ceiling in ("neutral_median_chroma", "luminance_floor", "mask_max_share",
                        "palette_floor", "black_frame_share", "sample_cap"):
            self.assertIn(ceiling, block["ceilings"],
                          "the manifest no longer carries the number the verdict used, so a widened "
                          "ceiling would be invisible: %s" % ceiling)

    def test_the_refusal_is_printed_where_a_person_scans_a_table(self) -> None:
        """The verdict is the output, not a footnote in the JSON: header, line, tally, offenders.

        The harness passed with a black tree on screen because the colour answer lived nowhere a reader
        of the console would look, so the lane says it three times over -- once per frame, once as a
        tally, once naming the offenders -- and says what it is each time.
        """
        shots = [{"id": "01_%s" % LANE_NEUTRAL_DARK, "png": _lane_png(self.dir, LANE_NEUTRAL_DARK,
                                                                     tag="print"), "ok": True},
                 {"id": "02_%s" % LANE_SWAMP, "png": _lane_png(self.dir, LANE_SWAMP,
                                                               tag="print"), "ok": True}]
        block, printed = self._run(self._manifest(shots, {}))
        self.assertIn("subject colour lane", printed)
        self.assertIn("it does not gate", printed)
        self.assertIn("advisory", printed)
        self.assertIn("chroma tally", printed)
        self.assertIn("CHROMA_COLLAPSE", printed)
        self.assertIn("MASK_SWAMP", printed)
        flagged = [line for line in printed.splitlines() if "FLAGGED" in line]
        self.assertTrue(flagged, "the offenders were never named on the console")
        self.assertIn("frame(s) lost colour or light", flagged[0])
        self.assertIn(LANE_NEUTRAL_DARK, flagged[0])
        self.assertIn("no check row was written", "\n".join(flagged),
                      "an advisory lane that does not say so reads as an unfinished gate")

    def test_a_frame_the_lane_cannot_read_is_counted_rather_than_dropped(self) -> None:
        """A manifest that names a picture no pass wrote is reported, and the run goes on.

        This is what a truncated write or an expired budget leaves behind, and the lane meets it with an
        ``UNMEASURED`` row in the table rather than a traceback at the end of a forty minute sitting.
        """
        shots = [{"id": "01_%s" % LANE_CHROMATIC_LIT,
                  "png": _lane_png(self.dir, LANE_CHROMATIC_LIT, tag="readable"), "ok": True},
                 {"id": "99_truncated_write", "ok": True,
                  "png": os.path.join(self.dir, "absent.png")}]
        block, printed = self._run(self._manifest(shots, {}))
        self.assertEqual(block["frames"], 2)
        self.assertEqual(block["verdicts"]["UNMEASURED"], 1)
        self.assertIn("99_truncated_write", " ".join(row["label"] for row in block["ungraded"]))
        self.assertIn("UNMEASURED", printed)
        self.assertEqual(block["flagged"], [], "an unreadable frame is not a colour finding")
        self.assertTrue(block["ok"])

    def test_the_lane_is_called_from_finish_inside_a_wrap_that_cannot_decide(self) -> None:
        """Wiring, from the parse tree: one call, guarded, and before the shot tally is taken."""
        finish = self._function("finish")
        calls = [node for node in ast.walk(finish) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Attribute) and node.func.attr == "chroma_lane"]
        self.assertEqual(len(calls), 1, "finish does not run the lane exactly once: %d" % len(calls))
        guarded = [node for node in ast.walk(finish) if isinstance(node, ast.Try)
                   and any(call in ast.walk(node) for call in calls)]
        self.assertEqual(len(guarded), 1,
                         "the lane is not wrapped, so a frame it cannot open would end the run")
        self.assertTrue(guarded[0].handlers, "the guard has no handler")
        handled = ast.get_source_segment(self.source, guarded[0].handlers[0]) or ""
        self.assertIn("chroma lane did not run", handled,
                      "a lane that fails silently is the failure mode this whole file exists to keep")
        body = list(finish.body)
        tally = [index for index, node in enumerate(body) if isinstance(node, ast.Assign)
                 and any(isinstance(target, ast.Name) and target.id == "ok_shots"
                         for target in node.targets)]
        self.assertEqual(len(tally), 1, "the shot tally is not where the tool says it is")
        self.assertLess(body.index(guarded[0]), tally[0],
                        "the lane runs after the shot tally, so a frame it measured would not be a "
                        "frame the printed table counted")

    def test_the_lane_itself_records_nothing_that_gates(self) -> None:
        """The method body read back: it prints, it writes one manifest key, and it stops there.

        ``check``, ``missing`` and ``errors`` are what move an exit code in this tool, so the absence of
        all three inside the lane is the promotion boundary: adding one ``self.check`` call over
        ``block["flagged"]`` is the deliberate owner step the tool's block comment describes, and it
        fails this case first.
        """
        lane = self._function("chroma_lane")
        touched = sorted(set(node.attr for node in ast.walk(lane) if isinstance(node, ast.Attribute)
                             and node.attr in ("check", "missing", "fatal", "record_shot", "shot")))
        self.assertEqual(touched, [],
                         "the advisory lane now gates something: %s" % touched)
        written = ast.get_source_segment(self.source, lane) or ""
        self.assertIn('self.manifest["chroma_lane"]', written)
        self.assertEqual(written, written.encode("ascii", "strict").decode("ascii"),
                         "the lane emits a non-ASCII string, which the tool's own console rule forbids")
        steps = [node for node in ast.walk(self.tree) if isinstance(node, ast.Assign)
                 and any(isinstance(target, ast.Name) and target.id == "STEPS"
                         for target in node.targets)]
        self.assertEqual(len(steps), 1, "the step table is no longer one assignment")
        listed = ast.get_source_segment(self.source, steps[0].value) or ""
        self.assertNotIn("chroma", listed,
                         "the lane became a step, which renumbers every shot after it and the pixel "
                         "archive keys with them")
        run = ast.get_source_segment(self.source, self._function("run")) or ""
        self.assertIn("checks_exit_code", run,
                      "the run no longer derives its number from the checks, so the immunity asserted "
                      "above is not the immunity the tool has")

if __name__ == "__main__":
    unittest.main()
