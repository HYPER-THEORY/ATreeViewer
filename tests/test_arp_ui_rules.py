"""The nine Advanced Render UI rules, written down as machine guards (owner: dev7).

Run it directly, no pytest::

    py -3.11 tests/selftest.py --suite arp_ui_rules --budget 300 --quiet

The user rejected the Advanced Render panel with nine defects and then ruled that the same
nine are app-wide shape rules rather than taste (CONTRACT.md 10.113 writes down several of
them).  This file is the part of that order a machine can hold: every rule becomes an
assertion, so a fix cannot quietly walk back, and the agents rewriting the panel get a
checklist they can run against their own branch.

Nine groups, one class each

``RowWidthDemandTest`` -- rule 1
    A row may not demand more width than the panel is ever going to hand it.  The threshold
    is :data:`MIN_VIEWPORT_W`, measured off a live window rather than typed in, and the
    sharper half of the claim is that the panel must not *hide* that demand: the scroll area
    has to carry it up into the layout, which is what the dock floor ruling 10.113 records
    exists for.
``RowLabelLengthTest`` -- rule 2
    ``params.py`` is the one source of row labels, so a length ceiling is a rule and not a
    wish.  :data:`LABEL_LIMIT` is pinned at the longest label the shortened table ships.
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
    asked another owner for.
``NumericColumnTest`` -- rule 7
    One field size, one column: every numeric field carries the same floor, and a float
    row's box ends above the same pixel as a colour row's third box.
``PaintedArrowTest`` -- rule 8
    ``QStyleSheetStyle`` stops delegating an arrow the moment a sheet names it, so an arrow
    is either painted by the widget or it is an empty box.  The sheet may not buy one from a
    file either: 10.32 forbids an asset directory.
``TokenDisplayTest`` -- rule 9
    An abbreviation is displayed in caps and stored in lower case, and both halves are
    pinned, because the lower-case spelling is the ``arp`` grammar, the ABI encoding and the
    bytes already inside saved sessions.  Nothing here may be read as a licence to uppercase
    a value.

Why the live half runs in a child process
    Most of these rules are claims about laid-out pixels, so they need a real
    ``QApplication``, the real ``windows`` platform plugin (``offscreen`` answers different
    sizes and would make the assertions lie) and the real ``QStyleSheetStyle``.  This module
    deliberately never imports the binding itself: contract 7 keeps Qt inside the ui layer,
    ``tests/test_static_checks.py`` enforces that with an enumerated whitelist this file is
    not on and may not add itself to, and the same ruling keeps ``tools/**`` out of the self
    test path.  So one child boots Qt once, walks the panel twice and prints one JSON
    document -- which is also what makes this suite far cheaper than the screenshot
    instrument whose numbers it mirrors.

``KNOWN_PENDING``
    The panel is being rewritten right now by other owners, so a guard that went red on
    today's main would be noise rather than a report.  Every case this tree still owes is
    parked in one allow-list below, each entry naming its gate, its owner slot and the
    measurement it came from, and ``PendingAllowListTest`` turns any entry that has already
    been fixed back into a failure.  A parked entry is a gate that is not yet holding, and
    10.23 is explicit that a skipped gate is not a passed one: the list is the work order,
    and this suite is green only for as long as the list is exactly the debt.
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

from atreeviewer.ui import theme  # noqa: E402  (Qt-free at module scope: build_qss is text)

UI_DIR = os.path.join(ROOT, "atreeviewer", "ui")
PANEL_PATH = os.path.join(UI_DIR, "advanced_render.py")
ICONS_PATH = os.path.join(UI_DIR, "icons.py")
README_PATH = os.path.join(ROOT, "README.md")

#: The width the Advanced Render viewport is handed at the app's real usable minimum,
#: measured 2026-12-30 on this desktop (Windows 10.0.22631, PySide6 6.11.2, Qt 6.11.2,
#: QT_QPA_PLATFORM=windows, style QStyleSheetStyle, DPR 1.75, Segoe UI 12 px from the sheet):
#: a ``MainWindow`` with all four tabs mounted in the shipped arrangement squeezes down to a
#: 743 px window, the Advanced Render dock holds 650 px of it, ``dock_manager`` writes the
#: scroll area a 626 px floor (the body's own 614 plus the 12 px vertical bar it promises),
#: and the viewport that survives that chrome is 614 px -- which is also the demand of the
#: widest row, ``light.dir``.  That number is this constant.  It is a ceiling, not an
#: aspiration: a row asking for more than 614 either clips or widens the whole window, and
#: those are the same defect with the complaint moved to the frame.
MIN_VIEWPORT_W = 614
#: The window's measured minimum at the same moment, kept so a failure can say what the
#: panel costs the frame instead of leaving the reader to rebuild the arithmetic.
MIN_WINDOW_W = 743
#: The longest label the shortened parameter table ships.  Measured 2026-12-30 over all 50
#: rows of ``params.ARP_PARAMS``: labels run 8 to 17 characters and three sit at the top
#: (``GTAO Height Scale``, ``Contact Thickness``, ``Ambient Intensity``).  Pinned at the
#: measurement rather than above it -- a ceiling nobody is near is the ceiling that gets
#: raised the first time it is in the way.  18 means reword the row, not widen the column,
#: because widening the column is rule 1's defect arriving from the other side.
LABEL_LIMIT = 17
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
#: ``_ARPSpinBox`` widgets all report ``minimumWidth() == 0`` and are then painted between
#: 110 and 144 px wide depending on how many decimals the row asks for, so "one size" is not
#: a claim about today -- it is a claim about a floor.  96 sits below every box the panel
#: draws now and above the width at which ``-16.000`` stops fitting, so it cannot be met by
#: shrinking the fields into each other.
SPIN_MIN_W = 96
#: Panel widths the review was shot at: narrower than the panel wants, the width it was drawn
#: at in the report, and a generous dock.  Used for the reachability half of rule 1.
CRAMPED_WIDTHS = (300, 360, 420)
#: Seconds one Qt child is allowed before the suite calls it dead.  A full probe costs about
#: 2 s on this box, so this is a wall rather than a budget.
PROBE_TIMEOUT_S = 180

Pending = collections.namedtuple("Pending", "gate key owner why")

#: Everything today's main still owes, one row per owed thing, keyed by the string the gate
#: that finds it prints.  Keys deliberately carry no line number: a fix that shifts a call by
#: six lines must not both unpark and stale an entry.  Delete a row when the code lands --
#: ``PendingAllowListTest`` fails on an entry that no longer has a defect behind it, so this
#: list cannot quietly become a permanent exemption, and it cannot grow without naming an
#: owner.
KNOWN_PENDING = (
    Pending(
        gate="numeric-size", key="panel:spin-minimum-width", owner="dev7 / arp-ui-widgets",
        why="no numeric field carries a minimum width at all (measured minimumWidth() == 0 on "
            "all 40 fields), so the boxes in the same column are painted 110, 116, 123, 129, "
            "135, 136 and 144 px wide depending on the row's decimals"),
    Pending(
        gate="spin-arrow", key="panel:spin-arrow-painting", owner="dev3 / arp-ui-theme",
        why="the sheet places QSpinBox::up-arrow and ::down-arrow in a 7x4 box and stops "
            "delegating them there, and nothing paints them: icons.py has ThemedComboBox for "
            "the combo glyph and no spin subclass at all, so the column draws as an empty "
            "grey strip with a seam in it (seen in row_float.png, row_dir.png)"),
    Pending(
        gate="prose", key="prose:Channel selection does not apply here",
        owner="dev6 / arp-ui-prose",
        why="137 chars of prose printed as a QLabel under the rows (INERT_NOTES); the user "
            "ordered this paragraph deleted verbatim (10.113 clause one)"),
    Pending(
        gate="prose", key="prose:Debug layers do not apply here",
        owner="dev6 / arp-ui-prose",
        why="120 chars of prose printed as a QLabel under the rows, the second of the three "
            "paragraphs the user ordered deleted"),
    Pending(
        gate="prose", key="prose:Nothing on this panel has an effect yet",
        owner="dev6 / arp-ui-prose",
        why="246 chars (MASTER_OFF_NOTE) printed as arpGateNote; the third paragraph the user "
            "ordered deleted, and the reason the panel's inertness has to reach the status bar "
            "and the tooltip instead of the layout"),
    Pending(
        gate="tooltip", key="panel:tooltip-ceiling", owner="dev6 / arp-ui-prose",
        why="the panel hands a control the parameter's description rather than its hint: on a "
            "live docked panel 117 of 189 tooltips run past params.HINT_LIMIT of 80, longest "
            "302 chars and median 164, because _single_line defaults to a 200 char cut and "
            "_marked_tip then prepends a gate sentence"),
    Pending(
        gate="hint-jargon", key="hint:shadow.mode", owner="dev6 / arp-ui-params",
        why="the hint runs 66 chars and spells vsm the way the table stores it; a tooltip is UI "
            "text and the display form of an abbreviation is the caps (10.113 clause five)"),
    Pending(
        gate="hint-jargon", key="hint:shadow.blocker", owner="dev6 / arp-ui-params",
        why="the hint runs 56 chars and spells pcf, pcss and vsm in their stored lower case, "
            "while the same group's label prints VSM in advanced_render.py's rows"),
    Pending(
        gate="hint-jargon", key="hint:tone.operator", owner="dev6 / arp-ui-params",
        why="the hint runs 65 chars and spells aces, filmic and reinhard in their stored lower "
            "case, 4 tokens where arp_strings.DISPLAY_TOKENS already has a display form"),
    Pending(
        gate="display-token", key="combo:arpMode_shadow_mode", owner="dev7 / arp-ui-widgets",
        why="the drop-down lists all 3 items as pcf / pcss / vsm while the AO group two rows "
            "above prints GTAO, DFAO and TAA; itemData must stay the stored token, only "
            "itemText moves"),
    Pending(
        gate="display-token", key="combo:arpMode_tone_operator", owner="dev7 / arp-ui-widgets",
        why="the drop-down lists all 4 items as aces / filmic / none / reinhard, the same defect "
            "on the other mode row of advanced_render.py; itemData must stay the stored token"),
    Pending(
        gate="wheel", key="atreeviewer/ui/advanced_render.py:QSlider",
        owner="dev7 / arp-ui-widgets",
        why="advanced_render.py builds a bare QSlider for every float row, and a slider is the "
            "worst control to meet a stray notch with: one scroll steps it and the row writes "
            "the result to the session (10.113 clause four names this line)"),
    Pending(
        gate="wheel", key="atreeviewer/ui/advanced_render.py:QCheckBox",
        owner="dev7 / arp-ui-widgets",
        why="advanced_render.py line 855 builds a bare QCheckBox, which is born Qt.WheelFocus, "
            "so the hover moves the focus cursor even though the button itself ignores the "
            "notch; the fix is the same StrongFocus line icons.py ThemedComboBox already "
            "carries, not a behaviour change"),
    Pending(
        gate="wheel", key="atreeviewer/ui/material_editor.py:QCheckBox", owner="dev3",
        why="material_editor.py line 701 builds the same bare QCheckBox outside the ARP panel; "
            "the rule is app-wide, so this is recorded to say where the remaining site is"),
)

# A gate with no parked entry -- row width, alignment, headings, the radius and palette
# sweeps, the arrow asset ban, the README grammar -- is green today and asserted with no
# exemption at all.  There is deliberately no second list of gate names here: the only
# registry is KNOWN_PENDING above, and ``PendingAllowListTest`` cross-checks its gate names
# against the assertions that actually call them.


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
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication, QComboBox, QFrame, QLabel, QWidget
    from atreeviewer.ui import advanced_render as ar
    from atreeviewer.ui import theme
    from atreeviewer.ui.facade import FakeController
    from atreeviewer.ui.main_window import MainWindow
except Exception as exc:  # the binding is not installed, or this tree will not import
    out["errors"].append("import: %s: %s" % (type(exc).__name__, exc))
    out["unavailable"] = True
else:
    out["unavailable"] = False

if not out["unavailable"]:
    app = QApplication.instance() or QApplication([])
    out["qss_bytes"] = len(theme.apply_theme(app) or "")
    out["platform"] = str(app.platformName())
    out["style"] = str(app.style().metaObject().className())
    out["dpr"] = float(app.primaryScreen().devicePixelRatio())

    def pump(times):
        for _ in range(times):
            app.processEvents()

    def box(widget):
        return {"x": int(widget.x()), "w": int(widget.width()),
                "minw": int(widget.minimumWidth()),
                "maxw": int(widget.maximumWidth()),
                "hint": int(widget.minimumSizeHint().width()),
                "cls": str(widget.metaObject().className())}

    def row_map(tab):
        """Per parameter: the row's own demand and the box of every control it holds."""
        rows = {}
        for key in list(getattr(tab, "_order", []) or []):
            row = tab._rows.get(key)
            host = getattr(row, "host", None)
            if host is None:
                continue
            entry = {"demand": int(host.minimumSizeHint().width()), "row": box(host),
                     "kind": str(getattr(getattr(row, "spec", None), "kind", "")),
                     "label": str(getattr(getattr(row, "spec", None), "label", "")),
                     "controls": {}}
            for slot in ("name_label", "check", "slider", "spin", "combo", "swatch", "reset"):
                widget = getattr(row, slot, None)
                if widget is not None:
                    entry["controls"][slot] = box(widget)
            for index, widget in enumerate(list(getattr(row, "axes", None) or [])[:3]):
                entry["controls"]["axis%d" % index] = box(widget)
            rows[key] = entry
        return rows

    def panel_shape(tab, rows):
        """Headings, prose, combos, tooltips: what the built panel says about itself."""
        shape = {"headings": [], "rules": 0, "prose": [], "combos": [], "tooltips": []}
        row_hosts = set()
        for key in list(getattr(tab, "_order", []) or []):
            row = tab._rows.get(key)
            if row is not None and row.host is not None:
                row_hosts.add(id(row.host))
        for label in tab.host.findChildren(QLabel):
            text = str(label.text() or "")
            name = str(label.objectName() or "")
            if name.startswith("arpHeading_"):
                sheet = str(label.styleSheet() or "")
                colour = re.search(r"color:\\s*(#[0-9A-Fa-f]{3,8})", sheet)
                shape["headings"].append({"name": name, "text": text,
                                          "bold": bool(label.font().bold()),
                                          "colour": colour.group(1) if colour else "",
                                          "visible": bool(label.isVisible())})
                continue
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
        window.show()
        pump(12)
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

    # ---- a bare tab at three widths, where a row can still be cut -----------------
    try:
        cramped = {}
        for width in __CRAMPED_WIDTHS__:
            tab = ar.AdvancedRenderTab(controller=None)
            tab.resize(width, 780)
            tab.show()
            pump(12)
            viewport = int(tab.scroll.viewport().width())
            rows = row_map(tab)
            cramped[str(width)] = {
                "viewport": viewport,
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

print("@@ATREEVIEWER_ARP_UI_PROBE_BEGIN@@")
print(json.dumps(out))
print("@@ATREEVIEWER_ARP_UI_PROBE_END@@")
'''.replace("__CRAMPED_WIDTHS__", repr(CRAMPED_WIDTHS))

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
EDITABLE = ("QSlider", "QComboBox", "QSpinBox", "QDoubleSpinBox", "QCheckBox")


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
    exactly how the three shipped wheel-safe wrappers (``_ARPSpinBox``, the material editor's
    ``_SpinBox``, ``icons.ThemedComboBox``) are written.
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
    """Is there any class under ``atreeviewer/ui`` that draws a spin arrow?"""
    icons_tree = _tree(ICONS_PATH)
    spin_classes = []
    for node in ast.walk(icons_tree):
        if isinstance(node, ast.ClassDef):
            bases = {base.id for base in node.bases if isinstance(base, ast.Name)}
            if bases & {"QSpinBox", "QDoubleSpinBox", "QAbstractSpinBox"}:
                spin_classes.append(node.name)
    painted = []
    for path in _ui_files():
        try:
            tree = _tree(path)
        except (SyntaxError, ValueError):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            bases = {base.id for base in node.bases if isinstance(base, ast.Name)}
            if not (bases & {"QSpinBox", "QDoubleSpinBox", "QAbstractSpinBox"}):
                continue
            if any(isinstance(child, ast.FunctionDef) and child.name == "paintEvent"
                   for child in node.body):
                painted.append("%s.%s" % (os.path.basename(path), node.name))
    return {"spin_subclasses": spin_classes, "spin_painters": painted}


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


def _numeric_floors(payload):
    """The ``minimumWidth`` of every numeric field the panel built."""
    floors = {}
    for key, entry in payload["rows"].items():
        for slot, box in entry["controls"].items():
            if slot == "spin" or slot.startswith("axis"):
                floors["%s.%s" % (key, slot)] = box["minw"]
    return floors


def _numeric_size_offenders(payload):
    """Which half of rule 7 a panel is failing, because the two need different follow-ups.

    No shared floor at all -- today's state, with every field at 0 -- is the parked debt.  A
    single shared floor that is merely *small* is a different thing: someone wrote the fix and
    argued a number, so it comes back unparked and forces the number to be discussed rather
    than letting a 48 px column pass as done.
    """
    floors = sorted(set(_numeric_floors(payload).values()))
    if len(floors) == 1 and floors[0] >= SPIN_MIN_W:
        return set()
    if len(floors) == 1 and floors[0] == 0:
        return {"panel:spin-minimum-width"}
    if floors and min(floors) > 0:
        return {"panel:spin-floor-too-small:%d" % floors[0]}
    return {"panel:spin-minimum-width"}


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
                "different sizes than the shipped style -- the same panel reports 707 px there "
                "against 614 px here -- so a width claim read off it would be a claim about the "
                "plugin (the brief's standing instruction: QT_QPA_PLATFORM=windows)"
                % payload.get("platform"))
        return payload

    def parked(self, gate: str) -> set:
        return set(entry.key for entry in KNOWN_PENDING if entry.gate == gate)

    def note(self, gate: str, keys) -> str:
        """Name the owner slot behind each parked key, so a failure reads as a work order."""
        wanted = set(keys)
        rows = ["%s -> %s" % (entry.key, entry.owner) for entry in KNOWN_PENDING
                if entry.gate == gate and entry.key in wanted]
        return " | parked for: " + "; ".join(sorted(rows)) if rows else ""

    def check(self, gate: str, offenders, subject: str):
        """Assert the gate, allowing only what :data:`KNOWN_PENDING` parks for it."""
        found = set(str(key) for key in offenders)
        _Guard.OBSERVED[gate] = found
        unparked = sorted(found - self.parked(gate))
        self.assertFalse(
            unparked,
            "%s: %d unparked violation(s) %s%s"
            % (subject, len(unparked), unparked,
               self.note(gate, found & self.parked(gate))))


# ---------------------------------------------------------------------------
# rule 1 -- no control may demand more width than the panel can give
# ---------------------------------------------------------------------------

class RowWidthDemandTest(_Guard):
    """Every row has to fit the room the application is ever going to hand it."""

    def test_no_row_asks_for_more_width_than_the_viewport_holds_at_the_apps_minimum(self):
        """The review's first defect, expressed as a number: a row's demand against 614 px.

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

        A bare tab resized to 300 px does clip -- measured 2026-12-30, every one of the 50 rows
        demands more than a 300 px viewport and the tab's own minimum hint is far below what it
        holds, because that is exactly what a scroll area does to a demand.  Nothing in the
        shipped application ever shows a tab that way: the dock floor and the window minimum
        stand between the user and that state.  This asserts the promise that stands, and
        reports the rows that only fit the panel and not the viewport while it is at it, since
        that set is the one the review was about.
        """
        payload = self.live()
        live = payload["live"]
        self.assertLessEqual(
            live["window_minimum_hint"], MIN_WINDOW_W,
            "the window now refuses to shrink below %d px against the %d px measured on "
            "2026-12-30: the ARP panel started costing the frame room, which is rule 1's "
            "defect with the complaint moved from the row to the window.  Either narrow the "
            "rows or raise MIN_WINDOW_W together with a ruling that says the frame may pay it"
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
        """No label is longer than the longest one the shortened table ships.

        Measured 2026-12-30 over all 50 rows: labels run 8 to 17 characters with three at the
        ceiling, which is what the shortening pass left behind.  :data:`LABEL_LIMIT` is pinned
        at that measurement, so the guard fails on the row that has to be reworded instead of
        on the column that has to be widened.
        """
        module = _arp_params()
        long = sorted((len(item.label), item.name, item.label) for item in module.ARP_PARAMS
                      if len(item.label) > LABEL_LIMIT)
        self.assertFalse(
            long,
            "labels over LABEL_LIMIT = %d characters: %s (longest today: %d)"
            % (LABEL_LIMIT,
               ", ".join("%s (%d) %r" % row for row in long),
               max(len(item.label) for item in module.ARP_PARAMS)))

    def test_the_labels_the_panel_prints_are_the_labels_the_table_declares(self):
        """``params.py`` is the single source, so a row may not be reworded panel-side."""
        module = _arp_params()
        payload = self.live()
        drifted = sorted("%s: panel %r table %r" % (key, entry["label"], module.spec(key).label)
                         for key, entry in payload["rows"].items()
                         if entry["label"] != module.spec(key).label)
        self.assertFalse(drifted, "rows whose printed label is not the table's: %s" % drifted)

    def test_no_label_is_wider_than_the_fixed_name_column_that_has_to_hold_it(self):
        """The pixel half of the same rule: the words must fit the column they are given.

        The name label is handed ``ROW_LABEL_W`` with ``setFixedWidth``, so a label whose own
        minimum hint exceeds it is cut rather than wrapped -- and the row's demand grows
        instead of its name becoming readable, which is rule 1 arriving from rule 2.
        """
        payload = self.live()
        column = payload["label_width_constant"]
        self.assertGreater(column, 0, "ROW_LABEL_W read as %d, so the column has no width" % column)
        clipped = sorted("%s wants %d px" % (key, entry["controls"]["name_label"]["hint"])
                         for key, entry in payload["rows"].items()
                         if "name_label" in entry["controls"]
                         and entry["controls"]["name_label"]["hint"] > column)
        self.assertFalse(clipped,
                         "name labels wanting more than the %d px column gives them: %s"
                         % (column, clipped))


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
        """The accent is a per-level affordance, and a rule under everything is no accent."""
        payload = self.live()
        sections = [h for h in payload["headings"] if h["bold"]]
        self.assertEqual(
            payload["rules"], len(sections),
            "the panel drew %d arpRule_ frames for %d section headings; a sub-section that "
            "grows a rule has stopped being a sub-section, and a section that lost one lost "
            "its only non-text affordance" % (payload["rules"], len(sections)))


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
        2026-12-30: 117 of 189 tooltips exceed the ceiling, the longest at 302 characters and
        the median at 164, which is why this case is parked with its number instead of being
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
        that no bare Qt control is constructed in ``atreeviewer/ui`` outside a class that
        overrides ``wheelEvent``, which is the shape all three shipped wheel-safe wrappers have:
        an override calling ``event.ignore()``, never ``accept()``, plus ``Qt.StrongFocus`` to
        drop the ``Qt.WheelFocus`` bit that would keep stealing the hover.
        """
        sites = _wheel_sites()
        keys = sorted(site["key"] for site in sites)
        detail = ", ".join("%s line %d" % (site["key"], site["line"]) for site in
                           sorted(sites, key=lambda s: (s["file"], s["line"])))
        self.check(
            "wheel", keys,
            "editable controls built without a wheel door: %s -- the fix is a subclass "
            "overriding wheelEvent with event.ignore() and Qt.StrongFocus, which is what "
            "_ARPSpinBox, material_editor._SpinBox and icons.ThemedComboBox already do"
            % (detail or "none"))


# ---------------------------------------------------------------------------
# rule 7 -- numeric boxes are one size and one column
# ---------------------------------------------------------------------------

class NumericColumnTest(_Guard):
    """The number column is one column: one field size, one right edge."""

    def _last_fields(self, payload):
        """``(kind, right_edge)`` for the field that ends a row's numeric group."""
        rows = payload["rows"]
        for key, entry in rows.items():
            kind = entry["kind"]
            row_x = entry["row"]["x"]
            if kind in ("float", "count") and "spin" in entry["controls"]:
                box = entry["controls"]["spin"]
                yield kind, row_x + box["x"] + box["w"]
            elif kind in ("color", "direction") and "axis2" in entry["controls"]:
                box = entry["controls"]["axis2"]
                yield kind, row_x + box["x"] + box["w"]

    def test_every_numeric_field_on_the_panel_carries_one_shared_floor(self):
        """One size, asserted as a shared minimum rather than as an accidental equality.

        Measured 2026-12-30: all 40 fields report ``minimumWidth() == 0`` and are painted 110
        to 144 px wide depending on the row's decimals, so the boxes in one column are visibly
        different widths and nothing prevents a layout making them worse.  A shared zero would
        satisfy "they are all the same" and deliver nothing, which is why the floor is part of
        the assertion; the offender is parked because writing that floor is the widget owner's
        change, not this file's.
        """
        payload = self.live()
        floors = _numeric_floors(payload)
        self.assertTrue(floors, "the panel built no numeric fields, so this gate is empty")
        values = sorted(set(floors.values()))
        painted = sorted({box["w"] for entry in payload["rows"].values()
                          for slot, box in entry["controls"].items()
                          if slot == "spin" or slot.startswith("axis")})
        self.check(
            "numeric-size", _numeric_size_offenders(payload),
            "the %d numeric fields carry minimum widths %s; one column wants a single value at "
            "or above %d px (painted widths today: %s)"
            % (len(floors), values, SPIN_MIN_W, painted))

    def test_a_float_rows_field_and_a_colour_rows_third_field_end_above_the_same_pixel(self):
        """One column, measured on the laid-out panel rather than from the constants.

        A float row is ``name, slider, field, reset`` while a colour row is ``name, swatch,
        X, Y, Z, reset``: the two shapes differ, so the only thing that can make them read as
        one column is the right edge.  Measured 2026-12-30 at the dock minimum, every such edge
        lands at 589 px inside the 614 px viewport -- which is the fact that makes this a
        regression guard rather than a complaint, and the reason it carries no exemption.
        """
        payload = self.live()
        edges = sorted(set(edge for _kind, edge in self._last_fields(payload)))
        self.assertTrue(edges, "no float or colour row exposed a last numeric field")
        self.assertEqual(
            len(edges), 1,
            "the last numeric field of a row ends at %s rather than one shared edge (per kind: "
            "%s)" % (edges, {kind: sorted(set(e for k, e in self._last_fields(payload) if k == kind))
                            for kind in ("float", "count", "color", "direction")}))

    def test_the_reset_mark_of_every_row_sits_the_same_distance_from_the_edge(self):
        """The right-hand affordance is part of the column, or the column has no end.

        Each row closes with its reset button, so a reset landing on a different pixel per row
        means the rows are fifty separate layouts that happen to share a name column -- the
        ragged right edge the review described as "not one table".
        """
        payload = self.live()
        viewport = payload["live"]["viewport_width"]
        edges = sorted({entry["row"]["x"] + entry["controls"]["reset"]["x"]
                        + entry["controls"]["reset"]["w"]
                        for entry in payload["rows"].values()
                        if "reset" in entry["controls"]})
        self.assertEqual(len(edges), 1,
                         "reset marks end at %s px inside a %d px viewport" % (edges, viewport))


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
        """The spin pair is the same trap one step further along, and nothing is in the step.

        The sheet places ``QSpinBox::up-arrow`` and ``::down-arrow`` explicitly in a 7x4 box --
        which, per the measurement 10.32 records, suppresses the base style's glyph for a
        sub-control the sheet names -- and hands the drawing to "the widget in icons.py".
        ``icons.py`` defines no spin subclass and no ``QDoubleSpinBox`` anywhere overrides
        ``paintEvent``, so the column arrives as an empty grey strip with a seam through it.
        That is what the close-ups show, and it is why this case is parked with a number rather
        than asserted as the intended design.
        """
        status = _spin_arrow_painting()
        self.check(
            "spin-arrow",
            [] if (status["spin_subclasses"] or status["spin_painters"])
            else ["panel:spin-arrow-painting"],
            "nothing paints a spin arrow: icons.py defines spin subclasses %s and the ui layer "
            "paints %s, while the sheet still boxes the arrow sub-controls at 7x4"
            % (status["spin_subclasses"] or "none", status["spin_painters"] or "nothing"))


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
# the allow-list itself
# ---------------------------------------------------------------------------

#: Gates that read the live panel, mapped to a function returning their offender keys.  A
#: test asserts against the same measurement, so the audit below cannot disagree with it.
def _spin_arrow_offenders(_payload):
    status = _spin_arrow_painting()
    return set() if (status["spin_subclasses"] or status["spin_painters"]) \
        else {"panel:spin-arrow-painting"}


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
    "wheel": lambda payload: _wheel_offenders(),
}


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
        self.assertTrue(parked, "the allow-list holds nothing, so this audit has no subject")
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
