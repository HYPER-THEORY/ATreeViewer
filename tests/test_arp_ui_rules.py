"""The nine Advanced Render UI rules, written down as machine guards (owner: dev1 / arp-ui-guards).

Run it directly, no pytest::

    py -3.11 tests/selftest.py --suite arp_ui_rules --budget 300 --quiet

The user rejected the Advanced Render panel with nine defects and then ruled that the same
nine are app-wide shape rules rather than taste (CONTRACT.md 10.113 writes down several of
them).  This file is the part of that order a machine can hold: every rule becomes an
assertion, so a fix cannot quietly walk back, and the agents rewriting the panel get a
checklist they can run against their own branch.

Fifteen classes: the nine rules across twelve of them, the capture-parking premise, the
cross-file clock-and-seam gate the two arrow columns answer to, and the audit that keeps the
debt list from outliving the debt

``RowWidthDemandTest`` -- rule 1
    A row may not demand more width than the panel is ever going to hand it.  The threshold
    is :data:`MIN_VIEWPORT_W`, measured off a live window rather than typed in, and the
    sharper half of the claim is that the panel must not *hide* that demand: the scroll area
    has to carry it up into the layout, which is the dock floor ``dev5 / arp-ui-floor`` is
    writing under ruling 10.116 (unclaimed here, and :data:`MIN_VIEWPORT_W` is the number it
    has to keep).
``RowLabelLengthTest`` -- rule 2
    ``params.py`` is the one source of row labels, so a length ceiling is a rule and not a
    wish.  The ceiling it enforces is the table's own ``params.LABEL_LIMIT`` -- read from the
    table, never restated here -- plus the pixel half a character count cannot express.
``StructuralAlignmentTest`` -- rule 3
    The name column is one constant wide, or it is not a column.  Checked twice: as source
    text (no per-row literal may set a width) and on live widgets (every row's label starts
    at the same x with the same width).
``HeadingHierarchyTest`` -- rule 4
    A section heading and a sub-section heading must differ by what the widget carries --
    weight, colour, the rule drawn under it -- rather than by a pixel diff.
``NoProseInPanelBodyTest`` -- rule 4bis
    A panel is controls and headings.  10.113 clause one puts the explanation in the
    tooltip, the status bar and the README, and out of the layout.
``TooltipCeilingTest`` -- rule 5
    ``params.HINT_LIMIT`` is 80, every hint obeys it, no hint asks the reader to know a
    parameter key, and no hint spells a token the way the *table* stores it.  The jargon
    vocabulary is read out of ``params.py`` itself -- the caps its own labels print plus its
    two code maps -- so the list cannot go stale against a table that grows a word.
``SquareGeometryTest`` / ``PaletteColourTest`` -- rule 6
    Nothing round, nothing off-palette.  Both read ``theme.build_qss()``, the string the
    application actually installs, and the palette side collects
    ``set(theme.PALETTE.values())`` rather than repeating a list that would drift.
``WheelIgnoringControlTest`` -- rule 6bis
    A control the wheel can step must be built on a class that hands the notch back (10.53).
    Kept as a source sweep so it stays independent of the behavioural cases the same ruling
    asked another owner for.  The subject list is measured: a checkbox is not a control a
    notch can step -- Qt's own default wheel handler ignores it and the class carries no
    wheel-focus bit -- so it is out of the sweep with the evidence on ``EDITABLE``, and
    ``tests/test_ui_docks.py`` walks the live checkbox sites by behaviour.
``NumericColumnTest`` -- rule 7
    One field size, one column.  The numeric widgets are two roles -- a row's single value
    field and a colour row's three axis cells -- so the column is pinned to one shared floor and
    the group to one shared value, and a float row's box must end above the same pixel as a
    colour row's third box.
``PaintedArrowTest`` -- rule 8
    ``QStyleSheetStyle`` stops delegating an arrow the moment a sheet names it, so an arrow
    is either painted by the widget or it is an empty box.  The sheet may not buy one from a
    file either: 10.32 forbids an asset directory.
``TokenDisplayTest`` -- rule 9
    An abbreviation is displayed in caps and stored in lower case, and both halves are
    pinned, because the lower-case spelling is the ``arp`` grammar, the ABI encoding and the
    bytes already inside saved sessions.  Nothing here may be read as a licence to uppercase
    a value.

``CaptureParkingTest`` -- the premise under rules 1, 2, 7 and 8
    Not a review rule but the condition that lets their numbers be quoted at all.  CONTRACT.md
    10.114 forbids a measuring window from mapping on any screen -- the primary is the owner's
    working surface, and this box's two screens differ in density (primary 1.75, secondary 1.0),
    so a gate that measures on one and asserts against a grab from the other is comparing two
    different renders.  The probe arms ``Qt.WA_DontShowOnScreen`` before every ``show()``, carries
    the same application-wide net ``install_never_map`` puts on, records for each window the screen
    it was pointed at, that screen's DPR and whether the platform window came back *mapped*, and
    the gate reads the record instead of trusting the call that asked for the move.  A measurement
    taken from a mapped window is worth 8 px more width than the panel has in the product, so
    finding one reddens the suite rather than feeding a threshold.

``StripClockSeamTest`` -- debt C1, the numbers the panel and ``arp_vector`` share
    Not one of the nine rules but the debt pay-down that followed them: the panel's spin strip
    and the vector field's strip each held a copy of Qt's 400/60 press-and-hold clock, and the
    two composite width formulas depended on an invariant no comment carried.  The clock is
    held twice -- once as a binding read off the source, because a value comparison alone keeps
    passing through a re-hard-coded ``HOLD_MS = 400`` for exactly as long as the two files still
    print the same number (which is how the second clock grew), and once as an equality between
    the bound values -- and the seam is held as arithmetic: ``advanced_render.SPIN_STRIP_W +
    2 * advanced_render._FRAME_W`` must equal ``arp_vector.FIELD_INSET + arp_vector.STRIP_W``
    (17 px), ``ROW_BAND_H - 2 * _FRAME_W`` must equal ``arp_vector.CELL_H``, and the one pixel
    between the two strips' own widths is never asserted away, because it is the seam
    ``test_every_number_box_of_a_role_is_one_size_across_the_panel`` reports rather than spends.

Why the live half runs in a child process
    Most of these rules are claims about laid-out pixels, so they need a real
    ``QApplication``, the real ``windows`` platform plugin (``offscreen`` answers different
    sizes and would make the assertions lie -- measured 2026-12-30 on this box: the same docked
    panel reports a 704 px viewport and a 704 px widest row there against 614 px for both here,
    because the plugin loads an empty font database) and the real ``QStyleSheetStyle``.  This
    module deliberately never imports the binding itself: contract 7 keeps Qt inside the ui layer,
    ``tests/test_static_checks.py`` enforces that with an enumerated whitelist this file is
    not on and may not add itself to, and the same ruling keeps ``tools/**`` out of the self
    test path.  So one child boots Qt once, walks the panel twice and prints one JSON
    document -- which is also what makes this suite far cheaper than the screenshot
    instrument whose numbers it mirrors.  The child sets the platform variable inside its own
    process and nowhere else: an ambient ``QT_QPA_PLATFORM=windows`` in the shell would override
    every suite's ``setdefault("offscreen")`` and map a real window per test, and that is what
    ended the two previous runs of this fleet.  Nothing it shows maps either -- see
    ``CaptureParkingTest``.

``KNOWN_PENDING``
    The panel is being rewritten right now by other owners, so a guard that went red on
    today's main would be noise rather than a report.  Every case this tree still owes is
    parked in one allow-list below, each entry naming its gate, the offender key the gate
    prints, the owner slot whose change closes it, the contract number that makes it a
    requirement, and the measurement it came from.  A parked finding does not read as a pass:
    :meth:`_Guard.check` keeps the full assertion, fails on any *unparked* offender, and hands a
    parked one to ``harness.skip_blocked``, so the run's own blocked-tests table lists the case
    with its owner and ruling (CONTRACT.md 10.23: a gate that is not being fed is not a gate
    that passed).  ``PendingAllowListTest`` closes the other end: an entry whose defect has been
    fixed stays in the list only long enough to fail, because a stale row would turn a gate that
    now runs into one that skips.  The list is the work order, and this suite is honest only for
    as long as the list is exactly the debt.
"""

from __future__ import annotations

import ast
import collections
import json
import os
import re
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for _entry in (ROOT, HERE):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import harness  # noqa: E402  (skip_blocked: the run's own blocked-tests ledger, contract 9.4)
from atreeviewer.ui import theme  # noqa: E402  (Qt-free at module scope: build_qss is text)

UI_DIR = os.path.join(ROOT, "atreeviewer", "ui")
PANEL_PATH = os.path.join(UI_DIR, "advanced_render.py")
ICONS_PATH = os.path.join(UI_DIR, "icons.py")
README_PATH = os.path.join(ROOT, "README.md")

#: The width the Advanced Render viewport is handed at the app's real usable minimum.
#:
#: Measured 2026-12-30 on this desktop (Windows 10.0.22631, PySide6 6.11.2, Qt 6.11.2, the
#: ``windows`` plugin inside the probe child, style QStyleSheetStyle, Segoe UI 12 px from the
#: sheet) with the window shown per CONTRACT.md 10.114 -- armed ``WA_DontShowOnScreen`` first, so the
#: platform window reports ``mapped False`` and carries no frame at all -- then parked on the
#: secondary ``DELL U2412M`` (DPR 1.0): a ``MainWindow`` with all four tabs mounted in the shipped
#: arrangement squeezes down to an 828 px window, the Advanced Render dock holds 468 px of it, the
#: scroll area carries a 444 px floor (the body's own 432 plus the 12 px vertical bar it promises and
#: the 2 px frame), and the viewport that survives that chrome is 432 px -- which is also the demand
#: of the widest row.  That number is this constant.  It is a ceiling, not an aspiration: a row
#: asking for more than 432 either clips or widens the whole window, and those are the same defect
#: with the complaint moved to the frame.
#:
#: Re-anchored twice the same day, and the two anchors moved in opposite directions.  The first
#: reading came from a window that had been shown and then moved, so it went through an 8 px Windows
#: frame; the parked-and-unmapped re-run gave a 743 px window, a 650 px dock, a 626 px floor and a
#: 614 px viewport, all four of them set by ``light.dir`` -- three prefixed buttoned boxes plus a
#: 148 px label, the widest line on the panel.  The vector rows then became one composite each and
#: the panel learned to state its own floor (CONTRACT.md 10.116), and the dock half fell to 468 px
#: while the *window* half rose to 828: the ARP panel is no longer what the frame is paying for, and
#: a guard that still asserted 743 would be asking the panel to cost less than the other three panes
#: allow.  :meth:`RowWidthDemandTest.test_the_window_cannot_be_narrowed_to_a_width_where_a_row_would_be_cut`
#: is where that trade is asserted, and the dock's own demand is still the one this constant pins.
#:
#: What did not move is the chrome: a bare panel handed W px now gets ``W - 36`` of viewport (24 px
#: of panel margins plus the theme's 12 px scrollbar), the same 36 the framed run contradicted with
#: its 28.  :data:`VIEWPORT_CHROME_W` pins the arithmetic and ``CaptureParkingTest`` refuses a
#: measurement taken from a mapped window.
#:
#: Screen-invariance, checked because 10.114 makes a moved measurement and a changed panel look
#: alike: the same ``MainWindow`` squeezed to its own minimum was measured on the primary
#: ``DELL P2725QE`` (DPR 1.75) and then parked on the secondary ``DELL U2412M`` (DPR 1.0).  All the
#: logical numbers came back identical -- window 828, window minimum hint 828, dock 468, dock minimum
#: hint 468, scroll floor 444, scroll minimum hint 24, viewport 432, body minimum hint 432,
#: ``ROW_LABEL_W`` 150, 50 rows, 11 headings -- as did the painted field widths (the value field and
#: the vector group both ending at 407 px, the reset column at 432 px) and the tooltip census.
#: Logical numbers are density-free here; what the screen changed was only the record's honesty.
MIN_VIEWPORT_W = 432
#: Chrome a bare ``AdvancedRenderTab`` spends per panel width: 24 px of layout margins plus the
#: 12 px vertical scrollbar the theme reserves.  Measured 2026-12-30 on the unmapped instrument at
#: three widths -- 300 -> 264, 360 -> 324, 420 -> 384 -- and the same 36 came back under the
#: ``offscreen`` plugin at all three, so it is a property of the panel rather than of the monitor
#: or of the platform.  The framed capture this replaced reported 28, which was the window frame
#: leaking into the client area -- an artifact, and the reason this constant is asserted rather
#: than assumed.
VIEWPORT_CHROME_W = 36
#: The window's measured minimum at the same moment, kept so a failure can say what the
#: panel costs the frame instead of leaving the reader to rebuild the arithmetic.  743 px while the
#: vector row was the widest line on the panel; 828 px once the vector rows became composites and the
#: ARP dock stopped being what the frame pays for, with the other three panes setting the floor.
MIN_WINDOW_W = 828
#: The character ceiling a row's name may spend.  The ceiling has ONE home, and it is not here:
#: ``params.LABEL_LIMIT`` is what the table declares and what
#: ``tests/test_advrender_params.py`` pins to the master row's own length, so this file reads it
#: rather than restating it.  An earlier revision of this guard carried its own number (17, the
#: longest label the copy pass left behind) and parked the master row as debt for it -- which put
#: the guard in front of a decision the product had already made and measured: ``enable`` reads
#: "Enable Advanced Render" at 22 characters, the row that sets ``params.LABEL_LIMIT``, and its
#: advance is 131 px inside the ``advanced_render.ROW_LABEL_W`` name column, so nothing clips.
#: A second ceiling in a test
#: file is the same fault rule 3 bans for a width: two authorities, one column.  What this file
#: guards instead is the consequence that a ceiling cannot express -- that every label the panel
#: prints still fits the column in pixels, and that the table's own ceiling is still being obeyed.
#: Measured 2026-12-30 over the 50 rows: 4 to 22 characters (``Size`` shortest,
#: ``Ambient Intensity`` the longest that is not the master switch), widest advance 131 px.
def _label_limit():
    return _arp_params().LABEL_LIMIT

#: A panel body is controls and headings (10.113 clause one), so the number of prose
#: paragraphs it may stack under the rows is zero.  The two computed summary lines are not
#: exempted either: they are the same failure with a generator behind them, and an
#: allow-list with a hole the size of the complaint is not a gate.
PROSE_LABEL_LIMIT = 0
#: ``border-radius`` declarations in the installed sheet, counted 2026-12-30 over
#: ``theme.build_qss()`` -- all of them ``0``, which is what ``theme.UNIVERSAL`` promises and
#: what ``theme._assert_square`` refuses to ship otherwise.  Asserted as a floor because a
#: sheet that gains a rule gains a declaration: the count proves the guard is reading a sheet
#: with something in it rather than passing vacuously over an empty one.
RADIUS_DECLARATIONS = 52
#: The narrowest floor a numeric field may be given.  Measured 2026-12-30: the panel's
#: ``_ARPSpinBox`` widgets -- the field class the merged tree replaces with ``_ARPField`` --
#: all report ``minimumWidth() == 0`` and are then painted between
#: 110 and 144 px wide depending on how many decimals the row asks for, so "one size" is not
#: a claim about today -- it is a claim about a floor.  96 sits below every box the panel
#: draws now and above the width at which ``-16.000`` stops fitting, so it cannot be met by
#: shrinking the fields into each other.
SPIN_MIN_W = 96
#: Panel widths the review was shot at: narrower than the panel wants, the width it was drawn
#: at in the report, and a generous dock.  Used for the reachability half of rule 1.
CRAMPED_WIDTHS = (300, 360, 420)
#: Offset from the parked screen's own origin, mirrored from ``tools/arp_ui_shot.py`` so this
#: suite and the screenshot instrument drop their windows in the same place.  CONTRACT.md
#: 10.114 rule 2: a left-hand secondary has a negative ``x`` and that is the correct value, so
#: the origin is never clamped to zero; the margin keeps the title bar on the screen for the
#: ``--allow-map`` session.  ``CaptureParkingTest`` pins this against the shipped tool rather
#: than trusting the copy.
PARK_MARGIN = 24
#: Seconds one Qt child is allowed before the suite calls it dead.  A full probe costs about
#: 2 s on this box, so this is a wall rather than a budget.
PROBE_TIMEOUT_S = 180

#: One owed case, in the shape CONTRACT.md 10.23 asks for: the gate that finds it, the key it
#: prints, the slot whose change closes it, the ruling that makes it owed, and the measurement it
#: came from.  ``owner`` and ``contract`` reach the run's blocked-tests table through
#: ``harness.skip_blocked``, so a parked case is listed as a debt in the summary instead of
#: reading as a pass.
Pending = collections.namedtuple("Pending", "gate key owner contract why")

#: Everything today's main still owes, one row per owed thing, keyed by the string the gate
#: that finds it prints.  Keys deliberately carry no line number: a fix that shifts a call by
#: six lines must not both unpark and stale an entry.  Delete a row when the code lands --
#: ``PendingAllowListTest`` fails on an entry that no longer has a defect behind it, so this
#: list cannot quietly become a permanent exemption, and it cannot grow without naming an
#: owner.
KNOWN_PENDING = ()

# The ledger is empty as of 2026-12-30, and the emptiness is earned rather than assumed:
# the last two rows parked this gate's checkbox keys, and both were retired by measurement
# in the same change that deleted them -- a notch over a bare QCheckBox resolves to Qt's
# own default wheel handler, comes back unaccepted and moves neither the state nor the
# caret (the evidence sits on :data:`EDITABLE`), so the rule has no checkbox subject to
# park.  ``PendingAllowListTest`` guards the empty state too: an empty ledger must measure
# zero offenders on the live tree, and a row nothing is failing any more still turns the
# stale check red.  There is deliberately no second list of gate names here: the only
# registry is KNOWN_PENDING above, and that same test cross-checks its gate names against
# the assertions that actually call them, its owners against the round-3 fleet table and
# its contract numbers against the rulings that exist in ``docs/CONTRACT.md``.


def _arp_params():
    """The parameter table, reached on call the way the panel reaches it (contract 7)."""
    from atreeviewer.render.advrender import params as module
    return module


def _read(path: str) -> str:
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def _tree(path: str) -> ast.Module:
    return ast.parse(_read(path), filename=path)


# ---------------------------------------------------------------------------
# the live panel, measured once in one child process
# ---------------------------------------------------------------------------

#: Markers, so a stray Qt warning on the child's stdout cannot be parsed as the payload.
BEGIN = "@@ATREEVIEWER_ARP_UI_PROBE_BEGIN@@"
END = "@@ATREEVIEWER_ARP_UI_PROBE_END@@"

#: One ``QApplication``, one shipped window, one bare panel per cramped width, one JSON
#: document.  The child imports product modules only (which contract 7 allows) and never
#: reaches into ``tools/**``, and it writes no file: it reads the shipped widgets and prints
#: what they measured.
#:
#: Every top-level it shows is parked on a non-primary screen first (CONTRACT.md 10.114), and
#: the payload records which screen that was and that screen's ``devicePixelRatio``, because a
#: record without the density half cannot tell a panel that changed from a panel that moved.
#: ``tools/arp_ui_shot.py`` already owns ``park_on_secondary``, but the boundary above is what
#: keeps this suite from importing it, so the child carries its own copy of the rule's two
#: parts and ``CaptureParkingTest`` pins that copy against the shipped instrument -- a drift
#: there must turn this suite red rather than quietly move the window back over the desk.
_PROBE_SOURCE = '''
from __future__ import annotations
import json, os, re, sys

root = os.environ.get("ATREEVIEWER_REPO_ROOT") or os.getcwd()
if root not in sys.path:
    sys.path.insert(0, root)
platform = os.environ.get("ATREEVIEWER_ARP_PROBE_PLATFORM", "windows")
os.environ["QT_QPA_PLATFORM"] = platform

out = {"errors": [], "geometry_trusted": platform == "windows"}

def note(what, exc):
    out["errors"].append("%s: %s: %s" % (what, type(exc).__name__, exc))

try:
    from PySide6 import QtCore, QtGui
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication, QComboBox, QFrame, QLabel, QWidget
    from atreeviewer.ui import advanced_render as ar
    from atreeviewer.ui import arp_sections, theme
    from atreeviewer.ui.facade import FakeController
    from atreeviewer.ui.main_window import MainWindow
except Exception as exc:  # the binding is not installed, or this tree will not import
    out["errors"].append("import: %s: %s" % (type(exc).__name__, exc))
    out["unavailable"] = True
else:
    out["unavailable"] = False

if not out["unavailable"]:
    app = QApplication.instance() or QApplication([])
    # ---- the never-map net, first thing after the application exists (10.114) ----
    class _NeverMap(QtCore.QObject):
        """Application filter that arms WA_DontShowOnScreen on any top-level caught showing.

        The child measures on the ``windows`` plugin, so a bare ``show()`` here maps a real
        window over the owner's desk for one frame.  ``show_parked`` below arms every window it
        is given, but a probe is judged by what it cannot forget: this catches the show the next
        edit adds and counts it, and ``out["never_map_caught"]`` reports the count so a run that
        needed the backstop says so instead of flashing quietly.
        """
        def __init__(self):
            super().__init__()
            self.caught = 0

        def eventFilter(self, obj, event):
            if event.type() != QtCore.QEvent.Show:
                return False
            widget = obj if isinstance(obj, QWidget) else None
            if widget is None or widget.isWindow():
                window = widget
            else:
                window = widget.window()
            if window is None or window.testAttribute(QtCore.Qt.WA_DontShowOnScreen):
                return False
            window.setAttribute(QtCore.Qt.WA_DontShowOnScreen, True)
            self.caught += 1
            return False

    never_map = _NeverMap()
    app.installEventFilter(never_map)
    # Without a Python owner the filter is collected and Qt keeps a dangling receiver.
    app._arp_never_map_guard = never_map
    out["qss_bytes"] = len(theme.apply_theme(app) or "")
    out["platform"] = str(app.platformName())
    out["style"] = str(app.style().metaObject().className())
    # The density the numbers were NOT taken at, kept beside the one they were: 10.114 says a
    # record without its DPR cannot tell a panel that changed from a panel that moved.
    out["primary_dpr"] = float(app.primaryScreen().devicePixelRatio())
    out["primary_screen"] = str(app.primaryScreen().name() or "?")

    # ---- the 10.114 showing, carried here because tests/ may not import tools/ ----
    def capture_screen():
        """The screen a measurement belongs on: any secondary beats the primary."""
        screens = list(QtGui.QGuiApplication.screens())
        primary = QtGui.QGuiApplication.primaryScreen()
        others = [s for s in screens if s is not primary]
        chosen = others[0] if others else primary
        if chosen is None:
            return None, "none", False
        name = str(chosen.name() or "?")
        if others:
            return chosen, "secondary " + name, True
        return chosen, "primary " + name + " (no secondary screen)", False

    def park(widget):
        """Show a top-level so that it maps on NO screen, and record where it was pointed.

        Three steps in this order, and the order is the whole rule: arm
        ``Qt.WA_DontShowOnScreen`` *before* ``show()`` -- a window moved after it was shown has
        already stamped one frame on the primary screen, which is the bug that ended two runs of
        this fleet -- then place it at the chosen screen's own origin (a left-hand secondary has a
        negative ``x`` and Qt honours it, so the origin is never clamped to zero), then after the
        show point the platform window at that screen, because that is where its device pixel
        ratio comes from.

        The record is read back off the handle, not from the calls that asked for it, and it
        carries ``mapped``: an unmapped top-level has no window frame, which is what the width
        thresholds below are stated in.  ``CaptureParkingTest`` fails a run whose window came back
        mapped instead of quoting its numbers.
        """
        record = {"note": "none", "screen": "", "dpr": 0.0, "secondary": False,
                  "armed": False, "mapped": None, "handle": False}
        try:
            chosen, record["note"], record["secondary"] = capture_screen()
            if chosen is None:
                return record
            record["screen"] = str(chosen.name() or "?")
            record["dpr"] = float(chosen.devicePixelRatio())
            widget.setAttribute(QtCore.Qt.WA_DontShowOnScreen, True)
            record["armed"] = bool(widget.testAttribute(QtCore.Qt.WA_DontShowOnScreen))
            geo = chosen.geometry()
            widget.move(int(geo.x()) + __PARK_MARGIN__, int(geo.y()) + __PARK_MARGIN__)
            widget.show()
            for _ in range(12):
                app.processEvents()
            handle = widget.windowHandle()
            if handle is not None:
                handle.setScreen(chosen)
                for _ in range(4):
                    app.processEvents()
                record["handle"] = True
                record["mapped"] = bool(handle.isVisible())
                landed = handle.screen()
                if landed is not None:
                    record["actual_screen"] = str(landed.name() or "?")
                    record["actual_dpr"] = float(landed.devicePixelRatio())
        except Exception as exc:
            note("park", exc)
        return record

    out["screens"] = [{"name": str(s.name() or "?"),
                       "dpr": float(s.devicePixelRatio()),
                       "geometry": [int(v) for v in (s.geometry().x(), s.geometry().y(),
                                                     s.geometry().width(),
                                                     s.geometry().height())],
                       "primary": s is QtGui.QGuiApplication.primaryScreen()}
                      for s in QtGui.QGuiApplication.screens()]
    out["parks"] = []

    def pump(times):
        for _ in range(times):
            app.processEvents()

    def box(widget):
        parent = widget.parentWidget()
        siblings = []
        if parent is not None:
            # The arrow strip of a vector field is not a paint pass on the cells; it is its own
            # widget beside them, so which class sits next to a box is part of what that box shows.
            siblings = sorted({str(child.metaObject().className())
                               for child in parent.children()
                               if isinstance(child, QWidget) and child is not widget})
        return {"x": int(widget.x()), "w": int(widget.width()),
                "minw": int(widget.minimumWidth()),
                "maxw": int(widget.maximumWidth()),
                "hint": int(widget.minimumSizeHint().width()),
                "cls": str(widget.metaObject().className()),
                "parent": str(parent.metaObject().className()) if parent is not None else "",
                "siblings": siblings}

    def row_box(widget, host):
        """``box`` plus ``rx``: the widget's left edge measured from its row, not from its parent.

        A float row's field is a direct child of the row while a colour row's third axis cell sits
        one level deeper inside the vector composite, so a parent-local ``x()`` compares a cell
        against a field only by accident.  Summing the offsets up to the row is what turns "the
        last numeric field ends on one pixel" into a claim about the panel rather than about how
        deep the widget tree happens to be.
        """
        out = box(widget)
        offset = out["x"]
        parent = widget.parentWidget()
        guard = 0
        while parent is not None and parent is not host and guard < 12:
            offset += int(parent.x())
            parent = parent.parentWidget()
            guard += 1
        out["rx"] = int(offset)
        out["depth"] = guard
        return out

    def row_map(tab):
        """Per parameter: the row's own demand and the box of every control it holds."""
        rows = {}
        for key in list(getattr(tab, "_order", []) or []):
            row = tab._rows.get(key)
            host = getattr(row, "host", None)
            if host is None:
                continue
            textw = 0
            if getattr(row, "name_label", None) is not None:
                textw = int(row.name_label.fontMetrics().horizontalAdvance(
                    str(row.name_label.text() or "")))
            entry = {"demand": int(host.minimumSizeHint().width()), "row": box(host),
                     "label_px": textw,
                     "kind": str(getattr(getattr(row, "spec", None), "kind", "")),
                     "label": str(getattr(getattr(row, "spec", None), "label", "")),
                     "controls": {}}
            for slot in ("name_label", "check", "slider", "spin", "combo", "swatch", "reset",
                         "field"):
                widget = getattr(row, slot, None)
                if widget is not None:
                    entry["controls"][slot] = row_box(widget, host)
            for index, widget in enumerate(list(getattr(row, "axes", None) or [])[:3]):
                entry["controls"]["axis%d" % index] = row_box(widget, host)
            rows[key] = entry
        return rows

    def accent_bar(widget):
        """Whether a heading strip paints the accent bar down its own left edge.

        A painted mark has no attribute, so the only evidence that one landed is a grab of the
        widget that draws it -- the rule CONTRACT.md 10.44 already sets for the spin arrow and the
        swatch, applied here to the heading.  Column zero is the bar and nothing else: the chevron
        starts at ``BAR_W + MARK_EDGE``, so a sub-section cannot light this column by accident and
        an accent on both levels cannot hide behind one measurement.
        """
        try:
            if widget.width() <= 0 or widget.height() <= 0:
                note("accent bar probe", Exception("the heading was never laid out"))
                return None
            image = widget.grab().toImage().convertToFormat(QtGui.QImage.Format_ARGB32)
            ink = QtGui.QColor(theme.PALETTE["accent"]).rgb()
            for y in range(1, max(1, image.height() - 1)):
                if image.pixel(0, y) == ink:
                    return True
            return False
        except Exception as exc:
            note("accent bar probe", exc)
            return None

    def heading_record(widget):
        """One heading line as the shipped widget reports it, not as a style sheet said.

        The fold pass replaced the styled ``QLabel`` headings with
        :class:`atreeviewer.ui.arp_sections.SectionHeader`, a ``QWidget`` that draws its own title,
        chevron and bar.  Both of the doors this probe used to read a heading through are gone with
        them -- there is no ``color:`` in a style sheet to search and no ``arpRule_`` frame under the
        label -- so the weight comes from ``title_font``, the ink from the palette entry the widget's
        own level maps to, and the bar from a grab.  A heading that reverts to a bare ``QLabel``
        answers none of that and lands as an empty list, which is the loud failure, not a silent one.
        """
        level = str(widget.level() or "")
        ink_key = arp_sections.TITLE_INK.get(level, "")
        return {"name": str(widget.objectName() or ""), "text": str(widget.title() or ""),
                "level": level, "bold": bool(widget.title_font().bold()),
                "colour": str(theme.PALETTE.get(ink_key, "") or ""),
                "bar": accent_bar(widget), "visible": bool(widget.isVisible())}

    def panel_shape(tab, rows):
        """Headings, prose, combos, tooltips: what the built panel says about itself."""
        shape = {"headings": [], "rules": 0, "prose": [], "combos": [], "tooltips": []}
        row_hosts = set()
        for key in list(getattr(tab, "_order", []) or []):
            row = tab._rows.get(key)
            if row is not None and row.host is not None:
                row_hosts.add(id(row.host))
        try:
            for widget in tab.host.findChildren(QWidget):
                if not str(widget.objectName() or "").startswith("arpHeading_"):
                    continue
                try:
                    shape["headings"].append(heading_record(widget))
                except Exception as exc:  # a heading that answers none of the above
                    note("heading record " + str(widget.objectName()), exc)
        except Exception as exc:
            note("heading scan", exc)
        for label in tab.host.findChildren(QLabel):
            text = str(label.text() or "")
            name = str(label.objectName() or "")
            if name.startswith("arpHeading_"):
                continue  # counted above, where the widget that paints it can be asked
            if not text.strip() or not label.isVisible():
                continue
            if id(label.parent()) in row_hosts:
                continue  # a row's own name column is a label and not a paragraph
            shape["prose"].append({"name": name, "text": text, "length": len(text)})
        shape["rules"] = len([f for f in tab.host.findChildren(QFrame)
                              if str(f.objectName() or "").startswith("arpRule_")])
        for combo in tab.host.findChildren(QComboBox):
            shape["combos"].append({
                "name": str(combo.objectName() or ""),
                "cls": str(combo.metaObject().className()),
                "texts": [str(combo.itemText(i)) for i in range(combo.count())],
                "datas": [str(combo.itemData(i)) for i in range(combo.count())]})
        for widget in tab.host.findChildren(QWidget):
            tip = str(widget.toolTip() or "")
            if tip:
                shape["tooltips"].append({"name": str(widget.objectName() or ""),
                                          "cls": str(widget.metaObject().className()),
                                          "length": len(tip)})
        return shape

    # ---- the shipped window, squeezed to the smallest size it accepts --------------
    window = None
    try:
        settings = QSettings("ATreeViewerArpUiProbe", "run")
        settings.clear()
        settings.sync()
        window = MainWindow(controller=FakeController(0), settings=settings,
                            restore_layout=False)
        for kind in ("hierarchy", "viewport", "material", "advanced_render"):
            window.add_tab(kind)
        pump(12)
        window.resize(1280, 800)
        parked = park(window)          # armed, moved and shown inside: never mapped
        parked["what"] = "window"
        parked["pos"] = [int(window.x()), int(window.y())]
        out["parks"].append(parked)
        window.resize(1, 1)
        pump(12)
        tab = window.advanced_render_tab()
        panel = window.docks.panel(window._tabs.get("advanced_render"))
        rows = row_map(tab)
        shape = panel_shape(tab, rows)
        out["live"] = {
            "window_width": int(window.width()),
            "window_minimum_hint": int(window.minimumSizeHint().width()),
            "dock_minimum_hint": int(panel.minimumSizeHint().width()),
            "dock_width": int(panel.width()),
            "tab_minimum_hint": int(tab.minimumSizeHint().width()),
            "scroll_minimum_width": int(tab.scroll.minimumWidth()),
            "scroll_minimum_hint": int(tab.scroll.minimumSizeHint().width()),
            "viewport_width": int(tab.scroll.viewport().width()),
            "body_minimum_hint": int(tab.host.minimumSizeHint().width()),
            # Where the window actually ended up, read back off the handle rather than from the
            # move() that asked for it: 10.114 rule 3 records the screen and its DPR together,
            # and the intent is not the record.
            "actual_screen": (str(window.windowHandle().screen().name())
                              if window.windowHandle() and window.windowHandle().screen()
                              else ""),
            "actual_dpr": (float(window.windowHandle().screen().devicePixelRatio())
                           if window.windowHandle() and window.windowHandle().screen() else 0.0),
            # Read at the same instant as every width above, not at the show: 10.114 says a
            # capture from a mapped window is invalid, and the frame it adds is 8 px of width
            # that no docked panel has.
            "mapped": (bool(window.windowHandle().isVisible())
                       if window.windowHandle() is not None else None),
            "pos": [int(window.x()), int(window.y())],
            "fits_panel_only": sorted(
                k for k, r in rows.items()
                if int(tab.scroll.viewport().width()) < r["demand"] <= int(panel.width())),
        }
        out["rows"] = rows
        out["headings"] = shape["headings"]
        out["rules"] = shape["rules"]
        out["prose"] = shape["prose"]
        out["combos"] = shape["combos"]
        out["tooltips"] = shape["tooltips"]
        out["label_width_constant"] = int(getattr(ar, "ROW_LABEL_W", 0))
    except Exception as exc:
        note("window", exc)
    finally:
        if window is not None:
            window.close()
            window.deleteLater()
            pump(4)

    # ---- a bare tab at the review's widths, where a cut row used to be silent ----------
    try:
        cramped = {}
        for width in __CRAMPED_WIDTHS__:
            tab = ar.AdvancedRenderTab(controller=None)
            tab.resize(width, 780)
            parked = park(tab)         # armed, moved and shown inside: never mapped
            parked["what"] = "cramped-%d" % width
            parked["pos"] = [int(tab.x()), int(tab.y())]
            parked["asked_width"] = int(width)
            parked["actual_width"] = int(tab.width())
            out["parks"].append(parked)
            viewport = int(tab.scroll.viewport().width())
            rows = row_map(tab)
            cramped[str(width)] = {
                "viewport": viewport,
                "asked_width": int(width),
                "actual_width": int(tab.width()),
                "row_floor": int(getattr(tab, "row_floor_width", lambda: 0)()),
                "screen": parked["screen"],
                "mapped": parked["mapped"],
                "armed": parked["armed"],
                "chrome": int(tab.width()) - viewport,
                "tab_minimum_hint": int(tab.minimumSizeHint().width()),
                "max_demand": max([r["demand"] for r in rows.values()] or [0]),
                "over_viewport": sorted(k for k, r in rows.items()
                                        if r["demand"] > viewport),
                "clipped_right": sorted(k for k, r in rows.items()
                                         if r["row"]["x"] + r["row"]["w"] > viewport + 1),
                "fits_panel_only": sorted(k for k, r in rows.items()
                                          if r["demand"] <= width and r["demand"] > viewport),
            }
            tab.hide()
            tab.deleteLater()
            pump(3)
        out["cramped"] = cramped
    except Exception as exc:
        note("cramped", exc)

if not out["unavailable"]:
    # How many windows tried to map before the net caught them.  The honest reading of a clean
    # probe is 0: every top-level here is armed by park() before its show.
    out["never_map_caught"] = int(never_map.caught)

print("@@ATREEVIEWER_ARP_UI_PROBE_BEGIN@@")
print(json.dumps(out))
print("@@ATREEVIEWER_ARP_UI_PROBE_END@@")
'''.replace("__CRAMPED_WIDTHS__", repr(CRAMPED_WIDTHS)).replace(
    "__PARK_MARGIN__", repr(PARK_MARGIN))

_LIVE_CACHE = []  # type: list


def _run_probe(platform: str):
    """One child, one panel, the payload as a dict -- or ``(None, reason)``."""
    env = dict(os.environ)
    env["PYTHONPATH"] = ROOT + os.pathsep + env.get("PYTHONPATH", "")
    env["ATREEVIEWER_REPO_ROOT"] = ROOT
    env["ATREEVIEWER_ARP_PROBE_PLATFORM"] = platform
    env.pop("QT_QPA_PLATFORM", None)
    try:
        proc = subprocess.run([sys.executable, "-c", _PROBE_SOURCE],
                              capture_output=True, text=True, env=env,
                              timeout=PROBE_TIMEOUT_S, cwd=ROOT)
    except Exception as exc:  # no interpreter, a timeout, an OS that will not spawn
        return None, "%s launching the Qt probe child (%s)" % (type(exc).__name__, exc)
    text = proc.stdout or ""
    if BEGIN not in text or END not in text:
        return None, ("the Qt probe child printed no payload (exit %d): %s"
                      % (proc.returncode, (proc.stderr or text or "")[-400:].strip()))
    blob = text[text.index(BEGIN) + len(BEGIN):text.index(END)].strip()
    try:
        payload = json.loads(blob)
    except ValueError as exc:
        return None, "the Qt probe child printed unreadable JSON: %s" % exc
    if payload.get("errors"):
        return None, "the Qt probe child could not measure the panel: %s" % "; ".join(
            str(item) for item in payload["errors"])
    return payload, None


def _live():
    """The measured panel, trying the shipped platform first and the headless one second.

    Memoised for the whole module: the geometry rules and the structural rules describe the
    same built panel, and booting Qt twice to read it would cost the tier for nothing.
    """
    if _LIVE_CACHE:
        return _LIVE_CACHE[0]
    best = (None, "no Qt platform could be started")
    for platform in ("windows", "offscreen"):
        payload, error = _run_probe(platform)
        if payload is not None:
            best = (payload, None)
            break
        best = (None, error or best[1])
    _LIVE_CACHE.append(best)
    return best


# ---------------------------------------------------------------------------
# the gates, as functions a test and the allow-list audit can both call
# ---------------------------------------------------------------------------

#: Controls a wheel notch can actually change.  A slider is the worst of them: one notch
#: moves the value, and the ARP row writes it to the session straight away.
#:
#: ``QCheckBox`` was measured out of this list, not dropped from it.  A notch over a bare
#: checkbox resolves to Qt's own default wheel handler -- ``type(QCheckBox).wheelEvent``
#: qualnames ``QWidget.wheelEvent``, whose behaviour is ``ignore()`` -- and comes back
#: unaccepted, which is Qt's condition for handing the notch to the parent scroll chain,
#: so the state never moves: measured 2026-12-30 (PySide6 6.11.2, ``windows`` platform),
#: three notches at the centre of each of the ten live checkboxes (nine ARP bool rows and
#: the material editor's two-sided switch) left every ``isChecked()`` where it was, emitted
#: no change signal and took no focus, and the same delivery stepped a bare
#: ``QDoubleSpinBox`` 0.5 -> 3.5, so the delivery itself is not the reason.  The focus half
#: of the wheel door is absent here too: the class is born ``Qt.StrongFocus`` (focusPolicy
#: 11; the combo box and the spin box are born 15, ``Qt.WheelFocus``, wheel bit 4), so a
#: hover cannot move the caret onto it either.  The wheel-door construction exists to add
#: to classes whose Qt default answers the notch; a checkbox has nothing to answer with.
#: The behavioural half stays guarded where it already ran: ``tests/test_ui_docks.py``
#: walks the live tree of three panels and refuses any editable widget whose wheel resolves
#: to one of Qt's stepping handlers, checkboxes included, so a Qt upgrade that ever teaches
#: the checkbox to answer goes red there.
EDITABLE = ("QSlider", "QComboBox", "QSpinBox", "QDoubleSpinBox")


def _ui_files():
    return sorted(os.path.join(UI_DIR, entry) for entry in os.listdir(UI_DIR)
                  if entry.endswith(".py"))


def _call_name(node: ast.Call) -> str:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _wheel_sites():
    """Every editable control built outside a class that overrides ``wheelEvent``.

    ``QComboBox.__init__(self, parent)`` inside a subclass is deliberately not a site: its
    call name is ``__init__``, and the class that owns it already handles the notch, which is
    exactly how the shipped wheel-safe wrappers (``_ARPSlider``, ``_ARPField`` and
    ``_ARPCell``, the material editor's ``_SpinBox`` and ``_ComboBox``, and the shared
    ``icons.ThemedComboBox`` / ``icons.ThemedDoubleSpinBox``) are written.  ``QCheckBox`` is
    not a subject of this sweep at all: a notch over one resolves to Qt's own default wheel
    handler and comes back unaccepted, so the class carries no door to omit -- the evidence
    sits on :data:`EDITABLE`, and the behavioural half is walked by ``tests/test_ui_docks.py``.
    """
    sites = []
    for path in _ui_files():
        relative = "atreeviewer/ui/" + os.path.basename(path)
        try:
            tree = _tree(path)
        except (SyntaxError, ValueError):
            continue
        wheel_classes = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                names = {child.name for child in node.body
                         if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))}
                if "wheelEvent" in names:
                    wheel_classes.add(node)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = _call_name(node)
            if name not in EDITABLE:
                continue
            if any(owner.lineno <= node.lineno <= owner.end_lineno for owner in wheel_classes):
                continue
            sites.append({"key": "%s:%s" % (relative, name), "line": node.lineno,
                          "name": name, "file": relative})
    return sites


def _wheel_offenders():
    return set(site["key"] for site in _wheel_sites())


def _width_literals():
    """Width-setting calls in the panel file handed a hard-coded number."""
    tree = _tree(PANEL_PATH)
    setters = ("setFixedWidth", "setMinimumWidth", "setMaximumWidth")
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr not in setters or not node.args:
            continue
        arg = node.args[0]
        # A number written at the call site is what is banned; a name, an attribute or an
        # expression is a value that came from somewhere the row shares with the rest.
        if isinstance(arg, ast.Constant) and isinstance(arg.value, (int, float)):
            found.append("%d: %s(%r)" % (node.lineno, node.func.attr, arg.value))
    return found


def _spin_arrow_painting():
    """Which spin classes exist under ``atreeviewer/ui``, and which of them paint -- by descent.

    Two different questions, because the tree answered them differently twice in one day:
    ``icons.ThemedDoubleSpinBox`` was added with a ``paintEvent`` for exactly this defect, and
    no product panel constructs it -- measured 2026-12-30, every one of the 40 numeric fields on
    the defect-era panel was still an ``_ARPSpinBox``, which overrides ``wheelEvent``
    and nothing else; the merged tree names those roles ``_ARPField`` and ``_ARPCell`` instead.
    A guard that only asked the first question would have gone green on the
    commit that did not fix the panel.

    The second question has to be answered over the class *graph* rather than over each class body:
    the fix in flight is a panel-local field that derives from the painted class without adding a
    ``paintEvent`` of its own, and a name-level test would call that routed-by-inheritance widget
    unpainted and stay red after the work landed.  Bases are read from both ``Name`` and
    ``Attribute`` forms, because ``class _ARPField(icons.ThemedDoubleSpinBox)`` is how that call
    is written.
    """
    classes = {}  # name -> [bases, paints_here, draws_the_arrow_pair_here]
    for path in _ui_files():
        try:
            tree = _tree(path)
        except (SyntaxError, ValueError):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            bases = {base.id for base in node.bases if isinstance(base, ast.Name)}
            bases |= {base.attr for base in node.bases if isinstance(base, ast.Attribute)}
            paints = any(isinstance(child, ast.FunctionDef) and child.name == "paintEvent"
                         for child in node.body)
            # A composite that holds three bare cells can paint the pair once across all of them,
            # which is the only reason a vector row fits its dock at all; the call site is the
            # evidence, and it belongs to the widget that makes it, not to the cells.
            draws = any(isinstance(child, ast.Call)
                        and getattr(child.func, "id", getattr(child.func, "attr", ""))
                        == "paint_spin_arrows"
                        for child in ast.walk(node))
            seen = classes.setdefault(node.name, [set(), False, False])
            seen[0] |= bases
            seen[1] = seen[1] or paints
            seen[2] = seen[2] or draws
    spin_roots = {"QSpinBox", "QDoubleSpinBox", "QAbstractSpinBox"}

    def is_spin(name, guard=frozenset()):
        if name in guard:
            return False
        if name in spin_roots:
            return True
        return any(is_spin(base, guard | {name}) for base in classes.get(name, [set()])[0])

    def paints(name, guard=frozenset()):
        if name in guard:
            return False
        entry = classes.get(name)
        if entry is None:
            return False
        if entry[1]:
            return True
        return any(paints(base, guard | {name}) for base in entry[0])

    subclasses = sorted(name for name in classes if is_spin(name))
    return {"spin_subclasses": subclasses,
            "spin_painters": sorted(name for name in subclasses if paints(name)),
            "strip_painters": sorted(name for name, entry in classes.items() if entry[2])}


def _numeric_classes(payload):
    """The Qt class names every live numeric field on the docked panel reports.

    Read off the widget itself, which is the only way to catch a fix that landed as a class
    nobody constructs: the probe logs ``metaObject().className()`` per control, so a panel built
    out of the unpainted spin class says so here even though the painted one exists in the tree.
    """
    return sorted({box["cls"] for entry in payload["rows"].values()
                   for slot, box in entry["controls"].items()
                   if (slot == "spin" or slot.startswith("axis")) and box["cls"]})


def _uncovered_numeric_classes(payload, status):
    """Live numeric field classes with no painted arrow, by their own brush or another's.

    Rule 8 asks that the pair a spin box shows be drawn by the widget rather than left to a base
    style the sheet has already boxed.  It does not ask that *each* box draw *its own* pair.  A colour
    row is three bare cells inside ``_VectorField`` beside one ``_ARPStepStrip``, and that strip is the
    row's whole economy: one stepper column for three components is what buys the group 185 px instead
    of the 606 px three prefixed buttoned boxes asked for.  So a class is covered when it paints, when
    the widget holding it paints, or when a sibling inside that holder does, and only a box none of
    those applies to is the empty arrow column the close-ups showed.
    """
    painters = set(status["spin_painters"]) | set(status["strip_painters"])
    out = set()
    for entry in payload["rows"].values():
        for slot, box in entry["controls"].items():
            if not (slot == "spin" or slot.startswith("axis")) or not box["cls"]:
                continue
            if box["cls"] in painters or box.get("parent", "") in painters:
                continue
            if painters & set(box.get("siblings") or ()):
                continue
            out.add(box["cls"])
    return out


def _spin_arrow_offenders(payload):
    """The two ways rule 8 can fail, kept apart because they need different owners."""
    status = _spin_arrow_painting()
    out = set()
    if not status["spin_painters"]:
        out.add("panel:spin-arrow-unpainted")
    live = _numeric_classes(payload)
    if status["spin_painters"] and live and _uncovered_numeric_classes(payload, status):
        out.add("panel:spin-widget-not-routed")
    return out


def _hint_tokens():
    """The jargon vocabulary, read out of the table instead of typed in here.

    Every all-caps word the shipped labels and group titles print -- ``GTAO``, ``DFAO``,
    ``TAA``, ``SMAA``, ``VSM`` -- unioned with the two code maps' own tokens.  A parameter
    added tomorrow that the table labels in caps joins the list on its own, which is the
    reason this guard cannot go stale the way a hand-written list of shader words would.
    """
    module = _arp_params()
    caps = set()
    for item in module.ARP_PARAMS:
        caps.update(re.findall(r"\b[A-Z]{2,}\b", item.label))
    for title in module.GROUP_TITLES.values():
        caps.update(re.findall(r"\b[A-Z]{2,}\b", title))
    tokens = {word.lower() for word in caps}
    tokens.update(module.SHADOW_MODE_CODE)
    tokens.update(module.TONE_OPERATOR_CODE)
    tokens.discard("none")  # a stored token and an English word at once; "or none" is not jargon
    return {"caps": sorted(caps), "tokens": sorted(tokens)}


def _hint_jargon_sites():
    """Hints that spell one of those tokens the way the *table* stores it."""
    module = _arp_params()
    vocab = _hint_tokens()
    offenders = {}
    for item in module.ARP_PARAMS:
        text = module.hint(item.name)
        hits = [token for token in vocab["tokens"]
                if re.search(r"(?<![A-Za-z0-9])" + re.escape(token) + r"(?![A-Za-z0-9])", text)]
        if hits:
            offenders["hint:" + item.name] = hits
    return offenders


def _dotted_keys_in_hints():
    """Hints quoting a ``group.field`` key at a reader who has never seen the table."""
    module = _arp_params()
    parts = set(module.ARP_GROUPS)
    for item in module.ARP_PARAMS:
        parts.update(item.name.split("."))
        parts.update(item.name.split("_"))
    found = []
    for item in module.ARP_PARAMS:
        for match in re.finditer(r"[A-Za-z][A-Za-z0-9_]*\.[A-Za-z][A-Za-z0-9_]*",
                                module.hint(item.name)):
            token = match.group(0)
            if any(piece.lower() in parts for piece in token.split(".")):
                found.append("%s: %r" % (item.name, token))
    return found


def _asserted_gates():
    """The gate names a test in this file actually hands to :meth:`_Guard.check`."""
    source = _read(os.path.abspath(__file__))
    return set(re.findall(r'self\.check\(\s*"([a-z-]+)"', source))


def _prose_key(text: str) -> str:
    """A prose label's identity, without the sentence that follows its lead-in.

    Cut at the first colon rather than at a fixed width: the gate names a paragraph by what it
    opens with ("Channel selection does not apply here"), so the key survives a rewording of the
    explanation while a change of lead-in still reads as a new paragraph.
    """
    return "prose:" + str(text).split(":", 1)[0].strip()[:60]


def _numeric_floor_groups(payload):
    """``{role: {field: minimumWidth}}`` for the two jobs a numeric box does on this panel.

    A row's single value field (``_ARPField``) and a colour row's three axis cells
    (``_ARPCell`` inside the ``_VectorField`` composite) were one ``_ARPSpinBox`` class when
    this split was measured, but they cannot share one width: the value column is one box per
    row against the ``advanced_render.ROW_LABEL_W`` label column, and an axis cell is one
    third of a group that has to fit the same room.
    Measured 2026-12-30 on an unmapped window -- 28 value fields painted 110, 116, 123 and 129 px
    and 12 axis cells painted 135, 136 and 144 px, every one of them at ``minimumWidth() == 0`` --
    so today the two roles are not even distinguishable in the layout, and an axis cell is
    *wider* than the field it belongs to.  Splitting them here is what lets one guard demand a
    floor for the column and a shared value for the group without inventing a number the widget
    owner has not argued.
    """
    groups = {"spin": {}, "axis": {}}
    for key, entry in payload["rows"].items():
        for slot, box in entry["controls"].items():
            if slot == "spin":
                groups["spin"]["%s.spin" % key] = box["minw"]
            elif slot.startswith("axis"):
                groups["axis"]["%s.%s" % (key, slot)] = box["minw"]
    return groups


def _numeric_size_offenders(payload):
    """Which half of rule 7 a panel is failing, because the two roles need different follow-ups.

    No shared floor at all -- today's state, every field at 0 -- is the parked debt.  A single
    shared floor that is merely *small* is a different thing: someone wrote the fix and argued a
    number, so it comes back unparked and forces the number to be discussed rather than letting a
    48 px column pass as done.  The axis role has no such clause on purpose; the only claim this
    file makes about it is that its cells agree with each other, and rule 1 is what keeps the
    group inside the viewport.
    """
    out = set()
    groups = _numeric_floor_groups(payload)
    for role in sorted(groups):
        floors = sorted(set(groups[role].values()))
        if not floors:
            continue
        if len(floors) == 1 and floors[0] >= SPIN_MIN_W:
            continue
        if min(floors) == 0:
            out.add("panel:%s-minimum-width" % role)
        elif len(floors) > 1:
            out.add("panel:%s-floors-not-one:%s" % (role, "-".join(str(f) for f in floors)))
        elif role == "spin":
            out.add("panel:spin-floor-too-small:%d" % floors[0])
    return out


def _display_token_sites(payload):
    """Mode rows whose displayed item text is the stored token instead of the display form."""
    from atreeviewer.ui import arp_strings
    out = {}
    for combo in payload["combos"]:
        if not combo["name"].startswith("arpMode_"):
            continue
        wrong = ["shows %r for %r" % (text, data)
                 for text, data in zip(combo["texts"], combo["datas"])
                 if text != arp_strings.display_token(data)]
        if wrong:
            out["combo:" + combo["name"]] = wrong
    return out


class _Guard(unittest.TestCase):
    """Shared plumbing: the live payload or a skip, and the pending allow-list."""

    #: Recorded as gates run, so the allow-list can be audited against the live debt.
    OBSERVED = {}  # type: dict

    def live(self, geometry: bool = True):
        payload, error = _live()
        if payload is None:
            self.skipTest("the live panel was never measured, so this gate never ran: "
                          + str(error))
        if geometry and not payload.get("geometry_trusted"):
            self.skipTest(
                "the live panel was measured under the %r plugin, and offscreen answers "
                "different sizes than the shipped style -- the same docked viewport reads "
                "704 px there against 614 px here, and the window minimum reads 817 against "
                "743 -- so a width claim read off it would be a claim about the plugin.  The "
                "probe child picks its own plugin inside its own process (10.114 rule 1: no "
                "shell exports QT_QPA_PLATFORM, and the parent drops any ambient value before "
                "spawning), so this branch only opens when ATREEVIEWER_ARP_PROBE_PLATFORM was "
                "pointed at a plugin that cannot measure the shipped look"
                % payload.get("platform"))
        return payload

    def note(self, gate: str, keys) -> str:
        """Name the owner slot behind each parked key, so a failure reads as a work order."""
        wanted = set(keys)
        rows = ["%s -> %s" % (entry.key, entry.owner) for entry in KNOWN_PENDING
                if entry.gate == gate and entry.key in wanted]
        return " | parked for: " + "; ".join(sorted(rows)) if rows else ""

    def check(self, gate: str, offenders, subject: str):
        """Assert the gate; a parked finding lands in the blocked ledger, never in the pass count.

        Rule 10.23 is the reason this method does not simply subtract the allow-list and call the
        remainder a pass.  A guard that finds a violation, excuses it internally, and reports green
        is indistinguishable from a guard that found nothing -- the reader of the run cannot tell
        the debt from the clean columns, which is exactly the failure mode the ruling names as
        worse than a red test.  So the assertion here stays *complete*: it measures the whole panel
        against the merged end state the rule demands.  An offender no owner has claimed fails the
        test.  An offender that :data:`KNOWN_PENDING` does claim stops it with
        ``harness.skip_blocked(owner, contract, detail)``, which is the repo's existing ledger form
        (``tests/selftest.py`` prints one row per such skip under "blocked tests"), and whose
        ``detail`` carries the measured numbers, so the entry states the state the fix has to
        reach instead of restating the complaint.
        """
        found = set(str(key) for key in offenders)
        _Guard.OBSERVED[gate] = found
        rows = {entry.key: entry for entry in KNOWN_PENDING if entry.gate == gate}
        unparked = sorted(found - set(rows))
        self.assertFalse(
            unparked,
            "%s: %d unparked violation(s) %s%s"
            % (subject, len(unparked), unparked, self.note(gate, found & set(rows))))
        parked = sorted(found & set(rows))
        if not parked:
            return
        debt = ", ".join("%s [%s / %s]" % (key, rows[key].owner, rows[key].contract)
                         for key in parked)
        first = rows[parked[0]]
        harness.skip_blocked(
            first.owner, first.contract,
            "%d parked violation(s): %s -- %s" % (len(parked), debt, subject))


# ---------------------------------------------------------------------------
# rule 1 -- no control may demand more width than the panel can give
# ---------------------------------------------------------------------------

class RowWidthDemandTest(_Guard):
    """Every row has to fit the room the application is ever going to hand it."""

    def test_no_row_asks_for_more_width_than_the_viewport_holds_at_the_apps_minimum(self):
        """The review's first defect, expressed as a number: a row's demand against 432 px.

        ``minimumSizeHint().width()`` is what a row refuses to shrink below and the viewport
        is what the dock can actually paint, so the comparison is the whole "the right side is
        cut off" complaint in one line, and :data:`MIN_VIEWPORT_W` is the measured width that
        makes it a rule rather than an opinion.
        """
        payload = self.live()
        rows = payload["rows"]
        self.assertTrue(rows, "the panel reported no rows at all, so this gate read an empty list")
        over = sorted(key for key, entry in rows.items() if entry["demand"] > MIN_VIEWPORT_W)
        worst = sorted(rows.items(), key=lambda kv: -kv[1]["demand"])[:5]
        self.check(
            "row-width", over,
            "rows demanding more than MIN_VIEWPORT_W = %d px (widest: %s; live viewport %d px "
            "inside a %d px dock, floor %d px, window minimum %d px against the %d px measured "
            "2026-12-30; rows that fit the dock but not the viewport: %s)"
            % (MIN_VIEWPORT_W,
               ", ".join("%s %d px" % (key, entry["demand"]) for key, entry in worst),
               payload["live"]["viewport_width"], payload["live"]["dock_width"],
               payload["live"]["scroll_minimum_width"],
               payload["live"]["window_minimum_hint"], MIN_WINDOW_W,
               payload["live"]["fits_panel_only"] or "none"))

    def test_a_row_still_inside_the_viewport_is_not_laid_out_narrower_than_it_demanded(self):
        """A demand that is honoured on paper and cut in the layout is the same defect.

        ``setWidgetResizable(True)`` with the horizontal bar switched off (which is deliberate:
        the panel's own ruling is that no reader should have to hunt sideways for a control)
        means a body wider than the viewport is *compressed* rather than scrolled.  So the
        claim is about the geometry the layout produced: every row got at least its own demand,
        and nothing ends past the edge there is no bar to reach.
        """
        payload = self.live()
        viewport = payload["live"]["viewport_width"]
        squeezed = sorted("%s: %d px of %d px" % (key, entry["row"]["w"], entry["demand"])
                          for key, entry in payload["rows"].items()
                          if entry["demand"] <= viewport
                          and entry["row"]["w"] < entry["demand"])
        self.assertFalse(squeezed,
                         "rows laid out narrower than their own demand inside a %d px "
                         "viewport: %s" % (viewport, squeezed))
        past = sorted(key for key, entry in payload["rows"].items()
                      if entry["row"]["x"] + entry["row"]["w"] > viewport + 1)
        self.assertFalse(past,
                         "rows painted past the right edge of a %d px viewport: %s"
                         % (viewport, past))

    def test_the_panel_publishes_its_row_demand_instead_of_hiding_it_behind_the_scroll_area(self):
        """The mechanism that keeps the floor honest, guarded at both ends.

        ``QScrollArea.minimumSizeHint`` answers with its own chrome and never with what it
        holds -- measured 2026-12-30 at 24 px for a body demanding 614 px -- which is how a
        472 px dock came to paint 139 px of every row off its edge.  The fix lives in
        ``dock_manager``, which writes the scroll area a floor of the body's own minimum hint
        plus the vertical bar it promises.  That fix only holds while the *body* publishes the
        demand, so both halves are asserted: the body's minimum hint is at least the widest row,
        and the dock floor the window ends up with is at least the body.
        """
        payload = self.live()
        live = payload["live"]
        widest = max(entry["demand"] for entry in payload["rows"].values())
        self.assertGreaterEqual(
            live["body_minimum_hint"], widest,
            "the panel body reports a minimum width of %d px while a row demands %d px, so the "
            "demand never reaches the layout and the dock floor is computed from a number that "
            "is not the panel's" % (live["body_minimum_hint"], widest))
        self.assertGreaterEqual(
            live["scroll_minimum_width"], live["body_minimum_hint"],
            "the scroll area's floor is %d px against a body demanding %d px, while the scroll "
            "area's own minimum hint answers %d px -- the floor is what carries the demand, so "
            "if it stops being written the demand disappears from the layout again"
            % (live["scroll_minimum_width"], live["body_minimum_hint"],
               live["scroll_minimum_hint"]))
        self.assertGreaterEqual(
            live["viewport_width"], widest,
            "the viewport a squeezed window leaves the panel is %d px against a row demanding "
            "%d px: the floor was written and then overridden by something else"
            % (live["viewport_width"], widest))

    def test_the_window_cannot_be_narrowed_to_a_width_where_a_row_would_be_cut(self):
        """The reachability half: the cramped widths must be widths the app cannot show.

        A bare tab resized to 300 px used to clip -- measured 2026-12-30 on an unmapped window, 32 of
        the 50 rows demanded more than the 264 px such a window leaves inside the scroll bar, and the
        tab's own minimum hint answered 48 px, far below what it holds, because that is exactly what a
        scroll area does to a demand.  Nothing in the shipped application showed a tab that way: the
        dock floor and the window minimum stood between the user and that state.  This asserts the
        promise that stands, and reports the rows that only fit the panel and not the viewport while it
        is at it, since that set is the one the review was about.

        :data:`MIN_WINDOW_W` is the number the panel pays the frame, and it belongs to the ruling the
        floor was written under (CONTRACT.md 10.116), not to this file: 743 px while one vector row was
        the widest line on the panel, 828 px now that the panel states its own floor and the ARP dock
        costs 468 of those 828.  A rise here means the panel started costing the frame room again --
        rule 1's defect with the complaint moved from the row to the window -- and narrowing the rows
        is the fix, not raising the constant.
        """
        payload = self.live()
        live = payload["live"]
        self.assertLessEqual(
            live["window_minimum_hint"], MIN_WINDOW_W,
            "the window now refuses to shrink below %d px against the %d px measured on "
            "2026-12-30: the ARP panel started costing the frame room, which is rule 1's "
            "defect with the complaint moved from the row to the window.  Narrowing the rows is "
            "the fix; raising MIN_WINDOW_W is not this file's call to make, because the width "
            "floor belongs to the ruling that constant was read from (10.116) and the panel's own "
            "demand is what has to move before that number does"
            % (live["window_minimum_hint"], MIN_WINDOW_W))
        cramped = payload.get("cramped") or {}
        self.assertEqual(sorted(cramped), sorted(str(w) for w in CRAMPED_WIDTHS),
                         "the probe measured cramped widths %s, expected %s"
                         % (sorted(cramped), sorted(str(w) for w in CRAMPED_WIDTHS)))
        window_minimum = payload["live"]["window_minimum_hint"]
        reachable = sorted(
            "%s px: %d of %s rows would be cut and the window still shrinks to %d px"
            % (width, len(cramped[width]["over_viewport"]), len(payload["rows"]),
               window_minimum)
            for width in cramped
            if cramped[width]["over_viewport"] and window_minimum <= int(width))
        self.assertFalse(
            reachable,
            "the app can be resized to a width where the panel clips: %s" % "; ".join(reachable))
        lines = []
        for width in sorted(cramped):
            block = cramped[width]
            lines.append("w%s: viewport %s, widest demand %s, rows over the viewport %d, "
                         "rows that fit the panel but not the viewport %s"
                         % (width, block["viewport"], block["max_demand"],
                            len(block["over_viewport"]),
                            block["fits_panel_only"] or "none"))
        docked = max(entry["demand"] for entry in payload["rows"].values())
        varying = sorted("handed %s px -> widest row %s px" % (width, cramped[width]["max_demand"])
                         for width in cramped if cramped[width]["max_demand"] != docked)
        self.assertFalse(
            varying,
            "a row's demand changed with the width it was handed (docked widest is %d px): %s "
            "-- rule 1 is a claim about demand, so a row that measures the room and shrinks "
            "into it has hidden the demand again, which is the defect the dock floor exists to "
            "stop. Measurements: %s" % (docked, "; ".join(varying), " | ".join(lines)))


# ---------------------------------------------------------------------------
# rule 2 -- label text must be short
# ---------------------------------------------------------------------------

class RowLabelLengthTest(_Guard):
    """The name column is finite, and the table is the only place its words come from."""

    def test_no_row_label_needs_more_room_than_the_column_the_table_got_shortened_for(self):
        """No label is longer than the ceiling the parameter table itself declares.

        The number comes from ``params.LABEL_LIMIT``, which is where the table states it, and not
        from a copy in this file: a second ceiling is a second authority, and the last revision of
        this guard kept one (17) that the shipped table had already overruled with a measured
        reason.  Measured 2026-12-30 over all 50 rows: labels run 4 to 22 characters, and the one
        at the ceiling is the master switch, ``enable``, at 22.  What a character count cannot say
        is whether the words fit the column, so the pixel half is
        :meth:`test_no_label_is_wider_than_the_fixed_name_column_that_has_to_hold_it`.
        """
        module = _arp_params()
        limit = module.LABEL_LIMIT
        self.assertIsInstance(limit, int, "params.LABEL_LIMIT is a %s, not a countable ceiling"
                              % type(limit).__name__)
        self.assertGreater(limit, 0, "params.LABEL_LIMIT reads %r, so this gate has no subject"
                           % (limit,))
        long = sorted((len(item.label), item.name, item.label) for item in module.ARP_PARAMS
                      if len(item.label) > limit)
        keys = sorted("label:" + name for _n, name, _t in long)
        self.check(
            "label-length", keys,
            "labels over the table's own params.LABEL_LIMIT = %d characters: %s (longest in the "
            "table: %d, at the ceiling: %s)"
            % (limit, ", ".join("%d (%s) %r" % row for row in long),
               max(len(item.label) for item in module.ARP_PARAMS),
               sorted(name for n, name, _t in
                      ((len(i.label), i.name, i.label) for i in module.ARP_PARAMS)
                      if n == limit)))

    def test_the_label_ceiling_is_declared_once_and_this_file_does_not_keep_a_second_one(self):
        """Rule 3's argument applied to rule 2: one number, in one file.

        An earlier revision of this guard pinned its own ceiling at 17 characters and parked the
        master row against it, while ``params.py`` was shipping ``LABEL_LIMIT = 22`` with a comment
        naming that row as the reason for the number and ``test_advrender_params.py`` asserting the
        two are equal.  The guard was not wrong about the pixels -- 131 px inside the name column
        does not clip -- it was wrong about who owns the decision, and a suite that quietly keeps
        its own stricter copy of a product constant is how a ruling ends up argued in two places at
        once.  So this asserts that the ceiling this file reads is the table's, and that no name in
        this module binds a second one.
        """
        module = _arp_params()
        self.assertNotIn("LABEL_LIMIT", globals(),
                         "this file binds its own LABEL_LIMIT, which makes it a second ceiling "
                         "beside params.LABEL_LIMIT = %d" % module.LABEL_LIMIT)
        self.assertIs(_label_limit(), module.LABEL_LIMIT,
                      "_label_limit() no longer reads the table's ceiling")
        tree = ast.parse(_read(os.path.abspath(__file__)))
        bound = sorted({target.id for node in ast.walk(tree) if isinstance(node, ast.Assign)
                        for target in node.targets
                        if isinstance(target, ast.Name)
                        and target.id.endswith("LABEL_LIMIT")
                        and not target.id.startswith("PROSE_")})
        self.assertFalse(
            bound,
            "module-level constants here that look like a second label ceiling: %s -- the one "
            "ceiling is params.LABEL_LIMIT" % bound)

    def test_the_labels_the_panel_prints_are_the_labels_the_table_declares(self):
        """``params.py`` is the single source, so a row may not be reworded panel-side."""
        module = _arp_params()
        payload = self.live()
        drifted = sorted("%s: panel %r table %r" % (key, entry["label"], module.spec(key).label)
                         for key, entry in payload["rows"].items()
                         if entry["label"] != module.spec(key).label)
        self.assertFalse(drifted, "rows whose printed label is not the table's: %s" % drifted)

    def test_no_label_is_wider_than_the_fixed_name_column_that_has_to_hold_it(self):
        """The pixel half of the same rule, measured on the glyphs and not on the widget.

        A label handed ``setFixedWidth`` reports its own minimum hint as exactly that width no
        matter what it contains, so the hint cannot answer whether the words fit -- all 50 name
        labels report a hint equal to the column, the longest of them 22 characters.  What fits
        is ``fontMetrics().horizontalAdvance`` against the column, which is the number a
        person's eye is given: the widest is ``enable`` at 131 px inside
        ``advanced_render.ROW_LABEL_W`` -- the constant this gate reads live as
        ``payload["label_width_constant"]`` -- so nothing is cut today and a row that gets
        reworded past the column fails here rather than in a screenshot.
        """
        payload = self.live()
        column = payload["label_width_constant"]
        self.assertGreater(column, 0, "ROW_LABEL_W read as %d, so the column has no width" % column)
        clipped = sorted("%s: %d px of text in a %d px column"
                         % (key, entry["label_px"], column)
                         for key, entry in payload["rows"].items() if entry["label_px"] > column)
        self.assertFalse(clipped, "name labels that do not fit the column they are fixed to: %s"
                         % clipped)


# ---------------------------------------------------------------------------
# rule 3 -- alignment is structural, not visual
# ---------------------------------------------------------------------------

class StructuralAlignmentTest(_Guard):
    """One column, one constant, no per-row arithmetic."""

    def test_the_name_column_width_lives_in_exactly_one_module_constant(self):
        """A grep-level guard: the column is ``ROW_LABEL_W`` or it is not a column.

        Cheaper than a layout and harder to fool.  A second literal width anywhere in the
        panel file is a second authority, however well the two happen to line up today --
        which is precisely the state that a later row addition turns into a ragged table.
        """
        tree = _tree(PANEL_PATH)
        constants = [node for node in tree.body
                     if isinstance(node, ast.Assign)
                     and any(isinstance(target, ast.Name) and target.id == "ROW_LABEL_W"
                             for target in node.targets)]
        self.assertEqual(
            len(constants), 1,
            "ROW_LABEL_W is assigned %d times in advanced_render.py; one column has one "
            "number, and a second assignment is a second authority" % len(constants))
        self.assertIsInstance(constants[0].value, ast.Constant,
                             "ROW_LABEL_W has to be a plain literal to be a specification")
        literals = _width_literals()
        self.assertFalse(
            literals,
            "width-setting calls handed a literal number instead of a shared constant: %s -- "
            "every one of these is a column that will drift the day the panel gains a row"
            % ", ".join(literals))

    def test_every_row_starts_its_name_at_the_same_x_and_gives_it_the_same_width(self):
        """The structural claim, checked on laid-out pixels rather than on source."""
        payload = self.live()
        column = payload["label_width_constant"]
        labels = [entry["controls"]["name_label"] for entry in payload["rows"].values()
                  if "name_label" in entry["controls"]]
        self.assertEqual(len(labels), len(payload["rows"]),
                         "%d of %d rows expose no name label, so the column cannot be compared"
                         % (len(labels), len(payload["rows"])))
        widths = sorted({box["w"] for box in labels})
        starts = sorted({box["x"] for box in labels})
        self.assertEqual(widths, [column],
                         "the name column was painted %s px wide while ROW_LABEL_W says %d"
                         % (widths, column))
        self.assertEqual(starts, [starts[0]],
                         "name columns start at %s rather than one shared left edge" % starts)


# ---------------------------------------------------------------------------
# rule 4 -- heading hierarchy must exist
# ---------------------------------------------------------------------------

class HeadingHierarchyTest(_Guard):
    """A section and a sub-section cannot be the same line of text in the same weight."""

    def test_a_section_heading_is_not_printed_like_a_sub_section_heading(self):
        """Weight or accent, read off the widget, never off a screenshot.

        ``_add_heading`` styles a section with ``PALETTE["fg"]`` in bold and a sub-section with
        ``PALETTE["fg_dim"]`` in normal.  Both halves are asserted, because either one alone is
        what a later tidy-up deletes -- and the hierarchy is the only thing telling a reader
        that GTAO belongs inside Render Settings.
        """
        payload = self.live()
        headings = payload["headings"]
        sections = [h for h in headings if h["bold"]]
        subs = [h for h in headings if not h["bold"]]
        self.assertTrue(sections and subs,
                        "the panel drew %d bold and %d plain headings, which is one level, not "
                        "a hierarchy" % (len(sections), len(subs)))
        section_colours = {h["colour"] for h in sections if h["colour"]}
        sub_colours = {h["colour"] for h in subs if h["colour"]}
        self.assertTrue(section_colours and sub_colours,
                        "headings carry no colour of their own (section %s, sub-section %s), so "
                        "the only difference between the levels is the font weight and a sheet "
                        "that drops bold flattens the panel"
                        % (sorted(section_colours), sorted(sub_colours)))
        shared = sorted(section_colours & sub_colours)
        self.assertFalse(shared,
                         "section and sub-section headings are printed in the same colour %s"
                         % shared)
        palette = set(theme.PALETTE.values())
        unknown = sorted((section_colours | sub_colours) - palette)
        self.assertFalse(unknown, "headings painted with colours outside theme.PALETTE: %s"
                         % unknown)

    def test_every_group_title_the_table_declares_reaches_the_panel_as_a_heading(self):
        """The sections come from the table, so a group with no heading is an unlabelled block."""
        module = _arp_params()
        payload = self.live()
        printed = {h["text"] for h in payload["headings"]}
        missing = sorted(title for title in module.GROUP_TITLES.values() if title not in printed)
        self.assertFalse(missing, "group titles with no heading on the panel: %s" % missing)

    def test_only_a_section_heading_draws_the_rule_under_it(self):
        """The accent is a per-level affordance, and an accent on everything is no accent.

        The panel used to paint a one-pixel ``arpRule_`` QFrame under each section and no frame under a
        sub-section, and counting those frames was the whole test.  The fold pass retired the frame:
        ``SectionHeader.paintEvent`` now fills a ``BAR_W`` column at the strip's left edge, guarded on
        the level, so the affordance is still exactly one per section and only the widget carrying it
        moved.  Read off a grab rather than off the class, because a ``paintEvent`` that lost its level
        guard would still report the right ``level()``, and this file is here to catch exactly that
        edit.  The frame count is asserted at zero instead of dropped: a frame that came back beside
        the bar is the panel paying for the same accent twice, which is what the original count caught.
        """
        payload = self.live()
        headings = payload["headings"]
        sections = [h for h in headings if h["level"] == "section"]
        subs = [h for h in headings if h["level"] == "subsection"]
        self.assertTrue(sections and subs,
                        "the panel reports %d section and %d sub-section headings out of %d, so there "
                        "is no hierarchy left for the accent to express -- and this gate would be "
                        "counting frames on an empty panel" % (len(sections), len(subs), len(headings)))
        self.assertEqual(
            payload["rules"], 0,
            "the panel drew %d arpRule_ frames again beside the painted heading bars; one accent per "
            "section is the rule and two doors to it is how the first one went missing"
            % payload["rules"])
        naked = ["%r level=%r bar=%r" % (h["text"], h["level"], h["bar"]) for h in sections
                 if h["bar"] is not True]
        self.assertFalse(
            naked,
            "%d of %d section headings paint no accent bar down their left edge: %s -- the bar is a "
            "section's only non-text affordance, and without it the levels differ by font weight alone"
            % (len(naked), len(sections), "; ".join(naked)))
        doubled = ["%r level=%r bar=%r" % (h["text"], h["level"], h["bar"]) for h in subs
                   if h["bar"] is not False]
        self.assertFalse(
            doubled,
            "%d of %d sub-section headings paint the section accent: %s -- an accent on every line "
            "is an accent on none, which is the failure this gate has always been for"
            % (len(doubled), len(subs), "; ".join(doubled)))


# ---------------------------------------------------------------------------
# rule 4bis -- no prose stacked directly in the UI
# ---------------------------------------------------------------------------

class NoProseInPanelBodyTest(_Guard):
    """A panel is controls and headings: 10.113 clause one, asserted on live widgets."""

    def test_the_panel_body_stacks_no_prose_paragraph_under_the_rows(self):
        """A visible label that is neither a row's name nor a heading must not exist.

        Counted on the built panel rather than in the source, because the prose reaches the
        layout through three different doors -- ``INERT_NOTES``, the gate line and the quiet
        line -- and a grep would only see the first.  The limit is zero and the two empty
        labels are excluded by visibility rather than by name, so a paragraph that returns as
        a computed string is still caught: measured 2026-12-30, the quiet line is hidden and
        the gate line is 246 characters visible.
        """
        payload = self.live()
        prose = payload["prose"]
        keys = sorted(_prose_key(entry["text"]) for entry in prose)
        self.check(
            "prose", keys if len(prose) > PROSE_LABEL_LIMIT else [],
            "%d visible prose labels in the panel body against PROSE_LABEL_LIMIT = %d: %s"
            % (len(prose), PROSE_LABEL_LIMIT,
               "; ".join("%d chars: %r" % (entry["length"], entry["text"][:70])
                         for entry in sorted(prose, key=lambda e: -e["length"]))))

    def test_no_parameter_description_is_printed_as_widget_text(self):
        """The description is the measurement record and it stays in the documentation.

        ``params.py`` is not edited by this ruling and its longest description runs to 2817
        characters; what the user objected to was a panel copying one into the layout, which
        is a paragraph rather than a tooltip.
        """
        module = _arp_params()
        payload = self.live()
        bodies = [entry["text"].strip() for entry in payload["prose"]]
        quoted = sorted(text[:60] for text in bodies
                        for item in module.ARP_PARAMS
                        if item.description.strip().startswith(text[:60]))
        self.assertFalse(quoted,
                         "panel labels whose text is the beginning of a params.py description: "
                         "%s" % quoted)


# ---------------------------------------------------------------------------
# rule 5 -- ToolTip text is capped at 80 characters
# ---------------------------------------------------------------------------

class TooltipCeilingTest(_Guard):
    """The hint is the UI string: bounded, key-free, and written for a person."""

    def test_a_tooltip_ceiling_is_declared_once_and_it_is_the_number_the_ruling_wrote(self):
        """``params.HINT_LIMIT`` is 80, and the panel's tip helper carries the same 80.

        Two ceilings drift: the table bounds a hint at 80 while the widget helper truncates at
        something else, and the row that reads fine in a self test is cut in the tooltip.
        Measured 2026-12-30: ``arp_strings.TIP_LIMIT == params.HINT_LIMIT == 80``.
        """
        module = _arp_params()
        self.assertEqual(module.HINT_LIMIT, 80,
                         "the review fixed the ceiling at 80 characters")
        from atreeviewer.ui import arp_strings
        self.assertEqual(
            arp_strings.TIP_LIMIT, module.HINT_LIMIT,
            "the panel's tip helper says %d while the parameter table says %d"
            % (arp_strings.TIP_LIMIT, module.HINT_LIMIT))

    def test_no_hint_in_the_table_runs_past_the_ceiling(self):
        """Every shipped hint, measured rather than sampled."""
        module = _arp_params()
        over = sorted((len(module.hint(item.name)), item.name) for item in module.ARP_PARAMS
                      if len(module.hint(item.name)) > module.HINT_LIMIT)
        self.assertFalse(over, "hints over %d characters: %s" % (module.HINT_LIMIT, over))

    def test_every_parameter_ships_the_hint_a_tooltip_needs(self):
        """A row with no hint has nothing to show, and the tooltip is where the prose went.

        Rule 4bis moves the explanation out of the layout; this is the half that says it has
        somewhere to arrive.  Measured 2026-12-30: all 50 parameters carry a non-empty hint and
        the longest is 70 characters, so the ceiling has room in it.
        """
        module = _arp_params()
        empty = sorted(item.name for item in module.ARP_PARAMS if not module.hint(item.name))
        longest = max(len(module.hint(item.name)) for item in module.ARP_PARAMS)
        self.assertFalse(empty, "parameters with no hint at all: %s" % empty)
        self.assertLessEqual(longest, module.HINT_LIMIT,
                             "the longest hint measures %d characters" % longest)

    def test_a_tooltip_never_asks_the_reader_to_know_a_parameter_key(self):
        """No dotted key inside a tooltip.

        The user's words were that a tooltip has to be readable by someone with zero
        programming knowledge, and ``ground.enable`` or ``shadow.vsm_min_variance`` in a
        sentence is a pointer into a table the reader has never seen.  The vocabulary comes
        from ``ARP_GROUPS`` and from the parameter names themselves, so a key added tomorrow is
        banned in prose the day it is added.
        """
        found = _dotted_keys_in_hints()
        self.assertFalse(found, "hints quoting a dotted parameter key: %s" % found)

    def test_a_hint_never_spells_a_token_the_way_the_storage_layer_spells_it(self):
        """Shader jargon is whatever ``params.py`` itself capitalises, plus its two code maps.

        The vocabulary is read out of the table instead of typed in here -- every all-caps word
        its labels and group titles print (measured 2026-12-30: %s) unioned with
        ``SHADOW_MODE_CODE`` and ``TONE_OPERATOR_CODE`` -- so the list cannot go stale against a
        table that grows a word, which is the failure mode a hand-written list of shader names
        would have.  A hint that then uses the lower-case form is written for the ABI rather
        than for the pointer resting on the control.

        This gate had three rows parked in it an hour ago (``shadow.mode``, ``shadow.blocker``,
        ``tone.operator``) and the copy pass cleared all three, which is the shape the list is
        meant to have: the guard stays, the exemption goes.  Measured 2026-12-30 after that pass:
        50 hints, longest 71 chars, 0 with a stored-case token, 0 with a dotted key.
        """
        vocab = _hint_tokens()
        offenders = _hint_jargon_sites()
        keys = sorted(offenders)
        self.check(
            "hint-jargon", keys,
            "hints spelling a stored token in lower case (vocabulary %s): %s"
            % (",".join(vocab["tokens"]),
               "; ".join("%s -> %s" % (key, ",".join(offenders[key])) for key in keys)))

    def test_the_panel_does_not_print_a_description_where_a_hint_belongs(self):
        """The ceiling is a promise about the tooltip a person actually receives.

        ``params.hint`` is bounded and ``params.description`` is not, and the panel hands a
        control the description through ``_single_line`` -- whose own default cut is 200
        characters -- and then prepends a gate sentence.  Measured on a live docked panel
        2026-12-30: 116 of 189 tooltips exceed the ceiling, the longest at 302 characters and
        the median at 171, which is why this case is parked with its number instead of being
        written down as the intended design.
        """
        payload = self.live()
        tips = payload["tooltips"]
        limit = _arp_params().HINT_LIMIT
        self.assertTrue(tips, "no control in the panel carried a tooltip, so this gate has "
                              "nothing to read -- a panel without hints has broken rule 5 from "
                              "the other side")
        over = sorted(entry["name"] or entry["cls"] for entry in tips if entry["length"] > limit)
        longest = max(entry["length"] for entry in tips)
        self.check("tooltip", ["panel:tooltip-ceiling"] if over else [],
                   "%d of %d tooltips on the live panel run past the %d character ceiling, the "
                   "longest at %d chars (worst offenders %s)"
                   % (len(over), len(tips), limit, longest, over[:4]))


# ---------------------------------------------------------------------------
# rule 6, first part -- nothing round
# ---------------------------------------------------------------------------

class SquareGeometryTest(unittest.TestCase):
    """No control may be round: the sheet is the rule, and the sheet is what gets read."""

    def test_the_installed_sheet_declares_every_corner_square_and_never_a_round_one(self):
        """``theme.UNIVERSAL`` plus every per-block ``border-radius``, both directions.

        The count is a floor and the values are a hard zero, because the two halves fail
        differently: a sheet that lost its declarations would pass a values-only check by
        having nothing to check, and one ``border-radius: 3px`` is a hole punched in the
        flattening rule for a single control while the guard still reports green.
        """
        qss = theme.build_qss()
        self.assertIn(theme.UNIVERSAL.strip(), qss,
                      "the universal flattening rule left the sheet")
        values = [match.group(1).strip()
                  for match in re.finditer(r"border-radius\s*:\s*([^;}]+)", qss)]
        self.assertGreaterEqual(
            len(values), RADIUS_DECLARATIONS,
            "the sheet now carries %d radius declarations against the %d counted on "
            "2026-12-30; a guard reading a thinner sheet is not necessarily a guard"
            % (len(values), RADIUS_DECLARATIONS))
        round_ones = sorted({value for value in values if value not in ("0", "0px")})
        self.assertFalse(round_ones, "non-zero border-radius values in the sheet: %s"
                         % round_ones)

    def test_the_sheet_still_names_no_rounded_sibling_of_border_radius(self):
        """``border-top-left-radius`` and friends are the same rule wearing a longer name."""
        qss = theme.build_qss()
        corners = [match.group(0).strip() for match in re.finditer(
            r"border-(?:top|bottom)-(?:left|right)-radius\s*:\s*([^;}]+)", qss)
            if match.group(1).strip() not in ("0", "0px")]
        self.assertFalse(corners, "per-corner radii that are not zero: %s" % corners)


# ---------------------------------------------------------------------------
# rule 6, second part -- nothing off-palette
# ---------------------------------------------------------------------------

class PaletteColourTest(unittest.TestCase):
    """Every colour in the sheet is a palette role, so an accent change moves everything."""

    def test_no_colour_literal_in_the_sheet_is_outside_the_palette(self):
        """Collected from ``theme.PALETTE``, never listed here.

        A hex written straight into a block belongs to no role: it does not follow the accent
        when ``build_qss`` re-derives the palette and it does not move when ``apply_palette``
        rebuilds the standard palette, so it becomes one panel's private colour inside a sheet
        the whole application shares.  Measured 2026-12-30: the sheet uses 9 distinct hexes and
        all 9 are values of ``theme.PALETTE``.
        """
        qss = theme.build_qss()
        allowed = {str(value).lower() for value in theme.PALETTE.values()}
        self.assertTrue(allowed, "theme.PALETTE came back empty, so this gate has no subject")
        found = {value.lower() for value in re.findall(r"#[0-9A-Fa-f]{3,8}\b", qss)}
        self.assertTrue(found, "the sheet holds no colour at all, which is not the shape of "
                              "this theme and means the scan is reading the wrong string")
        stray = sorted(found - allowed)
        self.assertFalse(stray, "hex colours in the installed sheet that are not a "
                       "theme.PALETTE value: %s (palette has %d values)"
                       % (stray, len(allowed)))

    def test_rebranding_the_accent_moves_the_sheet_instead_of_leaving_a_stray_behind(self):
        """The same claim one step out: the sheet is a function of the palette and the accent.

        ``build_qss`` takes an accent for exactly this reason, and a hard-coded hex would
        survive the change as a colour no role owns -- the failure above, made visible by
        asking for it rather than by hoping nobody notices.
        """
        plain = theme.build_qss()
        moved = theme.build_qss("#123456")
        self.assertNotEqual(plain, moved, "build_qss ignored its accent argument")
        plain_hexes = {value.lower() for value in re.findall(r"#[0-9A-Fa-f]{3,8}\b", plain)}
        moved_hexes = {value.lower() for value in re.findall(r"#[0-9A-Fa-f]{3,8}\b", moved)}
        self.assertIn("#123456", moved_hexes,
                      "an accent handed to build_qss never reaches the sheet")
        self.assertNotIn(str(theme.ACCENT).lower(), moved_hexes,
                      "the shipped accent is still printed somewhere in a rebranded sheet, so "
                      "the old colour was written down rather than derived")
        self.assertEqual(
            len(plain_hexes), len(moved_hexes),
            "re-theming changed the number of distinct colours from %d to %d: a sheet whose "
            "derived roles (%s -> %s) are counted differently has a hard-coded accent in it"
            % (len(plain_hexes), len(moved_hexes),
               sorted(plain_hexes - moved_hexes), sorted(moved_hexes - plain_hexes)))


# ---------------------------------------------------------------------------
# rule 6, third part -- the wheel scrolls the list instead of editing what it passes
# ---------------------------------------------------------------------------

class WheelIgnoringControlTest(_Guard):
    """10.53 as a shape rule over the whole ui layer."""

    def test_no_editable_control_in_the_ui_layer_is_built_without_a_wheel_door(self):
        """A source sweep, kept static on purpose.

        The behavioural half -- does the notch really reach the list -- belongs to the live
        cases the same ruling asked the widget owner for, and 10.53 itself warns that a
        synthetic wheel event proves little.  What this file can prove cheaply and forever is
        that no bare Qt control in :data:`EDITABLE` is constructed in ``atreeviewer/ui``
        outside a class that overrides ``wheelEvent``, which is the shape the shipped
        wheel-safe wrappers have: an override calling ``event.ignore()``, never ``accept()``,
        plus ``Qt.StrongFocus`` to drop the ``Qt.WheelFocus`` bit that would keep stealing the
        hover.  The subject list is measured, and its one exclusion is stated there:
        ``QCheckBox`` is not a control a wheel notch can change -- the notch comes back
        unaccepted from Qt's own default wheel handler and the class is born without the
        wheel-focus bit -- so a door cannot be omitted from a construction that has nothing
        to answer with, and the sweep that kept it would be asserting the presence of a
        no-op method rather than a behaviour.
        """
        sites = _wheel_sites()
        keys = sorted(site["key"] for site in sites)
        detail = ", ".join("%s line %d" % (site["key"], site["line"]) for site in
                           sorted(sites, key=lambda s: (s["file"], s["line"])))
        self.check(
            "wheel", keys,
            "editable controls built without a wheel door: %s -- the fix is a subclass "
            "overriding wheelEvent with event.ignore() and Qt.StrongFocus, which is what "
            "_ARPField, material_editor._SpinBox and icons.ThemedComboBox already do"
            % (detail or "none"))


# ---------------------------------------------------------------------------
# rule 7 -- numeric boxes are one size and one column
# ---------------------------------------------------------------------------

class NumericColumnTest(_Guard):
    """The number column is one column: one field size, one right edge."""

    def _last_fields(self, payload):
        """``(kind, right_edge)`` for the field that ends a row's numeric group.

        The group, not the last widget inside it.  A float row's group is its single field while a
        colour row's is the vector composite, and the composite keeps an inner gutter between its
        third cell and its own edge, so the two stop 16 px apart and the thing that lines up is the
        group.  Measured from the row as well, because the two shapes do not nest the same way: a
        float field is a direct child of the row while a colour cell is one level deeper, and a
        parent-local ``x()`` would put them 240 px apart for a reason that has nothing to do with
        the column.
        """
        rows = payload["rows"]
        for key, entry in rows.items():
            kind = entry["kind"]
            controls = entry["controls"]
            for slot in ("field", "spin"):
                if kind in ("float", "count", "color", "direction") and slot in controls:
                    box = controls[slot]
                    yield kind, box["rx"] + box["w"]
                    break

    def test_every_numeric_field_on_the_panel_carries_one_shared_floor(self):
        """One size, asserted as a shared minimum rather than as an accidental equality.

        Measured 2026-12-30 on an unmapped window: all 40 fields report ``minimumWidth() == 0`` --
        28 value fields painted 110, 116, 123 and 129 px, 12 axis cells painted 135, 136 and 144 px
        -- so the boxes in one column are visibly different widths, an axis cell is wider than the
        value field it sits beside, and nothing prevents a layout making either worse.  A shared
        zero would satisfy "they are all the same" and deliver nothing, which is why a floor is
        part of the assertion; the offender is parked because writing that floor is the widget
        owner's change, not this file's.  The two roles are guarded separately for the reason given
        in :func:`_numeric_floor_groups`: the column can be pinned to a number, and the group can
        only be pinned to agreeing with itself.
        """
        payload = self.live()
        groups = _numeric_floor_groups(payload)
        floors = dict((k, v) for g in groups.values() for k, v in g.items())
        self.assertTrue(floors, "the panel built no numeric fields, so this gate is empty")
        values = sorted(set(floors.values()))
        painted = {}
        for role, slots in (("spin", ("spin",)), ("axis", ("axis0", "axis1", "axis2"))):
            painted[role] = sorted({
                box["w"] for entry in payload["rows"].values()
                for slot, box in entry["controls"].items() if slot in slots})
        self.check(
            "numeric-size", _numeric_size_offenders(payload),
            "the %d value fields and %d axis cells carry minimum widths %s; the column wants one "
            "floor at or above %d px and the group wants one value it shares (painted today: %s)"
            % (len(groups["spin"]), len(groups["axis"]), values, SPIN_MIN_W,
               "; ".join("%s %s" % (role, painted[role]) for role in sorted(painted))))

    def test_a_float_row_and_a_vector_row_end_their_numeric_group_on_one_pixel(self):
        """One column, measured on the laid-out panel rather than from the constants.

        A float row is ``name, slider, field, reset`` while a colour row is ``name, swatch,
        X Y Z in one composite, reset``: the two shapes differ, so the only thing that can make
        them read as one column is the right edge.  Measured 2026-12-30 on main, every such edge
        landed on its own pixel and the reset marks trailed them ragged -- which is the fact that
        makes this a regression guard rather than a complaint, and the reason it carries no
        exemption.  The vector rows now reach the same 407 px as the 28 float rows because the
        composite is the thing that stretches, and the assertion is on the group for that reason.
        """
        payload = self.live()
        edges = sorted(set(edge for _kind, edge in self._last_fields(payload)))
        self.assertTrue(edges, "no float or colour row exposed a last numeric field")
        self.assertEqual(
            len(edges), 1,
            "the last numeric field of a row ends at %s rather than one shared edge (per kind: "
            "%s)" % (edges, {kind: sorted(set(e for k, e in self._last_fields(payload)
                                              if k == kind))
                            for kind in ("float", "count", "color", "direction")}))

    def test_the_reset_mark_of_every_row_sits_the_same_distance_from_the_edge(self):
        """The right-hand affordance is part of the column, or the column has no end.

        Each row closes with its reset button, so a reset landing on a different pixel per row
        means the rows are fifty separate layouts that happen to share a name column -- the
        ragged right edge the review described as "not one table".
        """
        payload = self.live()
        viewport = payload["live"]["viewport_width"]
        edges = sorted({entry["controls"]["reset"]["rx"] + entry["controls"]["reset"]["w"]
                        for entry in payload["rows"].values()
                        if "reset" in entry["controls"]})
        self.assertEqual(len(edges), 1,
                         "reset marks end at %s px inside a %d px viewport" % (edges, viewport))


# ---------------------------------------------------------------------------
# debt C1 -- one clock and one sum across the two arrow columns
# ---------------------------------------------------------------------------

class StripClockSeamTest(unittest.TestCase):
    """The two arrow columns hold one clock and one sum, read across the two files.

    Debt item C1 from the unified assessment: ``advanced_render._ARPStepStrip`` and the
    ``arp_vector`` strip each held a private copy of Qt's 400/60 press-and-hold rhythm, and the
    two composite width formulas shared an invariant no comment carried.  This class is the
    machine form of paying both: the clock becomes one clock the panel reads from
    ``arp_vector``, and the invariant becomes an assertion neither file can walk away from
    silently.  Every check here is static on purpose -- they are claims about source constants
    and module attributes, not about laid-out pixels, so they need no probe child and no window.
    """

    def test_the_panel_strip_binds_its_clock_to_arp_vector_not_to_a_second_copy(self):
        """The binding, read off the source, because value equality cannot see a coincidence.

        A check that only compares ``_ARPStepStrip.HOLD_MS`` with ``arp_vector.STRIP_HOLD_MS``
        goes on passing through a re-hard-coded ``HOLD_MS = 400`` for exactly as long as the two
        files print the same number -- which is precisely how the second clock grew in the first
        place.  So this gate reads the assignment itself: the strip's two numbers must be
        aliases of ``arp_vector``'s, and no literal assignment of either name may exist anywhere
        in the module, or the debt is back.
        """
        source = _read(PANEL_PATH)
        self.assertRegex(
            source, re.compile(r"^\s*HOLD_MS\s*=\s*arp_vector\.STRIP_HOLD_MS\s*$", re.MULTILINE),
            "advanced_render.py must bind _ARPStepStrip.HOLD_MS to arp_vector.STRIP_HOLD_MS: one "
            "panel cannot hold two copies of Qt's press-and-hold clock")
        self.assertRegex(
            source,
            re.compile(r"^\s*REPEAT_MS\s*=\s*arp_vector\.STRIP_REPEAT_MS\s*$", re.MULTILINE),
            "advanced_render.py must bind _ARPStepStrip.REPEAT_MS to arp_vector.STRIP_REPEAT_MS "
            "for the same reason")
        literal = re.search(r"^\s*(?:HOLD_MS|REPEAT_MS)\s*=\s*\d", source, re.MULTILINE)
        self.assertIsNone(
            literal,
            "advanced_render.py assigns a strip timing as a literal (%r) -- the clock is "
            "arp_vector's, and a second copy typed here drifts the day one file is edited"
            % (literal.group(0).strip() if literal else ""))

    def test_the_two_files_run_one_strip_clock(self):
        """The values agree, so the strip and the panel step a held arrow at one speed.

        This is the half the source sweep cannot carry alone: if ``arp_vector`` ever re-times
        its strip, the binding above makes the panel follow automatically, and this gate is the
        one that goes red if somebody pins ``advanced_render`` to yesterday's numbers instead.
        Qt's own spin box holds 400/60 for its buttons, which is why the two files ship the same
        two numbers rather than two opinions.
        """
        from atreeviewer.ui import advanced_render, arp_vector
        self.assertEqual(
            advanced_render._ARPStepStrip.HOLD_MS, arp_vector.STRIP_HOLD_MS,
            "the panel strip's hold (%d ms) and arp_vector's (%d ms) are two clocks again"
            % (advanced_render._ARPStepStrip.HOLD_MS, arp_vector.STRIP_HOLD_MS))
        self.assertEqual(
            advanced_render._ARPStepStrip.REPEAT_MS, arp_vector.STRIP_REPEAT_MS,
            "the panel strip's repeat (%d ms) and arp_vector's (%d ms) are two clocks again"
            % (advanced_render._ARPStepStrip.REPEAT_MS, arp_vector.STRIP_REPEAT_MS))

    def test_the_two_arrow_columns_add_up_to_one_composite_width(self):
        """The composite invariant, held: ``15 + 2 == 1 + 16 == 17``.

        The direction rows' arrow column costs ``SPIN_STRIP_W + 2 * _FRAME_W`` and the colour
        rows' costs ``FIELD_INSET + STRIP_W``; both composites are handed the same row width and
        split it into thirds, so the two sums staying equal is what keeps a direction's Z box in
        the colour rows' Z column (``arp_vector.VectorTriple._pin_components`` states the same
        arithmetic from the placement side).  The sums are pinned to 17 as well because every
        term is a hand-set constant of the ruling, not one derived from the theme.

        What is deliberately *not* asserted is ``SPIN_STRIP_W == STRIP_W``: the two strips
        differ by one pixel -- the panel's sits inside a frame on each side, the triple's is
        charged the single inset instead -- and that pixel is the seam
        ``test_every_number_box_of_a_role_is_one_size_across_the_panel`` in
        ``tests/test_advrender_panel.py`` reports rather than spends.
        """
        from atreeviewer.ui import advanced_render, arp_vector
        panel = advanced_render.SPIN_STRIP_W + 2 * advanced_render._FRAME_W
        triple = arp_vector.FIELD_INSET + arp_vector.STRIP_W
        self.assertEqual(
            panel, triple,
            "the two arrow-column sums disagree (%d px vs %d px), so the direction and colour "
            "composites no longer split one row width into the same thirds" % (panel, triple))
        self.assertEqual(
            panel, 17,
            "the shared arrow-column sum moved to %d px; 17 is the certified width and the 1 px "
            "seam between the strips is ruled, so moving a term is a ruling, not an edit" % panel)

    def test_one_row_band_minus_two_frames_is_one_vector_cell(self):
        """The height half of the same cross-file arithmetic: 22 - 2 == 20.

        A direction row's strip and cells are cut to ``ROW_BAND_H - 2 * _FRAME_W`` while the
        triple fixes its fields at ``CELL_H = FIELD_H - 2 * FIELD_INSET``; both sides derive
        from ``theme.CONTROL_H``, and the equality is what keeps the arrow column inside the
        band its cells paint instead of hanging a pixel over it.  Only the equality is asserted,
        not the 20: both halves derive from the theme constant, so a re-sized ``CONTROL_H``
        keeps this invariant honest and this gate green.
        """
        from atreeviewer.ui import advanced_render, arp_vector
        self.assertEqual(
            advanced_render.ROW_BAND_H - 2 * advanced_render._FRAME_W, arp_vector.CELL_H,
            "the panel's band-minus-frame height (%d px) and arp_vector's CELL_H (%d px) "
            "disagree, so the arrow column and the cells it steps are two heights"
            % (advanced_render.ROW_BAND_H - 2 * advanced_render._FRAME_W, arp_vector.CELL_H))


# ---------------------------------------------------------------------------
# rule 8 -- spin arrows must be painted, not delegated
# ---------------------------------------------------------------------------

class PaintedArrowTest(_Guard):
    """An arrow is drawn by a widget or it is an empty box; a file is not an option."""

    def test_the_sheet_never_buys_an_arrow_from_an_asset(self):
        """No ``image:`` and no ``url(`` on any arrow sub-control.

        ``QStyleSheetStyle`` stops delegating a combo or spin arrow to the base style the
        moment the sheet names the sub-control, so the only two honest answers are "the widget
        paints it" and "the sheet points at a file".  10.32 forbids the second: an asset
        directory would be a new shipped dependency for a glyph the theme already owns.
        Measured 2026-12-30: the sheet's only ``image`` declaration is
        ``QToolButton::menu-indicator { image: none; }``.
        """
        qss = theme.build_qss()
        offenders = []
        for match in re.finditer(r"([^{}]+)\{([^{}]*)\}", qss):
            selectors, body = match.group(1).strip(), " ".join(match.group(2).split())
            if not re.search(r"::[a-z-]*arrow[a-z-]*", selectors):
                continue
            if re.search(r"\bimage\s*:\s*(?!none\b)", body) or "url(" in body:
                offenders.append("%s -> %s" % (selectors, body))
        self.assertFalse(offenders, "arrow sub-controls sourced from a file: %s" % offenders)
        images = [match.group(1).strip()
                  for match in re.finditer(r"\bimage\s*:\s*([^;}]+)", qss)]
        self.assertTrue(all(value == "none" for value in images),
                        "the sheet loads an image somewhere: %s"
                        % [value for value in images if value != "none"])
        self.assertNotIn("url(", qss, "the sheet references a resource url")

    def test_the_widget_that_paints_the_combo_arrow_is_reachable(self):
        """The combo half of the mechanism exists, and the sheet leaves it alone.

        ``icons.py`` is the only place an arrow glyph is drawn for a control, and the sheet
        carries no ``QComboBox::down-arrow`` rule at all so that the widget is the last word.
        Both directions are pinned: delete ``paint_arrow`` and the combo loses its affordance,
        add a ``::down-arrow`` block and ``QStyleSheetStyle`` starts competing with the painter.
        """
        tree = _tree(ICONS_PATH)
        functions = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
        self.assertIn("paint_arrow", functions,
                      "icons.py no longer exposes the arrow painting entry point")
        combo = next((node for node in ast.walk(tree)
                      if isinstance(node, ast.ClassDef) and node.name == "ThemedComboBox"), None)
        self.assertIsNotNone(combo, "icons.py no longer defines ThemedComboBox")
        paint = next((node for node in combo.body
                      if isinstance(node, ast.FunctionDef) and node.name == "paintEvent"), None)
        self.assertIsNotNone(paint, "ThemedComboBox no longer paints anything itself")
        called = {node.func.id for node in ast.walk(paint)
                  if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
        self.assertIn("paint_arrow", called,
                      "ThemedComboBox.paintEvent no longer reaches icons.paint_arrow")
        qss = theme.build_qss()
        self.assertNotIn("QComboBox::down-arrow", qss,
                         "the sheet names the combo arrow again, which is the shape that measured "
                         "360 pixels of flat panel colour in the probe log ruling 10.32 cites")

    def test_something_paints_the_spin_arrows_the_sheet_has_already_boxed(self):
        """The spin pair is the same trap one step further along, and it is a routing trap.

        The sheet places ``QSpinBox::up-arrow`` and ``::down-arrow`` explicitly in a 7x4 box --
        which, per the measurement 10.32 records, suppresses the base style's glyph for a
        sub-control the sheet names -- and hands the drawing to the widget.  A painting spin
        class now exists (``icons.ThemedDoubleSpinBox``, added for this defect), so the
        remaining way to fail is the quiet one: build the panel out of the other class.
        Measured 2026-12-30 on the defect-era docked panel, all 40 numeric boxes -- the 28
        single-spin rows and the 12 axis fields of the four XYZ rows -- reported
        ``_ARPSpinBox``, which overrides ``wheelEvent`` and has no ``paintEvent``, and
        ``ThemedDoubleSpinBox`` was constructed by no product file at all, only by a test.  The
        parked entry was that routing,
        not the glyph, and the class-name read is what makes the difference visible: a guard that
        only asked whether a painting spin class exists would have gone green on the commit that
        left this panel exactly as broken as it was.

        The merged panel closes the routing: its value field is ``_ARPField``, which derives from
        ``icons.ThemedDoubleSpinBox`` and inherits the pair, and its colour row is three bare
        ``_ARPCell`` boxes under ``_VectorField``, which fills one shared strip for all three -- the
        design that buys the row its 185 px instead of 606.  So this gate now covers a holder that
        paints on its cells' behalf, and what it still cannot see is whether that strip lands where
        the composite can show it.  That is a pixel question, and the close-ups are where it is
        answered.
        """
        payload = self.live()
        status = _spin_arrow_painting()
        live = _numeric_classes(payload)
        painted = sum(1 for entry in payload["rows"].values()
                      for slot, box in entry["controls"].items()
                      if (slot == "spin" or slot.startswith("axis")) and box["cls"])
        self.assertTrue(
            live,
            "the probe named %d numeric boxes on the live panel and none of their classes, so "
            "this gate could not tell a painted spin from an unpainted one and would have gone "
            "green on an empty measurement" % painted)
        self.check(
            "spin-arrow", _spin_arrow_offenders(payload),
            "the sheet boxes the spin arrow sub-controls at 7x4 and suppresses the base style's "
            "glyph there; the ui layer paints them in %s, but the panel's %d live numeric fields "
            "include %s, which neither paint a pair themselves nor sit inside a widget that does"
            % (status["spin_painters"] or "nobody", painted,
               ", ".join(sorted(_uncovered_numeric_classes(payload, status))) or "nothing"))


# ---------------------------------------------------------------------------
# rule 9 -- capitalisation: display upper case, store lower case
# ---------------------------------------------------------------------------

class TokenDisplayTest(_Guard):
    """The token and its text are two different things, and both directions get pinned."""

    def test_a_mode_row_displays_an_abbreviation_the_way_the_panel_displays_one(self):
        """The drop-down's text is display text, and display text has a case rule.

        ``GROUP_TITLES`` prints ``GTAO``, ``DFAO`` and ``TAA`` while the shadow row on the same
        panel lists ``pcf``, ``pcss`` and ``vsm``: one board, two conventions for the same kind
        of word, and the lower-case one is the spelling of the grammar rather than the spelling
        a person reads.  ``arp_strings.display_token`` is the door that already exists.
        """
        payload = self.live()
        sites = _display_token_sites(payload)
        keys = sorted(sites)
        modes = [combo["name"] for combo in payload["combos"]
                 if combo["name"].startswith("arpMode_")]
        self.assertTrue(modes, "the panel exposes no arpMode_ combo, so this gate is blind "
                               "and would pass by having nothing to read")
        self.check("display-token", keys,
                   "mode rows whose displayed text is the stored token: %s"
                   % "; ".join("%s: %s" % (key, "; ".join(sites[key])) for key in keys))

    def test_the_stored_token_stays_the_spelling_the_cli_and_the_abi_use(self):
        """The other half of the ruling, and the half an eager fixer is likelier to break.

        A lower-case ``pcf`` is three things at once: the grammar the ``arp`` verb accepts, the
        integer ``abi.py`` encodes -- the comment on ``SHADOW_MODE_CODE`` says the order *is*
        the encoding -- and the bytes already inside saved sessions and archived frames.
        ``tests/test_static_rules.py`` compares the README's choice cells against
        ``params.format_value``, and the README publishes ``pcf / pcss / vsm`` and
        ``aces / filmic / none / reinhard``.  Nothing in this file authorises changing any of
        it: the display text may move, the value may not.
        """
        module = _arp_params()
        for table in (module.SHADOW_MODE_CODE, module.TONE_OPERATOR_CODE):
            self.assertTrue(table, "a code map came back empty, so this gate is vacuous")
            upper = sorted(token for token in table if token != token.lower())
            self.assertFalse(upper, "code map keys that are no longer lower case: %s -- the "
                             "encoding is the storage layer and the display is not" % upper)
            self.assertEqual(sorted(table.values()), list(range(len(table))),
                             "a code map's order stopped being its encoding")
        for name, expected in (("shadow.mode", ["pcf", "pcss", "vsm"]),
                               ("tone.operator", ["aces", "filmic", "none", "reinhard"])):
            spelled = [module.format_value(name, choice) for choice in module.spec(name).choices]
            self.assertEqual(spelled, expected,
                             "%s no longer formats its choices as the grammar spells them: %s"
                             % (name, spelled))
        payload = self.live()
        for combo in payload["combos"]:
            if not combo["name"].startswith("arpMode_"):
                continue
            key = combo["name"][len("arpMode_"):].replace("_", ".")
            if not module.is_known(key):
                continue
            self.assertEqual(
                combo["datas"], [str(choice) for choice in module.spec(key).choices],
                "%s: the value the row hands back is no longer the table's token -- uppercasing "
                "itemText is rule 9, changing itemData is not" % combo["name"])

    def test_the_readme_still_publishes_the_lower_case_grammar(self):
        """The documentation consumes the value, so it is pinned on the value's side.

        Located by parameter key rather than by line number: the table moved when the labels were
        shortened (the two rows sit at 1193 and 1225 today, where an earlier reading put them at
        1200 and 1263), and a guard that fails because a row shifted teaches nobody anything.
        """
        module = _arp_params()
        readme = _read(README_PATH)
        rows = dict(re.findall(
            r"^\|\s*`([a-z_]+(?:\.[a-z_0-9]+)+)`\s*\|[^|]*\|[^|]*\|([^|]*)\|",
            readme, re.MULTILINE))
        self.assertTrue(rows, "no ARP table rows could be read out of README.md, so this gate "
                              "would pass by being blind")
        for name in ("shadow.mode", "tone.operator"):
            cell = rows.get(name)
            self.assertIsNotNone(cell, "README.md no longer publishes a row for %s" % name)
            want = " / ".join(module.format_value(name, choice)
                              for choice in module.spec(name).choices)
            self.assertEqual(cell.strip(), want,
                             "README.md's %s choice cell is %r while format_value answers %r; "
                             "the published grammar and the stored token must stay the same "
                             "string, and fixing a display case is not a licence to edit this"
                             % (name, cell.strip(), want))

    def test_uppercasing_a_display_cannot_change_what_the_table_would_accept(self):
        """Why the display half is safe to land at all.

        ``params.coerce`` folds case, so even a display text handed back as if it were a value
        lands on the token it came from.  Pinned here because it is the property that keeps
        rule 9 and its own over-fix from colliding; without it, "show PCF" and "store pcf" are
        held apart by discipline alone.
        """
        module = _arp_params()
        for name in ("shadow.mode", "tone.operator"):
            for choice in module.spec(name).choices:
                token = str(choice)
                self.assertEqual(
                    module.coerce(name, token.upper()), token,
                    "%s: an upper-cased display text no longer reads back as the stored token, "
                    "so rule 9 and rule 9's fix are now in conflict" % name)


# ---------------------------------------------------------------------------
# the premise every measurement above rests on -- 10.114: parked off the primary screen
# ---------------------------------------------------------------------------

#: The shipped capture instrument.  Read as text and walked as a tree, never imported:
#: contract 7 keeps ``tools/**`` off the self-test path, and the boundary test below is the
#: only reason the copy inside the probe can be trusted to stay the same rule.
SHOT_TOOL_PATH = os.path.join(ROOT, "tools", "arp_ui_shot.py")


def _calls(tree, name: str):
    """Every call of ``name`` in a tree, as ``(innermost_function_or_None, lineno)`` pairs.

    Nested functions win over their outer scope, which is what makes the ordering assertions in
    :class:`CaptureParkingTest` about the function that actually shows something.
    """
    found = []

    def walk(node, owner):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            owner = node.name
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.Call):
                func = child.func
                if ((isinstance(func, ast.Attribute) and func.attr == name)
                        or (isinstance(func, ast.Name) and func.id == name)):
                    found.append((owner, int(child.lineno)))
            walk(child, owner)

    walk(tree, None)
    return sorted(found, key=lambda pair: pair[1])


def _first_attr_line(node, name: str):
    """The first line inside ``node`` that mentions an attribute called ``name``."""
    lines = [int(child.lineno) for child in ast.walk(node)
             if isinstance(child, ast.Attribute) and child.attr == name]
    return min(lines) if lines else None


def _shipped_park_rule():
    """What ``tools/arp_ui_shot.py`` says the capture rule is, without importing it.

    Three functions matter and only their shapes are read here: ``park_on_secondary`` (the
    after-the-fact move), ``show_on_secondary`` (the arming show) and ``install_never_map`` (the
    application net).  A test may not import the tool, so the probe carries its own copy, and this
    is what keeps the two copies from drifting apart.
    """
    tree = _tree(SHOT_TOOL_PATH)
    margin = None
    widths = None
    height = None
    funcs = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    if target.id == "PARK_MARGIN":
                        margin = node.value.value
                    elif target.id == "DEFAULT_WIDTHS":
                        widths = node.value.value
                    elif target.id == "DEFAULT_HEIGHT":
                        height = node.value.value
        if isinstance(node, ast.FunctionDef):
            funcs[node.name] = node
    parker = funcs.get("park_on_secondary")
    show = funcs.get("show_on_secondary")
    net = funcs.get("install_never_map")
    moves = []
    if parker is not None:
        for node in ast.walk(parker):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr == "move":
                moves.append(ast.unparse(node))
    arm = show_line = None
    if show is not None:
        arm = _first_attr_line(show, "WA_DontShowOnScreen")
        shown = [line for _owner, line in _calls(show, "show") if line is not None]
        show_line = min(shown) if shown else None
    return {"margin": margin, "has_parker": parker is not None, "moves": moves,
            "uses_geometry_origin": any("geo.x()" in m or "geometry().x()" in m for m in moves),
            "clamps_to_zero": any("max(0" in m for m in moves),
            "has_show_parked": show is not None,
            "arm_before_show": (arm is not None and show_line is not None
                                and arm < show_line),
            "arms_after_show": (arm is not None and show_line is not None
                                and arm > show_line),
            "sets_screen": (show is not None
                            and any(isinstance(n, ast.Attribute) and n.attr == "setScreen"
                                    for n in ast.walk(show))),
            "has_never_map": net is not None,
            "net_arms": (net is not None
                         and any(isinstance(n, ast.Attribute)
                                 and n.attr == "WA_DontShowOnScreen" for n in ast.walk(net))),
            "net_counts": (net is not None
                           and any(isinstance(n, ast.AugAssign)
                                   and isinstance(n.target, ast.Attribute)
                                   and n.target.attr == "caught" for n in ast.walk(net))),
            "net_on_app": (net is not None and any(
                owner == "install_never_map"
                for owner, _l in _calls(net, "installEventFilter"))),
            "default_widths": widths, "default_height": height}


class CaptureParkingTest(_Guard):
    """CONTRACT.md 10.114: a measuring window never opens over the owner's working screen.

    This is not one of the nine review rules; it is the condition under which the numbers the
    other nine are pinned to were allowed to be written down at all.  The primary here is a
    ``DELL P2725QE`` at ``devicePixelRatio 1.75`` and the secondary is a ``DELL U2412M`` at
    ``1.0``, so a gate that measures on one and asserts against a grab from the other is
    comparing two different renders, and a window that flashes over the desk costs a real
    measurement from the owner's side.  Five things are asserted: that every top-level the probe
    shows was moved, that none of them was ever mapped, that the move landed where it claimed,
    that the record carries the density of the screen it landed on, and that the move did not
    silently resize the panel.  The second of those is the one the other four depend on.
    """

    def payload(self):
        payload, error = _live()
        if payload is None:
            self.skipTest("no live panel, so no capture was ever parked: " + str(error))
        return payload

    def second_screen_or_skip(self, payload):
        """10.114 rule 4: one screen is the honest exception, and it reads as a skip, not a pass.

        Factored out because two clauses on this subject must not drift into asking different
        questions of a single-monitor box -- and because the child measures on the plugin it picks
        for itself, so the case this covers is a machine with one monitor, not the ``offscreen``
        fallback a previous revision of the probe could land in.
        """
        screens = payload.get("screens") or []
        secondaries = [s for s in screens if not s["primary"]]
        if not secondaries:
            self.skipTest("this box offers %d screen(s) (%s) and no secondary, so 10.114 rule 4 "
                          "lets the run park on the one it has -- and none of the screen claims "
                          "below were verified at all; screens: %s"
                          % (len(screens),
                             ", ".join(str(s["name"] or "?") for s in screens) or "none", screens))
        return secondaries

    def test_every_top_level_the_probe_shows_landed_off_the_primary_screen(self):
        """Rule 1 and rule 3 of 10.114: pick a non-primary screen and say which one.

        A single-screen box is the one honest exception (rule 4), handled by
        :meth:`second_screen_or_skip`, so a machine with nowhere to put the window is listed as
        unverified instead of being reddened or passed over.
        """
        payload = self.payload()
        parks = payload.get("parks") or []
        self.assertTrue(
            parks,
            "the probe recorded no parking at all, so its geometry numbers were taken wherever "
            "the window manager happened to put the panel -- which on this box is over the desk")
        self.second_screen_or_skip(payload)
        stray = sorted("%s -> %s" % (p["what"], p["note"]) for p in parks
                       if not p.get("secondary"))
        self.assertFalse(
            stray,
            "%d of %d measuring windows stayed on the primary screen: %s"
            % (len(stray), len(parks), "; ".join(stray)))

    def test_not_one_capture_in_the_record_was_mapped(self):
        """The premise under every number in this file: an unmapped top-level has no window frame.

        10.114 was rewritten after the owner reported windows still flashing, because parking an
        already-shown window moves the flash instead of removing it, and a frame is not a constant:
        on the panel as it stood then, the same requested width left a viewport 8 px wider once the
        window was mapped -- 332/392/445 where the honest readings were 324/384/437 -- which is why
        :data:`VIEWPORT_CHROME_W` reads 36 and not the 28 the framed instrument measured.  (A panel
        that states its own row-width floor no longer takes any of those three widths at all; see
        :meth:`test_parking_did_not_change_the_width_the_probe_asked_for` for what the cramped table
        measures now.)  So the record has to prove the absence window by window: ``armed`` says the
        attribute went on before ``show()``, ``mapped`` says no platform window was ever created on a
        screen, and ``never_map_caught`` says the application-level net had nothing to repair.  The
        arithmetic clause is the same claim from the other side -- whatever chrome the instrument
        adds, it has to be the one constant the thresholds were re-anchored to, measured against the
        width the panel ended up with rather than the one that was asked for, or the widths in this
        file are quotable from no run at all.
        """
        payload = self.payload()
        parks = payload.get("parks") or []
        self.assertTrue(parks, "the probe recorded no parks, so nothing can show it never mapped")
        bad = []
        for park in parks:
            if park.get("armed") is not True:
                bad.append("%s armed=%r (WA_DontShowOnScreen was not set before show)"
                           % (park.get("what"), park.get("armed")))
            if park.get("mapped") is not False:
                bad.append("%s mapped=%r (10.114: a capture from a mapped window is invalid)"
                           % (park.get("what"), park.get("mapped")))
        live = payload.get("live") or {}
        self.assertIn("mapped", live,
                      "the docked record carries no mapped flag, so its %d px viewport cannot be "
                      "shown to be frame-free" % MIN_VIEWPORT_W)
        if live.get("mapped") is not False:
            bad.append("live dock mapped=%r" % (live.get("mapped"),))
        cramped = payload.get("cramped") or {}
        self.assertTrue(cramped, "no cramped widths were measured, so the chrome has no evidence")
        for width in sorted(cramped):
            block = cramped[width]
            if block.get("armed") is not True or block.get("mapped") is not False:
                bad.append("cramped-%s armed=%r mapped=%r"
                           % (width, block.get("armed"), block.get("mapped")))
            chrome = int(block["actual_width"]) - int(block["viewport"])
            if chrome != VIEWPORT_CHROME_W:
                bad.append("cramped-%s leaves %d px of chrome against the %d px this file is "
                           "anchored to (viewport %d px)"
                           % (width, chrome, VIEWPORT_CHROME_W, block["viewport"]))
            if block.get("chrome") != chrome:
                bad.append("cramped-%s recorded chrome %r but the record says %d"
                           % (width, block.get("chrome"), chrome))
        self.assertFalse(
            bad,
            "%d of %d measuring windows in this record are not provably unmapped, so the widths "
            "they produced include a frame: %s" % (len(bad), len(parks), "; ".join(bad)))
        caught = payload.get("never_map_caught")
        self.assertIsNotNone(
            caught,
            "the probe recorded no never_map_caught, so a run that needed the backstop could not "
            "say so -- 10.23: an unfed gate is not a passing gate")
        self.assertEqual(
            caught, 0,
            "the never-map net armed %d window(s) that park() had left bare: the probe now "
            "depends on a backstop instead of showing nothing on purpose, and every width in this "
            "record came from a window whose arming was decided at the last moment" % caught)

    def test_the_record_names_the_screen_it_landed_on_and_that_screens_density(self):
        """Rule 3's second half: a screen name without its DPR is not a record.

        The live dock is read back off its own ``windowHandle()`` rather than from the move()
        that asked for it, because the intent is not the measurement -- and the requested
        screen and the screen the window ended up on have to agree before any width below it
        can be quoted.
        """
        payload = self.payload()
        self.second_screen_or_skip(payload)
        live = payload["live"]
        parks = {p["what"]: p for p in payload.get("parks") or []}
        window = parks.get("window")
        self.assertIsNotNone(window, "the probe parked no window, so nothing recorded a screen")
        self.assertTrue(
            live.get("actual_screen"),
            "the docked panel recorded no screen of its own, so its %d px could be read as any "
            "screen's -- 10.114 rule 3" % MIN_VIEWPORT_W)
        self.assertGreater(
            float(live.get("actual_dpr") or 0.0), 0.0,
            "the docked panel recorded a screen with no devicePixelRatio")
        self.assertEqual(
            live["actual_screen"], window["screen"],
            "the probe parked on %r but the measured window reports it is on %r, so the screen "
            "the thresholds came from is not the screen the record names"
            % (window["screen"], live["actual_screen"]))
        for entry in payload.get("cramped") or {}:
            block = payload["cramped"][entry]
            self.assertEqual(
                block.get("screen"), window["screen"],
                "the cramped %s px run measured on %r while the docked run measured on %r, so "
                "the two halves of rule 1 are not the same render"
                % (entry, block.get("screen"), window["screen"]))

    def test_parking_did_not_change_the_width_the_probe_asked_for(self):
        """The trap this suite fell into once, so it is now asserted rather than noticed.

        Moving an already-shown top-level across the 1.75/1.0 boundary makes the platform plugin
        re-apply the frame: measured 2026-12-30, a bare ``AdvancedRenderTab`` handed 300/360/420 px
        came back 308/368/428 px wide and its viewport 8 px wider at every one of them, so the run
        had measured a panel three sizes different from the three it asked for.  Parking before
        ``show()`` keeps the requested width intact, which is the order the probe uses and the order
        this gate holds it to.

        The panel now answers the same three widths with its own floor -- 468 px, the 444 px
        :meth:`atreeviewer.ui.advanced_render.AdvancedRenderTab.row_floor_width` writes the scroll area
        plus the tab's own 24 px of margins (CONTRACT.md 10.116) -- so an exact equality would pin a
        size the product has decided not to accept.  The claim that survives is the one that was ever
        true of the platform, and it is stated as a rule the record has to satisfy rather than as a
        number: the panel never ends up *narrower* than it was handed, and every extra pixel is the
        minimum the panel declares for itself.  A platform that added its 8 px back would fail the
        second clause at 308 != 468 just as loudly as it failed the first, and a floor that silently
        grew past the dock would fail here before it reached a screenshot.
        """
        payload = self.payload()
        wrong = []
        for block in (payload.get("cramped") or {}).values():
            asked, got = block["asked_width"], block["actual_width"]
            floor = block.get("tab_minimum_hint", block.get("row_floor", 0))
            if got < asked:
                wrong.append("%s px asked, %s px measured -- parking shrank the panel"
                             % (asked, got))
            elif got != max(asked, floor):
                wrong.append("%s px asked, %s px measured against the %s px minimum the panel "
                             "states for itself (row floor %s px, viewport %s px)"
                             % (asked, got, floor, block.get("row_floor"), block["viewport"]))
        self.assertFalse(
            wrong,
            "the cramped widths are not the widths the panel was handed, nor the widths the panel "
            "refused them for, so rule 1's reachability claim is about sizes nobody asked for: %s "
            "-- park before show(), and let only the panel's own floor widen it"
            % "; ".join(wrong))

    def test_the_probe_and_the_screenshot_instrument_apply_one_rule(self):
        """Two copies of a rule are two chances to disagree, so the copy is pinned.

        ``tools/arp_ui_shot.py`` owns the capture rule and the probe carries its own because a test
        may not import the tool.  This reads the tool's tree and requires the margin, the
        non-primary choice, the unclamped negative origin, the *arming before the show* and the
        application net to still be what they were when the thresholds in this file were
        re-anchored; a change to either half that the other does not follow turns red here instead
        of producing two families of numbers.  The width clause is the cheapest one to lose and the
        one that silently invalidates the cramped table: if the shipped default widths stop being
        the widths this suite measures, nobody is comparing the same three windows any more.
        """
        self.assertTrue(os.path.isfile(SHOT_TOOL_PATH),
                        "the capture instrument moved, so this pin is pointing at nothing: %s"
                        % SHOT_TOOL_PATH)
        rule = _shipped_park_rule()
        self.assertTrue(rule["has_parker"],
                        "tools/arp_ui_shot.py no longer defines park_on_secondary, which is the "
                        "shared half of 10.114; either restore it or move this pin to whatever "
                        "replaced it -- do not delete the requirement")
        self.assertEqual(
            rule["margin"], PARK_MARGIN,
            "the shipped instrument parks at a %s px margin and the probe at %s px, so a repro "
            "and a run of the suite are not looking at the same placement"
            % (rule["margin"], PARK_MARGIN))
        self.assertTrue(rule["uses_geometry_origin"],
                        "park_on_secondary no longer moves to the chosen screen's own origin, "
                        "which is the half of 10.114 rule 2 a left-hand negative x depends on")
        self.assertFalse(rule["clamps_to_zero"],
                         "park_on_secondary clamps the screen origin to zero again, and a "
                         "left-hand secondary at x = -1920 becomes an off-screen window")
        self.assertTrue(
            rule["has_show_parked"],
            "show_on_secondary is gone from the shipped instrument, and it is the half the rule "
            "actually depends on -- park_on_secondary alone runs after the window has mapped")
        self.assertTrue(
            rule["arm_before_show"],
            "show_on_secondary no longer sets WA_DontShowOnScreen before it calls show(), which is "
            "the exact regression 10.114 was written against: the window maps on the primary "
            "screen for one frame and every viewport in this file is 8 px wrong")
        self.assertFalse(
            rule["arms_after_show"],
            "the arming in show_on_secondary moved behind the show() again")
        self.assertTrue(rule["sets_screen"],
                        "show_on_secondary stopped calling windowHandle().setScreen(), so a "
                        "capture comes back at the primary's DPR 1.75 instead of the parked "
                        "screen's 1.0")
        self.assertTrue(rule["has_never_map"],
                        "install_never_map was removed from the instrument; without it a probe "
                        "that forgets one park has no backstop, which is the hole 10.114 closed")
        self.assertTrue(rule["net_arms"] and rule["net_on_app"],
                        "install_never_map no longer arms an unshown top-level from an "
                        "application-level filter (arms=%s on_app=%s), so it protects nothing"
                        % (rule["net_arms"], rule["net_on_app"]))
        self.assertTrue(rule["net_counts"],
                        "install_never_map stopped counting guard.caught, so a run can no longer "
                        "say whether the net was needed -- and this suite asserts that count is 0")
        self.assertEqual(
            rule["default_widths"], ",".join(str(w) for w in CRAMPED_WIDTHS),
            "the instrument grabs at DEFAULT_WIDTHS = %r while this suite measures %s, so the "
            "screenshots and the thresholds are not the same three windows"
            % (rule["default_widths"], ", ".join(str(w) for w in CRAMPED_WIDTHS)))
        self.assertEqual(
            rule["default_height"], 780,
            "DEFAULT_HEIGHT moved to %r while every demand in this file was read at 780 px tall, "
            "so the vertical half of the layout is no longer the one that was measured"
            % (rule["default_height"],))

    def test_the_probe_child_is_the_rule_it_claims_to_apply(self):
        """The copy inside the child is what this suite actually measures with, so it is read too.

        Pinning ``tools/arp_ui_shot.py`` proves nothing about a child that re-implements the rule
        in a string, and contract 7 is exactly why it re-implements it.  Three clauses, in the order
        they can fail: the child's ``park()`` arms before it shows, the net is installed on the
        application before any window is built, and no other place in the child shows a top-level
        at all -- the last one is what stops the next edit from adding a bare ``show()`` that the
        pinned half would never notice.
        """
        tree = ast.parse(_PROBE_SOURCE, filename="<arp ui probe child>")
        park = next((n for n in ast.walk(tree)
                     if isinstance(n, ast.FunctionDef) and n.name == "park"), None)
        self.assertIsNotNone(park, "the probe child no longer has a park() function")
        arm = _first_attr_line(park, "WA_DontShowOnScreen")
        shown = [line for _owner, line in _calls(park, "show") if line]
        self.assertIsNotNone(arm, "park() never touches WA_DontShowOnScreen")
        self.assertTrue(shown, "park() never calls show(), so nothing was measured on a layout")
        self.assertLess(
            arm, min(shown),
            "the child arms WA_DontShowOnScreen on line %s, after the show() on line %s: the "
            "window maps first and the parked screen only arrives afterwards"
            % (arm, min(shown)))
        self.assertTrue(any(isinstance(n, ast.Attribute) and n.attr == "setScreen"
                           for n in ast.walk(park)),
                        "park() stopped pointing the platform window at the capture screen, so "
                        "the DPR recorded next to every width is the primary's")
        made = [line for owner, line in _calls(tree, "QApplication") if owner is None]
        installed = [line for owner, line in _calls(tree, "installEventFilter")
                     if owner in (None, "<module>")]
        self.assertTrue(installed,
                        "the child installs no application-level event filter, so 10.114's net is "
                        "documented here and not applied")
        self.assertTrue(made,
                        "the child never creates the QApplication this pin is ordered against")
        self.assertLess(
            min(made), min(installed),
            "the net is installed before the QApplication exists (line %s against %s), which "
            "cannot filter anything" % (min(installed), min(made)))
        owners = sorted({owner for owner, _line in _calls(tree, "show") if owner != "park"})
        self.assertEqual(
            owners, [],
            "the child shows a top-level outside park() in %s, which is a window nobody parked and "
            "no record of mapped False" % owners)
        held = [n.attr for n in ast.walk(tree)
                if isinstance(n, ast.Attribute) and n.attr == "_arp_never_map_guard"]
        self.assertTrue(held,
                        "the child keeps no Python reference to its event filter, so the garbage "
                        "collector can free it mid-run and leave Qt with a dangling receiver")


# ---------------------------------------------------------------------------
# the allow-list itself
# ---------------------------------------------------------------------------

#: Gates that read the live panel, mapped to a function returning their offender keys.  A
#: test asserts against the same measurement, so the audit below cannot disagree with it.
_EVALUATORS = {
    "row-width": lambda payload: set(
        key for key, entry in payload["rows"].items() if entry["demand"] > MIN_VIEWPORT_W),
    "prose": lambda payload: set(
        _prose_key(entry["text"]) for entry in payload["prose"])
        if len(payload["prose"]) > PROSE_LABEL_LIMIT else set(),
    "numeric-size": _numeric_size_offenders,
    "display-token": lambda payload: set(_display_token_sites(payload)),
    "tooltip": lambda payload: {"panel:tooltip-ceiling"}
        if any(entry["length"] > _arp_params().HINT_LIMIT for entry in payload["tooltips"])
        else set(),
    "spin-arrow": _spin_arrow_offenders,
    "hint-jargon": lambda payload: set(_hint_jargon_sites()),
    "label-length": lambda payload: set(
        "label:" + item.name for item in _arp_params().ARP_PARAMS
        if len(item.label) > _label_limit()),
    "wheel": lambda payload: _wheel_offenders(),
}


#: The ruling document, read as text the way ``tests/test_cli_end_to_end.py`` reads it.  Never
#: imported, never written: this is the only place the fleet's owner names are checked against the
#: thing that assigned them.
CONTRACT_PATH = os.path.join(ROOT, "docs", "CONTRACT.md")
#: The ruling this suite is.  Its section is where the round-3 slots are enumerated, so the
#: allow-list can name an owner without this file keeping a second copy of the fleet table.
OWN_RULING = "10.115"


def _contract_ledger():
    """What ``docs/CONTRACT.md`` heads, and the slots ruling 10.115 lists, without parsing prose."""
    text = _read(CONTRACT_PATH)
    heads = re.findall(r"(?m)^## +([0-9]+(?:\.[0-9]+)+)", text)
    slots = []
    guard = ""
    marker = "## %s " % OWN_RULING
    if marker in text:
        start = text.index(marker)
        rest = text[start + len(marker):]
        cut = re.search(r"(?m)^## ", rest)
        guard = text[start:start + len(marker) + (cut.start() if cut else len(rest))]
        slots = re.findall(r"dev[1-9] / [A-Za-z0-9][A-Za-z0-9._-]*", guard)
    return {"headings": heads, "duplicates": sorted(
                n for n, count in collections.Counter(heads).items() if count > 1),
            "guard": guard, "slots": sorted(set(slots))}


class PendingAllowListTest(_Guard):
    """The list is a work order, and a work order has to be able to close."""

    def run(self, result=None):
        """Warm the shared probe before the audit, so the gate sweep measures one panel."""
        _live()
        return unittest.TestCase.run(self, result)

    def test_every_parked_case_is_still_something_the_product_owes(self):
        """An entry whose defect has been fixed is a gate that has stopped running.

        This is the argument ``tests/test_static_checks.py`` makes about its own Qt whitelist:
        an exemption that no longer exempts anything is not harmless, it is a rule gone quiet
        while still looking intact.  Every gate above is recomputed from the same functions the
        tests assert against, so a landed fix turns its parked row into a failure here and the
        checklist shrinks by itself.
        """
        payload, error = _live()
        if payload is None:
            self.skipTest("no live panel, so the allow-list could not be audited and every "
                          "parked entry would be an unverified exemption: %s" % error)
        stale = []
        for entry in KNOWN_PENDING:
            found = set(_EVALUATORS[entry.gate](payload))
            _Guard.OBSERVED[entry.gate] = found
            if entry.key not in found:
                stale.append("%s -> %s (owner %s)" % (entry.gate, entry.key, entry.owner))
        self.assertFalse(
            stale,
            "KNOWN_PENDING still parks cases nothing is failing any more, which means those "
            "guards are asserting nothing: %s -- delete the row, the code has landed"
            % ", ".join(stale))

    def test_every_parked_case_names_an_owner_and_quotes_a_measurement(self):
        """A parked case without an owner is a defect nobody is going to ask about.

        The ``why`` has to carry a number or a file, because "it is like this today" is what a
        comment says when nobody measured it, and 10.23 is the ruling that an unmeasured claim
        is not evidence.
        """
        seen = collections.Counter((entry.gate, entry.key) for entry in KNOWN_PENDING)
        doubled = sorted("%s -> %s" % pair for pair, count in seen.items() if count > 1)
        self.assertFalse(doubled,
                         "the allow-list parks the same case twice, so it overstates the debt: "
                         "%s" % doubled)
        weak = []
        for entry in KNOWN_PENDING:
            if not entry.owner.strip() or not entry.why.strip():
                weak.append("%s (no owner or no reason)" % entry.key)
            elif not re.search(r"\d|\.py|px|chars", entry.why):
                weak.append("%s (no measurement in the why)" % entry.key)
        self.assertFalse(weak, "allow-list entries that name no owner or quote no number: %s"
                         % weak)

    def test_the_gates_the_allow_list_uses_are_all_gates_this_file_actually_runs(self):
        """A typo in ``gate=`` would park a defect nobody is watching.

        Checked against the gate names the tests pass to :meth:`_Guard.check`, so an entry
        cannot point at a spelling that no assertion produces.
        """
        evaluated = set(_EVALUATORS)
        parked = set(entry.gate for entry in KNOWN_PENDING)
        checked = _asserted_gates()
        if not parked:
            # The ledger reached zero, and the zero has to be measured rather than taken on
            # trust: every gate recomputes its offenders on the live tree, so an empty list
            # with a live defect behind it fails here as "empty but unearned" and the same
            # defect fails its own gate as an unparked violation.  Without the live panel
            # this audit cannot tell an earned zero from an unaudited one, so it skips the
            # way the stale check below does.
            payload, error = _live()
            if payload is None:
                self.skipTest("no live panel, so an empty allow-list could not be measured "
                              "as earned rather than assumed: %s" % error)
            owed = set()
            for gate, evaluator in sorted(_EVALUATORS.items()):
                found = set(evaluator(payload))
                _Guard.OBSERVED[gate] = found
                owed |= found
            self.assertEqual(
                owed, set(),
                "KNOWN_PENDING holds nothing but the gates still measure %d offender(s): %s -- "
                "an empty ledger must be earned on the live tree, and a defect this audit "
                "cannot see is a rule gone quiet"
                % (len(owed), sorted(owed)))
        self.assertEqual(
            parked - checked, set(),
            "KNOWN_PENDING parks entries under a gate no test in this file asserts, which means "
            "the entry exempts nothing and the gate is not being run: %s"
            % sorted(parked - checked))
        self.assertEqual(
            evaluated - checked, set(),
            "an evaluator exists for a gate no test asserts, so the audit measures a defect "
            "nobody is guarding: %s" % sorted(evaluated - checked))
        self.assertEqual(
            checked - evaluated, set(),
            "a test asserts a gate the audit cannot recompute, so its parked entries could "
            "never be shown stale: %s" % sorted(checked - evaluated))
        for gate in sorted(parked):
            self.assertTrue(callable(_EVALUATORS[gate]), "gate %r is not callable" % gate)

    def test_every_parked_case_names_a_ruling_that_exists_and_a_slot_the_ruling_lists(self):
        """Two ways a ledger entry decays: a number nobody wrote, and an owner nobody assigned.

        ``BLOCKED(owner X, contract N)`` is only actionable while both halves resolve.  The
        contract is checked against the headings of ``docs/CONTRACT.md``, and the owner against the
        slots enumerated by this suite's own ruling -- which is why 10.115 carries the fleet table
        instead of this file doing it: a second copy of the assignment is a second authority, the
        same fault rule 3 bans for a width and rule 2 for a label ceiling.  A parked row that
        points at a ruling nobody wrote would read as blocked forever and be closed by nobody.
        """
        self.assertTrue(os.path.isfile(CONTRACT_PATH),
                        "the contract document moved, so this audit points at nothing: %s"
                        % CONTRACT_PATH)
        ledger = _contract_ledger()
        self.assertTrue(ledger["headings"],
                        "docs/CONTRACT.md heads no numbered section at all, so no parked row "
                        "could be checked against it")
        self.assertTrue(
            ledger["slots"],
            "ruling %s lists no fleet slot, so this audit has nothing to check owners against and "
            "the blocked ledger would name owners nobody assigned" % OWN_RULING)
        bad = []
        for entry in KNOWN_PENDING:
            if entry.contract not in ledger["headings"]:
                bad.append("%s -> contract %s, which docs/CONTRACT.md does not head"
                           % (entry.key, entry.contract))
            if entry.owner not in ledger["slots"]:
                bad.append("%s -> owner %r, which ruling %s does not list as a slot"
                           % (entry.key, entry.owner, OWN_RULING))
        self.assertFalse(
            bad,
            "%d allow-list rows cannot be acted on: %s" % (len(bad), "; ".join(sorted(bad))))

    def test_the_contract_heads_each_ruling_number_once(self):
        """A ruling that is numbered twice cannot be quoted.

        This suite was inherited with ``## 10.114`` in the document twice -- once the capture rule,
        once the guard instrument -- and every sentence since that said "10.114" had to be read
        twice to know which one it meant, including the ones inside this file.  The collision is
        what 10.115 is for, and this is the cheap structural check that stops it coming back: the
        section numbers in ``docs/CONTRACT.md`` are the citation keys the blocked ledger, the
        commit messages and the debt rows all use, so a duplicate is a broken reference, not a
        formatting preference.
        """
        self.assertTrue(os.path.isfile(CONTRACT_PATH), "no contract document at %s" % CONTRACT_PATH)
        ledger = _contract_ledger()
        self.assertGreater(
            len(ledger["headings"]), 50,
            "only %d numbered sections were read from docs/CONTRACT.md, which is far short of the "
            "10.115 the file is expected to reach -- the heading pattern this audit uses has "
            "probably stopped matching how sections are written" % len(ledger["headings"]))
        self.assertEqual(
            ledger["duplicates"], [],
            "docs/CONTRACT.md heads these section numbers more than once, so a citation to them is "
            "ambiguous: %s" % ", ".join(ledger["duplicates"]))
        self.assertIn(
            OWN_RULING, ledger["headings"],
            "this suite cites ruling %s as its owner and the document has no such heading"
            % OWN_RULING)


if __name__ == "__main__":
    unittest.main(verbosity=2)
