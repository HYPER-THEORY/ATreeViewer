"""Does :mod:`tools.arp_visual_check` grade a picture correctly, without ever drawing one?

The tool is the wave's instrument: PNGs, 3x crops, side-by-side sheets, and the numbers that turn a
reviewer's "that looks soft" into a column. This suite pins the INSTRUMENT, and it does so with no
device, no asset and no child process, for three reasons the repository already has rules for:

* ``tests/test_static_checks.py`` forbids a test module from importing or spawning ``tools/**``, so
  the tool is loaded by file path the way ``tests/test_gpu_frame_time.py`` loads its own subject,
  which is the shape that rule already accepts;
* the self test runs inside a wall clock budget under ``QT_QPA_PLATFORM=offscreen``, and one real
  sweep costs ten seconds and twenty-eight PNGs. Every function under test here is pure over a
  numpy array, so the whole suite costs milliseconds and runs on a machine with no card at all;
* a threshold asserted against a live frame would go red on another GPU. The floors
  (``MIN_EDGE_RATIO``, ``MAX_ALPHA0_FRACTION``, ``TEMPORAL_EPSILON``) are therefore asserted as
  POLICIES over synthetic frames whose sharpness, alpha, silhouette and motion are known by
  construction: this file proves the tool SEES a blur, not that the shipped pipeline has one.

What is pinned:

1. the eight exit codes are distinct numbers, and the ones the refusal prose names exist;
2. :func:`edge_energy` falls when a frame is blurred, scales with contrast, and does not move when
   only the silhouette does -- the exact property the ARP blur violated;
3. :func:`black_fraction`, :func:`alpha_zero_fraction` (``None`` for a buffer with no alpha to ask
   about, never 0.0), :func:`mean_rgb` and :func:`distinct_colors` answer the question each is quoted
   for, including the packed-int64 unique path and the fallback that beats a lane collision;
4. :func:`mean_abs_difference` is 0 for a frame against itself and refuses a shape mismatch instead
   of broadcasting a wrong number, and :func:`silhouette_mismatch` returns the XOR share of two
   masks it can be worked out by hand;
5. :func:`crop_box` keeps a subject's own box, shrinks an over-cap box to the cap WITHOUT leaving
   the frame and centred on the subject rather than on the frame, and answers an empty mask with a
   note instead of a zero-sized crop; :func:`upscale_nearest` replicates pixels exactly (a
   magnification that invented mid-edge pixels would erase the artifact the crop exists to show)
   and lowers its factor rather than widening the box; :func:`side_by_side` captions two halves in a
   band ABOVE the pixels and pads rather than rescales a height mismatch;
6. :func:`temporal_table` finds the settling frame of a decaying series, reports ``None`` for one
   that never quiets, honours its window rule, and says so in one ASCII line either way;
7. :func:`zoom_steps` is the step COUNT ``OrbitCamera.zoom`` actually implements (one step is a 0.9
   distance factor, not the number typed), including the negative direction and the clamp, and
   :func:`fit_report` describes the pose the loop STOPPED AT rather than the one it last measured;
8. :func:`state_of` pins ``enable`` to the state's own ARP mode -- the bug that voided an entire
   baseline column -- and :func:`inert_requests` asks the parameter table, not this file, which keys
   a frame will not read, in both directions (``--set`` under ``--arp off``, and a gated key under
   ``--arp on`` such as ``shadow.blocker`` while ``shadow.mode`` is pcf) and stays quiet for a key
   the state itself switches on;
9. :func:`pixel_defects` and :func:`threshold_violations` stay separate: an unreviewable frame is a
   defect and contributes NOTHING to the threshold verdict, while a reviewable frame that breaches a
   ceiling is a violation. Pinned along with it: the silhouette ceiling's exemption for a state that
   was ASKED to change, its bite on one that was not, the lever floor that catches a switch which
   moved no pixel, and the byte-identical guard that catches a state which is a copy;
10. the printed table has one column per header and prints ``None`` as nothing, so a missing lane
    cannot read as a zero;
11. the preset grid is self-consistent against the parameter table: every key it names exists and
    every value coerces, no preset asks for a key its own state leaves inert, exactly one state is
    the ARP-off reference, every keyed state has a baseline of the same arm and node set, and the two
    states exempted from the silhouette ceiling are the two whose whole point is a different frame;
12. the CLI refuses before it costs anything: an unknown state, a key the table does not have, a
    value it rejects, a ``--set`` under ``--arp off``, a ``--compare`` naming a state the run will
    not capture, an out-of-range ``--size`` and a missing asset each leave by their own code with
    exactly one ASCII line and no output directory. None of them reach a device.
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
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import numpy as np  # noqa: E402

from atreeviewer.render import background as bg  # noqa: E402
from tests import harness  # noqa: E402


def _load_tool():
    """Load ``tools/arp_visual_check.py`` by file path, the way the frame-time suite loads its own.

    Loading by path keeps this inside the boundary ``tests/test_static_checks.py`` keeps: nothing is
    imported from a ``tools`` package and no subprocess is spawned, so the module under test is the
    file a person actually runs, and the suite still costs no device and no seconds.
    """
    path = os.path.join(ROOT, "tools", "arp_visual_check.py")
    spec = importlib.util.spec_from_file_location("arp_visual_check", path)
    if spec is None or spec.loader is None:
        raise AssertionError("could not load %s" % path.replace("\\", "/"))
    module = importlib.util.module_from_spec(spec)
    sys.modules["arp_visual_check"] = module
    spec.loader.exec_module(module)
    return module


TOOL = _load_tool()

#: Every ``:data:`EXIT_*``` the docstring points at, so prose and constants cannot drift apart.
_DOC_CODES = re.compile(r":data:`(EXIT_[A-Z0-9_]+)`")


def _exit_code_paragraph(doc):
    """The "Exit codes:" sentence, which is wrapped over three lines in the module docstring."""
    lines = str(doc or "").splitlines()
    for index, text in enumerate(lines):
        if text.startswith("Exit codes:"):
            tail = []
            for chunk in lines[index:]:
                if not chunk.strip():
                    break
                tail.append(chunk)
            return " ".join(tail)
    return ""


def _quiet_main(argv):
    """Run the tool's ``main`` with its report captured, so a refusal test stays quiet."""
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
        code = TOOL.main(list(argv))
    return code, buffer.getvalue()


def _background(height, width):
    """A frame that IS the contract gradient, so its foreground mask is empty by construction.

    Built from the same call :func:`tests.harness._foreground_mask` makes, with the same identity
    camera, so "background" here means what the shipped coverage assertion means and not what this
    file guesses it means.
    """
    base = np.round(np.asarray(bg.expected_bytes(height, width))).astype(np.uint8)
    return np.dstack([base, np.full((height, width), 255, np.uint8)])


def _painted(height, width, box, colour=(250, 240, 245)):
    """A background frame with one rectangle of a colour the gradient never reaches."""
    frame = _background(height, width)
    x0, y0, x1, y1 = box
    frame[y0:y1, x0:x1, :3] = np.asarray(colour, np.uint8)
    return frame


def _checker(side, cell, dark=0, light=255):
    """A hard-edged pattern: every step is one pixel, so its edge energy is the sharpest available."""
    axis = np.arange(side) // max(1, int(cell)) % 2
    grid = np.bitwise_xor(axis[:, None], axis[None, :]).astype(np.uint8)
    rgb = np.where(grid, light, dark).astype(np.uint8)
    return np.dstack([rgb[:, :, None]] * 3 + [np.full((side, side), 255, np.uint8)])


def _blurred(side, cell):
    """The same pattern through a 3x3 box filter: the steps stop being steps."""
    source = _checker(side, cell).astype(np.float64)[:, :, :3]
    pad = np.pad(source, ((1, 1), (1, 1), (0, 0)), mode="reflect")
    out = np.zeros_like(source)
    for dy in range(3):
        for dx in range(3):
            out += pad[dy:dy + side, dx:dx + side, :] / 9.0
    return np.dstack([np.round(out).astype(np.uint8), np.full((side, side), 255, np.uint8)])


class ExitCodeContractTest(unittest.TestCase):
    """The codes are the tool's API to the coordinator, so they are pinned as a set."""

    def test_the_codes_are_distinct_and_the_prose_lists_every_one(self) -> None:
        codes = {"EXIT_OK": TOOL.EXIT_OK, "EXIT_USAGE": TOOL.EXIT_USAGE,
                 "EXIT_INTERNAL": TOOL.EXIT_INTERNAL, "EXIT_NO_DEVICE": TOOL.EXIT_NO_DEVICE,
                 "EXIT_NO_ASSET": TOOL.EXIT_NO_ASSET, "EXIT_STATE_IGNORED": TOOL.EXIT_STATE_IGNORED,
                 "EXIT_CHECK_FAILED": TOOL.EXIT_CHECK_FAILED,
                 "EXIT_CAPTURE_FAILED": TOOL.EXIT_CAPTURE_FAILED}
        self.assertEqual(sorted(codes.values()), list(range(8)),
                         "eight refusal modes have to be eight different numbers: %s" % codes)
        self.assertEqual(codes["EXIT_OK"], 0)
        paragraph = _exit_code_paragraph(TOOL.__doc__)
        for name, value in codes.items():
            self.assertIn("``%d``" % value, paragraph,
                          "%s = %d is not in the paragraph a caller reads" % (name, value))
        for name in set(_DOC_CODES.findall(TOOL.__doc__)):
            self.assertIn(name, codes, "the prose names %s, which is not a code this file exports"
                          % name)

    def test_the_ceilings_are_the_ones_the_repository_already_owns(self) -> None:
        """No invented thresholds: alpha-0 and the minimum coverage are the shipped tools' numbers."""
        self.assertEqual(TOOL.MAX_ALPHA0_FRACTION, 0.001)
        self.assertEqual(TOOL.MIN_COVERAGE_FRACTION, 0.001)
        self.assertEqual(TOOL.DEFAULT_SIZE, "1280x720")
        self.assertLess(TOOL.MIN_EDGE_RATIO, 1.0)
        self.assertGreater(TOOL.MIN_EDGE_RATIO, 0.5,
                           "a floor at one half passes the picture that has exactly half the detail")
        self.assertLess(TOOL.MAX_BLACK_FRACTION, 1.0)
        self.assertGreaterEqual(TOOL.CROP_FACTOR, 2)
        self.assertLessEqual(TOOL.CROP_FACTOR, 4)


class EdgeEnergyTest(unittest.TestCase):
    """The column the ARP blur was caught by, and the properties that make it that column."""

    def test_a_blur_loses_edge_energy_and_keeps_its_mean(self) -> None:
        sharp = _checker(64, 2)
        soft = _blurred(64, 2)
        self.assertGreater(TOOL.edge_energy(sharp), TOOL.edge_energy(soft) * 2.0,
                           "the measure cannot see a box blur of a two pixel step")
        self.assertLess(abs(float(np.mean(sharp[:, :, :3])) - float(np.mean(soft[:, :, :3]))), 1.0,
                         "a blur that also changed the brightness would let 'darker' masquerade as "
                         "'softer' in the table")

    def test_lower_contrast_at_the_same_shape_scores_lower(self) -> None:
        """The ARP picture is not merely blurred, it is washed out, and this lane sees that too."""
        hard = _checker(64, 4, dark=0, light=255)
        washed = _checker(64, 4, dark=90, light=165)
        self.assertGreater(TOOL.edge_energy(hard), TOOL.edge_energy(washed) * 2.0)
        self.assertEqual(hard.shape, washed.shape)

    def test_halving_every_byte_halves_the_gradient_and_nothing_more(self) -> None:
        """Linearity, because ``ratio`` is a quotient a reviewer is invited to check by eye.

        A darker picture with the same structure is a shading change, and ARP on is both darker and
        softer; only the second half of that sentence may be read out of the ``edge`` column.
        """
        base = _checker(64, 4)
        dim = base.copy()
        dim[:, :, :3] = (dim[:, :, :3].astype(np.float64) * 0.5).astype(np.uint8)
        ratio = TOOL.edge_energy(dim) / TOOL.edge_energy(base)
        self.assertLess(ratio, 0.53, ratio)
        self.assertGreater(ratio, 0.45, ratio)

    def test_a_flat_frame_has_no_edges_at_all(self) -> None:
        flat = np.zeros((8, 8, 4), np.uint8)
        flat[:, :, 3] = 255
        self.assertEqual(TOOL.edge_energy(flat), 0.0)
        self.assertEqual(TOOL.edge_energy(np.zeros((1, 1, 4), np.uint8)), 0.0,
                         "a one pixel frame has no neighbour to differ from")
        self.assertEqual(TOOL.edge_energy(np.zeros((1, 64, 4), np.uint8)), 0.0,
                         "and a one row frame has no vertical neighbour")

    def test_the_average_is_over_channels_not_a_sum_across_them(self) -> None:
        """A greener picture must not read as a sharper one, which is why the lane is a mean."""
        grey = np.zeros((8, 8, 4), np.uint8)
        grey[:, :, 4 // 4] = 255
        grey[:, :, 1] = 255
        grey[:, :, 3] = 255
        red = np.zeros((8, 8, 4), np.uint8)
        red[:, :, 0] = 255
        red[:, :, 3] = 255
        self.assertAlmostEqual(TOOL.edge_energy(grey), TOOL.edge_energy(red), places=4)


class PixelCountTest(unittest.TestCase):
    """The count columns, including the two that must never be confused with each other."""

    def test_black_fraction_counts_only_pixels_with_no_light_at_all(self) -> None:
        frame = np.full((4, 4, 4), 200, np.uint8)
        frame[0, 0] = (7, 7, 7, 255)
        frame[1, 1] = (8, 8, 8, 255)
        frame[2, 2] = (200, 4, 4, 255)
        self.assertEqual(TOOL.black_fraction(frame), 0.0625,
                         "8 is the floor so it is not black, and a bright red pixel is not black "
                         "either, which is what the max over channels is for")
        self.assertEqual(TOOL.black_fraction(np.zeros((2, 2, 3), np.uint8)), 1.0)

    def test_alpha_zero_fraction_answers_none_when_there_is_no_alpha_to_ask_about(self) -> None:
        rgb = np.zeros((4, 4, 3), np.uint8)
        self.assertIsNone(TOOL.alpha_zero_fraction(rgb),
                         "a three channel buffer was not measured, and 0.0 would sell it as clean")
        self.assertIsNone(TOOL.alpha_zero_count(rgb))
        frame = np.ones((2, 2, 4), np.uint8) * 200
        frame[0, 0, 3] = 0
        self.assertEqual(TOOL.alpha_zero_fraction(frame), 0.25)
        self.assertEqual(TOOL.alpha_zero_count(frame), 1)

    def test_mean_rgb_is_per_channel(self) -> None:
        frame = np.zeros((2, 2, 4), np.uint8)
        frame[:, :, 0] = 100
        frame[:, :, 1] = 50
        frame[:, :, 2] = 25
        self.assertEqual(TOOL.mean_rgb(frame), [100.0, 50.0, 25.0])
        self.assertEqual(len(TOOL.mean_rgb(_background(16, 16))), 3)

    def test_distinct_colors_sees_a_flat_fill_and_ignores_a_dither(self) -> None:
        flat = np.zeros((8, 8, 4), np.uint8)
        flat[:, :, 3] = 255
        self.assertEqual(TOOL.distinct_colors(flat), 1, "one flat fill is the shape of a dead pass")
        gradient = np.tile(np.arange(8, dtype=np.uint8)[None, :, None], (8, 1, 3))
        frame = np.dstack([gradient, np.full((8, 8), 255, np.uint8)])
        self.assertEqual(TOOL.distinct_colors(frame, quantize=16), 1,
                         "eight bytes of red are one 16-wide bin, which is the point of quantizing")
        self.assertEqual(TOOL.distinct_colors(frame, quantize=1), 8)
        self.assertEqual(TOOL.distinct_colors(_background(64, 96)) > 3, True,
                         "the contract ramp is a dithered gradient, so a report that calls the sky "
                         "one colour is lying about the frame")

    def test_distinct_colors_falls_back_before_a_wide_lane_collides(self) -> None:
        """The pack assumes 16 bits per channel; past that it takes the row-wise sort instead."""
        wide = np.zeros((4, 4, 3), np.int64)
        wide[:2] = (70000, 0, 0)      # 70000 mod 65536 == 4464
        wide[2:] = (4464, 0, 0)
        self.assertEqual(TOOL.distinct_colors(wide, quantize=1), 2,
                         "a 16 bit pack of these two colours is the same key, and one bin for two "
                         "colours is a frame reported as flat")

    def test_mean_abs_difference_is_zero_for_itself_and_refuses_a_shape_change(self) -> None:
        frame = _painted(16, 16, (2, 2, 6, 6))
        self.assertEqual(TOOL.mean_abs_difference(frame, frame), 0.0)
        with self.assertRaises(ValueError):
            TOOL.mean_abs_difference(frame, frame[:, :8, :])

    def test_mean_abs_difference_counts_every_channel(self) -> None:
        a = np.zeros((4, 4, 3), np.uint8)
        b = np.zeros((4, 4, 3), np.uint8)
        b[:, :, 0] = 30
        b[:, :, 1] = 6
        self.assertEqual(TOOL.mean_abs_difference(a, b), 12.0,
                         "(30 + 6 + 0) / 3 per channel per pixel, the unit the temporal rows quote")


class SilhouetteTest(unittest.TestCase):
    """The pair column, which is how "did the picture move" and "did it only darken" separate."""

    def test_silhouette_mismatch_is_the_xor_share(self) -> None:
        left = _painted(20, 20, (0, 0, 10, 10))
        right = _painted(20, 20, (10, 10, 20, 20))
        pair = TOOL.silhouette_mismatch(left, right)
        self.assertAlmostEqual(pair["coverage_left"], 0.25, places=3)
        self.assertAlmostEqual(pair["coverage_right"], 0.25, places=3)
        self.assertAlmostEqual(pair["silhouette_mismatch"], 0.5, places=3,
                               msg="two quarter-frame patches that do not overlap differ over half "
                                   "the frame")
        self.assertEqual(TOOL.silhouette_mismatch(left, left)["silhouette_mismatch"], 0.0)

    def test_a_colour_change_inside_the_same_silhouette_moves_no_silhouette(self) -> None:
        """The shading state that dims the tree must not be reported as a geometry change."""
        left = _painted(20, 20, (2, 2, 14, 18))
        right = _painted(20, 20, (2, 2, 14, 18), colour=(10, 20, 30))
        pair = TOOL.silhouette_mismatch(left, right)
        self.assertEqual(pair["silhouette_mismatch"], 0.0)
        self.assertGreater(pair["mean_abs_diff"], 0.0)

    def test_a_ground_plane_shows_up_as_coverage_not_only_as_a_pixel_delta(self) -> None:
        """``ground.enable`` is the state the ceiling had to be exempted for, so pin its shape."""
        tree = _painted(40, 40, (10, 0, 20, 20))
        with_ground = _painted(40, 40, (10, 0, 20, 20))
        with_ground[20:40, :, :3] = np.asarray((255, 10, 10), np.uint8)
        pair = TOOL.silhouette_mismatch(tree, with_ground)
        self.assertGreater(pair["coverage_right"] - pair["coverage_left"], 0.4, pair)
        self.assertGreater(pair["silhouette_mismatch"], 0.4, pair)

    def test_it_refuses_a_shape_mismatch_rather_than_comparing_two_frames(self) -> None:
        with self.assertRaises(ValueError):
            TOOL.silhouette_mismatch(_painted(20, 20, (0, 0, 10, 10)),
                                     _painted(20, 24, (0, 0, 10, 10)))


class CropTest(unittest.TestCase):
    """The crop lane, which is the only place a reviewer sees an artifact at all."""

    def test_a_small_subject_gets_its_own_box_plus_padding(self) -> None:
        mask = np.zeros((40, 40), bool)
        mask[10:20, 10:20] = True
        box = TOOL.crop_box(mask, max_area_fraction=1.0, pad_fraction=0.5)
        self.assertEqual(box["box"], (5, 5, 25, 25), box)
        self.assertEqual(box["why"], "subject bbox")
        self.assertEqual(box["area_fraction"], 0.25)

    def test_an_over_cap_box_is_shrunk_to_the_cap_and_stays_in_frame(self) -> None:
        mask = np.ones((720, 1280), bool)
        box = TOOL.crop_box(mask, max_area_fraction=0.25)
        x0, y0, x1, y1 = box["box"]
        self.assertGreaterEqual(x0, 0)
        self.assertGreaterEqual(y0, 0)
        self.assertLessEqual(x1, 1280)
        self.assertLessEqual(y1, 720)
        self.assertLessEqual(box["area_fraction"], 0.251, box)
        self.assertIn("crop cap", box["why"])
        self.assertEqual(box["width"] * box["height"], (x1 - x0) * (y1 - y0))

    def test_the_shrunk_box_follows_the_subject_instead_of_the_frame_centre(self) -> None:
        """A crop centred on the frame crops whatever the camera happens to point at.

        The subject here is a tall strip on the RIGHT edge whose box exceeds the cap; the fallback
        must keep the strip in the window, which a frame-centred square would drop entirely.
        """
        mask = np.zeros((600, 1000), bool)
        mask[0:600, 800:1000] = True
        box = TOOL.crop_box(mask, max_area_fraction=0.10)
        x0, y0, x1, y1 = box["box"]
        self.assertGreater(x1, 800, "the window still has to reach the subject: %s" % (box["box"],))
        self.assertGreater(x0, 500, box["box"])
        self.assertLessEqual(box["area_fraction"], 0.101, box)
        self.assertGreater(box["height"], box["width"],
                           "shrinking kept the strip's aspect, which a square crop cannot")

    def test_an_empty_mask_says_so_instead_of_returning_a_zero_crop(self) -> None:
        box = TOOL.crop_box(np.zeros((20, 30), bool), max_area_fraction=0.25)
        self.assertGreaterEqual(box["width"], 1)
        self.assertGreaterEqual(box["height"], 1)
        self.assertIn("no subject pixels", box["why"])
        self.assertIsNone(TOOL.mask_box(np.zeros((6, 6), bool)))

    def test_upscale_replicates_pixels_and_invents_none(self) -> None:
        source = np.zeros((4, 4, 4), np.uint8)
        source[:, :, 3] = 255
        source[0, 0] = (255, 0, 0, 255)
        out = TOOL.upscale_nearest(source, (0, 0, 4, 4), 3)
        self.assertEqual(out.shape, (12, 12, 4), out.shape)
        self.assertEqual(int(out[0, 0, 0]), 255)
        self.assertEqual(int(out[2, 2, 0]), 255, "the whole 3x3 block is the source pixel")
        self.assertEqual(int(out[3, 3, 0]), 0, "and the next block is the next source pixel")
        self.assertEqual(int(out[0, 0, 1]), 0, "no channel was mixed into another")
        self.assertEqual(int(out[0, 0, 3]), 255, "the alpha lane survived the resize")

    def test_upscale_lowers_the_factor_rather_than_widening_the_box(self) -> None:
        source = np.zeros((500, 500, 4), np.uint8)
        self.assertEqual(TOOL.upscale_nearest(source, (0, 0, 500, 500), 3, max_side=1200).shape[:2],
                         (1000, 1000), "3x of 500 would not fit, so the factor fell to 2")
        self.assertEqual(TOOL.upscale_nearest(source, (0, 0, 500, 500), 3, max_side=0).shape[:2],
                         (1500, 1500), "no cap means the asked factor")

    def test_a_box_partly_outside_the_frame_is_clamped_not_crashed(self) -> None:
        out = TOOL.upscale_nearest(np.zeros((10, 10, 4), np.uint8), (8, 8, 40, 40), 2)
        self.assertEqual(out.shape[:2], (4, 4), out.shape)

    def test_a_zero_factor_still_produces_a_picture(self) -> None:
        """``--crop 0`` means no crop lane, but the function may not divide by it."""
        self.assertEqual(TOOL.upscale_nearest(np.zeros((6, 6, 4), np.uint8), (0, 0, 6, 6),
                                              0).shape[:2], (6, 6))


class SideBySideTest(unittest.TestCase):
    """The sheet, whose only job is that both halves are the same picture at the same size."""

    def test_the_sheet_holds_both_frames_and_a_caption_band(self) -> None:
        left = _painted(20, 30, (0, 0, 10, 10))
        right = _painted(20, 30, (5, 5, 15, 15))
        sheet = TOOL.side_by_side(left, right, "L", "R", gap=6, band=10)
        self.assertEqual(sheet.shape[1], 30 + 30 + 6, sheet.shape)
        self.assertEqual(sheet.shape[0], 20 + 10, sheet.shape)
        self.assertEqual(sheet.shape[2], 3, "a sheet is an RGB picture, not a readback")
        self.assertLess(int(sheet[15, 33].max()), 60,
                        "the gutter is dark so the eye reads a part line between the halves")
        self.assertEqual(int(sheet[10 + 3, 2, 0]), int(left[3, 2, 0]),
                         "the left half starts at the top of the pixel area, unscaled")

    def test_the_caption_band_does_not_draw_over_the_pixels(self) -> None:
        white = np.full((16, 16, 3), 255, np.uint8)
        sheet = TOOL.side_by_side(white, white, "the left state", "the right state")
        body = sheet[TOOL.STITCH_BAND:, :, :]
        self.assertEqual(int(body[:, :16, :].min()), 255)
        self.assertEqual(int(body[:, 16 + TOOL.STITCH_GAP:, :].min()), 255,
                         "a label written on the picture destroys the thing the reviewer came to "
                         "compare")

    def test_mismatched_heights_are_padded_not_rescaled(self) -> None:
        tall = np.full((30, 20, 3), 7, np.uint8)
        short = np.full((20, 20, 3), 9, np.uint8)
        sheet = TOOL.side_by_side(tall, short, "", "", gap=0, band=0)
        self.assertEqual(sheet.shape[:2], (30, 40))
        self.assertEqual(int(sheet[0, 25, 0]), 9)
        self.assertEqual(int(sheet[19, 25, 0]), 9, "the short half keeps its own pixel size")
        pad = [int(sheet[25, 25, c]) for c in range(3)]
        self.assertNotIn(9, pad, "the strip under the short half is the page colour, not a stretched "
                                 "or repeated row of the picture: %s" % pad)
        self.assertLess(max(pad), 60, pad)

    def test_the_alpha_lane_is_dropped_so_the_sheet_has_no_holes(self) -> None:
        """A readback is RGBA and a sheet is RGB; pasting RGBA would let alpha punch the picture."""
        rgba = np.zeros((8, 8, 4), np.uint8)
        rgba[:, :, 0] = 200
        sheet = TOOL.side_by_side(rgba, rgba, "", "")
        self.assertEqual(sheet.shape[2], 3)
        body = sheet[TOOL.STITCH_BAND:, :, :]
        self.assertEqual(int(body[:, :8, 0].min()), 200, "the red survived, the zero alpha did not")
        self.assertEqual(int(body[:, 8 + TOOL.STITCH_GAP:, 0].min()), 200)


class TemporalTest(unittest.TestCase):
    """The convergence column, which is how "did TAA converge" stops being a matter of opinion."""

    def _series(self, deltas):
        frames = [np.zeros((6, 6, 3), np.uint8)]
        for delta in deltas:
            frames.append(np.clip(frames[-1].astype(np.int32) + int(delta), 0, 255).astype(np.uint8))
        return frames

    def test_a_decaying_series_reports_the_frame_it_settled_at(self) -> None:
        table = TOOL.temporal_table(self._series([40, 20, 10, 2, 1, 1, 1]), epsilon=1.5, window=3)
        self.assertEqual([row["mean_abs_diff"] for row in table["rows"]][:4],
                         [40.0, 20.0, 10.0, 2.0])
        self.assertEqual([row["frame"] for row in table["rows"]][:3], [1, 2, 3],
                         "frame 1 is the difference between frame 0 and frame 1")
        self.assertEqual(table["settled_at"], 5, table["rows"])
        self.assertEqual(table["first"], 40.0)
        self.assertEqual(table["max"], 40.0)
        self.assertEqual(table["tail_mean"], 1.0)
        self.assertIsNone(table.get("error"))

    def test_a_series_that_never_quiets_reports_none_rather_than_the_last_frame(self) -> None:
        """This is the shape the shipped ARP TAA rows have: no decay at all, forever."""
        table = TOOL.temporal_table(self._series([9, 9, 9, 9, 9]), epsilon=1.5, window=3)
        self.assertIsNone(table["settled_at"], table["rows"])
        self.assertEqual(table["pairs"], 5)
        self.assertEqual(table["tail_mean"], 9.0)
        self.assertIn("NOT SETTLED", TOOL.convergence_line(table))

    def test_the_window_rule_is_honoured_not_just_the_threshold(self) -> None:
        """One quiet pair in the middle of a moving series is not convergence."""
        moving = TOOL.temporal_table(self._series([9, 9, 1, 9, 9, 9]), epsilon=1.5, window=3)
        self.assertIsNone(moving["settled_at"], moving["rows"])
        single = TOOL.temporal_table(self._series([9, 9, 1, 9, 9, 9]), epsilon=1.5, window=1)
        self.assertEqual(single["settled_at"], 3, "with a window of one the same dip does settle")

    def test_one_frame_is_reported_as_no_measurement(self) -> None:
        table = TOOL.temporal_table(self._series([]))
        self.assertEqual(table["pairs"], 0)
        self.assertIsNone(table["settled_at"])
        self.assertIsNone(table["first"])
        self.assertIsNone(table["tail_mean"])
        self.assertIn("no frame pair", TOOL.convergence_line(table))

    def test_a_mismatched_frame_shape_is_an_error_not_a_zero(self) -> None:
        frames = [np.zeros((6, 6, 3), np.uint8), np.zeros((6, 5, 3), np.uint8)]
        table = TOOL.temporal_table(frames)
        self.assertIn("shape", table["error"])
        self.assertIn("not measured", TOOL.convergence_line(table))

    def test_the_line_is_one_ascii_line_in_every_state(self) -> None:
        settled = TOOL.temporal_table(self._series([1, 1, 1, 1]), epsilon=1.5)
        moving = TOOL.temporal_table(self._series([9, 9, 9, 9]), epsilon=1.5)
        lines = [TOOL.convergence_line(settled), TOOL.convergence_line(moving),
                 TOOL.convergence_line(settled, within=0), TOOL.convergence_line({})]
        for line in lines:
            self.assertNotIn("\n", line)
            line.encode("ascii")
        self.assertIn("settled at frame", lines[0])
        self.assertIn("later than", lines[2])
        self.assertIn("not measured", lines[3])


class FitTest(unittest.TestCase):
    """The step arithmetic, because ``camera zoom`` is a step count and not a factor."""

    def test_the_measured_default_framing_needs_eight_steps(self) -> None:
        """Recorded on tier D: extent 0.3736 after ``camera fit``, target 0.8, eight steps in."""
        self.assertEqual(TOOL.zoom_steps(0.3736, 0.80), 8)
        self.assertEqual(TOOL.zoom_steps(0.8736, 0.80), -1,
                         "the loop overreaches and gives one step back -- the recorded pass 2")

    def test_a_close_enough_extent_costs_no_step_at_all(self) -> None:
        self.assertEqual(TOOL.zoom_steps(0.79, 0.80), 0)
        self.assertEqual(TOOL.zoom_steps(0.81, 0.80), 0)
        self.assertEqual(TOOL.zoom_steps(0.0, 0.8), 0, "an empty frame has no extent to grow")
        self.assertEqual(TOOL.zoom_steps(float("nan"), 0.8), 0)

    def test_the_step_count_is_clamped_to_what_the_loop_may_ask_for(self) -> None:
        self.assertEqual(TOOL.zoom_steps(0.001, 0.99), TOOL.MAX_ZOOM_STEPS)
        self.assertEqual(TOOL.zoom_steps(0.99, 0.001), -TOOL.MAX_ZOOM_STEPS)

    def test_the_report_describes_the_pose_the_loop_stopped_at(self) -> None:
        passes = [{"extent": 0.3736, "coverage": 0.03137, "steps": 8},
                  {"extent": 0.8736, "coverage": 0.18326, "steps": -1},
                  {"extent": 0.7625, "coverage": 0.1197, "steps": 0}]
        report = TOOL.fit_report(passes, 0.8)
        self.assertEqual(report["passes"], 3)
        self.assertEqual(report["extent"], 0.7625)
        self.assertEqual(report["coverage"], 0.1197,
                         "the reported coverage is the captured pose's, not an intermediate one")
        self.assertEqual(report["steps"], 9, "8 in and 2 back out is nine zoom verbs")
        self.assertEqual(report["status"], "on target")

    def test_a_loop_that_ran_out_of_passes_says_so(self) -> None:
        report = TOOL.fit_report([{"extent": 0.37, "coverage": 0.03, "steps": 8}], 0.8)
        self.assertIn("pass limit", report["status"])
        self.assertEqual(report["coverage"], 0.03)

    def test_a_loop_that_never_ran_refuses_to_claim_a_framing(self) -> None:
        report = TOOL.fit_report([], 0.8)
        self.assertEqual(report["passes"], 0)
        self.assertIsNone(report["extent"])
        self.assertIsNone(report["coverage"])


class StateTest(unittest.TestCase):
    """What a state means, answered by the parameter table rather than by a copy of it."""

    def test_parse_set_accepts_the_forms_a_person_types(self) -> None:
        self.assertEqual(TOOL.parse_set("ground.enable=true"), ("ground.enable", "true"))
        self.assertEqual(TOOL.parse_set(" light.dir = 0.2,0.9,0.4 "), ("light.dir", "0.2,0.9,0.4"))
        self.assertEqual(TOOL.parse_set("dfao.range=0.4"), ("dfao.range", "0.4"),
                         "the value stays text here; params.coerce is the only decider")
        for bad in ("ground.enable", "=true", "ground.enable=", "", "   "):
            with self.assertRaises(TOOL.UsageError, msg=repr(bad)):
                TOOL.parse_set(bad)

    def test_state_of_pins_enable_to_the_states_own_arp_mode(self) -> None:
        """The bug that voided a baseline column: an "arp on" row over a table saying off.

        ``tools/gpu_frame_time_baseline.json`` timed the shipped pipeline under ARP-on labels because
        the SESSION flag and the PARAMETER were two different questions. A state's table has to carry
        the answer its row claims, or the row cannot be checked against the PNG.
        """
        on = TOOL.state_of(True, (("gtao.enable", "false"),))
        self.assertTrue(on["enable"])
        self.assertEqual(on["gtao.enable"], "false", "the request is recorded as it was made")
        off = TOOL.state_of(False, ())
        self.assertFalse(off["enable"])
        self.assertEqual(off["gtao.enable"], TOOL.state_of(True, ())["gtao.enable"],
                         "turning ARP off does not rewrite the rest of the table")

    def test_a_key_under_arp_off_is_inert_whatever_the_table_thinks_of_it(self) -> None:
        rows = TOOL.inert_requests(False, (("light.dir", "0.1,0.2,0.3"), ("gtao.enable", "false")))
        self.assertEqual([row["key"] for row in rows], ["light.dir", "gtao.enable"], rows)
        for row in rows:
            self.assertIn("arp is off", row["reason"])
            row["reason"].encode("ascii")

    def test_a_gated_key_under_arp_on_is_refused_with_the_tables_own_sentence(self) -> None:
        """``shadow.blocker`` feeds the pcss penumbra search, which pcf never runs.

        The line splits in two, and the split is the assertion.  The sentence is the one a person
        reads -- the table's, key-free -- and the parenthetical after it is the part this report
        exists to carry, because a defect line gets typed back into the CLI.  Asking the sentence
        for a key, as this case used to, was a claim about a string the table no longer writes.
        """
        params, _reason = TOOL.params_module()
        rows = TOOL.inert_requests(True, (("shadow.blocker", "2"),))
        self.assertEqual([row["key"] for row in rows], ["shadow.blocker"], rows)
        sentence, bracket, keys = rows[0]["reason"].partition(" (")
        self.assertTrue(bracket, "the report line lost its keys: " + rows[0]["reason"])
        self.assertTrue(sentence.startswith(params.GATE_PREFIX), sentence)
        self.assertEqual(params.gate_reason("shadow.blocker", TOOL.state_of(True, ())), sentence)
        self.assertNotIn("shadow.mode", sentence, sentence)
        self.assertNotIn(".", sentence, "the person-facing half carries a dotted key")
        self.assertIn("shadow.mode", keys, rows[0]["reason"])
        self.assertEqual(TOOL.gate_keys("shadow.blocker", TOOL.state_of(True, ())).strip("()"),
                         keys.rstrip(")"))
        # Two gates in the way is the case the parenthetical is worth its length for: the sentence
        # names the filter, and the line still tells a caller both verbs to run.
        both = TOOL.inert_requests(True, (("shadow.enable", "false"), ("shadow.blocker", "2")))
        self.assertEqual(1, len(both), both)
        self.assertEqual("(shadow.mode, shadow.enable)",
                         TOOL.gate_keys("shadow.blocker",
                                        TOOL.state_of(True, (("shadow.enable", "false"),))),
                         "the keys come out nearest first, the order the caller has to move them")
        self.assertTrue(both[0]["reason"].endswith("(shadow.mode, shadow.enable)"),
                        both[0]["reason"])
        self.assertEqual(TOOL.gate_keys("light.dir", TOOL.state_of(True, ())), "",
                         "a live key has nothing to type")
        self.assertEqual([row["key"] for row in TOOL.inert_requests(True, (("ground.color",
                                                                            "0.1,0.2,0.3"),))],
                         ["ground.color"], "the plane is off by default, so its colour is unread")

    def test_a_key_that_the_state_itself_switches_on_is_not_inert(self) -> None:
        rows = TOOL.inert_requests(True, (("ground.enable", "true"),
                                          ("ground.color", "0.1,0.2,0.3")))
        self.assertEqual(rows, [], "the state turns the gate on, so the gated key is live")

    def test_an_ungated_key_and_the_master_switch_are_never_reported_as_inert(self) -> None:
        self.assertEqual(TOOL.inert_requests(True, (("light.intensity", "2"),)), [])
        self.assertEqual(TOOL.inert_requests(True, (("enable", "true"),)), [],
                         "the master row waits on nothing, so refusing it would be a deadlock")
        self.assertEqual(TOOL.inert_requests(True, ()), [])

    def test_refused_verbs_names_the_lane_that_did_not_take(self) -> None:
        lanes = {"arp enable": {"accepted": True},
                 "arp gtao.radius": {"accepted": False, "error": "wants 0.01..2"}}
        self.assertEqual(TOOL.refused_verbs(lanes), ["arp gtao.radius: wants 0.01..2"])
        self.assertEqual(TOOL.refused_verbs({"x": {"accepted": False}}),
                         ["x: refused with no reason"])
        self.assertEqual(TOOL.refused_verbs({}), [])


class DefectTest(unittest.TestCase):
    """The two lists that must never be merged: what is wrong with a frame, and what it breaches."""

    def _row(self, **over):
        row = {"name": "s", "requests": [], "ignored": [], "refused": [],
               "metrics": {"coverage": 0.12, "edge_energy": 2.6, "black_fraction": 0.0002,
                           "alpha0_fraction": 0.0, "alpha0_pixels": 0,
                           "mean_rgb": [90, 102, 116], "distinct_rgb_bins": 205}}
        row.update(over)
        return row

    def _reference(self, **over):
        row = self._row(name="ref")
        row.update(over)
        return row

    def test_a_clean_row_has_no_defects(self) -> None:
        self.assertEqual(TOOL.pixel_defects(self._row()), [])

    def test_the_three_pixel_ceilings_are_defects(self) -> None:
        def metrics(**over):
            merged = dict(self._row()["metrics"])
            merged.update(over)
            return {"metrics": merged}

        self.assertIn("holds no subject", TOOL.pixel_defects(self._row(**metrics(coverage=0.0005)))[0])
        self.assertIn("never written", TOOL.pixel_defects(self._row(**metrics(
            alpha0_fraction=0.002, alpha0_pixels=12)))[0])
        self.assertIn("cannot photograph", TOOL.pixel_defects(self._row(**metrics(
            black_fraction=0.97)))[0])

    def test_a_capture_failure_and_an_unreadable_frame_are_defects_of_their_own(self) -> None:
        self.assertIn("capture failed", TOOL.pixel_defects(self._row(capture_error="boom"))[0])
        self.assertEqual(TOOL.pixel_defects(self._row(capture_error="boom")),
                         ["capture failed: boom"], "a failed capture reports one thing, not six")
        self.assertIn("unreadable", TOOL.pixel_defects(self._row(
            metrics={"error": "nope"}, capture_error=None))[0])

    def test_an_unmeasured_lane_is_not_a_defect(self) -> None:
        """A three channel channel readback has no alpha, which is not the same as clean alpha."""
        self.assertEqual(TOOL.pixel_defects(self._row(**{
            "metrics": dict(self._row()["metrics"], alpha0_fraction=None, alpha0_pixels=None)})), [])

    def test_an_ignored_key_or_a_refused_verb_convicts_the_row(self) -> None:
        row = self._row(ignored=[{"key": "shadow.blocker", "reason": "no effect while pcf"}],
                        refused=["arp gtao.radius: wants 0.01..2"])
        defects = TOOL.pixel_defects(row)
        self.assertEqual(len(defects), 2, defects)
        self.assertIn("ignored shadow.blocker", defects[0])
        self.assertIn("refused verb", defects[1])

    def test_a_defective_row_contributes_no_threshold_violations(self) -> None:
        """'This frame cannot be judged' and 'this frame breaches a ceiling' are different answers."""
        broken = self._row(metrics=dict(self._row()["metrics"], alpha0_fraction=0.5),
                           comparison={"silhouette_mismatch": 0.9},
                           temporal={"rows": [{"frame": 1}], "settled_at": None})
        thresholds = {"min_edge_ratio": 0.75, "max_silhouette": 0.05, "converge_within": 3}
        self.assertEqual(TOOL.threshold_violations(broken, self._reference(), thresholds), [],
                         "an unreviewable frame must not also be reported as a breach")

    def test_the_edge_floor_fires_on_a_blur_and_holds_on_a_sharp_row(self) -> None:
        thresholds = {"min_edge_ratio": 0.75}
        soft = self._row(metrics=dict(self._row()["metrics"], edge_energy=1.3))
        out = TOOL.threshold_violations(soft, self._reference(
            metrics=dict(self._row()["metrics"], edge_energy=2.6)), thresholds)
        self.assertEqual(len(out), 1, out)
        self.assertIn("floor 0.7500", out[0])
        self.assertIn("0.5000", out[0], "the sentence quotes the ratio a reader can divide")
        sharp = self._row(metrics=dict(self._row()["metrics"], edge_energy=2.55))
        self.assertEqual(TOOL.threshold_violations(sharp, self._reference(
            metrics=dict(self._row()["metrics"], edge_energy=2.6)), thresholds), [])
        self.assertEqual(TOOL.threshold_violations(soft, None, thresholds), [],
                         "with no reference there is no ratio, so no claim and no verdict")

    def test_the_silhouette_ceiling_bites_a_state_that_was_not_asked_to_change(self) -> None:
        thresholds = {"max_silhouette": 0.05}
        moved = self._row(comparison={"silhouette_mismatch": 0.61})
        out = TOOL.threshold_violations(moved, self._reference(), thresholds)
        self.assertIn("silhouette differs", out[0])
        self.assertIn("ref", out[0], "the sentence names the state it was measured against")
        moved["expects_change"] = True
        self.assertEqual(TOOL.threshold_violations(moved, self._reference(), thresholds), [],
                         "the ground state's whole point is a different frame")
        same = self._row(comparison={"silhouette_mismatch": 0.0067})
        self.assertEqual(TOOL.threshold_violations(same, self._reference(), thresholds), [])

    def test_the_lever_floor_catches_a_switch_that_moved_no_pixel(self) -> None:
        thresholds = {"min_lever_diff": 0.5}
        still = self._row(requests=[("gtao.enable", "false")],
                          lever={"baseline": "mesh_on", "mean_abs_diff": 0.0})
        out = TOOL.threshold_violations(still, self._reference(), thresholds)
        self.assertEqual(len(out), 1, out)
        self.assertIn("did not change the picture", out[0])
        self.assertIn("mesh_on", out[0])
        moved = self._row(requests=[("gtao.enable", "false")],
                          lever={"baseline": "mesh_on", "mean_abs_diff": 1.7441})
        self.assertEqual(TOOL.threshold_violations(moved, self._reference(), thresholds), [])
        no_lever = self._row(requests=[], lever={"baseline": "", "mean_abs_diff": 0.0})
        self.assertEqual(TOOL.threshold_violations(no_lever, self._reference(), thresholds), [],
                         "a state with no overrides has no lever to have failed to pull")

    def test_a_byte_identical_state_is_a_violation_of_its_own(self) -> None:
        row = self._row(byte_identical_to=["mesh_on"])
        out = TOOL.threshold_violations(row, self._reference(), {})
        self.assertEqual(len(out), 1, out)
        self.assertIn("byte identical", out[0])
        self.assertIn("mesh_on", out[0])

    def test_an_unsettled_temporal_table_breaches_a_convergence_ceiling(self) -> None:
        thresholds = {"converge_within": 3}
        moving = self._row(temporal={"rows": [{"frame": 1}, {"frame": 2}], "settled_at": None,
                                     "pairs": 2, "last": 3.1, "tail_mean": 2.4})
        self.assertIn("did not settle", TOOL.threshold_violations(moving, None, thresholds)[0])
        late = self._row(temporal={"rows": [{"frame": 1}], "settled_at": 7, "pairs": 1,
                                   "last": 0.1, "tail_mean": 0.1})
        self.assertIn("ceiling 3", TOOL.threshold_violations(late, None, thresholds)[0])
        quiet = self._row(temporal={"rows": [{"frame": 1}], "settled_at": 2, "pairs": 1,
                                    "last": 0.0, "tail_mean": 0.0})
        self.assertEqual(TOOL.threshold_violations(quiet, None, thresholds), [])
        self.assertEqual(TOOL.threshold_violations(self._row(temporal={}), None, thresholds), [],
                         "no temporal rows is no claim, not a failed one")

    def test_history_that_never_settles_gates_without_being_asked_to(self) -> None:
        """A ceiling is a tolerance; "it never stops moving" is a defect at any tolerance.

        The old code read ``converge_within`` before it looked at the table, so the shipped default
        of ``None`` turned every printed ``temporal: NOT SETTLED`` line into a row that contributed
        nothing to the verdict, and a ``--check`` run left 0 beside its own refusal.
        """
        moving = self._row(temporal={"rows": [{"frame": 1}, {"frame": 2}], "settled_at": None,
                                     "pairs": 2, "last": 3.1, "tail_mean": 2.4})
        out = TOOL.threshold_violations(moving, None, {})
        self.assertEqual(len(out), 1, out)
        self.assertIn("did not settle", out[0])
        self.assertNotIn("ceiling", out[0],
                         "no ceiling was asked for, so none may be quoted as the thing that was missed")
        late = self._row(temporal={"rows": [{"frame": 1}], "settled_at": 7, "pairs": 1,
                                   "last": 0.1, "tail_mean": 0.1})
        self.assertEqual(TOOL.threshold_violations(late, None, {}), [],
                         "settled, with no ceiling named, is no claim to breach")

    def test_a_check_that_compared_nothing_is_a_refusal_and_not_a_pass(self) -> None:
        """The single-row ``--check`` case: the only reference is the row under review itself."""
        self.assertEqual(TOOL.vacuity_refusal(6, 5, True, "mesh_off"), [])
        self.assertEqual(TOOL.vacuity_refusal(1, 0, False, "mesh_on"), [],
                         "a report is not a verdict; only --check owes one")
        self.assertEqual(TOOL.vacuity_refusal(0, 0, True, ""), [],
                         "a run that photographed nothing leaves by the capture codes, not here")
        out = TOOL.vacuity_refusal(1, 0, True, "mesh_on")
        self.assertEqual(len(out), 1, out)
        self.assertIn("compared 0 of 1 rows", out[0])
        self.assertIn("mesh_on", out[0])

    def test_the_thresholds_are_overridable_without_touching_the_defaults(self) -> None:
        """A fixer mid-bisect needs a looser floor for one run, and the constants stay put."""
        row = self._row(metrics=dict(self._row()["metrics"], edge_energy=1.3))
        reference = self._reference(metrics=dict(self._row()["metrics"], edge_energy=2.6))
        self.assertEqual(len(TOOL.threshold_violations(row, reference, {"min_edge_ratio": 0.6})), 1)
        self.assertEqual(TOOL.threshold_violations(row, reference, {"min_edge_ratio": 0.4}), [])
        self.assertEqual(TOOL.MIN_EDGE_RATIO, 0.75)


class FormationTest(unittest.TestCase):
    """An ARP-on frame and a shipped channel frame are not two sharpness levels of one picture.

    ``mesh_off`` at ``channel base_color`` is the UNLIT albedo; an ARP frame cannot answer a channel
    and is always the light, the AO composite, the tone operator and an AA stage on top of the same
    surface. A ratio across the two measures that chain, and it flips sign with the subject, so the
    harness has to say so rather than print a number a reader will call a blur.
    """

    def _row(self, **over):
        row = {"name": "s", "requests": [], "ignored": [], "refused": [],
               "metrics": {"coverage": 0.12, "edge_energy": 2.6, "black_fraction": 0.0002,
                           "alpha0_fraction": 0.0, "alpha0_pixels": 0,
                           "mean_rgb": [90, 102, 116], "distinct_rgb_bins": 205}}
        row.update(over)
        return row

    def test_the_two_formations_are_named_by_the_arp_mode(self) -> None:
        self.assertEqual(TOOL.formation_of(False), TOOL.FORMATION_UNLIT)
        self.assertEqual(TOOL.formation_of(True), TOOL.FORMATION_LIT)
        self.assertEqual(TOOL.formation_of(0), TOOL.FORMATION_UNLIT)

    def test_a_pair_of_the_same_formation_is_a_fair_comparison(self) -> None:
        left = self._row(name="a", formation=TOOL.FORMATION_LIT)
        right = self._row(name="b", formation=TOOL.FORMATION_LIT)
        self.assertEqual(TOOL.cross_formation_note(left, right), "")
        self.assertEqual(TOOL.cross_formation_note(left, None), "")

    def test_a_row_without_a_formation_lane_convicts_nothing(self) -> None:
        """A manifest written before the lane existed must not be read as a cross-formation claim."""
        self.assertEqual(TOOL.cross_formation_note(self._row(), self._row()), "")
        self.assertEqual(TOOL.cross_formation_note(
            self._row(formation=TOOL.FORMATION_LIT), self._row()), "")

    def test_the_note_names_both_states_and_the_baseline_to_use(self) -> None:
        row = self._row(name="mesh_on", formation=TOOL.FORMATION_LIT)
        ref = self._row(name="mesh_off", formation=TOOL.FORMATION_UNLIT)
        note = TOOL.cross_formation_note(row, ref)
        self.assertIn("mesh_on", note)
        self.assertIn("mesh_off", note)
        self.assertIn(TOOL.FORMATION_LIT, note)
        self.assertIn(TOOL.FORMATION_UNLIT, note)
        self.assertIn("--reference", note)
        self.assertEqual(TOOL.one_line(note), note, "the note is one line, as every message must be")
        self.assertTrue(note.isascii(), "the note is ASCII: %r" % note)

    def test_an_edge_violation_across_formations_says_so(self) -> None:
        thresholds = {"min_edge_ratio": 0.75}
        ref = self._row(name="mesh_off", formation=TOOL.FORMATION_UNLIT,
                        metrics=dict(self._row()["metrics"], edge_energy=5.0617))
        soft = self._row(name="mesh_on", formation=TOOL.FORMATION_LIT,
                         metrics=dict(self._row()["metrics"], edge_energy=2.5751))
        out = TOOL.threshold_violations(soft, ref, thresholds)
        self.assertEqual(len(out), 1, out)
        self.assertIn("floor 0.7500", out[0])
        self.assertIn("two image formations", out[0], out[0])

    def test_an_edge_violation_within_one_formation_is_the_plain_sentence(self) -> None:
        """The gate a fixer bisects against is ARP against ARP, and it carries no caveat."""
        thresholds = {"min_edge_ratio": 0.75}
        ref = self._row(name="arp_bare", formation=TOOL.FORMATION_LIT,
                        metrics=dict(self._row()["metrics"], edge_energy=5.5413))
        soft = self._row(name="mesh_on", formation=TOOL.FORMATION_LIT,
                         metrics=dict(self._row()["metrics"], edge_energy=2.5751))
        out = TOOL.threshold_violations(soft, ref, thresholds)
        self.assertEqual(len(out), 1, out)
        self.assertNotIn("formation", out[0], out[0])

    def test_an_unknown_formation_leaves_the_message_exactly_as_it_was(self) -> None:
        """Rows built by an older capture have no lane; their violation text must not drift."""
        thresholds = {"min_edge_ratio": 0.75}
        ref = self._row(name="ref", metrics=dict(self._row()["metrics"], edge_energy=2.6))
        soft = self._row(name="s", metrics=dict(self._row()["metrics"], edge_energy=1.3))
        self.assertEqual(TOOL.threshold_violations(soft, ref, thresholds),
                         ["s edge energy 1.3 is 0.5000 of the reference 2.6, floor 0.7500"])


class FrameMetricsTest(unittest.TestCase):
    """:func:`frame_metrics` is the row a reviewer checks against the PNG, so it is checked here."""

    def test_a_painted_rectangle_reports_its_own_box_and_coverage(self) -> None:
        frame = _painted(40, 40, (10, 10, 20, 30))
        metrics = TOOL.frame_metrics(frame)
        self.assertEqual(metrics["size"], [40, 40])
        self.assertAlmostEqual(metrics["coverage"], 0.125, places=3)
        self.assertEqual(metrics["covered_pixels"], 200)
        x0, y0, x1, y1 = metrics["subject_box"]
        self.assertEqual((x0 + 1, y0 + 1, x1 - 1, y1 - 1), (10, 10, 20, 30),
                         "the box is the rectangle plus the crop padding, so the crop will hold it")
        self.assertEqual(metrics["alpha0_fraction"], 0.0)
        self.assertEqual(metrics["black_fraction"], 0.0)
        self.assertGreater(metrics["distinct_rgb_bins"], 1)
        self.assertGreater(metrics["subject_extent"], 0.5)
        self.assertEqual(metrics["crop_why"], "subject bbox")
        self.assertIsNone(metrics.get("error"))

    def test_an_empty_frame_is_caught_by_coverage_rather_than_by_a_quiet_mask(self) -> None:
        metrics = TOOL.frame_metrics(_background(24, 24))
        self.assertEqual(metrics["coverage"], 0.0)
        self.assertIn("centred fallback", metrics["crop_why"])
        defects = TOOL.pixel_defects({"name": "e", "metrics": metrics, "requests": [],
                                      "ignored": [], "refused": []})
        self.assertIn("holds no subject", defects[0])

    def test_a_three_channel_buffer_reports_no_alpha_rather_than_a_clean_bill(self) -> None:
        metrics = TOOL.frame_metrics(np.full((16, 16, 3), 120, np.uint8))
        self.assertIsNone(metrics["alpha0_fraction"])
        self.assertIsNone(metrics["alpha0_pixels"])
        self.assertEqual(TOOL.pixel_defects({"name": "t", "metrics": metrics, "requests": [],
                                             "ignored": [], "refused": []}), [],
                         "an unmeasured lane is not a defect, it is simply not a claim")

    def test_a_buffer_that_is_not_a_frame_becomes_an_error_lane(self) -> None:
        metrics = TOOL.frame_metrics(np.zeros((8, 8), np.uint8))
        self.assertIn("error", metrics)
        self.assertNotIn("coverage", metrics, "a row of zeros beside a failed readback is a lie")
        self.assertIn("unreadable", TOOL.pixel_defects({"name": "x", "metrics": metrics,
                                                        "requests": [], "ignored": [],
                                                        "refused": []})[0])

    def test_a_masked_pixel_with_alpha_zero_is_counted_even_when_it_is_coloured(self) -> None:
        frame = _painted(20, 20, (2, 2, 12, 12))
        frame[3, 3, 3] = 0
        metrics = TOOL.frame_metrics(frame)
        self.assertEqual(metrics["alpha0_pixels"], 1)
        self.assertGreater(metrics["alpha0_fraction"], 0.0)


class TableTest(unittest.TestCase):
    """The printed report, which is the part a coordinator pastes into a handoff."""

    def _rows(self):
        return [{"name": "a", "arm": "mesh", "arp": False, "node_set": "leaves",
                 "metrics": {"coverage": 0.1, "edge_energy": 5.0, "black_fraction": 0.0,
                             "alpha0_fraction": 0.0, "mean_rgb": [1, 2, 3],
                             "distinct_rgb_bins": 9}},
                {"name": "b", "arm": "mesh", "arp": True, "node_set": "all",
                 "metrics": {"coverage": 0.2, "edge_energy": 2.5},
                 "comparison": {"silhouette_mismatch": 0.01}, "lever": {"mean_abs_diff": 1.7},
                 "temporal": {"settled_at": None}, "defects": ["alpha0 too high"]}]

    def test_every_header_has_a_column_and_no_column_invents_a_zero(self) -> None:
        rows = self._rows()
        body = TOOL.metric_rows(rows, rows[0])
        self.assertEqual(len(body), 2)
        for row in body:
            self.assertEqual(len(row), len(TOOL.TABLE_HEADERS),
                             "a table whose header and body disagree is unreadable")
        self.assertEqual(body[0][:2], ["a", "mesh/off/leaves"], body[0])
        self.assertEqual(body[1][1], "mesh/on/all")
        self.assertIsNone(body[0][4], "the reference row has no ratio against itself")
        self.assertEqual(body[1][4], 0.5, "the ratio is the number, not a string")
        self.assertEqual(body[0][-1], "ok")
        self.assertEqual(body[1][-1], "INVALID")
        self.assertEqual(body[1][7], "-", "a state with no mean_rgb prints nothing, not 0/0/0")

    def test_format_table_pads_right_and_prints_none_as_nothing(self) -> None:
        text = TOOL.format_table([["a", 1.5, None], ["bb", 22.25, 3]], ("h1", "h2", "h3"))
        lines = text.splitlines()
        self.assertEqual(len(lines), 4, lines)
        self.assertEqual(lines[0].split(), ["h1", "h2", "h3"])
        self.assertTrue(lines[1].startswith("--"), lines[1])
        self.assertNotIn("None", lines[2])
        self.assertEqual(lines[2].split(), ["a", "1.5"], "the empty lane leaves no stray column")
        self.assertEqual(lines[3].split(), ["bb", "22.25", "3"])
        self.assertEqual(TOOL.format_table([], ("a",)), "a")
        for line in text.splitlines():
            line.encode("ascii")

    def test_the_row_label_carries_the_numbers_the_sheet_is_there_to_confirm(self) -> None:
        label = TOOL.row_label({"name": "mesh_on", "arp": True,
                                "metrics": {"coverage": 0.113, "edge_energy": 2.57,
                                            "mean_rgb": [90, 102, 116]}})
        self.assertEqual(label, "mesh_on  arp=on cov 0.113 edge 2.57 mean 90/102/116")
        self.assertNotIn("\n", label)
        self.assertEqual(TOOL.row_label({"name": "x", "arp": False}),
                         "x  arp=off cov None edge None mean ")


class PresetGridTest(unittest.TestCase):
    """The six states are the tool's contract with the wave, so they are checked against the table."""

    def test_the_grid_is_the_six_states_in_the_documented_order(self) -> None:
        names = [str(p["name"]) for p in TOOL.STATE_PRESETS]
        self.assertEqual(names, ["mesh_off", "mesh_on", "ground", "light_rot", "gtao_off", "taa_off"])
        self.assertFalse(TOOL.STATE_PRESETS[0]["arp"], "the reference is the shipped pipeline")
        self.assertTrue(all(p["arp"] for p in TOOL.STATE_PRESETS[1:]))
        self.assertTrue(all(p["arm"] == "mesh" and p["node_set"] == "leaves"
                            for p in TOOL.STATE_PRESETS),
                        "the acceptance grid is the 146 leaf mesh one; another arm is another run")
        for preset in TOOL.STATE_PRESETS:
            self.assertTrue(str(preset["why"]), "%s has no stated reason to exist" % preset["name"])

    def test_every_key_the_grid_names_exists_and_every_value_coerces(self) -> None:
        params, reason = TOOL.params_module()
        self.assertIsNotNone(params, reason)
        for preset in TOOL.STATE_PRESETS:
            for key, value in preset["sets"]:
                self.assertTrue(params.is_known(key), "%s is not an arp key" % key)
                try:
                    params.coerce(key, value)
                except Exception as exc:
                    self.fail("%s=%s rejected by its own table: %s" % (key, value, exc))

    def test_no_preset_key_is_inert_under_its_own_state(self) -> None:
        """A state whose lever the pipeline ignores is a photograph of the state before it."""
        for preset in TOOL.STATE_PRESETS:
            inert = TOOL.inert_requests(bool(preset["arp"]), tuple(preset["sets"]))
            self.assertEqual(inert, [], "%s asks for a key the pipeline will not read: %s"
                             % (preset["name"], inert))

    def test_only_the_two_states_that_must_change_the_frame_are_exempt(self) -> None:
        """The exemption list is a claim about pictures, so it is checked against the presets."""
        self.assertEqual(sorted(TOOL.CHANGE_EXPECTING), ["ground", "light_rot"])
        keyed = [str(p["name"]) for p in TOOL.STATE_PRESETS if p["sets"]]
        for name in TOOL.CHANGE_EXPECTING:
            self.assertIn(name, keyed, "%s is exempt but names no key, so nothing was asked to move"
                          % name)
        for preset in TOOL.STATE_PRESETS:
            if not preset["sets"]:
                self.assertNotIn(preset["name"], TOOL.CHANGE_EXPECTING,
                                 "%s has no overrides, so its frame is the reference frame"
                                 % preset["name"])
        self.assertEqual(sorted(set(keyed) - set(TOOL.CHANGE_EXPECTING)),
                         ["gtao_off", "taa_off"],
                         "these two switch a term off inside the same silhouette, so the ceiling "
                         "must still bite them")

    def test_the_rotated_light_direction_is_a_unit_triple_the_table_actually_moves(self) -> None:
        params, _reason = TOOL.params_module()
        vector = np.asarray(params.coerce("light.dir", TOOL.ROTATED_LIGHT_DIR), np.float64)
        self.assertEqual(len(vector), 3)
        self.assertAlmostEqual(float(np.linalg.norm(vector)), 1.0, places=3,
                               msg="a non unit direction makes the row a brightness change too")
        default = np.asarray(params.defaults()["light.dir"], np.float64)
        self.assertGreater(default[0], 0.0)
        self.assertLess(vector[0], 0.0, "the azimuth crossed over, which is what the shadow lane reads")
        dot = float(np.dot(default, vector))
        self.assertLess(dot, 0.35, "dot %s is barely a rotation, so the row proves nothing" % dot)
        self.assertGreater(dot, -1.0, "and a perfect reversal would be a light behind the tree")

    def test_every_keyed_state_has_a_baseline_of_its_own_scene(self) -> None:
        states = [{"name": str(p["name"]), "arp": bool(p["arp"]), "arm": str(p["arm"]),
                   "node_set": str(p["node_set"]), "sets": tuple(p["sets"])}
                  for p in TOOL.STATE_PRESETS]
        for state in states:
            if not state["sets"]:
                continue
            self.assertEqual(TOOL.baseline_of(state, states), "mesh_on", state["name"])
        self.assertEqual(TOOL.baseline_of(states[1], states), "",
                         "the plain ARP state is the baseline, so it has none of its own")
        self.assertEqual(TOOL.baseline_of(states[0], states), "",
                         "and neither has the reference, which would compare two pipelines")


class ArgsTest(unittest.TestCase):
    """The command line, over a namespace -- no device, no asset, no frame."""

    def _args(self, **over):
        argv = [str(chunk) for chunk in over.pop("argv", [])]
        args = TOOL.build_parser().parse_args(argv)
        for key, value in over.items():
            setattr(args, key, value)
        return args

    def test_nothing_named_selects_the_whole_grid_in_order(self) -> None:
        states = TOOL.states_from_args(self._args())
        self.assertEqual([s["name"] for s in states],
                         [str(p["name"]) for p in TOOL.STATE_PRESETS])
        self.assertFalse(states[0]["arp"], "the reference has to be captured first")
        self.assertTrue(all(s["preset"] for s in states))

    def test_an_ad_hoc_state_is_built_from_the_scene_flags(self) -> None:
        args = self._args(argv=["--arp", "on", "--arm", "voxel0", "--node-set", "all",
                                "--set", "gtao.enable=false", "--name", "mine"])
        states = TOOL.states_from_args(args)
        self.assertEqual(len(states), 1)
        self.assertEqual(states[0]["name"], "mine")
        self.assertEqual(states[0]["arm"], "voxel0")
        self.assertEqual(states[0]["node_set"], "all")
        self.assertEqual(states[0]["sets"], (("gtao.enable", "false"),))
        self.assertTrue(states[0]["expects_change"])

    def test_arm_and_node_set_re_cast_presets_because_they_are_scene_facts(self) -> None:
        args = self._args(argv=["--state", "mesh_off", "--state", "mesh_on",
                                "--arm", "voxel0", "--node-set", "all"])
        states = TOOL.states_from_args(args)
        self.assertEqual([s["name"] for s in states],
                         ["mesh_off_voxel0_all", "mesh_on_voxel0_all"])
        self.assertEqual([s["preset_name"] for s in states], ["mesh_off", "mesh_on"])
        self.assertEqual([s["arp"] for s in states], [False, True],
                         "re-casting the scene does not quietly change the pipeline")
        self.assertTrue(all(s["arm"] == "voxel0" and s["node_set"] == "all" for s in states))

    def test_an_arp_mode_or_a_key_on_a_preset_is_refused_as_an_ambiguous_state(self) -> None:
        """A preset IS an arp mode; a --set on top of it makes its own name a lie."""
        for argv in (["--state", "mesh_on", "--arp", "off"],
                     ["--state", "mesh_on", "--set", "gtao.enable=false"],
                     ["--state", "mesh_on", "--name", "other"]):
            with self.assertRaises(TOOL.UsageError, msg=str(argv)):
                TOOL.states_from_args(self._args(argv=argv))

    def test_define_adds_a_key_to_a_preset_and_marks_it_changed(self) -> None:
        args = self._args(argv=["--state", "mesh_off", "--state", "mesh_on",
                                "--define", "mesh_on=shadow.enable=false"])
        states = TOOL.define_states(args, TOOL.states_from_args(args))
        on = [s for s in states if s["name"] == "mesh_on"][0]
        self.assertEqual(on["sets"], (("shadow.enable", "false"),))
        self.assertTrue(on["expects_change"])
        off = [s for s in states if s["name"] == "mesh_off"][0]
        self.assertEqual(off["sets"], (), "an extension touches only the preset it names")

    def test_define_refuses_a_key_that_does_not_exist_and_a_state_not_captured(self) -> None:
        on = self._args(argv=["--state", "mesh_on", "--define", "mesh_on=nope=1"])
        with self.assertRaises(TOOL.UsageError):
            TOOL.define_states(on, TOOL.states_from_args(self._args(argv=["--state", "mesh_on"])))
        absent = self._args(argv=["--state", "mesh_on", "--define", "ground=ground.color=1,1,1"])
        with self.assertRaises(TOOL.UsageError):
            TOOL.define_states(absent, TOOL.states_from_args(self._args(argv=["--state", "mesh_on"])))
        with self.assertRaises(TOOL.UsageError):
            TOOL.define_states(self._args(argv=["--define", "not_a_preset=x=1"]), [])

    def test_parse_size_takes_the_shapes_a_person_types(self) -> None:
        self.assertEqual(TOOL.parse_size("1280x720"), (1280, 720))
        self.assertEqual(TOOL.parse_size("1920*1080"), (1920, 1080))
        self.assertEqual(TOOL.parse_size(" 640 , 360 "), (640, 360))
        for bad in ("1280", "wide", "0x0", "8x8", "1280x", "5000x5000"):
            with self.assertRaises(TOOL.UsageError, msg=bad):
                TOOL.parse_size(bad)

    def test_plan_pairs_orders_reference_then_lever_then_explicit(self) -> None:
        names = ["mesh_off", "mesh_on", "gtao_off"]
        pairs = TOOL.plan_pairs(names, "mesh_off", [("gtao_off", "mesh_on")],
                                {"gtao_off": "mesh_on"}, True)
        self.assertEqual(pairs, [("mesh_off", "mesh_on"), ("mesh_off", "gtao_off"),
                                 ("mesh_on", "gtao_off"), ("gtao_off", "mesh_on")], pairs)
        self.assertEqual(len(set(pairs)), len(pairs), "a sheet asked for twice is a sheet wasted")
        self.assertEqual(TOOL.plan_pairs(names, "mesh_off", [], {}, False), [],
                         "--no-side-by-side means no sheet, not an empty one")
        self.assertEqual(TOOL.plan_pairs(["a"], "a", [], {}, True), [],
                         "a single state has no pair to sheet, and no error either")

    def test_plan_pairs_refuses_a_name_this_run_never_captured(self) -> None:
        for pairs in ([("a", "typo")], [("typo", "b")]):
            with self.assertRaises(TOOL.UsageError, msg=str(pairs)):
                TOOL.plan_pairs(["a", "b"], "a", pairs, {}, True)


class RefusalTest(unittest.TestCase):
    """The one-line refusals, which are the reason the pictures can be trusted."""

    def test_one_line_flattens_escapes_and_bounds(self) -> None:
        self.assertEqual(TOOL.one_line("a\n  b\tc"), "a b c")
        self.assertEqual(TOOL.one_line("caf\xe9"), "caf\\xe9")
        long = TOOL.one_line("x" * 400)
        self.assertNotIn("\n", long)
        self.assertLessEqual(len(long), 240)
        TOOL.one_line(None).encode("ascii")

    def test_paths_in_a_manifest_are_absolute_and_forward_slashed(self) -> None:
        self.assertNotIn("\\", TOOL.fwd("C:\\temp\\a.png"))
        self.assertTrue(os.path.isabs(TOOL.absolute("cache/x.json")),
                        TOOL.absolute("cache/x.json"))
        self.assertNotIn("\\", TOOL.absolute(os.path.join("cache", "x.json")),
                         "a Windows path written into JSON arrives double escaped, and every lane of "
                         "the manifest goes through this one function")
        self.assertEqual(TOOL.fwd(TOOL.absolute("cache/x.json")), TOOL.absolute("cache/x.json"),
                         "the normalisation has to be a fixed point, or two lanes disagree")

    def test_sha256_file_digests_a_real_file(self) -> None:
        digest = TOOL.sha256_file(os.path.join(HERE, "test_advrender_visual_check.py"))
        self.assertEqual(len(digest), 64)
        self.assertEqual(digest, digest.lower())
        int(digest, 16)

    def test_plain_turns_numpy_answers_into_json_values(self) -> None:
        payload = {"a": np.int64(3), "b": np.float32(1.5), "c": np.array([[1.0, 2.0]]),
                   "d": (np.bool_(True), np.uint8(2)), "e": {"f": np.bool_(False)}}
        text = json.dumps(TOOL.plain(payload))
        self.assertIn("true", text)
        self.assertNotIn("bool_", text)
        self.assertEqual(TOOL.plain(payload)["c"], [1.0, 2.0],
                         "a matrix in a manifest is a flat number list, never a repr")

    def test_pose_matches_only_when_every_lane_reads_back(self) -> None:
        pose = {"target": [0.0, 1.0, 0.0], "distance": 6.78, "yaw": 0.5, "pitch": 0.2,
                "up": [0.0, 1.0, 0.0]}
        self.assertTrue(TOOL.pose_matches(dict(pose), pose))
        self.assertFalse(TOOL.pose_matches(dict(pose, distance=7.0), pose))
        self.assertFalse(TOOL.pose_matches(dict(pose, target=[0.0, 1.0, 0.5]), pose))
        self.assertFalse(TOOL.pose_matches({"distance": 6.78}, pose),
                         "a pose missing a lane is not the same pose, it is an unproven one")

    def test_printable_notes_keeps_claims_and_elides_bookkeeping(self) -> None:
        notes = ["reset for taa.enable changed state", "hi-z pyramid cleared: enable changed",
                 "shadow.bias is 3.6 map texels, past the 1 to 3 texel budget",
                 "1 draws shaded nothing this frame (screen_rect)"]
        keep, elided = TOOL.printable_notes(notes)
        self.assertEqual(len(keep), 2, keep)
        self.assertIn("budget", keep[0], "a note that accuses the pipeline stays on the terminal")
        self.assertIn("shaded nothing", keep[1])
        self.assertEqual(elided, 2, elided)
        self.assertEqual(TOOL.printable_notes([]), ([], 0))

    def test_resolve_asset_refuses_a_path_that_is_not_a_file(self) -> None:
        with self.assertRaises(TOOL.UsageError) as caught:
            TOOL.resolve_asset("no/such/tree.atree")
        self.assertIn("neither a shipped tier", str(caught.exception))

    def test_a_tier_that_is_not_checked_out_names_the_variable_that_fixes_it(self) -> None:
        """The asset trap the wave keeps falling into: ``assets/`` is gitignored."""
        class Stub(object):
            @staticmethod
            def has_asset(tier):
                return False

            @staticmethod
            def asset_file(tier):
                raise AssertionError("must not be asked when the asset is absent")

        real = TOOL.harness
        TOOL.harness = Stub()
        try:
            with self.assertRaises(TOOL.UsageError) as caught:
                TOOL.resolve_asset("d")
        finally:
            TOOL.harness = real
        message = str(caught.exception)
        self.assertIn("ATREEVIEWER_ASSETS", message)
        self.assertIn("gitignored", message)
        self.assertIn("D", message, "the refusal has to say which tier it wanted")

    def test_main_refuses_before_it_costs_a_device_or_an_asset(self) -> None:
        cases = [("unknown state", ["--state", "nope"]),
                 ("key that does not exist", ["--set", "bogus.key=1"]),
                 ("value the table rejects", ["--set", "shadow.samples=15"]),
                 ("a set under arp off", ["--arp", "off", "--set", "gtao.enable=false"]),
                 ("a size that is not WxH", ["--size", "wide"]),
                 ("a size too small", ["--size", "8x8"]),
                 ("a preset contradicted", ["--state", "mesh_on", "--arp", "off"]),
                 ("a compare of nothing", ["--state", "mesh_on", "--compare", "mesh_on", "gone"]),
                 ("a reference not captured", ["--state", "mesh_on", "--reference", "mesh_off"]),
                 ("a fill out of range", ["--fill", "5"]),
                 ("a negative crop", ["--crop", "-1"]),
                 ("a frame count below one", ["--frames", "0"]),
                 ("an orbit that is not a pair", ["--orbit", "-1"])]
        for label, argv in cases:
            code, text = _quiet_main(["--asset", "no/such.atree"] + argv)
            self.assertEqual(code, TOOL.EXIT_USAGE, "%s left by %d with %r" % (label, code, text))
            self.assertIn("arp_visual_check:", text)
            self.assertEqual(len([line for line in text.splitlines() if line.strip()]), 1,
                             "a refusal is ONE line for %s: %r" % (label, text))
            text.encode("ascii")

    def test_a_missing_asset_leaves_by_its_own_code_and_writes_nothing(self) -> None:
        out = os.path.join(ROOT, "cache", "selftest", "advvisual_refusal")
        code, text = _quiet_main(["--asset", "no/such/tree.atree", "--out", out])
        self.assertEqual(code, TOOL.EXIT_NO_ASSET, text)
        self.assertIn("neither a shipped tier", text)
        self.assertFalse(os.path.exists(out),
                         "a run that photographed nothing must not leave a directory behind")

    def test_the_listing_verbs_answer_without_a_device(self) -> None:
        code, text = _quiet_main(["--list-states"])
        self.assertEqual(code, TOOL.EXIT_OK, text)
        presets = json.loads(text)
        self.assertEqual([p["name"] for p in presets], [str(p["name"]) for p in TOOL.STATE_PRESETS])
        code, text = _quiet_main(["--list-keys"])
        self.assertEqual(code, TOOL.EXIT_OK, text)
        self.assertIn("ground.enable", text)
        self.assertIn("[gated]", text)
        self.assertEqual(len(text.splitlines()), TOOL._key_count(),
                         "the listing has to cover the whole table or say which part it skipped")


if __name__ == "__main__":
    unittest.main()
