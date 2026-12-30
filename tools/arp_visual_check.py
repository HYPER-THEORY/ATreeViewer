r"""Visual verification harness for the ARP side path: PNGs, crops, numbers, verdicts.

Why this tool exists
--------------------
Six fixers and one coordinator are each rewriting a stage of
``atreeviewer/render/advrender`` and every one of them has to answer the same question
twice -- "what does the picture look like now" -- and the repository had no way to ask it.
``tools/gpu_frame_time.py`` writes PNGs but its whole purpose is milliseconds, so it frames the
asset the way ``camera fit`` does and reports a tree at 3.1% of a 1280x720 field (measured here:
coverage 0.03137 over tier D's 146 leaves), which is not a picture a person can judge.
``tools/visual_acceptance.py`` writes reviewable PNGs but only of the real Qt window and only of
the shipped states, so it cannot photograph one ARP switch moved by one key, and neither tool
takes ARP *parameters* as input at all. This tool is the missing instrument: one command, any ARP
state, and out comes a frame-filling PNG, a nearest-neighbour crop of the subject, a labelled
side-by-side against another named state, and a row of numbers a reviewer can check against the
image with their own eyes.

The numbers are chosen because each one has already caught a real defect here, and each one is
computable from the pixels alone:

``coverage``      Share of the frame that is not the contract background, measured with
                  ``tests.harness._foreground_mask`` against ``render/background.py`` for THIS
                  frame's ``view``/``proj``. It is the number that says whether a picture is
                  reviewable at all, and it is printed beside ``subject_extent`` -- the share of the
                  frame the subject's projected BOX spans -- because a tree is not a solid object.
                  ``camera fit`` leaves tier D at extent 0.374 and coverage 0.031, which is a canopy
                  nine pixels across; this tool's fit step walks it out to extent 0.763 and the
                  canopy still covers 0.120 of the frame. The box is what a reviewer judges and the
                  coverage says how much of it is leaf, so both are reported and neither stands in
                  for the other.
``edge_energy``   Mean absolute horizontal plus vertical gradient, averaged over the three colour
                  channels. This is the number that exposed the ARP blur, measured at 1280x720 over
                  tier D's 146 leaves at the fitted pose: 5.0617 shipped against 2.5751 with ARP on,
                  ratio 0.5087 -- the same claim the coordinator's 4.043 against 2.142 makes, about
                  half the detail either way. Turning TAA off lifts it to 3.2282 (ratio 0.6377),
                  which locates the loss in two places: the base path throws away a third of the
                  sharpness and the accumulation takes another fifth of what is left. A pipeline that
                  shades correctly and then blurs the result scores clean on every other column in
                  this table, so this column is the one an ``--check`` run leans on.
``ratio``         Each state's edge energy over the reference's -- the claim itself rather than two
                  numbers the reader has to divide by hand.
``alpha0``        Fraction of texels whose alpha is zero, i.e. that no pass ever wrote. The
                  repository already treats 0.001 as a defect (``gpu_frame_time.MAX_TRANSPARENT_
                  FRACTION``, ``visual_acceptance.ARP_GROW_MAX_TRANSPARENT``) and this tool refuses
                  at the same ceiling rather than inventing a third number. Measured 0.0 for every
                  state in the grid, ARP on and ARP off alike, which is what a full-coverage
                  visibility pass is supposed to look like.
``black``         Fraction of pixels at or under 8 on every channel. A cleared-to-black target reads
                  as FULLY covered to a non-background count -- the guard in
                  ``gpu_frame_time.MAX_BLACK_FRACTION`` exists because that exact mistake happened to
                  an ARP readback -- so coverage and blackness are always reported together. Measured
                  2e-06 (ground on) to 4e-04 (light rotated): that is a dark sky, not a cleared
                  target, and the two columns together are what let a reader tell them apart.
``mean_rgb``      The three channel means, which is how "ARP on is darker" becomes a number: 96/108/122
                  shipped against 90/102/116 with ARP on, six LSB down on all three channels, and the
                  rotated light at 87/99/113.
``bins``          Distinct colour bins at a 16-wide quantization: one flat shade is the shape of a
                  pass that did not run, and a dithered gradient is not enough to hide it. Measured
                  179 (rotated light, the flattest) to 255 (TAA off, the richest).
``silhouette``    XOR of two states' foreground masks: how much of the picture one state put
                  somewhere the other did not. Measured 0.0067 to 0.0095 between the shipped pipeline
                  and every ARP row -- the geometry agrees, the shading does not -- against 0.615 when
                  the ground plane switches on, which is the pair of readings that shows the ceiling
                  has teeth in both directions.
``lever``         Mean absolute colour difference of a state against the same state with its overrides
                  removed. A switch that moves no pixel at all is the failure
                  ``tools/gpu_frame_time_baseline.json`` recorded 120 times over, and this is the
                  column that sees it in the picture rather than in the encoder labels. The four
                  numbers below are FRAME-FILLED -- the default grid, subject fitted to the frame --
                  and a lever does not survive a change of framing, because a switch that darkens a
                  surface has to move texels to register: measured 17.29 LSB for ``ground.enable``,
                  4.88 for a rotated ``light.dir``, 2.11 for ``taa.enable=false`` and 1.74 for
                  ``gtao.enable=false``. Quote those only beside the word frame-filled. The AO term
                  in particular is several times weaker in the acceptance framing (``--no-fit``, the
                  default 146 leaves at 0.12 coverage), so a lever measured there is a different
                  number and has to be measured, not carried over from this sentence.
``temporal``      Mean absolute difference of consecutive frames of a STATIC state, one row per pair,
                  plus ``settled`` -- the first pair index from which three consecutive pairs all sit
                  under :data:`TEMPORAL_EPSILON`. This is where the build's second real defect lives:
                  an ARP-off frame repeats BYTE EXACTLY (0.0 LSB) and an ARP frame with TAA off does
                  too, but an ARP frame with TAA on never repeats -- 1.37 to 3.32 LSB across all eleven
                  pairs of twelve frames, with no decay -- while ``stats()["arp"]`` reports
                  ``accumulated_frames`` at its target of 32 and ``convergence_frames`` still 0.
                  Sampling without re-pushing the scene between frames gives the same spread, so the
                  motion is the accumulation's and not the harness's. A row reading ``settled: None`` is
                  a picture that was still moving when the PNG was taken.
``pumped_frames`` How many frames the seam drew on the state's behalf before a readback returned: 31
                  for every ARP-on row here, because ``ViewerRenderer.read_pixels`` fills a history of
                  32 before it keys its memo, against 0 for ARP off. Twelve SAMPLED frames are
                  therefore forty-four DRAWN frames, and a convergence claim that ignored the pump
                  would be quoting a frame count the pipeline never reached.

What it refuses
---------------
* No asset. ``assets/`` is gitignored, so a checkout can be missing tier D; the tool prints one
  ASCII line naming ``ATREEVIEWER_ASSETS`` and leaves by :data:`EXIT_NO_ASSET`. It will not
  photograph a synthetic replica and call it the shipped bake -- this tool's whole output is
  pictures somebody will read as THE TREE.
* No device. :data:`EXIT_NO_DEVICE`, one line, and nothing is written.
* A state the renderer says it ignored. A key the parameter table gates behind a switch that is
  off is refused with the table's own sentence (:func:`advrender.params.gate_reason`) followed by
  the keys to type (:func:`gate_keys`), and
  :data:`EXIT_STATE_IGNORED`; a ``--set`` under ``--arp off`` is refused at parse time, before a
  device is asked for, because a PNG of a state that never reached a frame is the most convincing
  kind of wrong evidence. A non-colour ``--channel`` named by the caller under ARP on is refused the
  same way, from the renderer's own note -- that frame is drawn from the visibility buffer and the
  channel never reached it -- and the PNG is still written and listed, with the sentence in the row's
  ``ignored`` lane, because withholding a picture is a worse service to a reviewer than labelling one.
* An unreviewable frame: coverage below :data:`MIN_COVERAGE_FRACTION`, black at or above
  :data:`MAX_BLACK_FRACTION`, texels at or above :data:`MAX_ALPHA0_FRACTION`, or a frame that
  raised. Those are ``defects``, they are printed under the table, and they make a state
  contribute nothing to a ``--check`` verdict instead of passing on vacuity.

Usage
-----
::

    PY=/c/Users/tianyi.he/AppData/Local/Programs/Python/Python311/python.exe
                                          # plain "python" on this box is 3.9 and has no wgpu
    # assets/ is gitignored and exists only in the main checkout, so a worktree must point at it
    export ATREEVIEWER_ASSETS="F:/PerLeafLab/ATreeViewer/assets/yoshino_cherry_01"

    # the six states the wave argues over, frame-filled: one PNG, one crop, two sheets each
    $PY tools/arp_visual_check.py --out cache/arp_visual_check

    # the same grid as a verdict instead of a report: exits 6 on the blur, 5 on an ignored key
    $PY tools/arp_visual_check.py --out cache/arp_visual_check --check

    # the default 146-leaf acceptance framing, tree at 0.031 coverage as the millisecond rows see it
    $PY tools/arp_visual_check.py --no-fit --state mesh_off --state mesh_on

    # all 296 storing nodes, voxel LOD0, and a tighter frame
    $PY tools/arp_visual_check.py --node-set all --arm voxel0 --fill 0.9

    # one ad-hoc state, named
    $PY tools/arp_visual_check.py --arp on --name dfao_off --set dfao.enable=false

    # a preset plus one key, and a gate on the result
    $PY tools/arp_visual_check.py --state mesh_off --state mesh_on \
        --define mesh_on=shadow.enable=false --check

    # one state and one pair, the cheapest way to answer "did my change move the picture"
    $PY tools/arp_visual_check.py --arp on --name my_fix --set dfao.range=0.4 \
        --state mesh_on --compare mesh_on my_fix

    # a pair nobody else asked for
    $PY tools/arp_visual_check.py --state mesh_on --state gtao_off --compare mesh_on gtao_off

Exit codes: ``0`` every state captured and every requested claim held, ``1`` bad usage or a value
the ARP table refuses, ``2`` internal, ``3`` no wgpu device, ``4`` no asset, ``5`` a state the
pipeline reports it ignored, ``6`` ``--check`` and a threshold was crossed, ``7`` a frame raised or
could not be read back. Precedence is 1, 4, 3, 7, 5, 6, 0: a run that could not photograph anything
does not get to also report a breach. Without ``--check`` the thresholds are still computed, printed
and written to the manifest as ``violations``, and the run leaves 0 -- a report and a verdict are
different asks, and the six states of a sweep are a report.

Two ways this gate used to certify nothing, both closed. A ``--check`` run whose every row is the
reference itself compared no row against any other -- its ``ratio`` column is a dash by design, since
nothing is a quotient of itself -- and left 0; it now says so and leaves 6, because a table nobody was
measured against is not a verdict. And a temporal table that never settles used to gate only if the
caller remembered to pass ``--converge-within``, so the printed ``temporal: NOT SETTLED`` line rode
along with exit 0 -- history that never stops moving is now a violation with or without a ceiling,
and the ceiling only decides the case where it did settle, late.

Note what the DEFAULT floor does to the build this file landed on: :data:`MIN_EDGE_RATIO` is 0.75 and
every ARP row measured between 0.4553 and 0.6377, so ``--check`` on the shipped grid exits 6 with
five violations naming the blur. That is the harness working, not a broken harness, and the floor was
deliberately not lowered until the numbers moved: a check that passes the picture it was written
beside has stopped being a check.

This is a tool, not a test: nothing in ``tests/`` imports it, and the suite that pins it
(``tests/test_advrender_visual_check.py``) exercises the pure metric, fit, state and threshold
functions without driving a device, per the boundary ``tests/test_static_checks.py`` keeps.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)
for _entry in (REPO_ROOT, HERE):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import numpy as np  # noqa: E402

from tests import harness  # noqa: E402

# -----------------------------------------------------------------------------
# exit codes and ceilings
# -----------------------------------------------------------------------------

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_INTERNAL = 2
EXIT_NO_DEVICE = 3
EXIT_NO_ASSET = 4
EXIT_STATE_IGNORED = 5
EXIT_CHECK_FAILED = 6
EXIT_CAPTURE_FAILED = 7

#: The channel a reviewable picture is drawn under. ``channels.DEFAULT_CHANNEL`` is
#: ``vertex_normal`` -- packed normals, where no material colour exists to judge -- so this tool
#: defaults to the colour channel the way ``gpu_frame_time.PICTURE_CHANNEL`` does.
PICTURE_CHANNEL = "base_color"

#: Below this the frame has no subject in it, which makes every other column vacuous. Same floor
#: as ``gpu_frame_time.MIN_COVERAGE_FRACTION``, for the same reason: a forgotten ``draw_nodes``
#: produced a flattering table here once, and it produces a flattering picture the same way.
MIN_COVERAGE_FRACTION = 0.001

#: Texels no pass ever wrote. One ceiling, four places: this file,
#: ``gpu_frame_time.MAX_TRANSPARENT_FRACTION``, ``visual_acceptance.ARP_GROW_MAX_TRANSPARENT``
#: and the manifest key ``thresholds.max_alpha0``.
MAX_ALPHA0_FRACTION = 0.001

#: At or above this a readback is "this harness cannot photograph it", not "a dark picture".
MAX_BLACK_FRACTION = 0.95

#: ARP-on edge energy as a fraction of the reference's edge energy. Three quarters, and the number
#: is set from what the shipped build actually scores rather than from what would pass: at 1280x720
#: over tier D's 146 leaves at the fitted pose, the reference (``mesh_off``) measures 5.0617 and the
#: ARP rows measure 2.6209 with TAA on (ratio 0.5178), 2.5402 with GTAO off (0.5018), 2.7338 with the
#: ground on (0.5401), 2.3026 with the light rotated (0.4549) and 3.2282 with TAA off (0.6377). A
#: floor at 0.50 would call a picture with HALF the shipped detail a pass, so the floor sits above
#: every one of those readings and the run that recorded them left by
#: :data:`EXIT_CHECK_FAILED` with five violations. The TAA-off row is the useful half of the
#: evidence: the base path loses about 36% of the sharpness and the accumulation loses a further 12%.
#:
#: READ THIS FLOOR WITH THE FORMATION RULE BELOW, which the first version of this note did not
#: know about and which changes what every one of those five numbers means. ``mesh_off`` is drawn at
#: :data:`PICTURE_CHANNEL` = ``base_color``, and an ARP-off frame honours that: pass A answers
#: ``linear_to_srgb(surf.base_color)`` -- the raw unlit albedo, no light, no shadow, no AO, no tone
#: map. An ARP-on frame CANNOT answer it: ``advrender/pipeline.py`` states the channel selection has
#: no effect because ARP binds the frame block with the channel forced and replaces pass A with its
#: own lit -> AO-composited -> tone-mapped -> TAA/SMAA chain. So a ratio across the two is a ratio
#: between two image FORMATIONS, and it moves with the subject's content rather than with its
#: sharpness: a textured leaf card loses albedo steps to shading (0.5087 measured) while a
#: flat-coloured voxel box GAINS per-face shading steps the albedo view does not have (1.1176
#: measured). Both readings are on the same pipeline with the same AA, so neither one is a blur.
#: The sharpness baseline is an ARP-on state, not ``mesh_off``. Measured on tier D at 1280x720 with
#: the fitted pose, against the reference, and re-measured against ARP's own bare frame:
#:
#:   mesh_on                                  2.5751  0.5087
#:   --define mesh_on=taa.enable=false        3.2282  0.6378   the accumulation costs 20%
#:   + --define mesh_on=smaa.threshold=1.0    4.4783  0.8847   SMAA-lite costs a further 28%
#:   + gtao/dfao/contact/shadow enable=false  5.5413  1.0948   the AO and shadow terms 19% more
#:
#: That last row is ARP ON and ABOVE the shipped unlit albedo, so nothing in the mesh visibility
#: raster or the shade pass is losing detail: the whole 0.51 is the post and AO chain plus the
#: formation difference. Use ``--reference <an arp-on state>`` for a sharpness claim, and treat a
#: cross-formation ratio as a formation statement.
MIN_EDGE_RATIO = 0.75

#: What a frame's luminance is made of, which is what decides whether two frames' edge energies are
#: comparable at all. See the note on :data:`MIN_EDGE_RATIO`.
FORMATION_UNLIT = "unlit-channel"
FORMATION_LIT = "arp-lit"


def formation_of(arp: Any) -> str:
    """``unlit-channel`` for a shipped frame at a material channel, ``arp-lit`` for an ARP frame."""
    return FORMATION_LIT if bool(arp) else FORMATION_UNLIT


def cross_formation_note(row: Dict[str, Any],
                         reference: Optional[Dict[str, Any]]) -> str:
    """Why this pair's edge ratio is not a blur measurement, or ``""`` when it is a fair pair.

    Two frames of the same formation differ only in what the pipeline did to the same picture, so
    their edge-energy ratio measures detail. Two frames of different formations differ in whether
    the light, the AO terms, the tone operator and the AA stages ran AT ALL, and the ratio measures
    that instead. The sentence names the state that would be a fair baseline.
    """
    left = str((reference or {}).get("formation") or "")
    right = str(row.get("formation") or "")
    if not left or not right or left == right:
        return ""
    return ("%s is %s and the reference %s is %s, so this ratio compares two image formations "
            "rather than two levels of detail: use an %s state as --reference for a sharpness claim"
            % (row.get("name"), right, (reference or {}).get("name"), left, right))


#: Fraction of the frame two states' foreground masks may disagree on. ``harness.
#: assert_silhouette_close`` uses a 0.05 coverage delta for the same class of claim, so this tool
#: borrows that number instead of adding a fourth opinion about what "the same tree" means.
MAX_SILHOUETTE_MISMATCH = 0.05

#: The smallest mean absolute colour difference that counts as a lever having MOVED. A state whose
#: overrides leave a frame within this of its baseline did not do what its name claims. Measured
#: headroom against ``mesh_on`` at 1280x720 over the fitted pose: ``ground.enable`` moves 17.70 LSB,
#: ``light.dir`` rotated moves 4.82, ``taa.enable=false`` moves 2.33, ``gtao.enable=false`` moves
#: 1.85, and an inert key moves 0.0 -- so the floor has an order of margin under the smallest real
#: lever in the table and still catches the switch that reaches no pixel at all.
MIN_LEVER_DIFF = 0.5

#: One frame pair of a static state counts as settled below this mean absolute LSB per channel.
#: Measured on this build: an ARP-off frame repeats BYTE EXACTLY (0.0) and an ARP-on frame with TAA
#: off does too, while an ARP-on frame with TAA on sits between 1.37 and 3.32 forever -- so the
#: epsilon separates the states that repeat from the one that does not with room on both sides, and
#: a run that reports "NOT SETTLED" for an accumulation is reporting what the seam actually did.
TEMPORAL_EPSILON = 0.5

#: How many consecutive settled pairs the convergence claim needs before it is stated.
TEMPORAL_WINDOW = 3

#: Frames sampled per state. The last is the PNG, the pairs between them are the temporal table.
DEFAULT_FRAMES = 12

#: The shipped acceptance size, so the numbers line up with the millisecond rows.
DEFAULT_SIZE = "1280x720"

#: The subject's projected box should span this much of the frame after the fit step.
DEFAULT_FILL = 0.80

#: Zoom steps the fit loop may take in either direction, and how many times it re-measures. One
#: step is ``OrbitCamera.zoom``'s 0.9 distance factor, so 40 steps is 0.9^40 = 0.015x.
MAX_ZOOM_STEPS = 40
FIT_PASSES = 3

#: A crop is the subject's own box, padded, but never more of the frame than this. The cap exists
#: because a crop of the WHOLE frame is a rescaled duplicate of the PNG, and it is set so a 3x
#: magnification of the crop still fits :data:`CROP_MAX_SIDE`: at 1280x720 the cap is a 480x480
#: window. The fitted tree's own box is 0.475 of the frame (measured), so the lane lands on its
#: shrink-to-cap fallback for every fitted state and on the tight box for the ``--no-fit`` one.
MAX_CROP_AREA_FRACTION = 0.25
CROP_PAD_FRACTION = 0.06
CROP_FACTOR = 3
CROP_MAX_SIDE = 1800

#: Pixels of dark gutter between two halves of a comparison sheet, and the caption band above each
#: half. The band keeps the labels off the pixels the reviewer came to look at.
STITCH_GAP = 12
STITCH_BAND = 26

#: How many renderer notes one printed row carries. The seam emits up to thirty per state and most
#: of them are invalidation bookkeeping ("reset for taa.enable changed", "hi-z pyramid cleared: ..."),
#: which belongs in the manifest and not in a table a person reads. A note that claims something about
#: the PICTURE -- a budget exceeded, a draw that shaded nothing, a caster skipped, a channel or overlay
#: that was not applied -- survives the filter regardless of where in the list it sits.
NOTE_PRINT_CAP = 10
NOTE_BOOKKEEPING = ("reset for ", "cleared:", "cleared (", "cache dropped")
NOTE_CLAIMS = ("budget", "shaded nothing", "skipped", "not applied", "no effect", "not drawn",
               "smaa", "refus", "did not", "no geometry", "draw table")


def printable_notes(notes: Sequence[str], cap: int = NOTE_PRINT_CAP) -> Tuple[List[str], int]:
    """The notes worth a line of terminal, and how many were left in the manifest."""
    claims = [str(text) for text in notes or []
              if any(word in str(text).lower() for word in NOTE_CLAIMS)]
    rest = [str(text) for text in notes or []
            if not any(word in str(text).lower() for word in NOTE_CLAIMS)
            and not any(word in str(text).lower() for word in NOTE_BOOKKEEPING)]
    keep = claims + rest
    return keep[:max(0, int(cap))], max(0, len(notes or []) - len(keep))


#: Wall clock a whole run may take before it stops and writes what it got. A sweep that dies at
#: frame 60 of state five with no manifest is a sweep that never ran.
DEFAULT_BUDGET_S = 240.0

DEFAULT_OUT_SUBDIR = "arp_visual_check"

#: ``light_rot`` asks for this direction: the table default (0.466, 0.744, 0.478) turned 140
#: degrees about world up at the same elevation, kept a unit vector so the ABI normalises it to
#: itself. Named here because a reader of a PNG has to be able to tell what was moved without
#: opening the preset table.
ROTATED_LIGHT_DIR = "-0.05,0.744,-0.666"

#: The states the wave argues over, in capture order. The FIRST is the reference every other one
#: is measured and sheeted against, which is why the shipped pipeline comes first.
STATE_PRESETS: Tuple[Dict[str, Any], ...] = (
    {"name": "mesh_off", "arp": False, "arm": "mesh", "node_set": "leaves", "sets": (),
     "why": "the shipped path at the same pose: the reference for every other row"},
    {"name": "mesh_on", "arp": True, "arm": "mesh", "node_set": "leaves", "sets": (),
     "why": "ARP with the 49-key table on its declared defaults"},
    {"name": "ground", "arp": True, "arm": "mesh", "node_set": "leaves",
     "sets": (("ground.enable", "true"),),
     "why": "the analytic plane, which exists only inside an ARP frame"},
    {"name": "light_rot", "arp": True, "arm": "mesh", "node_set": "leaves",
     "sets": (("light.dir", ROTATED_LIGHT_DIR),),
     "why": "the key the shadow and shading lanes read, moved off the default"},
    {"name": "gtao_off", "arp": True, "arm": "mesh", "node_set": "leaves",
     "sets": (("gtao.enable", "false"),),
     "why": "one AO term taken away on its own, which is what an AO lane must prove it does"},
    {"name": "taa_off", "arp": True, "arm": "mesh", "node_set": "leaves",
     "sets": (("taa.enable", "false"),),
     "why": "the accumulation switched off, so the temporal table shows what TAA was buying"},
)

#: Presets that were ASKED to change the picture, so a silhouette ceiling is not a sentence about
#: them: their whole point is a different frame.
CHANGE_EXPECTING = ("ground", "light_rot")


class UsageError(RuntimeError):
    """A refusal the caller can fix on the command line, before anything is paid for."""


# -----------------------------------------------------------------------------
# pixel metrics -- pure, numpy only, no device and no renderer anywhere near them
# -----------------------------------------------------------------------------


def _rgb(pixels: Any) -> np.ndarray:
    """``(H, W, 3)`` int32 view of a readback, without writing to the caller's buffer."""
    array = np.asarray(pixels)
    if array.ndim != 3 or array.shape[2] < 3:
        raise ValueError("a frame is (H, W, >=3), got %s" % (array.shape,))
    return array[:, :, :3].astype(np.int32)


def subject_mask(pixels: Any, view: Any = None, proj: Any = None) -> np.ndarray:
    """``(H, W)`` bool of the pixels that are not the contract background for this camera.

    Delegated to ``tests.harness._foreground_mask`` on purpose: that is the mask the coverage
    assertions of the whole suite are built on, and a harness that invented its own background
    test would grade the same PNG two ways.
    """
    return harness._foreground_mask(np.asarray(pixels), view, proj)


def edge_energy(pixels: Any) -> float:
    """Mean absolute horizontal plus vertical gradient, averaged over the colour channels.

    A sharpness measure, not an edge detector: a black-to-white step over one pixel scores about
    255 there and a three pixel blur of it scores roughly a third of that. It is the only lane in
    this table that can see ARP shading a correct picture with half the detail, and it is reported
    as a mean over the channels rather than a sum so that a greener picture cannot read as a
    sharper one.
    """
    rgb = _rgb(pixels).astype(np.float64)
    if rgb.shape[0] < 2 or rgb.shape[1] < 2:
        return 0.0
    horizontal = np.abs(np.diff(rgb, axis=1))
    vertical = np.abs(np.diff(rgb, axis=0))
    return round(float(horizontal.mean() + vertical.mean()) / 2.0, 4)


def black_fraction(pixels: Any, floor: int = 8) -> float:
    """Share of pixels whose brightest channel is under ``floor``.

    A cleared-to-black target and a genuinely dark picture are different claims, and this tool has
    to tell them apart because the coverage mask counts black as foreground.
    """
    rgb = _rgb(pixels)
    if not rgb.size:
        return 0.0
    return round(float((rgb.max(axis=2) < int(floor)).mean()), 6)


def alpha_zero_fraction(pixels: Any) -> Optional[float]:
    """Share of texels with ``alpha == 0``, or ``None`` when the frame carries no alpha.

    ``None`` is a distinct answer from 0.0: a three channel buffer was NOT measured, and a caller
    that read it as clean would be reporting a guard it never ran.
    """
    array = np.asarray(pixels)
    if array.ndim != 3 or array.shape[2] < 4:
        return None
    return round(float((array[:, :, 3] == 0).mean()), 6)


def alpha_zero_count(pixels: Any) -> Optional[int]:
    """How many texels no pass wrote, or ``None`` for a buffer with no alpha to ask about."""
    array = np.asarray(pixels)
    if array.ndim != 3 or array.shape[2] < 4:
        return None
    return int(np.count_nonzero(array[:, :, 3] == 0))


def mean_rgb(pixels: Any) -> List[float]:
    """The three channel means to one decimal, which is what a reviewer can eyeball."""
    rgb = _rgb(pixels)
    return [round(float(rgb[:, :, c].mean()), 1) for c in range(3)]


def distinct_colors(pixels: Any, quantize: int = 16) -> int:
    """How many ``quantize``-wide colour bins the frame touches.

    One flat fill is the shape of a pass that did not run, and a histogram of exact bytes would
    call a dithered gradient rich. Packed into int64 rather than ``np.unique(axis=0)`` for the
    reason ``cli/controller._unique_row_counts`` records: 152 ms down to 0.6 ms on a 1024x1024
    frame, because numpy cannot use its 1-D sort path along an axis.
    """
    rgb = _rgb(pixels)
    step = max(1, int(quantize))
    quantized = (rgb // step) * step
    flat = quantized.reshape(-1, 3).astype(np.int64)
    if not flat.size:
        return 0
    low, high = int(flat.min()), int(flat.max())
    if low < 0 or high >= 65536:
        return int(len(np.unique(flat, axis=0)))
    packed = (flat[:, 0] << 32) | (flat[:, 1] << 16) | flat[:, 2]
    return int(len(np.unique(packed)))


def mean_abs_difference(left: Any, right: Any) -> float:
    """Mean absolute colour difference of two frames, in LSB per channel per pixel.

    The temporal lane's unit and the centre-region lane's unit at once. Shapes have to match: a
    caller comparing two sizes is comparing nothing and gets a ``ValueError`` rather than a number.
    """
    a = _rgb(left)
    b = _rgb(right)
    if a.shape != b.shape:
        raise ValueError("frames differ in shape: %s vs %s" % (a.shape, b.shape))
    return round(float(np.abs(a - b).mean()), 4)


def silhouette_mismatch(left: Any, right: Any, left_camera: Sequence[Any] = (),
                        right_camera: Sequence[Any] = ()) -> Dict[str, Any]:
    """How far two states' silhouettes part company, plus each coverage and the pixel delta.

    The ``view``/``proj`` pairs select the background model, so a pair taken at one camera needs no
    arguments and a pair taken at two must hand over both -- the same rule
    ``harness.compare_frames`` follows. The headline number is the XOR share, which is the honest
    unit for "the ground plane appeared": a coverage delta alone cannot see a state that added a
    patch here and lost one there.
    """
    left_view, left_proj = harness._camera_pair(tuple(left_camera or ()) or None)
    right_view, right_proj = harness._camera_pair(tuple(right_camera or ()) or None)
    a = subject_mask(left, left_view, left_proj)
    b = subject_mask(right, right_view, right_proj)
    if a.shape != b.shape:
        raise ValueError("frames differ in shape: %s vs %s" % (a.shape, b.shape))
    return {
        "coverage_left": round(float(a.mean()), 5),
        "coverage_right": round(float(b.mean()), 5),
        "silhouette_mismatch": round(float(np.logical_xor(a, b).mean()), 5),
        "mean_abs_diff": mean_abs_difference(left, right),
    }


def mask_box(mask: Any) -> Optional[Tuple[int, int, int, int]]:
    """Tight ``(x0, y0, x1, y1)`` box around a truthy mask, or ``None`` when it is empty."""
    ys, xs = np.nonzero(np.asarray(mask))
    if xs.size == 0:
        return None
    return (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1)


def crop_box(mask: Any, max_area_fraction: float = MAX_CROP_AREA_FRACTION,
             pad_fraction: float = CROP_PAD_FRACTION) -> Dict[str, Any]:
    """The box a crop should take, and the reason it is that box.

    A tight box around the subject padded by ``pad_fraction`` of its own size is what a reviewer
    asked for. When the subject's box is larger than the cap -- the fitted tree's is 0.475 of the
    frame against a 0.25 cap -- the lane keeps the box's ASPECT, shrinks it to the cap and centres
    the result on the subject's own centre rather than on the frame's, because a fixed square at the
    frame centre is a crop of wherever the camera happens to point. The clamping shifts the window
    inside the frame instead of shrinking it, so the crop area stays at the cap. An empty mask gets
    the centred region too, with a note, rather than a zero-sized crop that PIL would either reject
    or pad into a lie.
    """
    mask = np.asarray(mask)
    height, width = int(mask.shape[0]), int(mask.shape[1])
    limit_area = max(1.0, float(width) * float(height) * float(max_area_fraction))
    box = mask_box(mask)
    why = "subject bbox"
    box_is_empty = box is None
    if box is None:
        box = (0, 0, width, height)
        why = "no subject pixels; centred fallback"
    x0, y0, x1, y1 = box
    pad_x = int(round((x1 - x0) * pad_fraction))
    pad_y = int(round((y1 - y0) * pad_fraction))
    x0 = max(0, x0 - pad_x)
    y0 = max(0, y0 - pad_y)
    x1 = min(width, x1 + pad_x)
    y1 = min(height, y1 + pad_y)
    area = float(max(1, x1 - x0)) * float(max(1, y1 - y0))
    if area > limit_area:
        why = "subject box is %.3f of the frame, over the %.3f crop cap; shrunk to the cap and " \
              "centred on the subject" % (area / (float(width) * float(height)),
                                          float(max_area_fraction))
        bw = max(1, x1 - x0)
        bh = max(1, y1 - y0)
        new_w = int(round(math.sqrt(limit_area * float(bw) / float(bh))))
        new_h = int(round(limit_area / float(max(1, new_w))))
        new_w = max(1, min(new_w, width))
        new_h = max(1, min(new_h, height))
        cx = int(round((x0 + x1) / 2.0))
        cy = int(round((y0 + y1) / 2.0))
        x0 = max(0, min(cx - new_w // 2, width - new_w))
        y0 = max(0, min(cy - new_h // 2, height - new_h))
        x1, y1 = x0 + new_w, y0 + new_h
        if box_is_empty:
            why = "no subject pixels; centred fallback at the crop cap"
    out = (int(x0), int(y0), int(x1), int(y1))
    return {"box": out, "why": why,
            "width": int(out[2] - out[0]), "height": int(out[3] - out[1]),
            "area_fraction": round(float((out[2] - out[0]) * (out[3] - out[1]))
                                   / float(max(1, width * height)), 5)}


def upscale_nearest(pixels: Any, box: Sequence[int], factor: int = CROP_FACTOR,
                    max_side: int = CROP_MAX_SIDE) -> np.ndarray:
    """Crop ``box`` and magnify it nearest-neighbour, resampling no byte of the readback.

    NEAREST is the point: a bilinear or Lanczos upscale INVENTS the mid pixels of every edge, which
    is exactly the artifact :func:`edge_energy` exists to make visible. The factor is lowered rather
    than the box widened when the result would not fit ``max_side``, because a reviewer opening a
    4000x2200 PNG sees a downscaled preview and loses the magnification they asked for.
    """
    from PIL import Image

    array = np.ascontiguousarray(np.asarray(pixels))
    x0, y0, x1, y1 = (int(v) for v in box)
    x0 = max(0, min(x0, array.shape[1]))
    x1 = max(x0 + 1, min(x1, array.shape[1]))
    y0 = max(0, min(y0, array.shape[0]))
    y1 = max(y0 + 1, min(y1, array.shape[0]))
    crop = array[y0:y1, x0:x1]
    channels = int(crop.shape[2]) if crop.ndim == 3 else 1
    mode = {4: "RGBA", 3: "RGB", 1: "L"}.get(channels, "RGB")
    if mode == "L":
        crop = crop[:, :, 0]
    image = Image.fromarray(crop, mode)
    want = max(1, int(factor))
    longest = max(image.width, image.height)
    if max_side and longest * want > int(max_side):
        want = max(1, int(int(max_side) // max(1, longest)))
    return np.asarray(image.resize((image.width * want, image.height * want),
                                   Image.Resampling.NEAREST))


def side_by_side(left: Any, right: Any, left_label: str = "", right_label: str = "",
                 gap: int = STITCH_GAP, band: int = STITCH_BAND) -> np.ndarray:
    """One RGB sheet holding two frames, each under a caption, dark gutter between them.

    The captions go in a band ABOVE the pixels rather than over them: a label drawn on the picture
    destroys the thing a reviewer came to compare. Heights are matched by padding, not by rescaling,
    so a sheet can never hide a size change behind a resize.
    """
    from PIL import Image, ImageDraw, ImageFont

    a = np.ascontiguousarray(np.asarray(left)[:, :, :3].astype(np.uint8))
    b = np.ascontiguousarray(np.asarray(right)[:, :, :3].astype(np.uint8))
    height = max(a.shape[0], b.shape[0])
    width = a.shape[1] + b.shape[1] + int(gap)
    sheet = Image.new("RGB", (width, height + int(band)), (24, 26, 30))
    try:
        font = ImageFont.load_default(max(10, int(band) - 12))
    except TypeError:  # pragma: no cover - Pillow before the sized default landed
        font = ImageFont.load_default()
    draw = ImageDraw.Draw(sheet)
    for index, (label, tile, x0) in enumerate(
            ((left_label, a, 0), (right_label, b, a.shape[1] + int(gap)))):
        sheet.paste(Image.fromarray(tile), (int(x0), int(band)))
        text = str(label) if label else ("left" if index == 0 else "right")
        draw.text((int(x0) + 4, 4), text[:120], fill=(232, 236, 240), font=font)
    return np.asarray(sheet)


def frame_metrics(pixels: Any, view: Any = None, proj: Any = None,
                  box_limit: float = MAX_CROP_AREA_FRACTION) -> Dict[str, Any]:
    """Everything a reviewer can check against one PNG, in one dict.

    ``error`` replaces the whole block when the buffer is not a frame at all, because a caller
    holding a failed readback must not be handed a row of zeros to print beside a PASS.
    """
    try:
        array = np.asarray(pixels)
        mask = subject_mask(array, view, proj)
        box = crop_box(mask, max_area_fraction=box_limit)
        alpha0 = alpha_zero_fraction(array)
        return {
            "size": [int(array.shape[1]), int(array.shape[0])],
            "coverage": round(float(mask.mean()), 5),
            "covered_pixels": int(np.count_nonzero(mask)),
            "edge_energy": edge_energy(array),
            "black_fraction": black_fraction(array),
            "alpha0_fraction": alpha0,
            "alpha0_pixels": alpha_zero_count(array),
            "mean_rgb": mean_rgb(array),
            "distinct_rgb_bins": distinct_colors(array),
            "subject_box": list(box["box"]),
            "subject_extent": round(float(max(
                box["width"] / max(1, array.shape[1]),
                box["height"] / max(1, array.shape[0]))), 4),
            "crop_why": box["why"],
        }
    except Exception as exc:
        return {"error": "frame metrics failed (%s)" % one_line(exc)}


# -----------------------------------------------------------------------------
# temporal table and the convergence claim
# -----------------------------------------------------------------------------


def temporal_table(frames: Sequence[Any], epsilon: float = TEMPORAL_EPSILON,
                   window: int = TEMPORAL_WINDOW) -> Dict[str, Any]:
    """Per-pair mean absolute difference of consecutive frames of a static state.

    ``rows`` has one entry per pair and ``frame 1`` is the difference between frame 0 and frame 1,
    which is the only honest indexing for a difference. ``settled_at`` is the first pair index from
    which ``window`` consecutive pairs all sit under ``epsilon``; ``None`` means the run never saw
    that many quiet frames in a row, which is what an unconverged accumulation looks like from the
    outside.
    """
    rows: List[Dict[str, Any]] = []
    for index in range(1, len(frames)):
        try:
            value = mean_abs_difference(frames[index - 1], frames[index])
        except ValueError as exc:
            return {"error": one_line(exc), "rows": rows, "pairs": len(rows),
                    "settled_at": None, "epsilon": float(epsilon), "window": max(1, int(window))}
        rows.append({"frame": index, "mean_abs_diff": value,
                     "settled": bool(value <= float(epsilon))})
    need = max(1, int(window))
    settled_at = None
    run = 0
    for row in rows:
        run = run + 1 if row["settled"] else 0
        if run >= need:
            settled_at = int(row["frame"]) - need + 1
            break
    tail = [row["mean_abs_diff"] for row in rows[-need:]] if rows else []
    return {
        "pairs": len(rows),
        "rows": rows,
        "settled_at": settled_at,
        "epsilon": float(epsilon),
        "window": need,
        "first": rows[0]["mean_abs_diff"] if rows else None,
        "last": rows[-1]["mean_abs_diff"] if rows else None,
        "tail_mean": round(float(np.mean(tail)), 4) if tail else None,
        "max": max([row["mean_abs_diff"] for row in rows], default=None),
    }


def convergence_line(table: Dict[str, Any], within: Optional[int] = None) -> str:
    """One ASCII sentence about whether a static state settled, for the log and the manifest."""
    if table.get("error"):
        return "temporal: not measured (%s)" % table["error"]
    if not table.get("rows"):
        return "temporal: not measured (--frames 1 leaves no frame pair)"
    settled = table.get("settled_at")
    tail = table.get("tail_mean")
    if settled is None:
        return "temporal: NOT SETTLED in %s pairs (last %s, tail mean %s, epsilon %s)" % (
            table.get("pairs"), table.get("last"), tail, table.get("epsilon"))
    if within is not None and int(settled) > int(within):
        return "temporal: settled at frame %s, later than the %s frame ceiling (tail mean %s)" % (
            settled, int(within), tail)
    return "temporal: settled at frame %s (tail mean %s, epsilon %s)" % (
        settled, tail, table.get("epsilon"))


# -----------------------------------------------------------------------------
# the fit step -- turning a 3% thumbnail into a reviewable picture
# -----------------------------------------------------------------------------


def zoom_steps(current_extent: float, target_extent: float) -> int:
    """How many ``camera zoom`` steps take a subject from one frame fraction to another.

    ``OrbitCamera.zoom`` multiplies the orbit distance by 0.9 per positive step regardless of the
    number handed it, so the only lever this tool has is a step COUNT, and one step makes the
    subject 1/0.9 = 1.111 times bigger. A negative return means zooming OUT by that many steps.
    Zero means already inside a 2% band, which stops the loop dithering around a value a perspective
    projection cannot land on exactly.
    """
    current = float(current_extent)
    target = float(target_extent)
    if current <= 0.0 or target <= 0.0 or not math.isfinite(current) or not math.isfinite(target):
        return 0
    ratio = target / current
    if 0.98 <= ratio <= 1.02:
        return 0
    steps = math.log(ratio) / math.log(1.0 / 0.9)
    clamped = max(-float(MAX_ZOOM_STEPS), min(float(MAX_ZOOM_STEPS), steps))
    return int(math.ceil(clamped)) if clamped > 0 else int(math.floor(clamped))


def fit_report(passes: Sequence[Dict[str, Any]], target: float) -> Dict[str, Any]:
    """What the fit loop did, from the passes it recorded.

    Pure over the recorded measurements so the loop's bookkeeping is testable without a card: the
    achieved extent, whether it landed on target, how many zoom steps it cost, and the final
    coverage -- the number the brief asks the tool to report.
    """
    if not passes:
        return {"passes": 0, "target": float(target), "extent": None, "coverage": None,
                "steps": 0, "status": "no passes recorded", "passes_recorded": []}
    last = passes[-1]
    extent = last.get("extent")
    hit = extent is not None and abs(float(extent) - float(target)) <= 0.12
    return {
        "passes": len(passes),
        "target": float(target),
        "extent": extent,
        "coverage": last.get("coverage"),
        "steps": int(sum(abs(int(row.get("steps") or 0)) for row in passes)),
        "status": ("on target" if hit else
                   "stopped by the pass limit at extent %s (target %s)" % (extent, target)),
        "passes_recorded": list(passes),
    }


# -----------------------------------------------------------------------------
# states: parsing, inertness, and what the caller is allowed to conclude
# -----------------------------------------------------------------------------


def params_module() -> Tuple[Any, str]:
    """``(advrender.params, reason)`` -- the owner of every ARP key name."""
    try:
        from atreeviewer.render.advrender import params
        return params, ""
    except Exception as exc:
        return None, "%s: %s" % (type(exc).__name__, one_line(exc))


def parse_set(spec: Any) -> Tuple[str, str]:
    """``key=value`` from the command line, refusing a line that is not one.

    The VALUE stays text here on purpose. ``params.coerce`` is the only thing allowed to decide
    whether ``light.dir`` takes a comma triple or ``shadow.samples`` takes 15, and calling it once
    at parse time means a bad value costs the caller the second they typed it.
    """
    text = str(spec).strip()
    if "=" not in text:
        raise UsageError("--set wants key=value, got '%s'" % one_line(text))
    key, _sep, value = text.partition("=")
    key = key.strip()
    value = value.strip()
    if not key or not value:
        raise UsageError("--set wants a non-empty key=value, got '%s'" % one_line(text))
    return key, value


def state_of(arp: bool, overrides: Sequence[Tuple[str, Any]]) -> Dict[str, Any]:
    """The full ARP table one state asks for, as the parameter table would store it.

    ``enable`` is pinned to ``arp`` rather than left on the default, because a row that says "ARP
    on" over a table that says ``enable: false`` is the bug that made
    ``tools/gpu_frame_time_baseline.json``'s entire ARP column void.
    """
    module, _reason = params_module()
    state: Dict[str, Any] = dict(module.defaults()) if module is not None else {}
    state["enable"] = bool(arp)
    for key, value in overrides:
        state[str(key)] = value
    return state


def gate_keys(name: str, state: Dict[str, Any]) -> str:
    """Every key holding ``name`` back, as a parenthetical -- ``""`` when nothing does.

    The sentence :func:`advrender.params.gate_reason` writes is for the person reading a report:
    one clause, the nearest switch, and no key in it.  This is the other half of the same answer,
    appended after that sentence and meant to be typed: the keys are what ``arp`` takes, and a
    report line nobody can act from the command line would be a screenshot with extra steps.

    Nearest first, deduplicated, which is the order a caller has to move them in.  All of them and
    not just the named one because a report has room the tooltip does not: the sentence a person
    reads answers "what did I just turn off" for the switch in front of them, while the line here
    has to survive being read once, out of order, three states deep in a sweep.  A caller told
    ``(shadow.enable, enable)`` fixes the frame in two verbs instead of running the sweep again to
    find the second gate.
    """
    module, _reason = params_module()
    if module is None:
        return ""
    keys: List[str] = []
    for gate in module.blocking_gates(str(name), state):
        for key in gate.keys:
            if str(key) not in keys:
                keys.append(str(key))
    return "(%s)" % ", ".join(keys) if keys else ""


def inert_requests(arp: bool, overrides: Sequence[Tuple[str, Any]]) -> List[Dict[str, Any]]:
    """Each requested key the pipeline has already declared it will not read.

    Two shapes, both answered by the table rather than by this file: with ARP off the whole side
    path is out of the frame, and with it on a key can still sit behind a switch that is off --
    the 49-entry gate map in ``advrender/params.py`` answers that, :func:`params.gate_reason`
    writes the sentence and :func:`gate_keys` appends the keys to type. A caller told
    "``shadow.blocker``: Works only when Filter is set to pcss (shadow.mode, shadow.enable)" can
    fix the request; a caller handed a PNG of the frame that ran anyway cannot tell the difference
    at all.
    """
    module, _reason = params_module()
    if not overrides or module is None:
        return []
    if not arp:
        return [{"key": str(key),
                 "reason": "arp is off, so the frame never reads the parameter table"}
                for key, _value in overrides]
    merged = state_of(arp, overrides)
    out: List[Dict[str, Any]] = []
    for key, _value in overrides:
        if str(key) == "enable":
            continue
        try:
            inert = bool(module.is_inert(str(key), merged))
        except Exception:
            inert = False
        if not inert:
            continue
        try:
            sentence = one_line(module.gate_reason(str(key), merged))
        except Exception:
            sentence = ""
        try:
            keys = one_line(gate_keys(str(key), merged))
        except Exception:
            keys = ""
        if not sentence:
            sentence = "the pipeline does not read this key"
        out.append({"key": str(key),
                    "reason": (sentence + " " + keys).strip() if keys else sentence})
    return out


def refused_verbs(lanes: Dict[str, Dict[str, Any]]) -> List[str]:
    """One line per CLI verb that did not come back accepted, for the defect column."""
    return ["%s: %s" % (name, lane.get("error") or "refused with no reason")
            for name, lane in sorted((lanes or {}).items())
            if not lane.get("accepted", False)]


def pixel_defects(row: Dict[str, Any], max_alpha0: float = MAX_ALPHA0_FRACTION,
                  max_black: float = MAX_BLACK_FRACTION,
                  min_coverage: float = MIN_COVERAGE_FRACTION) -> List[str]:
    """What is wrong with one state's picture, as lines; empty means the frame is reviewable.

    This is the "may this PNG be looked at" gate and NOT the quality gate: a black readback, a
    frame with unwritten texels, an empty frame, a refused verb and a state the pipeline ignored
    all land here, and a state in this list contributes nothing to a ``--check`` verdict because
    there is nothing there to check.
    """
    metrics = row.get("metrics") or {}
    if row.get("capture_error"):
        return ["capture failed: %s" % one_line(row["capture_error"])]
    if metrics.get("error"):
        return ["frame unreadable: %s" % metrics["error"]]
    defects: List[str] = []
    coverage = metrics.get("coverage")
    if coverage is not None and float(coverage) < float(min_coverage):
        defects.append("coverage %s is under %s, so the frame holds no subject to judge"
                       % (coverage, float(min_coverage)))
    alpha0 = metrics.get("alpha0_fraction")
    if alpha0 is not None and float(alpha0) >= float(max_alpha0):
        defects.append("alpha0 %s is at or over the %s ceiling, so %s texels were never written"
                       % (alpha0, float(max_alpha0), metrics.get("alpha0_pixels")))
    black = metrics.get("black_fraction")
    if black is not None and float(black) >= float(max_black):
        defects.append("black fraction %s is at or over %s, so this harness cannot photograph it"
                       % (black, float(max_black)))
    for entry in row.get("ignored") or []:
        defects.append("ignored %s: %s" % (entry.get("key"), entry.get("reason")))
    for lane in row.get("refused") or []:
        defects.append("refused verb: %s" % one_line(lane))
    return defects


def threshold_violations(row: Dict[str, Any], reference: Optional[Dict[str, Any]],
                        thresholds: Dict[str, Any]) -> List[str]:
    """One line per named threshold this state crossed; empty means the ``--check`` claims hold.

    Every floor and ceiling here is a claim a reviewer could repeat from the PNG, which is what
    makes them worth an exit code: an edge ratio under the floor is the blur, an unsettled temporal
    table is a TAA that never converged, a silhouette over the ceiling is two different pictures
    where one was asked for, and a lever under its floor is a switch that did nothing. A state whose
    pixels are unreviewable is reported through :func:`pixel_defects` and contributes NOTHING here --
    "this frame cannot be judged" and "this frame breaches a ceiling" are different sentences and
    they leave by different exit codes.
    """
    if pixel_defects(row, thresholds.get("max_alpha0", MAX_ALPHA0_FRACTION),
                     thresholds.get("max_black", MAX_BLACK_FRACTION),
                     thresholds.get("min_coverage", MIN_COVERAGE_FRACTION)):
        return []
    metrics = row.get("metrics") or {}
    out: List[str] = []
    floor = thresholds.get("min_edge_ratio")
    edge = metrics.get("edge_energy")
    if floor is not None and reference is not None:
        ref_edge = (reference.get("metrics") or {}).get("edge_energy")
        if ref_edge and edge is not None and float(ref_edge) > 0.0:
            ratio = float(edge) / float(ref_edge)
            if ratio < float(floor):
                out.append("%s edge energy %s is %.4f of the reference %s, floor %.4f%s" % (
                    row.get("name"), edge, ratio, ref_edge, float(floor),
                    ("; " + cross_formation_note(row, reference))
                    if cross_formation_note(row, reference) else ""))
    within = thresholds.get("converge_within")
    temporal = row.get("temporal") or {}
    if temporal.get("rows"):
        settled = temporal.get("settled_at")
        if settled is None:
            # History that never stops moving is a defect on its own terms, not a threshold
            # somebody has to remember to ask for, so it gates with or without a ceiling.
            out.append("%s did not settle in %s frame pairs (last %s, tail mean %s)%s"
                       % (row.get("name"), temporal.get("pairs"), temporal.get("last"),
                          temporal.get("tail_mean"),
                          ", ceiling %s" % int(within) if within is not None else ""))
        elif within is not None and int(settled) > int(within):
            out.append("%s settled at frame %s, ceiling %s"
                       % (row.get("name"), settled, int(within)))
    ceiling = thresholds.get("max_silhouette")
    pair = row.get("comparison") or {}
    mismatch = pair.get("silhouette_mismatch")
    if ceiling is not None and mismatch is not None and not row.get("expects_change"):
        if float(mismatch) > float(ceiling):
            out.append("%s silhouette differs from %s by %s, ceiling %s" % (
                row.get("name"), (reference or {}).get("name"), mismatch, float(ceiling)))
    lever_floor = thresholds.get("min_lever_diff")
    lever = row.get("lever") or {}
    moved = lever.get("mean_abs_diff")
    if lever_floor is not None and moved is not None and row.get("requests"):
        if float(moved) < float(lever_floor):
            out.append("%s moved %s LSB against its own baseline %s, floor %s, so the key did not "
                       "change the picture" % (row.get("name"), moved,
                                               lever.get("baseline"), float(lever_floor)))
    if row.get("byte_identical_to"):
        out.append("%s is byte identical to %s, so the state moved no pixel"
                   % (row.get("name"), ", ".join(str(n) for n in row["byte_identical_to"])))
    return out


# -----------------------------------------------------------------------------
# misc house helpers
# -----------------------------------------------------------------------------


def vacuity_refusal(rows: int, compared: int, check_requested: bool,
                    reference: Any) -> List[str]:
    """One line when a ``--check`` run was asked to certify and compared nothing.

    The reference row's edge ratio is a quotient of itself, so the tool prints a dash there and
    waives the cross-row thresholds. That is right for one row and wrong for a run made only of
    that row: the exit code would say "every claim held" about a run that measured no claim.
    """
    if not check_requested or compared or not rows:
        return []
    return [
        "--check compared 0 of %d rows against a reference: the only reference in this run is %s, "
        "which is one of the rows itself, so no edge, silhouette or convergence claim was measured. "
        "Pass --reference a state other than the one under review"
        % (rows, reference or "an empty name")
    ]


def one_line(value: Any) -> str:
    """One ASCII line, which is the only shape an error may take in this repository."""
    text = " ".join(str(value).split())
    return text.encode("ascii", "backslashreplace").decode("ascii")[:240]


def fwd(path: Any) -> str:
    """A path the manifest can carry and the Read tool can open on any platform."""
    return str(path).replace("\\", "/")


def absolute(path: Any) -> str:
    """An absolute path in the one shape a manifest may hold.

    Forward slashes because the manifest exists so a reader can point a tool at an image without
    editing the string, and a Windows path written into JSON arrives double escaped.
    """
    return fwd(os.path.abspath(str(path)))


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_asset(spec: Any) -> Tuple[str, str]:
    """``(path, origin)`` for a tier letter or an explicit ``.atree`` path.

    No replica lane, unlike ``gpu_frame_time``: a synthetic bake has the shape of tier D and not its
    leaves, and everything this tool emits is a picture somebody will read as the shipped tree. An
    absent asset is :data:`EXIT_NO_ASSET` naming the environment variable that fixes it.
    """
    tier = str(spec).strip().upper()
    if tier in ("A", "B", "C", "D"):
        if harness.has_asset(tier):
            return harness.asset_file(tier), "shipped"
        raise UsageError(
            "shipped tier %s is not checked out (assets/ is gitignored); export "
            "ATREEVIEWER_ASSETS=<.../assets/yoshino_cherry_01> or pass --asset <path.atree>"
            % tier)
    if os.path.isfile(str(spec)):
        return absolute(spec), "explicit"
    raise UsageError("asset '%s' is neither a shipped tier (A/B/C/D) nor a readable file"
                     % one_line(spec))


def plain(value: Any) -> Any:
    """Numpy scalars and arrays become JSON values; matrices become flat number lists."""
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, np.ndarray):
        return [round(float(v), 6) for v in value.reshape(-1)]
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, np.floating):
        return round(float(value), 6)
    if isinstance(value, tuple):
        return [plain(v) for v in value]
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [plain(v) for v in value]
    return value


# -----------------------------------------------------------------------------
# the scene: one controller, one renderer, one pose for the whole run
# -----------------------------------------------------------------------------


class PictureHarness(object):
    """One tier D scene, one renderer, one pose; N ARP states photographed against it.

    The camera is fitted ONCE, on the reference state, and restored from the orbit camera's own
    serialisation before every later state, because the entire value of a side-by-side sheet is that
    both halves are the same framing. Every switch goes through ``HeadlessController.run_line`` --
    the grammar a person types -- so a CLI refusal shows up as a refusal here instead of as a picture
    that quietly kept the previous value, which is the failure that made
    ``tools/gpu_frame_time_baseline.json`` report an ARP column it had never measured.
    """

    def __init__(self, asset_path: str, width: int, height: int, channel: str,
                 materials: bool = True, budget: float = DEFAULT_BUDGET_S) -> None:
        self.asset_path = str(asset_path)
        self.width = int(width)
        self.height = int(height)
        self.channel = str(channel)
        self.want_materials = bool(materials)
        self.budget = float(budget)
        self.started = time.perf_counter()
        self.controller: Any = None
        self.renderer: Any = None
        self.items: List[Any] = []
        self.material_report: Dict[str, Any] = {}
        self.draw_report: Dict[str, Any] = {}
        self.pose: Optional[Dict[str, Any]] = None
        self.fit: Dict[str, Any] = {}
        self.notes: List[str] = []

    # -- setup ---------------------------------------------------------------

    def open(self) -> None:
        """Load the asset, build the renderer, bind it as the session's, bind the sidecars."""
        from atreeviewer.cli import controller as controller_module
        from atreeviewer.render.offscreen import make_renderer

        controller = controller_module.HeadlessController()
        controller.load(self.asset_path)
        self.controller = controller
        flags = dict(controller.summary() or {})
        self.renderer = make_renderer(self.width, self.height,
                                      has_vertex_colors=flags.get("has_vertex_colors"))
        # ``applied`` is answered against the instance the session holds, and a session with no
        # instance answers ``pending`` forever -- the same reason gpu_frame_time binds first.
        controller.renderer = self.renderer
        if self.want_materials:
            self.material_report = dict(controller.autoload_materials() or {})
            if not (self.material_report.get("bound") or []):
                self.notes.append(
                    "no material row got a .T3D (%s), so this frame has no base colour map and is "
                    "a geometry picture rather than a shading one"
                    % one_line(self.material_report.get("reason") or "autoload bound nothing"))
        available = [str(name) for name in (controller.available_channels() or [])]
        if available and self.channel not in available:
            raise UsageError("channel '%s' is not one this asset offers (%s)"
                             % (self.channel, ", ".join(available)))
        reply = self._verb("channel", "channel %s" % self.channel)
        if not reply.get("accepted"):
            raise UsageError("channel '%s' refused: %s"
                             % (self.channel, reply.get("error") or "no reason"))
        self._verb("camera", "camera fit")

    def time_left(self) -> float:
        return float(self.budget) - (time.perf_counter() - self.started)

    def _verb(self, name: str, line: str) -> Dict[str, Any]:
        """One CLI line, kept as ``{line, accepted, applied, pending, error}``."""
        try:
            rows = self.controller.run_line(line)
        except Exception as exc:
            rows = [(False, name, {}, 0.0, "%s: %s" % (type(exc).__name__, exc))]
        row = rows[0] if rows else (False, name, {}, 0.0, "no command was answered")
        ok, _verb, reply, _secs, error = row
        reply = reply if isinstance(reply, dict) else {}
        return {"line": line,
                "accepted": bool(ok),
                "applied": bool(reply.get("applied", True)),
                "pending": bool(reply.get("pending", False)),
                "error": one_line(error or "")}

    # -- draw set ------------------------------------------------------------

    def set_draw_nodes(self, arm: str, node_set: str) -> Dict[str, Any]:
        """Name one representation per node for ``arm``, then put that set on the frame.

        ``mesh`` takes each node's mesh row and ``voxel0`` its FIRST voxel row -- the container
        stores levels fine to coarse, so the first is LOD0, and neither arm guesses from an end of
        the list or re-sorts by ``lod_error``, where ties are common. ``node_set`` ``leaves`` is
        tier D's 146; ``all`` is every node that stores geometry (296), and the mesh arm can only
        name a row for a node that HAS one, so the count it could not is reported rather than
        dropped in silence.
        """
        controller = self.controller
        storing = [int(node) for node in range(controller.node_count())
                   if controller._row_stores_geometry(int(node))]
        from atreeviewer.core.container import K_INVALID_INDEX
        child0 = np.asarray(controller.resource.nodes["child0"])
        leaves = [node for node in storing if int(child0[node]) == int(K_INVALID_INDEX)]
        nodes = leaves if node_set == "leaves" else storing
        chosen: Dict[int, int] = {}
        skipped: List[int] = []
        for node in nodes:
            pick = None
            for row in controller.representations(int(node)):
                if arm == "mesh" and str(row.get("kind")) == "mesh":
                    pick = row
                    break
                if arm == "voxel0" and bool(row.get("is_voxel")):
                    pick = row
                    break
            if pick is None:
                skipped.append(int(node))
                continue
            chosen[int(node)] = int(pick["representation_index"])
        lanes: Dict[str, Any] = {}
        for node in sorted(chosen):
            lanes["pick %d" % node] = self._verb(
                "pick", "pick %d rep:%d" % (node, chosen[node]))
        lanes["node draw"] = self._verb("draw",
                                        "node draw " + " ".join(str(n) for n in sorted(chosen)))
        self.items = list(controller.render_items())
        report = {"arm": arm, "node_set": node_set,
                  "named_nodes": len(nodes), "chosen": len(chosen), "skipped": len(skipped),
                  "items": len(self.items), "refusals": refused_verbs(lanes),
                  "draw_reply": lanes.get("node draw", {})}
        self.draw_report = report
        if not self.items:
            raise UsageError("the %s arm over the %s set drew 0 items, so there is no picture"
                             % (arm, node_set))
        return report

    # -- state application ---------------------------------------------------

    def arp_frames(self) -> int:
        return int((self.renderer_stats().get("arp") or {}).get("frames") or 0)

    def renderer_stats(self) -> Dict[str, Any]:
        try:
            return dict(self.renderer.stats() or {})
        except Exception as exc:
            return {"error": one_line(exc)}

    def arp_notes(self) -> List[str]:
        return [one_line(text) for text in
                ((self.renderer_stats().get("arp") or {}).get("notes") or [])]

    def apply(self, arp: bool, overrides: Sequence[Tuple[str, Any]]) -> Dict[str, Any]:
        """Back to the table defaults, then the caller's keys, all through the CLI grammar.

        ``arp reset all`` runs first because a state must not inherit a key from the state before
        it: six photographs of one scene are only six states if each one starts from the declared
        default. The readback lane is the RENDERER's state rather than the caller's, so a key the
        session stored and the frame never took is visible as exactly that.
        """
        lanes: Dict[str, Any] = {}
        lanes["arp reset all"] = self._verb("arp", "arp reset all")
        lanes["arp enable"] = self._verb("arp", "arp enable %s" % ("true" if arp else "false"))
        for key, value in overrides:
            lanes["arp %s" % key] = self._verb("arp", "arp %s %s" % (key, value))
        entry_frames = self.arp_frames()
        self.push()
        self.render_once()
        pumped = max(0, self.arp_frames() - entry_frames - 1)
        try:
            renderer_state: Dict[str, Any] = dict(self.renderer.arp_state() or {})
        except Exception as exc:
            renderer_state = {"error": one_line(exc)}
        arp_section = dict(self.renderer_stats().get("arp") or {})
        return {"lanes": lanes, "refusals": refused_verbs(lanes), "pumped_frames": pumped,
                "renderer_state": renderer_state,
                "renderer_enable": bool(arp_section.get("enabled")),
                "renderer_active": bool(arp_section.get("active")),
                "renderer_reason": one_line(arp_section.get("reason") or ""),
                "session_state": dict(self.controller.arp_state() or {})}

    # -- the frames ----------------------------------------------------------

    def push(self) -> None:
        self.controller._push_to_renderer(self.renderer, self.items, self.width, self.height)

    def render_once(self) -> Any:
        from atreeviewer.render.offscreen import render_to_array
        self.push()
        return render_to_array(self.renderer, self.width, self.height)

    def sample(self) -> Any:
        """One more frame of the scene ALREADY pushed, without a second push.

        The temporal series has to be frames of one static scene, and ``_push_to_renderer`` bumps the
        content and scene revisions, which is what ``arp post: history cleared (scene revision)`` is
        written for. Measured either way at 1280x720 over the 146-leaf set -- 1.37 to 3.32 LSB between
        consecutive frames with a push each, 1.36 to 3.32 without -- so the choice is not hiding a
        difference here, but a series sampled without the push is the one that cannot be accused of
        measuring the push.
        """
        from atreeviewer.render.offscreen import render_to_array
        return render_to_array(self.renderer, self.width, self.height)

    def camera_pair(self) -> Tuple[Any, Any]:
        view, proj, _eye = self.controller.camera_matrices(self.width, self.height)
        return view, proj

    def pose_state(self) -> Dict[str, Any]:
        return dict(self.controller.camera_state() or {})

    def apply_pose(self, pose: Dict[str, Any]) -> Dict[str, Any]:
        """Put the camera back where the reference state left it, exactly.

        ``to_dict``/``apply_dict`` are the orbit camera's own serialisation pair, so this restores
        target, distance, yaw, pitch and up rather than replaying a step count, which a pose that
        clamped against ``MIN_DISTANCE`` would not reproduce. No geometry-driven camera verb runs
        between states for the same reason: the framing is a measurement taken once.
        """
        camera = self.controller.camera
        door = getattr(camera, "apply_dict", None)
        if not callable(door):
            return {"restored": False, "reason": "the orbit camera has no apply_dict"}
        try:
            door(dict(pose))
        except Exception as exc:
            return {"restored": False, "reason": one_line(exc)}
        self.controller.camera_revision = int(self.controller.camera_revision) + 1
        return {"restored": True, "reason": "",
                "matches": pose_matches(self.pose_state(), pose)}

    def measure_framing(self) -> Dict[str, Any]:
        """Render, mask, and report the subject's box share and frame coverage at this pose."""
        pixels = self.render_once()
        view, proj = self.camera_pair()
        mask = subject_mask(pixels, view, proj)
        box = crop_box(mask, max_area_fraction=1.0)
        return {"extent": round(float(max(box["width"] / float(self.width),
                                          box["height"] / float(self.height))), 4),
                "coverage": round(float(mask.mean()), 5), "box": list(box["box"])}

    def fit_subject(self, target: float, passes: int = FIT_PASSES) -> Dict[str, Any]:
        """Walk the camera in with ``camera zoom`` until the subject spans ``target``.

        The loop measures the subject's own projected box out of the pixels it just rendered, turns
        the shortfall into a step count with :func:`zoom_steps`, drives the CLI verb that many times,
        and re-measures. It is a measurement and not an arithmetic fit because the quantity that
        matters -- how much of the frame the leaves occupy -- is not what ``camera fit`` frames: that
        verb fits the ASSET's bounds, and a canopy 1.7 units tall inside a 4-unit diagonal box lands
        at three per cent of a photograph (measured: extent 0.3736, coverage 0.03137). One zoom step
        is a 1/0.9 factor, so a target of 0.8 from 0.3736 is eight steps; the loop takes them, sees
        it overreached to 0.8736, gives one back, and closes on 0.8403 -- then measures the pose it
        actually captured at, because a report of the framing BEFORE the last correction would
        describe a picture no state was ever drawn in.
        """
        history: List[Dict[str, Any]] = []
        for _pass in range(max(1, int(passes))):
            record = self.measure_framing()
            steps = zoom_steps(record["extent"], target)
            record["steps"] = int(max(-MAX_ZOOM_STEPS, min(MAX_ZOOM_STEPS, steps)))
            history.append(record)
            if record["steps"] == 0:
                break
            token = "1" if record["steps"] > 0 else "-1"
            for _step in range(abs(record["steps"])):
                self._verb("camera zoom", "camera zoom %s" % token)
        else:
            if history and history[-1]["steps"]:
                closing = self.measure_framing()
                closing["steps"] = 0
                history.append(closing)
        self.fit = fit_report(history, target)
        self.pose = self.pose_state()
        return self.fit

    def hold_framing(self) -> Dict[str, Any]:
        """Refuse the fit and record the shipped ``camera fit`` pose instead.

        The millisecond rows of this wave are quoted at this framing, so it stays reachable: a
        reviewer needs to be able to see the picture the numbers were taken from, and to see for
        themselves that it is the 3% one that nobody could judge.
        """
        record = self.measure_framing()
        self.fit = {"passes": 1, "target": None, "steps": 0,
                    "status": "framing left on camera fit (the acceptance baseline pose)",
                    "extent": record["extent"], "coverage": record["coverage"],
                    "passes_recorded": [dict(record, steps=0)]}
        self.pose = self.pose_state()
        return self.fit

    # -- one state -----------------------------------------------------------

    def capture(self, state: Dict[str, Any], out_dir: str, frames: int, crop_factor: int,
                epsilon: float = TEMPORAL_EPSILON) -> Dict[str, Any]:
        """Photograph one named state: full PNG, crop, numbers, temporal table, hash."""
        name = str(state["name"])
        row: Dict[str, Any] = {
            "name": name, "arp": bool(state["arp"]), "arm": state["arm"],
            "node_set": state["node_set"], "channel": self.channel,
            "formation": formation_of(state["arp"]),
            "requests": [{"key": str(k), "value": str(v)} for k, v in state["sets"]],
            "expects_change": bool(state.get("expects_change")),
            "paths": {}, "defects": [], "ignored": [],
        }
        if self.time_left() <= 0.0:
            row["capture_error"] = "budget exhausted before this state started"
            row["missing"] = "budget"
            row["defects"] = pixel_defects(row)
            return row
        applied = self.apply(bool(state["arp"]), state["sets"])
        row["verbs"] = applied["lanes"]
        row["refused"] = applied["refusals"]
        row["renderer"] = {"state": applied["renderer_state"],
                           "enable": applied["renderer_enable"],
                           "active": applied["renderer_active"],
                           "reason": applied["renderer_reason"],
                           "session_state": applied["session_state"]}
        row["ignored"] = inert_requests(bool(state["arp"]), state["sets"])
        notes = self.arp_notes()
        row["renderer_notes"] = notes
        if state.get("channel_conflict"):
            for text in notes:
                if "channel" in text:
                    row["ignored"].append({"key": "--channel %s" % self.channel, "reason": text})
                    break
        frames_before = self.arp_frames()
        try:
            self.push()
            pixels = self.sample()
        except Exception as exc:
            row["capture_error"] = one_line(exc)
            row["missing"] = "first frame"
            row["defects"] = pixel_defects(row)
            return row
        # ``read_pixels`` pumps the frames an ARP picture still wants before it keys its memo, so one
        # render plus one read can cost thirty-three frames. Report the total the state cost -- the
        # frame ``apply`` drew and the first sampled frame, each with whatever the seam added -- so a
        # temporal row is never read as "twelve frames" when the pipeline drew forty-four.
        row["pumped_frames"] = int(applied.get("pumped_frames") or 0) + max(
            0, self.arp_frames() - frames_before - 1)
        view, proj = self.camera_pair()
        row["camera"] = self.pose_state()
        series: List[Any] = [pixels]
        for _index in range(max(0, int(frames) - 1)):
            if self.time_left() <= 0.0:
                row["temporal_truncated"] = True
                break
            try:
                series.append(self.sample())
            except Exception as exc:
                row["temporal_truncated"] = True
                row["capture_note"] = one_line(exc)
                break
        final = series[-1]
        row["frames_sampled"] = len(series)
        row["metrics"] = frame_metrics(final, view, proj)
        row["temporal"] = temporal_table(series, epsilon=epsilon)
        row["convergence"] = {key: (self.renderer_stats().get("arp") or {}).get(key)
                              for key in ("convergence_frames", "convergence_target",
                                          "accumulating", "accumulated_frames", "frames")}
        from atreeviewer.render.offscreen import save_png
        path = os.path.join(out_dir, "%s_%dx%d.png" % (name, self.width, self.height))
        try:
            save_png(final, path)
        except Exception as exc:
            row["capture_error"] = "PNG write failed: %s" % one_line(exc)
            row["defects"] = pixel_defects(row)
            return row
        row["paths"]["full"] = absolute(path)
        row["sha256"] = sha256_file(path)
        row["view"] = view
        row["proj"] = proj
        if int(crop_factor) > 0 and not row["metrics"].get("error"):
            box = [int(v) for v in (row["metrics"].get("subject_box") or [])]
            if len(box) == 4:
                try:
                    crop = upscale_nearest(final, box, int(crop_factor))
                    crop_path = os.path.join(out_dir, "%s_%dx%d_crop.png"
                                             % (name, self.width, self.height))
                    save_png(crop, crop_path)
                    row["paths"]["crop"] = absolute(crop_path)
                    row["crop"] = {"box": box,
                                   "out_size": [int(crop.shape[1]), int(crop.shape[0])],
                                   "factor": round(float(crop.shape[1])
                                                   / max(1, box[2] - box[0]), 3),
                                   "why": str(row["metrics"].get("crop_why") or "")}
                except Exception as exc:
                    row["crop"] = {"error": one_line(exc)}
        row["defects"] = pixel_defects(row)
        row["temporal_line"] = convergence_line(row["temporal"])
        return row


def pose_matches(got: Dict[str, Any], want: Dict[str, Any]) -> bool:
    """Whether a restored pose reads back the same to six significant digits."""
    keys = ("target", "distance", "yaw", "pitch", "up")
    for key in keys:
        a, b = got.get(key), want.get(key)
        if a is None or b is None:
            return False
        if isinstance(a, (list, tuple)):
            if len(a) != len(b) or any(abs(float(x) - float(y)) > 1e-6
                                       for x, y in zip(a, b)):
                return False
        elif abs(float(a) - float(b)) > 1e-6:
            return False
    return True


# -----------------------------------------------------------------------------
# sheets and manifest
# -----------------------------------------------------------------------------


def row_label(row: Dict[str, Any]) -> str:
    metrics = row.get("metrics") or {}
    return "%s  arp=%s cov %s edge %s mean %s" % (
        row.get("name"), "on" if row.get("arp") else "off", metrics.get("coverage"),
        metrics.get("edge_energy"), "/".join(str(int(v)) for v in (metrics.get("mean_rgb") or [])))


def write_sheet(rows_by_name: Dict[str, Dict[str, Any]], left_name: str, right_name: str,
                out_dir: str) -> Dict[str, Any]:
    """One labelled sheet holding two named states, plus the pair's numbers, or a refusal line."""
    left = rows_by_name.get(left_name) or {}
    right = rows_by_name.get(right_name) or {}
    for side, row in ((left_name, left), (right_name, right)):
        path = (row.get("paths") or {}).get("full") or ""
        if not path or not os.path.isfile(path):
            return {"error": "no PNG for state %s, so the pair cannot be built" % side,
                    "left": left_name, "right": right_name}
    try:
        a = harness.load_png(path_of(left))
        b = harness.load_png(path_of(right))
        if a.shape != b.shape:
            return {"error": "states differ in size: %s vs %s" % (a.shape, b.shape),
                    "left": left_name, "right": right_name}
        pair = silhouette_mismatch(a, b, (left.get("view"), left.get("proj")),
                                   (right.get("view"), right.get("proj")))
        sheet = side_by_side(a, b, row_label(left), row_label(right))
        path = os.path.join(out_dir, "%s_vs_%s.png" % (left_name, right_name))
        from atreeviewer.render.offscreen import save_png
        save_png(sheet, path)
        return {"path": absolute(path), "left": left_name, "right": right_name,
                "size": [int(sheet.shape[1]), int(sheet.shape[0])], "pair": pair}
    except Exception as exc:
        return {"error": "comparison failed: %s" % one_line(exc),
                "left": left_name, "right": right_name}


def path_of(row: Dict[str, Any]) -> str:
    return (row.get("paths") or {}).get("full") or ""


def plan_pairs(names: Sequence[str], reference: str, explicit: Sequence[Sequence[str]],
               baselines: Dict[str, str], side_by_side_on: bool) -> List[Tuple[str, str]]:
    """The pairs to sheet, in order, deduplicated and free of names this run never captured.

    The reference pair of every other state comes first because it is the comparison the reviewer
    opens, then each lever against the same state with its keys removed -- the pair that answers
    "did this switch do anything" -- then whatever ``--compare`` added. A pair naming a state that
    was not captured is a ``UsageError`` here rather than a missing file later: the caller typed a
    name, and the run has to say which one it could not honour.
    """
    if not side_by_side_on:
        return []
    known = set(names)
    pairs: List[Tuple[str, str]] = []
    seen = set()

    def add(left: str, right: str) -> None:
        for side, value in (("left", left), ("right", right)):
            if value not in known:
                raise UsageError("--compare names a state this run did not capture: %s (%s)"
                                 % (value, side))
        key = (left, right)
        if left != right and key not in seen:
            seen.add(key)
            pairs.append(key)

    if reference:
        for name in names:
            if name != reference:
                add(reference, name)
    for name, baseline in sorted(baselines.items()):
        if baseline and baseline != name and baseline in known:
            add(baseline, name)
    for pair in explicit:
        add(str(pair[0]), str(pair[1]))
    return pairs


def write_manifest(path: str, payload: Dict[str, Any]) -> str:
    """Write the run's JSON with absolute forward-slash paths, so a reader can open it cold."""
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, sort_keys=True, default=str)
    return path


def metric_rows(rows: Sequence[Dict[str, Any]],
                reference: Optional[Dict[str, Any]] = None) -> List[List[Any]]:
    """The printed table's body, in the column order the docstring promises.

    ``ratio`` is the reference's own edge energy divided into each state's, because that quotient --
    not either number alone -- is the sharpness claim, and printing it next to the two operands is
    what lets a reviewer check the arithmetic against the PNG instead of trusting the tool.
    """
    ref_edge = (reference or {}).get("metrics", {}).get("edge_energy") if reference else None
    out: List[List[Any]] = []
    for row in rows:
        metrics = row.get("metrics") or {}
        pair = row.get("comparison") or {}
        lever = row.get("lever") or {}
        temporal = row.get("temporal") or {}
        edge = metrics.get("edge_energy")
        ratio = None
        if ref_edge and edge is not None and float(ref_edge) > 0.0 and row is not reference:
            ratio = round(float(edge) / float(ref_edge), 4)
        out.append([
            row.get("name"),
            "%s/%s/%s" % (row.get("arm"), "on" if row.get("arp") else "off",
                          row.get("node_set")),
            metrics.get("coverage"), edge, ratio, metrics.get("black_fraction"),
            metrics.get("alpha0_fraction"),
            "/".join(str(int(v)) for v in (metrics.get("mean_rgb") or [])) or "-",
            metrics.get("distinct_rgb_bins"), pair.get("silhouette_mismatch"),
            lever.get("mean_abs_diff"), temporal.get("settled_at"),
            "INVALID" if (row.get("defects") or row.get("capture_error")) else "ok",
        ])
    return out


TABLE_HEADERS = ("state", "scene", "cov", "edge", "ratio", "black", "alpha0", "mean", "bins",
                 "silh", "lever", "settled", "verdict")


def format_table(rows: Sequence[Sequence[Any]], headers: Sequence[str]) -> str:
    """A fixed-width ASCII table with right aligned numbers, one line per row."""
    cells = [[("" if v is None else str(v)) for v in row] for row in rows]
    heads = [str(h) for h in headers]
    if not cells:
        return "\n".join(heads)
    widths = [max(len(heads[i]), max(len(row[i]) for row in cells)) for i in range(len(heads))]
    lines = ["  ".join(heads[i].ljust(widths[i]) for i in range(len(heads))).rstrip(),
             "  ".join("-" * w for w in widths)]
    for row in cells:
        lines.append("  ".join(row[i].rjust(widths[i]) for i in range(len(widths))).rstrip())
    return "\n".join(lines)


# -----------------------------------------------------------------------------
# command line
# -----------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__.splitlines()[0],
        epilog="Exit codes: 0 ok, 1 usage, 2 internal, 3 no device, 4 no asset, 5 ignored state, "
               "6 check failed, 7 capture failed.")
    parser.add_argument("--asset", default="D", help="tier letter or a .atree path")
    parser.add_argument("--state", action="append", default=[], metavar="NAME",
                        help="repeatable; one of %s. Default is all of them in order, the first as "
                             "the reference every other state is measured and sheeted against"
                             % ", ".join(str(p["name"]) for p in STATE_PRESETS))
    parser.add_argument("--define", dest="defines", action="append", default=[],
                        metavar="PRESET=key=value",
                        help="repeatable; add one key to a named preset instead of refusing it")
    parser.add_argument("--name", default="", metavar="NAME",
                        help="name for the ad-hoc state built from --arp/--arm/--set")
    parser.add_argument("--arp", default=None, choices=("on", "off"),
                        help="ARP mode of the ad-hoc state (a preset already says which)")
    parser.add_argument("--arm", default=None, choices=("mesh", "voxel0"),
                        help="representation the draw set names: each node's mesh row, or its "
                             "first (finest) voxel row. Given with --state, it re-casts every "
                             "selected preset against that arm and the state names say so")
    parser.add_argument("--node-set", dest="node_set", default=None, choices=("leaves", "all"),
                        help="'leaves' is tier D's 146, 'all' is every node storing geometry (296). "
                             "Given with --state, it re-casts every selected preset, as --arm does")
    parser.add_argument("--set", dest="sets", action="append", default=[], metavar="KEY=VALUE",
                        help="repeatable ARP key override for the ad-hoc state, spelled as "
                             "advrender/params.py names it: --set ground.enable=true "
                             "--set light.dir=%s" % ROTATED_LIGHT_DIR)
    parser.add_argument("--channel", default=None,
                        help="render channel the frame is drawn under; default '%s'. ARP on "
                             "forces the channel lane to 0 inside its frame block, so naming a "
                             "non-colour channel there is refused as an ignored state"
                             % PICTURE_CHANNEL)
    parser.add_argument("--size", default=DEFAULT_SIZE, metavar="WxH",
                        help="frame size (default %s, the acceptance size)" % DEFAULT_SIZE)
    parser.add_argument("--frames", type=int, default=DEFAULT_FRAMES, metavar="N",
                        help="frames sampled per state: the last is the PNG, the pairs between them "
                             "are the temporal table (default %d)" % DEFAULT_FRAMES)
    parser.add_argument("--fill", type=float, default=DEFAULT_FILL, metavar="FRACTION",
                        help="what share of the frame the subject's box should span after the fit "
                             "step (default %.2f; the unfitted pose measures 0.031)" % DEFAULT_FILL)
    parser.add_argument("--no-fit", dest="fit", action="store_false",
                        help="keep camera fit's asset framing, the ~3%% one the millisecond rows are "
                             "quoted at, and photograph the tree small on purpose")
    parser.add_argument("--orbit", default="", metavar="DX,DY",
                        help="orbit the camera by two pixel deltas after the fit, so a reviewer can "
                             "see the shaded side as well as the lit one")
    parser.add_argument("--crop", type=int, default=CROP_FACTOR, metavar="FACTOR",
                        help="nearest-neighbour magnification of the subject crop, 0 disables it")
    parser.add_argument("--compare", action="append", nargs=2, default=[],
                        metavar=("LEFT", "RIGHT"),
                        help="repeatable; one extra labelled side-by-side sheet of two named states")
    parser.add_argument("--reference", default="", metavar="NAME",
                        help="the state every other one is compared against and measured from "
                             "(default: the first state captured)")
    parser.add_argument("--no-side-by-side", dest="side_by_side", action="store_false",
                        help="skip the comparison sheets and the per-state reference column")
    parser.add_argument("--out", default="", metavar="DIR",
                        help="output directory (default REPO/cache/%s)" % DEFAULT_OUT_SUBDIR)
    parser.add_argument("--json", dest="json_path", default="", metavar="FILE",
                        help="manifest path (default OUT/manifest.json)")
    parser.add_argument("--budget", type=float, default=DEFAULT_BUDGET_S, metavar="SECONDS")
    parser.add_argument("--check", action="store_true",
                        help="gate the run: a crossed threshold leaves by %d instead of 0"
                             % EXIT_CHECK_FAILED)
    parser.add_argument("--min-edge-ratio", dest="min_edge_ratio", type=float,
                        default=MIN_EDGE_RATIO, metavar="R",
                        help="floor on this state's edge energy as a fraction of the reference's "
                             "(default %.2f, which the shipped build fails: 1.39 against 2.74)"
                             % MIN_EDGE_RATIO)
    parser.add_argument("--max-alpha0", dest="max_alpha0", type=float,
                        default=MAX_ALPHA0_FRACTION, metavar="FRACTION",
                        help="ceiling on texels no pass wrote; the repo's existing one")
    parser.add_argument("--max-black", dest="max_black", type=float, default=MAX_BLACK_FRACTION)
    parser.add_argument("--min-coverage", dest="min_coverage", type=float,
                        default=MIN_COVERAGE_FRACTION)
    parser.add_argument("--max-silhouette", dest="max_silhouette", type=float,
                        default=MAX_SILHOUETTE_MISMATCH, metavar="FRACTION",
                        help="ceiling on how far a state's silhouette may part from the reference's. "
                             "A state that was ASKED to change (ground, light) is exempt")
    parser.add_argument("--min-lever-diff", dest="min_lever_diff", type=float,
                        default=MIN_LEVER_DIFF, metavar="LSB",
                        help="floor on how far a state with --set/--define keys must sit from the "
                             "same state without them (default %.2f LSB)" % MIN_LEVER_DIFF)
    parser.add_argument("--converge-within", dest="converge_within", type=int, default=None,
                        metavar="N",
                        help="fail unless every state's temporal table settles by frame N of --frames "
                             "(a table that never settles fails with or without this ceiling)")
    parser.add_argument("--epsilon", type=float, default=TEMPORAL_EPSILON, metavar="LSB",
                        help="what counts as a settled frame pair (default %.2f LSB)"
                             % TEMPORAL_EPSILON)
    parser.add_argument("--allow-ignored", dest="allow_ignored", action="store_true",
                        help="photograph a state the pipeline says it ignored without leaving by %d"
                             % EXIT_STATE_IGNORED)
    parser.add_argument("--allow-untextured", dest="allow_untextured", action="store_true",
                        help="draw with no .T3D bound. The result is a flat-shaded tree, which is a "
                             "geometry picture and not a shading one; the manifest says so")
    parser.add_argument("--list-states", action="store_true", help="print the presets and exit")
    parser.add_argument("--list-keys", action="store_true",
                        help="print the ARP parameter table's names and exit")
    return parser


def states_from_args(args: Any) -> List[Dict[str, Any]]:
    """The ordered state list this run photographs.

    A preset named on the command line is used verbatim. ``--arp``/``--arm``/``--node-set``/``--set``
    with no ``--state`` build one ad-hoc state instead. Every key is validated against the parameter
    table here, so an unknown name or an out-of-range value costs the caller a usage exit rather
    than a Vulkan device, an asset load and five frames of the wrong picture.
    """
    presets = {str(p["name"]): p for p in STATE_PRESETS}
    if not args.state and not (args.sets or args.arm or args.node_set or args.arp or args.name
                               or getattr(args, "defines", None)):
        # Nothing named a state, so the caller wants the grid this tool exists for, in capture
        # order, with the shipped pipeline first as the reference every other row is measured from.
        args.state = [str(p["name"]) for p in STATE_PRESETS]
    for name in args.state:
        if name not in presets:
            raise UsageError("unknown --state '%s'; the presets are %s"
                             % (name, ", ".join(sorted(presets))))
    overrides = [parse_set(spec) for spec in args.sets]
    for key, value in overrides:
        if _unknown_key(key):
            raise UsageError("arp has no key '%s'; --list-keys prints the %d it does"
                             % (key, _key_count()))
        _validate_value(key, value)
    if args.arp == "off" and overrides:
        raise UsageError("--arp off with --set asks for a frame the pipeline will not read; drop "
                         "--arp off or move the keys to a --state with an ad-hoc arp")
    states: List[Dict[str, Any]] = []
    for name in args.state:
        preset = presets[name]
        if overrides or args.arp or args.name:
            raise UsageError("--state %s is a preset with its own arp mode and keys; --set/--arp/"
                             "--name build an ad-hoc state instead, and --define %s=key=value "
                             "extends a preset" % (name, name))
        # --arm and --node-set are NOT part of a preset's identity: they decide what the scene holds,
        # which is the same question for every state in the run. A preset's own values are the default
        # because the acceptance grid is the 146-leaf mesh one, and naming the arm here re-casts the
        # whole grid against another draw set -- which is the second framing the wave has to report.
        arm = str(args.arm or preset["arm"])
        node_set = str(args.node_set or preset["node_set"])
        states.append({"name": "%s%s" % (name, "" if (arm == preset["arm"]
                                                      and node_set == preset["node_set"])
                                         else "_%s_%s" % (arm, node_set)),
                       "arp": bool(preset["arp"]), "arm": arm, "node_set": node_set,
                       "sets": tuple(preset["sets"]),
                       "expects_change": name in CHANGE_EXPECTING or bool(preset["sets"]),
                       "preset": True, "preset_name": name})
    if states:
        return states
    arp = str(args.arp or ("on" if overrides else "on")) == "on"
    name = str(args.name or "adhoc_%s_%s_%s" % ("on" if arp else "off", args.arm or "mesh",
                                                args.node_set or "leaves"))
    states.append({"name": name, "arp": arp, "arm": args.arm or "mesh",
                   "node_set": args.node_set or "leaves", "sets": tuple(overrides),
                   "expects_change": bool(overrides), "preset": False})
    return states


def define_states(args: Any, states: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Apply ``--define PRESET=key=value`` extensions, which is how a fixer adds one lever."""
    presets = {str(p["name"]): p for p in STATE_PRESETS}
    for spec in list(getattr(args, "defines", None) or []):
        text = str(spec)
        name, _sep, rest = text.partition("=")
        name = name.strip()
        if name not in presets:
            raise UsageError("--define wants PRESET=key=value with a preset name, got '%s'"
                             % one_line(text))
        key, value = parse_set(rest)
        if _unknown_key(key):
            raise UsageError("--define names no arp key: '%s'" % key)
        _validate_value(key, value)
        touched = False
        for entry in states:
            if str(entry.get("preset_name") or entry["name"]) != name:
                continue
            merged = dict((str(k), v) for k, v in entry["sets"])
            merged[key] = value
            entry["sets"] = tuple(merged.items())
            entry["expects_change"] = True
            touched = True
        if not touched:
            raise UsageError("--define %s extends a preset this run is not capturing "
                             "(pass --state %s too)" % (name, name))
    return states


def _unknown_key(key: str) -> bool:
    module, _reason = params_module()
    if module is None:
        return False
    return not bool(module.is_known(str(key)))


def _key_count() -> int:
    module, _reason = params_module()
    return len(module.ARP_PARAM_NAMES) if module is not None else 0


def _validate_value(key: str, value: Any) -> None:
    """Ask the parameter table to coerce one value and turn its refusal into a usage error."""
    module, reason = params_module()
    if module is None:
        raise UsageError("the arp parameter table is unavailable (%s)" % reason)
    try:
        module.coerce(key, value)
    except Exception as exc:
        raise UsageError("arp refused %s=%s: %s" % (key, one_line(value), one_line(exc)))


def baseline_of(state: Dict[str, Any], states: Sequence[Dict[str, Any]]) -> str:
    """The state this one should be compared to for the "did the lever move" column.

    The same arm, ARP mode and node set with NO overrides -- which for the preset grid means
    ``mesh_on`` for every keyed state. A lever compared against the shipped pipeline instead would
    report the pipeline switch rather than the key.
    """
    for entry in states:
        if entry["name"] == state["name"]:
            continue
        if entry["arp"] == state["arp"] and entry["arm"] == state["arm"] \
                and entry["node_set"] == state["node_set"] and not entry["sets"]:
            return str(entry["name"])
    return ""


def parse_size(spec: Any) -> Tuple[int, int]:
    text = str(spec).strip().lower().replace(" ", "")
    head = tail = ""
    for sep in ("x", "*", ","):
        if sep in text:
            head, _sep, tail = text.partition(sep)
            break
    else:
        raise UsageError("--size wants WxH, got '%s'" % one_line(spec))
    try:
        width, height = int(head), int(tail)
    except ValueError:
        raise UsageError("--size wants two integers, got '%s'" % one_line(spec))
    if not 16 <= width <= 4096 or not 16 <= height <= 4096:
        raise UsageError("--size wants 16..4096 on each side, got %sx%s" % (width, height))
    return width, height


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else sys.argv[1:])
    seen = [str(chunk) for chunk in (sys.argv[1:] if argv is None else list(argv))]

    if args.list_states:
        print(json.dumps(plain(list(STATE_PRESETS)), indent=2, sort_keys=True))
        return EXIT_OK
    if args.list_keys:
        module, reason = params_module()
        if module is None:
            sys.stderr.write("arp_visual_check: %s\n" % one_line(reason))
            return EXIT_USAGE
        for name in module.ARP_PARAM_NAMES:
            item = module.spec(name)
            print("%-24s %-8s %-9s default %-16s%s" % (
                name, item.group, item.kind, module.format_value(name, item.default),
                "  [gated]" if module.ARP_GATES[name] else ""))
        return EXIT_OK

    try:
        states = define_states(args, states_from_args(args))
        width, height = parse_size(args.size)
    except UsageError as exc:
        sys.stderr.write("arp_visual_check: %s\n" % exc)
        return EXIT_USAGE
    if int(args.frames) < 1:
        sys.stderr.write("arp_visual_check: --frames wants 1 or more, got %d\n" % args.frames)
        return EXIT_USAGE
    if int(args.crop) < 0:
        sys.stderr.write("arp_visual_check: --crop wants 0 or more, got %d\n" % args.crop)
        return EXIT_USAGE
    if not 0.02 <= float(args.fill) <= 1.0:
        sys.stderr.write("arp_visual_check: --fill wants a fraction in 0.02..1, got %s\n"
                         % args.fill)
        return EXIT_USAGE
    orbit = [p for p in str(args.orbit or "").replace(";", ",").split(",") if p.strip()]
    if args.orbit and len(orbit) < 2:
        sys.stderr.write("arp_visual_check: --orbit wants DX,DY in pixels, got '%s'\n"
                         % one_line(args.orbit))
        return EXIT_USAGE
    names = [str(entry["name"]) for entry in states]
    if args.reference and args.reference not in names:
        sys.stderr.write("arp_visual_check: --reference '%s' is not one of the states this run "
                         "captures (%s)\n" % (args.reference, ", ".join(names)))
        return EXIT_USAGE
    if args.reference:
        states.insert(0, states.pop(names.index(args.reference)))

    try:
        explicit_pairs = [(str(pair[0]), str(pair[1])) for pair in (args.compare or [])]
        plan_pairs(names, args.reference or names[0], explicit_pairs, {}, args.side_by_side)
    except UsageError as exc:
        sys.stderr.write("arp_visual_check: %s\n" % exc)
        return EXIT_USAGE

    try:
        asset_path, origin = resolve_asset(args.asset)
    except UsageError as exc:
        sys.stderr.write("arp_visual_check: %s\n" % exc)
        return EXIT_NO_ASSET

    out_dir = args.out or os.path.join(REPO_ROOT, "cache", DEFAULT_OUT_SUBDIR)
    os.makedirs(out_dir, exist_ok=True)
    manifest_path = args.json_path or os.path.join(out_dir, "manifest.json")
    channel = args.channel or PICTURE_CHANNEL

    try:
        ready, info = harness.gpu_state()
    except Exception as exc:
        sys.stderr.write("arp_visual_check: device probe raised: %s\n" % one_line(exc))
        return EXIT_NO_DEVICE
    if not ready:
        sys.stderr.write("arp_visual_check: no wgpu device (%s), so no frame can be drawn\n"
                         % one_line(info.get("error") or "get_device() answered nothing"))
        return EXIT_NO_DEVICE

    scene = PictureHarness(asset_path, width, height, channel,
                           materials=not args.allow_untextured, budget=float(args.budget))
    try:
        scene.open()
    except Exception as exc:
        message = one_line(exc)
        code = EXIT_USAGE if isinstance(exc, UsageError) else EXIT_CAPTURE_FAILED
        sys.stderr.write("arp_visual_check: scene refused: %s\n" % message)
        write_manifest(manifest_path, plain({
            "schema": "arp-visual-check/1", "ok": False, "refusal": message,
            "asset": {"path": fwd(asset_path), "origin": origin}, "device": plain(info),
            "states": [], "paths": {"manifest": absolute(manifest_path)}}))
        return code

    rows: List[Dict[str, Any]] = []
    by_name: Dict[str, Dict[str, Any]] = {}
    for index, state in enumerate(states):
        state["channel_conflict"] = bool(args.channel) and channel != PICTURE_CHANNEL \
            and bool(state["arp"])
        try:
            scene.set_draw_nodes(str(state["arm"]), str(state["node_set"]))
            if index == 0:
                framing = scene.fit_subject(float(args.fill)) if args.fit else scene.hold_framing()
                if orbit:
                    scene._verb("camera orbit", "camera orbit %s %s"
                               % (orbit[0].strip(), orbit[1].strip()))
                    scene.pose = scene.pose_state()
            else:
                row_pose = scene.apply_pose(dict(scene.pose or {}))
                if row_pose.get("restored") and not row_pose.get("matches", True):
                    scene.notes.append("pose %s did not read back the reference pose"
                                       % state["name"])
        except UsageError as exc:
            row = {"name": state["name"], "arp": state["arp"], "arm": state["arm"],
                   "node_set": state["node_set"], "capture_error": one_line(exc),
                   "formation": formation_of(state["arp"]),
                   "requests": [{"key": k, "value": v} for k, v in state["sets"]],
                   "paths": {}, "defects": [], "ignored": []}
            row["defects"] = pixel_defects(row)
            rows.append(row)
            by_name[state["name"]] = row
            continue
        row = scene.capture(state, out_dir, int(args.frames), int(args.crop),
                            epsilon=float(args.epsilon))
        rows.append(row)
        by_name[str(state["name"])] = row

    reference = args.reference or (str(states[0]["name"]) if states else "")
    baselines = {}
    for state in states:
        if state["sets"]:
            key = baseline_of(state, states)
            if key:
                baselines[str(state["name"])] = key
    try:
        pairs = plan_pairs([r["name"] for r in rows if not r.get("capture_error")],
                           reference, explicit_pairs, baselines, args.side_by_side)
    except UsageError as exc:
        sys.stderr.write("arp_visual_check: %s\n" % exc)
        return EXIT_USAGE
    sheets: List[Dict[str, Any]] = []
    for left_name, right_name in pairs:
        sheet = write_sheet(by_name, left_name, right_name, out_dir)
        sheets.append(sheet)
        if sheet.get("error"):
            continue
        right = by_name.get(right_name)
        if right is not None:
            if left_name == reference and not right.get("comparison"):
                right["comparison"] = sheet["pair"]
                right["comparison_sheet"] = sheet["path"]
            if left_name == baselines.get(right_name):
                right["lever"] = dict(sheet["pair"])
                right["lever"]["baseline"] = left_name
                right["lever_sheet"] = sheet["path"]
    for row in rows:
        if (row.get("comparison") or {}).get("error"):
            row.setdefault("defects", []).append(
                "reference comparison failed: %s" % row["comparison"]["error"])

    # The two matrices each frame was measured against have done their work in the sheet pass. They
    # are 32 floats a row, and a manifest a person reads with their eyes has no use for them.
    for row in rows:
        row.pop("view", None)
        row.pop("proj", None)

    identical: Dict[str, List[str]] = {}
    digests = {row.get("sha256"): row.get("name") for row in rows if row.get("sha256")}
    for row in rows:
        twins = sorted(str(other) for digest, other in digests.items()
                       if row.get("sha256") and digest == row["sha256"]
                       and other != row.get("name"))
        if twins:
            row["byte_identical_to"] = twins
            identical[str(row["name"])] = twins

    thresholds = {"min_edge_ratio": args.min_edge_ratio, "max_alpha0": args.max_alpha0,
                  "max_black": args.max_black, "min_coverage": args.min_coverage,
                  "max_silhouette": args.max_silhouette, "converge_within": args.converge_within,
                  "min_lever_diff": args.min_lever_diff}
    violations: List[str] = []
    compared = 0
    for row in rows:
        # Only the measures that need a second picture are waived for the reference row; its own
        # edge ratio is 1.0 by construction and its silhouette cannot differ from itself. A row
        # that duplicates another row, or a lever whose picture never moved, is still a finding
        # when the reference holds it.
        other = None if str(row["name"]) == str(reference) else by_name.get(reference)
        if other is not None:
            compared += 1
        row["violations"] = threshold_violations(row, other, thresholds)
        violations.extend(row["violations"])
    # A run whose every row IS the reference measured no cross-row threshold at all, and that is a
    # refusal rather than a pass: see ``vacuity_refusal``.
    refusals = vacuity_refusal(len(rows), compared, bool(args.check), reference)
    violations.extend(refusals)

    # One sentence, said once, about the ratios in the table below. An ARP-on row measured against an
    # ARP-off reference is measured across two IMAGE FORMATIONS: the shipped frame at
    # ``channel base_color`` is the unlit albedo, and an ARP frame cannot answer a channel at all, so
    # it is the light, the AO composite, the tone operator and an AA stage on top of the same
    # surface. The ratio then reports that chain rather than a loss of detail, and it changes sign
    # with the subject -- see the note on MIN_EDGE_RATIO.
    _reference_row = by_name.get(reference) or {}
    _mixed = sorted(str(row.get("name")) for row in rows if row.get("name") != reference
                    and cross_formation_note(row, _reference_row))
    formation_warning = ""
    if _mixed:
        _other = FORMATION_LIT if any(str(row.get("formation")) == FORMATION_LIT for row in rows
                                      if str(row.get("name")) in _mixed) else FORMATION_UNLIT
        formation_warning = one_line(
            "edge ratios are measured against %s (%s), a different image formation from %s (%s): "
            "the ratio scores the light, AO, tone and AA chain, not a loss of detail, so pass "
            "--reference an %s state to make a sharpness claim"
            % (reference, _reference_row.get("formation"), ", ".join(_mixed), _other, _other))

    payload: Dict[str, Any] = {
        "schema": "arp-visual-check/1",
        "formation_warning": formation_warning,
        # ``ok`` is "every state was photographed and nothing about its pixels is disqualifying"; the
        # threshold claims are a SEPARATE answer, because a run that captured everything and then said
        # "the blur is still there" is a successful run with a bad picture, and a reader of this
        # manifest needs those to be different words.
        "ok": bool(not any(r.get("capture_error") for r in rows)
                   and not any(r.get("defects") for r in rows)),
        "captured": sum(1 for r in rows if (r.get("paths") or {}).get("full")),
        "states_captured": len(rows),
        "check_requested": bool(args.check),
        "check_passed": bool(not violations),
        "tool": "tools/arp_visual_check.py",
        "argv": seen,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "elapsed_s": round(time.perf_counter() - scene.started, 2),
        "budget_s": float(args.budget),
        "check": bool(args.check),
        "thresholds": plain(thresholds),
        "asset": {"path": fwd(asset_path), "origin": origin},
        "device": {"summary": str(info.get("summary", "")), "backend": str(info.get("backend", ""))},
        "size": [width, height],
        "channel_requested": channel,
        "channel_explicit": bool(args.channel),
        "framing": {"fit": bool(args.fit), "target_fill": float(args.fill), "orbit": args.orbit,
                    "report": plain(scene.fit), "pose": plain(scene.pose),
                    "coverage": scene.fit.get("coverage")},
        "materials": {"bound": plain(scene.material_report.get("bound")),
                      "reason": one_line(scene.material_report.get("reason") or ""),
                      "unbound_rows": plain(scene.material_report.get("unbound_rows")),
                      "allow_untextured": bool(args.allow_untextured)},
        "draw": plain(scene.draw_report),
        "notes": scene.notes,
        "states": plain(rows),
        "comparisons": plain(sheets),
        "lever_baselines": baselines,
        "byte_identical": identical,
        "violations": violations,
        "paths": {"out_dir": absolute(out_dir), "manifest": absolute(manifest_path),
                  "images": sorted(fwd((row.get("paths") or {}).get(key))
                                   for row in rows for key in ("full", "crop")
                                   if (row.get("paths") or {}).get(key)),
                  "sheets": sorted(fwd(sheet.get("path")) for sheet in sheets if sheet.get("path"))},
        "table": format_table(metric_rows(rows, by_name.get(reference)), TABLE_HEADERS),
        "temporal_lines": {str(row.get("name")): row.get("temporal_line") for row in rows},
    }
    write_manifest(manifest_path, plain(payload))

    print("asset %s (%s), %dx%d, channel %s" % (fwd(asset_path), origin, width, height, channel))
    print("materials: %s" % (scene.material_report.get("reason") or "none bound"))
    print("draw set: %s" % json.dumps(plain({k: scene.draw_report.get(k) for k in
                                             ("arm", "node_set", "named_nodes", "chosen",
                                              "skipped", "items")})))
    print("framing: %s" % one_line(scene.fit.get("status") or "not fitted"))
    if scene.fit.get("coverage") is not None:
        print("achieved coverage %s of the frame, subject extent %s (unfitted pose measured 0.03137)"
              % (scene.fit.get("coverage"), scene.fit.get("extent")))
    for note in scene.notes:
        print("note: %s" % note)
    if formation_warning:
        print("note: %s" % formation_warning)
    print(format_table(metric_rows(rows, by_name.get(reference)), TABLE_HEADERS))
    for row in rows:
        print("%s: %s" % (row.get("name"), row.get("temporal_line") or "no temporal lane"))
        print("  frames: %s sampled, %s drawn by the seam on the state's behalf, %s total in the seam"
              % (row.get("frames_sampled"), row.get("pumped_frames"),
                 (row.get("convergence") or {}).get("frames")))
        notes, elided = printable_notes(row.get("renderer_notes") or [])
        for lane in notes:
            print("  renderer: %s" % lane)
        if elided:
            print("  renderer: %d invalidation note(s) elided, all of them in the manifest" % elided)
        for line in row.get("defects") or []:
            print("  defect: %s" % line)
        for line in row.get("violations") or []:
            print("  violation: %s" % line)
        for key in sorted(row.get("paths") or {}):
            print("  %s: %s" % (key, fwd(row["paths"][key])))
        for key in ("comparison_sheet", "lever_sheet"):
            if row.get(key):
                print("  %s: %s" % ("sheet" if key == "comparison_sheet" else "lever sheet",
                                    fwd(row[key])))
    for sheet in sheets:
        if sheet.get("error"):
            print("sheet refused: %s" % sheet["error"])
        else:
            print("sheet %s vs %s: %s" % (sheet["left"], sheet["right"], fwd(sheet["path"])))
    print("manifest: %s" % fwd(absolute(manifest_path)))

    ignored_rows = [row for row in rows if row.get("ignored")]
    if any(row.get("capture_error") for row in rows):
        return EXIT_CAPTURE_FAILED
    if ignored_rows and not args.allow_ignored:
        for row in ignored_rows:
            for entry in row["ignored"]:
                sys.stderr.write("arp_visual_check: %s asked for %s, which the pipeline ignores: "
                                 "%s\n" % (row["name"], entry["key"], one_line(entry["reason"])))
        return EXIT_STATE_IGNORED
    if args.check and violations:
        for line in violations:
            sys.stderr.write("arp_visual_check: check failed: %s\n" % line)
        return EXIT_CHECK_FAILED
    return EXIT_OK


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except UsageError as exc:  # pragma: no cover - main already routes its own refusals
        sys.stderr.write("arp_visual_check: %s\n" % one_line(exc))
        raise SystemExit(EXIT_USAGE)
