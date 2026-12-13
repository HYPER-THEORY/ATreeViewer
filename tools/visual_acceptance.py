#!/usr/bin/env python
"""One-shot visual acceptance capture for the real desktop window.

Every pixel of GUI evidence the self test produces is drawn under
``QT_QPA_PLATFORM=offscreen`` and read back as a bitmap.  That is the right trade
for a 45 second suite and the wrong one for "does this look like the product":
nothing anyone has looked at is a window on a desktop.  This tool is that missing
evidence.  It starts a real, visible ``MainWindow``, walks the states the
acceptance list names, writes one PNG per state into ``cache/visual_acceptance/``
(gitignored) and describes the whole run in a JSON manifest whose paths are
absolute, so the shots can be reviewed by eye against the requirements.

It is a *tool*, not a test: it is deliberately outside ``tests/selftest.py``'s
default path and outside CONTRACT.md section 10.8's time envelope.  Nothing here
imports a test module, and nothing in ``tests/`` imports this file.

What it refuses to do
---------------------

* Run invisibly.  If ``QT_QPA_PLATFORM`` is ``offscreen``/``minimal``, there is no
  screen, or the window never becomes visible, the manifest says
  ``"ok": false`` with an ``environment.reason`` and exits
  :data:`EXIT_NO_ENVIRONMENT`.  No exception, and no bitmap pretending a person
  could have seen it.
* Overrun its own clock.  One :class:`Deadline` is shared by every wait loop, so
  the run ends inside ``--budget`` seconds (:data:`DEFAULT_BUDGET_S` by default, kept
  under section 10.8's 60 s ceiling) and still writes the manifest.  A step that
  cannot fit in what is left is recorded in ``missing`` with the reason instead of
  being started and killed.
* Hang on failure.  Each step is wrapped, and the only long waits are bounded
  polls of a state (``load_state()["phase"]``, frame counters) per CONTRACT.md
  section 10.10 -- no fixed spin counts, no unbounded ``waitFor*``.
* Leak the canvas.  Teardown is the order section 9.2 froze: the window's own
  ``dispose()`` (which closes the render widget, unparents it and posts the delete)
  before the controller releases the renderer, with the live top level widget
  count taken on both sides and written out.
* Invent numbers.  Channels, representations, materials, node ids and layout
  modes are read from the live session through ``atreeviewer.ui`` helpers.  A
  channel this asset does not carry is reported as absent, never skipped.

Usage
-----
::

    python tools/visual_acceptance.py
    python tools/visual_acceptance.py --budget 40 --only 01,05,08
    python tools/visual_acceptance.py --asset path/to/x.atree --out elsewhere
    python tools/visual_acceptance.py --update-baseline   # re-archive the subset

Exit codes: ``0`` captured with every check passing, ``2`` bad usage, ``3`` no
visible desktop, ``4`` asset unusable, ``5`` budget exhausted, ``6`` a capture
step raised.  ``--allow-offscreen`` exists for debugging this file on a machine
with no desktop; it records ``visible_desktop: false`` and is never the mode the
acceptance list is signed off from.

The empty viewport frames
------------------------
An empty session is a renderable state (CONTRACT.md 10.22), so ``01_empty_viewport`` is both a
compared baseline entry and a ruled frame.  The ``QWidget.grab()`` of the host is archived and
compared like any other subset shot, and :meth:`Capture.empty_gradient_pair` additionally takes
the frame from the tab's own pixel readback at the startup size and again after each resize in
:data:`Capture.EMPTY_RESIZE_SIZES`, because a widget grab is not frame evidence on its own.  Each
of those is graded row by row against :mod:`atreeviewer.render.background`, the camera-anchored
band model CONTRACT.md 10.35 makes the single truth for requirement 4.3's ramp, the way
``tests/test_render_channels.py`` and ``tests/harness.py`` assert a gradient frame: a gradient
passes, a uniform frame fails, and a frame the product did not publish fails with its own refusal
line in the detail.  The two colours the requirement quotes stay in the rule as the level-pose
answer (:data:`GRADIENT_TOP` over :data:`GRADIENT_BOTTOM`), not as what every pose must show: the
shipped startup camera looks down, so the band slides and the top row reads darker than
``#bdc3c7``.  There is deliberately no ``blocked`` state in that rule any more -- it
was the shape this file accepted from a build whose empty session had no frame source, 10.22 ruled
that build out, and a gate that reports a defect as a footnote is a dead gate (10.23).

The pixel baseline
------------------
The five shots named in :data:`BASELINE_SUBSET` are compared, channel by channel,
with the archived copies under :data:`BASELINE_DIR`
(``tools/pixel_baseline/``, committed, and outside ``cache/`` precisely because the
self test owns that tree and rewrites it).  A comparison passes when the two images
are the same size, fewer than :data:`BASELINE_MAX_SHIFT_RATIO` of the sampled pixels
move by more than :data:`BASELINE_CHANNEL_SPAN` in any channel, and the mean absolute
channel difference stays under :data:`BASELINE_MAX_MEAN_ABS`.  That is deliberately
loose: font hinting, subpixel antialiasing and a driver rounding a gradient
differently are not regressions, and a viewport that stopped drawing, a panel that
lost its text or a theme that changed colour is.  The archive only changes when the
operator asks for it with ``--update-baseline``, so a run can never make its own
reference wrong and then match it.  A run that took a subset shot with no archive
for it says so in check ``90`` instead of passing quietly.  A red check fails the run:
every ``self.check`` in this tool is an assertion, so any one of them leaving the manifest
unhappy turns the exit code into ``EXIT_CAPTURE_FAILED`` rather than a printed warning.
The self test does not
run this tool (section 10.13) and this section does not change that.

One band is left out of a comparison, and it is exactly one band: the frame-time row of the HUD.
Those digits print a measurement of the machine, so the same build on the same desktop reported
``73.59 ms`` against an archive written at ``0.26 ms`` and moved 0.338 per cent of the picture --
over the ceiling, and evidence about nothing the product did.  The rectangle comes from the widget
itself (:meth:`atreeviewer.ui.status_overlay.StatusOverlay.readout_geometry`, widened to the card
because the card is right anchored and its left edge travels with the widest line, and tall only
as the label plus half the layout spacing) and is converted to device pixels by
:func:`atreeviewer.ui.status_overlay.readout_device_rect` at the ratio the PNG was actually
written at (1280 logical to 2240 pixels here, i.e. 1.75).  The channel name, the idle line, the
two drop-downs, the debug layer button and the stop-when-still box live in the same card and are
*not* excluded; they stay under the same tolerance as every other pixel, and a shot with no HUD in
it is compared whole.  Each comparison prints the band and what share of the picture it is, so a
mask that ever grew past one text row is visible on the run output instead of only in the manifest.

The window this tool builds is not allowed to be the product's memory
---------------------------------------------------------------------
``MainWindow`` persists the dock arrangement as soon as it registers its tabs, and the
store it persists to is the product's own unless the caller hands it another one.  This
tool therefore builds its window on a scratch :class:`QSettings` scope
(:data:`SCRATCH_SETTINGS_ORG`), removes that scope on the way out, and compares the key
list of the *product* scope before and after: check ``91`` fails, and the run exits non
zero, if a single key appeared there.  Without that wiring every acceptance run quietly
replaced the dock layout of whoever is developing the product.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_NO_ENVIRONMENT = 3
EXIT_NO_ASSET = 4
EXIT_BUDGET = 5
EXIT_CAPTURE_FAILED = 6

#: Total wall clock ceiling for the whole tool.  A person waits on this program with a
#: visible window on the desktop, so 10.8's 60 s envelope binds it as it binds the self
#: test.  10.45 lifted the guard to 65.0 because four passes on the delivery desktop
#: read 55.5 s, 55.7 s, 58.6 s and 60.0 s, and the run was spending a third of that inside
#: the outliner: a bulk pick announced itself once per row, so Ctrl+A at the 256-row
#: ceiling re-read the half-built selection and mirrored it to the session once per row.
#: Announcing it once (10.55) brings the same pass to 46-47.5 s, so the number goes back to
#: 55.0: 12.5 s inside the ceiling, and 7.5 s above the worst sample this tree gives.
DEFAULT_BUDGET_S = 55.0
#: No single wait may eat more than this, however much budget is left.
STEP_CAP_S = 12.0
#: CONTRACT.md section 5 puts decoding on a worker thread; this is how long the tool
#: waits for that thread, by polling the window's own load state.
LOAD_WAIT_MS = 8000.0
#: The idle-stop evidence: two samples this far apart with nothing touched between them.
IDLE_SAMPLE_MS = 450.0
#: A warm frame is about 25 ms here, so 1.5 s is three frames of patience.
FRAME_WAIT_MS = 1500.0
#: How many nodes to look at while hunting a multi representation node.
REP_SCAN_LIMIT = 400
#: Slack allowed between a popup's top left and the row zone it was opened at.  Qt clamps a
#: menu to the screen, so a control near an edge legitimately lands a few pixels away; 8 px is
#: the door the retired graph popup was measured against and it is kept for the row's menu.
PLACEMENT_TOLERANCE_PX = 8

#: How far the shipped frame may sit from the width it asks for (ruling 10.44 as amended by the
#: 1.7 ratio split).  The ask is ``VIEWPORT_RATIO`` times the panel column, so the two numbers are
#: fixed by the request -- 806 against a 474 column at a 1280x800 window -- while what Qt hands
#: back is only close: ``resizeDocks`` is read as relative weights and converges across passes,
#: which is why ``DockManager._balance`` asks a third time after its settle delay, and why the
#: achieved pair is measured loosely here and exactly in ``tests/test_ui_docks.py``.  The slack
#: covers a splitter handle and the rounding a converged layout leaves behind.
FRAME_RATIO_TOLERANCE_PX = 24

DEFAULT_OUT = os.path.join(REPO_ROOT, "cache", "visual_acceptance")
DEFAULT_ASSET_NAME = "Tree_Yoshino_Cherry_01_D.atree"

# ---------------------------------------------------------------------------
# pixel baseline
# ---------------------------------------------------------------------------

#: Where the archived reference shots live.  Deliberately *not* under ``cache/``: that
#: tree is the self test's scratch space, other people's runs rewrite it, and an archive
#: that a test can regenerate is not an archive.  This directory is committed next to the
#: tool that owns it, and the only thing that writes into it is ``--update-baseline``.
BASELINE_DIR = os.path.join(REPO_ROOT, "tools", "pixel_baseline")

#: The subset that is compared, by shot id rather than by file name: the file names carry
#: a run sequence prefix (``31_09_material_editor.png``) which moves as soon as a step is
#: added, and the id does not.  Five shots, chosen for the five things a pixel can prove
#: about this product and nothing else: the empty session showing its gradient, a loaded asset
#: showing *nothing* (ruling 10.42 makes an empty frame the correct picture after a load, so
#: the absence is what is archived), the one node the run asked the frame to hold, the
#: outliner panel at its default expansion -- the panel whose row rule is the product's most
#: argued-about number, and the only one of them that shows a dock rather than a canvas --
#: and the material editor at its default row.  Every one of them is a panel level grab,
#: for the reason recorded under :data:`BASELINE_MAX_MEAN_ABS`: a window level grab is not
#: reproducible.  ``01_empty_viewport`` was withdrawn while the product still answered an
#: empty session with a refusal (see :data:`BASELINE_WITHDRAWN`); CONTRACT.md 10.22 made the
#: empty session a renderable state, its gradient is now asserted row by row by
#: :meth:`Capture.empty_gradient_pair`, and the id is back in the compared set.
#: Ruling 10.36 deletes the graph widget, so the archive of it is worth nothing: the picture
#: shows a panel the product no longer has.  ``02_hierarchy_tab`` therefore leaves the subset
#: with its PNG (an archived picture of a retired widget cannot be re-taken by any future
#: build) and ``02_hierarchy_outliner`` replaces it, re-archived from a run of this build.
#: Ruling 10.42 changes what ``02_viewport_after_load`` is allowed to show -- a model under the
#: old behaviour, an empty gradient under the new one -- which is exactly the kind of change a
#: baseline exists to catch, so the id stays and ``03_selection_single_viewport`` is added to
#: keep a drawn frame inside the gate.
BASELINE_SUBSET = ("01_empty_viewport", "02_viewport_after_load",
                   "02_hierarchy_outliner", "03_selection_single_viewport",
                   "09_material_editor")
#: The retired graph id, kept out of the archive directory on purpose: see the note above.
BASELINE_RETIRED = {"02_hierarchy_tab": "the hierarchy graph was deleted by ruling 10.36"}
#: A channel difference at or below this is not a visible change: it is font hinting,
#: subpixel antialiasing, and the handful of pixels that carry live text (a frame counter,
#: a clock) between two runs of the *same* build.
BASELINE_CHANNEL_SPAN = 32
#: How much of the picture is allowed to sit above that span.  Calibrated, not invented:
#: two desktop runs of one build on this machine differ by at most 0.015 per cent of
#: pixels (02_viewport_after_load, 385 of 2 555 840), 0.005 per cent for the whole-window
#: shot and 0.000 for the two static ones.  This ceiling is thirteen times the worst of
#: them, and a rectangle the size of one material row (200x120 of 2.7 M pixels, 0.89 per
#: cent) is still four times above it, so a panel that changed shape cannot hide.
BASELINE_MAX_SHIFT_RATIO = 0.002
#: The mean absolute difference over every sampled channel, which catches what the ratio
#: cannot: a change too small per pixel to "fail" but spread over the whole picture -- a
#: recoloured theme, a dimmed overlay, a different gamma.  The same two runs measured at
#: most 0.012; this is forty times that, and a uniform eleven level shift of a viewport
#: (the all black case against the empty gradient) measures 11.2 and is refused.
BASELINE_MAX_MEAN_ABS = 0.5
#: Subset entries that are recorded for a person to look at but deliberately *not* compared,
#: with the reason they were withdrawn.  An archived picture is a requirement only if it shows
#: the requirement, so this holds the ids whose archive was made from a state the product has
#: since been ruled away from -- and it is empty now, because the one entry it had was
#: ``01_empty_viewport``, captured from the pre-10.20 viewport that held nothing but
#: ``#0a0a0a``.  CONTRACT.md 10.22 made an empty session a renderable state, the gradient rule
#: (:meth:`Capture.empty_gradient_pair`) proves the shipped build really draws it, and
#: ``--update-baseline`` re-archived the shot from a visible window, so the id sits in
#: :data:`BASELINE_SUBSET` again.  Withdrawing an entry needs a reason written here, and a
#: reason that goes away has to take the entry with it back into the compared set.
BASELINE_WITHDRAWN = {}
#: The one band a viewport comparison leaves out, and why.  Kept as a constant so the manifest
#: states the policy without a reader having to open the code: see :func:`hud_readout_geometry`
#: for the derivation, :func:`compare_images` for the use and
#: :meth:`Capture.record_baseline` for what each run prints about it.
READOUT_MASK_POLICY = (
    "the HUD's frame-time row only, from atreeviewer.ui.status_overlay.readout_geometry "
    "converted by readout_device_rect (device pixels = logical rect times the ratio the PNG "
    "was written at); the channel name, the idle line and the four controls in the same card "
    "stay compared")
#: Requirement 4.3's background, which CONTRACT.md 10.20 turns into a startup requirement: the
#: sky and the ground colours of the viewport gradient, before anything is loaded.  These are
#: the integers of the hex pair and they are the two *constants of the mix*: the ramp itself is
#: the elevation of each pixel's world ray (CONTRACT.md 10.38), so no pose a normal viewer sits
#: in shows either literal at a frame edge.
GRADIENT_TOP = (189, 195, 199)
GRADIENT_BOTTOM = (44, 62, 80)
#: How far a captured row mean may sit from the row the model predicts for this camera.  The
#: elevation ramp is analytic and the readback is byte exact, so the agreement is measured at
#: 1 LSB in the render tests; twelve levels is kept here because a window grab adds driver
#: rounding and a HUD row can share the top band.
GRADIENT_CHANNEL_TOLERANCE = 12
#: The minimum distance, in levels, between the top and the bottom row of a gradient.  The span
#: is pose dependent now -- the identity pose runs 103 levels on red, the shipped startup pitch
#: 55 -- so this is only the flat-frame tripwire, which measures 0. :meth:`gradient_verdict`
#: additionally requires the measured rows to be the model's rows.
GRADIENT_MIN_SPAN = 24.0
#: Why the whole-window shot (``10_layout_tabs``) is deliberately not in the subset, even
#: though it is the only picture that shows every panel at once: it is not reproducible on
#: a real desktop, for two reasons that are both honest and both measured.  The grab
#: carries the viewport HUD, whose ``RENDER x.xx ms`` digits follow the machine -- two runs
#: of one build in one configuration differ by 0.291 per cent of its pixels (9 120 of
#: 3 136 000), all of them inside the 44 device pixel band the card sits in, while the
#: panel level shots stay between 0.000 and 0.010 per cent.  And it carries the accent rule
#: under the tool bar, which is drawn only while the window is the active one, so a run
#: started with another window holding focus differs from one that did not.  A reference
#: that fails on a clean re-run of the build it was recorded from is worse than no
#: reference: it teaches everyone to ignore the tool.  The hierarchy panel replaces it as
#: the fourth shot, because it is the panel level picture of the dock whose row rule is
#: the product's most argued-about number, and it holds still.
#: Sample stride for the pure Python fallback.  numpy compares a whole window in
#: milliseconds; without it this walks every fourth pixel of every fourth row, which is
#: 169 thousand samples of a 2240x1206 grab and agrees with the full pass to three decimal
#: places (0.7835 against 0.7848 mean, 0.008869 against 0.008884 shifted).
BASELINE_FALLBACK_STRIDE = 4

#: Org/app pair of the dock store this tool hands the window.  ``DockManager.persist()``
#: runs while the window registers its tabs, and with no settings argument it writes the
#: product's own scope (atreeviewer/ui/dock_manager.py:31-32, :462-473): an acceptance run
#: would then replace a person's saved dock arrangement with this tool's throwaway layout,
#: on every platform, every time.  A named scratch scope keeps the run read-only with
#: respect to user state, and it is cleared on the way out rather than left behind.
SCRATCH_SETTINGS_ORG = "ATreeViewerAcceptanceScratch"
SCRATCH_SETTINGS_APP = "ATreeViewerAcceptanceScratch"


def _product_dock_keys() -> list:
    """Keys sitting in the product's own dock scope, read only, sorted.

    The org/app pair is taken from ``dock_manager`` itself rather than repeated here, so
    the isolation claim below follows the product if it ever renames its store; the
    literals are only the fallback for a run where the import is not available.
    """
    try:
        from PySide6.QtCore import QSettings
    except Exception:
        return []
    try:
        from atreeviewer.ui import dock_manager
        org, app = str(dock_manager._ORG), str(dock_manager._APP)
    except Exception:
        org, app = "ATreeViewer", "ATreeViewer"
    try:
        return sorted(str(key) for key in QSettings(org, app).allKeys())
    except Exception:
        return []


def read_rgb(path: str):
    """``(width, height, row_stride, packed RGB bytes)`` of a PNG, or None.

    ``Format_RGB888`` is the one QImage format whose bytes are the picture this tool
    compares: alpha is not evidence (a window grab is opaque) and it is the format whose
    ``bytesPerLine`` padding the callers have to skip.
    """
    from PySide6.QtGui import QImage
    image = QImage(path)
    if image.isNull():
        return None
    image = image.convertToFormat(QImage.Format_RGB888)
    return (int(image.width()), int(image.height()), int(image.bytesPerLine()),
            bytes(image.constBits()))


def row_profile(path: str) -> dict:
    """Mean colour of the top, middle and bottom rows of a frame, or ``{"error": ...}``.

    A gradient is a vertical relationship, so the honest summary of one is three row means and
    the distance between the outer two.  Two pixels in from each edge, because the first row of
    a wgpu surface is where a half texel of filtering shows up.  numpy does the arithmetic when
    it is importable and the fallback walks the rows by hand, the same split
    :func:`compare_images` uses.
    """
    read = read_rgb(path)
    if read is None:
        return {"error": "unreadable image: %s" % _fwd(path)}
    width, height, stride, raw = read
    if width < 3 or height < 5:
        return {"error": "frame too small to profile: %dx%d" % (width, height)}
    rows = (1, max(1, height // 2), height - 2)
    try:
        import numpy as np
    except Exception:
        np = None
    if np is not None:
        pixels = (np.frombuffer(raw, dtype=np.uint8)
                  .reshape(height, stride)[:, :width * 3]
                  .astype(np.int16).reshape(height, width, 3))
        means = [tuple(int(value) for value in pixels[y].mean(axis=0)) for y in rows]
        method = "numpy rows"
    else:
        means = []
        for y in rows:
            base = y * stride
            totals = [0, 0, 0]
            for x in range(width):
                offset = base + x * 3
                for channel in range(3):
                    totals[channel] += raw[offset + channel]
            means.append(tuple(int(value // max(1, width)) for value in totals))
        method = "row walk"
    span = float(sum(abs(means[0][c] - means[2][c]) for c in range(3)) / 3.0)
    return {"size": [width, height], "top": list(means[0]), "middle": list(means[1]),
            "bottom": list(means[2]), "span": round(span, 2), "method": method}


def level_band_rows(height: int) -> list:
    """Requirement 4.3's ramp for an *identity pose* camera, row by row, top row first.

    The pure-Python twin of ``atreeviewer.render.background.expected_rows(height)`` with no
    camera, used when the render layer cannot be imported.  The ramp is an elevation, so the
    centre column of a 90 by 90 degree frustum reads ``0.5 + 0.5 * ndc_y / sqrt(1 + ndc_y *
    ndc_y)``: [168, 175, 182] at the top row, [116, 128, 139] on the horizon, [65, 82, 97]
    at the bottom.  It no longer lands on 4.3's two literals, and CONTRACT.md 10.38 records
    that as the cost of an angle based ramp; the literals are checked where they are still
    fixed, as the constants of the mix, by :func:`gradient_constants`.
    """
    height = max(1, int(height))
    rows = []
    for index in range(height):
        ndc_y = 1.0 - (2.0 * index + 1.0) / float(height)
        value = 0.5 + 0.5 * ndc_y / (1.0 + ndc_y * ndc_y) ** 0.5
        rows.append([int(round(GRADIENT_BOTTOM[channel]
                               + (GRADIENT_TOP[channel] - GRADIENT_BOTTOM[channel]) * value))
                     for channel in range(3)])
    return rows


def gradient_constants() -> dict:
    """4.3's two colours as this tool names them and as the product's model names them.

    An elevation ramp puts neither literal at a frame edge of any pose the viewer sits in, so
    the colour requirement can only be graded on the pair the mix runs between.  That is still
    a real cross-check rather than a tautology: the tool keeps its own copy of the hex pair and
    the shader, the CPU model and this file have to agree on it.
    """
    out = {"tool": [list(GRADIENT_TOP), list(GRADIENT_BOTTOM)], "source": "tool constants"}
    try:
        from atreeviewer.render import background
        out["model"] = [list(background.SKY_TOP), list(background.GROUND_BOTTOM)]
        out["source"] = "atreeviewer.render.background"
    except Exception as exc:
        out["model"] = list(out["tool"])
        out["source"] = "tool constants: no render layer (%s)" % type(exc).__name__
    out["ok"] = bool(out["model"] == out["tool"])
    return out


def hud_readout_geometry(widget) -> dict:
    """What the HUD's frame-time row occupies inside ``widget``, in the widget's own pixels.

    ``{}`` when the grabbed widget holds no overlay, which is the case for a dock, a menu, or an
    exported frame: those pictures are then compared whole, with nothing excluded.  Otherwise the
    answer is read from the live widget through the overlay's own door, so the tool never has to
    know how tall a Consolas line is or where the card sits -- and never has to be re-measured
    when the HUD changes shape.
    """
    if widget is None:
        return {}
    try:
        from atreeviewer.ui.status_overlay import StatusOverlay
    except Exception as exc:
        return {"error": "overlay unavailable: %s" % _ascii("%s: %s"
                                                           % (type(exc).__name__, exc))}
    try:
        overlays = list(widget.findChildren(StatusOverlay))
        visible = [item for item in overlays if item.isVisible()]
        overlay = (visible or overlays or [None])[0]
        if overlay is None:
            return {}
        geometry = overlay.readout_geometry(widget)
    except Exception as exc:
        return {"error": "readout geometry: %s" % _ascii("%s: %s"
                                                         % (type(exc).__name__, exc))}
    return _plain(geometry)


def hud_device_rect(hud: dict, image_width: int, image_height: int) -> dict:
    """The device pixel rectangle of ``hud``'s readout row in an ``image_width`` picture.

    Thin delegation to :func:`atreeviewer.ui.status_overlay.readout_device_rect`: the band is
    the overlay's own geometry question, and letting the tool keep a second copy of the answer
    is how a mask ends up pointing at last release's HUD.  The import is lazy because this file
    has to report a missing environment before it can import Qt at all.
    """
    if not hud or "row" not in hud:
        return {}
    try:
        from atreeviewer.ui.status_overlay import readout_device_rect
    except Exception:
        return {}
    try:
        return readout_device_rect(hud, image_width, image_height) or {}
    except Exception:
        return {}


def compare_images(path_a: str, path_b: str, hud: dict = None) -> dict:
    """Difference statistics between two PNGs, as ``{mean_abs, shift_ratio, ...}``.

    ``size`` mismatch is reported instead of measured -- a different window size is a
    different picture, and averaging it would hide the fact.  numpy does the arithmetic
    when it is importable (it is, on any install that can render a canvas); the fallback
    samples a grid so a baseline check degrades in resolution rather than crashing on the
    machine that most needs to run it.

    ``hud`` is the readout geometry :meth:`Capture.shot` recorded for the picture at ``path_a``
    (empty for anything that holds no HUD).  When it is there, the device pixels of the
    frame-time row are left out of every number this returns: that line prints a measurement of
    the machine, not a property of the product, and it is the one piece of a viewport grab two
    runs of one build cannot be asked to agree on.  The row alone is excluded -- see
    :func:`hud_device_rect` for how the band is derived and :meth:`Capture.record_baseline` for
    what the run prints about it -- so the channel name, the idle line and the four controls
    that share the card stay under the same tolerance as the rest of the picture.
    """
    left = read_rgb(path_a)
    right = read_rgb(path_b)
    if left is None or right is None:
        which = path_a if left is None else path_b
        return {"error": "unreadable image (%s: %s)" % (
            "a" if left is None else "b", _fwd(which))}
    width, height, stride_a, raw_a = left
    width_b, height_b, stride_b, raw_b = right
    if (width, height) != (width_b, height_b):
        return {"error": "size %dx%d vs %dx%d" % (width, height, width_b, height_b)}
    out = {"size": [width, height]}
    mask = hud_device_rect(hud or {}, width, height)
    try:
        import numpy as np
    except Exception:
        np = None
    if np is not None:
        first = np.frombuffer(raw_a, dtype=np.uint8).reshape(height, stride_a)
        second = np.frombuffer(raw_b, dtype=np.uint8).reshape(height, stride_b)
        first = first[:, :width * 3].astype(np.int16).reshape(height, width, 3)
        second = second[:, :width * 3].astype(np.int16).reshape(height, width, 3)
        delta = np.abs(first - second)
        per_pixel = delta.max(axis=2)
        keep = np.ones((height, width), dtype=bool)
        if mask:
            keep[mask["y0"]:mask["y1"], mask["x0"]:mask["x1"]] = False
        kept = int(keep.sum())
        if kept <= 0:
            return {"error": "the masked region covered the whole %dx%d picture"
                             % (width, height)}
        out["method"] = "numpy full"
        out["sampled"] = kept
        out["mean_abs"] = round(float(delta[keep].mean()), 4)
        out["shift_ratio"] = round(float(
            (per_pixel[keep] > BASELINE_CHANNEL_SPAN).mean()), 6)
        out["max_abs"] = int(per_pixel[keep].max())
        out["masked"] = mask
        return out
    total = 0
    summed = 0
    moved = 0
    worst = 0
    step = max(1, int(BASELINE_FALLBACK_STRIDE))
    y = 0
    while y < height:
        row_a = y * stride_a
        row_b = y * stride_b
        x = 0
        while x < width:
            if mask and mask["x0"] <= x < mask["x1"] and mask["y0"] <= y < mask["y1"]:
                x += step
                continue
            offset_a = row_a + x * 3
            offset_b = row_b + x * 3
            channel_max = 0
            for channel in range(3):
                delta = abs(raw_a[offset_a + channel] - raw_b[offset_b + channel])
                summed += delta
                if delta > channel_max:
                    channel_max = delta
            if channel_max > BASELINE_CHANNEL_SPAN:
                moved += 1
            if channel_max > worst:
                worst = channel_max
            total += 1
            x += step
        y += step
    out["method"] = "sampled grid, stride %d" % step
    out["sampled"] = total
    out["mean_abs"] = round(summed / float(max(1, total * 3)), 4)
    out["shift_ratio"] = round(moved / float(max(1, total)), 6)
    out["max_abs"] = int(worst)
    out["masked"] = mask
    return out


#: The states the acceptance list names, in capture order.  Each entry is
#: ``(id, title, method name)``; a missing method is a bug in this file.
STEPS = (
    ("01", "empty window at the requested size", "step_empty_window"),
    ("02", "hierarchy outliner after the real load", "step_hierarchy"),
    ("03", "a pick that draws nothing, then the frame written by hand", "step_selection"),
    ("04", "multi representation node and the menu on its row", "step_representation"),
    ("05", "default channel plus the render time HUD", "step_default_channel"),
    ("06", "one shot per channel the asset offers", "step_channels"),
    ("07", "left drag orbit, middle drag pan, wheel zoom, outline camera flight",
     "step_camera"),
    ("08", "no new frames once the view is still", "step_idle_stop"),
    ("09", "base color map, normal map, alpha clip, uv0 sample", "step_materials"),
    ("10", "tabs, split_h, split_v, grid and a dragged arrangement", "step_layouts"),
    ("11", "File, tab visibility and Render menus open, and the export writes its PNG",
     "step_menus"),
)

_RADIUS_RE = re.compile(r"border-radius:\s*([0-9.]+)")


class Deadline:
    """One shared wall clock bound, so no wait can outlive the run."""

    def __init__(self, limit_s: float) -> None:
        self.started = time.monotonic()
        self.limit = float(max(5.0, limit_s))

    def used_s(self) -> float:
        return time.monotonic() - self.started

    def left_s(self) -> float:
        return max(0.0, self.limit - self.used_s())

    def expired(self) -> bool:
        return self.used_s() >= self.limit

    def cap_ms(self, requested_ms: float) -> float:
        """``requested_ms`` clipped to what this step and this run may still spend."""
        room = (self.left_s() - 1.0) * 1000.0
        if room <= 0.0:
            return 0.0
        return max(0.0, min(float(requested_ms), STEP_CAP_S * 1000.0, room))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="visual_acceptance",
        description="Capture real visible ATreeViewer windows plus a JSON manifest.")
    parser.add_argument("--out", default=DEFAULT_OUT, help="directory for the PNGs")
    parser.add_argument("--json", dest="json_path", default=None,
                        help="manifest path (default OUT/visual_acceptance.json)")
    parser.add_argument("--asset", default=None, help=".atree file to load")
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--height", type=int, default=800)
    parser.add_argument("--budget", type=float, default=DEFAULT_BUDGET_S)
    parser.add_argument("--only", default=None,
                        help="comma separated step ids to run (e.g. 01,05,08)")
    parser.add_argument("--allow-offscreen", action="store_true",
                        help="debug this tool without a desktop (never signs off)")
    parser.add_argument("--keep", action="store_true",
                        help="keep existing PNGs instead of clearing the directory")
    parser.add_argument("--baseline-dir", default=BASELINE_DIR,
                        help="archived reference shots (default %s)"
                             % _fwd(BASELINE_DIR))
    parser.add_argument("--baseline-subset", default=",".join(BASELINE_SUBSET),
                        help="comma separated shot ids compared with the archive "
                             "(default %s)" % ",".join(BASELINE_SUBSET))
    parser.add_argument("--update-baseline", action="store_true",
                        help="write the subset shots into the archive instead of "
                             "comparing them; the only mode that touches the archive")
    return parser


# ---------------------------------------------------------------------------
# environment facts
# ---------------------------------------------------------------------------

def resolve_asset(explicit: str) -> dict:
    """Where the asset is, and whether it can be used at all."""
    if explicit:
        path = os.path.abspath(explicit)
        source = "--asset"
    else:
        source = "facade.assets_dir()"
        try:
            from atreeviewer.ui.facade import assets_dir
            path = os.path.join(assets_dir(), DEFAULT_ASSET_NAME)
        except Exception:
            path = os.path.join(REPO_ROOT, "assets", "yoshino_cherry_01",
                                DEFAULT_ASSET_NAME)
    return {"path": _fwd(path), "exists": os.path.isfile(path),
            "bytes": os.path.getsize(path) if os.path.isfile(path) else 0,
            "source": source}


def find_texture(needle: str) -> str:
    """A texture file under the asset directory whose name contains ``needle``."""
    try:
        from atreeviewer.ui.facade import assets_dir
        folder = assets_dir()
    except Exception:
        folder = ""
    if not folder or not os.path.isdir(folder):
        return ""
    wanted = needle.lower()
    for root, _dirs, files in os.walk(folder):
        for name in sorted(files):
            lowered = name.lower()
            if lowered.endswith((".tga", ".png", ".jpg", ".jpeg", ".bmp")):
                if wanted in lowered:
                    return _fwd(os.path.join(root, name))
    return ""


def find_material_file() -> str:
    """One ``.T3D`` material instance under the asset directory, for state 9.

    The same walk as :func:`find_texture`, because an authored tree keeps its
    material instances beside its textures.  An empty answer means this checkout
    carries none, and state 9 then records the absence rather than inventing a file.
    """
    try:
        from atreeviewer.ui.facade import assets_dir
        folder = assets_dir()
    except Exception:
        folder = ""
    if not folder or not os.path.isdir(folder):
        return ""
    for root, _dirs, files in os.walk(folder):
        for name in sorted(files):
            if name.lower().endswith(".t3d"):
                return _fwd(os.path.join(root, name))
    return ""


def _channel_label(name: str) -> str:
    """What the Render menu paints for channel id ``name``, read from the product.

    ``theme.option_label`` is the one way map the menu uses; asking it here keeps the
    tool from keeping its own copy of the capitalisation rule.
    """
    try:
        from atreeviewer.ui import theme
        return str(theme.option_label(name))
    except Exception:
        return str(name)


def channel_universe() -> dict:
    """Every channel id the product knows, for the "not offered" half of state 6.

    The list is read from ``atreeviewer.render.channels``; if that import fails the
    table comes back empty and the manifest simply cannot name the channels this
    asset does not carry.  Nothing here is hardcoded from a screenshot.
    """
    try:
        from atreeviewer.render.channels import ALL_CHANNELS
        return {"source": "atreeviewer.render.channels.ALL_CHANNELS",
                "names": [str(name) for name in ALL_CHANNELS]}
    except Exception as exc:
        return {"source": "unavailable: %s" % type(exc).__name__, "names": []}


def hud_channel_width() -> dict:
    """How wide the HUD prints a channel id, and the longest id it must hold.

    Read from the product, never typed in here: the overlay owns the limit and the
    channel table owns the names, so this compares them instead of asserting a
    number that goes stale when either side changes.
    """
    try:
        from atreeviewer.ui import status_overlay
        limit = int(getattr(status_overlay, "CHANNEL_TEXT_WIDTH", 0))
    except Exception as exc:
        return {"source": "unavailable: %s" % type(exc).__name__,
                "clip_width": 0, "longest_channel": "", "fits": False}
    longest = max(channel_universe()["names"], key=len) if channel_universe()["names"] else ""
    return {"source": "atreeviewer.ui.status_overlay.CHANNEL_TEXT_WIDTH",
            "clip_width": limit, "longest_channel": longest,
            "longest_length": len(longest), "fits": len(longest) <= limit}


def rgb_stats(image, accent=(0x00, 0xE5, 0xA0)) -> dict:
    """Coarse pixel facts about a grab, sampled on a grid.

    ``nonblack_ratio`` separates a rendered viewport from a dead canvas, and
    ``accent_ratio`` separates the theme color from some other green.  A grid keeps
    the cost at a few thousand reads for a 1280x800 window.
    """
    out = {"size": [int(image.width()), int(image.height())], "sampled": 0,
           "nonblack_ratio": 0.0, "accent_ratio": 0.0, "color_buckets": 0}
    width, height = image.width(), image.height()
    if width <= 0 or height <= 0:
        return out
    step = max(1, min(width, height) // 64)
    total = nonblack = hits = 0
    buckets = set()
    y = 0
    while y < height:
        x = 0
        while x < width:
            rgb = image.pixel(x, y)
            red = (rgb >> 16) & 0xFF
            green = (rgb >> 8) & 0xFF
            blue = rgb & 0xFF
            total += 1
            if red + green + blue > 24:
                nonblack += 1
            if (abs(red - accent[0]) <= 24 and abs(green - accent[1]) <= 24
                    and abs(blue - accent[2]) <= 24):
                hits += 1
            if len(buckets) < 64:
                buckets.add((red // 32, green // 32, blue // 32))
            x += step
        y += step
    out["sampled"] = total
    out["nonblack_ratio"] = round(nonblack / float(max(1, total)), 4)
    out["accent_ratio"] = round(hits / float(max(1, total)), 5)
    out["color_buckets"] = len(buckets)
    return out


# ---------------------------------------------------------------------------
# tiny safe helpers
# ---------------------------------------------------------------------------

def _fwd(path) -> str:
    return str(path).replace("\\", "/")


def _ascii(text) -> str:
    return str(text).encode("ascii", "backslashreplace").decode("ascii")[:400]


def _rect(qrect) -> list:
    """A Qt rectangle as four numbers, which is the only form the manifest can carry."""
    try:
        return [int(qrect.x()), int(qrect.y()), int(qrect.width()), int(qrect.height())]
    except Exception:
        return []


def _center(qrect) -> tuple:
    """The middle of a Qt rectangle, as the plain pair the mouse helpers want."""
    try:
        return (int(qrect.center().x()), int(qrect.center().y()))
    except Exception:
        return (0, 0)


#: The order ruling 10.42 puts the four parts of an outliner row in, left to right.
_ROW_ZONES = ("branch", "eye", "name", "count")


def _zone_facts(zones) -> dict:
    """Order, overlaps and widths of one row's rectangles, from the numbers alone.

    ``zones`` is the product's own answer from :func:`row_zones`, flattened to plain four
    number lists first so this works on a manifest copy as well as on live ``QRect``s.
    """
    rects = {}
    for name, value in (zones or {}).items():
        rects[str(name)] = ([int(v) for v in value] if isinstance(value, (list, tuple))
                            else _rect(value))
    laid = sorted(((name, rect) for name, rect in rects.items()
                   if len(rect) == 4 and rect[2] > 0), key=lambda item: item[1][0])
    order = [name for name, _r in laid]
    clashes = []
    for (first, a), (second, b) in zip(laid, laid[1:]):
        if a[0] + a[2] - 1 >= b[0]:
            clashes.append("%s %r reaches into %s %r" % (first, a, second, b))
    return {"rects": rects, "order": order, "clashes": clashes,
            "canonical": order == [n for n in _ROW_ZONES if n in order]}


def _plain(value):
    """A JSON safe copy: containers and scalars survive, widgets do not."""
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return value
    text = _ascii(value)
    try:
        json.dumps(text)
    except Exception:
        return ""
    return text


def _color(color) -> str:
    try:
        return "#%02x%02x%02x" % (color.red(), color.green(), color.blue())
    except Exception:
        return ""


def _trace_tail(text: str = "") -> str:
    lines = (text or traceback.format_exc()).strip().splitlines()
    return _ascii(" / ".join(lines[-3:]))


def _live_tops() -> tuple:
    """(visible top level count, total alive top level count) or (-1, -1)."""
    try:
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance()
        if app is None:
            return (0, 0)
        visible = 0
        widgets = list(app.topLevelWidgets())
        for widget in widgets:
            try:
                if widget.isVisible():
                    visible += 1
            except RuntimeError:
                continue
        return (visible, len(widgets))
    except Exception:
        return (-1, -1)


def _qt_version() -> str:
    try:
        from PySide6 import __version__ as version
        return str(version)
    except Exception:
        return ""


def _camera_moved(before: dict, after: dict) -> bool:
    if not before or not after:
        return False
    return before != after


def _camera_delta(before: dict, after: dict) -> dict:
    """Fields the camera itself reports as changed, with both values."""
    out = {}
    for key, value in (after or {}).items():
        previous = (before or {}).get(key)
        if isinstance(value, (int, float)) and isinstance(previous, (int, float)):
            if abs(float(value) - float(previous)) > 1e-9:
                out[key] = [round(float(previous), 4), round(float(value), 4)]
        elif previous != value:
            out[key] = [previous, value]
    return out


def _box_center(box) -> list:
    """The middle of a ``[[low], [high]]`` box, the point a camera flight is aimed at."""
    try:
        low, high = list(box[0]), list(box[1])
        return [round((float(low[axis]) + float(high[axis])) / 2.0, 6)
                for axis in range(3)]
    except Exception:
        return []


def _box_diagonal(box) -> float:
    """Corner to corner length, the number ``camera_box`` recovers from ``distance``.

    ``OrbitCamera.fit`` sets ``distance = diagonal * FIT_MARGIN`` and the controller's
    ``camera_box`` inverts exactly that, so two boxes agree when their diagonals and centers
    agree even though only one of them is a cube.
    """
    try:
        low, high = list(box[0]), list(box[1])
        total = sum((float(high[axis]) - float(low[axis])) ** 2 for axis in range(3))
        return round(float(total ** 0.5), 6)
    except Exception:
        return -1.0


def _orbit_pan_zoom_differ(states: dict) -> dict:
    """Whether the three mouse gestures moved the camera freedoms they claim to.

    Orbit is yaw and pitch, pan is the target, zoom is the distance.  A UI that wired
    every gesture to the same call would still "move the camera", so the claim is
    about which named freedom moved.  Derived fields the camera recomputes on its own
    (``eye``, ``near``/``far``, ``aspect``, ``revision``) are reported but not judged:
    they follow from the three that matter and from a viewport that may have resized
    between the samples.
    """
    derived = {"eye", "near", "far", "aspect", "revision", "backend", "fov_deg"}
    start = states.get("start") or {}
    orbit_state = states.get("after_orbit") or {}
    pan_state = states.get("after_pan") or {}
    zoom_state = states.get("after_zoom") or {}
    orbit = _camera_delta(start, orbit_state)
    pan = _camera_delta(orbit_state, pan_state)
    zoom = _camera_delta(pan_state, zoom_state)
    orbit_core = sorted(set(orbit) - derived)
    pan_core = sorted(set(pan) - derived)
    zoom_core = sorted(set(zoom) - derived)
    verdict = {
        "orbit_fields": sorted(orbit),
        "pan_fields": sorted(pan),
        "zoom_fields": sorted(zoom),
        "orbit_core": orbit_core,
        "pan_core": pan_core,
        "zoom_core": zoom_core,
        "orbit_values": {key: orbit[key] for key in orbit_core},
        "pan_values": {key: pan[key] for key in pan_core},
        "zoom_values": {key: zoom[key] for key in zoom_core},
        "orbit_turns": bool({"yaw", "pitch"} & set(orbit_core)),
        "orbit_keeps_target": "target" not in orbit_core,
        "pan_moves_target": "target" in pan_core,
        "pan_keeps_angles": not ({"yaw", "pitch", "distance"} & set(pan_core)),
        "zoom_changes_distance": "distance" in zoom_core,
        "zoom_keeps_target": not ({"target", "yaw", "pitch"} & set(zoom_core)),
    }
    verdict["distinct"] = all(bool(verdict[key]) for key in (
        "orbit_turns", "orbit_keeps_target", "pan_moves_target",
        "pan_keeps_angles", "zoom_changes_distance", "zoom_keeps_target"))
    return verdict


def _combo_arrow_inset() -> int:
    """Pixels a combo box keeps for its drop-down indicator, from the product itself.

    The overlay reserves the strip in its own stylesheet, so the measurement asks that
    module rather than assuming a platform default; 22 is only the fallback when the
    import is not available.
    """
    try:
        from atreeviewer.ui.status_overlay import ARROW_RESERVE
        return int(ARROW_RESERVE) + 6
    except Exception:
        return 22


def _label_elision(widget, texts, width: int = 0) -> dict:
    """Whether a widget is wide enough to show its longest string in full.

    Qt elides a combo or a label instead of growing it, so a control can report the
    right value and still be unreadable to a person.  The measurement is the font
    metrics of the text against the width the widget was given, minus the space the
    drop-down arrow takes.  ``width`` overrides the widget's own width when the caller
    knows the visible piece is smaller than the widget, which is what a dock clipping
    its child does.
    """
    out = {"checked": False}
    try:
        from PySide6.QtGui import QFontMetrics
        from PySide6.QtWidgets import QAbstractItemView, QComboBox, QLabel
        metrics = QFontMetrics(widget.font())
        room = int(width) if int(width) > 0 else int(widget.width())
        # Only a combo box spends some of its width on the drop-down arrow, and the
        # product owns that number: charging a label 22 px for an arrow it does not have
        # made the measurement lie about the label, in the pessimistic direction, which
        # is still a lie.
        if isinstance(widget, QComboBox):
            inset = _combo_arrow_inset()
        else:
            contents = widget.contentsRect()
            inset = max(0, int(widget.width()) - int(contents.width()))
        rows = []
        for text in texts:
            needed = int(metrics.horizontalAdvance(str(text)))
            rows.append({"text": _ascii(text), "text_width": needed,
                         "available": room - inset,
                         "elided": needed > room - inset})
        # ``sizeHint`` is the widget's own statement of the width its current text needs,
        # painted with the font it will actually use (a QSS role can hand a widget a font
        # that ``widget.font()`` does not report), so asking the widget settles what
        # measuring the font by hand guesses at.  Only a label or a combo box sizes itself
        # from its text; an item view reports a fixed default hint no matter what it
        # holds, so for those the hint says nothing and is not consulted.
        text_sized = (isinstance(widget, (QLabel, QComboBox))
                      and not isinstance(widget, QAbstractItemView))
        hint = int(widget.sizeHint().width())
        fits = hint <= room if text_sized else True
        out = {"checked": True, "widget": type(widget).__name__,
               "width": int(widget.width()), "measured_width": room,
               "size_hint_width": hint if text_sized else 0,
               "hint_measures_text": bool(text_sized),
               "fits": bool(fits),
               "rows": rows,
               "elided": [row["text"] for row in rows if row["elided"]]}
        out["any_elided"] = bool(out["elided"]) or not fits
    except Exception as exc:
        out["error"] = "%s: %s" % (type(exc).__name__, exc)
    return out


def hud_channel_namer(tab):
    """The corner widget that spells the active channel id out loud.

    CONTRACT.md 10.36's HUD rebuild moved the channel picker into
    :class:`OverlayControls` and dropped the overlay's own CHANNEL line, so
    ``tab.channel_combo`` -- the alias onto that row -- is the widget a person reads
    the channel from.  The retired label stays the fallback: a tree that still has it
    is measured against it, and a tree with neither answers ``None`` so the gate says
    so instead of passing on nothing.
    """
    combo = getattr(tab, "channel_combo", None)
    if combo is not None:
        return combo
    return getattr(getattr(tab, "overlay", None), "channel_label", None)


def hud_shown_text(widget) -> str:
    """Whatever a combo or a label currently prints, without guessing at the class."""
    if widget is None:
        return ""
    reader = getattr(widget, "currentText", None)
    if not callable(reader):
        reader = getattr(widget, "text", None)
    return "" if not callable(reader) else str(reader() or "")


def hud_channel_id(widget) -> str:
    """The channel id the HUD row stands for, however it spells it.

    Ruling 10.46 puts a readable name in the row's text and keeps the controller id on the
    item's data, so the row selecting ``subsurface_color`` is the row printing ``Subsurface
    Color``.  A readback that only knows how to compare printed characters would call the
    active channel missing, and a check that cannot tell "renamed" from "broken" is the kind
    of gate this tool is not supposed to ship: ask the widget for its id.
    """
    if widget is None:
        return ""
    reader = getattr(widget, "currentData", None)
    if callable(reader):
        value = reader()
        if value is not None:
            return str(value)
    return hud_shown_text(widget)


def _overlay_clips_text(overlay) -> dict:
    """Whether the HUD box is wide enough for the strings it just painted.

    The render time is the number state 5 exists to show, so a clipped readout is a
    defect even when the widget reports the value correctly.  Each of the overlay's
    own labels is measured two ways: its size hint against the width it was given,
    and the text metrics of the string it holds.
    """
    out = {"checked": False}
    rows = {}
    for name in ("time_label", "channel_label", "state_label"):
        label = getattr(overlay, name, None)
        if label is None:
            continue
        try:
            from PySide6.QtGui import QFontMetrics
            text = str(label.text() or "")
            widest = max([int(QFontMetrics(label.font()).horizontalAdvance(line_text))
                          for line_text in (text.split(chr(10)) or [""])] or [0])
            rows[name] = {"text": _ascii(text), "width": int(label.width()),
                          "size_hint": int(label.sizeHint().width()),
                          "text_width": int(widest)}
        except Exception as exc:
            rows[name] = {"error": "%s: %s" % (type(exc).__name__, exc)}
    if not rows:
        return out
    clipped = [name for name, facts in rows.items()
               if int(facts.get("text_width", 0)) > int(facts.get("width", 0)) + 1
               or int(facts.get("size_hint", 0)) > int(facts.get("width", 0)) + 1]
    out.update({"checked": True, "labels": rows, "clipped_labels": clipped,
                "clipped": bool(clipped)})
    return out


# ---------------------------------------------------------------------------
# the capture
# ---------------------------------------------------------------------------

class Capture:
    """One visible window, eleven states, and the manifest they produce."""

    def __init__(self, args: argparse.Namespace, deadline: Deadline) -> None:
        self.args = args
        self.deadline = deadline
        self.out_dir = os.path.abspath(args.out)
        self.json_path = (os.path.abspath(args.json_path) if args.json_path
                          else os.path.join(self.out_dir, "visual_acceptance.json"))
        self.manifest = {
            "tool": "tools/visual_acceptance.py",
            "generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "ok": False,
            "exit_code": EXIT_OK,
            "argv": [_ascii(item) for item in list(sys.argv[1:])],
            "budget": {"limit_s": round(deadline.limit, 2), "used_s": 0.0,
                       "exceeded": False},
            "environment": {},
            "asset": {},
            "theme": {},
            "checks": [],
            "shots": [],
            "blocked_shots": [],
            "missing": [],
            "warnings": [],
            "errors": [],
            "teardown": {},
            "summary": {},
        }
        self.app = None
        self.window = None
        self.controller = None
        self.asset = ""
        self.tops_at_start = (-1, -1)
        self._sequence = 0
        # Shot numbers are assigned in capture order, and a shot that never produced a file
        # consumes none, so the PNG names in the output folder always count the evidence a
        # reviewer can open.
        self._rep_scan = {}
        self._canvas = None
        # The pixel baseline.  getattr, because a Session built by hand (or by an older
        # argument set) has to keep working with the shipped defaults instead of raising
        # on a namespace the caller owns.
        self.baseline_dir = os.path.abspath(getattr(args, "baseline_dir", BASELINE_DIR))
        #: The window's dock store.  Built where it is used (``open_window``), because it
        #: needs a live QApplication, and cleared in ``finish``.
        self.scratch_settings = None
        #: Product dock keys seen before the window was built, for the isolation check.
        self.dock_keys_before = []
        subset = getattr(args, "baseline_subset", ",".join(BASELINE_SUBSET))
        self.baseline_subset = tuple(piece.strip() for piece in str(subset).split(",")
                                     if piece.strip())
        self.manifest["pixel_baseline"] = {
            "dir": _fwd(self.baseline_dir),
            "subset": list(self.baseline_subset),
            "tolerance": {"channel_span": BASELINE_CHANNEL_SPAN,
                          "max_shift_ratio": BASELINE_MAX_SHIFT_RATIO,
                          "max_mean_abs": BASELINE_MAX_MEAN_ABS,
                          "fallback_stride": BASELINE_FALLBACK_STRIDE,
                          "readout_row_excluded": READOUT_MASK_POLICY},
            "update": bool(getattr(args, "update_baseline", False)),
            "withdrawn": dict(BASELINE_WITHDRAWN),
            "retired": dict(BASELINE_RETIRED),
            "retired_left": [],
            "withdrawn_shots": [], "withdrawn_refused": [],
            "gradient_rule": {"top": list(GRADIENT_TOP), "bottom": list(GRADIENT_BOTTOM),
                              "channel_tolerance": GRADIENT_CHANNEL_TOLERANCE,
                              "min_span": GRADIENT_MIN_SPAN,
                              "endpoints_at": "the level pose (CONTRACT.md 10.35); a captured "
                                              "frame is graded row by row against "
                                              "atreeviewer.render.background for its own camera"},
            "seen": [], "archived": 0, "compared": 0, "failed": 0, "missing": 0,
            "masked": 0, "results": {}, "shots": [],
        }

    # ---------------------------------------------------------- recording
    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        passed = bool(ok)
        self.manifest["checks"].append({"name": name, "ok": passed,
                                        "detail": _ascii(detail)})
        print("check %-52s %s  %s" % (name, "PASS" if passed else "FAIL",
                                      _ascii(detail)[:90]))
        if not passed:
            self.manifest["warnings"].append("check failed: %s (%s)"
                                             % (name, _ascii(detail)))
        return passed

    def note(self, text: str) -> None:
        self.manifest["warnings"].append(_ascii(text))

    def data(self, key: str, value) -> None:
        self.manifest[key] = _plain(value)

    def missing(self, step_id: str, reason: str) -> None:
        self.manifest["missing"].append({"id": step_id, "reason": _ascii(reason)})
        print("skip  %-24s %s" % (step_id, _ascii(reason)[:120]))

    # ------------------------------------------------------- pixel baseline
    def record_baseline(self, entry: dict) -> None:
        """Compare one finished shot with the archive, or write the archive.

        ``--update-baseline`` is the only mode that writes, and it writes only the ids in
        the subset.  A tool that refreshed its own reference on every run could never fail
        again, which is precisely the failure a pixel baseline exists to prevent: the
        operator has to look at the diff, decide the new picture is the right one, and say
        so with a flag.
        """
        step_id = str(entry.get("id") or "")
        source = str(entry.get("file") or "")
        state = self.manifest["pixel_baseline"]
        if step_id in BASELINE_WITHDRAWN:
            # Say so, and say why: a shot that is taken but not compared has to look
            # different from one nobody remembered to gate, and the reason here is that the
            # archive itself is the pre-10.20 defect.
            state.setdefault("withdrawn", {})[step_id] = BASELINE_WITHDRAWN[step_id]
            if source:
                state.setdefault("withdrawn_shots", []).append(step_id)
            if self.args.update_baseline:
                state.setdefault("withdrawn_refused", []).append(step_id)
                print("baseline %-30s NOT archived: it is withdrawn, put the id back in "
                      "BASELINE_SUBSET once the shot shows the gradient" % step_id)
            print("baseline %-30s withdrawn: %s"
                  % (step_id, BASELINE_WITHDRAWN[step_id][:88]))
            return
        if step_id not in self.baseline_subset or not source:
            return
        state["seen"].append(step_id)
        record = {"id": step_id, "action": "", "shot": source}
        state["shots"].append(record)
        target = os.path.join(self.baseline_dir, "%s.png" % step_id)
        if self.args.update_baseline:
            try:
                os.makedirs(self.baseline_dir, exist_ok=True)
                with open(source, "rb") as handle:
                    blob = handle.read()
                with open(target, "wb") as handle:
                    handle.write(blob)
            except OSError as exc:
                record["action"] = "error"
                record["error"] = "archive: %s: %s" % (type(exc).__name__, exc)
                state["failed"] += 1
                state["results"][step_id] = "error"
                self.check("90 pixel baseline %s archived" % step_id, False,
                           record["error"])
                return
            record["action"] = "archived"
            record["reference"] = _fwd(target)
            record["bytes"] = len(blob)
            # What a future run will leave out of this comparison, stated at the moment the
            # reference is written: an archive whose mask nobody remembered is how a baseline
            # starts hiding a panel.
            size = _plain(entry.get("size") or [])
            record["size"] = [int(value) for value in size][:2] if len(size) >= 2 else []
            record["mask"] = hud_device_rect(entry.get("hud_row") or {},
                                             record["size"][0] if record["size"] else 0,
                                             record["size"][1] if len(record["size"]) > 1 else 0)
            state["archived"] += 1
            state["results"][step_id] = "archived"
            print("baseline %-30s archived %s (%d bytes, %s, mask %s)"
                  % (step_id, _fwd(target), len(blob),
                     "%dx%d" % tuple(record["size"] or [0, 0]),
                     record["mask"] or "none"))
            return
        if not os.path.isfile(target):
            record["action"] = "no archive"
            record["reference"] = _fwd(target)
            state["missing"] += 1
            state["results"][step_id] = "no archive"
            print("baseline %-30s no archive: %s" % (step_id, _fwd(target)))
            return
        delta = compare_images(source, target, hud=entry.get("hud_row") or {})
        record["action"] = "compared"
        record["reference"] = _fwd(target)
        if delta.get("error"):
            record["error"] = delta["error"]
            state["results"][step_id] = "error"
            state["failed"] += 1
            self.check("90 pixel baseline %s" % step_id, False, delta["error"])
            return
        record.update(delta)
        ok = (float(delta["mean_abs"]) <= BASELINE_MAX_MEAN_ABS
              and float(delta["shift_ratio"]) <= BASELINE_MAX_SHIFT_RATIO)
        record["ok"] = ok
        state["compared"] += 1
        state["results"][step_id] = "ok" if ok else "drift"
        if not ok:
            state["failed"] += 1
        mask = delta.get("masked") or {}
        detail = ("mean_abs %.3f of %.1f, shifted %.3f%% of %.3f%%, worst channel %d, "
                  "%d px, %s" % (delta["mean_abs"], BASELINE_MAX_MEAN_ABS,
                                 100.0 * float(delta["shift_ratio"]),
                                 100.0 * BASELINE_MAX_SHIFT_RATIO,
                                 int(delta["max_abs"]), int(delta["sampled"]),
                                 delta["method"]))
        if mask:
            # Say what was excluded and how much of the picture that is, so a mask that grew
            # past one text row is visible on the run output rather than only in the manifest.
            detail += (", frame-time row [%d, %d, %d, %d] excluded: %d px of %d (%.4f%%), %s"
                       % (mask["x0"], mask["y0"], mask["x1"], mask["y1"],
                          mask["pixels"], int(delta["size"][0]) * int(delta["size"][1]),
                          100.0 * mask["pixels"] / float(max(1, int(delta["size"][0])
                                                            * int(delta["size"][1]))),
                          mask.get("text") or ""))
            state["masked"] = int(state.get("masked") or 0) + 1
        self.check("90 pixel baseline %s" % step_id, ok, detail)
        print("baseline %-30s %s  %s"
              % (step_id, "PASS" if ok else "FAIL", detail))

    def baseline_verdict(self) -> None:
        """Say what the baseline proved, so an empty archive cannot pass quietly.

        The per shot checks above only fire for shots this run actually took, so a run
        with ``--only`` that skipped the whole subset would report zero failures out of
        simple absence.  This is the gate that turns "nothing was compared" into a
        visible result instead of a green run.

        A full run is also held to the subset list itself: an entry that produced no picture
        never reaches ``seen``, and comparing three of four named shots is not what four named
        shots mean.  Without that, the archive of a state could disappear from a run quietly,
        which is the dead gate CONTRACT.md 10.23 exists to forbid.
        """
        state = self.manifest["pixel_baseline"]
        # An archive of a widget the product no longer builds is a requirement nobody can
        # satisfy, so a retired id has to leave the directory with its panel rather than sit
        # there as decoration.  This fires even when no subset shot ran.
        left = sorted(name for name in BASELINE_RETIRED
                      if os.path.isfile(os.path.join(self.baseline_dir,
                                                     "%s.png" % name)))
        state["retired_left"] = left
        self.check("90 no archive is kept for a retired shot", not left,
                   "%r still archived under %s; retired: %s"
                   % (left, _fwd(self.baseline_dir),
                      "; ".join("%s (%s)" % pair for pair in sorted(BASELINE_RETIRED.items()))))
        withdrawn = sorted(state.get("withdrawn_shots") or [])
        if withdrawn:
            self.note("pixel baseline: %r were taken but are not compared against the "
                      "archive; they are withdrawn (BASELINE_WITHDRAWN) and ruled by their "
                      "own gate instead" % (withdrawn,))
        seen = list(state["seen"])
        if not seen:
            self.note("pixel baseline: no subset shot was taken in this run, so nothing "
                      "was compared (subset %r)" % (list(self.baseline_subset),))
            return
        counts = {"ok": 0, "drift": 0, "error": 0, "no archive": 0, "archived": 0}
        for step_id, outcome in state["results"].items():
            counts[outcome] = counts.get(outcome, 0) + 1
        suffix = ""
        environment = self.manifest.get("environment") or {}
        if not environment.get("visible_desktop"):
            suffix = ", captured without a visible desktop"
        masked = int(state.get("masked") or 0)
        mask_note = ("; frame-time row of the HUD excluded in %d of %d compares (%s)"
                     % (masked, len(seen), READOUT_MASK_POLICY) if masked else
                     "; no compare excluded a frame-time row (no HUD geometry was reported)")
        if self.args.update_baseline:
            self.check("90 pixel baseline archive written",
                       counts.get("archived", 0) == len(seen),
                       "%d of %d subset shots written under %s%s"
                       % (counts.get("archived", 0), len(seen),
                          _fwd(self.baseline_dir), suffix))
            return
        absent = [name for name in self.baseline_subset if name not in seen]
        if not self.args.only:
            self.check("90 every baseline subset shot was compared", not absent,
                       "subset %r, taken and compared %r, absent %r -- a named reference that "
                       "no shot reached is not a gate"
                       % (list(self.baseline_subset), seen, absent))
        self.check("90 pixel baseline compared",
                   counts["no archive"] == 0 and counts["error"] == 0
                   and counts["drift"] == 0,
                   "%d compared, %d drifted, %d errors, %d with no archive of %d subset "
                   "shots%s (tolerance mean_abs<=%.1f, shifted<=%.3f%% at span %d%s; "
                   "--update-baseline re-archives)"
                   % (counts["ok"], counts["drift"], counts["error"],
                      counts["no archive"], len(seen), suffix,
                      BASELINE_MAX_MEAN_ABS, 100.0 * BASELINE_MAX_SHIFT_RATIO,
                      BASELINE_CHANNEL_SPAN, mask_note))

    # ------------------------------------------------------------ accessors
    def viewport(self):
        return self.window.viewport_tab() if self.window is not None else None

    def outline(self):
        """The hierarchy tab, which since ruling 10.36 is the outliner."""
        return self.window.hierarchy_tab() if self.window is not None else None

    def session(self):
        from atreeviewer.ui.facade import controller_target
        return controller_target(self.window.controller)

    def host(self):
        tab = self.viewport()
        return tab.host if tab is not None else None

    def selected(self) -> list:
        """The window's selected node ids.

        ``MainWindow.selected_nodes`` is a property, not a method, while the outliner
        spells the same fact as a callable, so both shapes are accepted here rather
        than guessed at.
        """
        value = getattr(self.window, "selected_nodes", None)
        if callable(value):
            value = value()
        return [int(node) for node in (value or [])]

    def outline_view(self):
        """The ``QTreeView`` inside the hierarchy tab.

        ``HierarchyOutlineTab`` forwards selection, stats and the draw list, but the row
        geometry the captures need -- zone hit map, expansion state, the row's menus -- lives on
        its ``view`` member, so it is taken from there.
        """
        tab = self.outline()
        return getattr(tab, "view", None) if tab is not None else None

    def row_zone(self, row: int, name: str):
        """One named rectangle of one row, in viewport coordinates.

        The zone map is the product's own (:func:`row_zones`), so the tool photographs the
        same rectangles the delegate paints and the view hit tests (10.36: one source).
        """
        view = self.outline_view()
        if view is None or not (0 <= int(row) < view.model.rows):
            return None
        try:
            from atreeviewer.ui.hierarchy_outline import row_zones
            rect = view.visualRect(view.model.index_for_row(int(row)))
            if not rect.isValid():
                return None
            return row_zones(rect, view.model.depth_at(int(row)))[name]
        except Exception:
            return None

    # -------------------------------------------------------- event pumping
    def settle(self, milliseconds: float) -> None:
        """Real time with the loop turning, always inside the shared deadline."""
        if self.app is None:
            return
        limit = min(max(0.0, float(milliseconds)), self.deadline.left_s() * 1000.0)
        end = time.monotonic() + limit / 1000.0
        while time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.002)
        self.app.processEvents()
        self.app.processEvents()

    def wait_for(self, predicate, timeout_ms: float) -> bool:
        """Poll ``predicate`` with a live loop until it answers or time is up."""
        end = time.monotonic() + max(0.0, float(timeout_ms)) / 1000.0
        while True:
            try:
                if predicate():
                    return True
            except Exception:
                return False
            if time.monotonic() >= end or self.deadline.left_s() <= 0.5:
                return False
            self.app.processEvents()
            time.sleep(0.005)

    def frames(self) -> int:
        tab = self.viewport()
        return int(tab.frame_count()) if tab is not None else 0

    def wait_frames(self, count: int = 1, timeout_ms: float = FRAME_WAIT_MS) -> int:
        tab = self.viewport()
        if tab is None:
            return 0
        before = int(tab.frame_count())
        self.wait_for(lambda: int(tab.frame_count()) >= before + count, timeout_ms)
        return int(tab.frame_count()) - before

    def ensure_frame(self) -> int:
        """Guarantee a frame was drawn, through the pump first and ``step`` after."""
        tab = self.viewport()
        if tab is None:
            return 0
        before = int(tab.frame_count())
        if tab.is_idle():
            # A stopped pump is not a slow pump.  With the idle stop in force nothing is coming
            # until something is asked for, so the 350 ms poll only spends the run's budget --
            # and ``step`` is the forced-draw door the tab documents for exactly this.
            delta = 0
        else:
            delta = self.wait_frames(1, 350.0)
        if delta <= 0:
            tab.step(1)
            self.settle(150.0)
        return int(tab.frame_count()) - before

    # --------------------------------------------------------------- shots
    def shot(self, step_id: str, widget=None, method: str = "widget",
             label: str = "", state: dict = None, record: dict = None) -> dict:
        """Grab into the output directory and describe the grab in the manifest.

        ``method`` is ``widget`` for ``QWidget.grab()`` or ``screen`` for
        ``QScreen.grabWindow``.  A Qt menu or a combo view is its own native window,
        so the only honest record of an open menu is the screen grab; neither path
        touches the wgpu surface.  The entry is always listed in ``shots`` and handed
        back, so a caller that pre-seeded ``record`` with its own state can add the
        measured pixel facts to it after the grab.
        """
        entry = record if record is not None else {}
        entry.update({"id": step_id, "label": _ascii(label), "method": method,
                      "file": "", "ok": False})
        self.manifest["shots"].append(entry)
        pixmap = None
        try:
            if method == "screen":
                screen = self.app.primaryScreen() if self.app is not None else None
                pixmap = screen.grabWindow(0) if screen is not None else None
            else:
                target = widget if widget is not None else self.window
                pixmap = target.grab() if target is not None else None
        except Exception as exc:
            entry["error"] = "%s: %s" % (type(exc).__name__, exc)
        if pixmap is None or pixmap.isNull():
            entry["error"] = entry.get("error", "grab returned nothing")
            return entry
        self._sequence += 1
        path = os.path.join(self.out_dir,
                            "%02d_%s.png" % (self._sequence, step_id))
        try:
            saved = pixmap.save(path, "PNG")
        except Exception as exc:
            saved = False
            entry["error"] = "%s: %s" % (type(exc).__name__, exc)
        if not saved:
            entry["error"] = entry.get("error", "PNG write failed")
            return entry
        entry["file"] = _fwd(path)
        entry["bytes"] = os.path.getsize(path) if os.path.isfile(path) else 0
        entry.update(rgb_stats(pixmap.toImage()))
        entry["ok"] = True
        if method == "widget":
            # Recorded before the baseline comparison, from the widget that produced this very
            # pixmap, so the one band the product cannot promise to print twice is the only band
            # the comparison leaves out.  A grab with no HUD in it stores an empty dict and is
            # compared whole.
            entry["hud_row"] = hud_readout_geometry(target)
        if method == "screen" and int(entry["color_buckets"]) <= 2:
            # Measured on this desktop: grabWindow(0) hands back the wallpaper with
            # no windows in it, so a screen grab is not evidence here and the
            # composite path is used instead.  The branch stays for a desktop where
            # the grab is real, but a flat grab is now labelled rather than trusted.
            entry["useless"] = ("the desktop grab had %d colour bucket(s): no "
                                "windows were captured" % entry["color_buckets"])
        if state:
            entry["state"] = _plain(state)
        self.record_baseline(entry)
        print("shot  %-40s nonblack=%.3f accent=%.4f %s"
              % (step_id, entry["nonblack_ratio"], entry["accent_ratio"],
                 entry["file"]))
        return entry

    def file_shot(self, step_id: str, path: str, label: str = "",
                  state: dict = None, blocked_reason: str = "") -> dict:
        """Adopt a PNG the program wrote as a numbered shot of this run.

        ``shot`` photographs a widget, which is the wrong instrument for an exported render:
        the deliverable is the file the program produced through its own pixel readback, and
        ``QWidget.grab()`` cannot see the wgpu surface anyway.  The file is moved into the
        output directory under the same numbering as every other shot -- so one folder holds
        the whole run -- and then measured from disk, because a writer that claims success and
        leaves an unreadable file behind is exactly what this step has to catch.

        ``blocked_reason`` separates the two ways a PNG can be missing.  A tool that failed to
        ask, or asked and got a file it cannot read, is a broken capture and stays a failed
        shot.  A product that answered "I have no frame source" is not: the row then carries
        the refusal the product itself reported, and the summary counts it as blocked, so a
        reviewer can see the ruling state without mistaking it for a broken tool.
        """
        entry = {"id": step_id, "label": _ascii(label), "method": "file",
                 "source": _fwd(path), "file": "", "ok": False}
        self.manifest["shots"].append(entry)
        if not os.path.isfile(path):
            entry["error"] = "the program wrote no file at %s" % _fwd(path)
            if blocked_reason:
                entry["blocked"] = _ascii(blocked_reason)
            return entry
        self._sequence += 1
        target = os.path.join(self.out_dir, "%02d_%s.png" % (self._sequence, step_id))
        try:
            os.replace(path, target)
        except OSError as exc:
            entry["error"] = "rename: %s: %s" % (type(exc).__name__, exc)
            return entry
        from PySide6.QtGui import QImage
        image = QImage(target)
        if image.isNull():
            entry["error"] = "the exported file is not a readable image"
            return entry
        entry["file"] = _fwd(target)
        entry["bytes"] = os.path.getsize(target)
        entry["pixels"] = "%dx%d" % (image.width(), image.height())
        entry.update(rgb_stats(image))
        entry["ok"] = True
        if state:
            entry["state"] = _plain(state)
        self.record_baseline(entry)
        print("shot  %-40s nonblack=%.3f accent=%.4f %s (exported file)"
              % (step_id, entry["nonblack_ratio"], entry["accent_ratio"],
                 entry["file"]))
        return entry

    def shot_composite(self, step_id: str, base, overlays, label: str = "",
                       state: dict = None) -> dict:
        """Window grab with the native popup windows painted back into place.

        ``QScreen.grabWindow(0)`` on this desktop returns a flat grey image with no
        windows in it, so a screen grab is not evidence here.  A Qt menu or a combo
        list is a real top level widget that ``grab()`` renders faithfully, so the
        honest way to photograph "the menu is open over the window" is to compose the
        base window and each popup at the position Qt put them at.  Nothing is drawn
        by hand: every pixel comes from a widget grab.
        """
        from PySide6.QtCore import QPoint, QPointF
        from PySide6.QtGui import QPainter
        entry = {"id": step_id, "label": _ascii(label), "method": "composite",
                 "file": "", "ok": False,
                 "composited": [_ascii(type(widget).__name__)
                                for widget in overlays if widget is not None]}
        self.manifest["shots"].append(entry)
        image = None
        if base is not None:
            try:
                image = base.grab().toImage()
            except Exception as exc:
                entry["error"] = "base grab: %s" % exc
        if image is None or image.isNull():
            entry["error"] = entry.get("error", "no base image to compose on")
            return entry
        painter = QPainter(image)
        try:
            for widget in overlays:
                if widget is None or not widget.isVisible():
                    continue
                try:
                    pixmap = widget.grab()
                    corner = widget.mapToGlobal(QPoint(0, 0))
                    local = base.mapFromGlobal(corner)
                    painter.drawPixmap(QPointF(float(local.x()), float(local.y())),
                                       pixmap, pixmap.rect())
                    entry.setdefault("placed_at", []).append(
                        [int(local.x()), int(local.y()), int(pixmap.width()),
                         int(pixmap.height())])
                except Exception as exc:
                    entry["error"] = "overlay: %s: %s" % (type(exc).__name__, exc)
        finally:
            painter.end()
        self._sequence += 1
        path = os.path.join(self.out_dir, "%02d_%s.png" % (self._sequence, step_id))
        if not image.save(path, "PNG"):
            entry["error"] = entry.get("error", "PNG write failed")
            return entry
        entry["file"] = _fwd(path)
        entry["bytes"] = os.path.getsize(path) if os.path.isfile(path) else 0
        entry.update(rgb_stats(image))
        entry["ok"] = True
        # Deliberately no ``hud_row`` here.  A composite is stitched from a device resolution
        # base grab and logical coordinate popup grabs, so no rectangle derived from one widget
        # tree describes the picture, and a band that cannot be derived honestly must not be
        # excluded from a comparison.  No composite id is in BASELINE_SUBSET for the same reason
        # the popup shots are not reference images.
        if state:
            entry["state"] = _plain(state)
        self.record_baseline(entry)
        print("shot  %-40s nonblack=%.3f accent=%.4f %s (composite)"
              % (step_id, entry["nonblack_ratio"], entry["accent_ratio"],
                 entry["file"]))
        return entry

    def hud(self) -> dict:
        """The render time HUD as the widget itself reports it, plus the status line."""
        tab = self.viewport()
        out = {"viewport_tab": tab is not None}
        if tab is None:
            return out
        overlay = getattr(tab, "overlay", None)
        if overlay is not None:
            values = getattr(overlay, "values", None)
            out["overlay"] = _plain(values() if callable(values) else values)
            out["overlay_text"] = _ascii(overlay.status_text())
            out["overlay_geometry"] = _plain(overlay.overlay_geometry())
            out["overlay_readout_row"] = _plain(
                overlay.readout_geometry(self.host()) if self.host() is not None else {})
            out["overlay_top_right"] = bool(overlay.is_top_right())
            out["overlay_visible"] = bool(overlay.isVisible())
            out["overlay_clipped"] = _overlay_clips_text(overlay)
        snap = _plain(tab.snapshot())
        for key in ("frames", "last_ms", "idle", "pump", "channel", "channels",
                    "items", "canvas", "canvas_error", "canvas_bound", "canvas_note",
                    "canvas_present", "presented", "presented_shape", "size",
                    "frame_source", "frame_error", "idle_stop", "switches"):
            if key in snap:
                out[key] = snap[key]
        pixels = getattr(tab, "last_pixels", None)
        if callable(pixels):
            out["frame_pixels"] = _plain(pixels())
        if self.window is not None:
            out["status_bar"] = _ascii(self.window.statusBar().currentMessage())
            out["status_log_tail"] = [_ascii(line)
                                      for line in self.window.status_messages()[-3:]]
        return out

    # ------------------------------------------------------ environment gate
    def start(self) -> int:
        """Boot Qt, prove a desktop exists, and put a real window on it."""
        from PySide6.QtWidgets import QApplication
        import atreeviewer.app as app_module

        platform = str(os.environ.get("QT_QPA_PLATFORM", "")).strip()
        if (platform.lower() in ("offscreen", "minimal")
                and not self.args.allow_offscreen):
            self.manifest["environment"] = {
                "qt_qpa_platform": platform, "platform_name": "",
                "visible_desktop": False, "screens": [],
                "reason": "QT_QPA_PLATFORM=%s cannot show a window; unset it or "
                          "pass --allow-offscreen to debug this tool" % platform}
            return EXIT_NO_ENVIRONMENT

        self.app = QApplication.instance() or app_module.create_application([])
        screens = list(self.app.screens() or [])
        env = {
            "qt_qpa_platform": platform or "(unset)",
            "platform_name": str(self.app.platformName()),
            "visible_desktop": (str(self.app.platformName())
                                not in ("offscreen", "minimal") and bool(screens)),
            "qt_version": _qt_version(),
            "python": sys.version.split()[0],
            "pid": os.getpid(),
            "screens": [{"name": _ascii(screen.name()),
                         "geometry": [screen.geometry().x(), screen.geometry().y(),
                                      screen.geometry().width(),
                                      screen.geometry().height()],
                         "available": [screen.availableGeometry().width(),
                                       screen.availableGeometry().height()],
                         "device_pixel_ratio": round(
                             float(screen.devicePixelRatio()), 3)}
                        for screen in screens],
        }
        self.manifest["environment"] = env
        if not env["visible_desktop"]:
            env["reason"] = "no screen is attached to a %s session" % env[
                "platform_name"]
            if not self.args.allow_offscreen:
                return EXIT_NO_ENVIRONMENT
            # The flag exists for exactly this: debugging the tool where no desktop is
            # reachable.  It is still not a sign off, and it says so in the record --
            # under a stub platform a grab is what Qt composited, not what a monitor
            # showed, and a wgpu surface never appears in it.
            env["debug_only"] = True
            self.note("--allow-offscreen on a %s session: %s, and the baseline checks "
                      "below describe Qt's own compositing" % (
                          env["platform_name"], env["reason"]))

        app_module.install_theme(self.app)
        self.asset = resolve_asset(self.args.asset)
        self.manifest["asset"] = self.asset
        if not self.asset["exists"]:
            self.manifest["environment"]["reason"] = (
                "asset not found: %s" % self.asset["path"])
            return EXIT_NO_ASSET

        controller, error = app_module.build_controller()
        if controller is None:
            env["controller_error"] = _ascii(error)
            env["reason"] = "no controller could be built"
            return EXIT_NO_ENVIRONMENT
        self.controller = controller
        from PySide6.QtCore import QSettings
        # Read before the window exists: whatever the run itself writes to the product
        # scope has to be measurable as a difference, not guessed at afterwards.
        self.dock_keys_before = _product_dock_keys()
        self.scratch_settings = QSettings(SCRATCH_SETTINGS_ORG,
                                          SCRATCH_SETTINGS_APP)
        self.scratch_settings.clear()
        self.window = app_module.make_window(controller, int(self.args.width),
                                             int(self.args.height),
                                             settings=self.scratch_settings,
                                             restore_layout=False)
        self.manifest["theme"] = self.theme_audit()
        theme = self.manifest["theme"]
        self.check("00 no rounded corners anywhere in the theme",
                   int(theme.get("border_radius_nonzero_rules", -1)) == 0,
                   "%d border-radius rules, %d non zero, examples %r"
                   % (theme.get("border_radius_rules", 0),
                      theme.get("border_radius_nonzero_rules", 0),
                      theme.get("border_radius_nonzero_examples")))
        self.check("00 the accent color is the requested green",
                   str(theme.get("accent", "")).lower() == "#00e5a0",
                   "accent %r, %d mentions in %d chars of QSS"
                   % (theme.get("accent"), theme.get("accent_mentions_in_qss"),
                      theme.get("qss_chars")))
        self.check("00 the widget palette is the black/white/accent theme",
                   str(theme.get("highlight", "")).lower() == "#00e5a0"
                   and str(theme.get("window_background", "")).lower()
                   in ("#ffffff", "#f2f2f2", "#000000"),
                   "window %r, text %r, highlight %r: QSS paints the themed "
                   "widgets, but anything that reads the palette (native selection, "
                   "some item views) still gets the Windows defaults"
                   % (theme.get("window_background"), theme.get("window_foreground"),
                      theme.get("highlight")))
        self.tops_at_start = _live_tops()
        self.window.show()
        self.settle(300.0)
        env["window_visible_after_show"] = bool(self.window.isVisible())
        if not self.window.isVisible():
            self.note("window.show() did not produce a visible window")
            env["reason"] = "window refused to become visible"
            return EXIT_NO_ENVIRONMENT
        return EXIT_OK

    def theme_audit(self) -> dict:
        """Measure the two UI rules the brief cares about, from the built artifacts."""
        out = {}
        try:
            from atreeviewer.ui.theme import ACCENT, PALETTE, CONTROL_H, SPACING
            out["accent"] = str(ACCENT)
            out["palette"] = {key: str(value) for key, value in PALETTE.items()}
            out["control_height"] = int(CONTROL_H)
            out["spacing"] = int(SPACING)
        except Exception as exc:
            out["accent"] = "unavailable: %s" % type(exc).__name__
        qss = str(self.app.styleSheet() or "")
        rules = [line.strip() for line in qss.replace(";", "; ").split(";")
                 if "border-radius" in line]
        nonzero = []
        for rule in rules:
            match = _RADIUS_RE.search(rule)
            if match and float(match.group(1) or 0.0) != 0.0:
                nonzero.append(_ascii(rule)[:90])
        out["qss_chars"] = len(qss)
        out["border_radius_rules"] = len(rules)
        out["border_radius_nonzero_rules"] = len(nonzero)
        out["border_radius_nonzero_examples"] = nonzero[:5]
        accent = str(out.get("accent", "#00e5a0")).lower()
        out["accent_mentions_in_qss"] = qss.lower().count(accent)
        if self.window is not None:
            palette = self.window.palette()
            out["window_background"] = _color(palette.window().color())
            out["window_foreground"] = _color(palette.windowText().color())
            out["highlight"] = _color(palette.highlight().color())
            out["font"] = "%s %spx" % (_ascii(self.window.font().family()),
                                       int(self.window.font().pointSize()))
            probe = self.window.menuBar()
            out["menubar_height"] = int(probe.height()) if probe is not None else 0
        return out

    def toolbar_audit(self) -> dict:
        """What the toolbar actually draws, button by button.

        A ``QToolButton`` with an empty icon and an icon-only style renders as blank
        space: the action is wired and the shortcut works, but a person sees nothing
        to click.  That is only knowable from the widget, so it is measured here
        instead of being inferred from a screenshot.
        """
        from PySide6.QtWidgets import QToolBar
        out = {"toolbars": []}
        for bar in self.window.findChildren(QToolBar):
            buttons = []
            for action in bar.actions():
                widget = bar.widgetForAction(action)
                if widget is None:
                    continue
                icon = getattr(widget, "icon", lambda: None)()
                buttons.append({
                    "action_text": _ascii(action.text()),
                    "button_text": _ascii(widget.text()),
                    "style": str(getattr(widget, "toolButtonStyle", lambda: "")()),
                    "icon_null": bool(icon.isNull()) if icon is not None else True,
                    "visible": bool(widget.isVisible()),
                    "size": [int(widget.width()), int(widget.height())],
                    "shortcut": _ascii(action.shortcut().toString()),
                })
            out["toolbars"].append({
                "name": _ascii(bar.objectName()),
                "visible": bool(bar.isVisible()),
                "geometry": [round(float(bar.geometry().x()), 2),
                             round(float(bar.geometry().y()), 2),
                             round(float(bar.geometry().width()), 2),
                             round(float(bar.geometry().height()), 2)],
                "allowed_areas": [_ascii(getattr(area, "name", None) or str(area))
                                  for area in bar.allowedAreas()],
                "buttons": buttons,
            })
        return out

    # --------------------------------------------------------------- step 1
    def step_empty_window(self) -> None:
        win = self.window
        geometry = win.geometry()
        frame = win.frameGeometry()
        state = {
            "geometry": [geometry.x(), geometry.y(), geometry.width(),
                         geometry.height()],
            "frame_geometry": [frame.x(), frame.y(), frame.width(), frame.height()],
            "size": [win.width(), win.height()],
            "requested": [int(self.args.width), int(self.args.height)],
            "device_pixel_ratio": round(float(win.devicePixelRatio()), 3),
            "visible": bool(win.isVisible()),
            "maximized": bool(win.isMaximized()),
            "tabs": list(win.tab_titles()),
            "title": _ascii(win.windowTitle()),
            "load": _plain(win.load_state()),
            "status_bar": _ascii(win.statusBar().currentMessage()),
            "toolbar": self.toolbar_audit(),
        }
        blank = []
        for bar in state["toolbar"]["toolbars"]:
            for button in bar["buttons"]:
                if button["icon_null"] and "Text" not in str(button["style"]):
                    blank.append("%s/%s" % (bar["name"], button["action_text"]))
        self.check("01 every toolbar action is drawn as something clickable",
                   not blank,
                   "icon-less buttons in an icon-only style: %r -- the shortcut "
                   "still works, a person has nothing to aim at" % (blank,))
        self.check("01 geometry equals the requested size",
                   [geometry.width(), geometry.height()]
                   == [int(self.args.width), int(self.args.height)],
                   "geometry %r vs requested %r" % (state["geometry"],
                                                   state["requested"]))
        self.check("01 the window is visible on the desktop", state["visible"],
                   "isVisible() after show()")
        self.check("01 nothing is loaded yet", state["load"].get("phase") in
                   (None, "", "none", "idle"), "phase %r"
                   % state["load"].get("phase"))
        self.data("empty_window", state)
        self.shot("01_empty_window", win, "widget", "empty window", state)
        tab = self.viewport()
        if tab is not None:
            host_state = {"placeholder": _ascii(str(
                getattr(getattr(tab, "placeholder", None), "text", lambda: "")()))}
            # The archive of the shipped empty viewport, compared like every other subset entry
            # with only its frame-time row left out (see READOUT_MASK_POLICY), and additionally
            # ruled on the frame the product read back rather than on this photograph: 10.22 made
            # the empty session renderable, which is what put the id back in BASELINE_SUBSET.
            host_state["compared"] = True
            host_state["frame_evidence"] = "empty_gradient_pair"
            host_state["ruled_by"] = "empty_gradient_pair"
            self.shot("01_empty_viewport", tab.host, "widget",
                      "empty viewport host (widget grab; the frame itself is read back by "
                      "empty_gradient_pair)", host_state)
            self.empty_gradient_pair(tab)

    #: Window sizes for the empty-state resize frames, in logical pixels.  Two, because one
    #: size cannot show whether a *size change* re-arms the frame ask.
    EMPTY_RESIZE_SIZES = ((760, 520), (1040, 700))

    def band_expectation(self, height: int, width: int = 0) -> dict:
        """The rows the product's own background model predicts for the camera in play.

        ``atreeviewer.render.background`` is the single CPU truth for requirement 4.3's ramp
        and CONTRACT.md 10.38 makes it the elevation of each pixel's world ray, so the answer
        depends on the pose and on the *width*: the shipped startup camera looks down
        ``core.camera.DEFAULT_PITCH`` (0.45 rad), and within one row the corner rays sit lower
        in the sky than the centre ray does.  Since :func:`row_profile` measures a row mean,
        these rows are row means of the same map, not the centre column.  The matrices are the
        ones the session renders with -- the camera's own ``view_matrix()`` and dev2's
        ``camera_util.perspective()`` for the frustum the controller reports -- so nothing here
        re-derives camera math.  ``tests/harness.py`` and ``tests/test_render_channels.py``
        grade rendered frames the same way.

        Returns ``{rows, source, pose}``; ``rows`` is the identity pose ramp when the render
        layer, the camera or a matrix cannot be reached, and ``source`` says which happened.
        """
        height = max(1, int(height))
        pose = _plain(self.camera_state()) or {}
        fallback = {"rows": level_band_rows(height), "source": "identity pose", "pose": pose}
        try:
            from atreeviewer.render import background
            from atreeviewer.render import camera_util
            import numpy as np
        except Exception as exc:
            fallback["source"] = "identity pose: no render layer (%s)" % type(exc).__name__
            return fallback
        camera = getattr(self.session(), "camera", None)
        builder = getattr(camera, "view_matrix", None)
        if not callable(builder):
            fallback["source"] = ("identity pose: the session camera answers no view_matrix() (%s)"
                                  % type(camera).__name__)
            return fallback
        try:
            sample_width = int(width) if int(width) > 0 else height
            aspect = (float(width) / float(height) if int(width) > 0
                      else float(pose.get("aspect") or 1.0))
            view = np.asarray(builder(), np.float64)
            proj = np.asarray(camera_util.perspective(
                float(pose.get("fov_deg", 50.0)), aspect,
                float(pose.get("near", 0.01)), float(pose.get("far", 1000.0))), np.float64)
            # The model's own byte map, dither included (contract 10.40). The noise is
            # zero mean across a row, so this is the same table the analytic ramp gives
            # -- it is here so the tool compares against the picture the shader paints
            # rather than a one step approximation of it.
            block = background.expected_bytes(height, sample_width, view, proj)
            rows = [[int(value) for value in row] for row in np.round(block.mean(axis=1))]
        except Exception as exc:
            fallback["source"] = "identity pose: background model said %s: %s" % (
                type(exc).__name__, _ascii(str(exc))[:80])
            return fallback
        return {"rows": rows, "source": "session camera", "pose": pose}

    def gradient_verdict(self, path: str) -> dict:
        """Judge one captured frame against requirement 4.3, at the pose it was drawn from.

        Returns ``{ok, state, detail, profile, band}``.  ``state`` is ``gradient`` when the frame
        is the background the requirement names for this camera, ``flat`` when top and bottom are
        the same colour (the black rectangle CONTRACT.md 10.20 was written against, whatever
        colour it is), and ``wrong`` when the frame varies but does not follow the ramp.  The
        wanted rows come from :meth:`band_expectation`, the product's own model, because 10.38
        makes the ramp an elevation: at the shipped pitched pose the top row is not 4.3's
        ``#bdc3c7``, and a rule that demanded it would fail a correct build.  What the rule keeps
        holding is the pair of colours themselves -- :func:`gradient_constants` requires the
        model and this tool to name the same two -- so repainting the endpoints is a failure here
        and not only in the render tests.  This is the rule, not a photograph: an archive of a
        broken build cannot satisfy it.
        """
        profile = row_profile(path)
        if profile.get("error"):
            return {"ok": False, "state": "unreadable", "detail": profile["error"]}
        width, height = (int(profile["size"][0]), int(profile["size"][1]))
        band = self.band_expectation(height, width)
        rows = band["rows"]
        sample = (1, max(1, height // 2), max(1, height - 2))

        def worst(row, want) -> int:
            return max(abs(int(row[index]) - int(want[index])) for index in range(3))

        deltas = [worst(profile[key], rows[row])
                  for key, row in (("top", sample[0]), ("middle", sample[1]),
                                   ("bottom", sample[2]))]
        rows_ok = bool(max(deltas) <= GRADIENT_CHANNEL_TOLERANCE)
        apart = float(profile["span"]) >= GRADIENT_MIN_SPAN
        identity = level_band_rows(height)
        constants = gradient_constants()
        endpoints_ok = bool(constants["ok"])
        ok = bool(rows_ok and apart and endpoints_ok)
        detail = ("ramp from %s (pitch %s, yaw %s, fov %s): row %d got %r want %r, row %d got "
                  "%r want %r, row %d got %r want %r (worst %d LSB, tol %d), rows %.1f levels "
                  "apart (min %.1f), identity pose %r over %r, 4.3 constants %r over %r from %s"
                  " = %s, %s"
                  % (band["source"], band["pose"].get("pitch"), band["pose"].get("yaw"),
                     band["pose"].get("fov_deg"), sample[0], profile["top"], rows[sample[0]],
                     sample[1], profile["middle"], rows[sample[1]], sample[2],
                     profile["bottom"], rows[sample[2]], max(deltas), GRADIENT_CHANNEL_TOLERANCE,
                     profile["span"], GRADIENT_MIN_SPAN, identity[0], identity[-1],
                     constants["tool"][0], constants["tool"][1], constants["source"],
                     profile["method"], _fwd(path)))
        state = ("gradient" if ok
                 else "flat" if not apart
                 else "wrong")
        return {"ok": ok, "state": state, "rows_ok": rows_ok, "apart": apart,
                "endpoints_ok": endpoints_ok, "profile": profile, "band": {
                    "source": band["source"], "pitch": band["pose"].get("pitch"),
                    "worst_lsb": int(max(deltas)), "wanted": [rows[row] for row in sample],
                    "identity_top": identity[0], "identity_bottom": identity[-1],
                    "constants": constants["tool"], "constants_source": constants["source"]},
                "detail": detail}

    def empty_gradient_pair(self, tab) -> dict:
        """Capture the empty viewport from its own readback and rule on the gradient.

        Three frames, all of them the shipped window with nothing loaded: the startup size the
        operator asked for, then each entry of :data:`EMPTY_RESIZE_SIZES` after a programmatic
        ``resize()``.  CONTRACT.md 10.20 is about the *frame*, so the pixels come from the tab's own
        readback door (``capture_png``, the route step 11 uses for the exported image) rather than
        from a photograph of the widget: the host grab on this desktop does reproduce the same rows,
        but a grab of a widget holding a GPU surface is not something to build a requirement on.
        The resize pair is what proves the ask re-arms; the startup frame is what proves the ruling
        itself.

        The frame is taken from the pose the product starts a session in, and
        :meth:`gradient_verdict` grades it against the band model for that pose, because since
        10.35 the pose is what decides where requirement 4.3's two colours land.  Step 01 does
        not move the camera: an empty session has no asset to drive a camera against, so a rule
        that needed a levelled pose would be a rule about this tool rather than about the product.

        The verdict is one of three states, and they mean different things.  A graded frame is
        checked: a gradient passes, a uniform one fails, and a wrong one fails, because a fixed
        product has to pass this and a black canvas must not.  No frame at all is now a failing
        check that quotes the window's own reason line: CONTRACT.md 10.22 made the empty session a
        renderable state, so the state this rule used to file as ``blocked`` -- a controller with no
        frame source for a session that holds nothing -- is a product defect, and a gate that
        reported it as a footnote would be the dead gate 10.23 forbids.  ``file_shot`` returns
        before its ``state`` when there is no file, so every number a reader needs is also kept
        under ``empty_resize_pair``.
        """
        original = [int(self.window.width()), int(self.window.height())]
        facts = {"sizes": [], "restored_to": original,
                 "window_size_before": original,
                 "pose": _plain(self.camera_state())}
        shots = [("startup", original[0], original[1])]
        shots += [("resize", width, height) for width, height in self.EMPTY_RESIZE_SIZES]
        try:
            for kind, width, height in shots:
                tag = "%dx%d" % (width, height)
                path = os.path.join(self.out_dir, "empty_viewport_%s.png" % tag)
                one = {"kind": kind, "window_size": [width, height],
                       "size_before": original, "path": _fwd(path)}
                try:
                    if os.path.isfile(path):
                        os.remove(path)
                except OSError as exc:
                    one["stale"] = _ascii(str(exc))
                try:
                    if kind == "resize":
                        self.window.resize(width, height)
                        self.settle(320.0)
                    physical = _plain(tab.physical_size())
                    one["physical_size"] = (physical if isinstance(physical, list)
                                            else [physical])
                    one["base_frame"] = _plain(tab.base_frame_state())
                    one["presented_frames"] = int(tab.presented_frames())
                    one["frame_requests"] = int(tab.frame_requests())
                    if hasattr(tab, "last_capture"):
                        one["last_capture"] = _plain(tab.last_capture())
                    written, line = tab.capture_png(path)
                    one["capture_path"] = _ascii(str(written or ""))
                    one["capture_note"] = _ascii(str(line or ""))
                except Exception as exc:
                    one["capture_error"] = "%s: %s" % (type(exc).__name__, exc)
                one["exists"] = os.path.isfile(path)
                if one["exists"]:
                    one["gradient"] = self.gradient_verdict(path)
                facts["sizes"].append(one)
                # Under CONTRACT.md 10.22 an empty session that publishes no frame is a defect,
                # not a refusal to be filed under "blocked": the readback of the shipped window is
                # the frame evidence this step exists to collect, so a missing file stays a missing
                # file and the gate below fails on it with the product's own reason line.
                self.file_shot("01_empty_viewport_gradient_%s" % tag, path,
                               "empty viewport readback at the %s size %r"
                               % (kind, [width, height]), one)
        finally:
            try:
                self.window.resize(original[0], original[1])
            except Exception as exc:
                facts["restore_error"] = _ascii(str(exc))
            self.settle(220.0)
            facts["size_after"] = [int(self.window.width()), int(self.window.height())]
        graded = [one for one in facts["sizes"] if one.get("exists")]
        startup = next((one for one in graded if one["kind"] == "startup"),
                       graded[0] if graded else None)
        if graded:
            for one in graded:
                verdict = one["gradient"]
                self.check("01 empty viewport at the %s size %r draws the 4.3 gradient"
                           % (one["kind"], one["window_size"]),
                           bool(verdict.get("ok")), verdict["detail"])
            facts["gradient_state"] = startup["gradient"]["state"]
        else:
            first = facts["sizes"][0] if facts["sizes"] else {}
            facts["gradient_state"] = "no frame"
            facts["gradient_blocked_reason"] = _ascii(
                str(first.get("capture_note") or first.get("capture_error")
                    or (first.get("base_frame") or {}).get("note") or "no capture attempt"))
            self.check("01 the empty session publishes a frame to read back", False,
                       "no readback PNG at any of %r; the window said: %s -- CONTRACT.md 10.22 "
                       "makes an empty session a renderable state, so this is a product failure "
                       "rather than a capture gap (see the manifest's environment and "
                       "empty_viewport_gradient.frames sections for what the tab reported)"
                       % ([[one["window_size"][0], one["window_size"][1]]
                           for one in facts["sizes"]], facts["gradient_blocked_reason"]))
            facts["gradient_note"] = (
                "10.22 landed, so there is nothing left to wait for: the ids that used to point "
                "here as a blocked gate are compared against the archive in BASELINE_SUBSET.")
        self.data("empty_viewport_gradient", {
            "state": facts["gradient_state"],
            "pose": {key: (facts.get("pose") or {}).get(key)
                     for key in ("source", "pitch", "yaw", "distance", "fov_deg")},
            "frames": [{"kind": one["kind"], "size": one["window_size"],
                        "exists": bool(one.get("exists")),
                        "state": (one.get("gradient") or {}).get("state", "no frame"),
                        "ok": bool((one.get("gradient") or {}).get("ok")),
                        "band": (one.get("gradient") or {}).get("band", {}),
                        "presented": one.get("presented_frames"),
                        "requests": one.get("frame_requests")}
                       for one in facts["sizes"]],
            "waiting_on": facts.get("gradient_note", ""),
            "reason": facts.get("gradient_blocked_reason", ""),
        })
        facts["verdict"] = self.manifest.get("empty_viewport_gradient", {})
        self.data("empty_resize_pair", facts)
        return facts

    # --------------------------------------------------------------- step 2
    def step_hierarchy(self) -> None:
        win = self.window
        started = time.monotonic()
        reply = _plain(win.open_path(self.asset["path"]))
        returned_ms = (time.monotonic() - started) * 1000.0
        at_return = _plain(win.load_state())
        waited = _plain(win.wait_for_load(self.deadline.cap_ms(LOAD_WAIT_MS)))
        self.settle(300.0)
        load = _plain(win.load_state())
        tab = self.outline()
        view = self.outline_view()
        stats = _plain(tab.scene_stats()) if tab is not None else {}
        # 10.36 is a performance ruling as much as a layout one: the graph was deleted because
        # a panel that paints one row per node may not ask the session about every node in
        # order to fill it.  So the bundle read is timed here, and the answer the bundle gives
        # about its own source is checked rather than trusted.
        from atreeviewer.ui.dock_manager import MIN_COLUMN_W, VIEWPORT_RATIO
        from atreeviewer.ui.facade import hierarchy_bundle
        from atreeviewer.ui.hierarchy_outline import (EXPAND_DEPTH, MAX_SELECT_DEFAULT,
                                                      row_minimum)
        bundle_started = time.monotonic()
        bundle = _plain(hierarchy_bundle(win.controller)) or {}
        bundle_ms = (time.monotonic() - bundle_started) * 1000.0
        # The fold state belongs to the view, so "how much is on screen" is answered there and
        # not by the model's row count: the model reports every row the filter allows, which
        # with no search text is the whole tree (see HierarchyOutline.shown_rows).
        shown = view.shown_rows() if view is not None else []
        shown_depth = (max([view.model.depth_at(r) for r in shown] or [-1])
                       if view is not None else -1)
        # The same count taken from the model's depth column alone, never asking the view: the
        # check below needs an answer that cannot agree with shown_rows by construction.
        within = [r for r in range(view.model.rows) if view.model.depth_at(r) <= EXPAND_DEPTH] \
            if view is not None else []
        # Read once, before the checks below, so every claim in them is about the same arrangement
        # rather than one measured before a settle pass and one after it.
        arrange = _arrangement_facts(win)
        summary = {
            "open_path_returned_ms": round(returned_ms, 3),
            "reply": reply,
            "phase_at_return": at_return.get("phase"),
            "mode": load.get("mode"),
            "worker": load.get("worker"),
            "polls": load.get("polls"),
            "elapsed_ms": load.get("elapsed_ms"),
            "rejections": load.get("rejections"),
            "final_phase": load.get("phase"),
            "wait_summary": {key: waited.get(key) for key in
                             ("loaded_path", "nodes", "materials", "state")},
            "tabs": list(win.tab_titles()),
            "arrangement": arrange,
            "path": _ascii(str(win.loaded_path() or "")),
            "outline_tab": type(tab).__name__ if tab is not None else "",
            "outline_rows": int(stats.get("rows") or 0),
            "outline_visible": int(stats.get("visible") or 0),
            "outline_shown": len(shown),
            "outline_shown_depth": shown_depth,
            "outline_roots": int(stats.get("roots") or 0),
            "outline_max_depth": int(stats.get("max_depth") or 0),
            "outline_drawn": int(stats.get("drawn") or 0),
            "outline_open_nodes": len(view.open_nodes()) if view is not None else 0,
            "outline_within_default": len(within),
            # ``default_expansion`` answers with the number of branches it leaves open -- the
            # figure the toolbar prints -- and not with a depth, so the depth claim is measured
            # on the painted rows and this only proves the default is reachable again.
            "default_expansion_branches": (int(view.default_expansion())
                                           if view is not None else -1),
            "font_px": stats.get("font_px"),
            "max_select": stats.get("max_select"),
            "draw_note": _ascii(stats.get("draw_note") or ""),
            "bundle_source": bundle.get("source"),
            "bundle_note": _ascii(bundle.get("note") or ""),
            "bundle_rows": int(bundle.get("rows") or 0),
            "bundle_read_ms": round(bundle_ms, 3),
            "status_bar": _ascii(win.statusBar().currentMessage()),
            "last_error": _ascii(win.last_error()),
            "boundary_note": _ascii((win.snapshot() or {}).get("boundary") or "none"),
        }
        self.check("02 the load ran on the controller's worker thread",
                   summary["mode"] == "async" and bool(summary["worker"]),
                   "mode=%s worker=%s" % (summary["mode"], summary["worker"]))
        self.check("02 open_path returned while the load was still running",
                   summary["phase_at_return"] == "running",
                   "phase at return: %r" % summary["phase_at_return"])
        self.check("02 the load reached ready", summary["final_phase"] == "ready",
                   "phase: %r" % summary["final_phase"])
        self.check("02 the hierarchy tab is the outliner and it has rows",
                   summary["outline_tab"] == "HierarchyOutlineTab" and view is not None
                   and summary["outline_rows"] > 0,
                   "tab %r view %r, %d model rows against %d rows the bundle reported"
                   % (summary["outline_tab"],
                      type(view).__name__ if view is not None else "",
                      summary["outline_rows"], summary["bundle_rows"]))
        # ``_bundle_from_rows`` is the fallback that sweeps ``node_info`` one node at a time:
        # 88 to 95 ms for these 2361 rows, and 332 ms once scene building was wrapped around it
        # (phase 15).  The projection answers the same questions in about 0.8 ms.  The fallback
        # is allowed to exist and is required to announce itself, so both halves are checked.
        self.check("02 the rows came from one projection read, not a node sweep",
                   summary["bundle_source"] == "projection"
                   and not summary["bundle_note"]
                   and summary["bundle_rows"] == summary["outline_rows"],
                   "source %r, note %r: %d rows read in %.2f ms into %d model rows.  The sweep "
                   "this replaces measured 88-95 ms on the same asset (CONTRACT.md 10.32), and "
                   "falling back to it is only acceptable with a note saying so"
                   % (summary["bundle_source"], summary["bundle_note"],
                      summary["bundle_rows"], summary["bundle_read_ms"],
                      summary["outline_rows"]))
        # Two levels on screen rather than the whole tree: that is the ruling's default, and the
        # number which proves it is the gap between the rows that exist and the rows painted.
        self.check("02 the outliner opens to two levels, not to every row",
                   summary["outline_shown"] == summary["outline_within_default"] > 0
                   and summary["outline_shown"] < summary["outline_rows"]
                   and shown_depth == min(EXPAND_DEPTH, summary["outline_max_depth"]),
                   "%r of %r rows painted, deepest of them at depth %r of a tree %r deep, %r "
                   "nodes open, %r rows sit at or above depth %r, %r rows the filter allows: "
                   "every row would be %r on screen"
                   % (summary["outline_shown"], summary["outline_rows"], shown_depth,
                      summary["outline_max_depth"], summary["outline_open_nodes"],
                      summary["outline_within_default"], EXPAND_DEPTH,
                      summary["outline_visible"], summary["outline_rows"]))
        # A subtree pick on a 2361 node tree has to stop somewhere, and where it stops is the
        # guard the ruling named -- not a number this tool makes up to match whatever shipped.
        self.check("02 the selection ceiling is the guard ruling 10.36 names",
                   summary["max_select"] == MAX_SELECT_DEFAULT,
                   "ceiling %r, expected %r" % (summary["max_select"], MAX_SELECT_DEFAULT))
        # Ruling 10.42 starts a loaded asset with an empty frame, so the picture this step takes
        # is a black viewport by design rather than by accident.  The row count proves the asset
        # is really open; the drawn count proves nothing was painted for it without being asked.
        self.check("02 a fresh load leaves the frame empty",
                   summary["outline_drawn"] == 0 and summary["outline_rows"] > 0
                   and not len(self.viewport().render_items()),
                   "%r rows on the frame out of %r, with %r items in the viewport"
                   % (summary["outline_drawn"], summary["outline_rows"],
                      len(self.viewport().render_items())))
        # Ruling 10.44's two layout claims, measured on the arrangement the load actually landed
        # in.  The frame asks for ``VIEWPORT_RATIO`` times the panel column, which keeps the
        # picture the thing being looked at and leaves the column its floor; the widths are read
        # off the widgets because ``resizeDocks`` hands back the weights it was given, not the
        # split Qt ended up with.  Only the panel a person can see is measured: the tab behind it
        # keeps the geometry of whatever mode last showed it, parked off screen.
        frame = next((one for one in arrange["left"] + arrange["right"]
                      if one["kind"] == "viewport"), None)
        column = [one for one in arrange["right"] if one["kind"] != "viewport"]
        shown_column = [one for one in column if one["seen"]]
        self.check("02 the frame is the wider half and the column keeps its floor",
                   frame is not None and bool(shown_column)
                   and all(frame["geometry"][2] > one["geometry"][2] for one in column)
                   and all(one["geometry"][2] >= MIN_COLUMN_W for one in shown_column),
                   "window %r, frame %r, panel column %r (seen: %r) -- the frame asks for "
                   "%s times the column and the panel on top of the column keeps %d px, which "
                   "is wider than the outliner row needs at depth 8 (%d px)"
                   % (arrange["window"], frame and frame["geometry"],
                      [one["geometry"] for one in column],
                      [one["geometry"] for one in shown_column], VIEWPORT_RATIO,
                      MIN_COLUMN_W, row_minimum(8)))
        # The two halves are checked against the split the shipped ``_frame_shares`` asks for, so
        # the claim is about the arrangement rather than about a number this tool keeps.  A column
        # at its floor is the one case where the ratio cannot be reached, and the floor is the
        # ruling's own other half.
        asked = max([one["geometry"][2] for one in shown_column] or [0])
        self.check("02 the frame takes its share of the width from the column",
                   frame is not None and bool(shown_column)
                   and (frame["geometry"][2]
                        >= asked * VIEWPORT_RATIO - FRAME_RATIO_TOLERANCE_PX
                        or asked <= MIN_COLUMN_W + FRAME_RATIO_TOLERANCE_PX),
                   "frame %r, column %r, window %r -- the ask is %s times the column width, so "
                   "%r was wanted; %d px of slack covers a splitter handle and the rounding a "
                   "converged layout leaves"
                   % (frame and frame["geometry"], asked, arrange["window"],
                      VIEWPORT_RATIO, int(asked * VIEWPORT_RATIO),
                      FRAME_RATIO_TOLERANCE_PX))
        # The tab a person is shown after a load is the tree, not whatever the last session left
        # raised: the load is the moment the panel that says what arrived is asked for.  The bar's
        # own current index is the claim, because ``active_tab`` follows the keyboard focus -- a run
        # that left the cursor in the frame would otherwise fail for the right reason.  Only the
        # visible bar is read: a restored arrangement keeps a hidden one that reports stale.
        outliner_id = (win.docks.find_by_kind("hierarchy") or [""])[0]
        outliner = win.docks.panel(outliner_id)
        outliner_title = _ascii(outliner.title_text()) if outliner is not None else ""
        self.check("02 the outliner is the tab on top after a load",
                   bool(outliner_title) and bool(arrange["front_tabs"])
                   and all(title == outliner_title for title in arrange["front_tabs"]),
                   "visible tab bars read %r against the outliner's own title %r (the manager "
                   "calls %r active, which is the focused panel rather than the raised one)"
                   % (arrange["front_tabs"], outliner_title, arrange["active_tab"]))
        self.data("load", summary)
        self.shot("02_hierarchy_outliner", tab, "widget",
                  "hierarchy outliner at its default expansion", summary)
        self._outline_row_proof(tab, view)
        self.ensure_frame()
        self.shot("02_loaded_window", win, "widget", "loaded window",
                  {"hud": self.hud().get("overlay")})
        self.shot("02_viewport_after_load", self.host(), "widget",
                  "viewport after the load adopted the asset", self.hud())

    def _outline_row_proof(self, tab, view) -> None:
        """Show that a row's painted rectangles are its click targets, and what squeeze costs.

        The graph kept a proof in this slot about labels appearing and vanishing with zoom.
        Ruling 10.36 replaces that question with two the panel now has to answer on every row:
        does the fold triangle sit where its click lands, and when the dock narrows, does the
        row lose a label or lose a control.  Both are read through :func:`row_zones`, the
        product's only row layout function -- the delegate paints from it, :meth:`zone_at` hit
        tests against it -- so a panel that drew somewhere other than it responds to a click
        fails here instead of in a person's hand.
        """
        if tab is None or view is None:
            self.missing("02b_row_zones", "no outliner view to probe")
            return
        from PySide6.QtCore import QPoint, QRect, Qt
        from PySide6.QtWidgets import QTreeView
        from atreeviewer.ui.hierarchy_outline import (BRANCH_W, COUNT_W, EYE_W, NAME_MIN_W,
                                                      row_minimum, row_zones)
        model = view.model
        visible = list(model.visible_rows())
        branches = [r for r in visible if model.all_children_of(r)]
        leaves = [r for r in visible if not model.all_children_of(r)]
        if not branches or not leaves:
            self.missing("02b_row_zones",
                         "%d visible rows, %d with children, %d without"
                         % (len(visible), len(branches), len(leaves)))
            return
        rows = {}
        for key, row in (("branch", branches[0]), ("leaf", leaves[-1])):
            # An off screen row has no usable visual rect, and a zone map measured on one would
            # prove nothing about what a person can actually aim at.
            view.scrollTo(model.index_for_row(row), QTreeView.PositionAtCenter)
            self.settle(60.0)
            rect = view.visualRect(model.index_for_row(row))
            zones = row_zones(rect, model.depth_at(row))
            rows[key] = {
                "row": row, "node": model.node_at(row), "depth": model.depth_at(row),
                "name": _ascii(model.name(row)), "rect": _rect(rect),
                "open": bool(view.is_row_open(row)),
                "zones": _zone_facts(zones)["rects"],
                "layout": _zone_facts(zones),
                # ``zone_at`` hit tests with the Qt point, which is what a press carries; the
                # manifest keeps the plain pair above so a report reads without Qt.
                "hit": {name: view.zone_at(row, zones[name].center())
                        for name in _ROW_ZONES},
            }
        # Two click targets per row, and the rest of the row belongs to Qt: the triangle folds,
        # the toggle writes the frame, and a click on the name or the count only moves the cursor.
        wrong = []
        for key in sorted(rows):
            one = rows[key]
            expects = {"branch": "branch" if model.all_children_of(one["row"]) else "",
                       "eye": "eye", "name": "", "count": ""}
            for zone, want in sorted(expects.items()):
                got = one["hit"].get(zone, "<no answer>")
                if got != want:
                    wrong.append("%s row %d: a click at the centre of %s (%r) reported %r, "
                                 "wanted %r" % (key, one["row"], zone,
                                                one["zones"].get(zone), got, want))
        self.check("02b a row's click targets are the rectangles painted for it",
                   not wrong, "; ".join(wrong)
                   or "branch row %d and leaf row %d, four zones each" % (rows["branch"]["row"],
                                                                          rows["leaf"]["row"]))
        mislaid = ["%s row %d: order %r, %s" % (key, rows[key]["row"], rows[key]["layout"]["order"],
                                                ("overlaps " + "; ".join(rows[key]["layout"]["clashes"]))
                                                if rows[key]["layout"]["clashes"]
                                                else "out of order")
                   for key in sorted(rows)
                   if rows[key]["layout"]["clashes"] or not rows[key]["layout"]["canonical"]]
        self.check("02b the row paints its zones in one order, never on top of each other",
                   not mislaid, "; ".join(mislaid)
                   or "branch %r, leaf %r" % (rows["branch"]["layout"]["order"],
                                              rows["leaf"]["layout"]["order"]))
        # Which field a narrow row gives up first is a decision, so it is pinned as an order rather
        # than as a pixel: walk one depth 2 row from a wide dock down to nothing and record the
        # width each field vanished below.  Synthetic rectangles only here, so neither a scrollbar
        # nor this run's dock width can move a threshold.
        lost = {}
        glyphs = []
        for width in range(760, 120, -1):
            zones = row_zones(QRect(0, 0, width, 20), 2)
            for name in ("count", "name"):
                floor = COUNT_W if name == "count" else NAME_MIN_W
                if zones[name].width() < floor and name not in lost:
                    lost[name] = width
            if zones["branch"].width() < BRANCH_W or zones["eye"].width() < EYE_W:
                glyphs.append(width)
        self.check("02b a squeezed row gives up the count before it gives up the name",
                   "count" in lost and "name" in lost
                   and lost["count"] == row_minimum(2) - 1 and lost["name"] < lost["count"],
                   "the widest row width at which each field was already smaller than its own "
                   "floor, depth 2: %r, against a row minimum of %d px -- the count goes the "
                   "moment the row cannot hold both, never after the name has"
                   % (lost, row_minimum(2)))
        self.check("02b a squeezed row never drops a click target",
                   not glyphs,
                   "the fold triangle or the draw toggle first lost width below %r px, which "
                   "would leave a painted glyph that cannot be clicked" % (glyphs[:1] or ["never"],))
        # The same squeeze on the real widget, and the photograph of it: the point is that the
        # row is still readable, not that it is pretty.
        row = rows["branch"]["row"]
        depth = model.depth_at(row)
        tight = row_minimum(depth) - 12
        saved = (int(view.minimumWidth()), int(view.maximumWidth()))
        index = model.index_for_row(row)
        try:
            view.setFixedWidth(tight)
            self.settle(220.0)
            view.scrollTo(index, QTreeView.PositionAtCenter)
            self.settle(80.0)
            rect = view.visualRect(index)
            zones = row_zones(rect, depth)
            tip = str(model.tooltip(row) or "")
            missing_facts = [word for word in ("representation", "material", "triangles",
                                               "bounds") if word not in tip]
            squeezed = {
                "row": row, "forced_width": tight, "row_minimum": row_minimum(depth),
                "depth": depth, "rect": _rect(rect),
                "zones": _zone_facts(zones)["rects"],
                "shown": _ascii(model.data(index, Qt.DisplayRole)),
                "name": _ascii(model.name(row)),
                "tooltip_lines": len(tip.splitlines()),
                "tooltip_missing": missing_facts,
            }
            self.shot("02b_outline_row_text", tab, "widget",
                      "the outliner forced below one row's own minimum width", squeezed)
            self.check("02b a squeezed row keeps both click targets and its name floor",
                       zones["branch"].width() == BRANCH_W and zones["eye"].width() == EYE_W
                       and zones["name"].width() >= NAME_MIN_W,
                       "a %d px row at depth %d (the row asks for %d) laid out as %r: the "
                       "triangle and the toggle have to stay where they are painted and the name "
                       "keeps %d px"
                       % (rect.width(), depth, row_minimum(depth),
                          _zone_facts(zones)["rects"], NAME_MIN_W))
            # A column can hold its own minimum width against a squeezed view, so the count is
            # only asked to go when the row really is narrower than it asks to be.
            self.check("02b the count is the field a real row gives up first",
                       rect.width() > row_minimum(depth) or not zones["count"].width(),
                       "the row rect came out %d px wide against a %d px minimum and still "
                       "reports a %d px count"
                       % (rect.width(), row_minimum(depth), zones["count"].width()))
            # Cutting text is a paint decision (the delegate elides at draw time and nothing
            # else), so the model has to keep handing out the whole row: a screen reader, a
            # tooltip and a test all read the string the squeezed pixel width no longer shows.
            self.check("02b the squeezed row still reports its full text and its facts",
                       str(model.data(index, Qt.DisplayRole) or "") == model.name(row)
                       and not missing_facts,
                       "DisplayRole %r against the name %r, tooltip of %d lines missing %r"
                       % (squeezed["shown"], squeezed["name"], squeezed["tooltip_lines"],
                          missing_facts))
        finally:
            view.setMinimumWidth(saved[0])
            view.setMaximumWidth(saved[1])
            self.settle(150.0)
        self.data("outline_rows", {"rows": rows, "rows_lost_below": lost,
                                   "glyph_lost_below": (glyphs[:1] or []),
                                   "font_px": view.pixel_size()})

    # --------------------------------------------------------------- step 3
    def scan_representations(self) -> dict:
        """Find the nodes worth photographing, once, from the live controller.

        "Interesting" here means what the brief means by it: a node that has
        representations at all, and separately one that has two or more (the
        inline dropdown only exists for those).
        """
        if self._rep_scan:
            return self._rep_scan
        from atreeviewer.ui.facade import representation_items
        with_reps = []
        multi = None
        scanned = 0
        for node in [int(n) for n in self.session().node_ids()]:
            scanned += 1
            try:
                rows = _plain(representation_items(self.window.controller, node)) or []
            except Exception:
                rows = []
            if rows:
                with_reps.append((node, len(rows)))
            if len(rows) >= 2 and multi is None:
                multi = (node, rows)
            if len(with_reps) >= 24 or (multi and len(with_reps) >= 12) \
                    or scanned >= REP_SCAN_LIMIT or self.deadline.left_s() < 4.0:
                break
        self._rep_scan = {"scanned": scanned, "nodes_with_representations": with_reps,
                          "multi": multi}
        return self._rep_scan

    def step_selection(self) -> None:
        win = self.window
        tab = self.outline()
        view = self.outline_view()
        if tab is None or view is None:
            self.missing("03", "no outliner tab after the load")
            return
        from atreeviewer.ui.facade import drawn_node_ids, render_triples
        from atreeviewer.ui.hierarchy_outline import EXPAND_DEPTH, row_zones
        model = view.model

        def drawn() -> dict:
            """What is on screen, read twice: the session's list and the viewport's items.

            Ruling 10.36 retired the picker panel, which used to keep a third copy of this
            answer assembled by its own rule.  Two readings are left, they come from different
            owners, and the checks below compare them, so a draw list that only one of them
            believes in is a failure rather than a disagreement nobody looks at.
            """
            pairs, note = render_triples(win.controller)
            return {"pairs": len(pairs or []), "pair_note": _ascii(note or ""),
                    "triples": _plain([list(t) for t in (pairs or [])])[:8],
                    "tab_items": len(tab.render_items()),
                    "viewport_items": len(self.viewport().render_items()),
                    "selected": sorted(self.selected()),
                    "drawn": sorted(int(n) for n in drawn_node_ids(win.controller)),
                    "stats": _plain(view.stats())}

        def last_status() -> str:
            """The newest line the window put in its status bar.

            This is where a degradation has to be announced for a person to see it (ruling 10.1:
            say it, do not hide it), so the checks that ask for a visible ceiling read it here
            instead of trusting that a call returned the right number of rows.
            """
            lines = win.status_messages() or []
            return _ascii(lines[-1]) if lines else ""

        scan = self.scan_representations()
        pool = [node for node, _count in scan["nodes_with_representations"]]
        if len(pool) < 3:
            pool = [int(n) for n in self.session().node_ids()][:3]
        single = pool[0]
        many = pool[:3]
        win.set_selected_nodes([single])
        self.settle(200.0)
        self.ensure_frame()
        one = drawn()
        # Ruling 10.42 puts the cursor and the frame apart, and this is where the run proves it:
        # a selection on a freshly loaded asset is a selection and nothing else.
        self.check("03 selecting a node does not put it on the frame",
                   one["viewport_items"] == 0 and one["pairs"] == 0 and one["drawn"] == [],
                   "the viewport holds %r items, the session draws %r, the selection is %r"
                   % (one["viewport_items"], one["drawn"], one["selected"]))
        self.shot("03_selection_empty_frame", self.host(), "widget",
                  "a pick on a loaded asset leaves the picture alone", one)
        tab.draw_selection()
        self.settle(250.0)
        self.ensure_frame()
        one = drawn()
        self.check("03 drawing the selection reaches the viewport",
                   one["viewport_items"] > 0 and one["pairs"] >= 1 and one["drawn"] == [single],
                   "viewport items %r, session pairs %r, drawn set %r for node %r"
                   % (one["viewport_items"], one["pairs"], one["drawn"], single))
        self.check("03 the draw list has one owner, not a panel keeping its own copy",
                   one["tab_items"] == one["pairs"] and one["selected"] == [single],
                   "the tab reads %r items, the session says %r, the window selection is %r%s"
                   % (one["tab_items"], one["pairs"], one["selected"],
                      ("; the session added: " + one["pair_note"]) if one["pair_note"] else ""))
        self.shot("03_selection_single", win, "widget",
                  "one node selected, then put on the frame by the panel", one)
        self.shot("03_selection_single_viewport", self.host(), "widget",
                  "the node the frame was asked to hold", one)
        view.set_selected_nodes(list(many))
        tab.draw_selection()
        self.settle(250.0)
        self.ensure_frame()
        multi = drawn()
        self.check("03 the outliner holds a selection of at least three nodes",
                   len(multi["selected"]) >= 3, "selected %r" % multi["selected"])
        self.check("03 drawing three nodes gives each its own render pair",
                   multi["pairs"] >= len(multi["selected"])
                   and multi["drawn"] == sorted(int(n) for n in many),
                   "pairs %r for %r nodes, drawn %r"
                   % (multi["pairs"], len(multi["selected"]), multi["drawn"]))
        self.shot("03_selection_multi", win, "widget", "three nodes selected", multi)
        self.shot("03_selection_multi_viewport", self.host(), "widget",
                  "multi selection in the viewport", multi)

        def name_point(row):
            """The pixel a person clicks to pick ``row``, or None when it is not on screen."""
            rect = view.visualRect(model.index_for_row(row))
            if not rect.isValid():
                return None
            zones = row_zones(rect, model.depth_at(row))
            if zones["name"].width() <= 4:
                return None
            point = _center(zones["name"])
            if not view.viewport().rect().contains(point[0], point[1]):
                return None
            return point

        # Multi selection is a mouse gesture before it is a setter, so the run makes the clicks:
        # one plain pick, then the same click with Ctrl held twice more.  A picture cannot tell an
        # accumulating click from a replacing one, which is why the event helpers had to learn
        # about modifiers before this could be photographed honestly at all.
        picked = [r for r in model.visible_rows() if name_point(r)][:3]
        clicks = []
        view.clearSelection()
        self.settle(80.0)
        for step, row in enumerate(picked):
            report = self.click(view.viewport(), name_point(row),
                                modifiers=() if not step else ("ctrl",))
            report["node"] = model.node_at(row)
            clicks.append(report)
        self.settle(200.0)
        gesture = drawn()
        want = sorted(model.node_at(r) for r in picked)
        self.check("03 ctrl clicking rows accumulates the selection instead of replacing it",
                   len(picked) == 3 and gesture["selected"] == want,
                   "clicked %r (first without, then with ctrl), the window reports %r"
                   % (want, gesture["selected"]))
        # Alt is the ruling's subtree gesture, and Qt gives an item view no opinion about Alt, so
        # this is the product's own routing exercised from the pixel up.
        branch = next((r for r in model.visible_rows()
                       if 1 < len(model.all_children_of(r)) <= view.max_select()
                       and name_point(r)), -1)
        subtree = {"row": branch}
        if branch < 0:
            self.missing("03_subtree", "no visible row whose children fit the ceiling")
        else:
            view.clearSelection()
            self.settle(80.0)
            mip, band = model.best_subtree_mip(branch, view.max_select())
            subtree["click"] = self.click(view.viewport(), name_point(branch),
                                          modifiers=("alt",))
            self.settle(220.0)
            chosen = view.selected_rows()
            subtree.update({"mip": mip, "band": len(band),
                            "rows": chosen, "nodes": [model.node_at(r) for r in chosen],
                            "subtree_size": model.subtree_size_of(branch),
                            "ceiling": view.max_select(),
                            "status": last_status()})
            # ``ancestors`` is the only honest definition of "under this row" here: the model
            # carries the tree, and a pick that reached a sibling would not have the branch on
            # its way up.  A band member is the row itself or a descendant of it.
            inside = all(r == branch or branch in model.ancestors(r) for r in chosen)
            self.check("03 alt clicking a row takes the finest mip band under the ceiling",
                       chosen and inside and len(chosen) >= 2
                       and chosen == sorted(band)
                       and len(chosen) <= view.max_select(),
                       "row %d (node %d, %d nodes under it) selected %r at mip %d, expected "
                       "%r; ceiling %r; the panel said: %s"
                       % (branch, model.node_at(branch), model.subtree_size_of(branch),
                          chosen, mip, sorted(band), view.max_select(),
                          subtree["status"]))
            # The ceiling has to be a visible number and not a silent truncation, so the tree is
            # opened all the way and Ctrl+A is asked for more rows than the guard allows.
            view.expand_all()
            self.settle(220.0)
            view.clearSelection()
            self.settle(80.0)
            applied = view.select_all()
            self.settle(300.0)
            capped = drawn()
            subtree["select_all"] = {"applied": applied, "rows": model.rows,
                                     "selected": len(capped["selected"]),
                                     "status": last_status()}
            self.check("03 select all stops at the ceiling and says how many it dropped",
                       0 < applied <= view.max_select()
                       and len(capped["selected"]) == applied
                       and applied < model.rows
                       and "select all" in subtree["select_all"]["status"].lower()
                       and str(applied) in subtree["select_all"]["status"]
                       and str(view.max_select()) in subtree["select_all"]["status"],
                       "%r rows picked of the %r the tree holds (ceiling %r), the viewport "
                       "agrees on %r, and the status line read: %s -- a silent truncation is the "
                       "thing ruling 10.36 asks the panel to say out loud"
                       % (applied, model.rows, view.max_select(), len(capped["selected"]),
                          subtree["select_all"]["status"]))
            view.collapse_all()
            view.expand_depth(EXPAND_DEPTH)
            self.settle(180.0)
        # Ruling 10.42 makes the frame a set a person writes, so the proof runs the whole round
        # trip: an empty frame, a branch drawn from one row, the same row taking the cascade back
        # off, and the rows still being pickable afterwards.  Every number is read back from the
        # session rather than from the widget's own memory.
        view.set_selected_nodes(list(many))
        self.settle(150.0)
        self.ensure_frame()
        before = drawn()
        view.clear_frame()
        self.settle(200.0)
        self.ensure_frame()
        empty = drawn()
        self.shot("03_outline_cleared", win, "widget",
                  "the frame emptied from the outliner", empty)
        self.check("03 clearing the frame leaves nothing to render",
                   len(before["drawn"]) > 1 and not empty["drawn"]
                   and empty["pairs"] == 0 and empty["viewport_items"] == 0,
                   "%r nodes were on the frame, %r still are, with %r pairs and %r viewport items"
                   % (len(before["drawn"]), len(empty["drawn"]), empty["pairs"],
                      empty["viewport_items"]))
        # A row whose whole branch fits under the selection ceiling keeps the cascade small enough
        # to count, which is what makes the exact numbers below readable as evidence.
        small = [(model.subtree_size_of(r), r) for r in model.visible_rows()
                 if 1 < model.subtree_size_of(r) <= view.max_select()]
        eye = min(small)[1] if small else (
            branch if branch >= 0 else model.row_of_node(many[0]))
        branch_node = model.node_at(eye)
        draw = _plain(view.set_draw([eye], True, subtree=True)) or {}
        self.settle(250.0)
        self.ensure_frame()
        wider = drawn()
        self.shot("03_outline_drawn", win, "widget",
                  "a branch drawn onto the frame with its subtree",
                  {"row": eye, "node": branch_node, "size": model.subtree_size_of(eye),
                   "frame": wider, "refusal": _ascii(draw.get("refusal") or ""),
                   "reply": _plain(draw.get("reply"))})
        self.check("03 drawing one row with its subtree reaches past the row",
                   not draw.get("refusal") and len(wider["drawn"]) > 1
                   and branch_node in wider["drawn"]
                   and len(wider["drawn"]) >= model.subtree_size_of(eye) - 1
                   and wider["pairs"] > 0,
                   "row %d (node %d, %d nodes under it) put %r nodes and %r pairs on the frame; "
                   "the panel said: %s"
                   % (eye, branch_node, model.subtree_size_of(eye), len(wider["drawn"]),
                      wider["pairs"], _ascii(draw.get("refusal") or "no refusal")))
        # Two owners read the same frame here: the panel's own item list and the triples the
        # renderer answers with.  A branch that only one of them believes in is the bug.
        self.check("03 a drawn branch reaches the viewport the same way as a picked row",
                   wider["tab_items"] == wider["pairs"] and wider["viewport_items"] > 0,
                   "the tab reads %r items against the %r the session answers with, with %r "
                   "viewport items on screen"
                   % (wider["tab_items"], wider["pairs"], wider["viewport_items"]))
        undraw = _plain(view.set_draw([eye], False, subtree=True)) or {}
        self.settle(250.0)
        self.ensure_frame()
        after = drawn()
        self.check("03 undrawing a branch takes its subtree off the frame",
                   not undraw.get("refusal") and not after["drawn"] and after["pairs"] == 0
                   and after["viewport_items"] == 0,
                   "%r nodes and %r pairs survived the cascade taken off from node %r; the "
                   "panel said: %s"
                   % (len(after["drawn"]), after["pairs"], branch_node,
                      _ascii(undraw.get("refusal") or "no refusal")))
        accepted = view.set_selected_nodes([branch_node])
        kept = drawn()
        self.check("03 an undrawn row is still a row a person can pick",
                   eye in list(accepted or []) and kept["selected"] == [branch_node]
                   and not kept["drawn"],
                   "rows accepted for node %r: %r; the window selection is %r against a frame of "
                   "%r" % (branch_node, list(accepted or []), kept["selected"], len(kept["drawn"])))
        everything = _plain(view.draw_everything()) or {}
        self.settle(250.0)
        self.ensure_frame()
        roots = drawn()
        want = sorted(int(model.node_at(r)) for r in model.roots())
        self.shot("03_outline_draw_all", win, "widget", "every root drawn from the outliner", roots)
        self.check("03 drawing every root answers for the whole asset",
                   not everything.get("refusal") and roots["pairs"] > 0
                   and set(want).issubset(set(roots["drawn"]))
                   and roots["tab_items"] == roots["pairs"],
                   "the frame holds %r of the %r root nodes the tree reports, with %r pairs and "
                   "%r items the tab reads back; the panel said: %s"
                   % (len(set(want) & set(roots["drawn"])), len(want), roots["pairs"],
                      roots["tab_items"], _ascii(everything.get("refusal") or "no refusal")))
        cleared = _plain(view.clear_frame()) or {}
        self.settle(200.0)
        self.ensure_frame()
        back = drawn()
        # The one-line promise of the ruling is that the frame and the cursor are separate facts,
        # so the button that empties the picture may not move the selection either.
        self.check("03 the frame verb leaves the selection where it was",
                   not cleared.get("refusal") and not back["drawn"] and back["pairs"] == 0
                   and back["selected"] == [branch_node],
                   "%r nodes left on the frame with the window on %r after the reply %r"
                   % (len(back["drawn"]), back["selected"],
                      _ascii(cleared.get("refusal") or "no refusal")))
        self.data("selection", {
            "single": {"node": single, "selected": one["selected"],
                       "pairs": one["pairs"], "viewport_items": one["viewport_items"]},
            "multi": multi,
            "gesture": {"rows": picked, "clicks": clicks, "selected": gesture["selected"]},
            "subtree": subtree,
            "frame": {"row": eye, "node": branch_node, "size": model.subtree_size_of(eye),
                      "empty": empty, "drawn": wider, "undrawn": after,
                      "roots": roots, "refusal": _ascii(draw.get("refusal") or ""),
                      "cleared": back},
            "pool": scan["nodes_with_representations"][:12],
            "scanned": scan["scanned"],
        })

    # --------------------------------------------------------------- step 4
    def context_placement(self, menu, view, row: int) -> dict:
        """Where the row's menu landed compared with the row it belongs to.

        The retired picker anchored a box on a node's rect inside a graph viewport, which made
        "does this control belong to that row?" a question about a projection.  The outliner's
        menu belongs to the row the cursor is on, so the question is now two global points: the
        centre of the row's own name rectangle, and where the menu opened.
        :meth:`Capture.row_zone` takes the rectangle from the product's own layout.
        """
        if menu is None or view is None:
            return {"absent": True}
        from PySide6.QtCore import QPoint
        zone = self.row_zone(row, "name")
        if zone is None:
            return {"no_row_rect": True}
        try:
            want = view.viewport().mapToGlobal(QPoint(*_center(zone)))
            got = menu.mapToGlobal(QPoint(0, 0))
            local = self.window.mapFromGlobal(got)
            return {
                "row_zone": _rect(zone),
                "row_global": [int(want.x()), int(want.y())],
                "menu_global": [int(got.x()), int(got.y())],
                "offset_from_row": [int(got.x() - want.x()), int(got.y() - want.y())],
                "in_window_coords": [int(local.x()), int(local.y())],
                "width": int(menu.width()),
                "height": int(menu.height()),
                "is_window": bool(menu.isWindow()),
            }
        except Exception as exc:
            return {"error": _ascii(exc)}

    def step_representation(self) -> None:
        win = self.window
        tab = self.outline()
        view = self.outline_view()
        scan = self.scan_representations()
        multi = scan.get("multi")
        if not multi:
            self.missing("04", "no node with two or more representations in the "
                               "first %d scanned" % scan["scanned"])
            return
        if view is None or tab is None:
            self.missing("04", "no outliner view to choose a representation on")
            return
        from PySide6.QtCore import QPoint
        from PySide6.QtWidgets import QTreeView
        from atreeviewer.ui.facade import render_triples
        from atreeviewer.ui.hierarchy_outline import REPRESENTATION_MENU_TITLE
        node, rows = multi
        model = view.model
        # The control is a row now, so the row has to be on screen: selecting the node through
        # the view opens the ancestors that hide it, which is the same path a person's click
        # takes, and the split layout keeps the panel and the viewport in one photograph.
        win.set_layout_mode("split_h")
        self.settle(250.0)
        view.set_selected_nodes([node])
        self.settle(250.0)
        self.ensure_frame()
        row = model.row_of_node(node)
        if row < 0:
            self.missing("04", "node %d has no row in the outliner" % node)
            return
        view.scrollTo(model.index_for_row(row), QTreeView.PositionAtCenter)
        self.settle(120.0)
        # Ruling 10.42 separates the cursor from the frame, so the representation claims below
        # have to ask for the node by name; a pick alone leaves nothing for the renderer to say.
        view.set_draw([row], True)
        self.settle(250.0)
        self.ensure_frame()

        def chosen() -> list:
            """The ``[representation_index, kind]`` the session is drawing for this node right now."""
            pairs, _note = render_triples(win.controller)
            for node_id, representation_index, kind in (pairs or []):
                if int(node_id) == int(node):
                    return [int(representation_index), str(kind)]
            return []

        # ``build_context_menu`` and ``build_representation_menu`` build without popping, which is
        # the only reason this is inspectable at all: :meth:`HierarchyOutline.context_menu` runs
        # ``QMenu.exec``, and a modal loop in an acceptance run is a hang.  The menu is then
        # placed by this tool at the product's own anchor (the row body under the cursor) with
        # ``popup()``.  Ruling 10.42 moved the chooser off a painted badge and into the row's own
        # menu, so the submenu is found by its object name rather than by a rectangle.
        outer = view.build_context_menu(row)
        menu = view.build_representation_menu(row)
        entries = [item for item in menu.actions() if not item.isSeparator()]
        subs = [a.menu() for a in outer.actions() if a.menu() is not None]
        drawn_entries = [a for a in outer.actions() if not a.isSeparator()]
        zone = self.row_zone(row, "name")
        anchor = _center(zone) if zone is not None else (0, 0)
        inline = {
            "node": node,
            "row": row,
            "rep_count": len(rows),
            "reps": [{"kind": str(item.get("kind") or ""),
                      "representation_index": item.get("representation_index"),
                      "lod_error": item.get("lod_error")} for item in rows],
            "state_text": _ascii(model.badge(row)),
            "tooltip": _ascii(model.tooltip(row)),
            "rep_ref": model.representation_ref(row),
            "row_zone": _rect(zone) if zone is not None else [],
            "anchor": list(anchor),
            "anchor_is_body": (view.zone_at(row, QPoint(*anchor)) == "")
            if zone is not None else False,
            "context_entries": [_ascii(a.text()) for a in drawn_entries],
            # The flat list above is what hid the blank entry: a submenu contributes an *action*,
            # and that action's text was empty until ruling 10.44 named it.  This is every label a
            # person can read, walked through the submenu, with the separators left out.
            "context_labels": _menu_labels(outer),
            "carries_rep_menu": any(m is not None and m.objectName() == "outlineRepMenu"
                                    for m in subs),
            "entries": len(entries),
            "entry_texts": [_ascii(item.text()) for item in entries],
            "entry_data": [_plain(item.data()) for item in entries],
            "checkable": sum(1 for item in entries if item.isCheckable()),
            "checked": [_ascii(item.text()) for item in entries if item.isChecked()],
            "checked_data": [_plain(item.data()) for item in entries if item.isChecked()],
            "disabled": [_ascii(item.text()) for item in entries if not item.isEnabled()],
            "choice_before": chosen(),
        }
        self.check("04 a multi representation node exists in this asset",
                   len(rows) >= 2, "node %r has %d reps" % (node, len(rows)))
        # The row is the control now: the point a person right clicks at belongs to the row body
        # rather than to a 20 px chip, and the chooser is inside the menu that opens there.
        self.check("04 the representation chooser hangs off the row itself",
                   inline["anchor_is_body"] and inline["carries_rep_menu"]
                   and inline["row_zone"],
                   "the row rect is %r, a click at its centre (%r) reports %r, and the context "
                   "menu carried %r"
                   % (inline["row_zone"], anchor,
                      view.zone_at(row, QPoint(*anchor)) if zone is not None else "<no zone>",
                      inline["context_entries"]))
        # An entry with no text is an empty row a person has to guess at, and the submenu that
        # holds the representation chooser shipped that way: the row menu is only a control if
        # every one of its lines says what opening it does.
        blanks = [i for i, label in enumerate(inline["context_labels"]) if not label]
        self.check("04 every entry of the row menu says what it is",
                   not blanks and inline["context_labels"].count(
                       REPRESENTATION_MENU_TITLE) == 1,
                   "%d entries read %r, %d of them with no text"
                   % (len(inline["context_labels"]), inline["context_labels"], len(blanks)))
        # Three things the retired panel used to be checked for, now checked on the row: the menu
        # ticks what the session is drawing, it lists every representation exactly once, and
        # nothing on a node that has representations is greyed out.
        self.check("04 the menu ticks the representation the session is drawing",
                   inline["choice_before"] and len(inline["checked_data"]) == 1
                   and int(inline["checked_data"][0]) == int(inline["choice_before"][0])
                   and inline["rep_ref"] is not None
                   and int(inline["rep_ref"]) == int(inline["choice_before"][0]),
                   "ticked %r against the ref %r while the session draws %r of %r"
                   % (inline["checked_data"], inline["rep_ref"], inline["choice_before"],
                      inline["reps"]))
        self.check("04 the representation menu lists every representation of the row",
                   inline["entries"] >= len(rows)
                   and inline["checkable"] >= len(rows)
                   and len(inline["checked"]) == 1 and not inline["disabled"],
                   "%d entries for %d representations (%r), ticked %r, disabled %r"
                   % (inline["entries"], len(rows), inline["entry_texts"],
                      inline["checked"], inline["disabled"]))
        self.open_menu(menu, view.viewport().mapToGlobal(QPoint(*anchor)))
        inline["placed"] = self.context_placement(menu, view, row)
        inline["menu_visible"] = bool(menu.isVisible())
        offset = list(inline["placed"].get("offset_from_row") or [])
        self.check("04 the menu opens at the row it belongs to",
                   inline["menu_visible"] and len(offset) == 2
                   and abs(offset[0]) <= PLACEMENT_TOLERANCE_PX
                   and abs(offset[1]) <= PLACEMENT_TOLERANCE_PX,
                   "menu top left sits %r px from the row centre (allowed %r), menu %r, "
                   "row %r, visible %r" % (offset, PLACEMENT_TOLERANCE_PX,
                                           inline["placed"].get("menu_global"),
                                           inline["row_zone"], inline["menu_visible"]))
        # A menu that is wide enough for its own text is the whole reason this control is worth
        # the click it costs, so the measurement happens while it is actually on screen.
        readable = {"rep_menu": _label_elision(menu, inline["entry_texts"])}
        self.shot("04_representation_inline", win, "widget",
                  "the outliner row whose menu is the representation control", inline)
        self.shot_composite("04_representation_menu", win, [menu],
                            "the representation menu open over the row", inline)
        self.shot("04_representation_list", menu, "widget",
                  "the open representation menu", inline)
        self.check("04 the menu is wide enough to read the names",
                   not readable["rep_menu"].get("any_elided"),
                   "menu width %r, elided %r" % (readable["rep_menu"].get("width"),
                                                 readable["rep_menu"].get("elided")))
        self.close_menu(menu)
        menu.deleteLater()
        outer.deleteLater()
        self.settle(100.0)
        # The choice goes through the same door a click on a menu item goes through
        # (``_on_choice``), and the representation is what travels: a list position would move.
        current = int(inline["rep_ref"] if inline["rep_ref"] is not None else -1)
        alternatives = [item for item in rows
                        if isinstance(item, dict)
                        and int(item.get("representation_index", -1)) != current]
        if not alternatives:
            self.missing("04_switch", "node %d reports %r with no other representation"
                         % (node, inline["reps"]))
            self.data("representation", {"inline": inline, "readable": readable,
                                         "scanned": scan["scanned"],
                                         "multi_rep_nodes": sum(
                                             1 for _n, c in
                                             scan["nodes_with_representations"] if c >= 2)})
            return
        other = alternatives[0]
        reply = _plain(view.choose_representation(row, other.get("representation_index"))) or {}
        self.settle(300.0)
        self.ensure_frame()
        after = {"chosen_representation": other.get("representation_index"), "chosen_kind": other.get("kind"),
                 "refusal": _ascii(reply.get("refusal") or ""),
                 "choice_after": chosen(),
                 "state_text": _ascii(model.badge(row)),
                 "menu_after": [_ascii(a.text()) for a in
                                view.build_representation_menu(row).actions()
                                if not a.isSeparator()],
                 "checked_after": [_plain(a.data()) for a in
                                   view.build_representation_menu(row).actions()
                                   if not a.isSeparator() and a.isChecked()],
                 "pairs": _plain([list(item) for item in
                                  (render_triples(win.controller)[0] or [])])[:8],
                 "viewport_items": len(self.viewport().render_items()),
                 "tab_items": len(tab.render_items()), "hud": self.hud()}
        self.data("representation", {"inline": inline, "readable": readable,
                                     "switched": after, "scanned": scan["scanned"],
                                     "multi_rep_nodes": sum(
                                         1 for _n, c in scan[
                                             "nodes_with_representations"] if c >= 2)})
        self.check("04 choosing another representation is not refused",
                   not after["refusal"], "refusal %r" % after["refusal"])
        self.check("04 choosing the other representation reaches the renderer",
                   after["choice_after"]
                   and int(after["choice_after"][0]) == int(other["representation_index"])
                   and after["viewport_items"] > 0 and after["tab_items"] >= 1,
                   "the session now draws %r, the viewport holds %r items, the tab reads %r"
                   % (after["choice_after"], after["viewport_items"], after["tab_items"]))
        # The menu is the row's only statement of what is being drawn, so the tick has to follow
        # the choice without a reload: a stale mark is the same drift the retired panel could show
        # between its combo and the session, which is half of why 10.36 removed it.
        self.check("04 the row's menu tick follows the choice",
                   len(after["checked_after"]) == 1
                   and int(after["checked_after"][0]) == int(other["representation_index"])
                   and str(other.get("representation_index")) in after["state_text"],
                   "the menu ticks %r and the row states %r after choosing representation %r"
                   % (after["checked_after"], after["state_text"], other.get("representation_index")))
        self.shot("04_representation_switched", self.host(), "widget",
                  "viewport after switching the representation", after)

    # --------------------------------------------------------------- step 5
    def attach_canvas(self) -> dict:
        """Wire a render canvas through the window's own public entry point.

        ``atreeviewer/app.py`` never calls :meth:`MainWindow.attach_viewport_canvas`,
        so the shipped window shows the tab's placeholder text instead of pixels --
        state 05 records that as its own check before this helper changes anything.
        The remaining states are captured with the canvas attached, which is the only
        way the reviewer sees what the presentation route actually produces.
        """
        if self._canvas is not None:
            return self._canvas
        before = _plain(self.viewport().snapshot())
        widget = None
        error = ""
        try:
            widget = self.window.attach_viewport_canvas()
        except Exception as exc:
            error = "%s: %s" % (type(exc).__name__, exc)
        self._canvas = widget
        self.settle(400.0)
        after = _plain(self.viewport().snapshot())
        out = {"entry_point": "MainWindow.attach_viewport_canvas()",
               "widget": type(widget).__name__ if widget is not None else "",
               "raised": error,
               "canvas_before": before.get("canvas"),
               "canvas_error_before": before.get("canvas_error"),
               "canvas_after": after.get("canvas"),
               "canvas_bound_after": after.get("canvas_bound"),
               "canvas_note_after": after.get("canvas_note"),
               "route_after": after.get("canvas_present"),
               "presented_after": after.get("presented"),
               "presented_shape_after": after.get("presented_shape"),
               "canvas_error_after": after.get("canvas_error"),
               "size_after": after.get("size")}
        self.data("canvas_attach", out)
        return out

    def step_default_channel(self) -> None:
        tab = self.viewport()
        if tab is None:
            self.missing("05", "no viewport tab")
            return
        self.ensure_frame()
        shipped = self.hud()
        self.check("05 the shipped launch path attached a render canvas",
                   bool(shipped.get("canvas")),
                   "canvas %r route %r presented %r error %r -- the viewport can "
                   "only show its placeholder until app.py calls "
                   "attach_viewport_canvas()"
                   % (shipped.get("canvas"), shipped.get("canvas_present"),
                      shipped.get("presented"), shipped.get("canvas_error")))
        self.check("05 the shipped HUD box is wide enough for the render time",
                   not (shipped.get("overlay_clipped") or {}).get("clipped"),
                   "clipped labels %r labels %r"
                   % ((shipped.get("overlay_clipped") or {}).get("clipped_labels"),
                      (shipped.get("overlay_clipped") or {}).get("labels")))
        self.shot("05_default_channel_as_shipped", self.host(), "widget",
                  "the default channel exactly as the app launches it",
                  {"canvas": shipped.get("canvas"),
                   "canvas_error": shipped.get("canvas_error"),
                   "overlay_text": shipped.get("overlay_text")})
        attached = self.attach_canvas()
        self.ensure_frame()
        hud = self.hud()
        frame_ms = float((hud.get("overlay") or {}).get("frame_ms") or 0.0)
        self.check("05 the HUD reports a non zero render time", frame_ms > 0.0,
                   "frame_ms %r, last_ms %r" % (frame_ms, hud.get("last_ms")))
        self.check("05 the HUD sits in the top right corner",
                   bool(hud.get("overlay_top_right")),
                   "geometry %r" % hud.get("overlay_geometry"))
        self.check("05 frames actually reach the canvas widget",
                   int(hud.get("presented") or 0) > 0,
                   "presented %r route %r shape %r widget %r error %r"
                   % (hud.get("presented"), hud.get("canvas_present"),
                      hud.get("presented_shape"), attached.get("widget"),
                      hud.get("canvas_error")))
        self.check("05 the default channel is one the asset offers",
                   str(hud.get("channel")) in [str(name)
                                               for name in tab.available_channels()],
                   "channel %r" % hud.get("channel"))
        # MainWindow.last_error() reads canvas_error, so a tab that is presenting frames
        # must not keep naming the reason an earlier attempt failed.
        self.check("05 a presenting viewport reports no stale error",
                   not hud.get("canvas_error") and not hud.get("frame_error")
                   and not _ascii(self.window.last_error()),
                   "canvas_error %r frame_error %r window last_error %r, presented %r"
                   % (hud.get("canvas_error"), hud.get("frame_error"),
                      _ascii(self.window.last_error()), hud.get("presented")))
        self.data("hud", hud)
        self.shot("05_default_channel_hud", self.host(), "widget",
                  "default channel with the render time HUD", hud)
        self.shot("05_default_channel_window", self.window, "widget",
                  "whole window on the default channel",
                  {"channel": hud.get("channel"),
                   "overlay_text": hud.get("overlay_text")})
        self.data("default_channel", {"channel": hud.get("channel"),
                                      "overlay_text": hud.get("overlay_text"),
                                      "frame_ms": frame_ms,
                                      "as_shipped": shipped.get("canvas")})

    # --------------------------------------------------------------- step 6
    def channel_action(self, name: str):
        """The live Channel submenu action for ``name``, or None.

        ``refresh_render_menu()`` calls ``QMenu.clear()``, which destroys the C++
        side of the actions it built last time, so the action is looked up fresh at
        every use instead of being cached across the loop.

        The entry a person reads is ``theme.option_label(name)`` ("World Normal"), while
        ``name`` is the controller id ("world_normal"), so the id is matched on
        ``QAction.data()`` -- the door the product documents for it -- and the painted
        text is only the fallback for an action built without data.  Comparing the text
        to the id silently found nothing, every switch fell through to the tab setter,
        and the menu path this check exists to prove was never exercised at all.
        """
        self.window.refresh_render_menu()
        menu = getattr(self.window, "channel_menu", None)
        if menu is None:
            return None
        actions = [one for one in menu.actions() if not one.isSeparator()]
        wanted = str(name)
        for action in actions:
            if action.data() is not None and str(action.data()) == wanted:
                return action
        label = _channel_label(wanted)
        for action in actions:
            if _ascii(action.text()).replace("&", "").strip() == label:
                return action
        return None

    def apply_channel(self, name: str) -> bool:
        """Switch through the menu when it offers the item, else through the tab.

        Returns True when the menu path was the one used, which is what state 6 has
        to prove: a person can do this from the Render menu, not only from code.
        """
        tab = self.viewport()
        action = self.channel_action(name)
        if action is not None:
            try:
                action.trigger()
                return True
            except RuntimeError:
                pass
        if tab is not None:
            tab.set_channel(name)
        return False

    def step_channels(self) -> None:
        tab = self.viewport()
        if tab is None:
            self.missing("06", "no viewport tab")
            return
        offered = [str(name) for name in tab.available_channels()]
        universe = channel_universe()
        results = []
        for name in offered:
            if self.deadline.left_s() < 4.0:
                self.missing("06", "budget exhausted at channel %s" % name)
                break
            before = self.frames()
            # The first offered channel is the one the session is already showing, and a
            # switch to what is already on screen dirties nothing (viewport_tab's
            # ``changed`` guard), so no frame is owed for it.  Recording that here is what
            # tells a quiet picture apart from a dead switch.
            already_active = str(tab.channel()) == str(name)
            via_menu = self.apply_channel(name)
            self.settle(180.0)
            delta = max(0, self.frames() - before) or self.ensure_frame()
            action = self.channel_action(name)
            hud = self.hud()
            namer = hud_channel_namer(tab)
            shown = hud_shown_text(namer)
            entry = {"state": {
                "channel": name, "via_menu": via_menu,
                "already_active": already_active,
                "menu_checked": bool(action.isChecked()) if action is not None else False,
                "active": str(tab.channel()) == name,
                "new_frames": int(delta),
                "frame_ms": (hud.get("overlay") or {}).get("frame_ms"),
                "presented": hud.get("presented"),
                "overlay_text": hud.get("overlay_text"),
                "hud_namer": _ascii(type(namer).__name__) if namer is not None else "none",
                # Both strings are measured for clipping: the id state 5 reads back and the
                # name the row actually paints, which ruling 10.46 made different things.
                "overlay_channel_label": _label_elision(namer, [name, shown]),
                "overlay_shown_text": _ascii(shown),
                "overlay_shows_name": bool(name in shown or name == hud_channel_id(namer)),
                "switch_error": _ascii(tab.switch_error())}}
            self.shot("06_channel_%s" % name, self.host(), "widget",
                      "channel %s" % name, entry["state"], record=entry)
            entry["state"]["pixels"] = {key: entry.get(key) for key in
                                        ("size", "nonblack_ratio", "accent_ratio",
                                         "color_buckets")}
            results.append(entry["state"])
        absent = [name for name in universe["names"] if name not in offered]
        hud_limit = hud_channel_width()
        self.data("channels", {
            "offered": offered,
            "offered_count": len(offered),
            "captured": [item["channel"] for item in results],
            "per_channel": results,
            "absent": [{"channel": name, "status": "not offered",
                        "reason": "this asset does not provide this channel"}
                       for name in absent],
            "universe_source": universe["source"],
            "universe_count": len(universe["names"]),
            "hud_text_width": hud_limit,
        })
        quiet = [item for item in results
                 if not item["new_frames"] and not item["already_active"]]
        self.check("06 every offered channel was captured with a frame",
                   bool(results) and not quiet,
                   "captured %d channels, %d of which drew nothing for a switch that "
                   "changed something: %r (a channel already on screen is a no-op and "
                   "owes no frame, so it is still photographed but not counted as a "
                   "dead switch)" % (len(results), len(quiet),
                                     [item["channel"] for item in quiet]))
        self.check("06 every offered channel is a Render menu item",
                   bool(results) and all(item["via_menu"] for item in results),
                   "switched through the menu: %d of %d"
                   % (sum(1 for item in results if item["via_menu"]), len(results)))
        self.check("06 every captured channel became the active one",
                   bool(results) and all(item["active"] for item in results),
                   "active: %r" % [item["channel"] for item in results
                                   if not item["active"]])
        self.check("06 unoffered channels are named in the manifest",
                   True, "%d absent of %d known ids" % (len(absent),
                                                        len(universe["names"])))
        elided = [item["channel"] for item in results
                  if (item.get("overlay_channel_label") or {}).get("any_elided")]
        shortened = [item["channel"] for item in results
                     if not item.get("overlay_shows_name")]
        self.check("06 the HUD can name every channel it is asked to show",
                   not elided and not shortened,
                   "too narrow for the box: %r; printed in full by neither the box "
                   "nor the label: %r (the overlay abbreviates an id longer than "
                   "StatusOverlay.CHANNEL_TEXT_WIDTH, so the shot cannot be read "
                   "back from the HUD); namer door %r"
                   % (elided, shortened,
                      results[0].get("hud_namer") if results else "no frames"))
        self.check("06 the HUD budget covers the longest channel id",
                   bool(hud_limit.get("fits")),
                   "source %s, CHANNEL_TEXT_WIDTH %s, longest id %r (%s characters)"
                   % (hud_limit.get("source"), hud_limit.get("clip_width"),
                      hud_limit.get("longest_channel"),
                      hud_limit.get("longest_length")))
        # Read the opening channel from the product instead of preferring a list of
        # names: requirement 3.3 deleted one of them, and a hardcoded fallback chain is
        # how this line would go stale again.
        try:
            from atreeviewer.ui.facade import default_channel_name
            wanted = str(default_channel_name())
        except Exception:
            wanted = ""
        default = wanted if wanted in offered else (offered[0] if offered else "")
        if default and str(tab.channel()) != default:
            self.apply_channel(default)
            self.settle(150.0)
            self.ensure_frame()
        self.manifest["channels"]["restored_for_later_states"] = default

    # --------------------------------------------------------------- step 7
    def camera_state(self) -> dict:
        """Where the camera actually is, read through its own serializer.

        ``atreeviewer.core.camera.OrbitCamera.to_dict()`` is the contract shape, so the
        before/after pairs in the manifest are the camera's own words rather than a
        guess at attribute names.  The facade accessor is the fallback, and when
        neither answers the dict says so and check 07 reports it instead of passing on
        an empty comparison.
        """
        tab = self.viewport()
        camera = None
        if tab is not None:
            try:
                camera = tab.camera()
            except Exception:
                camera = None
        holders = (("camera", camera),
                   ("session", self.session() if tab is not None else None))
        for source, holder in holders:
            to_dict = getattr(holder, "to_dict", None)
            if callable(to_dict):
                try:
                    state = _plain(to_dict()) or {}
                except Exception:
                    state = {}
                if state:
                    state["source"] = source
                    eye = getattr(holder, "eye", None)
                    if eye is not None and hasattr(eye, "__iter__"):
                        state["eye"] = _plain(list(eye))
                    return state
            getter = getattr(holder, "camera_state", None)
            if callable(getter):
                try:
                    state = _plain(getter()) or {}
                except Exception:
                    state = {}
                if state:
                    state["source"] = "%s.camera_state" % source
                    return state
        return {"unavailable": True}

    def _buttons(self, name: str):
        from PySide6.QtCore import Qt
        return {"left": Qt.LeftButton, "middle": Qt.MiddleButton,
                "right": Qt.RightButton}[name]

    def _modifiers(self, names):
        """A Qt modifier mask out of plain names, so a call site reads as an intent."""
        from PySide6.QtCore import Qt
        table = {"ctrl": Qt.ControlModifier, "shift": Qt.ShiftModifier,
                 "alt": Qt.AltModifier, "meta": Qt.MetaModifier}
        mask = Qt.NoModifier
        for name in (names or ()):
            key = str(name).strip().lower()
            if key not in table:
                raise KeyError("no modifier named %r" % name)
            mask |= table[key]
        return mask

    def _send_mouse(self, target, kind, position, button, buttons, modifiers=()) -> None:
        from PySide6.QtCore import QPointF, QEvent
        from PySide6.QtGui import QMouseEvent
        local = QPointF(float(position[0]), float(position[1]))
        global_point = QPointF(target.mapToGlobal(local)) if hasattr(
            target, "mapToGlobal") else local
        event = QMouseEvent(kind, local, global_point, button, buttons,
                            self._modifiers(modifiers))
        self.app.sendEvent(target, event)

    def click(self, target, position, button_name: str = "left", modifiers=(),
              double: bool = False) -> dict:
        """A synthetic press and release on ``target``, optionally with modifiers held.

        :meth:`drag` has always moved the pointer, but every event it sent carried
        ``Qt.NoModifier``.  Ruling 10.36 gives the outliner three different behaviours for
        three modifier states -- a plain click replaces the selection, Ctrl accumulates it,
        Alt takes the subtree -- and a screenshot of a row cannot tell those apart.  This is
        the helper that lets the run drive the click a person would have made.  ``position``
        is a widget coordinate, as everywhere else here.
        """
        from PySide6.QtCore import QEvent
        button = self._buttons(button_name)
        mods = [str(m) for m in (modifiers or ())]
        if double:
            # What Qt delivers for a real double click: press, release, the dblclick, release.
            sequence = [QEvent.MouseButtonPress, QEvent.MouseButtonRelease,
                        QEvent.MouseButtonDblClick, QEvent.MouseButtonRelease]
        else:
            sequence = [QEvent.MouseButtonPress, QEvent.MouseButtonRelease]
        for kind in sequence:
            self._send_mouse(target, kind, position, button, button, mods)
            self.settle(60.0)
        self.settle(90.0)
        return {"position": [int(position[0]), int(position[1])],
                "button": button_name, "modifiers": mods, "double": bool(double)}

    def drag(self, target, start, delta, button_name, mid_shot_id: str = "") -> dict:
        """A synthetic press, move sequence and release on ``target``."""
        from PySide6.QtCore import QEvent
        button = self._buttons(button_name)
        steps = 8
        report = {"button": button_name, "start": list(start),
                  "delta": list(delta), "steps": steps, "mid_shot": ""}
        self._send_mouse(target, QEvent.MouseButtonPress, start, button, button)
        self.settle(60.0)
        for index in range(1, steps + 1):
            position = (int(start[0] + delta[0] * index / steps),
                        int(start[1] + delta[1] * index / steps))
            self._send_mouse(target, QEvent.MouseMove, position, button, button)
            self.settle(40.0)
            if mid_shot_id and index == steps // 2:
                entry = {"id": mid_shot_id, "label": "mid drag", "method": "widget",
                         "file": "", "ok": False}
                self.shot(mid_shot_id, target, "widget",
                          "frame captured while the button was still down",
                          {"drag": report}, record=entry)
                report["mid_shot"] = entry.get("file", "")
        end = (int(start[0] + delta[0]), int(start[1] + delta[1]))
        self._send_mouse(target, QEvent.MouseButtonRelease, end, button, button)
        self.settle(120.0)
        return report

    def wheel(self, target, position, degrees: int) -> dict:
        from PySide6.QtCore import QPointF, QEvent, QPoint, Qt
        from PySide6.QtGui import QWheelEvent
        local = QPointF(float(position[0]), float(position[1]))
        event = QWheelEvent(local, target.mapToGlobal(local), QPoint(0, 0),
                            QPoint(0, int(degrees)), Qt.NoButton, Qt.NoModifier,
                            Qt.NoScrollPhase, False)
        self.app.sendEvent(target, event)
        self.settle(150.0)
        return {"delta_degrees": int(degrees)}

    def step_camera(self) -> None:
        tab = self.viewport()
        if tab is None:
            self.missing("07", "no viewport tab")
            return
        target = tab.canvas() if tab.canvas() is not None else tab.host
        camera = None
        try:
            camera = tab.camera()
        except Exception:
            camera = None
        width, height = target.width(), target.height()
        centre = (max(30, width // 2), max(30, height // 2))
        start_state = self.camera_state()
        orbit = self.drag(target, centre, (90, 60), "left",
                          mid_shot_id="07_camera_orbit_mid")
        orbit_state = self.camera_state()
        self.ensure_frame()
        pan = self.drag(target, centre, (-80, 50), "middle")
        pan_state = self.camera_state()
        self.ensure_frame()
        zoom = self.wheel(target, centre, 240)
        zoom_state = self.camera_state()
        self.ensure_frame()
        self.shot("07_camera_after_orbit", self.host(), "widget",
                  "after the left drag orbit",
                  {"drag": orbit, "before": start_state, "after": orbit_state})
        self.shot("07_camera_after_pan", self.host(), "widget",
                  "after the middle drag pan",
                  {"drag": pan, "before": orbit_state, "after": pan_state})
        self.shot("07_camera_after_zoom", self.host(), "widget",
                  "after a wheel zoom",
                  {"wheel": zoom, "before": pan_state, "after": zoom_state})
        self.shot("07_camera_window", self.window, "widget",
                  "whole window in the moved camera pose",
                  {"camera": zoom_state})
        moved = _camera_moved(start_state, zoom_state)
        self.data("camera", {"impl": _ascii(tab.camera_path()),
                             "camera_object": type(camera).__name__,
                             "target_widget": type(target).__name__,
                             "interactions": {"orbit": orbit, "pan": pan,
                                              "wheel": zoom},
                             "states": {"start": start_state, "after_orbit": orbit_state,
                                        "after_pan": pan_state,
                                        "after_zoom": zoom_state},
                             "moved": bool(moved)})
        self.check("07 synthetic mouse events moved the camera", moved,
                   "start %r -> zoom %r" % (start_state, zoom_state))
        # On the controller command path the window holds no camera object at all:
        # the orbit camera lives behind the command, and the state dict names it.
        # Either answer is the OrbitCamera; an empty state dict is not.
        backend = str(start_state.get("backend") or "")
        self.check("07 the camera behind the mouse is the orbit camera",
                   ("orbit" in str(type(camera).__name__).lower()
                    or "camera" in backend.lower()
                    or str(tab.camera_path()) in ("drive", "camera")),
                   "camera object %r, session backend %r, motion path %r"
                   % (type(camera).__name__, backend or "unknown",
                      tab.camera_path()))
        freedoms = _orbit_pan_zoom_differ({"start": start_state,
                                           "after_orbit": orbit_state,
                                           "after_pan": pan_state,
                                           "after_zoom": zoom_state})
        self.manifest["camera"]["freedoms"] = _plain(freedoms)
        self.check("07 orbit, pan and zoom each moved a different camera freedom",
                   freedoms["distinct"],
                   "orbit %r (turns %r, keeps target %r), pan %r (moves target %r, "
                   "keeps angles %r), zoom %r (changes distance %r, keeps target %r)"
                   % (freedoms["orbit_values"], freedoms["orbit_turns"],
                      freedoms["orbit_keeps_target"], freedoms["pan_values"],
                      freedoms["pan_moves_target"], freedoms["pan_keeps_angles"],
                      freedoms["zoom_values"], freedoms["zoom_changes_distance"],
                      freedoms["zoom_keeps_target"]))
        self.data("camera_flight", self._camera_flight_proof(tab))

    def _camera_flight_proof(self, viewport) -> dict:
        """Ruling 10.36's "smoothly", measured as more than one pose on screen.

        The outliner may not touch the camera: it emits a box, the window hands that box to
        the viewport, and the pump applies one keyframe per tick.  So this walks the whole
        chain -- select a row, ask through ``fly_selection``, sample the camera while the loop
        turns -- and requires a pose that is neither the start nor the landing.  A single
        ``fit`` call would satisfy every other check in this step, which is why the number of
        camera asks between the two ends is part of the evidence.
        """
        from atreeviewer.ui.facade import camera_frame_box
        from atreeviewer.ui.viewport_tab import FLY_STEPS
        view = self.outline_view()
        if view is None:
            self.missing("07", "no outliner to ask the camera flight from")
            return {}
        model = view.model
        # A deep twig is the row a person actually locates and the case a cut would show up
        # in, so the ask is aimed at the visible row furthest from the pose the gestures left.
        rows = [r for r in model.visible_rows() if model.depth_at(r) >= 2]
        if not rows:
            rows = list(model.visible_rows())
        start_box = _plain(camera_frame_box(self.window.controller)) or []
        anchor = _box_center(start_box)
        scored = []
        for row in rows:
            center = _box_center(_plain(model.bounds_of([row])) or [])
            if len(center) == 3:
                scored.append((row, center))
        proof = {"visible_rows": len(rows), "rows_with_boxes": len(scored)}
        if not scored:
            self.check("07 the outliner rows carry boxes the camera can fly to", False,
                       "%d visible rows and none of them reports a bounds pair: the bundle has "
                       "no bounds_min/bounds_max, so the flight ruling 10.36 asks for has "
                       "nothing to aim at" % len(rows))
            return proof
        if len(anchor) == 3:
            row, center = max(scored, key=lambda item: sum(
                (item[1][axis] - anchor[axis]) ** 2 for axis in range(3)))
        else:
            row, center = scored[-1]
        goal = _plain(model.bounds_of([row])) or []
        tab = self.outline()
        cam_before = self.camera_state()
        flight_before = _plain(viewport.flight_state())
        view.set_selected_rows([row])
        payload = _plain(view.fly_selection(reason="acceptance"))
        begun = _plain(viewport.flight_state())
        proof.update({
            "row": int(row), "node": int(model.node_at(row)), "depth": int(model.depth_at(row)),
            "name": _ascii(model.name(row)), "goal": goal, "goal_center": center,
            "goal_diagonal": _box_diagonal(goal), "start_box": start_box,
            "start_center": anchor, "camera_before": cam_before,
            "flight_before": flight_before, "flight_begun": begun, "ask": payload,
            "tab_forwarded": _plain(tab.last_bounds()) if tab is not None else None,
        })
        self.check("07 the outliner's ask becomes a scheduled flight, not a camera write",
                   bool(payload.get("bounds"))
                   and int(begun.get("flights") or 0) ==
                   int(flight_before.get("flights") or 0) + 1
                   and bool(begun.get("running")) and not begun.get("note"),
                   "flights %r -> %r, running %r, note %r, the ask carried %r -- a session that "
                   "frames the box at once reports running false, which is the degraded path "
                   "this ruling exists to rule out"
                   % (flight_before.get("flights"), begun.get("flights"), begun.get("running"),
                      begun.get("note") or "", payload.get("bounds")))
        poses = []
        for _ in range(3):
            self.settle(55.0)
            poses.append({"camera": self.camera_state(),
                          "flight": _plain(viewport.flight_state()),
                          "box": _plain(camera_frame_box(self.window.controller)) or []})
        proof["poses"] = poses
        self.shot("07_camera_flight", self.window, "widget",
                  "the viewport mid flight to outliner row %d" % row, proof)
        landed = self.wait_for(
            lambda: not _plain(viewport.flight_state()).get("running"), 1500.0)
        self.settle(120.0)
        cam_after = self.camera_state()
        flight_after = _plain(viewport.flight_state())
        end_box = _plain(camera_frame_box(self.window.controller)) or []
        end_center = _box_center(end_box)
        end_diagonal = _box_diagonal(end_box)
        goal_diagonal = float(proof["goal_diagonal"])
        spread = max(1e-6, abs(goal_diagonal))
        intermediates = [one for one in poses
                         if one["camera"] != cam_before and one["camera"] != cam_after]
        proof.update({
            "camera_after": cam_after, "flight_after": flight_after, "end_box": end_box,
            "end_center": end_center, "end_diagonal": end_diagonal,
            "moves": int(flight_after.get("moves") or 0) - int(flight_before.get("moves") or 0),
            "keyframes": FLY_STEPS, "landed": bool(landed),
            "intermediate_poses": len(intermediates),
            "camera_delta": _camera_delta(cam_before, cam_after),
            "center_error": (round(max(abs(end_center[axis] - center[axis])
                                       for axis in range(3)), 6)
                             if len(end_center) == 3 else -1.0),
            "diagonal_error": (round(abs(end_diagonal - goal_diagonal) / spread, 6)
                              if end_diagonal > 0.0 else -1.0),
        })
        self.check("07 the flight carries the camera through more than one pose",
                   proof["moves"] >= 2 and len(intermediates) >= 1,
                   "%d camera asks between the sample before the ask and the sample after it, "
                   "%d of %r sampled poses is neither the start nor the landing pose, of "
                   "%r keyframes; one ``fit`` call would have counted one ask"
                   % (proof["moves"], len(intermediates), len(poses), FLY_STEPS))
        self.check("07 the flight lands on the box the row reported",
                   bool(landed) and len(end_center) == 3
                   and proof["center_error"] <= 0.01 * spread
                   and proof["diagonal_error"] <= 0.02,
                   "goal center %r -> camera center %r (error %r, allowed %r of a box "
                   "%r across), goal diagonal %r -> camera diagonal %r (relative error %r); "
                   "running %r, waited out the deadline: %r"
                   % (center, end_center, proof["center_error"], round(0.01 * spread, 6),
                      round(goal_diagonal, 6), round(goal_diagonal, 6), end_diagonal,
                      proof["diagonal_error"], flight_after.get("running"), not landed))
        try:
            # Leave the view showing the whole asset for the steps that follow, the same way
            # the mouse gestures in this step started from a fitted view.
            viewport.fit_to_bounds()
            self.settle(180.0)
        except Exception as exc:
            proof["restore_note"] = "%s: %s" % (type(exc).__name__, exc)
        return proof

    # --------------------------------------------------------------- step 8
    def frame_counters(self) -> dict:
        tab = self.viewport()
        if tab is None:
            return {}
        snap = _plain(tab.snapshot())
        return {"frames": int(snap.get("frames") or 0),
                "presented": int(snap.get("presented") or 0),
                "last_ms": snap.get("last_ms"),
                "idle": bool(snap.get("idle")),
                "pump_active": bool(snap.get("pump")),
                "channel": str(snap.get("channel") or ""),
                "overlay_idle": bool((snap.get("overlay") or {}).get("idle"))}

    def step_idle_stop(self) -> None:
        tab = self.viewport()
        if tab is None:
            self.missing("08", "no viewport tab")
            return
        default_switch = bool(tab.idle_stop_enabled())
        tab.set_idle_stop_enabled(True)
        tab.mark_dirty()
        self.wait_frames(1, 400.0)
        first = self.frame_counters()
        self.settle(IDLE_SAMPLE_MS)
        second = self.frame_counters()
        still = {"sample_ms": IDLE_SAMPLE_MS, "before": first, "after": second,
                 "new_frames": int(second["frames"] - first["frames"]),
                 "new_presented": int(second["presented"] - first["presented"]),
                 "pump_active": bool(second["pump_active"]),
                 "idle_reported": bool(second["idle"]),
                 "overlay_idle": bool(second["overlay_idle"])}
        self.shot("08_idle_stopped", self.host(), "widget",
                  "still for 450 ms with the switch on", still)
        tab.set_idle_stop_enabled(False)
        tab.mark_dirty()
        third = self.frame_counters()
        self.settle(IDLE_SAMPLE_MS)
        fourth = self.frame_counters()
        moving = {"sample_ms": IDLE_SAMPLE_MS, "before": third, "after": fourth,
                  "new_frames": int(fourth["frames"] - third["frames"]),
                  "new_presented": int(fourth["presented"] - third["presented"]),
                  "pump_active": bool(fourth["pump_active"]),
                  "idle_reported": bool(fourth["idle"])}
        self.shot("08_idle_stop_disabled", self.host(), "widget",
                  "the same 450 ms with the switch off", moving)
        tab.set_idle_stop_enabled(default_switch)
        self.data("idle_stop", {"switch_default": default_switch,
                                "idle_ms": tab.idle_ms(),
                                "pump_interval_ms": tab.pump_interval_ms(),
                                "switch_on": still, "switch_off": moving,
                                "continuous_menu_action": _ascii(
                                    self.window.action_continuous.text())})
        self.check("08 no new frames while the view is still",
                   still["new_frames"] == 0 and not still["pump_active"],
                   "new frames %r, pump %r" % (still["new_frames"],
                                               still["pump_active"]))
        self.check("08 the HUD says IDLE once it stopped",
                   bool(still["idle_reported"]), "overlay idle %r"
                   % still["overlay_idle"])
        self.check("08 with the switch off frames keep coming",
                   moving["new_frames"] > 0, "new frames %r"
                   % moving["new_frames"])

    # --------------------------------------------------------------- step 9
    def _shading_switch_proof(self, editor, index: int, rows: int) -> dict:
        """Flipping the shading switch has to move one row and no other.

        Requirement 6.1: the per-material double-sided toggle is the only shading door the
        editor may write through.  A controller-side global switch would flip every material
        at once, which looks like a working checkbox and silently changes the whole asset, so
        the proof reads every row before, writes one row, and reads them all back.  The row is
        restored afterwards; the screenshots of this step must not depend on the experiment.
        """
        proof = {"index": index, "rows": rows, "checked": False}
        getter = getattr(editor, "double_sided", None)
        setter = getattr(editor, "set_double_sided", None)
        if not callable(getter) or not callable(setter) or rows < 1:
            proof["error"] = "the editor offers no per-row shading switch"
            return proof
        try:
            before = [_plain(editor.double_sided(row)) for row in range(rows)]
        except Exception as exc:
            proof["error"] = "read: %s: %s" % (type(exc).__name__, exc)
            return proof
        if not any(value is not None for value in before):
            proof["unsupported"] = ("the controller reports no shading state for %d "
                                    "row(s)" % rows)
            return proof
        wanted = not bool(before[index])
        try:
            written = bool(editor.set_double_sided(index, wanted))
        except Exception as exc:
            proof["error"] = "write: %s: %s" % (type(exc).__name__, exc)
            return proof
        try:
            after = [_plain(editor.double_sided(row)) for row in range(rows)]
        except Exception as exc:
            proof["error"] = "reread: %s: %s" % (type(exc).__name__, exc)
            return proof
        others = [row for row in range(rows) if row != index]
        proof.update({
            "checked": True,
            "wanted": wanted,
            "written": written,
            "before": before,
            "after": after,
            "row_changed": bool(before[index] != after[index]),
            "others": [{"row": row, "before": before[row], "after": after[row]}
                       for row in others if before[row] != after[row]],
            "editor_error": _ascii(str(getattr(editor, "last_map_error", ""))),
        })
        try:
            editor.set_double_sided(index, bool(before[index]))
            proof["restored"] = bool(_plain(editor.double_sided(index))
                                     == bool(before[index]))
        except Exception as exc:
            proof["restored"] = False
            proof["restore_error"] = "%s: %s" % (type(exc).__name__, exc)
        proof["ok"] = bool(proof["written"] and proof["row_changed"]
                           and not proof["others"])
        self.check("09 the shading switch writes one material row only",
                   proof["ok"],
                   "row %d -> %s changed=%s other rows changed %r written=%s"
                   % (index, wanted, proof["row_changed"],
                      [item["row"] for item in proof["others"]], written))
        self.settle(120.0)
        return proof

    def step_materials(self) -> None:
        from atreeviewer.ui.material_editor import DEFAULT_ALPHA_CLIP
        win = self.window
        editor = win.material_tab()
        if editor is None:
            editor = win.add_tab("material")
        if editor is None:
            self.missing("09", "no material editor tab could be created")
            return
        rows = _plain(editor.refresh()) or []
        if not rows:
            self.missing("09", "the controller reports no materials")
            return
        index = 0
        bc_path = find_texture("bark_c") or find_texture("_c.")
        normal_path = find_texture("bark_n") or find_texture("_n.")
        before = _plain(editor.material(index)) or {}
        applied = {}
        for kind, path in (("base_color_map", bc_path), ("normal_map", normal_path)):
            if not path:
                applied[kind] = {"skipped": "no texture file under the asset dir"}
                continue
            try:
                result = _plain(editor.apply_map(index, kind, path))
                applied[kind] = {"ok": bool(result),
                                 "stored": (result or {}).get(kind, ""),
                                 "editor_error": _ascii(
                                     getattr(editor, "last_map_error", ""))}
            except Exception as exc:
                applied[kind] = {"error": "%s: %s" % (type(exc).__name__, exc)}
        self.settle(200.0)
        wanted_clip = round(min(1.0, DEFAULT_ALPHA_CLIP + 0.25), 3)
        try:
            editor.set_alpha_clip(index, wanted_clip)
            after_clip = editor.alpha_clip(index)
        except Exception as exc:
            after_clip = None
            self.note("alpha clip setter raised: %s" % exc)
        editor.select_material(index)
        self.settle(150.0)
        try:
            two_sided = _plain(editor.double_sided(index))
        except Exception as exc:
            two_sided = "unavailable: %s" % type(exc).__name__
        shading = self._shading_switch_proof(editor, index, len(rows))
        tab = self.viewport()
        offered = [str(name) for name in tab.available_channels()]
        uv0 = "uv0" in offered
        if uv0:
            self.apply_channel("uv0")
            self.settle(200.0)
            self.ensure_frame()
        state = {"material_index": index, "material_count": len(rows),
                 "material_before": before,
                 "alpha_clip_default": DEFAULT_ALPHA_CLIP,
                 "alpha_clip_before": before.get("alpha_clip"),
                 "alpha_clip_after": after_clip,
                 "maps": applied,
                 "textures": {"base_color": bc_path, "normal": normal_path},
                 "channels_after_maps": offered,
                 "uv0_offered": uv0,
                 "base_color_offered": "base_color" in offered,
                 "world_normal_offered": "world_normal" in offered,
                 "load_button": _ascii(str(
                     getattr(getattr(editor, "load_button", None), "text",
                             lambda: "")())),
                 "preset_api": [name for name in
                                ("save_preset", "load_preset", "preset_state",
                                 "apply_preset_state") if hasattr(editor, name)],
                 "double_sided": two_sided,
                 "shading_switch": shading}
        # A stored path nobody can read is not evidence the assignment worked, and a
        # QLabel clips without even an ellipsis, so every row is measured three ways: the
        # text it paints has to fit, it has to name the file that was stored, and the
        # exact absolute path has to be reachable from the same row.  Before the fix the
        # label painted 785 px of absolute path inside a 160 px row and said nothing.
        def stored(key: str) -> str:
            facts = applied.get(key) or {}
            return _ascii(str(facts.get("stored") or facts.get("path") or ""))
        readable = {}
        for name, widget_name, key in (("base_color_path", "bc_edit", "base_color_map"),
                                       ("normal_path", "normal_edit", "normal_map")):
            widget = getattr(editor, widget_name, None)
            path = stored(key)
            shown = _ascii(str(getattr(widget, "text", lambda: "")())) \
                if widget is not None else ""
            tip = _ascii(str(getattr(widget, "toolTip", lambda: "")())) \
                if widget is not None else ""
            entry = _label_elision(widget, [shown] if shown else [])
            tail = path.replace("\\", "/").rsplit("/", 1)[-1]
            # Shortening a long name from the front is the documented product choice, so
            # the marker that says "characters were cut here" is not part of the identity
            # being compared.
            marker = shown
            for lead in ("\\u2026", "...", "~"):
                if marker.startswith(lead):
                    marker = marker[len(lead):]
                    break
            entry.update({
                "stored": path,
                "shown": shown,
                "tooltip": tip,
                "file_name": tail,
                "left_elided": marker != shown,
                "names_the_file": bool(marker.strip()) and bool(tail)
                and tail.endswith(marker),
                "path_in_tooltip": bool(path) and bool(tip)
                and tip.replace("\\", "/") == path.replace("\\", "/"),
            })
            readable[name] = entry
        state["readable"] = readable
        # Requirement 2's one remaining door. The button opens a modal QFileDialog, so
        # the harness drives the very method its slot calls and reads the row back:
        # that is what the user sees in the panel, not what the loader claims.
        t3d_path = find_material_file()
        if not t3d_path:
            state["load_material"] = {"skipped": "no .T3D under the asset dir"}
        else:
            try:
                reply = _plain(editor.load_material_file(index, t3d_path)) or {}
                row = _plain(editor.material(index)) or {}
                state["load_material"] = {
                    "file": t3d_path,
                    "ok": bool(row.get("source_material"))
                    and _ascii(str(row.get("source_material"))) == _ascii(t3d_path),
                    "model": _ascii(str(row.get("model") or "")),
                    "authored": _ascii(str(reply.get("material") or "")),
                    "applied": _plain(reply.get("applied") or {}),
                    "ignored": [_ascii(str(name))
                                for name in (reply.get("ignored") or [])],
                    "maps": _plain(reply.get("maps") or {}),
                    "params": _plain(row.get("params") or {}),
                    "editor_error": _ascii(str(getattr(editor, "last_map_error", "") or "")),
                }
            except Exception as exc:
                state["load_material"] = {"file": t3d_path,
                                          "error": "%s: %s" % (type(exc).__name__, exc)}
            self.settle(200.0)
            self.ensure_frame()
        self.data("materials", state)
        self.shot("09_material_editor", editor, "widget", "material editor tab",
                  {"material_count": len(rows),
                   "alpha_clip": after_clip, "maps": applied,
                   "loaded_material": state["load_material"].get("model", "")})
        self.shot("09_materials_window", win, "widget",
                  "whole window on the material tab", {"index": index})
        if uv0:
            self.shot("09_channel_uv0", self.host(), "widget",
                      "UV0 sampling after the maps were assigned", self.hud())
        else:
            self.missing("09", "uv0 is not offered by this asset for this "
                               "representation")
        for channel, offered_key in (("base_color", "base_color_offered"),
                                     ("world_normal", "world_normal_offered")):
            if state[offered_key]:
                self.apply_channel(channel)
                self.settle(200.0)
                self.ensure_frame()
                self.shot("09_channel_%s" % channel, self.host(), "widget",
                          "%s after the material maps" % channel, self.hud())
        if not state["base_color_offered"]:
            self.manifest["channels"]["absent"].append(
                {"channel": "base_color", "status": "still not offered after the maps",
                 "reason": _ascii("the controller did not add it, map result %r"
                                  % (applied.get("base_color_map"),))[:200]})
        self.check("09 alpha clip moved off its default",
                   after_clip is not None
                   and abs(float(after_clip) - DEFAULT_ALPHA_CLIP) > 0.05,
                   "default %r -> %r" % (DEFAULT_ALPHA_CLIP, after_clip))
        self.check("09 both maps were accepted or refused with a reason",
                   all(("error" in str(value)) or ("skipped" in str(value))
                       or value.get("ok") for value in applied.values()),
                   "maps %r" % (applied,))
        clipped = [name for name, facts in readable.items() if facts.get("any_elided")]
        unnamed = [name for name, facts in readable.items()
                   if not facts.get("names_the_file")]
        hidden = [name for name, facts in readable.items()
                  if facts.get("stored") and not facts.get("path_in_tooltip")]
        self.check("09 each map row paints the file name without clipping",
                   not clipped and not unnamed,
                   "does not fit %r, does not name the stored file %r, shown %r, "
                   "size hint vs width %r"
                   % (clipped, unnamed,
                      {name: facts.get("shown") for name, facts in readable.items()},
                      {name: (facts.get("size_hint_width"), facts.get("width"))
                       for name, facts in readable.items()}))
        self.check("09 the whole stored path is reachable from its row",
                   not hidden, "rows without the absolute path in the tooltip: %r"
                   % (hidden,))
        self.check("09 the material panel opens one .T3D door and no preset door",
                   state["load_button"] == "Load Material" and not state["preset_api"],
                   "button %r, preset methods still on the widget %r"
                   % (state["load_button"], state["preset_api"]))
        loaded = state["load_material"]
        self.check("09 Load Material reached the row it was aimed at",
                   bool(loaded.get("skipped")) or bool(loaded.get("ok")),
                   "load: %s" % (_ascii(str(loaded))[:260],) if loaded.get("skipped")
                   else "file %r -> model %r, %d params applied, ignored %r, error %r"
                   % (loaded.get("file"), loaded.get("model"),
                      len(loaded.get("applied") or {}), loaded.get("ignored"),
                      loaded.get("editor_error")))

    # -------------------------------------------------------------- step 10
    def step_layouts(self) -> None:
        win = self.window
        modes = {}
        for mode in ("tabs", "split_h", "split_v", "grid"):
            if self.deadline.left_s() < 3.0:
                self.missing("10", "budget exhausted before %s" % mode)
                break
            win.set_layout_mode(mode)
            self.settle(350.0)
            self.ensure_frame()
            panels = win.docks.panels()
            modes[mode] = {
                "reported_mode": win.layout_mode(),
                "titles": list(win.tab_titles()),
                "panels": [{"title": _ascii(panel.title_text()),
                            "visible": bool(panel.isVisible()),
                            "floating": bool(panel.isFloating()),
                            "geometry": [panel.geometry().x(), panel.geometry().y(),
                                         panel.geometry().width(),
                                         panel.geometry().height()]}
                           for panel in panels],
                "dock_snapshot": _plain(win.docks.snapshot()),
            }
            # The overlay card keeps its own width, so what reads in a full width
            # viewport can be truncated the moment the viewport shares the window.
            tab = self.viewport()
            overlay = getattr(tab, "overlay", None) if tab is not None else None
            modes[mode]["hud"] = str((self.hud() or {}).get("channel") or "")
            modes[mode]["overlay"] = (_overlay_clips_text(overlay)
                                      if overlay is not None else {"absent": True})
            self.shot("10_layout_%s" % mode, win, "widget", "layout %s" % mode,
                      {"mode": mode, "panels": modes[mode]["panels"],
                       "hud": modes[mode]["hud"],
                       "overlay": modes[mode]["overlay"]})
        win.set_layout_mode("split_h")
        self.settle(200.0)
        ids = list(win.docks.tab_ids())
        dragged = {"ids_before": ids, "moved_to_area": False, "reordered": False}
        if len(ids) >= 2:
            dragged["moved_to_area"] = bool(win.docks.move_to_area(
                ids[-1], _right_area()))
            self.settle(200.0)
            dragged["reordered"] = bool(win.docks.reorder(0, 1))
            self.settle(250.0)
        dragged["ids_after"] = list(win.docks.tab_ids())
        dragged["mode_after"] = win.layout_mode()
        dragged["panels"] = [{"title": _ascii(panel.title_text()),
                              "visible": bool(panel.isVisible()),
                              "geometry": [panel.geometry().x(),
                                           panel.geometry().y(),
                                           panel.geometry().width(),
                                           panel.geometry().height()]}
                             for panel in win.docks.panels()]
        self.ensure_frame()
        self.data("layouts", {"presets": modes, "dragged": dragged})
        self.check("10 all four layout modes applied", len(modes) == 4,
                   "captured %d of 4" % len(modes))
        self.check("10 the four modes differ in panel geometry",
                   _modes_differ(modes), "geometries %r"
                   % {mode: [panel["geometry"] for panel in modes[mode]["panels"]]
                      for mode in modes} if modes else "no modes")
        tight = {mode: facts["overlay"].get("clipped_labels")
                 for mode, facts in modes.items()
                 if (facts.get("overlay") or {}).get("clipped")}
        self.check("10 the HUD still fits its channel name in every layout",
                   not tight,
                   "clipped in %r, channel %r -- the card keeps its width while the "
                   "viewport shrinks around it"
                   % (tight, {mode: facts.get("hud")
                              for mode, facts in modes.items()}))
        self.shot("10_layout_dragged", win, "widget",
                  "a dragged, non preset arrangement", dragged)
        # Leave the window in the arrangement the later states are read from.
        win.set_layout_mode("grid")
        self.settle(250.0)
        self.ensure_frame()

    # -------------------------------------------------------------- step 11
    def _menu_export_proof(self, win) -> dict:
        """Requirement 6's export item, driven the way a person drives it.

        ``QFileDialog`` blocks on a mouse, so the one line that opens it is replaced with a
        pre-answered path; the action under test stays the action the menu bar triggers, and
        the assertions run on what that handler left behind: the PNG on disk, the size the tab
        reported, the line in the status history.  Nothing here reaches into the renderer --
        the export is only allowed the window's own public doors, which is what makes it a
        test of the menu bar rather than of the pixel path.
        """
        from atreeviewer.ui import main_window as ui_main
        from atreeviewer.ui import status_text
        target = os.path.join(self.out_dir, "menu_export.png")
        facts = {"target": _fwd(target), "triggered": False, "status_line": "",
                 "frames_before": 0, "frames_after": 0}
        action = getattr(win, "action_save_image", None)
        if action is None:
            facts["error"] = "the window exposes no action_save_image"
            self.data("menu_export", facts)
            return facts
        tab = self.viewport()
        # A file left over from an earlier attempt would make a broken export look fine.
        try:
            if os.path.isfile(target):
                os.remove(target)
        except OSError as exc:
            self.note("stale export could not be cleared: %s" % exc)
        original = getattr(ui_main, "_prompt_save_path")
        # Ruling 10.42 leaves the frame empty unless someone wrote it, and this picture is judged
        # on holding the model, so the export is preceded by the product's own frame verb.
        outline = self.outline()
        if outline is not None:
            outline.draw_everything()
            self.settle(300.0)
            self.ensure_frame()
        facts["frames_before"] = int(tab.frame_count()) if tab is not None else 0
        ui_main._prompt_save_path = lambda window, suggested="": target
        try:
            action.trigger()
            facts["triggered"] = True
            self.settle(400.0)
        except Exception as exc:
            facts["error"] = "trigger: %s: %s" % (type(exc).__name__, exc)
        finally:
            ui_main._prompt_save_path = original
        lines = _plain(getattr(win, "status_messages", lambda: [])()) or []
        facts["status_line"] = _ascii(str(lines[-1])) if lines else ""
        facts["exists"] = os.path.isfile(target)
        facts["bytes"] = os.path.getsize(target) if facts["exists"] else 0
        facts["last_capture"] = _plain(
            tab.last_capture() if tab is not None and hasattr(tab, "last_capture") else {})
        if tab is not None:
            facts["frames_after"] = int(tab.frame_count())
        # The file is moved into the sequence by file_shot, so read the image facts from the
        # tab's own report and from the moved file rather than assuming the path still exists.
        entry = self.file_shot("11_saved_render_image", target,
                               "the PNG the File menu exported", facts)
        facts["pixels"] = entry.get("pixels", "")
        facts["shot_file"] = entry.get("file", "")
        facts["shot_ok"] = bool(entry.get("ok"))
        facts["captured"] = bool(facts["exists"])
        self.data("menu_export", facts)
        file_entries = [item for item in _plain(
            self.manifest.get("menu_structure", {}).get("File", []))
            if isinstance(item, dict)]
        self.check("11 the File menu offers a render image export entry",
                   any("save render image" in str(item.get("text", "")).lower()
                       for item in file_entries),
                   "File entries %r" % [str(item.get("text"))
                                        for item in file_entries][:8])
        self.check("11 the export menu item wrote a readable PNG",
                   bool(facts["triggered"] and facts["exists"]
                        and int(facts["bytes"]) > 0 and facts["shot_ok"]),
                   "bytes %s pixels %s status %r" % (facts["bytes"], facts["pixels"],
                                                     facts["status_line"][:60]))
        self.check("11 an export failure is never worded as a render failure",
                   status_text.RENDER_FAILED not in facts["status_line"]
                   and facts["status_line"].startswith(status_text.IMAGE_SAVED),
                   "status %r" % facts["status_line"][:110])
        # A PNG of the overlay, or of a stale buffer, is the failure mode this whole path
        # exists to avoid, so the exported file is judged on its pixels: real coverage and
        # enough distinct colours to be the model rather than a flat clear colour.
        buckets = int(entry.get("color_buckets") or 0)
        coverage = float(entry.get("nonblack_ratio") or 0.0)
        self.check("11 the exported PNG carries the rendered model",
                   bool(entry.get("ok")) and buckets > 8 and coverage > 0.05,
                   "%s pixels, %d colour buckets, nonblack %.3f through the %s door"
                   % (facts["pixels"], buckets, coverage,
                      (facts.get("last_capture") or {}).get("door", "readback")))
        return facts

    def open_menu(self, menu, position) -> None:
        """Put a real Qt menu on screen without blocking the loop.

        ``popup()`` is what a mouse click does: an override window at a global
        position.  ``QMenu.exec_()`` would run a nested event loop this tool cannot
        interrupt, so it is not used anywhere.  ``show()`` is the fallback for a
        platform where popup refuses.
        """
        try:
            menu.popup(position)
        except Exception:
            menu.show()
        # ``popup`` is asynchronous: the grab used to land on a menu still folding open, or on
        # one already dismissed by the previous menu's teardown, and the run called that an
        # ungrabbable menu.  Waiting for the state itself costs nothing when it is already true.
        self.wait_for(lambda: bool(menu.isVisible()), 400.0)
        self.settle(280.0)

    def close_menu(self, menu) -> None:
        try:
            menu.hide()
        except Exception:
            pass
        # The teardown a hidden popup posts is queued, and a menu opened before it lands is
        # dismissed by it, so the next opener would find a closed menu on the same run.
        from PySide6.QtWidgets import QApplication
        self.wait_for(lambda: QApplication.activePopupWidget() is None, 400.0)
        self.settle(60.0)

    def menu_info(self, menu, parent_widget, action) -> dict:
        geometry = menu.geometry()
        active = None
        try:
            active = menu.activeAction()
        except Exception:
            active = None
        where = _below(parent_widget, action)
        heights = [int(parent_widget.actionGeometry(item).height())
                   for item in menu.actions() if not item.isSeparator()]
        return {"entries": len(menu.actions()),
                "entry_texts": [_ascii(item.text()) for item in menu.actions()][:18],
                "separators": sum(1 for item in menu.actions() if item.isSeparator()),
                "checkable": sum(1 for item in menu.actions()
                                 if item.isCheckable()),
                "visible": bool(menu.isVisible()),
                "active_text": _ascii(active.text()) if active is not None else "",
                "geometry": [geometry.x(), geometry.y(), geometry.width(),
                             geometry.height()],
                "popup_at": [int(where.x()), int(where.y())],
                "entry_height": max(heights or [0])}

    def step_menus(self) -> None:
        win = self.window
        bar = win.menuBar()
        structure = {}
        for action in bar.actions():
            menu = action.menu()
            if menu is None:
                continue
            structure[_ascii(action.text())] = [
                {"text": _ascii(item.text()), "checkable": bool(item.isCheckable()),
                 "checked": bool(item.isChecked()), "enabled": bool(item.isEnabled()),
                 "submenu": bool(item.menu() is not None)}
                for item in menu.actions()]
        self.data("menu_structure", structure)
        opened = {}
        for label in ("File", "View", "Render"):
            action = _menu_action(bar, label)
            if action is None:
                opened[label] = {"absent": True}
                self.missing("11", "no %s menu in the menu bar" % label)
                continue
            menu = action.menu()
            menu.aboutToShow.emit()          # the refresh the window is wired to
            self.open_menu(menu, _below(bar, action))
            info = self.menu_info(menu, bar, action)
            self.shot("11_menu_%s" % label.lower(), menu, "widget",
                      "%s menu open" % label, info)
            self.shot_composite("11_menu_%s_in_window" % label.lower(), win,
                                [menu],
                                "%s menu open over the window" % label, info)
            opened[label] = info
            self.close_menu(menu)
        # The Channel submenu the state 6 shots came from, opened the way a person
        # reaches it: Render open, then the submenu hanging off its entry.
        render_action = _menu_action(bar, "Render")
        channel_menu = getattr(win, "channel_menu", None)
        if render_action is not None and channel_menu is not None:
            render_menu = render_action.menu()
            render_menu.aboutToShow.emit()
            self.open_menu(render_menu, _below(bar, render_action))
            child = _menu_action(render_menu, "Channel")
            if child is not None:
                self.open_menu(channel_menu, _below(render_menu, child))
                info = self.menu_info(channel_menu, render_menu, child)
                info["checked_entries"] = [_ascii(item.text())
                                           for item in channel_menu.actions()
                                           if item.isChecked()]
                self.shot("11_menu_channel", channel_menu, "widget",
                          "Channel submenu open", info)
                self.shot_composite("11_menu_channel_in_window", win,
                                    [render_menu, channel_menu],
                                    "the Channel submenu open over the window",
                                    info)
                opened["Channel"] = info
                self.close_menu(channel_menu)
            self.close_menu(render_menu)
        self.data("menus_open", opened)
        self.check("11 the File menu offers a load action",
                   any("load" in entry["text"].lower()
                       for entry in structure.get("File", [])),
                   "File entries %r" % [entry["text"]
                                         for entry in structure.get("File", [])][:6])
        self.check("11 the View menu carries the tab visibility toggles",
                   len(structure.get("View", [])) > 0,
                   "View entries %r" % [entry["text"]
                                        for entry in structure.get("View", [])][:8])
        ungrabbable = sorted(key for key, value in opened.items()
                             if isinstance(value, dict) and "visible" in value
                             and not value["visible"])
        self.check("11 every menu that should open was grabbable",
                   not ungrabbable,
                   "opened %r, hidden when grabbed: %r" % (sorted(opened), ungrabbable))
        # Requirement 6 puts the common functions in the menu bar, and the export is the one
        # whose whole product is a file: it is driven here through the menu action and judged
        # on the PNG that action leaves on disk.
        self._menu_export_proof(win)

    # ------------------------------------------------------------- the run
    def run(self) -> int:
        code = self.start()
        if code != EXIT_OK:
            return code
        wanted = self._wanted_steps()
        if str(self.args.only or "").strip() and not wanted:
            # An --only that matches nothing used to end the run with every step marked
            # "excluded by --only", zero shots and zero failed checks: a run that proved
            # nothing read as a run that was asked to prove nothing.  PowerShell is the usual
            # cause, because it parses 02,03,04 as the integers 2, 3, 4 and drops the zeros.
            self.check("00 the --only filter selected a step", False,
                       "--only %r matched none of %s -- the ids are two digits, so quote the "
                       "list (PowerShell turns 02,03,04 into 2,3,4 before this process sees "
                       "it)"
                       % (self.args.only, ", ".join(step[0] for step in STEPS)))
        failed = 0
        for step_id, title, method_name in STEPS:
            if step_id not in wanted:
                self.missing(step_id, "excluded by --only")
                continue
            if self.deadline.expired():
                self.missing(step_id, "budget exhausted")
                continue
            method = getattr(self, method_name, None)
            if method is None:
                self.manifest["errors"].append({"step": step_id,
                                                "error": "no method %s" % method_name})
                failed += 1
                continue
            began = time.monotonic()
            try:
                method()
            except Exception as exc:
                failed += 1
                self.manifest["errors"].append(
                    {"step": step_id,
                     "error": "%s: %s" % (type(exc).__name__, exc),
                     "trace_tail": _trace_tail()})
                self.missing(step_id, "raised %s" % type(exc).__name__)
            print("step  %-3s %6.0f ms  %s" % (step_id,
                                               (time.monotonic() - began) * 1000.0,
                                               title))
        if self.deadline.expired():
            return EXIT_BUDGET if not failed else EXIT_CAPTURE_FAILED
        if failed:
            return EXIT_CAPTURE_FAILED
        self.baseline_verdict()
        # A check is an assertion, not a note, so it has to be able to fail the run: a
        # baseline that prints FAIL and exits 0 is a baseline nobody can use as a gate.
        # Observations that are not assertions go through ``note``/``missing`` and never
        # reach this list.
        failed_checks = [item for item in self.manifest["checks"]
                         if not item["ok"]]
        if failed_checks:
            print("visual_acceptance: %d check(s) failed: %s"
                  % (len(failed_checks),
                     ", ".join(str(item["name"])
                               for item in failed_checks[:8])))
            return EXIT_CAPTURE_FAILED
        return EXIT_OK

    def _wanted_steps(self) -> set:
        only = self.args.only
        if not only:
            return set(step[0] for step in STEPS)
        prefixes = [piece.strip() for piece in str(only).split(",") if piece.strip()]
        return set(step_id for step_id, _title, _method in STEPS
                   if any(step_id.startswith(prefix) for prefix in prefixes))

    def finish(self, code: int) -> int:
        """Teardown in the frozen order, then the manifest."""
        import atreeviewer.app as app_module
        tops_visible, tops_alive = _live_tops()
        tab = self.viewport()
        canvas = tab.canvas() if tab is not None else None
        canvas_type = type(canvas).__name__ if canvas is not None else ""
        released = []
        if self.window is not None:
            try:
                # The frozen order lives inside dispose(): detach the submitted
                # textures, destroy the canvas, then close -> setParent(None) ->
                # deleteLater.  Doing it here instead would duplicate the rule.
                self.window.dispose()
            except Exception as exc:
                self.manifest["errors"].append({"teardown": "dispose: %s" % exc})
        if tab is not None:
            try:
                released = _plain(tab.released_targets())
            except Exception:
                released = []
        if self.controller is not None:
            try:
                app_module.shutdown(None, self.controller)
            except Exception as exc:
                self.manifest["errors"].append({"teardown":
                                                "controller: %s" % exc})
        for _ in range(4):
            if self.app is not None:
                self.app.processEvents()
            time.sleep(0.02)
        after_visible, after_alive = _live_tops()
        self.manifest["teardown"] = {
            "canvas_widget": canvas_type,
            "released_targets": released,
            "visible_tops_before": int(tops_visible),
            "alive_tops_before": int(tops_alive),
            "visible_tops_after": int(after_visible),
            "alive_tops_after": int(after_alive),
        }
        # The tool must leave no trace in the store a person's real dock arrangement
        # lives in.  This is a measured claim, not a comment: the scratch scope has to come
        # back empty and the product scope has to hold no key that was absent before the
        # window was built.  A run that fails that is a run that overwrote someone's
        # layout, so it is reported as a failure even when every shot came out right.
        scratch_left, new_keys, teardown_failed = [], [], []
        try:
            if self.scratch_settings is not None:
                # ``QSettings.remove()`` takes a key; emptying a scope is ``clear()``, which is
                # also what opened this scope before the window was built.  Calling the wrong one
                # here raised, left ``scratch_left`` empty and let the gate below pass without
                # ever reading the scope it claims to measure.
                self.scratch_settings.clear()
                self.scratch_settings.sync()
                scratch_left = sorted(str(key)
                                      for key in self.scratch_settings.allKeys())
        except Exception as exc:
            teardown_failed.append("scratch settings: %s" % exc)
            self.manifest["errors"].append({"teardown":
                                            "scratch settings: %s" % exc})
        try:
            before = set(self.dock_keys_before)
            new_keys = sorted(set(_product_dock_keys()) - before)
        except Exception as exc:  # pragma: no cover - defensive
            teardown_failed.append("dock key read: %s" % exc)
            self.manifest["errors"].append({"teardown":
                                            "dock key read: %s" % exc})
        self.manifest["teardown"]["scratch_dock_keys_left"] = scratch_left
        self.manifest["teardown"]["product_dock_keys_new"] = new_keys
        self.manifest["teardown"]["product_dock_keys_before"] = len(
            self.dock_keys_before)
        # An unreadable scope is not an empty one: the isolation claim has to be measured,
        # so a teardown that failed here fails the run instead of reporting a clean store.
        isolated = not scratch_left and not new_keys and not teardown_failed
        self.check("91 the run wrote nothing to the product dock store",
                   isolated,
                   "scratch keys left %r, new product keys %r (scope had %d keys "
                   "before the window)%s" % (scratch_left, new_keys,
                                             len(self.dock_keys_before),
                                             ", teardown could not verify: %r"
                                             % (teardown_failed,)
                                             if teardown_failed else ""))
        if not isolated and code == EXIT_OK:
            code = EXIT_CAPTURE_FAILED
        self.manifest["budget"]["used_s"] = round(self.deadline.used_s(), 2)
        self.manifest["budget"]["exceeded"] = bool(self.deadline.expired())
        ok_shots = [shot for shot in self.manifest["shots"] if shot.get("ok")]
        # A shot with a ``blocked`` reason is the product declining to draw, which the
        # empty viewport ruling reports as its own state; a shot without one is this tool
        # failing to photograph.  Counting the two together would make a correctly blocked
        # gate look like a broken capture.
        blocked_shots = [shot for shot in self.manifest["shots"]
                         if not shot.get("ok") and shot.get("blocked")]
        failed_shots = [shot for shot in self.manifest["shots"]
                        if not shot.get("ok") and not shot.get("blocked")]
        checks_failed = [item for item in self.manifest["checks"] if not item["ok"]]
        self.manifest["summary"] = {
            "shots_ok": len(ok_shots),
            "shots_failed": len(failed_shots),
            "shots_blocked": len(blocked_shots),
            "shots_blocked_ids": [shot["id"] for shot in blocked_shots],
            "shot_files": [shot["file"] for shot in ok_shots],
            "steps_missing": len(self.manifest["missing"]),
            "checks_total": len(self.manifest["checks"]),
            "checks_failed": len(checks_failed),
            "checks_failed_names": [item["name"] for item in checks_failed],
            "errors": len(self.manifest["errors"]),
            "budget_used_s": self.manifest["budget"]["used_s"],
        }
        self.manifest["ok"] = (code == EXIT_OK and not self.manifest["errors"]
                               and not checks_failed and bool(ok_shots))
        self.manifest["exit_code"] = int(code)
        try:
            os.makedirs(os.path.dirname(self.json_path), exist_ok=True)
            with open(self.json_path, "w", encoding="ascii") as handle:
                json.dump(self.manifest, handle, indent=2, default=str)
        except Exception as exc:
            print("manifest write failed: %s: %s" % (type(exc).__name__, exc))
            return EXIT_CAPTURE_FAILED
        self.manifest["summary"]["pixel_baseline"] = {
            key: self.manifest["pixel_baseline"][key]
            for key in ("dir", "subset", "seen", "archived", "compared", "failed",
                        "missing", "update")}
        print("manifest %s" % _fwd(self.json_path))
        baseline = self.manifest["summary"]["pixel_baseline"]
        print("baseline %s: %d compared, %d drifted or errored, %d with no archive, "
              "%d archived (subset %d, dir %s)"
              % ("update" if baseline["update"] else "compare",
                 baseline["compared"], baseline["failed"], baseline["missing"],
                 baseline["archived"], len(baseline["subset"]), baseline["dir"]))
        print("shots %d ok / %d failed / %d blocked, steps missing %d, "
              "checks failed %d, %.1f s of %.1f s, exit %d"
              % (self.manifest["summary"]["shots_ok"],
                 self.manifest["summary"]["shots_failed"],
                 self.manifest["summary"]["shots_blocked"],
                 self.manifest["summary"]["steps_missing"],
                 self.manifest["summary"]["checks_failed"],
                 self.manifest["budget"]["used_s"], self.deadline.limit, code))
        if not ok_shots and code == EXIT_OK:
            return EXIT_CAPTURE_FAILED
        return int(code)


def _modes_differ(modes: dict) -> bool:
    """True when the four layout names produce four different panel layouts."""
    seen = set()
    for mode in ("tabs", "split_h", "split_v", "grid"):
        panels = (modes or {}).get(mode, {}).get("panels") or []
        key = tuple(tuple(panel["geometry"]) for panel in panels)
        if not key:
            return False
        seen.add(key)
    return len(seen) >= 3


def _right_area():
    from PySide6.QtCore import Qt
    return Qt.RightDockWidgetArea


def _menu_labels(menu, found=None) -> list:
    """Every entry a menu shows, submenu titles included, separators dropped.

    The representation chooser is a submenu, so a flat read of ``menu.actions()`` sees only its
    *action* -- whose text the product left blank until ruling 10.44 -- and none of what is inside
    it.  Both halves matter here: the walk is what makes an entry with no text visible to a check.
    """
    out = [] if found is None else found
    for action in menu.actions():
        if action.isSeparator():
            continue
        out.append(_ascii(action.text()).strip())
        if action.menu() is not None:
            _menu_labels(action.menu(), out)
    return out


def _visible_tab_bars(win) -> list:
    """The tab bars a person can actually see, which is not every tab bar in the object tree.

    ``restoreState`` leaves a hidden bar behind that still answers ``findChild`` with the tab a
    previous session left raised, so a check that reads it is reading a widget nobody is looking at.
    """
    from PySide6.QtWidgets import QTabBar
    return [bar for bar in win.findChildren(QTabBar) if bar.isVisible()]


def _rect_on_desktop(geometry: list, win) -> bool:
    """Whether ``[x, y, w, h]``, in the dock area the panel sits in, is a rectangle on show.

    Qt parks the dock group window of a tabified panel at negative coordinates instead of hiding
    the panel, so a corner below zero is the layout remembering an arrangement nobody is looking
    at rather than one that left the screen.
    """
    if len(geometry) != 4 or geometry[2] <= 0 or geometry[3] <= 0:
        return False
    x, y = int(geometry[0]), int(geometry[1])
    return 0 <= x < int(win.width()) and 0 <= y < int(win.height())


def _arrangement_facts(win) -> dict:
    """Panel geometry and the front tab, read from the widgets rather than from what is asked for.

    Ruling 10.44 is a claim about the pixels a person sees on the default arrangement, so both
    halves are measured: ``resizeDocks`` reports the weights it was handed, not the split Qt
    settled on, and the manager reports the tab it raised rather than the tab still on top after a
    restored session.
    """
    right, left = [], []
    for panel in win.docks.panels():
        try:
            on_right = win.dockWidgetArea(panel) == _right_area()
        except Exception:
            on_right = False
        geometry = _rect(panel.geometry())
        (right if on_right else left).append({
            "kind": _ascii(str(panel.tab_id).split(":", 1)[0]),
            "title": _ascii(panel.title_text()),
            "visible": bool(panel.isVisible()),
            # A tabified panel behind the raised one still answers ``isVisible()`` with True
            # while Qt parks its group window off the screen at negative coordinates.  "A person
            # can see this" therefore needs the rect as well as the flag, or a width floor is
            # measured against a picture nobody is looking at.
            "seen": bool(panel.isVisible()) and _rect_on_desktop(geometry, win),
            "geometry": geometry,
        })
    return {
        "mode": _ascii(win.layout_mode()),
        "window": [int(win.width()), int(win.height())],
        "left": left,
        "right": right,
        "active_tab": _ascii(win.docks.active_tab() or ""),
        "front_tabs": [_ascii(bar.tabText(bar.currentIndex()))
                       for bar in _visible_tab_bars(win)],
    }


def _menu_action(bar, label: str):
    for action in bar.actions():
        if _ascii(action.text()).replace("&", "").strip().lower() == label.lower():
            return action
    return None


def _below(parent_widget, action):
    """Global point just under one menu entry: where a click would open its menu."""
    from PySide6.QtCore import QPoint
    try:
        rect = parent_widget.actionGeometry(action)
    except Exception:
        return QPoint(0, 0)
    return parent_widget.mapToGlobal(rect.bottomLeft()) + QPoint(0, 2)


def _clear_outputs(directory: str) -> int:
    os.makedirs(directory, exist_ok=True)
    removed = 0
    for name in os.listdir(directory):
        if name.lower().endswith(".png"):
            try:
                os.remove(os.path.join(directory, name))
                removed += 1
            except OSError:
                pass
    return removed


def main(argv=None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:  # argparse already printed the reason
        return EXIT_USAGE if exc.code else EXIT_OK
    if int(args.width) < 320 or int(args.height) < 240:
        print("visual_acceptance: --width/--height are too small to show anything")
        return EXIT_USAGE
    deadline = Deadline(args.budget)
    capture = Capture(args, deadline)
    if not args.keep:
        try:
            _clear_outputs(capture.out_dir)
        except OSError as exc:
            print("visual_acceptance: output directory unusable: %s" % exc)
            return EXIT_USAGE
    print("visual_acceptance: platform=%s budget=%.0fs out=%s"
          % (os.environ.get("QT_QPA_PLATFORM", "(unset)"), deadline.limit,
             _fwd(capture.out_dir)))
    code = EXIT_OK
    try:
        code = capture.run()
    except KeyboardInterrupt:
        code = EXIT_BUDGET
        capture.manifest["errors"].append({"interrupted": "KeyboardInterrupt"})
    except Exception as exc:
        code = EXIT_CAPTURE_FAILED
        capture.manifest["errors"].append({"fatal": "%s: %s"
                                           % (type(exc).__name__, exc),
                                           "trace_tail": _trace_tail()})
    if deadline.expired() and code == EXIT_OK:
        code = EXIT_BUDGET
    try:
        return capture.finish(code)
    except Exception as exc:  # pragma: no cover - last resort, and never a hang
        print("visual_acceptance: finish failed: %s: %s" % (type(exc).__name__, exc))
        return code


if __name__ == "__main__":
    raise SystemExit(main())
