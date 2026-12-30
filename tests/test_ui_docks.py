"""UI layer self tests (owner: dev3).

Run directly, no pytest:

    set QT_QPA_PLATFORM=offscreen
    python tests/test_ui_docks.py

Everything here is driven through :class:`atreeviewer.ui.facade.FakeController`
and :class:`FakeRenderer`, so the suite needs no ``.atree`` file, no GPU and no
dev1/dev2/dev4 code.  That is deliberate: it keeps the UI regressions cheap and
lets this branch be verified on its own.
"""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
import time
import unittest
from typing import List, Optional, Sequence  # noqa: E402

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_PKG_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)

#: Scratch space for the few tests that must touch a real file.  It stays inside
#: the worktree (``cache/`` is gitignored) so the suite never writes elsewhere.
_TMP_DIR = os.path.join(_PKG_ROOT, "cache", "ui_selftest")

from PySide6.QtCore import (  # noqa: E402
    QEvent, QMimeData, QPoint, QPointF, QRect, QSettings, QSize, Qt, QUrl,
)
from PySide6.QtGui import QColor, QImage, QMouseEvent, QPainter, QWheelEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QAbstractButton, QAbstractSpinBox, QApplication, QCheckBox, QComboBox, QDockWidget,
    QDoubleSpinBox, QGraphicsItem, QGroupBox,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMenu, QPushButton,
    QRadioButton, QScrollArea, QSizeGrip, QSizePolicy, QSlider, QSpinBox, QStyle, QTabBar,
    QToolButton, QTreeView, QVBoxLayout, QWidget,
)
import shiboken6  # noqa: E402

from atreeviewer.ui import icons  # noqa: E402
from atreeviewer.ui import status_text  # noqa: E402
from atreeviewer.ui import theme as theme_module  # noqa: E402
from atreeviewer.ui.dock_manager import (  # noqa: E402
    BALANCE_SLACK_PX, DockManager, LAYOUT_MODES, LAYOUT_VERSION, MIN_COLUMN_W, SETTLE_MS,
    TabPanel, VIEWPORT_RATIO, ascii_slug,
)
from atreeviewer.ui.facade import (  # noqa: E402
    ControllerBridge, FallbackOrbitCamera, FakeController, FakeRenderer, HIERARCHY_BUNDLE_KEYS,
    SELECTION_EVENT,
    box_numbers, can_control_draw, channel_reason, clear_drawn_nodes,
    controller_target, draw_all_nodes, draw_nodes, draw_state, drawn_node_ids,
    default_available_channels, describe_available_channels, facade_attempt, facade_probe,
    facade_value, render_triples, toggle_drawn_nodes, undraw_nodes, wrap_controller,
)
from atreeviewer.ui.hierarchy_outline import (  # noqa: E402
    BRANCH_W, CAP_PRESETS, COUNT_ROLE, COUNT_W, DEPTH_ROLE, DRAWN_ROLE, EYE_W, EXPAND_DEPTH,
    FONT_MAX_PX, FONT_MIN_PX, GLYPH_GAP, INDENT_W, MAX_SELECT_DEFAULT, MODE_FILTER,
    MODE_LOCATE, NAME_MIN_W, NODE_ROLE, REPRESENTATION_MENU_TITLE, ROW_ROLE, ZONE_GAP,
    FILTER_UNFOLD_LIMIT,
    HierarchyOutline, HierarchyOutlineDelegate, HierarchyOutlineModel, HierarchyOutlineTab,
    row_height, row_minimum, row_zones,
)
from atreeviewer.ui.advanced_render import AdvancedRenderTab  # noqa: E402
from atreeviewer.ui.main_window import MainWindow, _first_supported_file  # noqa: E402
import atreeviewer.ui.main_window as ui_main  # noqa: E402  (for the dialog seams)
# The two panels' own modules, for the wheel guards that name a class instead of a behaviour.
import atreeviewer.ui.material_editor as ui_material  # noqa: E402
import atreeviewer.ui.status_overlay as ui_overlay  # noqa: E402
from atreeviewer.ui.material_editor import (  # noqa: E402
    DEFAULT_ALPHA_CLIP, ROW_H, SWATCH_PX, MaterialEditorTab, _RowLabel,
    authored_view, image_from_block, normalize_kind, sanitize_path,
)
from atreeviewer.ui.status_overlay import (  # noqa: E402
    READOUT_SLACK, StatusOverlay, readout_device_rect,
)
from atreeviewer.ui.viewport_tab import (  # noqa: E402
    FIRST_FRAME_ATTEMPTS, FLY_STEPS, ViewportTab,
)

_TEST_ORG = "ATreeViewerSelfTest"
_SETTINGS_SEQ = [0]


def _app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    theme_module.apply_theme(app)
    return app


def _fresh_settings() -> QSettings:
    _SETTINGS_SEQ[0] += 1
    settings = QSettings(_TEST_ORG, "run{0}".format(_SETTINGS_SEQ[0]))
    settings.clear()
    settings.sync()
    return settings


def _pump(times: int = 6) -> None:
    for _ in range(times):
        QApplication.processEvents()


def _load(window, path: str, wait_ms: int = 2000) -> dict:
    """Open ``path`` through the window's own background load and hand back the summary.

    CONTRACT.md section 5 put decoding on the controller's worker thread, so ``open_path``
    now returns while the load is still running and the tabs refresh when it reports.  Dock
    tests assert on the loaded UI, so they ask for the same bounded wait the startup path
    uses: the worker still owns the decode and only the readiness poll is driven by hand.
    ``wait_ms`` is a ceiling rather than a sleep, so an already finished load returns inside
    one poll interval and this stays cheap enough for the 16 s section 10.8 UI slice.
    """
    summary = window.open_path(path, wait_ms=wait_ms)
    _pump(2)
    return summary


def _settle(milliseconds: float = 30.0, times: int = 6) -> None:
    """Let ``milliseconds`` of real time pass with the event loop turning.

    ``processEvents`` alone does not advance the clock, so a ``QTimer`` interval that
    has not expired yet will not fire no matter how often the loop is pumped.  Anything
    that waits for the viewport pump therefore needs wall clock time, which is what this
    is for.  It stays short: CONTRACT.md section 10.8 pays the UI tier 16 s of the
    45 s default run (phase 8 re-cut: core 4 s, render 4 s, ui 16 s, cli 16 s,
    static 3 s, steps 2 s; requirement 8.2's ceiling for the whole default run is 60 s).
    That allocation was written for two files and the second one was retired in round 9,
    so this file and ``test_ui_warmup`` now carry it alone; the delivered tier at 56b44a5
    measured 17.7 s here and 0.6 s there, which is the pair's share gone over on the
    strength of the pixel gates round 8 added, not of this helper.
    """
    deadline = time.perf_counter() + max(0.0, float(milliseconds)) / 1000.0
    while time.perf_counter() < deadline:
        time.sleep(0.005)
        QApplication.processEvents()
    _pump(times)


def _destroy(*widgets: QWidget) -> None:
    """Release the C++ side of every widget a test built.

    ``deleteLater`` is only honoured by a running event loop and these tests
    never start one, so the suite used to leave more than 400 live top level
    windows behind; every later ``processEvents`` then paid for layout, polish
    and timer dispatch across all of them.  Flushing DeferredDelete here keeps
    the fixture count at zero, which is what puts the run inside its budget.
    """
    app = QApplication.instance()
    for widget in widgets:
        if widget is None:
            continue
        try:
            widget.setParent(None)
            widget.deleteLater()
        except RuntimeError:  # pragma: no cover - SIP wrapper already dead
            pass
    app.sendPostedEvents(None, QEvent.DeferredDelete)


def _content(name: str) -> QWidget:
    label = QLabel(name)
    label.setObjectName("content_" + ascii_slug(name, "x"))
    return label


def _unconverged(docks: DockManager) -> List[tuple]:
    """Recorded groups whose arrangement is not the one their room allows.

    Two independent checks, because comparing the read back against the ask the pass made is not a
    check at all when the ask comes from the code under test: a group that divided a cardinal
    nobody had -- ``ask=[390,665]`` in a 900 px window, ruling 10.68's unfinished follow-up -- agrees
    with itself and stays unsettled on screen.  So a cardinal past the window the group sits in is
    reported, and only then is the read back compared with an ask that is at least bounded.
    """
    bad = []
    window = docks._window
    for panels, orientation, sizes in docks._balance_targets:
        live = docks._competing(panels, orientation)
        side = docks._group_side(live, orientation)
        got = docks._extents(live, orientation)
        canvas = int(window.width() if orientation == Qt.Horizontal else window.height())
        if canvas > 0 and side > canvas + BALANCE_SLACK_PX:
            bad.append(([p.tab_id for p in live], "cardinal", side, got))
            continue
        ask = docks._wanted_shares(live, side, orientation, sizes)
        if not (len(ask) == len(got) and all(
                abs(one - want) <= BALANCE_SLACK_PX for one, want in zip(got, ask))):
            bad.append(([p.tab_id for p in live], "ask", ask, got))
    return bad


def _texture(name: str) -> str:
    """A real file on disk, because the editor validates map paths."""
    os.makedirs(_TMP_DIR, exist_ok=True)
    path = os.path.join(_TMP_DIR, name)
    with open(path, "wb") as handle:
        handle.write(b"BM\x00\x00")
    return path.replace("\\", "/")


def _missing_texture(name: str) -> str:
    """A path inside the scratch directory that was never created."""
    return os.path.join(_TMP_DIR, name).replace("\\", "/")


def _send_wheel(widget: QWidget, pos: QPoint, steps: int) -> QWheelEvent:
    """Send one wheel notch at ``pos`` in ``widget`` coordinates and hand back the event.

    The caller reads ``isAccepted()`` off the result, which is how a case tells a notch the
    widget took from one the widget handed on: Qt sends an ignored notch to the parent, and
    ``sendEvent`` is the one path that does not walk it (CONTRACT.md 10.53).
    """
    global_pos = widget.mapToGlobal(pos)
    event = QWheelEvent(QPointF(pos), QPointF(global_pos), QPoint(0, 0),
                        QPoint(0, 120 * steps), Qt.NoButton, Qt.NoModifier,
                        Qt.NoScrollPhase, False)
    QApplication.sendEvent(widget, event)
    return event


def _send_middle_drag(view: QWidget, start: QPoint, end: QPoint) -> None:
    QTest.mousePress(view, Qt.MiddleButton, Qt.NoModifier, start)
    QTest.mouseMove(view, end)
    QTest.mouseRelease(view, Qt.MiddleButton, Qt.NoModifier, end)


def _post_mouse(view: QWidget, kind, at: QPoint, button, held,
                modifiers: Qt.KeyboardModifier = Qt.NoModifier) -> None:
    """One raw mouse event at a viewport point, with the button state the OS would send.

    ``QTest`` cannot say "the button is still down": its ``mouseMove`` carries ``NoButton``, so
    an item view reads it as hovering.  A real hand never lets go cleanly between the press and
    the release of a click, and the two pixels of travel that costs are a drag to
    ``QAbstractItemView``, which is the difference these helpers exist to reproduce.
    """
    global_at = view.mapToGlobal(at)
    QApplication.sendEvent(view, QMouseEvent(
        kind, QPointF(at), QPointF(global_at), button, held, modifiers))


def _send_click_with_drift(view: QWidget, point: QPoint, dx: int = 2, dy: int = 1,
                           modifiers: Qt.KeyboardModifier = Qt.NoModifier) -> None:
    """Press on ``point``, drift ``(dx, dy)``, release where the cursor ended up."""
    end = QPoint(point.x() + dx, point.y() + dy)
    _post_mouse(view, QEvent.MouseButtonPress, point, Qt.LeftButton, Qt.LeftButton, modifiers)
    _post_mouse(view, QEvent.MouseMove, end, Qt.NoButton, Qt.LeftButton, modifiers)
    _post_mouse(view, QEvent.MouseButtonRelease, end, Qt.LeftButton, Qt.NoButton, modifiers)
    _pump(2)


def _send_drag(view: QWidget, start: QPoint, end: QPoint) -> None:
    """Press on ``start``, move to ``end`` with the button held, release there."""
    _post_mouse(view, QEvent.MouseButtonPress, start, Qt.LeftButton, Qt.LeftButton)
    _post_mouse(view, QEvent.MouseMove, end, Qt.NoButton, Qt.LeftButton)
    _post_mouse(view, QEvent.MouseButtonRelease, end, Qt.LeftButton, Qt.NoButton)
    _pump(2)


def _send_double_click_with_drift(view: QWidget, point: QPoint, dx: int = 2, dy: int = 1) -> None:
    """Qt's whole double click sequence, with the same tremor on both halves.

    Press, release, double click, release: a second gesture the outliner answers for itself, so
    the pair has to hold the rubber band twice rather than once.
    """
    end = QPoint(point.x() + dx, point.y() + dy)
    for kind in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick):
        _post_mouse(view, kind, point, Qt.LeftButton, Qt.LeftButton)
        _post_mouse(view, QEvent.MouseMove, end, Qt.NoButton, Qt.LeftButton)
        _post_mouse(view, QEvent.MouseButtonRelease, end, Qt.LeftButton, Qt.NoButton)
    _pump(2)


class _SilentMaterialController(object):
    """Materials without any shading side, like dev4's controller today."""

    def __init__(self, count: int = 2) -> None:
        self._rows = [{"index": i, "name": "mat%d" % i, "base_color_map": "",
                       "normal_map": "", "alpha_clip": 0.333}
                      for i in range(count)]

    def materials(self):
        return [dict(row) for row in self._rows]

    def set_material_map(self, index, slot, path):
        self._rows[index]["bc" if slot == "bc" else slot + "_map"] = path
        return dict(self._rows[index])

    def set_alpha_clip(self, index, value):
        self._rows[index]["alpha_clip"] = float(value)
        return dict(self._rows[index])


class _RowSideController(object):
    """Materials plus the row-scoped shading door, so a write has somewhere to land.

    ``FakeController`` deliberately implements no ``set_double_sided``, which is what made
    the switch's forwarding unobservable: the bridge answered ``None`` and the editor only
    updated its own copy.  Recording the calls makes the *scope* of a write assertable --
    one row in, one row out, every other row untouched.
    """

    def __init__(self, count: int = 3) -> None:
        self._rows = [{"index": i, "name": "mat%d" % i, "base_color_map": "",
                       "normal_map": "", "alpha_clip": 0.333,
                       "two_sided": i % 2 == 0}
                      for i in range(count)]
        self.side_calls: List = []

    def materials(self):
        return [dict(row) for row in self._rows]

    def set_double_sided(self, index, enabled):
        self.side_calls.append((int(index), bool(enabled)))
        self._rows[int(index)]["two_sided"] = bool(enabled)
        return dict(self._rows[int(index)])


class _GlobalSideController(object):
    """A controller whose only shading door is one switch with no row index.

    This is the shape dev1's finding 14 was afraid of.  The editor cannot reach it: the
    door it names takes ``(index, enabled)``, so a global-only controller is refused and
    reported rather than silently flipped for every material.
    """

    def __init__(self, count: int = 3) -> None:
        self._rows = [{"index": i, "name": "mat%d" % i, "base_color_map": "",
                       "normal_map": "", "alpha_clip": 0.333,
                       "two_sided": i % 2 == 0}
                      for i in range(count)]
        self.global_calls: List = []

    def materials(self):
        return [dict(row) for row in self._rows]

    def set_two_sided(self, enabled):
        self.global_calls.append(bool(enabled))
        for row in self._rows:
            row["two_sided"] = bool(enabled)
        return {"two_sided": bool(enabled)}


class _FakeMime:
    """Minimal stand-in for QMimeData carrying local file URLs."""

    def __init__(self, paths):
        self._paths = list(paths)

    def hasUrls(self):
        return bool(self._paths)

    def urls(self):
        return [_FakeUrl(p) for p in self._paths]


class _FakeUrl:
    def __init__(self, path):
        self._path = path

    def isLocalFile(self):
        return True

    def toLocalFile(self):
        return self._path


class _FakeDropEvent:
    """A drop a window can answer to.

    ``mimeData`` is the half the production filter reads and the accept/ignore pair is the
    half :meth:`MainWindow.dropEvent` writes, so one object carries both sides of the
    answer and a gate can ask what the window decided instead of only what it loaded.
    """

    def __init__(self, paths):
        self._mime = _FakeMime(paths)
        self._accepted = False

    def mimeData(self):
        return self._mime

    def acceptProposedAction(self):  # noqa: N802 - Qt naming
        self._accepted = True

    def ignore(self):  # noqa: N802 - Qt naming
        self._accepted = False

    def isAccepted(self):  # noqa: N802 - Qt naming
        return self._accepted


class _QtUrlDropEvent(_FakeDropEvent):
    """``_FakeDropEvent`` whose payload is a real ``QMimeData`` of real local ``QUrl``s.

    Only the event is a stand in, so ``hasUrls``, ``isLocalFile`` and ``toLocalFile`` are
    Qt's own URL round trip -- the part a file name has to survive before the window is
    allowed to treat a drop as an asset.  A real ``QDropEvent`` is deliberately not built:
    its C++ destructor deletes the mime data it is handed, so a test that also keeps one
    alive (which it must, to read the answer back) is setting up a double free at
    interpreter unwind.  ``QApplication.sendEvent`` was measured not to deliver a
    synthetic drop to the override at all, so the window is handed the event the way the
    file's other drag gates hand it.
    """

    def __init__(self, paths):
        _FakeDropEvent.__init__(self, [])
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(path)) for path in paths])
        self._mime = mime


class _StubOpenDialog:
    """The file dialog :func:`_prompt_open_path` asks, with the answer written down.

    Replacing the name the module looks up, instead of the global ``QFileDialog``, is what
    lets a gate run ``_prompt_open_path``'s own body: the title and the suffix filter it
    hands over are part of what requirement 1 promises the user, and a stub that recorded
    nothing would hide a dialog asking for the wrong thing.  ``getSaveFileName`` answers the
    way a cancelled export dialog does, so nothing else in a test can accidentally write.
    """

    def __init__(self, answer: str = "") -> None:
        self.answer = str(answer)
        self.args = ()

    def getOpenFileName(self, *args):  # noqa: N802 - Qt naming
        self.args = args
        return (self.answer, "")

    def getSaveFileName(self, *args):  # noqa: N802 - Qt naming
        return ("", "")


# ---------------------------------------------------------------------------
# theme
# ---------------------------------------------------------------------------

class TestTheme(unittest.TestCase):
    def test_no_rounded_corners_anywhere(self):
        qss = theme_module.build_qss()
        values = re.findall(r"border-radius\s*:\s*([^;}]+)", qss)
        self.assertGreater(len(values), 20, "theme should set radius explicitly")
        for value in values:
            self.assertIn(value.strip().lower(), ("0", "0px"),
                          "rounded corner found: {0}".format(value))

    def test_accent_and_square_widgets_present(self):
        qss = theme_module.build_qss()
        self.assertIn(theme_module.ACCENT, qss)
        for selector in ("QScrollBar", "QPushButton", "QTabBar::tab", "QLineEdit",
                         "QComboBox", "QMenu", "QToolTip", "QDockWidget", "QSlider"):
            self.assertIn(selector, qss)

    def test_accent_override_propagates(self):
        qss = theme_module.build_qss("#ff0055")
        self.assertIn("#ff0055", qss)
        self.assertNotIn(theme_module.ACCENT, qss)

    def test_apply_theme_installs_sheet(self):
        app = _app()
        qss = theme_module.apply_theme(app)
        self.assertEqual(app.styleSheet(), qss)
        self.assertTrue(qss.strip().startswith("* { border-radius: 0; }"))


# ---------------------------------------------------------------------------
# the window's bottom-right corner
# ---------------------------------------------------------------------------

class TestStatusBarSizeGrip(unittest.TestCase):
    """``QStatusBar``'s corner grip must not draw a white square on a black bar.

    The bar adds a ``QSizeGrip`` child, and the theme's global ``QWidget { background: ... }``
    rule paints every child it does not name, so the shipped window carried a white block in the
    bottom-right corner of the black status bar.  The gate is the shape CONTRACT.md 10.32 set for
    the two icon defects: a pixel count of a real widget under the committed sheet
    (:class:`_GrabProbe`, defined beside the icon cases), plus the control that withdraws the rule
    and proves the count can go red.
    """

    def _bar(self, sheet: str):
        """A shown window whose status bar is drawn under ``sheet``."""
        app = _app()
        # ``apply_theme`` compares text before setting, so a stripped sheet has to be undone.
        self.addCleanup(theme_module.apply_theme, app)
        app.setStyleSheet(sheet)
        window = QMainWindow()
        window.resize(640, 240)
        window.statusBar().showMessage("corner")
        window.show()
        _pump(4)
        self.addCleanup(_destroy, window)
        return window

    def test_the_sheet_names_the_grip_and_the_grip_stays_live(self):
        """Styled, not deleted.

        ``setSizeGripEnabled(False)`` would also make the white square disappear, and would take
        the corner resize with it, so the rule and a visible live grip are asserted together.
        """
        qss = theme_module.build_qss()
        self.assertIn("QStatusBar QSizeGrip { background: transparent; }", qss)
        window = self._bar(qss)
        self.assertTrue(window.statusBar().isSizeGripEnabled())
        grips = window.findChildren(QSizeGrip)
        self.assertEqual(len(grips), 1, "Qt handed the status bar no corner grip to style")
        self.assertTrue(grips[0].isVisible(), "an invisible grip is the deleted one by another name")

    def test_the_shipped_corner_paints_no_white_square(self):
        window = self._bar(theme_module.build_qss())
        white = theme_module.PALETTE["bg"]
        probe = _GrabProbe(window.statusBar())
        self.assertEqual(probe.count(white), 0,
                         "the corner paints %s pixels of %s: %s" % (
                             probe.count(white), white, probe.summary(white)))
        self.assertGreater(probe.count(theme_module.PALETTE["bg_dark"]), 0,
                           "the bar itself stopped being the theme's black: %s" % probe.summary(white))

    def test_withdrawing_the_rule_brings_the_square_back(self):
        """The control: the committed sheet minus only the grip line, which is the old build.

        Without this the green case could be counting a widget that never painted anything.
        """
        committed = theme_module.build_qss()
        stripped = "\n".join(line for line in committed.splitlines()
                             if "QStatusBar QSizeGrip" not in line)
        self.assertNotIn("QStatusBar QSizeGrip", stripped)
        window = self._bar(stripped)
        grip = window.findChildren(QSizeGrip)[0]
        white = theme_module.PALETTE["bg"]
        probe = _GrabProbe(window.statusBar())
        self.assertGreaterEqual(probe.count(white), grip.width() * grip.height(),
                                "the withdrawn rule no longer reproduces the reported block: %s"
                                % probe.summary(white))
        self.assertTrue(probe.filled_block(white),
                        "a square the size of the grip is what the user saw, not this: %s"
                        % probe.summary(white))


# ---------------------------------------------------------------------------
# dock manager
# ---------------------------------------------------------------------------

class TestDockManager(unittest.TestCase):
    def setUp(self):
        self.app = _app()
        self.window = QMainWindow()
        self.window.resize(1280, 800)
        self.settings = _fresh_settings()
        self.docks = DockManager(self.window, settings=self.settings)
        self.window.show()
        _pump()

    def tearDown(self):
        self.docks.clear_persisted()
        self.settings.clear()
        self.settings.sync()
        _pump()
        _destroy(self.window)

    def _add(self, names=("A", "B", "C")):
        for name in names:
            self.docks.add_tab("kind", name, _content(name), tab_id=name)
        _pump()

    def test_tabs_fill_window_without_central_widget(self):
        self.assertIsNone(self.window.centralWidget())
        self._add()
        for panel in self.docks.panels():
            self.assertTrue(panel.isVisible(), panel.objectName())
            self.assertIsInstance(panel, QDockWidget)
            self.assertIs(panel.widget().parentWidget(), panel)
        self.assertEqual(self.docks.tab_titles(), ["A", "B", "C"])

    def test_four_layout_modes_change_arrangement(self):
        self._add()
        seen = {}
        for mode in LAYOUT_MODES:
            self.docks.set_layout_mode(mode)
            _pump(12)
            for panel in self.docks.panels():
                # Every panel stays parented to the window and reachable, which is
                # what a user needs to drag a tab out again.
                self.assertTrue(panel.isVisibleTo(self.window),
                                "{0}:{1}".format(mode, panel.objectName()))
                self.assertIs(panel.widget().parentWidget(), panel)
            self.assertEqual(self.docks.layout_mode(), mode)
            seen[mode] = [p.geometry().getRect() for p in self.docks.panels()]
        # tabs: one shared group, so only the raised panel is placed inside the
        # window; the other two keep Qt's off-screen placeholder rect.
        laid_out = [r for r in seen["tabs"] if r[0] >= 0 and r[1] >= 0]
        self.assertEqual(len(laid_out), 1, seen["tabs"])
        # splits: all three are laid out side by side, no overlap
        for mode in ("split_h", "split_v", "grid"):
            laid = [r for r in seen[mode] if r[0] >= 0 and r[1] >= 0]
            self.assertEqual(len(laid), 3, "{0}: {1}".format(mode, seen[mode]))
            self.assertEqual(len(set(laid)), 3, mode)
            for index in range(len(laid)):
                for other in range(index + 1, len(laid)):
                    self.assertFalse(_overlaps(laid[index], laid[other]),
                                     "{0} overlaps".format(mode))
        # split_h shares one row, split_v shares one column, grid uses two columns
        self.assertEqual({r[1] for r in seen["split_h"]}, {seen["split_h"][0][1]})
        self.assertEqual({r[0] for r in seen["split_v"]}, {seen["split_v"][0][0]})
        self.assertGreater(len({r[0] for r in seen["grid"]}), 1)

    def test_unknown_layout_mode_rejected(self):
        with self.assertRaises(ValueError):
            self.docks.set_layout_mode("nope")

    def test_close_reorder_and_visibility(self):
        self._add()
        self.assertTrue(self.docks.reorder(0, 2))
        _pump()
        self.assertEqual(self.docks.tab_ids(), ["B", "C", "A"])
        self.docks.set_tab_visible("C", False)
        _pump()
        self.assertFalse(self.docks.panel("C").isVisible())
        self.assertEqual(self.docks.snapshot()["visible"], ["B", "A"])
        self.docks.set_layout_mode("split_v")
        _pump()
        self.assertFalse(self.docks.panel("C").isVisible(),
                         "a hidden tab must stay hidden across layout changes")
        self.docks.show_index(1)
        _pump()
        self.assertTrue(self.docks.panel("C").isVisible())
        self.assertTrue(self.docks.close_tab("B"))
        self.assertEqual(self.docks.tab_ids(), ["C", "A"])
        self.assertIsNone(self.docks.panel("B"))

    def test_the_saved_order_and_hidden_set_are_read_back(self):
        """The two keys beside the geometry are the other half of the arrangement.

        ``restoreState`` puts back the shape of each dock; it does not know that this manager keeps
        a tab order of its own or which panels the person unchecked, so a restore that read the
        geometry alone reopened the window with the panels in creation order and every hidden panel
        shown again -- the arrangement written on close was not the one read on open.  The hidden
        set is also what :attr:`DockManager._hidden` feeds the View menu ticks and every rebuild,
        so a panel that came back merely unraised would tick as shown while being hidden by hand a
        moment later.

        The reading session is a second manager on a second window, built the way the shell builds
        one: register every tab, then read.  Hand-resetting ``_order`` and ``_hidden`` on the
        manager that wrote the archive tested a bookkeeping exercise -- no startup ever reaches that
        state, because ``add_tab`` rebuilds both lists before ``restore`` is called, and that is
        precisely when the archive used to be overwritten.
        """
        self._add()
        self.docks.reorder(0, 2)
        self.docks.set_tab_visible("C", False)
        _pump()
        self.assertEqual(self.docks.tab_ids(), ["B", "C", "A"])
        self.docks.persist()
        fresh = self._second_session(("A", "B", "C"))
        # Checked at the moment the reading session finishes registering, not after the read: by
        # then a clobber has already replaced the archive and the restore is faithfully applying the
        # wrong thing, which reads as a passing round trip.
        self.assertEqual(list(self.settings.value("dock/order") or []), ["B", "C", "A"],
                         "registration overwrote the stored tab order before it was read")
        self.assertEqual(list(self.settings.value("dock/visible") or []), ["B", "A"],
                         "registration un-hid the stored panel before it was read")
        self.assertTrue(fresh.restore())
        self.assertEqual(fresh.tab_ids(), ["B", "C", "A"],
                         "the stored tab order was ignored")
        self.assertFalse(fresh.panel("C").isVisible(),
                         "a panel the last session hid came back on screen")
        self.assertIn("C", fresh._hidden,
                      "the hidden set was not restored, so the View menu ticks it as shown")

    def _second_session(self, tab_ids, width=1280):
        """A fresh window and manager that registered ``tab_ids`` and has not read anything yet.

        This is the state a startup is in between ``add_tab`` and ``restore``: creation order,
        nothing hidden, and an archive from the last session still unopened.  Returning it without
        calling ``restore`` lets a test assert what that window wrote to the store on its way in.
        """
        window = QMainWindow()
        window.resize(width, 800)
        window.show()
        _pump()
        self.addCleanup(_destroy, window)
        # The writing session is finished: its window is still alive in this process, and a settle
        # callback of its own would persist its arrangement over whatever the reading session does,
        # which is exactly the thing these gates have to see.
        self.docks.set_persist_enabled(False)
        fresh = DockManager(window, settings=self.settings)
        for name in tab_ids:
            fresh.add_tab("kind", name, _content(name), tab_id=name)
        _pump()
        # Wall clock, not a pump: whatever a startup writes on its way in, it writes from a settle
        # callback as much as from ``add_tab`` itself, and a gate that only catches the synchronous
        # half reads green on the build it is meant to catch.
        _settle(SETTLE_MS + 60, 6)
        return fresh

    def test_startup_does_not_rewrite_the_archive_before_reading_it(self):
        """Registration is not a preference, and the store cannot be both read and pre-filled.

        Every write in this file's failing shape came from the same ordering: ``add_tab`` flushed
        the arrangement it was building, before anything had read the arrangement the last session
        left.  The archive therefore held "all three panels shown, geometry of a window nobody
        looked at" by the time :meth:`DockManager.restore` ran, so the panel the user put away was
        revived, the archived geometry never applied, and the :data:`LAYOUT_VERSION` comparison
        below read a version this very session had just stamped.

        The gate is the whole store, not one key: a hidden panel is a ``dock/visible`` entry *and*
        a ``dock/state`` blob, and either one arriving early undoes the other.
        """
        self._add()
        self.docks.set_tab_visible("C", False)
        _pump()
        self.docks.persist()
        archived = (bytes(self.settings.value("dock/state") or b""),
                    list(self.settings.value("dock/visible") or []),
                    str(self.settings.value("dock/version")))
        self.assertEqual(archived[1], ["A", "B"], archived[1])
        fresh = self._second_session(("A", "B", "C"))
        self.assertEqual(
            (bytes(self.settings.value("dock/state") or b""),
             list(self.settings.value("dock/visible") or []),
             str(self.settings.value("dock/version"))),
            archived, "the startup wrote before it read")
        self.assertTrue(fresh.restore())
        self.assertIn("C", fresh._hidden, "a panel the user hid was revived by startup")
        self.assertFalse(fresh.panel("C").isVisible(), self._rects(fresh))

    def _rects(self, docks):
        return [(p.tab_id, p.geometry().getRect()) for p in docks.panels()]

    def test_a_panel_put_away_stops_taking_room_in_the_split_it_left(self):
        """The cardinal a group divides has to be the room that group actually has.

        Summing every member's width -- the shape this had -- counts a dock the user put away, and
        such a dock keeps the geometry it held at the moment it left the layout.  The ask is then
        built from a total the window cannot show, :meth:`QMainWindow.resizeDocks` answers by
        shaving every member, the read back never matches, and no number of passes settles it: a
        900 px window was handed a 1055 px cardinal.  Both halves are needed -- the visible
        members' extents *and* the window as an upper bound -- because a group nested in another
        split owns less than the window, while a stale hidden member owns more.
        """
        self._add()
        self.docks.apply_layout_mode("split_h")
        _pump(12)
        self.docks.set_tab_visible("C", False)
        _pump(12)
        stale = self.docks.panel("C").width()
        self.assertGreater(stale, 0, "the put-away dock shed its geometry, the probe needs it")
        self.window.resize(900, 800)
        _pump(14)
        self.docks._rebalance()
        _pump(12)
        self.assertEqual(_unconverged(self.docks), [], self._rects(self.docks))
        for panel in self.docks.panels():
            if panel.tab_id != "C":
                self.assertLessEqual(panel.width(), self.window.width(), self._rects(self.docks))
        self.assertLessEqual(self.docks.panel("A").width() + self.docks.panel("B").width(),
                             self.window.width() + 2 * BALANCE_SLACK_PX, self._rects(self.docks))

    def test_a_group_with_one_dock_left_competing_is_not_asked_to_divide(self):
        """One member has no shares to be given, and a replay record it sits in is wasted work.

        A group is remembered so a resize can be answered, but the answer is only defined while at
        least two of its docks hold room.  The record kept every member it was handed -- hidden and
        destroyed ones included -- and each replay pushed the ask at a group that could not move,
        which :meth:`_apply_balance` survived only because it wraps the whole thing in a broad
        except.  A dock whose C++ side is gone is the same waste with a ``RuntimeError`` inside.
        """
        self._add()
        self.docks.apply_layout_mode("split_h")
        _pump(12)
        self.assertTrue(self.docks._balance_targets, "no replay record was made")
        self.docks.set_tab_visible("B", False)
        self.docks.set_tab_visible("C", False)
        _pump(12)
        self.docks._rebalance()
        _pump(12)
        self.assertEqual([sorted(p.tab_id for p in t[0]) for t in self.docks._balance_targets],
                         [], "a one-dock group is still being asked to split")
        self.docks.set_tab_visible("B", True)
        _pump(12)
        self.assertTrue(self.docks.close_tab("A"))
        self.assertTrue(self.docks.close_tab("B"))
        _pump(12)
        self.assertFalse(self.docks._rebalance(),
                         "a replay against closed docks reported moving something")
        self.assertEqual(self.docks._balance_targets, [], self.docks._balance_targets)

    def test_a_share_ask_that_raises_is_answered_without_reaching_the_timer(self):
        """The callback belongs inside the guard.

        :meth:`_rebalance` is a :data:`QTimer` slot, so an exception that escapes it surfaces as a
        Qt-level error printed beside a silently unfinished layout.  The share callback was called
        outside the block that catches this, on the reasoning that the shipped callback never
        raises -- which is the same as not testing the boundary.
        """
        self._add()
        self.docks.apply_layout_mode("split_h")
        _pump(12)

        def blow_up(panels, side):
            raise RuntimeError("no shares here")

        self.docks._balance_targets = [([p for p in self.docks.panels()], Qt.Horizontal, blow_up)]
        self.docks._geometry_stale = False
        self.assertFalse(self.docks._rebalance(), "a raising callback reported the shares restored")
        _pump(12)

    def test_a_rebalanced_split_is_written_back(self):
        """A balance that lived only until the window closed was not a settled arrangement.

        The replay record exists to answer a resize, and the answer changes the geometry on screen;
        writing nothing left the archive holding the widths of the window that used to exist, so
        the next session opened on a split nobody was looking at.  This runs on the second session
        of an archive, which is the state where writing is allowed at all.
        """
        self._add()
        self.docks.apply_layout_mode("split_h")
        _pump(12)
        self.docks.persist()
        fresh = self._second_session(("A", "B", "C"))
        self.assertTrue(fresh.restore())
        _pump(12)
        stored = bytes(self.settings.value("dock/state") or b"")
        self.assertTrue(stored, "the restored session has nothing to compare against")
        pair = [fresh.panel("A"), fresh.panel("B"), fresh.panel("C")]
        fresh._window.resize(1000, 800)
        _pump(14)
        _settle(200)
        widths = [p.width() for p in pair]
        self.assertLess(sum(widths), 1280,
                        "the smaller window never reached the docks: %s" % (widths,))
        self.assertEqual(_unconverged(fresh), [], self._rects(fresh))
        self.assertNotEqual(bytes(self.settings.value("dock/state") or b""), stored,
                            "the rebalanced geometry never reached the store")

    def test_two_sessions_on_one_archive_agree_on_hidden_set_and_geometry(self):
        """What a preference is worth is that the next window has it too.

        The archive is one file shared by two runs of the product, so the gate has to be measured
        across a boundary rather than inside one manager: session one chooses a split and puts a
        panel away, session two opens on the same settings and must show the same widths with the
        same panel missing.  Both halves are asserted against the same ini because they were broken
        by the same ordering, and a startup that writes before it reads makes the geometry it then
        applies its own.
        """
        self._add()
        self.docks.apply_layout_mode("split_h")
        _pump(12)
        self.docks.set_tab_visible("C", False)
        _pump(8)
        pair = [self.docks.panel("A"), self.docks.panel("B")]
        self.window.resizeDocks(pair, [520, 700], Qt.Horizontal)
        _pump(12)
        self.docks.persist()
        widths = [p.width() for p in pair]
        self.assertTrue(all(w > 0 for w in widths), self._rects(self.docks))
        fresh = self._second_session(("A", "B", "C"))
        self.assertTrue(fresh.restore())
        _pump(12)
        self.assertEqual([p.tab_id for p in fresh.panels() if p.tab_id not in fresh._hidden],
                         ["A", "B"], "the hidden set came back different")
        self.assertFalse(fresh.panel("C").isVisible(), self._rects(fresh))
        revived = [fresh.panel("A").width(), fresh.panel("B").width()]
        for got, want in zip(revived, widths):
            self.assertLessEqual(abs(got - want), BALANCE_SLACK_PX,
                                 "archived widths {0} came back {1}: {2}".format(
                                     widths, revived, self._rects(fresh)))

    def test_a_panel_the_archive_never_named_is_not_read_as_put_away(self):
        """Absence from a preference list is unstated, which is not the same answer as hidden.

        The arrangement describes the panels the writing session had, so a panel that arrived only
        this run -- the material editor, which a window without an asset never builds -- is not in
        it at all.  Reading that silence as a hiding put a panel away that nobody ever touched, and
        it became reachable exactly when startup stopped pre-filling the store before reading it:
        the archive is the last session's answer about the last session's panels, and nothing more.
        The panel that session *did* name, and left out of the shown list, still stays away.
        """
        self._add(("A", "B"))
        self.docks.set_tab_visible("B", False)
        _pump(8)
        self.docks.persist()
        self.assertEqual(list(self.settings.value("dock/order") or []), ["A", "B"],
                         "the writing session named a panel it never had")
        fresh = self._second_session(("A", "B", "C"))
        self.assertTrue(fresh.restore())
        _pump(12)
        self.assertIn("B", fresh._hidden, "a stated hiding stopped being applied")
        self.assertFalse(fresh.panel("B").isVisible(), self._rects(fresh))
        self.assertNotIn("C", fresh._hidden, "a panel the archive never named was put away")
        self.assertTrue(fresh.panel("C").isVisibleTo(fresh._window),
                        "a panel the archive never named was hidden: {0}".format(
                            self._rects(fresh)))

    def test_an_archive_of_a_smaller_window_does_not_chain_the_panels_it_never_saw(self):
        """A geometry written for one panel cannot describe the arrangement of three.

        ``restoreState`` has no nesting recorded for the panels an archive never mentions, so it
        places them wherever its leftover state lands, and a mode is only a string until something
        builds it.  Measured on a real launch against a store left by a session that held a
        viewport alone: the window reported ``tabs`` -- ``layout_mode()`` answering ``tabs``, the
        Layout menu ticking "Tabs" -- while the outliner and the material editor sat one above the
        other in the right column, which is the split vertical arrangement nobody chose.  Startup
        used to overwrite such a store before reading it, so this path only became reachable once
        the archive began to be honoured.

        The archive does speak to the order and to the widths of the panels it named, so only the
        arrangement is rebuilt, from the mode -- and the rebuild says so, because an arrangement
        silently substituted for the one a person left is 10.71's failure wearing geometry.
        """
        self._add(("A",))
        _pump(8)
        self.docks.persist()
        self.assertEqual([str(one) for one in (self.settings.value("dock/order") or [])],
                         ["A"], "the writing session archived panels it never had")
        fresh = self._second_session(("A", "B", "C"))
        self.assertTrue(fresh.restore())
        _pump(12)
        self.assertEqual(fresh.layout_mode(), "tabs", self._rects(fresh))
        laid_out = [one for one in (panel.geometry().getRect() for panel in fresh.panels())
                    if one[0] >= 0 and one[1] >= 0]
        self.assertEqual(len(laid_out), 1,
                         "a one-panel archive decided a three-panel arrangement: {0}".format(
                             self._rects(fresh)))
        self.assertIn("never named", fresh.restore_note(), self._rects(fresh))

    def test_an_old_archive_enters_the_migration_gate_on_a_real_startup(self):
        """The version check has to survive the order a startup actually runs in.

        Bumping :data:`LAYOUT_VERSION` is a ruling that a shipped default moved, and the gate is
        the only thing that stops a pre-bump geometry from being applied under the new default.
        It sat in :meth:`restore` doing nothing for the one sequence it exists for: ``add_tab`` had
        already stamped the current version into the store, so the comparison saw a match and the
        stale state was applied as though it were meant for this build.
        """
        self._add()
        self.docks.set_layout_mode("grid")
        self.docks.persist()
        self.settings.setValue("dock/version", str(LAYOUT_VERSION - 1))
        self.settings.sync()
        state_before = bytes(self.settings.value("dock/state") or b"")
        self.assertTrue(state_before, "nothing to migrate")
        fresh = self._second_session(("A", "B", "C"))
        self.assertEqual(str(self.settings.value("dock/version")), str(LAYOUT_VERSION - 1),
                         "the stamping startup re-wrote the version before reading it")
        self.assertFalse(fresh.restore(), "a pre-bump geometry was accepted")
        self.assertNotIn("dock/state", self.settings.allKeys(),
                         "the stale state was left behind to be read again next time")
        self.assertEqual(fresh.layout_mode(), "grid",
                         "the mode the user chose was thrown away with the geometry")
        laid_out = [r for r in self._rects(fresh) if r[1][0] >= 0]
        self.assertGreater(len(laid_out), 1, self._rects(fresh))

    def test_raising_a_hidden_panel_takes_it_out_of_the_hidden_set(self):
        """The third route that changes visibility has to keep the same bookkeeping as the other two.

        :meth:`DockManager.raise_tab` showed the panel and stopped there, so the id stayed listed as
        hidden: View ticked it unchecked, and the next arrangement rebuild -- a mode change, which
        filters on that list -- dropped the panel the person had just clicked on screen.
        """
        self._add()
        self.docks.set_tab_visible("C", False)
        _pump()
        self.assertTrue(self.docks.raise_tab("C"))
        self.assertTrue(self.docks.panel("C").isVisible())
        self.assertNotIn("C", self.docks._hidden,
                         "the raised panel was still counted as hidden")
        self.docks.set_layout_mode("split_v")
        _pump()
        self.assertTrue(self.docks.panel("C").isVisible(),
                        "the raised tab vanished on the next arrangement rebuild")
        self.assertIn("C", self.docks.snapshot()["visible"], self.docks.snapshot())

    def test_persist_and_restore_round_trip(self):
        self._add()
        self.docks.set_layout_mode("grid")
        self.docks.persist()
        keys = self.settings.allKeys()
        self.assertIn("dock/state", keys)
        self.assertEqual(self.settings.value("dock/layout_mode"), "grid")
        # Keys must be ASCII so they survive any INI/registry backend.
        for key in keys:
            self.assertTrue(_is_ascii(key), key)
        self.assertTrue(self.docks.restore())

    def test_persist_stamps_the_layout_version(self):
        """CONTRACT.md 10.44: a saved arrangement says which default built it.

        An old state is a picture of geometry the product no longer opens with.  Stamping it is
        what lets a shipped default move -- here, the frame taking a square of the window instead
        of half of it -- without the change being invisible to everyone who has run the app once.
        """
        self._add()
        self.docks.persist()
        keys = self.settings.allKeys()
        self.assertIn("dock/version", keys, keys)
        self.assertEqual(self.settings.value("dock/version"), str(LAYOUT_VERSION))
        self.assertEqual(LAYOUT_VERSION, 5,
                         "bump only with a ruling that moves a shipped default, then re-archive")
        self.docks.clear_persisted()
        self.assertNotIn("dock/version", self.settings.allKeys())

    def test_a_state_from_an_older_version_is_dropped_and_the_mode_kept(self):
        """The gate, both halves: the geometry goes, the instruction the user gave stays.

        A chosen layout mode is not a picture of a window, it is a request, so it survives.  What
        must not survive is the mode *reporting* one arrangement while the docks show another, so
        the dropped state is followed by a build of the kept mode: three panels split instead of
        one tab strip.
        """
        self._add()
        self.docks.set_layout_mode("grid")
        self.docks.persist()
        self.settings.setValue("dock/version", str(LAYOUT_VERSION - 1))
        self.settings.sync()
        self.docks.apply_layout_mode("tabs", persist=False)
        _pump(8)
        self.assertFalse(self.docks.restore(), "a pre-bump geometry was applied")
        self.assertNotIn("dock/state", self.settings.allKeys(), "the stale state was left behind")
        self.assertEqual(self.docks.layout_mode(), "grid", "the mode the user chose was discarded")
        laid_out = [p.geometry().getRect() for p in self.docks.panels()]
        self.assertGreater(len([r for r in laid_out if r[0] >= 0 and r[1] >= 0]), 1, laid_out)

    def test_the_frame_share_uses_viewport_ratio_and_the_column_keeps_its_floor(self):
        """The viewport width is VIEWPORT_RATIO times the panel column width.

        Arithmetic on :meth:`DockManager._frame_shares` rather than on live geometry, because the
        promise is about the shape of the pair at any window size: the column gets
        ``side / (1 + VIEWPORT_RATIO)`` at wide windows, respects :data:`MIN_COLUMN_W` at narrow
        ones, and falls back to the equal split when even the floor would starve the viewport.
        """
        self.docks.add_tab("viewport", "3D viewport", _content("frame"), tab_id="viewport:1")
        self.docks.add_tab("hierarchy", "Hierarchy outliner", _content("column"),
                           tab_id="hierarchy:2")
        _pump()
        frame = self.docks.panel("viewport:1")
        column = self.docks.panel("hierarchy:2")
        # At 1280: column = max(360, 1280//2.7) = 474, frame = 806
        self.assertEqual(self.docks._frame_shares([frame, column], 1280), [806, 474])
        # Which head is the frame is read from the pair, not assumed from its position.
        self.assertEqual(self.docks._frame_shares([column, frame], 1280), [474, 806])
        # At 1058: column = max(360, 1058//2.7) = 391, frame = 667
        self.assertEqual(self.docks._frame_shares([frame, column], 1058), [667, 391])
        # Below the floor the equal split comes back.
        # At 600: column = max(360, 600//2.7) = 360, frame = 240 < 300(equal) -> [300, 300]
        self.assertEqual(self.docks._frame_shares([frame, column], 600), [300, 300])
        # No frame in the pair, no preference; and a group of three is nobody's ratio.
        self.assertEqual(self.docks._frame_shares([column, column], 1280), [640, 640])
        self.assertEqual(self.docks._frame_shares([frame, column, column], 1280),
                         [426, 426, 426])

    def test_the_frame_share_is_on_screen_when_the_ask_returns(self):
        """Ruling 10.68: the arrangement lands its ratio inside the call, not on a timer.

        The share is what a caller of ``set_layout_mode`` is promised, so it has to be readable
        when that call returns.  Reading it later was the defect: one ask moved the pair only part
        of the way toward the share, so a snapshot taken between the passes recorded whatever
        intermediate split that machine had reached -- one tree measured the same panel 767, 669
        and 581 wide on three runs.  Both halves are pinned here: the width agrees with the ask
        with no event loop pass in between, and the deferred pass does not move it, which is what
        makes that pass a backstop rather than a fourth chance to shift the answer.
        """
        self.docks.add_tab("viewport", "3D viewport", _content("frame"), tab_id="viewport:1")
        self.docks.add_tab("hierarchy", "Hierarchy outliner", _content("column"),
                           tab_id="hierarchy:2")
        _pump()
        self.docks.set_layout_mode("split_h")
        frame = self.docks.panel("viewport:1")
        column = self.docks.panel("hierarchy:2")
        asked = self.docks._frame_shares([frame, column], self.window.width())
        landed = [frame.width(), column.width()]
        self.assertTrue(all(abs(one - ask) <= BALANCE_SLACK_PX
                            for one, ask in zip(landed, asked)),
                        "asked %r, read back %r with no event loop pass in between"
                        % (asked, landed))
        self.assertGreater(frame.width(), column.width(), landed)
        self.assertGreaterEqual(column.width(), MIN_COLUMN_W, landed)
        _settle(SETTLE_MS + 40, 4)
        self.assertEqual([frame.width(), column.width()], landed,
                         "the split moved after the arrangement had already been asked for")

    def test_floating_and_area_moves(self):
        self._add(("A", "B"))
        self.assertTrue(self.docks.set_floating("A", True))
        _pump()
        self.assertTrue(self.docks.panel("A").isFloating())
        self.docks.set_floating("A", False)
        self.assertTrue(self.docks.move_to_area("A", Qt.RightDockWidgetArea))
        _pump()
        self.assertEqual(self.window.dockWidgetArea(self.docks.panel("A")),
                         Qt.RightDockWidgetArea)

    def test_moved_area_survives_layout_change(self):
        # Regression: apply_layout_mode used to re-add every panel to the left
        # area, silently undoing a drag to the right edge.
        self._add(("A", "B", "C"))
        self.docks.move_to_area("C", Qt.RightDockWidgetArea)
        _pump(8)
        self.assertEqual(self.window.dockWidgetArea(self.docks.panel("C")),
                         Qt.RightDockWidgetArea)
        self.docks.set_layout_mode("split_v")
        _pump(8)
        self.assertEqual(self.window.dockWidgetArea(self.docks.panel("C")),
                         Qt.RightDockWidgetArea,
                         "layout change must not discard the user's dock area")
        self.assertEqual(self.docks.snapshot()["mode"], "split_v")
        for panel in self.docks.panels():
            self.assertTrue(panel.isVisibleTo(self.window))

    def test_ascii_slug(self):
        self.assertEqual(ascii_slug("Vi/ew 2"), "Vi_ew_2")
        self.assertEqual(ascii_slug("###", "panel"), "panel")

    def test_rebuilt_arrangement_retires_stale_tab_bars(self):
        # Regression (shell acceptance): ``apply_layout_mode`` detaches every dock and re-adds
        # it, and Qt drops the old group's tab bar out of its cache *without hiding it*.  The
        # leftover bar keeps its last geometry and its old tab list, so it paints an empty
        # rounded box wherever the new arrangement puts a panel, and it stays there through
        # every later resize because nothing owns it any more.  In the shipped shell the box
        # landed on the Advanced Render panel's left edge.
        self._add(("A", "B"))
        _settle(60)
        self.docks.add_tab("kind", "C", _content("C"), tab_id="C")
        _pump(10)
        _settle(60)
        bars = [bar for bar in self.window.findChildren(QTabBar)
                if str(bar.metaObject().className()) == "QMainWindowTabBar"]
        shown = [bar for bar in bars if bar.isVisible() and bar.count() > 1]
        self.assertEqual(len(shown), 1,
                         "stale tab bars left visible: {0}".format(
                             [[bar.tabText(i) for i in range(bar.count())]
                              for bar in bars if bar.isVisible()]))
        self.assertEqual([shown[0].tabText(i) for i in range(shown[0].count())],
                         ["A", "B", "C"])
        # And the rebuild must not have taken the working strip with it: raising a tab still
        # moves the bar's current index, which is the only thing a user can switch panels by.
        shown[0].setCurrentIndex(1)
        _pump(6)
        self.assertEqual(shown[0].currentIndex(), 1)

    def test_closing_a_tab_leaves_no_phantom_strip(self):
        # Companion gate.  Closing a tab rebuilds everything, and Qt dissolves the closing
        # group's bar along with it: without the retire, the bar the panel had *before* the
        # closed dock joined it stays visible with a geometry nothing will ever move again,
        # so after the next resize the shell carries both a live strip and a phantom one.
        # The rebuild leaves the group without a visible strip until the next polish -- that
        # pre-dates this fix and is not what this gate asks -- but the phantom must go.
        self._add(("A", "B", "C"))
        _settle(60)
        self.docks.close_tab("C")
        _pump(10)
        _settle(60)
        self.window.resize(1100, 760)
        _pump(10)
        _settle(60)
        bars = [bar for bar in self.window.findChildren(QTabBar)
                if str(bar.metaObject().className()) == "QMainWindowTabBar"]
        shown = [[bar.tabText(i) for i in range(bar.count())]
                 for bar in bars if bar.isVisible() and bar.count() > 1]
        self.assertEqual(shown, [["A", "B"]],
                         "after a close, the only strip is the survivors' own: {0}".format(shown))

    def test_rebuild_with_a_hidden_tab_keeps_a_strip(self):
        # The rebuild happens while a tab is dismissed, so the group's title list the bars
        # were built from is not the list the next arrangement shows.  Whatever Qt left
        # behind, at least one strip the survivors can use must stay on screen.
        self._add(("A", "B", "C"))
        _settle(60)
        self.docks.set_tab_visible("B", False)
        self.docks.apply_layout_mode("tabs")
        _pump(10)
        _settle(60)
        bars = [bar for bar in self.window.findChildren(QTabBar)
                if str(bar.metaObject().className()) == "QMainWindowTabBar"]
        shown = [bar for bar in bars if bar.isVisible() and bar.count() > 1]
        self.assertTrue(shown, "a rebuild beside a hidden tab must keep a usable strip")
        lists = [[bar.tabText(i) for i in range(bar.count())] for bar in shown]
        self.assertIn(["A", "C"], lists,
                      "no visible strip shows the surviving tabs: {0}".format(lists))

    def test_tab_visibility_round_trip_retires_the_stale_strip(self):
        # Showing a tab back does not rebuild the arrangement, so without the trailing retire
        # the strip of the two-tab era stays visible next to the live one and keeps the
        # geometry of a group that no longer exists -- the stray box again, one round trip
        # later than the add-tab case.
        self._add(("A", "B", "C"))
        _settle(60)
        self.docks.set_tab_visible("B", False)
        self.docks.apply_layout_mode("tabs")
        _pump(10)
        _settle(60)
        self.docks.set_tab_visible("B", True)
        _pump(10)
        _settle(120)
        bars = [bar for bar in self.window.findChildren(QTabBar)
                if str(bar.metaObject().className()) == "QMainWindowTabBar"]
        shown = [[bar.tabText(i) for i in range(bar.count())]
                 for bar in bars if bar.isVisible() and bar.count() > 1]
        self.assertEqual(shown, [["A", "B", "C"]],
                         "the two-tab strip outlived its group: {0}".format(shown))

    def test_duplicate_strip_strays_no_more_after_a_resize(self):
        # The retire runs at a rebuild, where the stale strip of the old group still sits
        # exactly on the live one and nothing can tell them apart.  They part when the window
        # moves -- the live strip follows the group, the stale one keeps the old geometry --
        # and the trailing retire of that resize is what finally catches it.
        self._add(("A", "B", "C"))
        _settle(60)
        self.docks.set_tab_visible("B", False)
        self.docks.apply_layout_mode("tabs")
        _pump(10)
        _settle(60)
        self.window.resize(1100, 760)
        _pump(10)
        _settle(120)
        bars = [bar for bar in self.window.findChildren(QTabBar)
                if str(bar.metaObject().className()) == "QMainWindowTabBar"]
        shown = [[bar.tabText(i) for i in range(bar.count())]
                 for bar in bars if bar.isVisible() and bar.count() > 1]
        self.assertEqual(shown, [["A", "C"]],
                         "a strip that stopped following its group stayed visible: {0}".format(shown))


# ---------------------------------------------------------------------------
# the width floor a scrolling panel hides (ruling 10.116)
# ---------------------------------------------------------------------------

class TestPanelWidthFloor(unittest.TestCase):
    """The Advanced Render panel cannot be stood in a width where its own rows are cut off.

    The defect this guards is not a ratio: the panel is a ``QScrollArea`` with the horizontal bar
    switched off, so a row that demands more than the viewport paints into loses its right-hand
    controls silently.  A scroll area answers ``minimumSizeHint`` with its own chrome, so nothing
    that asked the panel how wide it must be could see the demand -- a dock, a splitter, a grab.
    Every assertion here is a *relation* between the panel's rows and the room it was given, so the
    guard survives a row being restyled narrower or wider; it never names a pixel count.
    """

    def setUp(self):
        self.app = _app()
        self.settings = _fresh_settings()
        self.addCleanup(self.settings.clear)

    def tearDown(self):
        _pump()
        _destroy(getattr(self, "window", None))
        self.window = None
        _pump()

    def _arp(self):
        from atreeviewer.ui.advanced_render import AdvancedRenderTab
        return AdvancedRenderTab(controller=None)

    def _over_viewport(self, tab):
        """Row keys whose own demand is wider than the viewport they were handed."""
        viewport = int(tab.scroll.viewport().width())
        out = []
        for key in tab._order:
            row = tab._rows.get(key)
            if row is None:
                continue
            if int(row.host.minimumSizeHint().width()) > viewport:
                out.append(key)
        return out, viewport

    def _demand(self, tab):
        """What the panel's rows ask for, which is what the viewport has to hand them.

        The floor written on the scroll area is this figure *plus* the frame and the vertical bar, so
        the room a row actually paints into is the demand, not the floor -- asserting the viewport
        reaches the floor would demand the same pixels twice and fail on the honest bar's width.
        """
        return int(tab.host.minimumSizeHint().width())

    def test_the_panel_writes_its_own_row_floor(self):
        """The floor is the measured demand plus what the frame and the bar take, not a literal."""
        tab = self._arp()
        try:
            demand = self._demand(tab)
            chrome = 2 * int(tab.scroll.frameWidth())
            if tab.scroll.verticalScrollBarPolicy() != Qt.ScrollBarAlwaysOff:
                chrome += int(tab.scroll.verticalScrollBar().sizeHint().width())
            self.assertGreater(demand, 0, "the body asked for nothing at all")
            self.assertEqual(tab.row_floor_width(), demand + chrome)
            self.assertEqual(tab.scroll.minimumWidth(), tab.row_floor_width())
            # The tab's own minimum carries the floor plus its margins, which is what lets any
            # container -- not only DockManager -- refuse to stand it narrower.
            self.assertGreaterEqual(tab.minimumSizeHint().width(), tab.row_floor_width())
        finally:
            _destroy(tab)

    def test_a_narrower_show_is_refused_rather_than_painted_past(self):
        """Asking the panel for a width below its floor does not buy a clipped panel."""
        tab = self._arp()
        try:
            demand = self._demand(tab)
            tab.resize(max(1, demand // 3), 780)
            tab.show()
            _pump(10)
            over, viewport = self._over_viewport(tab)
            self.assertGreaterEqual(tab.width(), tab.minimumSizeHint().width(),
                                    "the panel was stood narrower than its own floor")
            self.assertGreaterEqual(viewport, demand,
                                    "the viewport kept the narrow width instead of the floor")
            self.assertEqual(over, [], "rows lose their right-hand controls at viewport %d"
                             % viewport)
        finally:
            tab.hide()
            _destroy(tab)

    def test_the_dock_cannot_be_asked_below_the_floor(self):
        """``resizeDocks`` cannot drive the ARP column under what its rows need, and the note says so."""
        self.window = QMainWindow()
        self.window.resize(1280, 800)
        self.docks = DockManager(self.window, settings=self.settings)
        self.window.show()
        _pump()
        placeholder = QWidget()
        self.docks.add_tab("viewport", "Viewport", placeholder, tab_id="viewport:1")
        tab = self._arp()
        self.docks.add_tab("advanced_render", "Advanced Render", tab,
                           tab_id="advanced_render:1")
        self.docks.apply_layout_mode("tabs", persist=False)
        _pump(12)
        panel = self.docks.panel("advanced_render:1")
        demand = self._demand(tab)
        self.window.resizeDocks([panel], [max(1, demand // 3)], Qt.Horizontal)
        _pump(12)
        over, viewport = self._over_viewport(tab)
        self.assertGreaterEqual(viewport, demand,
                                "the dock took a width that clips its rows")
        self.assertEqual(over, [])
        # The disclosure is written on the settle beat the ask arms, and a settle needs wall clock:
        # ``processEvents`` does not advance the clock, so the trailing edge has not expired however
        # many turns are pumped.
        _settle(SETTLE_MS + 40.0, 10)
        over, viewport = self._over_viewport(tab)
        landed = abs(int(panel.width()) - max(1, demand // 3)) <= BALANCE_SLACK_PX
        if not landed:
            note = self.docks.balance_note()
            self.assertTrue(note,
                            "a split the floors outranked was delivered without a note")
            self.assertIn("advanced_render:1", note)
            # The ask has to be in the line, not merely the dock's name: the reader is owed the
            # number that was refused, which is the only evidence the caller has that it never moved.
            self.assertIn(str(max(1, demand // 3)), note)

    def test_the_floor_follows_a_demand_that_changed_and_a_show_that_followed(self):
        """Neither direction of a demand change may leave the written figure behind the rows.

        The stale-*low* half of the merged-tree defect: the floated route came back from a real hide
        and show floored at 92 px over an unfolded demand of 444 px, because the figure re-applied on
        a show was the one the panel had derived while its rows were folded.  An unfolded panel then
        stood in a viewport its own rows overfilled by 108 px and nothing refused the width -- the
        silent clipping 10.116 is written against.  A fold is what changed the demand there, and
        hiding the widest row is the same change on a branch that has no folds, so this guard bites
        wherever the panel does.
        """
        tab = self._arp()
        try:
            demand = self._demand(tab)
            # The body asks for the widest thing it holds, and that figure is usually a tie: several
            # rows reach the same width at once, and on a branch with sections a heading or a note
            # line holds it after the rows are gone.  So the parts to take away are read off the
            # body's own layout -- every widget in it, nested boxes included -- and all of those at
            # the maximum go off screen together.
            parts = []
            queue = [tab.host.layout()]
            while queue:
                box = queue.pop()
                for index in range(box.count()):
                    item = box.itemAt(index)
                    child = item.widget() if item is not None else None
                    if child is None:
                        if item is not None and item.layout() is not None:
                            queue.append(item.layout())
                        continue
                    parts.append(child)
            widths = [int(one.minimumSizeHint().width()) for one in parts]
            top = max(widths)
            holders = [one for one, wide in zip(parts, widths) if wide == top]
            self.assertTrue(any(wide < top for wide in widths),
                            "every part of the body asks for one width, so none can be taken away")
            for one in holders:
                one.setVisible(False)
            _settle(30.0, 8)
            self.assertLess(tab.row_floor_width(), demand,
                            "the demand stood where it was with the widest parts of the body gone")
            self.assertEqual(int(tab.scroll.minimumWidth()), tab.row_floor_width(),
                             "the written floor did not follow the rows down")
            tab.hide()
            _pump(4)
            tab.show()
            _pump(12)
            for one in holders:
                one.setVisible(True)
            _settle(30.0, 8)
            self.assertGreaterEqual(self._demand(tab), demand,
                                    "the rows did not come back to what they demanded")
            self.assertEqual(int(tab.scroll.minimumWidth()), tab.row_floor_width(),
                             "a show left the panel under the demand its rows came back to")
            # The figure the panel claims is the one it wrote, so no container can be holding an
            # older number under the same minimum.
            self.assertEqual(int(tab.scroll.property("atvFloorClaim")), tab.row_floor_width(),
                             "the panel kept claiming the floor it stopped deriving")
            over, viewport = self._over_viewport(tab)
            self.assertGreaterEqual(viewport, self._demand(tab),
                                    "the viewport came back narrower than the rows after a show")
            self.assertEqual(over, [], "rows lost their right-hand controls at viewport %d"
                             % viewport)
        finally:
            tab.hide()
            _destroy(tab)

    def test_a_fold_hands_the_room_back_and_an_unfold_asks_it_again(self):
        """The floor is a live figure across a fold, a real hide and show, and an unfold.

        Both halves of the merged-tree defect in one run, in the order a person meets them: frozen,
        where the dock sat on the expanded 444 px while every section was shut and the panel column
        kept 312 px of minimum nobody needed; and stale-low, where the same panel came back from a
        hide and show floored at the folded figure.  Folding is the demand change that happens most
        often in this panel, so the derivation has to answer it, hand the room back, and take it
        again on the way out.
        """
        try:
            from atreeviewer.ui import advanced_render as ar
            ar.reset_fold_memory  # an attribute read, so a rename cannot make this silently skip
        except Exception:
            self.skipTest("this branch has no collapsible sections, so there is no fold to follow")
        tab = self._arp()
        try:
            tab.resize(640, 780)
            tab.show()
            _pump(10)
            keys = list(tab.section_keys())
            self.assertTrue(keys, "the panel built no sections to fold")
            open_floor = tab.row_floor_width()
            for key in keys:
                tab.set_section_open(key, False)
            _settle(30.0, 8)
            folded = tab.row_floor_width()
            self.assertLess(folded, open_floor,
                            "shutting every section handed no room back")
            self.assertEqual(int(tab.scroll.minimumWidth()), folded,
                             "the floor stood at the expanded figure while the panel was folded")
            tab.hide()
            _pump(4)
            tab.show()
            _settle(30.0, 8)
            self.assertEqual(int(tab.scroll.minimumWidth()), tab.row_floor_width(),
                             "a show during a fold wrote a floor the rows do not answer to")
            for key in keys:
                tab.set_section_open(key, True)
            _settle(30.0, 8)
            self.assertGreaterEqual(tab.row_floor_width(), open_floor,
                                    "the unfolded panel asks for less than it did before the fold")
            self.assertEqual(int(tab.scroll.minimumWidth()), tab.row_floor_width(),
                             "an unfold after a real hide and show left the floor under the rows")
            over, viewport = self._over_viewport(tab)
            self.assertEqual(over, [], "rows lost their right-hand controls after refolding at "
                                       "viewport %d" % viewport)
        finally:
            ar.reset_fold_memory()
            tab.hide()
            _destroy(tab)


# ---------------------------------------------------------------------------
# tabbed-group extents and the balance-note announcement (shell acceptance)
# ---------------------------------------------------------------------------

class TestTabbedGroupExtents(unittest.TestCase):
    """A tab group's rectangle is what its raised member holds, and the bar says so as it moves.

    Two shell bugs dev1's acceptance found inside the real ``QMainWindow``/``DockManager`` shell,
    both reachable without any ARP panel gate of their own.  The moment a sibling tab is raised,
    Qt parks a tab group's head dock at negative coordinates and stops updating its geometry, so
    every extent the balance machinery read off the head was the width of a resize long gone: on
    the shell, a 1280 -> 828 -> 1280 cycle drifted the viewport ratio from 1.704 to 1.066, and at
    1600 the stale readback agreed with an equal split inside ``BALANCE_SLACK_PX``, so a 1.001
    ratio went out with an empty note.  And ``_publish_balance_note`` announced only the
    empty-to-non-empty edge, so a refusal whose sentence changed -- a different room, a different
    floor -- was never announced and the status bar went on stating a room the window was no
    longer in.

    The right column here is a plain wide panel, not the Advanced Render one: offscreen the ARP
    panel's note line pins its floor at 593 px, which is the width the head froze at, so a gate
    built on it cannot tell the substitution from the raw read.  A panel that demands 456 px
    varies its column across the cycle (473 fresh, 456 at the floor, 592 at 1600), which is what
    makes the parked head's frozen width observable; the parking and the reads it feeds are all
    this module's own code, none of it panel-specific.
    """

    #: What the wide right-column panel demands, chosen under the fresh ratio share so the 1280
    #: split lands (1280 / (1 + VIEWPORT_RATIO) = 474) and the ratio is observable at all.
    WIDE_MIN_W = 456

    def setUp(self):
        self.app = _app()
        self.settings = _fresh_settings()
        self.addCleanup(self.settings.clear)

    def tearDown(self):
        _pump()
        _destroy(getattr(self, "window", None))
        self.window = None
        _pump()

    def _wide_content(self):
        label = _content("W")
        label.setMinimumWidth(self.WIDE_MIN_W)
        return label

    def _shell(self):
        """The certified shell shape: a viewport left, a tabbed right group headed by the outliner.

        The wide panel is the third right-side tab and the one left raised (``add_tab`` selects it
        after the rebuild), which is what parks the group's head and freezes its geometry.  Returns
        ``(viewport, head, wide)``.
        """
        self.window = QMainWindow()
        self.window.resize(1280, 800)
        self.docks = DockManager(self.window, settings=self.settings)
        self.window.show()
        _pump()
        self.docks.add_tab("viewport", "Viewport", _content("V"), tab_id="viewport:1")
        self.docks.add_tab("hierarchy", "Head", _content("H"), tab_id="hierarchy:2")
        self.docks.add_tab("advanced_render", "Wide", self._wide_content(),
                           tab_id="advanced_render:3")
        _pump(12)
        _settle(SETTLE_MS + 40.0, 10)
        return (self.docks.panel("viewport:1"), self.docks.panel("hierarchy:2"),
                self.docks.panel("advanced_render:3"))

    def _to(self, width, height):
        self.window.resize(width, height)
        _pump(10)
        _settle(SETTLE_MS + 60.0, 10)

    def test_extents_read_a_tabbed_group_through_its_raised_member(self):
        viewport, head, wide = self._shell()
        self._to(1600, 800)
        self.assertLess(int(head.geometry().x()), 0,
                        "premise: the raised sibling never parked the head off the frame")
        self.assertNotEqual(int(head.width()), int(wide.width()),
                            "premise: the parked head froze at the raised member's width, so "
                            "this gate cannot tell the substitution from the raw read")
        self.assertEqual(self.docks._extents([head], Qt.Horizontal), [int(wide.width())],
                         "a parked member's extent is the raised member's, not the frozen "
                         "geometry Qt stopped updating")
        live = self.docks._competing([viewport, head], Qt.Horizontal)
        self.assertEqual(self.docks._group_side(live, Qt.Horizontal),
                         int(viewport.width()) + int(wide.width()),
                         "the room the shares divide is the viewport plus the raised member's "
                         "column, not a sum with a parked head's stale width in it")

    def test_the_resize_cycle_holds_the_viewport_ratio(self):
        viewport, head, wide = self._shell()

        def pair_ratio():
            return int(viewport.width()) / max(1, int(wide.width()))

        self.assertAlmostEqual(pair_ratio(), VIEWPORT_RATIO, delta=0.05,
                               msg="the fresh window already missed the shipped ratio")
        # The floor-pinned window: both columns stand on their own minimum, so the ratio ask is
        # not what lands here -- the squeeze is.
        self._to(200, 800)
        self.assertEqual(self.window.width(), int(viewport.minimumWidth()) + self.WIDE_MIN_W,
                         "the window did not sit on its own minimum hint")
        self.assertEqual(int(viewport.width()), int(viewport.minimumWidth()),
                         "the viewport did not stand on its floor at the pinned window")
        self.assertEqual(int(wide.width()), self.WIDE_MIN_W,
                         "the wide column did not stand on its floor at the pinned window")
        self._to(1280, 800)
        self.assertAlmostEqual(pair_ratio(), VIEWPORT_RATIO, delta=0.05,
                               msg="the cycle drifted the viewport ratio; the pair was read off "
                               "a parked head dock")
        self.assertEqual(self.docks.balance_note(), "",
                         "a cycle that landed the shipped ratio still reported a refusal")
        self._to(1600, 800)
        self.assertAlmostEqual(pair_ratio(), VIEWPORT_RATIO, delta=0.05,
                               msg="the drifted pair carried into 1600 as a near-equal split")
        self.assertEqual(self.docks.balance_note(), "",
                         "a landed split at 1600 was reported as a refusal")

    def test_the_group_side_spans_the_room_the_layout_delivered(self):
        viewport, head, wide = self._shell()
        live = self.docks._competing([viewport, head], Qt.Horizontal)
        for width, height in ((900, 700), (1280, 800), (1600, 800)):
            self._to(width, height)
            self.assertLess(int(head.geometry().x()), 0,
                            "premise: the head dock came back on the frame at %d" % width)
            side = self.docks._group_side(live, Qt.Horizontal)
            self.assertEqual(side, int(viewport.width()) + int(wide.width()),
                             "at %d the shares divided %d while the screen holds %d"
                             % (width, side, int(viewport.width()) + int(wide.width())))
            self.assertLessEqual(side, self.window.width() + BALANCE_SLACK_PX,
                                 "at %d the group was handed a cardinal past its own window"
                                 % width)

    def test_a_changed_refusal_is_announced_again(self):
        viewport, head, wide = self._shell()
        seen = []
        self.docks.balance_note_changed.connect(seen.append)
        self._to(1100, 800)
        first = self.docks.balance_note()
        self.assertTrue(first, "no refusal was derived at 1100, so there was nothing to announce")
        self.assertIn(first, seen, "the first refusal was never announced")
        self.assertEqual(seen[-1], first,
                         "the bar was left holding something other than the refusal")
        self._to(900, 700)
        second = self.docks.balance_note()
        self.assertTrue(second, "no refusal was derived at 900, so the reason never changed")
        self.assertNotEqual(second, first,
                            "premise: both windows derived the same sentence, so nothing changed")
        self.assertIn(second, seen,
                      "a refusal whose sentence changed was never announced; the bar still "
                      "holds: %s" % first)
        self.assertEqual(seen[-1], second,
                         "the bar was left holding the refusal the window had moved out of")

    def test_an_identical_sentence_is_not_re_announced(self):
        viewport, head, wide = self._shell()
        seen = []
        self.docks.balance_note_changed.connect(seen.append)
        self._to(900, 700)
        note = self.docks.balance_note()
        self.assertTrue(note, "no refusal was derived at 900, so there was nothing to hold")
        before = list(seen)
        self.assertTrue(before, "the refusal was never announced in the first place")
        # An identical relayout: the replay re-derives the same line, then one more publish.
        self.docks._rebalance()
        _pump(10)
        _settle(SETTLE_MS + 60.0, 10)
        self.assertEqual(self.docks.balance_note(), note,
                         "premise: the replay derived a different sentence")
        self.assertEqual(seen, before,
                         "an unchanged sentence was announced again")
        self.docks._publish_balance_note()
        self.assertEqual(seen, before, "an identical publish announced again")
        self.assertEqual(self.docks._balance_note_sent, note,
                         "the remembered text stopped matching the note on the bar")

    def test_a_cleared_note_keeps_the_next_refusal_an_announcement(self):
        viewport, head, wide = self._shell()
        seen = []
        self.docks.balance_note_changed.connect(seen.append)
        self._to(900, 700)
        note = self.docks.balance_note()
        self.assertTrue(note, "no refusal was derived at 900, so there was nothing to clear")
        held = list(seen)
        self.assertTrue(held, "the refusal was never announced in the first place")
        self._to(1280, 800)
        self.assertEqual(self.docks.balance_note(), "",
                         "the refusal outlived the window that derived it")
        self.assertEqual(seen, held, "an empty note was announced, not just cleared")
        self.assertEqual(self.docks._balance_note_sent, "",
                         "the empty note did not clear the remembered text")
        self._to(900, 700)
        self.assertEqual(self.docks.balance_note(), note,
                         "premise: the same window derived a different sentence the second time")
        self.assertEqual(seen[-1], note,
                         "a refusal after a clear was never announced")


# ---------------------------------------------------------------------------
# main window
# ---------------------------------------------------------------------------

class TestMainWindow(unittest.TestCase):
    def setUp(self):
        self.app = _app()
        self.settings = _fresh_settings()
        self.controller = FakeController(21)
        self.window = MainWindow(controller=self.controller,
                                 settings=self.settings,
                                 restore_layout=False)
        # The viewport pumps as soon as the window is on screen, and a session with no
        # frame source at all is a failure the tab reports (one status line).  This
        # class is about dock and status surface, so it gets the renderer a real
        # session has, instead of racing that line against the load message.
        self.window.set_renderer(FakeRenderer())
        self.window.resize(1280, 800)
        self.window.show()
        _pump()

    def tearDown(self):
        self.window.dispose()
        self.settings.clear()
        self.settings.sync()
        _pump()
        _destroy(self.window)

    def test_default_size_and_drop_target(self):
        self.assertEqual(self.window.width(), 1280)
        self.assertEqual(self.window.height(), 800)
        self.assertTrue(self.window.acceptDrops())

    def test_dispose_releases_a_panel_that_never_got_a_tab(self):
        """A lazily built panel nobody mounted must not outlive the window.

        The panel factories are reachable from paths that only need the object, and
        until a tab adopts a panel it has no parent, which makes it a top level window
        to Qt.  Closing the window cannot reach it, so without an explicit release it
        stays alive after teardown, stays on screen and shows up as a leak.
        """
        panel = self.window._ensure_hierarchy()
        self.assertIsNone(panel.parentWidget(),
                          'the panel is meant to be unmounted in this test')
        before = len(self.app.topLevelWidgets())
        self.window.dispose()
        self.assertFalse(shiboken6.isValid(panel),
                         'an unmounted panel survived the window teardown')
        self.assertLessEqual(len(self.app.topLevelWidgets()), before)

    def test_viewport_tab_exists_before_any_asset(self):
        # CONTRACT.md 9.2 makes the canvas a startup lifetime, not a load side
        # effect: the viewport is there from the first frame, so releasing it on
        # close is always exercised.
        self.assertEqual(self.window.tab_titles(), ["3D Viewport"])
        tab = self.window.viewport_tab()
        self.assertIsNotNone(tab)
        self.assertIs(self.window.add_tab("viewport", "3D Viewport"), tab)
        self.assertEqual(tab.render_items(), [])
        self.assertEqual(tab.snapshot()["items"], 0)
        canvas = tab.ensure_render_canvas()
        _pump()
        self.assertIsNotNone(canvas, tab.canvas_error())
        self.window.dispose()
        self.assertIsNone(tab.canvas())
        # Window disposal deletes the widget for real, which is what keeps the
        # canvas from outliving the renderer that owns its device.
        self.assertFalse(shiboken6.isValid(canvas))

    def test_open_path_creates_and_reuses_tabs(self):
        _load(self.window, os.path.join("assets", "Tree_D.atree"))
        titles = self.window.tab_titles()
        self.assertIn("Hierarchy Outliner", titles)
        self.assertIn("3D Viewport", titles)
        self.assertIn("Material Editor", titles)
        self.assertEqual(len(self.window.tab_ids()), 3)
        # Reopening must not stack duplicates.
        _load(self.window, os.path.join("assets", "Tree_D.atree"))
        self.assertEqual(len(self.window.tab_ids()), 3)

    def test_rejects_unsupported_extension(self):
        controller = controller_target(self.window.controller)
        before = getattr(controller, "async_load_count", None)
        _load(self.window, "C:/tmp/not_a_tree.txt")
        # The viewport exists from startup; a rejected path must not add the
        # asset driven tabs or clear the ones already open.
        self.assertEqual(self.window.tab_titles(), ["3D Viewport"])
        self.assertIn("unsupported file type", self.window.last_error())
        # Section 5: a path the window will not load may never reach the worker thread,
        # so the load report says nothing was started rather than hiding a running load.
        state = self.window.load_state()
        self.assertEqual(state.get("phase", ""), "", state)
        self.assertFalse(state.get("pending"), state)
        self.assertEqual(state.get("worker", ""), "", state)
        if before is not None:
            self.assertEqual(controller.async_load_count, before,
                             "an unsupported path still started a background load")

    def test_add_tab_validates_kind(self):
        with self.assertRaises(ValueError):
            self.window.add_tab("bogus", "Bogus")
        widget = self.window.add_tab("material", "Material Editor")
        self.assertIsInstance(widget, MaterialEditorTab)

    def test_status_bar_reports_file_and_nodes(self):
        _load(self.window, "C:/data/Tree_Yoshino_Cherry_01_A.atree")
        message = self.window.statusBar().currentMessage()
        self.assertIn("Tree_Yoshino_Cherry_01_A.atree", message)
        self.assertIn("nodes 21", message)
        # Section 5 asks the window for a loading state, so the finished load has to say
        # which route it took and where it ended, from the window's own report.
        state = self.window.load_state()
        self.assertEqual(state.get("phase"), "ready", state)
        self.assertEqual(state.get("mode"), "async", state)
        self.assertEqual(state.get("worker"), "atreeviewer-load", state)
        self.assertFalse(state.get("pending"), state)
        self.assertGreaterEqual(float(state.get("elapsed_ms") or 0.0), 0.0, state)

    def test_the_status_line_names_an_asset_the_window_never_loaded(self):
        """A loaded session whose load did not come from this window is still loaded.

        ``_update_status`` read ``self._loaded_path``, which only the window's own load route
        writes, so a session the controller or a script or the ``tools/`` timing instruments
        loaded showed the file offer over a drawn canopy: the bar said "no asset loaded" while the
        viewport was full of tree.  The controller already publishes the fact on the door the same
        call reads -- ``stats()["loaded"]`` on the shipped session, ``stats()["path"]`` on the
        stand-in and on ``summary()`` -- so the bar falls back to it, exactly as
        ``ControllerBridge.loaded_path`` does.  A session that published nothing keeps saying the
        empty sentence: the fallback reads an answer, it does not invent one.
        """
        def name_of(message):
            return message.split(" | ")[0]

        controller = controller_target(self.window.controller)
        controller.load("C:/data/restored/session_restored.atree")
        self.window._loaded_path = ""
        self.window._update_status()
        message = self.window.statusBar().currentMessage()
        self.assertEqual(name_of(message), "session_restored.atree", message)
        self.assertNotIn(status_text.NO_ASSET, message, message)
        self.assertTrue(message.isascii(), message)

        # Both spellings are read, and the window's own value still wins when it has one.
        self.assertEqual(ui_main._published_asset_name({"loaded": "F:/a/b/one.atree"}),
                         "one.atree")
        self.assertEqual(ui_main._published_asset_name({"path": "F:/a/b/two.atree"}),
                         "two.atree")
        self.assertEqual(ui_main._published_asset_name(
            {"loaded": "F:\\a\\b\\three.atree"}), "three.atree")
        self.assertEqual(
            ui_main._published_asset_name({"loaded": "", "path": "F:/c/d.atree"}),
            "d.atree", "an empty first door falls through to the second")
        # A published path is a file path, and the helper does not second-guess it: what it
        # strips is the last component of whatever the session named.
        self.assertEqual(ui_main._published_asset_name({"loaded": "F:/a/b/"}), "b")
        # Nothing usable is no answer, and a report must not raise on a strange reply.
        for reply in ({"loaded": ""}, {"loaded": None}, {"path": 7}, {}, None, [], "text"):
            self.assertEqual(ui_main._published_asset_name(reply), "", reply)
        self.window._loaded_path = "C:/data/own/window_own.atree"
        self.window._update_status()
        self.assertEqual(name_of(self.window.statusBar().currentMessage()),
                         "window_own.atree")
        controller._path = ""
        self.window._loaded_path = ""
        self.window._update_status()
        self.assertEqual(name_of(self.window.statusBar().currentMessage()),
                         status_text.NO_ASSET,
                         "an empty session stopped offering a way to load one")

    def test_three_tabs_do_not_inflate_the_window(self):
        # Regression: the viewport placeholder label's size hint once pushed the
        # minimum width past 1280, so a split layout grew the window on load.
        _load(self.window, "C:/data/Tree_D.atree")
        self.assertLessEqual(self.window.minimumSizeHint().width(), 1280)
        for mode in LAYOUT_MODES:
            self.window.set_layout_mode(mode)
            _pump(12)
            self.assertEqual(self.window.width(), 1280, mode)
            self.assertEqual(self.window.height(), 800, mode)

    def test_menus_exist_and_are_triggerable(self):
        bar = self.window.menuBar()
        titles = [a.text() for a in bar.actions()]
        # Ruling 10.42 adds "Hierarchy": an outliner whose every command is a small glyph
        # cannot be driven from a keyboard, and a menu is where a user looks for the verbs.
        self.assertEqual(titles,
                         ["File", "View", "Hierarchy", "Layout", "Render", "Tabs", "Help"])
        file_menu = self._menu("File")
        self.assertIn("Load atree...", [a.text().replace("&", "")
                                        for a in file_menu.actions()])
        self.assertIn("Quit", [a.text() for a in file_menu.actions()])
        # Requirement 6 puts the common file functions in the menu bar, so the whole File
        # menu is recorded here in order -- separators included, because the export sitting
        # between the two of them is the statement that it is a file function and not a
        # render knob.  A reordered menu is a changed product decision, not a cosmetic diff.
        self.assertEqual([a.text().replace("&", "") or "--"
                          for a in file_menu.actions()],
                         ["Load atree...", "Reload Current", "--",
                          "Save Render Image...", "--", "Close Active Tab", "--",
                          "Quit"])
        layout_menu = self._menu("Layout")
        # Title Case on what a person reads (ruling 10.46); the mode id a layout is saved under
        # stays ``split_h``/``split_v`` on the action's data, which is what the assertion on
        # ``layout_mode()`` below reads back.
        self.assertEqual([a.text() for a in layout_menu.actions()],
                         ["Tabs", "Split Horizontal", "Split Vertical", "Grid"])
        help_menu = self._menu("Help")
        self.assertIn("About", [a.text() for a in help_menu.actions()])

        render_menu = self._menu("Render")
        # Voxel Backend then Voxel Granularity: the backend says which rasterizer draws the
        # boxes, the granularity says what one box stands for, and ruling 10.67 put the new
        # group beside its sibling instead of at the end of the menu.
        # Render Settings is the new submenu that carries the two idle/rendering toggles: the
        # highlight switch plus Stop Rendering When Still, which moves off the top level into it
        # (dev2 interface), so the top level now ends in the submenu rather than the action.
        self.assertEqual([a.text() for a in render_menu.actions()],
                         ["Fit View", "Channel", "Voxel Backend", "Voxel Granularity",
                          "Vertex Color", "Debug Layers", "Render Settings", ""])
        self.assertTrue(render_menu.actions()[0].isEnabled())

        layout_menu.actions()[2].trigger()
        _pump()
        self.assertEqual(self.window.layout_mode(), "split_v")
        self.assertTrue(self.window.action_load.isEnabled())

    def test_render_settings_submenu_carries_the_highlight_switch(self):
        """Render > Render Settings holds the highlight switch and the moved idle-stop toggle.

        dev2 interface, so every reference to ``render_settings_menu`` /
        ``action_highlight_selection`` / the ``"selection_highlight"`` state key is RED on
        ``main`` until dev2 lands -- the point is the frozen contract, not a green tree here.

        Assertions are wording independent on purpose: the submenu's two items are pinned by
        *identity* against ``window.action_highlight_selection`` and ``window.action_continuous``
        (dev2 froze the attribute names, not the label text), and the state agreement is read
        back through ``render_menu_state()`` beside the real ``ViewportTab`` flag rather than
        against a literal sentence.
        """
        render_menu = self._menu("Render")
        submenu = self.window.render_settings_menu
        # contract: the submenu is a real child of the top-level Render menu, holding exactly two
        # items in order -- highlight first, the moved Stop Rendering When Still second -- both
        # checkable.
        self.assertEqual(list(submenu.actions()),
                         [self.window.action_highlight_selection,
                          self.window.action_continuous],
                         "Render Settings does not hold highlight then the idle-stop toggle")
        self.assertTrue(self.window.action_highlight_selection.isCheckable())
        self.assertTrue(self.window.action_continuous.isCheckable())
        # Stop Rendering When Still moved off the top level into the submenu, so the top-level
        # Render menu must no longer list the action itself (the submenu does now).
        self.assertNotIn(self.window.action_continuous, render_menu.actions(),
                         "action_continuous is still a top-level Render item")

        # Default off, and the state accessor agrees.
        self.assertFalse(self.window.action_highlight_selection.isChecked(),
                         "the highlight switch defaults on (interface: off by default)")
        self.assertFalse(self.window.render_menu_state()["selection_highlight"],
                         "render_menu_state disagrees with the default-off check")

        # Checking the switch reaches the tab and the reported state.
        self.window.action_highlight_selection.trigger()
        _pump()
        self.assertTrue(self.window.action_highlight_selection.isChecked())
        self.assertTrue(self.window.viewport_tab().selection_highlight_enabled(),
                        "checking the menu item did not reach the viewport tab")
        self.assertTrue(self.window.render_menu_state()["selection_highlight"],
                        "render_menu_state lost selection_highlight after checking")

        # The refresh trap in ``MainWindow.refresh_render_menu``: refreshing the menu must not
        # repaint the UI check to something that disagrees with the tab's real state.
        self.window.refresh_render_menu()
        self.assertEqual(
            bool(self.window.action_highlight_selection.isChecked()),
            bool(self.window.viewport_tab().selection_highlight_enabled()),
            "refresh_render_menu set the highlight tick against the tab's real state")
        self.assertEqual(
            bool(self.window.render_menu_state()["selection_highlight"]),
            bool(self.window.viewport_tab().selection_highlight_enabled()),
            "render_menu_state(selection_highlight) drifted from the tab after a refresh")

    def test_the_hierarchy_menu_runs_the_same_commands_as_the_toolbar(self):
        """Ruling 10.42: no outliner verb is reachable only by finding an 18 px glyph.

        The menu items call the tab methods the buttons call, so what is pinned here is the
        wiring and the keystrokes -- a second implementation would be the defect.
        """
        _load(self.window, "C:/data/Tree_D.atree")
        menu = self._menu("Hierarchy")
        self.assertEqual([a.text().replace("&", "") or "--" for a in menu.actions()],
                         ["Find in the Outliner", "Focus the Outliner", "--",
                          "Draw the Selection", "Undraw the Selection",
                          "Draw the Whole Asset", "Clear the Frame", "--",
                          "Fly to the Selection", "Open Every Branch",
                          "Close Every Branch"])
        self.assertTrue(all(a.isEnabled() for a in menu.actions()),
                        [a.text() for a in menu.actions() if not a.isEnabled()])
        for action, keys in ((self.window.action_outline_find, "Ctrl+F"),
                             (self.window.action_outline_focus, "Ctrl+Alt+H"),
                             (self.window.action_outline_draw, "Ctrl+D"),
                             (self.window.action_outline_undraw, "Ctrl+Shift+D"),
                             (self.window.action_outline_all, "Ctrl+Alt+D"),
                             (self.window.action_outline_clear, "Ctrl+Alt+X"),
                             (self.window.action_outline_locate, "Ctrl+Alt+F")):
            self.assertEqual(action.shortcut().toString(), keys, action.text())
        outline = self.window.hierarchy_tab()
        self.window.viewport_tab()
        outline.set_selected_nodes([8])
        _pump()
        self.assertEqual(self.window.viewport_tab().render_items(), [],
                         "the menu would still be drawing on selection")
        self.window.action_outline_draw.trigger()
        _pump()
        self.assertEqual([node for node, _c, _k in
                          self.window.viewport_tab().render_items()], [8])
        self.window.action_outline_undraw.trigger()
        _pump()
        self.assertEqual(self.window.viewport_tab().render_items(), [])
        self.window.action_outline_all.trigger()
        _pump()
        # "Draw the whole asset" is 21 items here: every row of the stand-in stores geometry, and
        # the draw set is uncapped on purpose (10.42), so the button's answer is the tree.
        self.assertEqual([node for node, _c, _k in
                          self.window.viewport_tab().render_items()], list(range(21)))
        self.window.action_outline_clear.trigger()
        _pump()
        self.assertEqual(self.window.viewport_tab().render_items(), [])
        self.window.action_outline_open.trigger()
        _pump()
        every = len(outline.view.open_nodes())
        self.assertGreater(every, 3)
        self.window.action_outline_close.trigger()
        _pump()
        self.assertEqual(outline.view.open_nodes(), [])
        # Focus: the keyboard reaches the tree, then the search field, from the menu alone.
        self.assertTrue(self.window.focus_outline())
        self.assertTrue(outline.view.hasFocus())
        self.window.action_outline_find.trigger()
        _pump()
        self.assertTrue(outline.search.hasFocus())
        # And a menu with no tree outliner says so instead of eating the key.
        self.window._outline = None
        self.window._sync_outline_actions()
        dead = [a for a in self._menu("Hierarchy").actions() if a.text()]
        # With no tree mounted, every command that acts on one is greyed -- except the find
        # key, whose first job is to bring the panel back.
        self.assertEqual([a.text() for a in dead if not a.isEnabled()],
                         [a.text() for a in dead
                          if a is not self.window.action_outline_find])

    def test_view_menu_toggles_tab_visibility(self):
        _load(self.window, "C:/data/Tree_D.atree")
        self.window._sync_view_actions()
        _pump()
        view_menu = self._menu("View")
        toggle = [a for a in view_menu.actions()
                  if a.text() == "Hierarchy Outliner"]
        self.assertEqual(len(toggle), 1)
        self.assertTrue(toggle[0].isChecked())
        toggle[0].trigger()
        _pump()
        self.assertFalse(toggle[0].isChecked())
        panel = self.window.docks.panel(self.window._tabs["hierarchy"])
        self.assertFalse(panel.isVisible())
        toggle[0].trigger()
        _pump()
        self.assertTrue(panel.isVisible())

    def test_help_about_text_is_ascii(self):
        text = self.window.about_text()
        self.assertIn("ATreeViewer", text)
        self.assertTrue(_is_ascii(text))

    def test_drag_and_drop_filter(self):
        # Extension filtering, ignoring existence.
        good = _FakeDropEvent(["C:/data/tree.atree", "C:/data/x.txt"])
        self.assertEqual(_first_supported_file(good, existence_check=False),
                         "C:/data/tree.atree")
        bad = _FakeDropEvent(["C:/data/x.txt"])
        self.assertEqual(_first_supported_file(bad, existence_check=False), "")
        # Existence is enforced too, so a fabricated path is refused.
        self.assertEqual(_first_supported_file(good), "")
        real = os.path.join(_TMP_DIR,
                            "drop_probe.atree")
        os.makedirs(os.path.dirname(real), exist_ok=True)
        try:
            with open(real, "wb") as handle:
                handle.write(b"ATRE")
            self.assertEqual(_first_supported_file(_FakeDropEvent([real])), real)
        finally:
            if os.path.isfile(real):
                os.remove(real)

    def test_a_dropped_asset_is_a_load(self):
        """Requirement 1, entry point 2: the drop itself starts the load.

        ``open_path`` owns a gate for every half of the load contract and
        :meth:`test_drag_and_drop_filter` owns the filter, but nothing drove ``dropEvent``
        before this test, so the wiring between them -- the filter's answer, the accept,
        the call -- could have been severed by a rename or an early return and the suite
        would have stayed green.  It therefore asserts only what that wiring owns: a real
        ``.atree`` url reaching the window produces a running background load for *that*
        path, and a refusal changes nothing.  The finished session surface belongs to
        :meth:`test_status_bar_reports_file_and_nodes` and is not re-derived here.
        """
        os.makedirs(_TMP_DIR, exist_ok=True)
        target = os.path.join(_TMP_DIR, "dropped_ginkgo.atree")
        wrong_suffix = os.path.join(_TMP_DIR, "dropped_ginkgo.txt")
        for path in (target, wrong_suffix):
            with open(path, "wb") as handle:
                handle.write(b"ATRE")
        try:
            enter = _QtUrlDropEvent([target])
            self.window.dragEnterEvent(enter)
            self.assertTrue(enter.isAccepted(),
                            "a real .atree file was refused as an offer to drop")

            drop = _QtUrlDropEvent([target])
            self.window.dropEvent(drop)
            self.assertTrue(drop.isAccepted(),
                            "the window accepted a file it then did not load")
            running = self.window.load_state()
            self.assertEqual(running.get("phase"), "running", running)
            self.assertEqual(running.get("mode"), "async", running)
            self.assertEqual(os.path.normcase(str(running.get("path", ""))),
                             os.path.normcase(target), running)
            ready = self.window.wait_for_load(2000)
            _pump(2)
            self.assertEqual(ready.get("phase"), "ready", ready)
            self.assertEqual(os.path.normcase(str(ready.get("loaded_path", ""))),
                             os.path.normcase(target), ready)

            # Phase 12 ruling 10.27 asks for one unsupported-suffix negative and no more: a
            # filtered file is refused before ``open_path`` is reached and a real drag never
            # even gets to a drop because ``dragEnterEvent`` ignores it, so the observable
            # answer is the silence itself -- no accept, no load report move, no status line,
            # no error.  The two refusals stop for different single reasons: the sidecar next
            # to the asset exists, so only its suffix can stop it, and the fabricated path
            # has the right suffix, so only its absence can stop it.  The freeze is measured
            # against a finished report rather than a pristine one, which is why the whole
            # dict is a safe equality here: every key the window writes already exists.
            settled = self.window.load_state()
            logged = len(self.window.status_messages())
            line = self.window.statusBar().currentMessage()
            for name, refused_path in (("dropped_ginkgo.txt", wrong_suffix),
                                       ("never_written.atree",
                                        "C:/data/never_written.atree")):
                move = _QtUrlDropEvent([refused_path])
                self.window.dragEnterEvent(move)
                self.assertFalse(move.isAccepted(),
                                 "{0} was offered as a drop the window takes".format(name))
                refused = _QtUrlDropEvent([refused_path])
                self.window.dropEvent(refused)
                self.assertFalse(refused.isAccepted(),
                                 "{0} was claimed as a loaded drop".format(name))
            self.assertEqual(self.window.load_state(), settled,
                             "a refused drop moved the load report")
            self.assertEqual(len(self.window.status_messages()), logged,
                             "a refused drop had something to say")
            self.assertEqual(self.window.statusBar().currentMessage(), line,
                             "a refused drop overwrote the status line")
        finally:
            for path in (target, wrong_suffix):
                if os.path.isfile(path):
                    os.remove(path)

    def test_the_load_action_prompts_then_loads(self):
        """Requirement 1, entry point 1: the Load item is a real load.

        The menu gate only asks whether ``action_load`` is enabled and ``open_path`` is
        called directly everywhere else, so the two links in between -- the ``triggered``
        connection and the dialog whose answer is handed to it -- had no coverage.  The
        dialog is replaced at the seam :func:`_prompt_open_path` looks up, which keeps that
        function's own body in the path, and the spy records the exact argument
        ``open_path`` was given: a path that arrives in the load report but not in ``seen``
        did not come from this action.  The cancel is checked first, while the window is
        still pristine, because nothing a cancelled dialog changes can be told apart from
        a load that had already started.
        """
        os.makedirs(_TMP_DIR, exist_ok=True)
        target = os.path.join(_TMP_DIR, "chosen_ginkgo.atree")
        with open(target, "wb") as handle:
            handle.write(b"ATRE")
        original_dialog = ui_main.QFileDialog
        real_open = self.window.open_path
        seen = []
        try:
            self.window.open_path = lambda path, wait_ms=0: (
                seen.append(path), real_open(path, wait_ms=wait_ms))[1]
            dialog = _StubOpenDialog("")
            ui_main.QFileDialog = dialog
            logged = len(self.window.status_messages())
            line = self.window.statusBar().currentMessage()
            self.window.action_load.trigger()
            _pump()
            self.assertEqual(seen, [], "a cancelled dialog still opened a path")
            # Field by field instead of the whole report: ``self._load_state`` starts out as
            # an empty dict (main_window.py), so a baseline taken before any load has written
            # anything is a shape this gate has no business depending on.  What a cancel owes
            # is that no load exists, and these four fields say exactly that.
            cancelled = self.window.load_state()
            self.assertEqual(cancelled.get("phase", ""), "",
                             "a cancelled dialog started a load: {0}".format(cancelled))
            self.assertFalse(cancelled.get("pending", False), cancelled)
            self.assertEqual(cancelled.get("loaded_path", ""), "", cancelled)
            self.assertEqual(int(cancelled.get("rejections") or 0), 0, cancelled)
            self.assertEqual(len(self.window.status_messages()), logged,
                             "a cancelled dialog had something to say")
            self.assertEqual(self.window.statusBar().currentMessage(), line,
                             "a cancelled dialog overwrote the status line")

            dialog.answer = target
            self.window.action_load.trigger()
            # Asked first, handed second: a trigger that never reached the prompt and a slot
            # that asked the user and then dropped the answer fail on different lines, which
            # is what makes each link of the chain separately attributable.  The stub records
            # its own call arguments, so an empty tuple here means Qt was never asked at all.
            self.assertEqual(len(dialog.args), 4,
                             "the load action never asked QFileDialog for a path")
            self.assertEqual(dialog.args[1], "Load atree", dialog.args)
            self.assertIn("*.atree", str(dialog.args[3]), dialog.args)
            self.assertEqual([os.path.normcase(str(p)) for p in seen],
                             [os.path.normcase(target)],
                             "the dialog's answer never reached open_path")
            running = self.window.load_state()
            self.assertEqual(running.get("phase"), "running", running)
            self.assertEqual(running.get("mode"), "async", running)
            self.assertEqual(os.path.normcase(str(running.get("path", ""))),
                             os.path.normcase(target), running)
            ready = self.window.wait_for_load(2000)
            _pump(2)
            self.assertEqual(ready.get("phase"), "ready", ready)
            self.assertEqual(os.path.normcase(str(ready.get("loaded_path", ""))),
                             os.path.normcase(target), ready)
        finally:
            ui_main.QFileDialog = original_dialog
            self.window.open_path = real_open
            if os.path.isfile(target):
                os.remove(target)

    def test_close_disposes_renderer_once(self):
        renderer = FakeRenderer()
        self.window.set_renderer(renderer)
        _load(self.window, "C:/data/Tree_D.atree")
        self.window.close()
        _pump()
        self.assertEqual(renderer.dispose_count, 1)
        self.assertTrue(renderer.disposed)

    def _menu(self, title: str):
        for action in self.window.menuBar().actions():
            if action.text() == title:
                return action.menu()
        self.fail("no menu named {0}".format(title))


class _ReleaseSource(FakeRenderer):
    """A frame source that records every release step the UI asks for, in order.

    It is a :class:`FakeRenderer` so the viewport keeps treating it as the renderer it
    was handed; the three release steps are the ones CONTRACT.md section 9.2 names, and
    the log is what makes the *order* assertable instead of assumed.
    """

    def __init__(self, log: list) -> None:
        FakeRenderer.__init__(self)
        self.log = log

    def detach_target(self) -> None:
        self.log.append("detach_target")

    def mark_target_destroyed(self) -> None:
        self.log.append("mark_target_destroyed")

    def dispose(self) -> None:
        self.log.append("dispose")
        FakeRenderer.dispose(self)


class _RaisingPanel(QWidget):
    """A panel whose release step fails, for the case that must not be swallowed."""

    def __init__(self, parent=None) -> None:
        QWidget.__init__(self, parent)
        self.dispose_calls = 0

    def dispose(self) -> None:
        self.dispose_calls += 1
        raise RuntimeError("release refused")


class _ReleasePanel(QWidget):
    """A panel that only has to say it was disposed, for the title bar close path."""

    def __init__(self, log: list) -> None:
        QWidget.__init__(self)
        self.log = log
        self.released = False

    def dispose(self) -> None:
        self.log.append("dispose")
        self.released = True


class TestTabDisposal(unittest.TestCase):
    """Closing a tab has to release what that tab owns, not just its layout slot.

    Phase 4 left this open and dev1's review named it (severe item 3): ``close_tab``
    unmounted the dock and handed the widget to Qt's deferred delete, so the viewport's
    own release chain -- detach the canvas attachment, mark the target destroyed, then
    dispose -- never ran.  A rendercanvas deleted while a renderer still holds its
    texture is the phase 2 exit code 139, and the window teardown path already knew the
    right order; only the close-tab path skipped it.  These tests pin the order, the
    dispose markers, the reuse of a closed kind, and the rule that a release which
    raises is recorded instead of passed over.
    """

    def setUp(self):
        self.app = _app()
        self.settings = _fresh_settings()
        self.controller = FakeController(12)
        self.window = MainWindow(controller=self.controller,
                                 settings=self.settings,
                                 restore_layout=False)
        self.log: list = []
        self.window.resize(900, 600)
        self.window.show()
        _pump()

    def tearDown(self):
        self.window.dispose()
        self.settings.clear()
        self.settings.sync()
        _pump()
        _destroy(self.window)

    def _viewport_id(self) -> str:
        ids = self.window.docks.find_by_kind("viewport")
        self.assertTrue(ids, self.window.tab_ids())
        return ids[0]

    def test_closing_the_viewport_tab_runs_the_documented_release_order(self):
        renderer = _ReleaseSource(self.log)
        self.window.set_renderer(renderer)
        tab = self.window.viewport_tab()
        canvas = tab.ensure_render_canvas()
        self.assertIsNotNone(canvas, tab.canvas_error())
        _pump()
        self.log.clear()
        tab_id = self._viewport_id()

        self.assertTrue(self.window.close_tab(tab_id))
        _pump(8)
        _flush_deletes()
        _pump(2)

        # detach before the widget can go away, the destroyed mark after it, dispose last.
        self.assertEqual(self.log,
                         ["detach_target", "mark_target_destroyed", "dispose"],
                         "the close path did not run the section 9.2 release chain")
        self.assertTrue(renderer.disposed, "the renderer outlived the tab it drew for")
        self.assertEqual(renderer.dispose_count, 1, self.log)
        self.assertTrue(tab.is_disposed(), self.log)
        self.assertIsNone(tab.canvas(), "the closed tab still points at a canvas")
        self.assertFalse(shiboken6.isValid(tab),
                         "the closed viewport panel survived the close")
        self.assertIsNone(self.window.viewport_tab(),
                          "the shell still caches a panel it has released")
        self.assertEqual(self.window.tab_ids(), [], self.window.tab_titles())
        self.assertEqual(self.window.dispose_errors(), [], self.window.snapshot())
        self.assertEqual(self.window.docks.close_errors(), [])

    def test_a_closed_viewport_reopens_as_a_fresh_panel(self):
        """Re-adding a closed kind must rebuild, never re-mount the deleted widget.

        ``_ensure_viewport`` hands back the cached tab, so a cache that outlives the
        close is a wrapper whose C++ side is gone: the next View menu click would raise
        inside Qt instead of showing a viewport again.
        """
        tab_id = self._viewport_id()
        first = self.window.viewport_tab()
        self.assertTrue(self.window.close_tab(tab_id))
        _pump(8)
        _flush_deletes()
        _pump(2)
        self.assertFalse(shiboken6.isValid(first))

        content = self.window.add_tab("viewport", "3D Viewport")
        _pump(4)

        self.assertIsNot(content, first)
        self.assertIsInstance(content, ViewportTab)
        self.assertTrue(shiboken6.isValid(content))
        self.assertFalse(content.is_disposed())
        self.assertIs(self.window.viewport_tab(), content)
        self.assertEqual(len(self.window.docks.find_by_kind("viewport")), 1,
                         self.window.docks.tab_ids())
        canvas = content.ensure_render_canvas()
        _pump(2)
        self.assertIsNotNone(canvas, content.canvas_error())
        self.assertEqual(self.window.dispose_errors(), [], self.window.snapshot())

    def test_the_title_bar_close_hides_and_close_tab_releases(self):
        """Ruling 10.42 splits the two: an X is a window gesture, not a teardown.

        The X used to run the same release path as ``close_tab``, so the ordinary act of tidying
        the desk threw away the tree the user was reading -- search text, folds and selection
        included -- and getting it back cost a fresh hierarchy sweep and a new renderer.
        ``close_tab``, which is what ``Ctrl+W`` calls, still owns the release CONTRACT 9.2 asks
        for, because that is the gesture that means "I am done with this panel".
        """
        panel_widget = _ReleasePanel(self.log)
        tab_id = self.window.docks.add_tab("probe", "Panel X", panel_widget,
                                           tab_id="probe:1")
        _pump()
        panel = self.window.docks.panel(tab_id)
        self.log.clear()

        hidden = []
        self.window.docks.tab_hidden.connect(hidden.append)
        panel.close()
        _pump(8)

        self.assertIn(tab_id, self.window.docks.tab_ids(),
                      "the title bar X destroyed the panel instead of putting it away")
        self.assertFalse(panel.isVisible())
        self.assertEqual(hidden, [tab_id], hidden)
        self.assertEqual(self.log, [], "the title bar X ran the panel's release step")
        self.assertFalse(panel_widget.released)

        self.window.docks.close_tab(tab_id)
        _pump(8)
        self.assertNotIn(tab_id, self.window.docks.tab_ids())
        self.assertEqual(self.log, ["dispose"],
                         "close_tab skipped the panel's release step")
        self.assertTrue(panel_widget.released)

    def test_a_release_that_raises_is_recorded_not_swallowed(self):
        """Requirement 1.2: the blanket ``except Exception: pass`` is gone.

        A panel whose ``dispose()`` raises is a real defect, and hiding it is what made
        the leak unreportable.  Teardown still finishes -- the layout has to lose the
        panel either way -- but the failure is named, once, in the window's own report.
        """
        panel = _RaisingPanel()
        tab_id = self.window.docks.add_tab("viewport", "Bad panel", panel,
                                           tab_id="probe:2")
        _pump()

        self.assertTrue(self.window.close_tab(tab_id))
        _pump(4)

        self.assertEqual(panel.dispose_calls, 1)
        errors = self.window.dispose_errors()
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("dispose _RaisingPanel failed", errors[0], errors)
        self.assertIn("release refused", errors[0], errors)
        self.assertTrue(errors[0].isascii(), errors)
        self.assertNotIn(tab_id, self.window.docks.tab_ids(),
                         "a failed release must not leave the panel mounted")
        self.assertIn("dispose_errors", self.window.snapshot())
        self.assertEqual(self.window.snapshot()["dispose_errors"], errors)

    def test_closing_a_tab_without_a_release_step_is_not_an_error(self):
        """Plain widgets are a documented shape, so silence here is the assertion."""
        plain = QWidget()
        tab_id = self.window.docks.add_tab("hierarchy", "Plain", plain,
                                            tab_id="probe:3")
        _pump()
        self.assertTrue(self.window.close_tab(tab_id))
        _pump(6)
        self.assertEqual(self.window.dispose_errors(), [])
        self.assertEqual(self.window.docks.close_errors(), [])


# ---------------------------------------------------------------------------
# empty-session wording (ruling R10)
# ---------------------------------------------------------------------------

class _ArrayPixelRenderer(FakeRenderer):
    """A frame source whose readback is a real uint8 image, which is what a canvas takes.

    :class:`_PixelBuffer` (defined with the export tests further down) is enough there
    because only ``shape``, ``dtype`` and ``tobytes`` are read.  ``BitmapContext.set_bitmap``
    is stricter: it calls ``numpy.asarray`` on what it is handed, so a plain Python object
    arrives as an object-dtype array and is refused, which retires the bitmap route.  These
    cases need the push to actually succeed, so the buffer is the same kind of numpy image
    ``ViewerRenderer`` publishes.  It is deliberately small: rendercanvas stretches the
    bitmap to the surface, so the route stays real without a surface-sized allocation.
    """

    def __init__(self, width: int = 9, height: int = 7) -> None:
        import numpy as np

        FakeRenderer.__init__(self)
        self.width = int(width)
        self.height = int(height)
        self.read_count = 0
        self.buffer = np.zeros((self.height, self.width, 4), dtype="uint8")
        self.buffer[..., 3] = 255

    def read_pixels(self):
        self.read_count += 1
        return self.buffer


class _RefusingRenderer(FakeRenderer):
    """A frame source that never answers, which is a broken source and not an empty session.

    The wording is the controller's real refusal so the tab classifies it the same way it
    does in the running app.  Nothing is presented and no frame counter moves, which is what
    makes this the case that exercises the bound on the CONTRACT.md 10.20 ask.  It is
    deliberately NOT a picture of startup: CONTRACT.md 10.22 rules that an empty session draws
    requirement 4.3's gradient and then stands down, so this double stands for the failure path
    the bound exists to contain.  The ruled empty session is pinned in this file after all: the
    opening case of ``TestFirstFrameAfterClose`` holds the ask-one-frame-then-quiet half at the
    shell, ``TestEmptyViewportResize`` holds the 4.3 endpoints on the pixels, and the tab level
    twin that used to hold both retired with the process suite in round 9.
    """

    def render(self):
        raise RuntimeError("no asset loaded, run 'load <path>' first")


class TestFirstFrameAfterClose(unittest.TestCase):
    """CONTRACT.md 10.20 through the shell: closing a tab re-arms the viewport ask.

    The ruling names two moments -- a target attached and the last tab closed.  Both are proved
    here, the first as the opening case below; what retired with the process suite in round 9 is
    the same claim taken at tab level with no window around it, which is the half that could
    separate a shell bug from a tab bug.  The close moment only exists in the window: the dock
    geometry is redistributed when a panel goes away, so the surviving
    viewport is showing a surface it has never been drawn into.  This is the level where the
    shell's close handler, the cached panel reference and the tab that owns the canvas meet,
    which is why it is asserted on presented state and frame counts rather than on a pixel
    dump.
    """

    def setUp(self):
        self.app = _app()
        self.settings = _fresh_settings()
        self.controller = FakeController(12)
        self.window = MainWindow(controller=self.controller,
                                 settings=self.settings,
                                 restore_layout=False)
        self.window.resize(900, 600)
        self.window.show()
        _pump()

    def tearDown(self):
        self.window.dispose()
        self.settings.clear()
        self.settings.sync()
        _pump()
        _destroy(self.window)

    def _fed_viewport(self):
        """A viewport tab holding a real canvas and a source that can feed it."""
        tab = self.window.viewport_tab()
        self.assertIsNotNone(tab, self.window.tab_ids())
        canvas = tab.ensure_render_canvas()
        self.assertIsNotNone(canvas, tab.canvas_error())
        _pump(2)
        # The bitmap is small on purpose (see _ArrayPixelRenderer): the canvas stretches
        # it, so the route is real without the suite paying for a surface-sized image.
        self.window.set_renderer(_ArrayPixelRenderer())
        return tab

    def _tab_id(self, kind: str) -> str:
        ids = self.window.docks.find_by_kind(kind)
        self.assertTrue(ids, self.window.tab_titles())
        return ids[0]

    def test_a_closed_tab_leaves_the_viewport_asking_and_presenting(self):
        tab = self._fed_viewport()
        self.assertEqual(tab.canvas_route(), "bitmap", tab.canvas_note())
        state = tab.base_frame_state()
        self.assertEqual(state["owed"], 1, state)
        # The mount created the obligation and the shell's later hand-over does not rename
        # it: the controller was already in hand, so nothing gated the ask, and the reason
        # reports the event that owed the frame rather than every event that touched it.
        self.assertEqual(state["reason"], "canvas attached", state)
        self.assertEqual(state["gate"], "", state)
        self.assertGreaterEqual(tab.step(1), 1, tab.snapshot())
        self.assertGreaterEqual(tab.presented_frames(), 1, tab.snapshot())
        self.assertEqual(tab.base_frame_state()["settled"], "presented", tab.snapshot())
        self.assertEqual(tab.base_frame_state()["owed"], 0, tab.base_frame_state())
        # Counts are read as deltas: a live pump can land a tick between the asserts, and
        # the point of the case is that the close produced another presented frame.
        frames_before = tab.frame_count()
        asks_before = tab.frame_requests()
        shown_before = tab.presented_frames()

        # The material panel is the side tab here: the ruling is about the last panel
        # going away, not about which panel it was, and this one costs less to build than
        # the hierarchy graph.
        self.window.add_tab("material", "Materials")
        _pump(2)
        self.assertTrue(self.window.close_tab(self._tab_id("material")))

        # The shell re-armed the ask on the way out, before any pump tick could answer
        # it: a tab that closed has to leave the surviving viewport owing a frame.
        armed = tab.base_frame_state()
        self.assertEqual(armed["reason"], "last tab closed", armed)
        self.assertEqual(armed["owed"], 1, armed)
        self.assertEqual(armed["attempts"], 0, armed)
        self.assertGreater(tab.step(1), frames_before, tab.snapshot())
        self.assertGreater(tab.frame_requests(), asks_before, tab.snapshot())
        self.assertGreaterEqual(tab.presented_frames(), shown_before + 1,
                                tab.snapshot())
        settled = tab.base_frame_state()
        self.assertEqual(settled["settled"], "presented", settled)
        self.assertEqual(settled["owed"], 0, settled)
        # And the idle detector is then allowed to stop, which is the second half of the
        # ruling: the frame lands, the pump goes quiet.
        tab.set_idle_ms(0.0)
        self.assertTrue(tab.wait_idle(1500.0), tab.snapshot())
        self.assertFalse(tab.pump_active(), tab.snapshot())
        # The window and the tab agree about what the shell is reporting, because the
        # snapshot is the same object the acceptance tool reads.
        self.assertEqual(tab.snapshot()["base_frame"], tab.base_frame_state(),
                         tab.snapshot())
        self.assertEqual(tab.snapshot()["presented"], tab.presented_frames(),
                         tab.snapshot())

    def test_a_side_panel_close_arms_an_ask_that_stays_bounded(self):
        """More than one panel survives, so the wording is the plain close.

        The frame source here always refuses, which is the case the cap exists for: a source
        that never answers must not hold the pump open and burn GPU time on nothing.  That is
        a failure path, not the startup story -- CONTRACT.md 10.22 says an empty session
        presents 4.3's gradient and then stands down, and the gate above is the one that holds
        that.  What is pinned here is that when a source does refuse, the close still arms
        exactly one bounded ask instead of an open one.
        """
        tab = self._fed_viewport()
        tab.step(1)
        self.window.add_tab("hierarchy", "Hierarchy")
        self.window.add_tab("material", "Materials")
        _pump(2)
        self.window.set_renderer(_RefusingRenderer())
        # Settle the ask this opened first, so the close is the one being measured.
        tab.step(FIRST_FRAME_ATTEMPTS + 3)
        self.assertEqual(tab.base_frame_state()["settled"], "refused",
                         tab.base_frame_state())

        self.assertTrue(self.window.close_tab(self._tab_id("material")))
        armed = tab.base_frame_state()
        self.assertEqual(armed["reason"], "tab closed", armed)
        self.assertEqual(armed["owed"], 1, armed)

        tab.step(FIRST_FRAME_ATTEMPTS + 3)
        state = tab.base_frame_state()
        self.assertEqual(state["attempts"], FIRST_FRAME_ATTEMPTS, state)
        self.assertEqual(state["owed"], 0, state)
        self.assertEqual(state["settled"], "refused", state)
        self.assertTrue(state["note"], state)

    def test_closing_the_viewport_itself_leaves_nothing_owing_a_frame(self):
        """The one close that must not ask: the tab holding the canvas is gone."""
        tab = self._fed_viewport()
        armed = tab.base_frame_state()["reason"]
        self.assertGreaterEqual(tab.step(1), 1, tab.snapshot())
        self.assertEqual(tab.base_frame_state()["settled"], "presented",
                         tab.base_frame_state())
        self.assertTrue(self.window.close_tab(self._tab_id("viewport")))
        _pump(4)
        _flush_deletes()
        _pump(2)
        self.assertIsNone(self.window.viewport_tab(), self.window.tab_titles())
        # ``base_frame_state`` is the disposal-safe read: it is plain data.  The full
        # snapshot walks the Qt widgets, which are C++ objects this tab no longer owns, so
        # nothing here (and no production path) asks a released tab for one.
        self.assertTrue(tab.is_disposed(), self.window.tab_titles())
        state = tab.base_frame_state()
        # A frame the tab already presented is not rewritten by the close.  "disposed" is
        # reserved for a frame that died with the widget, which the tab settles on the way
        # through ``dispose``, and that branch has no live case after round 9:
        # it was proved on a tab that never got a frame in the retired process suite, and
        # re-pinning it here would mean mounting a second window per case.  Stated rather
        # than dropped because a shell reporting the close over a met obligation would hide
        # that the viewport did show something.
        self.assertEqual(state["owed"], 0, state)
        self.assertEqual(state["settled"], "presented", state)
        self.assertEqual(state["reason"], armed, state)
        self.assertEqual(state["unmet_count"], 0, state)
        self.assertEqual(self.window.docks.close_errors(), [])
        self.assertEqual(self.window.dispose_errors(), [], state)

        rebuilt = self.window.add_tab("viewport", "3D Viewport")
        # Pin the wall-clock pump before the canvas mounts: ``_pump`` only runs
        # ``processEvents``, so on a contended machine the real 16 ms timer can fire a
        # tick inside this window and the rebuilt tab presents before the read below.
        # The case is about the fresh ask before the tab's first frame; the manual
        # ``step`` still drives ticks. (Pre-existing race, counted twice across trees.)
        rebuilt.set_pump_interval_ms(60000.0)
        _pump(2)
        self.assertIsNot(rebuilt, tab)
        rebuilt.ensure_render_canvas()
        _pump(2)
        fresh = rebuilt.base_frame_state()
        # The rebuilt tab owes a frame before it has drawn one, and the ask is the new
        # widget's own: mounting a canvas restarts an outstanding ask because the frame is
        # owed to this surface, not to the one that was replaced.
        self.assertEqual(fresh["owed"], 1, fresh)
        self.assertEqual(fresh["attempts"], 0, fresh)
        self.assertEqual(fresh["presented"], 0, fresh)
        self.assertEqual(fresh["reason"], "canvas attached", fresh)
        self.assertGreaterEqual(rebuilt.step(1), 1, rebuilt.snapshot())
        self.assertEqual(rebuilt.base_frame_state()["settled"], "presented",
                         rebuilt.base_frame_state())


class _GradientFrameRenderer(FakeRenderer):
    """A frame source that answers with requirement 4.3's gradient at its own size.

    ``atreeviewer/render/renderer.py`` is the only thing that is supposed to paint this
    gradient, and ``tests/test_render_channels.py::EmptyViewportFrameTest`` pins the real
    ``ViewerRenderer`` to these two endpoints.  This double paints the same image from the
    same numbers so the ui half of CONTRACT.md 10.20 can be proved at pixel level without
    charging a second GPU device to a suite whose whole UI tier is a few seconds: the point
    under test is whether the viewport asks for a frame and hands the frame it got to the
    canvas after the surface changed size, not whether dev2's shader is correct.

    ``read_pixels`` is the documented readback name (``atreeviewer/render/offscreen.py``
    builds its images with it), and the reply is the uint8 ``(height, width, 4)`` image
    ``BitmapContext.set_bitmap`` takes.
    """

    #: #bdc3c7 and #2c3e50: the endpoints CONTRACT.md 4.3 fixes for an empty viewport.
    TOP = (189, 195, 199)
    BOTTOM = (44, 62, 80)

    def __init__(self, width: int = 120, height: int = 90) -> None:
        FakeRenderer.__init__(self)
        import numpy as np

        self._np = np
        self.width = int(width)
        self.height = int(height)
        self.sizes: List = []

    def resize(self, width: int, height: int) -> None:
        FakeRenderer.resize(self, width, height)
        if int(width) > 0 and int(height) > 0:
            self.width = int(width)
            self.height = int(height)
        self.sizes.append((self.width, self.height))

    def read_pixels(self):
        np = self._np
        height = max(2, int(self.height))
        steps = np.linspace(0.0, 1.0, height)[:, None, None]
        top = np.array(self.TOP, dtype=float)
        bottom = np.array(self.BOTTOM, dtype=float)
        image = np.zeros((height, max(1, int(self.width)), 4), dtype="uint8")
        image[..., :3] = np.rint(top + (bottom - top) * steps).astype("uint8")
        image[..., 3] = 255
        return image


class TestEmptyViewportResize(unittest.TestCase):
    """CONTRACT.md 10.20 through the shell: a size change repaints an empty viewport.

    Qt throws away a widget's surface contents when it is resized, so a viewport with no
    asset (and no timer running, because the idle rule stopped the pump) stays black until
    something presents a frame.  The requirement is the same one that covers startup and the
    last closed tab: the moment the surface changes, the viewport owes exactly one frame and
    has to hand the gradient to the canvas.  These cases mount a real canvas in a real
    window, halt the pump, resize, and then read the pixels the canvas was given.
    """

    def setUp(self):
        self.app = _app()
        self.settings = _fresh_settings()
        self.controller = FakeController(12)
        self.window = MainWindow(controller=self.controller,
                                 settings=self.settings,
                                 restore_layout=False)
        self.window.resize(900, 600)
        self.window.show()
        _pump()
        self.tab = self.window.viewport_tab()
        self.assertIsNotNone(self.tab, self.window.tab_ids())
        canvas = self.tab.ensure_render_canvas()
        self.assertIsNotNone(canvas, self.tab.canvas_error())
        _pump(2)
        self.renderer = _GradientFrameRenderer()
        self.window.set_renderer(self.renderer)
        _pump(2)

    def tearDown(self):
        self.tab.set_renderer(None)
        self.window.dispose()
        self.settings.clear()
        self.settings.sync()
        _pump()
        _destroy(self.window)

    def _halted_pump(self):
        """Drive the tab to the state the bug needs: settled, and no timer left."""
        self.tab.step(2)
        self.assertEqual(self.tab.base_frame_state()["settled"], "presented",
                         self.tab.base_frame_state())
        self.tab.set_idle_ms(0.0)
        self.assertTrue(self.tab.wait_idle(2000.0), self.tab.snapshot())
        self.assertFalse(self.tab.pump_active(), self.tab.snapshot())
        return self.tab.presented_frames(), self.tab.frame_requests()

    def _endpoints(self, array):
        """Top and bottom row colours of a readback image, as plain ints."""
        height = array.shape[0]
        middle = array.shape[1] // 2
        return ([int(v) for v in array[0, middle][:3]],
                [int(v) for v in array[height - 1, middle][:3]])

    def test_an_idle_empty_viewport_repaints_the_gradient_once_after_a_resize(self):
        """The whole ruling in one shell: one ask, one presented frame, then quiet.

        One fixture because a mounted canvas plus a real window is what this costs the UI
        tier, and every step below is the same story: the size changes, the viewport owes a
        frame, it hands the gradient to the canvas at the new size, and the pump goes back to
        sleep.  The window is resized rather than the tab because the tab lives in a dock:
        only the shell's geometry decides the size of the surface, which is the situation the
        defect was reported in.
        """
        presented_before, _asked_before = self._halted_pump()
        shape_before = self.tab.presented_shape()
        first = self._assert_gradient_presented("at mount")

        self.window.resize(760, 520)
        _pump(4)
        armed = self.tab.base_frame_state()
        # The size change is what armed it: not a tick, not a close, not a mount.
        self.assertEqual(armed["reason"], "viewport resized", armed)
        self.assertEqual(armed["owed"], 1, armed)
        self.assertEqual(armed["settled"], "", armed)

        self.tab.step(2)
        _pump(2)
        settled = self.tab.base_frame_state()
        self.assertEqual(settled["settled"], "presented", settled)
        self.assertEqual(settled["owed"], 0, settled)
        self.assertGreater(self.tab.presented_frames(), presented_before, settled)
        self.assertNotEqual(self.tab.presented_shape(), shape_before,
                            "the canvas was handed the frame of the old size")
        self.assertGreaterEqual(self.renderer.resize_count, 1, self.renderer.sizes)
        second = self._assert_gradient_presented("after the shell resize", export=True)
        self.assertNotEqual(first[0], second[0],
                            "both frames were the same surface, so nothing was proved")

        # The other half of the same ruling: only a *measured* size change owes a frame, and
        # a burst of them is still one obligation.  An open ask keeps its reason and its
        # budget (see :meth:`ViewportTab.request_base_frame`), so dragging a window edge --
        # which is tens of Resize events -- cannot hold the pump open or turn one debt into
        # fifty.
        debts = self.tab.base_frame_state()["settled_count"]
        # The no-op burst has to be stated in the unit ``resize`` takes.  ``physical_size()`` is
        # the device box, so on a screen above ratio 1.0 resizing to it is four real resizes and
        # the tab is right to owe a frame each time; the claim under test is that a surface that
        # never changed size is asked to repaint nothing.
        size = (self.tab.width(), self.tab.height())
        for _ in range(4):
            self.tab.resize(*size)
            _pump(1)
        same = self.tab.base_frame_state()
        self.assertEqual(same["owed"], 0, same)
        self.assertEqual(same["settled_count"], debts,
                         "a size that never changed kept re-arming the ask: %r" % (same,))
        for width in (880, 830):
            self.window.resize(width, 560)
            _pump(1)
        burst = self.tab.base_frame_state()
        self.assertEqual(burst["owed"], 1, burst)
        self.assertEqual(burst["reason"], "viewport resized", burst)
        self.tab.step(2)
        _pump(2)
        after = self.tab.base_frame_state()
        self.assertLessEqual(after["settled_count"], debts + 1,
                             "a resize drag armed one debt per event: %r" % (after,))
        self.assertEqual(after["owed"], 0, after)

        # And the pump is allowed to stop again: one frame, not a new steady state.
        self.tab.set_idle_ms(0.0)
        self.assertTrue(self.tab.wait_idle(2000.0), self.tab.snapshot())
        self.assertFalse(self.tab.pump_active(), self.tab.snapshot())
        quiet = self.tab.frame_requests()
        for _ in range(4):
            _pump(1)
            self.tab.step(1)
        self.assertLessEqual(self.tab.frame_requests(), quiet + 1,
                             "a settled viewport keeps asking: %r" % (self.tab.snapshot(),))
        self.assertEqual(self.tab.base_frame_state()["owed"], 0, self.tab.base_frame_state())

    def _assert_gradient_presented(self, label, export=False):
        """Check the frame the canvas holds right now: 4.3 endpoints, opaque, current size.

        ``presented_shape()`` is the image the tab actually pushed (it is recorded from the
        array handed to ``set_bitmap``), so this reads the pixels the widget was given rather
        than a counter.  ``export`` additionally walks the product's own PNG route, which is
        what :mod:`tools.visual_acceptance` screenshots through; it runs once because a PNG
        round trip is the expensive part of this case.
        """
        width, height = self.tab.physical_size()
        self.assertGreater(width, 0, self.tab.snapshot())
        self.assertGreater(height, 0, self.tab.snapshot())
        array = self.renderer.read_pixels()
        with self.subTest(frame=label):
            self.assertEqual((array.shape[1], array.shape[0]), (width, height),
                             "the frame source was never told the size")
            self.assertEqual(self.tab.presented_shape(),
                             [array.shape[0], array.shape[1], 4],
                             "the canvas holds a frame of another size")
            top, bottom = self._endpoints(array)
            self.assertEqual(top, list(self.renderer.TOP),
                             "top row is not the 4.3 endpoint: %r" % (top,))
            self.assertEqual(bottom, list(self.renderer.BOTTOM),
                             "bottom row is not the 4.3 endpoint: %r" % (bottom,))
            self.assertGreater(int(array[..., :3].min()), 0,
                               "an empty viewport produced a black frame")
            self.assertEqual(int(array[..., 3].min()), 255,
                             "the presented frame is not fully opaque")
            if export:
                folder = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                      os.pardir, "cache")
                os.makedirs(folder, exist_ok=True)
                path = os.path.join(folder,
                                    "resize_gradient_%dx%d.png" % (width, height))
                written, refusal = self.tab.capture_png(path)
                self.assertEqual(refusal, "", refusal)
                image = QImage(written)
                self.assertFalse(image.isNull(), written)
                self.assertEqual((image.width(), image.height()), (width, height), written)
                mid = image.width() // 2
                self.assertEqual([image.pixelColor(mid, 0).red(),
                                  image.pixelColor(mid, 0).green(),
                                  image.pixelColor(mid, 0).blue()],
                                 list(self.renderer.TOP), written)
                self.assertEqual([image.pixelColor(mid, image.height() - 1).red(),
                                  image.pixelColor(mid, image.height() - 1).green(),
                                  image.pixelColor(mid, image.height() - 1).blue()],
                                 list(self.renderer.BOTTOM), written)
        return (width, height), self._endpoints(array)

class CommandError(RuntimeError):
    """Named like dev4's refusal class so the reported line reads as it does in production."""


class _RefusingFacade:
    """A frame source that answers the way the real controller does with nothing in hand.

    dev4's refusal is ``CommandError: no asset loaded, run 'load <path>' first``, and while a
    decode is still running it is ``CommandError: no asset loaded, the async load of x.atree
    is still running, run 'wait' first``.  Both say "there is nothing to draw yet"; before
    ruling R10 the viewport turned either one into ``render failed: ...``, which is a claim
    about a broken renderer.  This double keeps the refusal text real and lets the tests say
    which of the three states they are probing:
    refused, still running, or genuinely broken (``reply`` set to an error, or no frame door
    at all with an asset loaded).
    """

    def __init__(self, refusal: str = status_text.NO_ASSET, *,
                 loaded_path: str = "", frame_ms: Optional[float] = None,
                 doors: Sequence[str] = ("render_to_target", "render")) -> None:
        self.refusal = refusal
        self.loaded_path = loaded_path
        self.frame_ms = frame_ms
        self.calls: List[str] = []
        # A door this facade does not offer is set to None rather than deleted: the class
        # stays intact for every other test, and facade_attempt skips a None member.
        for name in ("render_to_target", "render"):
            if name not in doors:
                setattr(self, name, None)

    def node_ids(self) -> list:
        self.calls.append("node_ids")
        return []

    def _answer(self, door: str, width: int, height: int):
        self.calls.append("{0}:{1}x{2}".format(door, int(width), int(height)))
        if self.frame_ms is not None:
            return float(self.frame_ms)
        raise CommandError(self.refusal)

    def render_to_target(self, width: int, height: int) -> float:
        return self._answer("render_to_target", width, height)

    def render(self, width: int, height: int) -> float:
        return self._answer("render", width, height)

    def dispose(self) -> None:
        self.calls.append("dispose")


class _SessionStateFacade:
    """A frame source that answers CONTRACT.md 10.22 the way the merged controller does.

    dev4's ``render``/``render_to_target`` replies now carry ``asset``: ``None`` when the session
    holds no resource, the loaded path once it holds one, and ``""`` for content that exists in
    the session but has no file behind it.  That field is what the viewport reads requirement 1's
    sentence from now that an empty session draws instead of being refused, so all three shapes
    need pinning apart -- and apart from a source that does not answer the field at all, which is
    what :meth:`ViewportTab._asset_state` is the fallback for.

    ``loaded`` is a sentinel rather than a default ``""`` because the facade probe has to be able
    to report "this source has no such door": an attribute that exists and is empty answers
    ``False``, an attribute that is absent answers nothing.
    """

    _NO_ANSWER = object()

    def __init__(self, asset=None, *, ms: float = 4.0, loaded=_NO_ANSWER) -> None:
        self.asset = asset
        self.ms = float(ms)
        self.calls: List[str] = []
        if loaded is not self._NO_ANSWER:
            self.loaded_path = loaded

    def render_to_target(self, width: int, height: int) -> dict:
        self.calls.append("render_to_target:%dx%d" % (int(width), int(height)))
        return {"ms": self.ms,
                "pixels": {"width": int(width), "height": int(height),
                           "covered_pixels": 0, "coverage": 0.0},
                "asset": self.asset}

    def render(self, width: int, height: int) -> dict:
        return self.render_to_target(width, height)


class _LoadingSessionFacade(_SessionStateFacade):
    """A 10.22 frame source that also answers the readiness door of a running load.

    The reply says the session holds nothing and the report says a worker is still decoding -- the
    exact pair a window shows during a background load.  The accessor name is the first one
    :data:`atreeviewer.ui.facade.ASYNC_PENDING_MEMBERS` hunts for, so the tab reads this the same
    way it reads the merged controller, and :meth:`_SessionStateFacade` stays the no-door case.
    """

    def __init__(self, asset=None, *, report=None, **kwargs) -> None:
        super().__init__(asset, **kwargs)
        self.pending_report = dict(report) if report else {}

    def pending_load(self) -> dict:
        """The readiness report, empty when the case wants a load that already ended."""
        return dict(self.pending_report)


class TestEmptySessionWording(unittest.TestCase):
    """Ruling R10: an empty session must read as empty, never as a failed render.

    The wording, the pump state and the ``render_failed`` signal all belong to the
    distinction, so each is pinned here: a not-loaded refusal sets ``idle_note`` and leaves
    ``frame_error`` empty and the signal silent, a real failure keeps the old line and stops
    the pump, and a frame clears both.  CONTRACT.md 10.22 moved where the neutral line comes
    from, so the class now pins both shapes: the refusal (the only source there was) and a
    frame that *succeeded* on a session holding nothing, which has to keep saying "no asset
    loaded" from the reply's ``asset`` field while ``frame_error`` stays empty.  ``status_text``
    owns the strings so no second copy can drift, which the last test in this class asserts.

    "Nothing to show" is two states, so the class pins the pair from the session rather than from a
    refusal's wording: a source reporting a running decode says wait, one reporting no load running
    keeps the file offer, a loaded session is neither, and the re-read door a load start knocks on
    changes the sentence without asking for a frame.
    """

    NOT_LOADED = "no asset loaded, run 'load <path>' first"
    IN_FLIGHT = ("no asset loaded, the async load of a.atree is still running, "
                 "run 'wait' first")
    DRIVER_ERROR = "wgpu error: validation failed on submit"

    def setUp(self):
        self.app = _app()

    def _tab(self, facade) -> ViewportTab:
        tab = ViewportTab(controller=facade)
        self.addCleanup(_destroy, tab)
        tab.resize(320, 240)
        return tab

    def test_facade_attempt_keeps_the_refusal_that_facade_value_drops(self):
        """The reason a frame door refused is the whole point of the new helper.

        ``facade_value`` turns a raising accessor into ``None``, which is correct for reading
        published state and fatal for wording: "no render entry point" and "nothing is loaded
        yet" both arrive as ``None``.  Both helpers must still agree that there is no frame.
        """
        refusing = _RefusingFacade(self.NOT_LOADED)
        self.assertIsNone(facade_value(refusing, ("render_to_target",), 8, 8))
        value, refusal = facade_attempt(refusing, ("render_to_target",), 8, 8)
        self.assertIsNone(value)
        self.assertEqual(refusal, "CommandError: " + self.NOT_LOADED)
        self.assertTrue(refusal.isascii(), refusal)
        self.assertNotIn("\n", refusal)
        drawing = _RefusingFacade(frame_ms=6.5)
        value, refusal = facade_attempt(drawing, ("render_to_target",), 8, 8)
        self.assertEqual(value, 6.5, drawing.calls)
        self.assertEqual(refusal, "")
        self.assertEqual(facade_attempt(None, ("render",)), (None, "no facade"))

    def test_facade_probe_tells_an_empty_answer_from_no_answer(self):
        """Whether a facade says "nothing loaded" has to be readable, not inferred.

        ``facade_value`` drops ``""`` and ``[]`` as "no content, keep looking", which is the
        pass-through rule its callers want but makes an empty session indistinguishable from
        a facade with no such accessor.  :func:`facade_probe` is the unfiltered read the
        idle/failure decision needs, so its four shapes are pinned directly.
        """
        empty = _RefusingFacade()
        self.assertEqual(facade_probe(empty, "loaded_path"), (True, ""))
        self.assertEqual(facade_probe(empty, "node_ids"), (True, []))
        self.assertEqual(facade_probe(empty, "resource_path"), (False, None))
        self.assertEqual(facade_probe(None, "loaded_path"), (False, None))

        class _MethodFacade:
            def loaded_path(self):
                return None

        self.assertEqual(facade_probe(_MethodFacade(), "loaded_path"), (True, None))

        class _RaisingFacade:
            @property
            def loaded_path(self):
                raise RuntimeError("internal")

        self.assertEqual(facade_probe(_RaisingFacade(), "loaded_path"), (False, None))

        class _NeedingArgs:
            def nodes(self, depth):
                return [1]

        self.assertEqual(facade_probe(_NeedingArgs(), "nodes"), (False, None))

    def test_a_refusal_about_a_missing_asset_is_idle_not_failure(self):
        facade = _RefusingFacade(self.NOT_LOADED)
        tab = self._tab(facade)
        signals: list = []
        tab.render_failed.connect(lambda text: signals.append(text))
        tab.step(1)
        self.assertEqual(tab.frame_error(), "", tab.snapshot())
        self.assertEqual(tab.idle_note(), status_text.NO_ASSET_HINT, tab.snapshot())
        self.assertEqual(signals, [], tab.snapshot())
        self.assertEqual(tab.snapshot()["frames"], 0, tab.snapshot())
        self.assertEqual(tab.snapshot()["idle_note"], status_text.NO_ASSET_HINT)
        self.assertEqual(tab.frame_source(), "", "an idle refusal drew no frame")
        self.assertTrue(any(call.startswith("render_to_target:")
                            for call in facade.calls), facade.calls)
        self.assertNotIn("render failed", tab.idle_note())
        # An asset can arrive at any moment, and the first frame after it has to be drawn
        # without anybody re-arming the tab: stopping the pump here is the bug.
        tab.show()
        _pump(2)
        tab.step(1)
        self.assertTrue(tab.isVisible(), tab.snapshot())
        self.assertTrue(tab.pump_active(), tab.snapshot())

    def test_an_in_flight_decode_says_wait_not_load(self):
        """Telling a waiting user to load the file they are waiting for is its own wrong claim."""
        facade = _RefusingFacade(self.IN_FLIGHT)
        tab = self._tab(facade)
        tab.step(1)
        self.assertEqual(tab.idle_note(), status_text.ASSET_LOADING, tab.snapshot())
        self.assertEqual(tab.frame_error(), "", tab.snapshot())
        self.assertNotIn("load a file", tab.idle_note().lower())

    def test_the_structural_check_catches_a_rephrased_refusal(self):
        """A facade that never names the empty session still reads as empty when it has nothing.

        The markers are dev4's wording, not ours; when that wording changes the loaded-path
        probe is what keeps the status line honest, so it is pinned on its own.
        """
        facade = _RefusingFacade("CommandError: the viewport has no content right now",
                                 loaded_path="", doors=())
        tab = self._tab(facade)
        tab.step(1)
        self.assertIs(False, tab._asset_state(), facade.loaded_path)
        self.assertEqual(tab.idle_note(), status_text.NO_ASSET_HINT, tab.snapshot())
        self.assertEqual(tab.frame_error(), "", tab.snapshot())

    def test_a_frame_failure_with_an_asset_loaded_still_reports(self):
        """The other half of ruling R10: neutral wording must not swallow a real breakage."""
        facade = _RefusingFacade(self.DRIVER_ERROR, loaded_path="a.atree")
        tab = self._tab(facade)
        signals: list = []
        tab.render_failed.connect(lambda text: signals.append(text))
        tab.show()
        _pump(2)
        tab.step(1)
        self.assertIn("render failed", tab.frame_error(), tab.snapshot())
        self.assertIn("validation failed", tab.frame_error(), tab.snapshot())
        self.assertEqual(tab.idle_note(), "", tab.snapshot())
        self.assertEqual(len(signals), 1, signals)
        self.assertTrue(signals[0].startswith(status_text.RENDER_FAILED), signals)
        self.assertFalse(tab.pump_active(), "a broken frame source must not be retried")

    def test_a_loaded_session_without_any_frame_door_is_a_failure(self):
        """No refusal text and an asset in hand means the frame path is missing, not idle."""
        facade = _RefusingFacade(self.NOT_LOADED, loaded_path="a.atree", doors=())
        tab = self._tab(facade)
        tab.step(1)
        self.assertEqual(tab.frame_error(),
                         "render failed: RuntimeError: " + status_text.NO_RENDER_PATH,
                         tab.snapshot())
        self.assertEqual(tab.idle_note(), "", tab.snapshot())

    def test_a_frame_clears_the_idle_note(self):
        facade = _RefusingFacade(self.NOT_LOADED)
        tab = self._tab(facade)
        tab.step(1)
        self.assertEqual(tab.idle_note(), status_text.NO_ASSET_HINT, tab.snapshot())
        facade.loaded_path = "a.atree"
        facade.frame_ms = 4.0
        tab.step(1)
        self.assertEqual(tab.idle_note(), "", tab.snapshot())
        self.assertEqual(tab.frame_error(), "", tab.snapshot())
        self.assertEqual(tab.snapshot()["frames"], 1, tab.snapshot())
        self.assertEqual(tab.frame_source(), "render_to_target", tab.snapshot())

    def test_a_drawn_empty_session_keeps_the_hint_and_still_has_no_error(self):
        """CONTRACT.md 10.22 and requirement 1 together, on a frame that succeeded.

        Before the ruling the sentence arrived with a refusal, so a build that draws the
        background silently lost it.  This is the gate that keeps both halves true without
        faking either: one frame counted, ``frame_error`` still empty, no ``render_failed``
        emitted, and the hint standing in the neutral field because the reply said ``asset`` is
        ``None``.
        """
        facade = _SessionStateFacade(asset=None)
        tab = self._tab(facade)
        signals: list = []
        tab.render_failed.connect(lambda text: signals.append(text))
        tab.step(1)
        snap = tab.snapshot()
        self.assertEqual(snap["frames"], 1, snap)
        self.assertEqual(tab.frame_error(), "", snap)
        self.assertEqual(snap["frame"].get("asset"), None, snap)
        self.assertEqual(tab.idle_note(), status_text.NO_ASSET_HINT, snap)
        self.assertEqual(snap["idle_note"], status_text.NO_ASSET_HINT, snap)
        self.assertNotIn(status_text.RENDER_FAILED, tab.idle_note(), snap)
        self.assertNotIn("failed", tab.idle_note(), snap)
        self.assertEqual(signals, [], snap)

    def test_a_drawn_empty_session_with_a_load_running_says_wait(self):
        """The second empty state, told apart from the session rather than from a refusal.

        The desktop build answers a decode in flight by drawing 10.22's background instead of
        refusing, so the wait sentence that :func:`status_text.not_loaded_note` picks out of a
        refusal's wording never arrives, and the frame path writes the file offer.  Both halves of
        the report are present here -- ``asset`` is ``None`` and a worker is running -- so this is
        the pair the tab has to read as a wait, on every platform and whatever the renderer does
        with an empty scene.
        """
        facade = _LoadingSessionFacade(asset=None, report={
            "running": True, "state": "running", "path": "a.atree"})
        tab = self._tab(facade)
        signals: list = []
        tab.render_failed.connect(lambda text: signals.append(text))
        tab.step(1)
        snap = tab.snapshot()
        self.assertEqual(snap["frames"], 1, snap)
        self.assertEqual(tab.frame_error(), "", snap)
        self.assertEqual(tab.idle_note(), status_text.ASSET_LOADING, snap)
        self.assertNotIn("load atree", tab.idle_note(), snap)
        self.assertNotIn("load a file", tab.idle_note().lower(), snap)
        self.assertEqual(signals, [], snap)

    def test_a_running_report_about_loaded_content_is_not_read_as_an_empty_session(self):
        """The wait is asked only after emptiness: a load that landed is not a stall.

        Content and a stale-running report can coexist for the tick between the worker finishing
        and the window collecting it.  Returning :data:`status_text.ASSET_LOADING` there would
        retire the note of a viewport that is showing the asset, so the order of the two questions
        is what this pins.
        """
        facade = _LoadingSessionFacade(asset="C:/data/a.atree", report={
            "running": True, "state": "running", "path": "a.atree"})
        tab = self._tab(facade)
        tab.step(1)
        snap = tab.snapshot()
        self.assertEqual(snap["frames"], 1, snap)
        self.assertTrue(tab._load_in_flight(), snap)
        self.assertEqual(tab.idle_note(), "", snap)

    def test_the_note_follows_the_load_without_another_frame_being_asked(self):
        """:meth:`ViewportTab.refresh_idle_note` re-reads the sentence and draws nothing.

        The pump has no reason to draw during a decode, so whatever was written before the load
        started stands on screen for the whole wait unless the window's load state machine
        re-derives it.  The re-read runs both ways -- a finished wait returns to the file offer --
        and it costs no frame, which is why the facade's call list is the second assertion.
        """
        facade = _LoadingSessionFacade(asset=None)
        tab = self._tab(facade)
        tab.step(1)
        calls = list(facade.calls)
        self.assertEqual(tab.idle_note(), status_text.NO_ASSET_HINT, tab.snapshot())
        facade.pending_report = {"running": True, "state": "running", "path": "a.atree"}
        self.assertEqual(tab.refresh_idle_note(), status_text.ASSET_LOADING)
        self.assertEqual(tab.idle_note(), status_text.ASSET_LOADING, tab.snapshot())
        self.assertEqual(tab.snapshot()["idle_note"], status_text.ASSET_LOADING, tab.snapshot())
        self.assertEqual(facade.calls, calls, "a re-read may not ask for a frame")
        facade.pending_report = {}
        self.assertEqual(tab.refresh_idle_note(), status_text.NO_ASSET_HINT)
        self.assertEqual(tab.idle_note(), status_text.NO_ASSET_HINT, tab.snapshot())

    def test_a_refresh_never_rewrites_an_attempt_line(self):
        """Only the empty-session pair is re-read; a frame failure is that attempt's report.

        A poll landing on a broken frame source must not turn ``render failed`` into a neutral
        sentence, nor an empty note into a wait: the fields written by ``_apply_frame`` stay as
        that call left them, which is the guard the re-read's membership test exists for.
        """
        broken = _RefusingFacade(self.DRIVER_ERROR, loaded_path="a.atree")
        tab = self._tab(broken)
        tab.step(1)
        snap = tab.snapshot()
        self.assertIn(status_text.RENDER_FAILED, tab.frame_error(), snap)
        self.assertEqual(tab.idle_note(), "", snap)
        self.assertEqual(tab.refresh_idle_note(), "", snap)
        self.assertEqual(tab.snapshot()["idle_note"], "", snap)

    def test_the_hint_leaves_when_the_reply_names_an_asset(self):
        """No residue: the sentence is session state, so an asset retires it."""
        tab = self._tab(_SessionStateFacade(asset="C:/data/a.atree"))
        tab.step(1)
        snap = tab.snapshot()
        self.assertEqual(snap["frames"], 1, snap)
        self.assertEqual(tab.idle_note(), "", snap)
        self.assertEqual(snap["idle_note"], "", snap)

    def test_content_without_a_file_is_not_reported_as_an_empty_session(self):
        """``asset`` is ``""`` for generated content, which is not "nothing loaded".

        Folding the two together would tell a user who has something on screen to go and load a
        file, so only ``None`` raises the hint.  The distinction is exactly the one a bare
        ``if not asset`` would erase, which is why it gets its own case.
        """
        tab = self._tab(_SessionStateFacade(asset=""))
        tab.step(1)
        snap = tab.snapshot()
        self.assertEqual(snap["frames"], 1, snap)
        self.assertEqual(tab.idle_note(), "", snap)

    def test_a_source_omitting_the_field_is_asked_of_the_facade_instead(self):
        """The fallback, in both directions: an empty session says so, an unknown one says nothing.

        :class:`_RefusingFacade` above already covers the refusal that used to be the only source
        of the sentence; this pins the other path, a frame that succeeds on a source that answers
        no ``asset`` field.  A facade that reports nothing loaded has to keep the hint, and a
        facade that does not answer the question at all must not put the hint up: telling somebody
        to load a file because the ui could not read a field is its own wrong claim.
        """
        class _BareReply:
            """A frame source that replies with the contract's other shape: milliseconds only."""

            def __init__(self, loaded=_SessionStateFacade._NO_ANSWER) -> None:
                self.calls: List[str] = []
                # The sentinel, not None: an accessor that exists and answers None is the facade
                # saying "nothing loaded", while no accessor at all is the facade not speaking.
                if loaded is not _SessionStateFacade._NO_ANSWER:
                    self.loaded_path = loaded

            def render_to_target(self, width: int, height: int) -> float:
                self.calls.append("render_to_target")
                return 5.0

        empty = self._tab(_BareReply(loaded=None))
        empty.step(1)
        self.assertEqual(empty.snapshot()["frames"], 1, empty.snapshot())
        self.assertIs(False, empty._asset_state(), empty.snapshot())
        self.assertEqual(empty.idle_note(), status_text.NO_ASSET_HINT, empty.snapshot())

        silent = self._tab(_BareReply())
        silent.step(1)
        self.assertEqual(silent.snapshot()["frames"], 1, silent.snapshot())
        self.assertIsNone(silent._asset_state(), silent.snapshot())
        self.assertEqual(silent.idle_note(), "", silent.snapshot())

    def test_fallback_strings_are_one_line_ascii_and_distinct(self):
        strings = status_text.fallback_strings()
        self.assertTrue(strings, strings)
        self.assertEqual(len(set(strings.values())), len(strings), strings)
        for key, line in sorted(strings.items()):
            self.assertTrue(line, key)
            self.assertTrue(line.isascii(), key)
            self.assertNotIn("\n", line, key)
            self.assertEqual(line, " ".join(line.split()), key)
        for prefix in (status_text.RENDER_FAILED, status_text.LOAD_FAILED,
                       status_text.LOAD_REFUSED):
            self.assertTrue(prefix.isascii(), prefix)
        self.assertNotEqual(status_text.RENDER_FAILED, status_text.LOAD_FAILED)
        self.assertNotEqual(status_text.load_failure("x"),
                            status_text.render_failure("x"))
        self.assertNotEqual(status_text.load_refused("x"),
                            status_text.load_failure("x"))
        # A failure line keeps its reason, and the neutral lines never claim a failure.
        self.assertEqual(status_text.render_failure("boom"), "render failed: boom")
        self.assertEqual(status_text.load_failure(""), "")
        self.assertEqual(status_text.not_loaded_note(), status_text.NO_ASSET_HINT)
        for note in (status_text.NO_ASSET_HINT, status_text.ASSET_LOADING):
            self.assertNotIn(status_text.RENDER_FAILED, note)

    def test_session_line_carries_the_note_without_inventing_a_path(self):
        empty = status_text.session_line(name="", nodes=0, tabs=0, layout="tabs",
                                         note=status_text.NO_ASSET_HINT)
        self.assertEqual(
            empty,
            "no asset loaded | nodes 0 | tabs 0 | layout tabs "
            "| use File > Load atree, or drop an .atree file here", empty)
        self.assertNotEqual(empty.count(status_text.NO_ASSET), 2, empty)
        with_note = status_text.session_line(name="a.atree", nodes=7, tabs=2,
                                             layout="grid",
                                             note=status_text.ASSET_LOADING)
        self.assertIn("a.atree", with_note)
        self.assertIn(status_text.ASSET_LOADING, with_note)
        self.assertEqual(with_note.split(" | ")[0], "a.atree")
        self.assertTrue(with_note.isascii(), with_note)
        self.assertEqual(status_text.session_line(name="a.atree"),
                         "a.atree | nodes 0 | tabs 0 | layout tabs")

    def test_a_count_that_was_never_measured_is_not_printed_as_zero(self):
        """Contract 9.5, spelled out in the two lines that carry a count.

        ``nodes`` and a substitution count are both answers to a question the shell asks
        somebody else.  A ``None`` means the other party never answered, and printing it as
        ``0`` claims that it answered "none" -- for the node count that is an asset with an
        empty tree, for the fidelity count it is a frame the renderer swears drew from no
        fallback.
        """
        self.assertEqual(status_text.session_line(name="a.atree", nodes=None),
                         "a.atree | nodes not reported | tabs 0 | layout tabs")
        self.assertEqual(
            status_text.session_line(name="a.atree", nodes=0),
            "a.atree | nodes 0 | tabs 0 | layout tabs",
            "an empty tree and an unanswered question are different lines")
        # No note means no badge: "fidelity notes 0" would be a claim the renderer never
        # made, because the note lists are capped, so an empty list is silence, not proof.
        self.assertEqual(status_text.fidelity_summary(0), "")
        self.assertEqual(status_text.fidelity_summary(None), "")
        self.assertEqual(status_text.fidelity_summary("not a number"), "")
        self.assertEqual(status_text.fidelity_summary(-3), "")
        self.assertEqual(status_text.fidelity_summary(2), "fidelity notes 2 - see log")

    def test_a_saved_image_reports_its_own_size_not_a_rounded_one(self):
        """The size is the whole point of the line, so it may not floor two files into one.

        ``max(1, n // 1024)`` printed a 300 byte stub and a 1500 byte image alike as "1 KB",
        which is the wrong direction for the number a person reads to decide whether the
        export really wrote the frame.
        """
        stub = status_text.image_saved("out.png", 480, 300, 300)
        self.assertIn("300 B", stub, stub)
        self.assertNotIn("1 KB", stub, stub)
        big = status_text.image_saved("out.png", 480, 300, 1500)
        self.assertIn("1.5 KB", big, big)
        self.assertNotEqual(stub, big)
        self.assertTrue(big.isascii(), big)


# ---------------------------------------------------------------------------
# hierarchy outliner (CONTRACT.md 10.32 ruling 4, ruled further by 10.36)
# ---------------------------------------------------------------------------

class _NoDrawDoor:
    """A session that still has a hierarchy but no way to say what is drawn.

    This is the shape every facade had before ruling 10.42 gave the controller the draw set, so
    it is the shape the outline has to degrade on.  ``__getattr__`` refuses only the names
    :func:`atreeviewer.ui.facade.can_control_draw` and :func:`atreeviewer.ui.facade._session_door`
    look a door up under, which makes the helper see an absent attribute and report a refusal
    rather than an exception; everything else, including ``node_info`` and ``set_selection``,
    still answers.
    """

    _BLIND = ("drawn_nodes", "draw_state", "draw_nodes", "undraw_nodes", "toggle_drawn",
              "draw_all", "clear_drawn", "is_drawn", "hidden_nodes", "hide_nodes")

    def __init__(self, inner):
        self.inner = inner

    def __getattr__(self, name):
        if name in _NoDrawDoor._BLIND:
            raise AttributeError(name)
        return getattr(self.inner, name)


class _ZoneClickEvent:
    """Just enough of a press event for the zone router: a point and the modifiers.

    ``QTest.mouseClick`` cannot be used for a zone whose answer is a menu, and it cannot carry
    the point and the modifier together into ``_press_zones``, which is the pure half the hit
    map is pinned on.  Deliberately no ``position()`` so the router's Qt5 fallback path
    (``pos()``) is what gets exercised here as well.
    """

    def __init__(self, point, modifiers=Qt.NoModifier, button=Qt.LeftButton):
        self._point = QPoint(point)
        self._modifiers = modifiers
        self._button = button

    def pos(self):
        return self._point

    def modifiers(self):
        return self._modifiers

    def button(self):
        return self._button


def _menu_texts(menu) -> list:
    """Every readable label in ``menu``, its submenus included, separators skipped.

    A submenu action's own text is what the row's menu shows as the entry that opens it, and
    ``menu.actions()`` alone never looks inside -- which is how an untitled representation submenu
    sat in the middle of the user's right-click menu as a blank line (CONTRACT.md 10.44).
    """
    texts = []
    for action in menu.actions():
        if action.isSeparator():
            continue
        texts.append(str(action.text() or "").strip())
        if action.menu():
            texts.extend(_menu_texts(action.menu()))
    return texts


def _live_tab_bar(window) -> QTabBar:
    """The tab strip Qt is actually showing for the window's tabified dock group.

    ``QMainWindow.restoreState`` builds a replacement group and leaves the strip it replaced alive
    but hidden in the object tree, and ``findChild`` walks children in creation order -- so after a
    restored load the first strip answers with the tab the *previous* session left raised.  Only a
    visible strip is the product's answer.
    """
    bars = [bar for bar in window.findChildren(QTabBar) if bar.isVisible()]
    if len(bars) != 1:
        raise AssertionError("expected one live tab strip, got %d" % len(bars))
    return bars[0]


class TestHierarchyOutline(unittest.TestCase):
    """The tab is a ``QTreeView`` outliner, not a scene of boxes.

    Ruling 10.32/4 retires ``HierarchyGraph`` instead of hiding it behind a switch, so
    everything the graph used to be checked for has to be re-earned here on the new shape:
    one bulk bundle read instead of ~95 ``node_info`` calls, and one row per node that Qt
    virtualizes.

    Ruling 10.36 adds the guard rails this class is partly about: the ceiling on how many rows
    one subtree pick may hold, and the camera flying only on an explicit ask.  Ruling 10.42
    takes the rest of it: the row carries fold triangle, draw toggle, name and subtree count and
    nothing else, the draw set is owned by the controller and starts empty, selecting never
    draws, double click is expansion again, and the toolbar is two rows instead of three.
    """

    def setUp(self):
        self.app = _app()
        self.controller = FakeController(20)
        self.tab = HierarchyOutlineTab(controller=self.controller)
        self.tab.resize(700, 420)
        self.view = self.tab.view
        self.model = self.view.model
        self.tab.show()
        _pump()

    def tearDown(self):
        _pump()
        _destroy(self.tab)

    # -- helpers ---------------------------------------------------------
    def _row(self, node: int) -> int:
        row = self.model.row_of_node(node)
        self.assertGreaterEqual(row, 0, "node %d has no row: %r" % (
            node, self.model.stats()))
        return row

    def _internal(self):
        return [n for n in range(20) if self.controller.node_info(n)["children"]]

    def _zones(self, node: int):
        row = self._row(node)
        return row_zones(self.view.visualRect(self.model.index_for_row(row)),
                         self.model.depth_at(row))

    def _click(self, button, modifiers, point):
        QTest.mouseClick(self.view.viewport(), button, modifiers, point)
        _pump()

    # -- the bundle ------------------------------------------------------
    def test_the_tree_arrives_from_one_bundle_and_says_how(self):
        stats = self.tab.scene_stats()
        self.assertEqual(stats["rows"], 20)
        self.assertEqual(stats["roots"], 1)
        self.assertEqual(stats["max_depth"], 4)
        # The stand-in has no projection, so the degraded sweep is the honest answer and
        # it has to announce itself: a silently slow path is the defect 10.32 is about.
        self.assertEqual(stats["source"], "rows")
        self.assertIn("node_info", stats["note"])
        self.assertEqual(self.model.bundle_source(), "rows")
        bundle = self.model.bundle()
        for key in HIERARCHY_BUNDLE_KEYS:
            self.assertIn(key, bundle)
        self.assertEqual(len(bundle["node"]), 20)
        self.assertEqual(len(bundle["children"]), 20)

    def test_tree_shape_matches_the_session(self):
        self.assertEqual(self.model.roots(), [self._row(0)])
        for node in range(20):
            row = self._row(node)
            info = self.controller.node_info(node)
            self.assertEqual(self.model.node_at(row), node)
            self.assertEqual(self.model.depth_at(row), info["mip_level"], node)
            self.assertEqual([self.model.node_at(c)
                              for c in self.model.children_of(row)],
                             sorted(info["children"]), node)
            parent = info["parent"]
            self.assertEqual(self.model.parent_of(row),
                             -1 if parent is None else self._row(parent), node)
            self.assertEqual(self.model.subtree_size_of(row),
                             len(self.controller.subtree_of(node)), node)
            # Ruling 10.42: a freshly loaded asset draws nothing, so no row starts lit.  This is
            # the assertion that keeps "click a row, the viewport changes" from coming back.
            self.assertFalse(self.model.is_drawn(row), node)
        self.assertEqual(self.model.drawn_rows(), [])
        # Pre-order, so a parent always precedes its children and the walks are one pass.
        for node in self._internal():
            self.assertLess(self._row(node), min(self._row(c) for c in
                                                 self.controller.node_info(node)["children"]))

    def test_row_index_round_trips_through_qt(self):
        for row in range(20):
            index = self.model.index_for_row(row)
            self.assertTrue(index.isValid(), row)
            self.assertEqual(self.model.row_of_index(index), row)
            self.assertEqual(self.model.data(index, ROW_ROLE), row)
            self.assertEqual(self.model.data(index, NODE_ROLE),
                             self.model.node_at(row))
        self.assertFalse(self.model.index_for_row(20).isValid())
        self.assertEqual(self.model.row_of_index(None), -1)
        self.assertEqual(self.model.columnCount(), 1)
        # A child index is asked for by position among siblings, which is what ``_pos`` is.
        root = self._row(0)
        kids = self.model.children_of(root)
        for position, child in enumerate(kids):
            built = self.model.index(position, 0, self.model.index_for_row(root))
            self.assertEqual(self.model.row_of_index(built), child)

    # -- the rows --------------------------------------------------------
    def test_a_row_names_itself_and_carries_one_number(self):
        """Ruling 10.42: the row is a name and the subtree count, and the glyph says the rest.

        The old row printed four texts per node -- name, material tag, representation badge and
        a compacted ``n/t/v`` column whose ``t`` meant this node's own triangles in one place and
        the whole branch's in another.  Two of them were the same two numbers (own and subtree)
        and none of them could be read at a dock width the window could actually hand out.
        """
        leaf = self._row(19)
        self.assertEqual(self.model.name(leaf), "#19 leaf")
        self.assertEqual(self.model.name(self._row(0)), "#0 root")
        self.assertEqual(self.model.name(self._row(1)), "#1 branch")
        index = self.model.index_for_row(leaf)
        self.assertEqual(self.model.data(index, Qt.DisplayRole), "#19 leaf")
        self.assertIn("node 19", self.model.data(index, Qt.ToolTipRole))
        self.assertIn("depth 4", self.model.data(index, Qt.ToolTipRole))
        self.assertEqual(self.model.data(index, DEPTH_ROLE), 4)
        self.assertFalse(self.model.data(index, DRAWN_ROLE))
        self.assertEqual(self.model.data(index, COUNT_ROLE), "n1")
        self.assertEqual(self.model.data(index, NODE_ROLE), 19)
        self.assertEqual(self.model.data(index, ROW_ROLE), leaf)
        # The row's only number is the size of what hangs underneath it.
        self.assertEqual(self.model.count(leaf), "n1")
        self.assertEqual(self.model.count(self._row(1)),
                         "n%d" % len(self.controller.subtree_of(1)))
        # The stand-in reports no material index per node, so the tag says so rather than
        # inventing one; the named-material form is asserted on a synthetic bundle below.
        self.assertEqual(self.model.material_tag(leaf), "no mat")
        self.assertIn("material ", self.model.tooltip(leaf))
        self.assertIn("triangles ", self.model.tooltip(leaf))
        self.assertIn("voxels ", self.model.tooltip(leaf))
        badge = self.model.badge(leaf)
        self.assertTrue(badge.startswith("vox ") or badge.startswith("mesh "), badge)
        # The tooltip writes the same choice out instead of abbreviating it, and it says so
        # when the session reported no material slot rather than printing an index of -1.
        kind, representation_index = badge.split(" ", 1)
        self.assertIn("representation {0}  representation {1}".format(
            "voxel" if kind == "vox" else "mesh", representation_index), self.model.tooltip(leaf))
        self.assertIn("material not reported", self.model.tooltip(leaf))
        self.assertNotIn("-1", self.model.tooltip(leaf).splitlines()[3])
        # No readable text was invented for a node the format cannot name: the name is the
        # node id and its role in the tree, nothing else (docs/FORMAT.md section 2).
        self.assertEqual(self.model.name(leaf).split(), ["#19", "leaf"])

    def test_the_row_glyph_changes_when_the_frame_changes(self):
        """One glyph carries the whole draw state, so it has to follow the session exactly.

        Dimming undrawn rows was the old panel's way of saying "not on the frame", and it made
        a freshly loaded asset read as a tree of disabled rows.  The glyph is the only signal.
        """
        row = self._row(4)
        index = self.model.index_for_row(row)
        self.assertFalse(self.model.data(index, DRAWN_ROLE))
        before = self.view.visualRect(index)
        changed = []
        self.model.dataChanged.connect(lambda *_a: changed.append(True))
        self.view.set_draw([row], True)
        _pump()
        self.assertTrue(self.model.data(index, DRAWN_ROLE))
        self.assertEqual(self.model.drawn_rows(), [row])
        self.assertTrue(changed, "the toggle repainted by a model reset, not a data change")
        self.assertEqual(self.view.visualRect(index), before,
                         "a draw change moved the rows the user was reading")
        # Selection never greys a row, and never unselects one the frame holds either.
        self.assertTrue(bool(self.model.flags(index) & Qt.ItemIsSelectable))
        self.view.set_draw([row], False)
        _pump()
        self.assertFalse(self.model.data(index, DRAWN_ROLE))
        self.assertTrue(bool(self.model.flags(index) & Qt.ItemIsSelectable))

    def test_the_row_paints_one_fold_mark_in_two_orientations(self):
        """CONTRACT.md 10.44 on the surface the user reads: open and closed are the same size.

        The zone grab is the honest place for this claim because the delegate chooses the box, the
        inset and the color, so a change to any of them lands here rather than only in the pure
        pixel case that pins the shape.  A leaf painting nothing is the other half: the gutter is
        empty, not a placeholder mark that reads as a branch with nothing under it.
        """
        ink = theme_module.PALETTE["fg_dim"]
        limit = self.view.viewport().height()
        counts = {}
        for node in self._internal():
            row = self._row(node)
            box = self._zones(node)["branch"]
            if box.height() <= 0 or box.bottom() >= limit:
                continue
            state = "open" if self.view.is_row_open(row) else "closed"
            counts.setdefault(state, []).append(
                (node, _GrabProbe(self.view.viewport(), box).count(ink)))
        self.assertIn("open", counts, sorted(self.view.open_nodes()))
        self.assertIn("closed", counts, sorted(self.view.open_nodes()))
        seen = {value for state in counts.values() for _node, value in state}
        self.assertEqual(len(seen), 1, counts)
        self.assertGreater(seen.pop(), 20, counts)
        leaf = self._zones(19)["branch"]
        self.assertEqual(_GrabProbe(self.view.viewport(), leaf).count(ink), 0,
                         "a leaf carries a fold mark")

    def test_a_selected_row_still_paints_its_fold_mark(self):
        """CONTRACT.md 10.47: the triangle may not be drawn in its row's own background.

        Selecting a row fills it with the accent (10.42), and the delegate used to answer that
        state by painting the fold mark in the accent as well, so the control that folds the
        branch disappeared on exactly the row the user had just picked.  The row's covered series
        is the measurement that sees it: every pixel that differs from the field under it, which
        is 53 of them in ``[9, 9, 9, 7, 7, 5, 3, 3, 1]`` whether the row is picked or not, and one
        pixel when the ink and the field are the same color.
        """
        palette = theme_module.PALETTE
        row = self._row(0)
        box = self._zones(0)["branch"]
        self.assertGreater(box.bottom(), 0, box)
        self.assertLess(box.bottom(), self.view.viewport().height(), box)
        before = _GrabProbe(self.view.viewport(), box)
        # Root row, so no depth guide can be counted as ink, and an unpicked row, so the field
        # below the mark is the row's own background rather than the selection.
        self.assertEqual(before.surface(), palette["bg"], before.summary(palette["fg"]))
        series = before.covered_rows()
        self.assertEqual([value for value in series if value],
                         [9, 9, 9, 7, 7, 5, 3, 3, 1], series)
        self.assertGreaterEqual(before.count(palette["fg_dim"]), 20,
                                before.summary(palette["fg_dim"]))
        self.view.set_selected_rows([row])
        _pump()
        self.assertEqual(self.view.selected_rows(), [row])
        picked = _GrabProbe(self.view.viewport(), box)
        self.assertEqual(picked.surface(), palette["selection"],
                         "selection never repainted the row: %s" % picked.summary(palette["fg"]))
        # Same shape, same size: the background changed and the glyph did not.
        self.assertEqual(picked.covered_rows(), series,
                         "the fold mark vanished with the row's background: %r" % series)
        # And it is ink rather than the field, which is the part that was wrong.
        self.assertGreaterEqual(picked.count(palette["fg_on_accent"]), 20,
                                picked.summary(palette["fg_on_accent"]))

    def test_the_eye_mark_follows_the_frame_and_not_the_selection(self):
        """The one control 10.42 rules, in the two shapes 10.44 draws, on the live row.

        Selection must not change the mark -- a selection is not a frame -- and drawing it must put
        ink where an undrawn row has none: above the seam, and in the 3x3 the pupil fills.  Both
        are counted inside the eye zone alone, so the name and the count cannot stand in for a
        glyph that stopped painting.

        Every one of those counts is a coverage count (ruling 10.46): the mark is a stroked path
        now, so an undrawn eye scores 2 pixels of the exact ink and 42 of coverage, an open lid 1
        exact against 48 covered, and the pupil 5 exact against the 9 it covers.  Asking "is this
        pixel different from the row it was painted on" is the same question the shapes were drawn
        to answer, and it is the only one both states and both row backgrounds can pass.
        """
        ink = theme_module.PALETTE["fg"]
        row = self._row(1)
        box = self._zones(1)["eye"]
        self.assertGreater(box.bottom(), 0, box)
        self.assertLess(box.bottom(), self.view.viewport().height(), box)

        def local(rect):
            return rect.translated(-box.left(), -box.top())

        center = box.center()
        above = local(QRect(box.left(), box.top(), box.width(), center.y() - box.top()))
        pupil = local(QRect(center.x() - 1, center.y() - 1, 3, 3))
        self.assertFalse(self.model.drawn_rows(), "the fixture started with a filled frame")
        undrawn = _GrabProbe(self.view.viewport(), box)
        self.assertEqual(undrawn.count_in(ink, above, coverage=True), 0,
                         "an undrawn eye painted an upper lid: %r" % undrawn.row_widths(ink))
        # The closed mark is one stroked arc, so most of its pixels are the ink mixed with the
        # row's own background: 2 exact, 42 covered (rulings 10.46 and 10.48, the second of which
        # took the weight off the line by taking the second line away).  Coverage is the honest
        # unit for "the row paints a glyph here", and it is still the eye zone alone, so a mark
        # that stopped painting scores 0.
        self.assertGreaterEqual(undrawn.count(ink, coverage=True), 16, undrawn.summary(ink))
        self.view.set_selected_rows([row])
        _pump()
        self.assertEqual(self.view.selected_rows(), [row])
        picked = _GrabProbe(self.view.viewport(), box)
        self.assertEqual(picked.count_in(ink, above, coverage=True), 0,
                         "selection alone opened the eye: %r" % picked.row_widths(ink))
        self.view.set_draw([row], True)
        _pump(2)
        drawn = _GrabProbe(self.view.viewport(), box)
        self.assertGreaterEqual(drawn.count_in(ink, above, coverage=True), 8,
                                "a drawn eye has no upper lid: %r" % drawn.row_widths(ink))
        self.assertEqual(drawn.count_in(ink, pupil, coverage=True), 9,
                         "a drawn eye has no pupil: %r" % drawn.row_widths(ink))
        self.view.set_draw([row], False)
        _pump(2)
        self.assertEqual(
            _GrabProbe(self.view.viewport(), box).count_in(ink, above, coverage=True), 0,
            "undrawing left the lid painted")

    def test_the_projection_shaped_bundle_paints_what_the_row_has(self):
        """The text composer, on a bundle that carries what dev1's projection carries."""
        model = HierarchyOutlineModel()
        self.addCleanup(model.deleteLater)
        bundle = {key: [] for key in HIERARCHY_BUNDLE_KEYS}
        bundle.update({
            "source": "projection", "note": "", "rows": 3,
            "node": [7, 8, 9], "row_of": [-1] * 7 + [0, 1, 2],
            "parent": [-1, 0, 0], "depth": [0, 1, 1],
            "children": [[1, 2], [], []], "leaf": [False, True, True],
            "subtree_size": [3, 1, 1],
            "rep_kind": ["voxel", "mesh", "voxel"], "rep_index": [11, 12, 13],
            "reps_own": [2, 1, 1], "triangles_own": [0, 12800, 0],
            "triangles_subtree": [12800, 12800, 0], "voxels_own": [4200, 0, 9],
            "elements_own": [0, 0, 0],
            "material": [1, 1, 0], "material_count": [1, 2, 1],
            "material_names": ["/Tree_Fake/Materials/Bark_C",
                               "Tree_Yoshino_Cherry_01_Foliage_CA"],
            "bounds_min": [[-1.0, -1.0, -1.0], [-0.5, -0.5, -0.5], [-0.25, 0, 0]],
            "bounds_max": [[1.0, 1.0, 1.0], [0.5, 0.5, 0.5], [0.25, 0.4, 0.6]],
        })
        self.assertEqual(model.set_bundle(bundle, drawn=[9]), 3)
        self.assertEqual(model.stats()["source"], "projection")
        self.assertEqual(model.stats()["note"], "")
        self.assertEqual(model.stats()["drawn"], 1)
        self.assertEqual(model.drawn_rows(), [2])
        self.assertEqual(model.name(0), "#7 root")
        # The row's one number is the subtree count.  The old detail column packed n, t and v
        # with ``t`` meaning this node's mesh in one place and the whole branch in another; that
        # number cannot be read without a legend, so it is the tooltip's now.
        self.assertEqual(model.count(0), "n3")
        self.assertEqual(model.count(2), "n1")
        # The material slot and the representation are still composed, because the tooltip and
        # the search box both read them; 10.32 allows three colors, so a tag was never a chip.
        self.assertEqual(model.material_tag(0), "M1 Foliage_CA")
        self.assertEqual(model.material_tag(1), "M1+1 Foliage_CA")
        self.assertEqual(model.material_tag(2), "M0 Bark_C")
        self.assertEqual(model.badge(0), "vox 11")
        self.assertEqual(model.badge(1), "mesh 12")
        self.assertIn("material Tree_Yoshino_Cherry_01_Foliage_CA", model.tooltip(0))
        self.assertIn("triangles 0 own, 12800 in subtree  voxels 4200 own", model.tooltip(0))
        self.assertIn("material /Tree_Fake/Materials/Bark_C", model.tooltip(2))
        self.assertIn("(0.250, 0.400, 0.600)", model.tooltip(2))
        # Undrawn is the default state, not a penalty: a row the frame does not hold is still
        # readable, still foldable and still selectable, because greying the whole tree on load
        # would leave nothing the user could act on (ruling 10.42).
        for row in (0, 1, 2):
            index = model.index_for_row(row)
            self.assertTrue(bool(model.flags(index) & Qt.ItemIsSelectable), row)
            self.assertTrue(bool(model.flags(index) & Qt.ItemIsEnabled), row)
        self.assertTrue(model.is_drawn(2))
        self.assertFalse(model.is_drawn(0))
        self.assertEqual(model.representation_ref(0), 11)
        # What left the row is still searchable, or the box would have forgotten materials.
        self.assertEqual(model.set_filter("bark"), [2])
        self.assertEqual(model.set_filter("foliage"), [0, 1])
        self.assertEqual(model.set_filter("voxel"), [0, 2])
        # Clearing the box leaves no match list but keeps every row reachable.
        self.assertEqual(model.set_filter(""), [])
        self.assertEqual(model.visible_rows(), [0, 1, 2])

    def test_an_uncounted_row_prints_as_uncounted(self):
        """A column the bundle never carried may not read as a measured zero.

        ``0`` is an answer: this node covers no triangle and no voxel.  An absent column is
        not an answer, it is nobody having been asked, and the two have to stay distinguishable
        in the one place a person reads a node's size -- otherwise a reader who cannot project
        looks at an empty tree.
        """
        model = HierarchyOutlineModel()
        self.addCleanup(model.deleteLater)
        bundle = {key: [] for key in HIERARCHY_BUNDLE_KEYS}
        bundle.update({
            "source": "rows", "note": "", "rows": 2,
            "node": [5, 6], "row_of": [-1] * 5 + [0, 1],
            "parent": [-1, 0], "depth": [0, 1], "children": [[1], []],
            "leaf": [False, True], "subtree_size": [2, 1],
            "rep_kind": ["voxel", "mesh"], "rep_index": [3, 4],
            # Row 0's counts are stated and are genuinely zero; row 1 falls off the end of
            # every column, which is the shape an older reader leaves behind.
            "triangles_own": [0], "triangles_subtree": [7], "voxels_own": [0],
        })
        self.assertEqual(model.set_bundle(bundle, drawn=[]), 2)
        stated = [line for line in model.tooltip(0).splitlines() if "triangles" in line]
        missing = [line for line in model.tooltip(1).splitlines() if "triangles" in line]
        self.assertEqual(stated, ["triangles 0 own, 7 in subtree  voxels 0 own"], stated)
        self.assertEqual(missing,
                         ["triangles not reported own, not reported in subtree"
                          "  voxels not reported own"], missing)
        self.assertNotIn(" 0 ", " ".join(missing), missing)
        # A representation column that never arrived is a question mark, not the asset's
        # "this node has none".
        counted = HierarchyOutlineModel()
        self.addCleanup(counted.deleteLater)
        without = {key: [] for key in HIERARCHY_BUNDLE_KEYS}
        without.update({
            "source": "rows", "note": "", "rows": 2,
            "node": [5, 6], "row_of": [-1] * 5 + [0, 1], "parent": [-1, 0],
            "depth": [0, 1], "children": [[1], []], "leaf": [False, True],
            "subtree_size": [2, 1],
        })
        counted.set_bundle(without, drawn=[])
        self.assertEqual(counted.badge(1), "rep ?", counted.tooltip(1))

    def test_a_search_past_the_unfold_bound_says_what_it_left_folded(self):
        """The cap on unfolded ancestors is a ceiling, not a lost part of the search.

        A hit past the bound is still matched and still reachable with Locate; what changes is
        that its branch stays closed.  Nothing on screen distinguishes that from a search that
        silently dropped rows, so the panel states the bound and the shortfall.
        """
        tab = HierarchyOutlineTab(controller=FakeController(260))
        self.addCleanup(lambda: _destroy(tab))
        tab.resize(700, 420)
        tab.show()
        _pump()
        over = tab.view.set_filter("mat")
        self.assertGreater(over["matches"], over["unfold_limit"], over)
        self.assertEqual(over["unfold_limit"], FILTER_UNFOLD_LIMIT)
        self.assertEqual(over["unfolded"], over["unfold_limit"])
        self.assertEqual(over["folded_matches"],
                         over["matches"] - over["unfold_limit"])
        self.assertIn("stay folded", over["note"], over["note"])
        self.assertIn("%d of %d" % (over["unfold_limit"], over["matches"]), over["note"])
        # Under the bound the subject never comes up: a search that unfolded everything
        # has nothing to apologise for, and a note about a limit nobody reached reads as
        # a defect that was not present.
        under = tab.view.set_filter("0")
        self.assertLess(under["matches"], under.get("unfold_limit", 10 ** 9), under)
        self.assertNotIn("unfold_limit", under, under)
        self.assertNotIn("stay folded", str(under.get("note")), under)

    def test_a_filter_that_hides_rows_moves_the_band_the_session_holds(self):
        """Ruling 10.77: the panel and the session hold one band, filtered or not.

        A bundle row keeps its number when the filter hides it, so the rows a search leaves
        behind look like the rows the user chose.  The comparison that decides the announcement
        has to run on what the model actually accepted, against what the session publishes --
        otherwise ``describe``, the material editor, the viewport highlight and the CLI keep
        answering for nodes the user scrolled away from.
        """
        self.tab.set_selected_nodes([0, 1, 2])
        _pump()
        self.assertEqual(self.controller.selected_nodes(), [0, 1, 2])
        emitted = []
        self.view.selection_changed.connect(lambda nodes: emitted.append(list(nodes)))
        self.controller.selection_calls = 0
        stats = self.view.set_filter("#0")
        _pump()
        self.assertEqual(self.view.selected_nodes(), [0], stats)
        self.assertEqual(self.controller.selected_nodes(), [0],
                         "the session still holds the rows this filter hid")
        self.assertEqual(self.controller.selection_calls, 1)
        self.assertEqual(emitted, [[0]], emitted)

    def test_a_filter_that_hides_the_whole_band_empties_the_session(self):
        """The branch the old guard could never reach: nothing survived, so say nothing is held.

        ``emit = bool(rows) and ...`` made an empty candidate list its own refusal, which is
        exactly the case that needs the announcement.  A search that hides every chosen row
        leaves a panel with no rows and a session holding three.
        """
        self.tab.set_selected_nodes([0, 1, 2])
        _pump()
        emitted = []
        self.view.selection_changed.connect(lambda nodes: emitted.append(list(nodes)))
        self.controller.selection_calls = 0
        self.view.set_filter("zzzznomatch")
        _pump()
        self.assertEqual(self.view.selected_nodes(), [])
        self.assertEqual(self.controller.selected_nodes(), [],
                         "the whole band was hidden and the session was never told")
        self.assertEqual(self.controller.selection_calls, 1)
        self.assertEqual(emitted, [[]], emitted)

    def test_a_filter_that_hides_nothing_says_nothing_new(self):
        """The announcement is a diff, not a tax on typing.

        Publishing the settled band on every keystroke would push an unchanged selection through
        the window and rebuild the readout for no reason, so a search that leaves the band whole
        leaves the session alone too.
        """
        self.tab.set_selected_nodes([0, 1, 2])
        _pump()
        emitted = []
        self.view.selection_changed.connect(lambda nodes: emitted.append(list(nodes)))
        self.controller.selection_calls = 0
        self.view.set_filter("#")
        _pump()
        self.assertEqual(self.view.selected_nodes(), [0, 1, 2])
        self.assertEqual(self.controller.selection_calls, 0)
        self.assertEqual(emitted, [], emitted)

    def test_row_zones_never_land_on_each_other(self):
        """One source for the painted rectangles and for the hit test, and no overlap.

        A name sized to the badge rather than to the first surviving right hand zone ran
        86 px through the material tag (measured in a scratch log outside the tree, since
        deleted).  That is the exact
        defect the user reported as "the layout is a mess", so it is pinned here at every
        depth and at every width the dock can be resized to.
        """
        for depth in (0, 1, 4):
            zones = row_zones(QRect(0, 0, 696, 20), depth)
            laid = sorted(((key, zone) for key, zone in zones.items() if zone.width()),
                          key=lambda item: item[1].left())
            self.assertEqual([key for key, _z in laid],
                             ["branch", "eye", "name", "count"],
                             depth)
            for (first, a), (second, b) in zip(laid, laid[1:]):
                self.assertLess(a.right(), b.left(),
                                "depth %d: %s %s overlaps %s %s" % (depth, first, a, second, b))
            for _key, zone in laid:
                self.assertIn(zone.top(), (0,))
                self.assertEqual(zone.height(), 20)
            # The indent is what makes a tree readable, so it has to move the glyph column.
            self.assertEqual(zones["branch"].left(), 4 + depth * INDENT_W, depth)
            # The two glyphs are the two things a stray click must never reach, so they are
            # separated by a real gap rather than sitting shoulder to shoulder as before.
            self.assertEqual(zones["eye"].left(),
                             zones["branch"].right() + 1 + GLYPH_GAP, depth)
            self.assertGreaterEqual(zones["eye"].width(), BRANCH_W + 2, depth)
        # A narrow dock gives up the count before it gives up the name (see ``row_zones``: the
        # name is the identity, the count is a number the tooltip also carries).
        mid = row_zones(QRect(0, 0, 300, 20), 2)
        self.assertEqual(mid["count"].width(), COUNT_W)
        self.assertGreaterEqual(mid["name"].width(), NAME_MIN_W)
        cramped = row_zones(QRect(0, 0, row_minimum(2) - 10, 20), 2)
        self.assertEqual(cramped["count"].width(), 0, "the count survived where the name died")
        self.assertGreaterEqual(cramped["name"].width(), NAME_MIN_W)
        self.assertEqual(cramped["eye"].width(), EYE_W)
        self.assertEqual(cramped["branch"].width(), BRANCH_W)
        for width in (696, 420, 300, 220, 150):
            zones = row_zones(QRect(0, 0, width, 20), 2)
            kept = sorted(((key, zones[key]) for key in ("branch", "eye", "name", "count")
                           if zones[key].width()), key=lambda item: item[1].left())
            for (first, a), (second, b) in zip(kept, kept[1:]):
                self.assertLess(a.right(), b.left(), (width, [k for k, _z in kept]))
        # And on the widget it paints on, at the rectangle Qt handed the delegate.  Node 3 is
        # the depth 2 row the 700 px dock shows without scrolling, read back from the
        # rectangle the delegate was handed.
        zones = self._zones(3)
        self.assertEqual(self.model.depth_at(self._row(3)), 2)
        self.assertGreaterEqual(zones["name"].width(), NAME_MIN_W, zones)
        self.assertEqual(zones["name"].right(), zones["count"].left() - ZONE_GAP - 1, zones)
        self.assertEqual(zones["count"].width(), COUNT_W, zones)

    def test_the_row_minimum_is_below_the_toolbar_floor(self):
        """The tree's own floor, so the toolbar is not silently the only constraint.

        The old dock took its minimum width from three button rows, which is how a 507 px
        floor ended up wider than the tree it sat above could use.
        """
        self.assertEqual(row_minimum(0), 178)
        self.assertEqual(row_minimum(4), 226)
        # At the floor both glyphs, the name and the count are whole; that is the promise.
        whole = row_zones(QRect(0, 0, row_minimum(4), 20), 4)
        self.assertEqual(whole["count"].width(), COUNT_W)
        self.assertGreaterEqual(whole["name"].width(), NAME_MIN_W)
        # Depth costs indent, and indent has to be inside the floor rather than paid by the name.
        self.assertEqual(row_minimum(8) - row_minimum(4), 4 * INDENT_W)
        self.assertLess(row_minimum(4), 300,
                        "the tree asks for less than any dock the window hands out")

    def test_text_size_moves_the_rows_and_the_glyphs(self):
        """Ctrl+wheel sizes the row text, and the row geometry follows it.

        The delegate is the only source of row height, because the app sheet sets
        ``font-size`` on every widget and ``setFont`` is therefore ignored (10.32 measured
        that).  Ink is counted so the assertion is about glyphs on the surface, and it is a
        coverage count (10.46): which of a glyph's pixels land exactly on ``fg`` is the
        rasterizer's hinting decision, and only the pixels that differ from the row behind it
        follow the font size on every platform.
        """
        row = self._row(1)
        index = self.model.index_for_row(row)
        base = self.view.pixel_size()
        self.assertEqual(self.view.rowHeight(index), row_height(base))
        ink_of = lambda: _GrabProbe(self.view.viewport(),
                                    self.view.visualRect(index)).count(
            str(theme_module.PALETTE["fg"]).lower(), coverage=True)
        before = ink_of()
        self.assertGreater(before, 40, "the row painted no text at all")
        self.assertEqual(self.view.set_pixel_size(FONT_MIN_PX), FONT_MIN_PX)
        _pump(2)
        small = self.view.rowHeight(index)
        self.assertEqual(small, row_height(FONT_MIN_PX))
        self.assertLess(small, row_height(base))
        self.assertEqual(self.view.set_pixel_size(FONT_MAX_PX + 40), FONT_MAX_PX)
        _pump(2)
        large = self.view.rowHeight(index)
        self.assertEqual(large, row_height(FONT_MAX_PX))
        self.assertGreater(large, small)
        self.assertGreater(ink_of(), before, "bigger text painted no more ink")
        # Every row shares the height, which is what lets Qt use its uniform-row path.  Only
        # rows Qt has laid out answer: a collapsed one reports 0 rather than a stale size,
        # because ``visible_rows`` is filter-reachable rows, not rows on the screen.
        laid_out = [r for r in self.model.visible_rows()
                    if self.view.rowHeight(self.model.index_for_row(r))]
        self.assertGreaterEqual(len(laid_out), 3)
        self.assertEqual(len({self.view.rowHeight(self.model.index_for_row(r))
                              for r in laid_out}), 1)

    # -- expansion -------------------------------------------------------
    def test_the_default_view_opens_two_levels(self):
        self.assertEqual(EXPAND_DEPTH, 2)
        openable = [n for n in self._internal()
                    if self.model.depth_at(self._row(n)) < EXPAND_DEPTH]
        self.assertEqual(self.view.open_nodes(), sorted(openable))
        for node in self._internal():
            row = self._row(node)
            self.assertEqual(self.view.is_row_open(row), node in openable, node)
        # A leaf has nothing to open, and toggling a branch is remembered by node id.
        self.assertFalse(self.view.toggle_row(self._row(19)))
        self.assertTrue(self.view.toggle_row(self._row(4)))
        self.assertIn(4, self.view.open_nodes())
        self.assertFalse(self.view.toggle_row(self._row(4)))
        self.assertNotIn(4, self.view.open_nodes())

    def test_expand_close_and_depth_are_bounded_by_the_tree(self):
        internal = self._internal()
        # All three answer "how many branches are open now", which is what the toolbar prints.
        self.assertEqual(self.view.expand_all(), len(internal))
        self.assertEqual(self.view.open_nodes(), sorted(internal))
        # Closing to a depth has to collapse what the user had opened past it, or the button
        # labelled "2 deep" leaves a fully expanded tree on screen (measured pre-fix:
        # 10 branches still open while the status line claimed 3).
        self.assertEqual(self.view.expand_depth(EXPAND_DEPTH), 3)
        self.assertEqual(self.view.open_nodes(), [0, 1, 2])
        self.assertEqual(self.view.collapse_all(), 0)
        self.assertEqual(self.view.open_nodes(), [])
        self.assertEqual(self.view.expand_depth(EXPAND_DEPTH), 3)
        self.assertEqual(self.view.open_nodes(), [0, 1, 2])

    # -- selection -------------------------------------------------------
    def test_selecting_a_row_reaches_the_session_and_not_the_frame(self):
        """Ruling 10.42 splits what 10.36 joined: the selection is a selection.

        ``render_items`` used to answer for the *selected* nodes, which is what made one
        stray click on empty space empty the viewport.  The selection still reaches the
        session -- ``describe``, the material editor and the CLI all read it -- but the frame
        now follows the draw set, and the two only move together when the user says so.
        """
        self.assertEqual(self.controller.render_items(), [])
        self.tab.set_selected_nodes([8, 9, 10, 1])
        _pump()
        self.assertEqual(self.tab.selected_nodes(), [1, 8, 9, 10])
        self.assertEqual(self.controller.selected_nodes(), [1, 8, 9, 10])
        items, note = render_triples(self.controller)
        self.assertEqual(note, "", "the stand-in has a render_items door")
        self.assertEqual(items, [], "selecting a row put geometry on the frame")
        self.assertEqual(self.tab.render_items(), [])
        self.assertEqual(self.controller.drawn_nodes(), [])
        # An empty selection is still an answer to the session.
        self.view.set_selected_rows([])
        _pump()
        self.assertEqual(self.controller.selected_nodes(), [])
        self.assertEqual(self.tab.render_items(), [])

    def test_drawing_a_node_is_the_only_way_geometry_appears(self):
        """The allow-list: what the viewport holds is exactly the nodes the user drew."""
        self.tab.set_selected_nodes([8, 9])
        _pump()
        self.assertEqual(self.tab.render_items(), [])
        self.tab.draw_selection()
        _pump()
        self.assertEqual(self.controller.drawn_nodes(), [8, 9])
        self.assertEqual(sorted(node for node, _c, _k in self.tab.render_items()), [8, 9])
        # The selection moving away does not move the frame.
        self.view.set_selected_rows([])
        _pump()
        self.assertEqual(self.controller.drawn_nodes(), [8, 9])
        self.assertEqual(sorted(node for node, _c, _k in self.tab.render_items()), [8, 9])
        self.tab.set_selected_nodes([8, 9])
        _pump()
        self.tab.undraw_selection()
        _pump()
        self.assertEqual(self.controller.drawn_nodes(), [])
        self.assertEqual(self.tab.render_items(), [])
        self.assertEqual(self.tab.selected_nodes(), [8, 9],
                         "undrawing took the user's place in the tree with it")

    def test_rebuild_keeps_the_selection_and_the_frame_agrees(self):
        self.tab.set_selected_nodes([4, 5])
        _pump()
        before = self.tab.selected_nodes()
        self.assertEqual(before, [4, 5])
        self.tab.draw_selection()
        _pump()
        self.assertEqual(self.controller.drawn_nodes(), [4, 5])
        stats = self.tab.refresh()
        _pump()
        self.assertEqual(stats["rows"], 20)
        self.assertEqual(self.tab.selected_nodes(), before)
        self.assertEqual(self.controller.selected_nodes(), before)
        self.assertEqual(self.controller.drawn_nodes(), [4, 5],
                         "a rebuild forgot what the frame was holding")
        self.assertEqual(sorted(node for node, _c, _k in self.tab.render_items()), [4, 5])

    def test_a_selection_listener_on_the_session_does_not_loop_back(self):
        """The outline pushes; it deliberately does not also listen.

        ``FakeController`` notifies its listeners from inside ``set_selection``, so a view
        that both pushed and listened would re-enter on every click.  Pinning the count
        keeps that a decision rather than an accident.
        """
        calls = []
        self.controller.add_selection_listener(lambda nodes: calls.append(list(nodes)))
        self.tab.set_selected_nodes([6])
        _pump()
        self.assertEqual(calls, [[6]], calls)
        self.assertEqual(self.tab.selected_nodes(), [6])

    # -- the subtree guard rail -----------------------------------------
    def test_subtree_pick_takes_the_finest_band_under_the_ceiling(self):
        self.assertEqual(self.view.max_select(), MAX_SELECT_DEFAULT)
        profile = self.model.subtree_mips(self._row(1))
        # Node 1's subtree, by distance to the leaves: six leaves, three nodes above them, two
        # above those, and itself.  Node 9 has a single child and node 10 sits at mip 0 beside
        # node 19, which is exactly the unevenness a level-by-level walk used to answer with a
        # different set depending on where the click landed.
        self.assertEqual(profile, [(0, 6), (1, 3), (2, 2), (3, 1)])
        result = self.view.select_subtree(self._row(1))
        self.assertEqual(result["mip"], 0)
        self.assertEqual(result["nodes"], [15, 16, 17, 18, 19, 10])
        self.assertEqual(result["total"], len(self.controller.subtree_of(1)))
        self.assertEqual(self.view.selected_nodes(), [15, 16, 17, 18, 19, 10])
        # Ask for a band by number and you get exactly that band.
        self.assertEqual(self.view.select_subtree(self._row(1), 1)["nodes"], [7, 8, 9])
        self.assertEqual(self.view.select_subtree(self._row(1), 2)["nodes"], [3, 4])
        self.assertEqual(self.view.select_subtree(self._row(1), 3)["nodes"], [1])
        self.assertEqual(self.view.select_subtree(999),
                         {"mip": -1, "rows": 0, "total": 0, "nodes": []})

    def test_the_mip_band_is_the_distance_to_the_leaves(self):
        """Ruling 10.43: a row's mip is how far it sits above the leaves, not below the root.

        The stand-in reports its ``mip_level`` as a depth, so the outline reads the tree rather
        than the row.  These are the two definitions side by side: node 0 is the root, at depth
        0 and mip 4, and only one of them is what a band means.
        """
        height = {0: 4, 1: 3, 2: 2, 3: 2, 4: 2, 5: 1, 6: 1, 7: 1, 8: 1, 9: 1}
        for node in range(20):
            row = self._row(node)
            self.assertEqual(self.model.mip_at(row), height.get(node, 0), node)
            kids = self.controller.node_info(node)["children"]
            if kids:
                self.assertEqual(
                    self.model.mip_at(row),
                    1 + max(self.model.mip_at(self._row(c)) for c in kids), node)
            else:
                self.assertEqual(self.model.mip_at(row), 0, node)
        leaves = sorted(self.model.node_at(r) for r in range(self.model.rows)
                        if self.model.mip_at(r) == 0)
        self.assertEqual(leaves, sorted(n for n in range(20)
                                        if not self.controller.node_info(n)["children"]))
        self.assertEqual(self.model.mip_at(self._row(0)), 4)
        self.assertEqual(self.controller.node_info(0)["mip_level"], 0)

    def test_a_mip_column_is_trusted_only_when_it_describes_the_tree(self):
        """The bundle's column wins where it is a height map; the tree wins where it is not.

        A reader whose dtype declares ``mip_level`` without filling it answers 0 for every node.
        Taken at face value that is one band containing the whole asset, so the counts the menu
        shows would be invented and Alt+click would select the world.
        """
        self.assertEqual(self.model.stats()["mip_source"], "tree")
        shape = {
            "source": "projection", "note": "", "rows": 3,
            "node": [7, 8, 9], "row_of": [-1] * 7 + [0, 1, 2],
            "parent": [-1, 0, 0], "depth": [0, 1, 1],
            "children": [[1, 2], [], []], "leaf": [False, True, True],
            "subtree_size": [3, 1, 1], "mip": [1, 0, 0],
        }
        bundle = {key: [] for key in HIERARCHY_BUNDLE_KEYS}
        bundle.update(shape)
        model = HierarchyOutlineModel()
        self.addCleanup(model.deleteLater)
        model.set_bundle(bundle)
        self.assertEqual(model.stats()["mip_source"], "column")
        self.assertEqual(model.subtree_mips(0), [(0, 2), (1, 1)])
        self.assertEqual(model.mip_band(0, 0), [1, 2])
        self.assertEqual(model.best_subtree_mip(0, 1), (1, [0]))

        broken = dict(bundle)
        broken["mip"] = [0, 0, 0]
        other = HierarchyOutlineModel()
        self.addCleanup(other.deleteLater)
        other.set_bundle(broken)
        self.assertEqual(other.stats()["mip_source"], "tree")
        self.assertEqual([other.mip_at(r) for r in range(3)], [1, 0, 0])

    def test_the_ceiling_is_a_choice_the_user_can_see(self):
        self.assertEqual(self.view.set_max_select(2), 2)
        self.assertEqual(self.view.set_max_select(-5), 1)
        self.view.set_max_select(2)
        profile = self.model.subtree_mips(self._row(1))
        self.assertEqual(profile, [(0, 6), (1, 3), (2, 2), (3, 1)],
                         "every band is listed, including the ones that cannot fit")
        result = self.view.select_subtree(self._row(1))
        self.assertEqual(result["mip"], 2)
        self.assertEqual(result["nodes"], [3, 4])
        statuses = []
        self.tab.status_message.connect(statuses.append)
        self.view.set_max_select(MAX_SELECT_DEFAULT)
        self.view.select_subtree(self._row(1))
        self.assertTrue(any("ceiling 256" in line for line in statuses), statuses)
        # The cap is one number with three ways to ask for it, not a copy per control.
        self.tab.set_cap(3)
        _pump()
        self.assertEqual(self.view.max_select(), 3)
        self.assertEqual(self.tab.cap(), 3)
        self.assertEqual(self.tab.scene_stats()["max_select"], 3)
        # The overflow menu is where the choice is visible, and its tick follows the number.
        # The number is what the tick matches on (``action.data()``), the Title Case text is what
        # a person reads, so a wording change here cannot unstick a tick.
        caps = [a for a in self.tab.more_button.menu().actions() if a.isCheckable()]
        self.assertEqual([a.text() for a in caps],
                         ["Cap: %d Rows" % value for value in CAP_PRESETS])
        self.assertEqual([a.data() for a in caps], list(CAP_PRESETS))
        self.assertEqual([a for a in caps if a.isChecked()], [], "3 is not a preset")
        caps[CAP_PRESETS.index(MAX_SELECT_DEFAULT)].trigger()
        _pump()
        self.assertEqual(self.view.max_select(), MAX_SELECT_DEFAULT)
        self.assertEqual([a.text() for a in caps if a.isChecked()],
                         ["Cap: %d Rows" % MAX_SELECT_DEFAULT])
        self.tab.set_cap(MAX_SELECT_DEFAULT)

    def test_the_ceiling_gates_the_selection_only(self):
        """The user's ruling: the cap stays on selection, so a big draw set is not blocked.

        Moving the ceiling to the draw set would make "draw all" refuse on a tree of 2367
        nodes; drawing is bounded by what a person can afford to upload, which is a different
        question from how many rows one click may hold.
        """
        self.view.set_max_select(2)
        # A band is taken whole, so the pick lands under the ceiling rather than exactly on it:
        # of the root's bands, 10 leaves and 5 and 3 rows do not fit two, and its own one-row
        # band does.
        self.assertEqual(self.view.select_all(), 1)
        self.assertEqual(len(self.view.selected_nodes()), 1)
        # One row is what the ceiling allows, and that row can still put a whole branch on the
        # frame: the cap was ruled onto selection, never onto the draw set.
        payload = self.view.set_draw([self._row(1)], True, subtree=True)
        self.assertFalse(payload["refusal"], payload)
        self.assertEqual(sorted(self.controller.drawn_nodes()),
                         sorted(self.controller.subtree_of(1)))
        self.assertEqual(len(self.controller.drawn_nodes()) > 2, True,
                         "the ceiling leaked into the draw path")
        self.tab.set_cap(MAX_SELECT_DEFAULT)
        self.assertFalse(self.view.draw_everything()["refusal"])
        self.view.clear_frame()
        self.assertEqual(self.controller.drawn_nodes(), [])
        self.assertEqual(self.view.max_select(), MAX_SELECT_DEFAULT)

    def test_alt_click_picks_a_subtree_and_double_click_folds(self):
        """Ruling 10.42 gives the double click back to expansion.

        It used to select a subtree, which is the one gesture a user cannot undo by clicking
        again and cannot discover without a manual -- and every other tree in this app folds on
        a double click, so the outliner was the odd one out as well.
        """
        self.view.expand_all()
        _pump(2)
        self._click(Qt.LeftButton, Qt.AltModifier,
                    self._zones(1)["name"].center())
        self.assertEqual(self.view.selected_nodes(), [15, 16, 17, 18, 19, 10])
        self.view.set_selected_rows([])
        self.assertTrue(self.view.is_row_open(self._row(1)))
        # A real double click is press, release, dbl-click: the press is what selects the row,
        # and QTest.mouseDClick on its own skips that half, which is not what a hand does.
        spot = self._zones(1)["name"].center()
        QTest.mouseClick(self.view.viewport(), Qt.LeftButton, Qt.NoModifier, spot)
        _pump()
        self.assertEqual(self.view.selected_nodes(), [1])
        QTest.mouseDClick(self.view.viewport(), Qt.LeftButton, Qt.NoModifier, spot)
        _pump()
        self.assertFalse(self.view.is_row_open(self._row(1)),
                         "double click no longer folds the row it landed on")
        self.assertEqual(self.view.selected_nodes(), [1],
                         "a fold took the user's selection with it")
        self.assertEqual(self.controller.drawn_nodes(), [],
                         "double click drew, which is the gesture the ruling took back")
        QTest.mouseDClick(self.view.viewport(), Qt.LeftButton, Qt.NoModifier, spot)
        _pump()
        self.assertTrue(self.view.is_row_open(self._row(1)),
                        "the gesture is not reversible by doing it again")
        # A leaf paints no triangle, so the gesture stays Qt's own there.
        leaf = self._zones(19)["name"].center()
        QTest.mouseClick(self.view.viewport(), Qt.LeftButton, Qt.NoModifier, leaf)
        _pump()
        QTest.mouseDClick(self.view.viewport(), Qt.LeftButton, Qt.NoModifier, leaf)
        _pump()
        self.assertEqual(self.view.selected_nodes(), [19])
        self.assertEqual(self.controller.drawn_nodes(), [])
        # Plain, Ctrl and Shift stay Qt's own, because that is what muscle memory expects.
        self._click(Qt.LeftButton, Qt.NoModifier, self._zones(0)["name"].center())
        self.assertEqual(self.view.selected_nodes(), [0])
        self._click(Qt.LeftButton, Qt.ControlModifier, self._zones(2)["name"].center())
        self.assertEqual(sorted(self.view.selected_nodes()), [0, 2])

    def test_ctrl_a_takes_the_whole_view_when_it_fits_the_ceiling(self):
        self.assertEqual(self.view.select_all(), 20)
        self.assertEqual(sorted(self.view.selected_nodes()), list(range(20)))
        self.view.set_max_select(4)
        self.assertEqual(self.view.select_all(), 3)
        self.assertEqual(sorted(self.view.selected_nodes()), [2, 3, 4])

    def test_keyboard_shortcuts_are_the_mouse_actions_under_other_keys(self):
        self.view.set_selected_nodes([1])
        QTest.keyClick(self.view, Qt.Key_A, Qt.ControlModifier)
        _pump()
        self.assertEqual(len(self.view.selected_nodes()), 20)
        self.view.set_selected_nodes([1])
        QTest.keyClick(self.view, Qt.Key_Insert, Qt.ControlModifier)
        _pump()
        self.assertEqual(self.view.selected_nodes(), [15, 16, 17, 18, 19, 10])
        asked = []
        self.view.search_requested.connect(lambda: asked.append(True))
        QTest.keyClick(self.view, Qt.Key_F, Qt.ControlModifier)
        _pump()
        self.assertEqual(asked, [True], "Ctrl+F did not ask the shell to focus the field")
        # Alt+Left is Qt's own Left: collapse an open branch first, walk to the parent only
        # once there is nothing left to close.  Rewriting it as "always parent" would make the
        # key disagree with the unmodified one on the same row.
        row = self._row(7)
        self.view.focus_row(row, reason="test")
        QTest.keyClick(self.view, Qt.Key_Right, Qt.AltModifier)
        _pump()
        self.assertTrue(self.view.is_row_open(self._row(7)))
        self.assertEqual(self.model.node_at(self.view.current_row()), 7)
        QTest.keyClick(self.view, Qt.Key_Left, Qt.AltModifier)
        _pump()
        self.assertFalse(self.view.is_row_open(self._row(7)))
        self.assertEqual(self.view.current_row(), self._row(7),
                         "collapsing moved the cursor off the row the user collapsed")
        QTest.keyClick(self.view, Qt.Key_Left, Qt.AltModifier)
        _pump()
        self.assertEqual(self.model.node_at(self.view.current_row()), 3)
        # Node 3 is itself still open from the focus that walked here, so this Left closes it
        # and only the next one walks on up to the root.
        self.assertTrue(self.view.is_row_open(self._row(3)))
        QTest.keyClick(self.view, Qt.Key_Left, Qt.AltModifier)
        _pump()
        self.assertFalse(self.view.is_row_open(self._row(3)))
        QTest.keyClick(self.view, Qt.Key_Left, Qt.AltModifier)
        _pump()
        self.assertEqual(self.model.node_at(self.view.current_row()), 1)
        # Alt+Up is the plain parent step: it does not own the collapse half.
        QTest.keyClick(self.view, Qt.Key_Up, Qt.AltModifier)
        _pump()
        self.assertEqual(self.model.node_at(self.view.current_row()), 0)

    # -- the camera ------------------------------------------------------
    def test_the_camera_is_asked_for_only_when_the_user_asks(self):
        foci = []
        self.tab.focus_requested.connect(foci.append)
        # Selecting, expanding, filtering and hiding must not move the viewport (10.36).
        self.tab.set_selected_nodes([8, 9])
        self.view.expand_all()
        self.view.toggle_row(self._row(4))
        _pump()
        self.assertEqual(foci, [], "a plain click moved the camera")
        payload = self.view.fly_selection("enter")
        self.assertEqual(len(foci), 1, payload)
        self.assertEqual(payload["nodes"], [8, 9])
        self.assertEqual(payload["reason"], "enter")
        low, high = payload["bounds"]
        # The union of the two rows' boxes, taken from the bundle the session gave us.
        self.assertEqual(min(low), min(self.controller._node_bounds(8)[0][0],
                                      self.controller._node_bounds(9)[0][0]))
        self.assertEqual(max(high), max(self.controller._node_bounds(8)[0][1] * 0 +
                                        self.controller._node_bounds(8)[1][0],
                                        self.controller._node_bounds(9)[1][0]))
        self.assertEqual(sorted(self.tab.last_bounds()[0]), sorted(low))
        self.tab.set_selected_nodes([])
        self.assertEqual(self.view.fly_selection()["nodes"], [])
        # An empty selection is not an ask: the camera stays where it is (10.36).
        self.assertEqual(len(foci), 1, foci)

    def test_a_bundle_without_boxes_refuses_instead_of_flying_to_the_origin(self):
        model = HierarchyOutlineModel()
        self.addCleanup(model.deleteLater)
        bundle = dict(self.model.bundle())
        bundle["bounds_min"] = [[], []]
        bundle["bounds_max"] = [[], []]
        model.set_bundle(bundle)
        self.assertIsNone(model.bounds_of([0]))
        bare = HierarchyOutline()
        self.addCleanup(bare.deleteLater)
        bare.setModel(model)
        got = []
        bare.focus_requested.connect(got.append)
        payload = bare.request_focus([0], reason="test")
        self.assertIn("note", payload)
        self.assertIsNone(payload["bounds"])
        self.assertEqual(len(got), 1)

    # -- the draw set ----------------------------------------------------
    def test_drawing_a_subtree_leaves_the_rows_alone(self):
        """The cascade is a draw cascade, not a row filter: nothing disappears or greys out.

        Hiding used to remove a node from the tree the user was reading, which is how a
        mistake cost the user their place as well as their frame.
        """
        self.tab.set_selected_nodes([8, 9])
        _pump()
        self.assertEqual(self.tab.render_items(), [])
        payload = self.view.toggle_draw([self._row(8)], subtree=True)
        _pump()
        self.assertFalse(payload["refusal"], payload)
        self.assertTrue(payload["subtree"])
        self.assertEqual(sorted(self.controller.drawn_nodes()), [8, 17, 18])
        self.assertEqual(self.model.drawn_rows(), sorted(self._row(n) for n in (8, 17, 18)))
        # The selection is untouched: drawing is not a selection command, in either direction.
        self.assertEqual(self.view.selected_rows(), [self._row(8), self._row(9)])
        self.assertEqual(self.tab.selected_nodes(), [8, 9])
        self.assertEqual(self.controller.selected_nodes(), [8, 9])
        self.assertEqual(self.tab.scene_stats()["visible"], 20)
        self.assertEqual(self.tab.scene_stats()["drawn"], 3)
        self.assertEqual(sorted(node for node, _c, _k in self.tab.render_items()), [8, 17, 18])
        # Flipping the same row again takes the branch back off, and nothing else moves.
        again = self.view.toggle_draw([self._row(8)], subtree=True)
        _pump()
        self.assertFalse(again["refusal"], again)
        self.assertEqual(self.controller.drawn_nodes(), [])
        self.assertEqual(self.tab.scene_stats()["drawn"], 0)
        self.assertEqual(self.tab.selected_nodes(), [8, 9])

    def test_the_eye_toggle_is_a_click_target_of_its_own(self):
        row = self._row(4)
        self._click(Qt.LeftButton, Qt.NoModifier, self._zones(4)["eye"].center())
        self.assertEqual(self.controller.drawn_nodes(), [4])
        # The row is still enabled so its glyph and fold keep taking the click, but a
        # click on the same glyph now takes it off again.
        self._click(Qt.LeftButton, Qt.NoModifier, self._zones(4)["eye"].center())
        self.assertEqual(self.controller.drawn_nodes(), [])
        self.assertEqual(self.tab.selected_nodes(), [],
                         "the toggle took the click and moved the selection as well")
        # Alt turns the same glyph into a subtree toggle.
        self._click(Qt.LeftButton, Qt.AltModifier, self._zones(4)["eye"].center())
        self.assertEqual(sorted(self.controller.drawn_nodes()),
                         sorted(self.controller.subtree_of(4)))
        # The triangle is its own target: the same row, a different rectangle, folds instead
        # of drawing.  Node 4 is closed by the default two-level view, so the first hit opens it.
        self.assertNotIn(4, self.view.open_nodes())
        drawn = list(self.controller.drawn_nodes())
        self._click(Qt.LeftButton, Qt.NoModifier, self._zones(4)["branch"].center())
        self.assertIn(4, self.view.open_nodes())
        self.assertEqual(self.controller.drawn_nodes(), drawn,
                         "the fold triangle reached the draw set")
        self._click(Qt.LeftButton, Qt.NoModifier, self._zones(4)["branch"].center())
        self.assertNotIn(4, self.view.open_nodes())
        self.assertEqual(self.controller.drawn_nodes(), drawn)
        # Space is the keyboard form of the same glyph, Shift+Space the subtree form.
        self.view.clear_frame()
        self.view.set_selected_nodes([4])
        QTest.keyClick(self.view, Qt.Key_Space)
        _pump()
        self.assertEqual(self.controller.drawn_nodes(), [4])
        QTest.keyClick(self.view, Qt.Key_Space, Qt.ShiftModifier)
        _pump()
        self.assertEqual(sorted(self.controller.drawn_nodes()),
                         sorted(set(self.controller.subtree_of(4)) - {4}))

    def test_a_glyph_click_holds_its_gesture_so_the_rows_between_stay_put(self):
        """A click on a glyph must not sweep up the rows between it and the previous click.

        ``QAbstractItemView`` rubber bands from ``pressedPosition``, and only the view's own press
        handling writes it.  The fold triangle and the draw toggle answer their press themselves,
        so the anchor stayed on the last row *body* the user had clicked, and the couple of pixels
        a real click travels between press and release was enough to select every visible row
        between the two -- visible, because the band is a screen rectangle, which is why the
        folded branches were left out of it and why the report read as intermittent.
        """
        viewport = self.view.viewport()
        for node, zone in ((1, "branch"), (1, "eye"), (4, "branch"), (4, "eye")):
            for dx, dy in ((0, 0), (2, 1), (-5, 7), (14, 21)):
                with self.subTest(node=node, zone=zone, drift=(dx, dy)):
                    self.view.expand_all()
                    self.tab.set_selected_nodes([0])
                    _pump()
                    self.assertEqual(self.tab.selected_nodes(), [0])
                    row = self._row(node)
                    point = self._zones(node)[zone].center()
                    self.assertEqual(self.view.zone_at(row, point), zone,
                                     "the gesture did not start on the glyph it means to")
                    drawn = set(self.controller.drawn_nodes())
                    was_open = self.view.is_row_open(row)
                    _send_click_with_drift(viewport, point, dx, dy)
                    self.assertEqual(
                        self.view.selected_rows(), [self._row(0)],
                        "the %s of node %d drifted (%d, %d) and moved the selection to %r"
                        % (zone, node, dx, dy, self.view.selected_rows()))
                    if zone == "eye":
                        self.assertEqual(set(self.controller.drawn_nodes()), drawn ^ {node},
                                         "holding the drag swallowed the toggle with it")
                    else:
                        self.assertEqual(self.view.is_row_open(row), not was_open,
                                         "holding the drag swallowed the fold with it")

    def test_alt_click_and_a_body_double_click_hold_their_gestures_too(self):
        """The other two presses this view answers for itself, held for the same reason.

        Alt+click picks one mip band of the branch (ruling 10.36) and a body double click folds
        the row (ruling 10.42).  Neither reaches Qt's press handling, so neither may inherit the
        rubber band anchor of an older gesture either, and the band a pick returns must not depend
        on how far the hand moved while it was decided.
        """
        viewport = self.view.viewport()
        self.view.expand_all()
        expected = self.view.select_subtree(self._row(4))["nodes"]
        self.assertGreater(len(expected), 1, "this stand-in's branch is too small to test")
        for dx, dy in ((0, 0), (3, 5), (-6, 23)):
            with self.subTest(drift=(dx, dy)):
                self.view.expand_all()
                self.tab.set_selected_nodes([0])
                _pump()
                _send_click_with_drift(viewport, self._zones(4)["name"].center(),
                                       dx, dy, Qt.AltModifier)
                self.assertEqual(self.tab.selected_nodes(), expected)
        row = self._row(1)
        self.view.expand_all()
        self.tab.set_selected_nodes([0])
        _pump()
        _send_double_click_with_drift(viewport, self._zones(1)["name"].center(), 4, 3)
        self.assertFalse(self.view.is_row_open(row), "the double click lost its fold")
        self.assertEqual(self.tab.selected_nodes(), [1])

    def test_a_drag_started_on_a_row_body_still_selects_a_range(self):
        """What the hold must not cost: Qt's own rubber band over the row body.

        A press on the body goes straight back to the base class, which anchors the drag where the
        user actually pressed, so dragging across rows still selects the range between the points.
        """
        self.view.expand_all()
        rows = sorted((self._row(1), self._row(4)))
        _send_drag(self.view.viewport(), self._zones(1)["name"].center(),
                   self._zones(4)["name"].center())
        wanted = list(range(rows[0], rows[1] + 1))
        self.assertEqual(self.view.selected_rows(), wanted)
        self.assertEqual(self.tab.selected_nodes(),
                         [self.model.node_at(r) for r in wanted])

    def test_clicking_empty_space_clears_the_selection_and_not_the_frame(self):
        """The P0 defect, pinned: a click that hits no row must undraw nothing.

        Selection used to *be* the draw list, so the ordinary Qt gesture of clicking the
        background emptied the viewport.  The two are separate state now, and only the
        explicit verbs move the frame.
        """
        self.tab.set_selected_nodes([1])
        self.tab.draw_selection()
        _pump()
        self.assertEqual(self.controller.drawn_nodes(), [1])
        blank = QPoint(30, max(0, self.view.viewport().height() - 6))
        self._click(Qt.LeftButton, Qt.NoModifier, blank)
        self.assertEqual(self.controller.drawn_nodes(), [1],
                         "a click off the rows emptied the viewport")
        self.assertEqual(self.tab.selected_nodes(), [])
        # Folding a branch, filtering and refreshing all leave the frame alone too.
        self.view.toggle_row(self._row(1))
        self.tab.search.setText("leaf")
        _pump()
        self.tab.refresh()
        _pump()
        self.assertEqual(self.controller.drawn_nodes(), [1])
        self.tab.search.clear()
        _pump()
        # Only the button that says so empties it.
        self.tab.clear_button.click()
        _pump()
        self.assertEqual(self.controller.drawn_nodes(), [])

    def test_a_session_without_a_draw_door_says_so_instead_of_ignoring_clicks(self):
        blind = _NoDrawDoor(FakeController(20))
        tab = HierarchyOutlineTab(controller=blind)
        self.addCleanup(_destroy, tab)
        tab.resize(700, 420)
        tab.show()
        _pump(2)
        note = tab.view.draw_note()
        lines = []
        tab.status_message.connect(lines.append)
        self.assertTrue(note, "the door is missing and nothing said so")
        self.assertEqual(tab.view.model.rows, 20, "the session still hands over a tree")
        for button in (tab.draw_button, tab.undraw_button, tab.all_button, tab.clear_button):
            self.assertFalse(button.isEnabled(), button.text())
            self.assertIn("no draw-set door", button.toolTip(), button.text())
        payload = tab.view.toggle_draw([tab.view.model.row_of_node(8)])
        self.assertTrue(payload["refusal"], payload)
        self.assertIn("no draw-set door", payload["refusal"])
        self.assertEqual(blind.inner.drawn_nodes(), [])
        self.assertEqual(tab.view.model.drawn_rows(), [])
        self.assertTrue(any("no draw-set door" in line for line in lines), lines)
        # The readout tells the user the frame is not theirs to change, rather than showing a
        # permanent "draw 0" that looks like a broken toggle.
        self.assertIn(note, tab.view.draw_note())

    def test_the_degraded_bundle_note_reaches_the_shell_exactly_once(self):
        """The tab builds its rows before the window can connect, so it re-announces.

        ``refresh`` runs inside ``__init__``; without :meth:`reannounce` the one sentence
        the outliner owes the user for a sweep-read hierarchy would be reported to nobody.
        It must then stay quiet, or a status log fills with the same line on every click.
        """
        lines = []
        self.tab.status_message.connect(lines.append)
        note = self.tab.reannounce()
        self.assertIn("node_info", note)
        self.assertEqual(sum(1 for line in lines if "node_info" in line), 1, lines)
        self.tab.refresh()
        self.tab.set_selected_nodes([1])
        _pump()
        self.tab.view.toggle_draw([self._row(2)])
        _pump()
        self.tab.refresh()
        self.assertEqual(sum(1 for line in lines if "node_info" in line), 1, lines)
        self.assertTrue(any(line.startswith("hierarchy: ") for line in lines), lines)

    # -- representation, the retired picker's job ------------------------
    def test_the_representation_menu_is_a_submenu_not_a_glyph(self):
        """The chooser survives; its 18 px target does not.

        It used to hang off the row's badge, which meant a click that missed the badge by a
        pixel opened a modal loop on top of the tree -- and a modal loop swallows the press
        that would have moved the cursor, so the row you meant to read refused to select.
        """
        row = self._row(0)
        reps = self.controller.representations(0)
        self.assertEqual(len(reps), 3)
        self.assertEqual([int(r["representation_index"]) for r in reps],
                         [rep["representation_index"] for rep in self.view.representations_of(row)])
        menu = self.view.build_representation_menu(row)
        self.assertIsInstance(menu, QMenu)
        # Built and not shown: QMenu.exec opens a modal loop, which is why the builder and
        # the interactive wrapper are two methods.
        self.assertFalse(menu.isVisible())
        checkable = [a for a in menu.actions() if a.isCheckable()]
        # The label a person reads is Title Case; the representation name the controller
        # reported is what the entry is *about*, so the comparison runs through the same rule the
        # menu does rather than one side being spelled two ways (ruling 10.46).
        self.assertEqual([a.text() for a in checkable],
                         [theme_module.option_label(r["label"]) for r in reps])
        self.assertEqual([a.data() for a in checkable],
                         [int(r["representation_index"]) for r in reps])
        # A leaf's exact mesh leads the ladder instead of trailing it, and the voxel levels
        # under it stay fine to coarse.  The session lists the mesh last, so this is the menu's
        # own ordering rule rather than the order the reply arrived in.
        leaf_row = self._row(10)
        leaf_reps = self.view.representations_of(leaf_row)
        self.assertEqual([r["kind"] for r in leaf_reps][-1], "mesh", leaf_reps)
        self.assertEqual(
            [a.text() for a in self.view.build_representation_menu(leaf_row).actions()
             if a.isCheckable()],
            [theme_module.option_label("node 10 mesh")]
            + [theme_module.option_label(r["label"]) for r in leaf_reps
               if r["kind"] != "mesh"],
            "the mesh does not lead the representation menu")
        shown = int(self.controller.default_representation(0)["representation_index"])
        self.assertEqual([a.data() for a in checkable if a.isChecked()], [shown],
                         "the tick must sit on the representation the session shows")
        self.assertEqual(shown, self.model.representation_ref(row))
        self.assertIn("Controller Default", [a.text() for a in menu.actions()])
        # It is reachable from the row: the context menu carries exactly one submenu.
        subs = [a for a in self.view.build_context_menu(row).actions() if a.menu()]
        self.assertEqual(len(subs), 1, [a.text() for a in subs])
        self.assertEqual(subs[0].menu().objectName(), "outlineRepMenu")
        # And the entry that opens it is named (CONTRACT.md 10.44).  A ``QMenu`` built without a
        # title leaves its own menu action blank, so the chooser arrived in the user's menu as a
        # line of nothing at all -- the "one entry is empty" they reported.
        self.assertEqual(subs[0].text(), REPRESENTATION_MENU_TITLE)
        self.assertEqual(self.view.build_representation_menu(row).menuAction().text(),
                         REPRESENTATION_MENU_TITLE)
        self.assertTrue(REPRESENTATION_MENU_TITLE.isascii())
        # The chooser appears once in the row's menu, and nowhere as a glyph or a badge.
        self.assertEqual(
            _menu_texts(self.view.build_context_menu(row)).count(REPRESENTATION_MENU_TITLE), 1)
        # And there is no badge zone left to miss.
        zones = self._zones(0)
        self.assertEqual(sorted(zones), ["branch", "count", "eye", "name"])

    def test_the_controller_default_entry_gives_the_default_back(self):
        """Ruling 10.77: the menu's way back is a live entry, not a line that stops answering.

        ``pick <node> <level>`` stores a choice, and until the bare verb meant the default again
        the "Controller Default" entry hit the same stored answer the row already held -- a
        person could ask for a coarser level and had no way to undo it but a reload.
        """
        row = self._row(0)
        reps = self.controller.representations(0)
        default = int(self.controller.default_representation(0)["representation_index"])
        other = [int(r["representation_index"]) for r in reps if int(r["representation_index"]) != default][0]
        lines = []
        self.view.status_message.connect(lines.append)
        self.controller.set_selection([0])
        self.view.choose_representation(row, other)
        _pump()
        self.assertEqual(self.controller.chosen_representation(0), other)
        self.assertEqual(self.model.representation_ref(row), other)
        menu = self.view.build_representation_menu(row)
        entry = [a for a in menu.actions() if a.text() == "Controller Default"]
        self.assertEqual(len(entry), 1, [a.text() for a in menu.actions()])
        del lines[:]
        entry[0].trigger()
        _pump()
        self.assertEqual(self.controller.chosen_representation(0), default,
                         "the default entry left the row on the level it had picked")
        self.assertEqual(
            [line for line in lines if "representation" in line],
            ["node 0: representation %d" % default],
            "the way back announced the argument it was handed instead of the level it restored")
        self.assertEqual(self.model.representation_ref(row), default,
                         "the row still claims the pick the menu entry just gave back")
        self.assertEqual(
            [a.data() for a in self.view.build_representation_menu(row).actions()
             if a.isCheckable() and a.isChecked()], [default])
        menu.deleteLater()

    def test_choosing_a_representation_never_draws_the_row(self):
        self.tab.set_selected_nodes([0])
        _pump()
        row = self._row(0)
        reps = self.controller.representations(0)
        changed = []
        self.tab.draw_changed.connect(changed.append)
        shown = self.controller.chosen_representation(0)
        others = [int(rep["representation_index"]) for rep in reps if int(rep["representation_index"]) != shown]
        self.assertTrue(others, "the node has only the representation it already shows: %s" % reps)
        target = others[-1]
        self.assertNotEqual(target, self.controller.chosen_representation(0))
        result = self.view.choose_representation(row, target)
        _pump()
        self.assertFalse(result["refusal"], result)
        self.assertEqual(self.controller.chosen_representation(0), target)
        self.assertEqual(len(changed), 1, changed)
        self.assertEqual(changed[0]["action"], "representation")
        self.assertEqual(self.model.representation_ref(row), target)
        self.assertEqual(self.model.badge(row), "vox %d" % target)
        # The row was only selected, never drawn, so the frame is still empty.
        self.assertEqual(self.controller.drawn_nodes(), [])
        self.assertEqual(self.tab.render_items(), [])
        # Draw it and the chosen representation is what arrives.
        self.tab.draw_selection()
        _pump()
        self.assertEqual([item for item in self.tab.render_items() if item[0] == 0][0][1],
                         target)
        # A reference the session does not know is a refusal, not an exception.
        changed.clear()
        refused = self.view.choose_representation(row, "no such representation")
        _pump()
        self.assertTrue(refused["refusal"], refused)
        self.assertEqual(changed, [], "a refused choice announced a new frame")

    def test_the_two_glyphs_own_their_own_clicks(self):
        """The hit map, pinned on the pure half: a menu ``exec`` is modal and never returns."""
        row = self._row(1)
        zones = self._zones(1)
        self.assertEqual(self.view.zone_at(row, zones["eye"].center()), "eye")
        self.assertEqual(self.view.zone_at(row, zones["branch"].center()), "branch")
        self.assertEqual(self.view.zone_at(row, zones["name"].center()), "")
        self.assertEqual(self.view.zone_at(row, zones["count"].center()), "")
        # A leaf paints no triangle, so its empty gutter must not swallow the click.
        leaf_zones = self._zones(19)
        self.assertEqual(self.view.zone_at(self._row(19), leaf_zones["branch"].center()), "")
        # Off the row entirely: no visual rectangle, therefore no zone.
        self.assertEqual(self.view.zone_at(9999, QPoint(10, 10)), "")
        # The eye consumes the press and moves the frame; the fold consumes it and does not.
        self.assertTrue(self.view._press_zones(row, _ZoneClickEvent(zones["eye"].center())))
        self.assertEqual(self.controller.drawn_nodes(), [1])
        opened = 1 in self.view.open_nodes()
        self.assertTrue(self.view._press_zones(row, _ZoneClickEvent(zones["branch"].center())))
        self.assertEqual(self.controller.drawn_nodes(), [1], "the triangle reached the frame")
        self.assertNotEqual(1 in self.view.open_nodes(), opened)
        # The name body falls through to Qt, which is what makes a row selectable at all.
        self.assertFalse(self.view._press_zones(row, _ZoneClickEvent(zones["name"].center())))
        self.assertFalse(self.view._press_zones(row, _ZoneClickEvent(zones["count"].center())))
        # The gap between the two glyphs belongs to neither, so a click that lands there is a
        # selection rather than a misfired toggle: the old row had no gap to fall into.
        gap = QPoint(zones["branch"].right() + 1 + GLYPH_GAP // 2, zones["eye"].center().y())
        self.assertEqual(self.view.zone_at(row, gap), "")
        self.assertFalse(self.view._press_zones(row, _ZoneClickEvent(gap)))
        self.assertEqual(self.controller.drawn_nodes(), [1])

    # -- search ----------------------------------------------------------
    def test_search_filters_by_default_and_locate_keeps_the_tree(self):
        self.tab.search.setText("leaf")
        _pump()
        stats = self.tab.scene_stats()
        self.assertEqual(stats["mode"], MODE_FILTER)
        self.assertEqual(sorted(self.model.node_at(r) for r in self.model.matches()),
                         list(range(10, 20)))
        # Every branch here has a leaf under it, so the whole tree stays: the filter keeps the
        # context of a hit instead of showing only the hit.
        self.assertEqual(stats["visible"], 20)
        self.tab.search.setText("19 leaf")
        _pump()
        stats = self.tab.scene_stats()
        self.assertEqual(stats["matches"], 1)
        self.assertLess(stats["visible"], 20, "a one-hit filter still showed the whole tree")
        self.assertIn(self._row(19), self.model.visible_rows())
        # A branch stays while something under it matches, or the result has no context.
        for ancestor in self.model.ancestors(self._row(19)):
            self.assertIn(ancestor, self.model.visible_rows())
        self.assertIn(self._row(0), self.model.visible_rows())
        self.assertNotIn(self._row(5), self.model.visible_rows())
        self.tab.mode_button.setChecked(True)
        _pump()
        self.assertEqual(self.tab.mode_button.text(),
                         theme_module.title_case(MODE_LOCATE))
        self.assertEqual(self.tab.next_button.text(), "Next")
        self.assertEqual(self.tab.scene_stats()["visible"], 20,
                         "locate mode hid rows, which is filter mode")
        self.assertEqual(self.model.filter_mode(), MODE_LOCATE)
        self.assertEqual(self.tab.scene_stats()["matches"], 1)
        # Searching opens the branches it found, so the hits are readable.
        self.tab.mode_button.setChecked(False)
        _pump()
        self.tab.search.setText("")
        _pump()
        self.assertEqual(self.tab.scene_stats()["filter"], "")
        self.assertEqual(self.tab.scene_stats()["visible"], 20)
        self.view.collapse_all()
        _pump()
        self.tab.search.setText("leaf")
        _pump()
        for node in range(10, 20):
            self.assertIn(self.model.parent_of(self._row(node)), self.view.open_nodes(), node)
        self.assertIn(5, self.view.open_nodes(), "the ancestor of a hit stayed closed")

    def test_typing_walks_the_hits_without_moving_the_camera(self):
        foci = []
        self.tab.focus_requested.connect(foci.append)
        self.tab.search.setText("root")
        _pump()
        self.assertEqual(self.model.matches(), [self._row(0)])
        self.assertEqual(foci, [], "typing moved the viewport")
        first = self.view.locate_next()
        _pump()
        self.assertEqual(first, self._row(0))
        self.assertEqual(len(foci), 1, foci)
        self.assertEqual(foci[0]["reason"], "locate")
        # One match plus Enter is an unambiguous "go there", so it selects and flies.
        self.tab.search.setText("root")
        _pump()
        self.tab.search.returnPressed.emit()
        _pump()
        self.assertEqual(self.tab.selected_nodes(), [0])
        self.assertEqual(len(foci), 2, foci)
        self.assertEqual(foci[1]["reason"], "search")
        self.tab.search.setText("nothing matches this")
        _pump()
        self.assertEqual(self.view.locate_next(), -1)
        self.assertEqual(self.tab.scene_stats()["matches"], 0)

    # -- menus -----------------------------------------------------------
    def test_the_row_menu_lists_the_draw_verbs_and_the_bands(self):
        menu = self.view.build_context_menu(self._row(1))
        self.assertIsInstance(menu, QMenu)
        self.assertFalse(menu.isVisible())
        texts = _menu_texts(menu)
        # The band entries draw (ruling 10.46): the verb is what the click does -- select the band
        # *and* put it on the frame -- and the count in parentheses is what makes it a decision
        # instead of a discovery.
        for wanted in ("Draw This Node", "Draw This Branch",
                       "Clear the Frame", "Fly to This Node",
                       "Draw Subtree (Best Mip)",
                       "Copy Node ID", "Draw Mip 0 (6 Nodes)",
                       "Draw Mip 1 (3 Nodes)", "Draw Mip 2 (2 Nodes)",
                       "Draw Mip 3 (1 Node)"):
            self.assertIn(wanted, texts, texts)
        # One verb per state, one focus verb per target: "flip this node" restated the line
        # above it and "locate this row" was a third spelling of "fly to this node".
        for gone in ("Flip This Node", "Locate This Row"):
            self.assertNotIn(gone, texts, texts)
        self.assertTrue(all(text.isascii() for text in texts), texts)
        # Every entry the user sees says something, submenus included: the representation chooser
        # was the blank line in the middle of this menu, and filtering on ``a.text()`` is what let
        # the suite keep passing while it was there (CONTRACT.md 10.44).
        self.assertNotIn("", texts, texts)
        self.assertIn(REPRESENTATION_MENU_TITLE, texts, texts)
        # Nothing that hides, greys or "shows" is offered: those words described the retired
        # deny-list, and a menu item whose verb does not match the row's real action lies.
        self.assertEqual([t for t in texts if "hide" in t or "show" in t], [], texts)
        # The ceiling decides which bands appear rather than which bands are greyed out: a band
        # that cannot fit takes no line of the menu at all, because its wording would only say
        # what the cap menu already says.
        self.view.set_max_select(2)
        narrow = self.view.build_context_menu(self._row(1))
        over = [a for a in narrow.actions() if (a.text() or "").startswith("Draw Mip")]
        self.assertEqual([a.text() for a in over],
                         ["Draw Mip 2 (2 Nodes)", "Draw Mip 3 (1 Node)"], over)
        self.assertEqual([a for a in over if not a.isEnabled()], [], over)
        # The word the suffix used to carry is gone from the row menu, submenu included.
        self.assertEqual([t for t in _menu_texts(narrow) if "ceiling" in t.lower()], [],
                         _menu_texts(narrow))
        # The band number rides on the action, so the routing does not read the wording.
        self.assertEqual([a.data() for a in over], [2, 3], over)
        self.view.set_max_select(MAX_SELECT_DEFAULT)

    def test_a_drawn_row_menu_offers_the_way_back(self):
        row = self._row(4)
        self.view.set_draw([row], True, subtree=True)
        _pump()
        texts = [a.text() for a in self.view.build_context_menu(row).actions() if a.text()]
        self.assertIn("Undraw This Node", texts, texts)
        self.assertIn("Undraw This Branch", texts, texts)
        self.assertNotIn("Draw This Node", texts, texts)
        # The same menu on a neighbour still offers the draw verb: the state is read per row,
        # not guessed from whatever the last click did.
        near = [a.text() for a in self.view.build_context_menu(self._row(3)).actions()
                if a.text()]
        self.assertIn("Draw This Node", near, near)
        self.view.clear_frame()

    # -- the doors the shell uses ---------------------------------------
    def test_the_tab_exposes_the_names_the_shell_calls(self):
        """Ruling 10.42 renames the *state*, not the doors: the shell's verbs stay one set.

        ``selected_nodes`` / ``set_selected_nodes`` / ``scene_stats`` / ``rebuild`` /
        ``render_items`` / ``dispose`` are the names ``MainWindow`` and the acceptance tool
        already call, so the outliner answers all of them, and every command the toolbar,
        the menu and the keyboard offer lands on the same method.
        """
        for name in ("selected_nodes", "set_selected_nodes", "scene_stats", "refresh",
                     "rebuild", "render_items", "last_bounds", "reannounce", "dispose",
                     "set_controller", "selection_changed", "focus_requested",
                     "draw_changed", "node_activated", "status_message",
                     "draw_selection", "undraw_selection", "draw_everything", "clear_frame",
                     "locate_selection", "open_every_branch", "close_every_branch",
                     "expand_default", "focus_tree", "focus_search", "set_cap", "cap"):
            self.assertTrue(hasattr(self.tab, name), name)
        # The deny-list names are gone rather than aliased, so nothing can ask for the old
        # semantics and get the new ones by accident.
        for gone in ("visibility_changed", "draw_list_changed", "hide_button", "show_button",
                     "show_all_button", "hide_sub_button", "ceiling", "expand_button",
                     "collapse_button", "depth_button", "locate_button"):
            self.assertFalse(hasattr(self.tab, gone), gone)
        self.tab.rebuild()
        _pump()
        self.assertEqual(self.tab.scene_stats()["rows"], 20)
        stats = self.tab.scene_stats()
        for key in ("rows", "roots", "visible", "drawn", "shown", "selected",
                    "selected_count", "max_depth", "source", "note", "max_select",
                    "font_px", "open_nodes", "filter", "mode", "matches", "draw_note"):
            self.assertIn(key, stats)
        self.tab.set_selected_nodes([3])
        self.tab.dispose()
        _pump()
        self.assertEqual(self.tab.scene_stats()["rows"], 0)
        self.assertEqual(self.model.row_of_node(3), -1)

    def test_the_toolbar_holds_every_command_the_ruling_asks_for(self):
        """Two rows, not three: the search row and the frame row, plus the readout.

        The retired row of hide/show buttons existed because hiding was the only way to change
        the frame, and four verbs plus a readout on one line is what set the dock's 507 px
        floor -- wider than the tree it was above could use.
        """
        named = {"hierarchyToolbar": QWidget, "hierarchySearch": QLineEdit,
                 "hierarchyMode": QPushButton, "hierarchyNext": QPushButton,
                 "hierarchyCounts": QLabel, "hierarchyMore": QToolButton,
                 "hierarchyOutline": QTreeView}
        for name, kind in named.items():
            widget = self.tab.findChild(kind, name)
            self.assertIsInstance(widget, kind, name)
        self.assertIsNone(self.tab.findChild(QSpinBox, "hierarchyCeiling"),
                          "the cap is a menu choice, not a fourth number on the line")
        for button, shown in ((self.tab.draw_button, "Draw"),
                              (self.tab.undraw_button, "Undraw"),
                              (self.tab.all_button, "All"),
                              (self.tab.clear_button, "Clear"),
                              (self.tab.more_button, "...")):
            self.assertEqual(button.text(), shown)
            self.assertTrue(button.toolTip(), shown)
            self.assertTrue(button.toolTip().isascii())
        texts = [a.text() for a in self.tab.more_button.menu().actions() if a.text()]
        # The default fold depth is what a fresh asset already shows, so it is not a command a
        # person can pick; the two extremes are.  ``expand_default`` stays for the shell.
        self.assertEqual(texts,
                         ["Open Every Branch", "Close Every Branch",
                          "Locate the Selection"]
                         + ["Cap: %d Rows" % value for value in CAP_PRESETS])
        self.assertTrue(all(text.isascii() for text in texts), texts)
        self.assertEqual(self.tab.counts.sizePolicy().horizontalPolicy(),
                         QSizePolicy.Ignored,
                         "the readout is the one thing a narrow dock may squeeze")
        self.assertIn("20 rows", self.tab.counts.text())
        self.assertIn("draw 0", self.tab.counts.text(), self.tab.counts.text())
        # The line is about the frame and the cursor, and only the frame answers for the frame.
        self.tab.set_selected_nodes([1])
        _pump()
        self.assertIn("sel 1", self.tab.counts.text(), self.tab.counts.text())
        self.assertIn("draw 0", self.tab.counts.text(), self.tab.counts.text())
        self.assertIn("rows 20", self.tab.counts.toolTip())
        self.tab.draw_selection()
        _pump()
        self.assertIn("draw 1", self.tab.counts.text(), self.tab.counts.text())
        self.tab.set_selected_nodes([1, 2])
        _pump()
        self.assertIn("draw 1", self.tab.counts.text(), self.tab.counts.text())
        self.tab.clear_frame()

    def test_the_buttons_do_what_their_labels_claim(self):
        internal = self._internal()
        lines = []
        self.tab.status_message.connect(lines.append)
        self.tab.close_every_branch()
        _pump()
        self.assertEqual(self.view.open_nodes(), [])
        self.assertTrue(any("0 branches open" in line for line in lines), lines)
        self.tab.open_every_branch()
        _pump()
        self.assertEqual(self.view.open_nodes(), sorted(internal))
        self.tab.expand_default()
        _pump()
        self.assertEqual(self.view.open_nodes(), [0, 1, 2])
        self.tab.locate_selection()
        _pump()
        self.assertTrue(any("nothing is selected" in line for line in lines), lines)
        foci = []
        self.tab.focus_requested.connect(foci.append)
        self.tab.set_selected_nodes([2])
        _pump()
        self.tab.locate_selection()
        _pump()
        self.assertEqual(len(foci), 1, foci)
        self.assertEqual(foci[0]["reason"], "locate")
        # The frame verbs, and each one costs exactly what its word says.
        self.assertEqual(self.controller.drawn_nodes(), [])
        self.tab.draw_button.click()
        _pump()
        self.assertEqual(self.controller.drawn_nodes(), [2])
        self.tab.set_selected_nodes([5])
        _pump()
        self.tab.draw_button.click()
        _pump()
        self.assertEqual(self.controller.drawn_nodes(), [2, 5])
        self.tab.undraw_button.click()
        _pump()
        self.assertEqual(self.controller.drawn_nodes(), [2])
        self.tab.set_selected_nodes([2])
        _pump()
        self.tab.undraw_button.click()
        _pump()
        self.assertEqual(self.controller.drawn_nodes(), [])
        # "all" is the whole asset at the level each node carries, which on this stand-in means
        # every row: 20 nodes, not the 1 root the format-4 answer used to be.
        self.tab.all_button.click()
        _pump()
        self.assertEqual(self.controller.drawn_nodes(),
                         sorted(self.controller.nodes), "every row of the stand-in")
        self.tab.clear_button.click()
        _pump()
        self.assertEqual(self.controller.drawn_nodes(), [])
        self.assertEqual(self.tab.scene_stats()["drawn"], 0)
        self.assertIn("clear:", lines[-1], lines[-1])
        self.assertIn("on the frame", lines[-1], lines[-1])

    def test_the_frame_verbs_have_one_implementation(self):
        """Button, menu item, keyboard shortcut and method all reach the same answer.

        Four ways to "draw" that each kept their own state is how the old panel came to
        disagree with the viewport, so the count of calls is pinned rather than the effect.
        """
        calls = []
        self.tab.draw_changed.connect(calls.append)
        self.tab.set_selected_nodes([1])
        _pump()
        before = len(calls)
        self.tab.draw_button.click()
        _pump()
        after_click = len(calls)
        self.assertEqual(after_click - before, 1, calls)
        self.tab.clear_frame()
        _pump()
        self.assertEqual(len(calls) - after_click, 1, calls)
        # The subtree form is the same door with the subtree flag, not a second verb.
        payload = self.tab.draw_selection(subtree=True)
        _pump()
        self.assertTrue(payload["subtree"], payload)
        self.assertEqual(sorted(self.controller.drawn_nodes()),
                         sorted(self.controller.subtree_of(1)))
        self.tab.clear_frame()

    def test_one_band_selected_and_drawn_stays_one_band(self):
        """The gesture the subtree pick exists for: pick mip N, press draw, get mip N.

        Two ways this used to be able to go wrong and both are pinned here rather than left
        to reading: the frame can take the descendants with the band (a cascade the draw set is
        ruled not to have), and ``clicked`` carries the button's checked state into the first
        parameter of ``draw_selection``, which is ``subtree``.  The second is why the buttons
        are pressed as checkable widgets too -- a checkable draw button whose press lands
        ``True`` in ``subtree`` would draw the whole branch from one click.
        """
        lines = []
        self.view.status_message.connect(lines.append)
        band = [3, 4, 2]           # the root's mip 2, in row order; the frame reports it sorted
        picked = self.view.select_subtree(self._row(0), 2)
        _pump()
        self.assertEqual(picked["mip"], 2, picked)
        self.assertEqual(picked["nodes"], band, picked)
        self.assertIn("mip 2", lines[-1], lines[-1])

        self.tab.draw_button.click()
        _pump()
        self.assertEqual(self.controller.drawn_nodes(), sorted(band), lines[-1])
        self.assertIn(", 3 on the frame", lines[-1], lines[-1])
        # Nothing below the band moved, and nothing above it did either.
        for node in range(5, 20):
            self.assertFalse(self.controller.is_drawn(node), node)
        for node in (0, 1):
            self.assertFalse(self.controller.is_drawn(node), node)
        for node in band:
            self.assertTrue(self.model.is_drawn(self._row(node)), node)
        self.assertFalse(self.model.is_drawn(self._row(7)))

        # The trap, sprung on purpose: a checked press must still not mean "subtree".
        self.tab.clear_frame()
        _pump()
        self.tab.draw_button.setCheckable(True)
        try:
            self.tab.draw_button.click()
            _pump()
            self.assertTrue(self.tab.draw_button.isChecked())
            self.assertEqual(self.controller.drawn_nodes(), sorted(band),
                             "the button's checked state reached the subtree flag")
            self.tab.draw_button.click()
            _pump()
            self.assertFalse(self.tab.draw_button.isChecked())
            self.assertEqual(self.controller.drawn_nodes(), sorted(band))
        finally:
            self.tab.draw_button.setCheckable(False)

        self.tab.undraw_button.click()
        _pump()
        self.assertEqual(self.controller.drawn_nodes(), [])

    def test_the_rows_are_painted_and_the_selection_reads_back(self):
        """Pixel evidence rather than a flag flip: 10.32 asks for the glyph on the surface.

        The count is a coverage count (ruling 10.46), not an exact-color one: a row of text is
        mostly the ink mixed with the row, and how much of it lands exactly on ``fg`` is the
        rasterizer's hinting choice.  Measured on one row of the outliner, the exact-color count is
        28 on a Windows desktop and 198 under the offscreen plugin -- the same glyphs on the same
        logical grid, counted at different hinting -- while the coverage count the phrase "painted no
        text at all" asks for is 392 there and 375 here, well clear of the floor on both.
        """
        probe = _GrabProbe(self.view.viewport(), self.view.visualRect(
            self.model.index_for_row(self._row(0))))
        self.assertGreater(probe.count(str(theme_module.PALETTE["fg"]).lower(), coverage=True), 40,
                           probe.summary(str(theme_module.PALETTE["fg"]).lower()))
        self.tab.set_selected_nodes([0])
        _pump()
        selected = _GrabProbe(self.view.viewport(), self.view.visualRect(
            self.model.index_for_row(self._row(0))))
        self.assertGreater(
            selected.count(str(theme_module.PALETTE["selection"]).lower()), 40,
            selected.summary(str(theme_module.PALETTE["selection"]).lower()))

    def test_the_tab_fits_a_dock_the_window_can_actually_hand_out(self):
        """The tab has a floor, it is not a second unbounded one, and the tree is not what sets it.

        507 px is what the offscreen plugin measured for this toolbar, and the retired
        graph asked for 200 px from a hard
        ``setMinimumWidth`` with no toolbar at all; the extra was what the ruling's full toolbar
        costs.  That extra is a sum of text widths, so it is not one number on every platform: the
        same controls answer 425 px under the offscreen plugin and 274 px on a Windows desktop whose
        style draws the same words in narrower glyphs.  A floor pinned to one platform's font
        metrics is a claim about a font, and the sum of the buttons' own hints is not the floor
        either -- the bar is a ``QToolBar``, which folds what does not fit into an extension arrow
        (measured: 425 px of tab against 973 px of button hints offscreen, 274 against 580 on the
        desktop).  What is pinned here is therefore what the two platforms agree on: the tab keeps a
        floor above the hard number the retired graph used, it stays far under what a dock can be
        handed, and the tree underneath it is not what sets it.  The window-level floor is
        :data:`atreeviewer.ui.dock_manager.MIN_COLUMN_W`, which :class:`TestWindowWiring` measures on
        a live column.
        """
        hint = self.tab.minimumSizeHint().width()
        self.assertLess(hint, 640, hint)
        self.assertGreater(hint, 200, "the tab grew a floor below the retired graph's hard minimum")
        self.assertLess(self.view.minimumSizeHint().width(), 64)


# ---------------------------------------------------------------------------
# viewport
# ---------------------------------------------------------------------------

class _FlightCameraController(FakeController):
    """``FakeController`` plus the two camera doors a session needs in order to be flown.

    ``camera_box`` is the door :func:`atreeviewer.ui.facade.camera_frame_box` reads, and it is
    what makes a glide possible at all: without a first keyframe the viewport frames the node in
    one step.  ``drive_camera`` records every box the flight asked for, which is the only way the
    motion is visible from outside the tab.  The reply shape is ``HeadlessController``'s own --
    :func:`atreeviewer.ui.facade.focus_camera` reads ``{"action": "focus"}`` as "the session
    moved its camera, depth range included", which is the point of routing a flight through the
    command path instead of writing the camera object.
    """

    def __init__(self, node_count: int = 20) -> None:
        super().__init__(node_count)
        self.camera_box_value = [[-8.0, -8.0, -8.0], [8.0, 8.0, 8.0]]
        self.focus_calls: List[List[float]] = []
        self.other_calls: List[list] = []

    def camera_box(self):
        return [list(self.camera_box_value[0]), list(self.camera_box_value[1])]

    def drive_camera(self, action: str, args) -> dict:
        values = [float(v) for v in args]
        if action == "focus":
            self.focus_calls.append(values)
            self.camera_box_value = [values[:3], values[3:]]
            return {"action": "focus", "bounds": [values[:3], values[3:]]}
        self.other_calls.append([str(action)] + values)
        return {"action": action, "values": values}


class TestCameraFlight(unittest.TestCase):
    """Ruling 10.36: "locate" glides the viewport camera, it does not cut to it.

    The outliner half of this rule is checked in :class:`TestHierarchyOutline` -- the ask is one
    signal and only an explicit action emits it.  The viewport half had no gate at all before
    these cases, so the twelve keyframes could have gone back to the single ``fit`` the graph
    used to call and nothing would have said so.  Each case therefore reads the *boxes the
    session was asked to frame*, in order, and judges the motion rather than a counter.
    """

    #: A twig box, well inside the ``[-8, 8]`` cube the fake camera frames at rest.
    GOAL = [[0.0, 0.0, 0.0], [2.0, 2.0, 2.0]]

    def setUp(self):
        self.app = _app()
        self.controller = _FlightCameraController(20)
        self.renderer = FakeRenderer()
        self.tab = self._make_tab(self.controller, self.renderer)

    # -- fixtures --------------------------------------------------------
    def _make_tab(self, controller, renderer=None):
        """A viewport tab on ``controller``, destroyed with the test."""
        tab = ViewportTab(controller=controller,
                          renderer=FakeRenderer() if renderer is None else renderer)
        tab.resize(640, 400)
        self.addCleanup(self._drop, tab)
        return tab

    @staticmethod
    def _drop(tab) -> None:
        tab.dispose()
        _pump()
        _destroy(tab)

    def _run_flight(self, session, goal, tab=None):
        """Schedule one flight and walk it to the end.

        Returns ``(start, boxes)``: the six numbers the session framed when the ask landed, and
        the six numbers of every box it was asked for after that, in order.
        """
        target = self.tab if tab is None else tab
        start = box_numbers(session.camera_box())
        self.assertEqual(len(start), 6, session.camera_box())
        first = len(session.focus_calls)
        self.assertTrue(target.fly_to_bounds(goal, "locate"), session.focus_calls)
        while target._advance_flight():
            pass
        return start, list(session.focus_calls[first:])

    # -- the ask is a schedule, not a move -------------------------------
    def test_the_ask_schedules_a_flight_and_touches_nothing(self):
        self.assertEqual(self.controller.focus_calls, [], self.controller.other_calls)
        self.assertTrue(self.tab.fly_to_bounds(self.GOAL, "enter"))
        state = self.tab.flight_state()
        self.assertEqual(state["flights"], 1, state)
        self.assertEqual(state["reason"], "enter", state)
        self.assertTrue(state["running"], "the ask moved the camera instead of scheduling it")
        self.assertEqual(state["steps"], FLY_STEPS, state)
        self.assertEqual(self.controller.focus_calls, [], state)
        self.assertEqual(state["moves"], 0, state)

    def test_the_flight_walks_every_keyframe_and_lands_on_the_asked_box(self):
        start, boxes = self._run_flight(self.controller, self.GOAL)
        self.assertEqual(len(boxes), FLY_STEPS, boxes)
        goal = box_numbers(self.GOAL)
        self.assertEqual(boxes[-1], goal, "the last keyframe is not the box that was asked for")
        # Convergence, per number: no axis is ever further from the goal than it was.
        near = [abs(value - goal[axis]) for axis, value in enumerate(start)]
        for index, box in enumerate(boxes, 1):
            self.assertEqual(len(box), 6, box)
            for axis in range(6):
                gap = abs(box[axis] - goal[axis])
                self.assertLessEqual(gap, near[axis] + 1e-12,
                                     "keyframe %d axis %d moved away from the box: %s"
                                     % (index, axis, box))
                near[axis] = gap
        state = self.tab.flight_state()
        self.assertFalse(state["running"], state)
        self.assertEqual(state["moves"], FLY_STEPS, state)
        self.assertEqual(state["stopped"], 0, state)
        self.assertFalse(self.tab._advance_flight(), "the flight kept running past its steps")

    # -- smoothness ------------------------------------------------------
    def test_no_keyframe_drops_the_camera_on_the_node(self):
        """The defect the ruling names: one ``fit`` call dressed up as a flight.

        A single jump would still show twelve boxes if the interpolation were wrong only at the
        ends, so this checks the first step is small and that no early step is already there.
        """
        start, boxes = self._run_flight(self.controller, self.GOAL)
        goal = box_numbers(self.GOAL)
        for index, box in enumerate(boxes[:-1], 1):
            self.assertNotEqual(box, goal, "keyframe %d teleported to the node" % index)
        step = abs(boxes[0][0] - start[0])
        span = abs(goal[0] - start[0])
        self.assertLess(step, span * 0.1,
                        "the first keyframe covers %.1f%% of the way: %s" % (
                            100.0 * step / span, boxes[0]))

    def test_the_glide_eases_in_and_out_rather_than_running_at_one_speed(self):
        start, boxes = self._run_flight(self.controller, self.GOAL)
        travelled = [abs(box[0] - start[0]) for box in boxes]
        deltas = [travelled[0]] + [travelled[index] - travelled[index - 1]
                                   for index in range(1, len(travelled))]
        self.assertEqual(len(deltas), FLY_STEPS, deltas)
        peak = max(range(len(deltas)), key=lambda index: deltas[index])
        slowest = min(range(len(deltas)), key=lambda index: deltas[index])
        # A straight lerp has one delta and no shape; this has to have both a peak in the
        # middle and ends that are clearly gentler than it.
        self.assertGreater(deltas[peak], 3.0 * deltas[slowest], deltas)
        self.assertTrue(2 <= peak <= FLY_STEPS - 3, "the speed peaks at %d of %d: %s"
                        % (peak + 1, FLY_STEPS, deltas))
        self.assertTrue(slowest <= 1 or slowest >= FLY_STEPS - 2,
                        "the slowest keyframe is in the middle: %s" % (deltas,))
        for index in range(1, peak + 1):
            self.assertGreaterEqual(deltas[index], deltas[index - 1] - 1e-12, deltas)
        for index in range(peak + 1, len(deltas)):
            self.assertLessEqual(deltas[index], deltas[index - 1] + 1e-12, deltas)

    def test_both_corners_travel_together_so_the_camera_dollies_instead_of_sliding(self):
        """The flight interpolates the *box*, which is what makes it read as a move.

        Were only the target carried, the box would keep its size and the node would slide
        across the frame; were the corners carried by different amounts, the box would shear.
        Both shapes are ruled out here, on a goal whose two corners move in different
        directions on every axis.
        """
        goal = [[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]]
        start, boxes = self._run_flight(self.controller, goal)
        self.assertEqual(len(boxes), FLY_STEPS, boxes)
        flat_goal = box_numbers(goal)
        self.assertEqual(boxes[-1], flat_goal, boxes[-1])
        for index, box in enumerate(boxes, 1):
            for axis in range(3):
                span = box[axis + 3] - box[axis]
                self.assertLess(span, start[axis + 3] - start[axis] + 1e-9,
                                "keyframe %d axis %d grew the box: %s" % (index, axis, box))
                self.assertGreater(span, flat_goal[axis + 3] - flat_goal[axis] - 1e-9,
                                   "keyframe %d axis %d collapsed the box: %s" % (index, axis, box))
                low = (box[axis] - start[axis]) / (flat_goal[axis] - start[axis])
                high = (box[axis + 3] - start[axis + 3]) / (flat_goal[axis + 3] - start[axis + 3])
                self.assertAlmostEqual(low, high, places=9,
                                       msg="keyframe %d axis %d moves the corners by "
                                           "different amounts: %s" % (index, axis, box))

    # -- the flight runs on frames ---------------------------------------
    def test_one_pump_tick_carries_one_keyframe_and_one_frame(self):
        """The tab's own claim (:data:`FLY_STEPS`): "one camera ask and one drawn frame".

        The ask has to be applied *before* the draw, or every frame shows the pose one step
        behind and the glide reads as stutter.  ``_tick_body`` is the pump with the visibility
        gate taken out, so the count below is the pump's, not a stand-in for it.
        """
        self.tab.show()
        _pump(2)
        self.assertTrue(self.tab.fly_to_bounds(self.GOAL, "enter"))
        frames = self.renderer.render_count
        for tick in range(FLY_STEPS):
            self.tab._tick_body()
            self.assertEqual(self.renderer.render_count, frames + tick + 1,
                             "tick %d drew %s frames for %d keyframes" % (
                                 tick + 1, self.renderer.render_count - frames, tick + 1))
            self.assertEqual(len(self.controller.focus_calls), tick + 1,
                             "tick %d asked for %r" % (tick + 1, self.controller.focus_calls))
        state = self.tab.flight_state()
        self.assertFalse(state["running"], state)
        self.assertEqual(state["moves"], FLY_STEPS, state)

    def test_a_second_ask_continues_from_the_picture_on_screen(self):
        """Retargeting mid flight restarts from the camera's box, not from the old start.

        The first keyframe is read when the ask lands precisely so a user who clicks a second
        node while the camera is still travelling does not watch it snap back up the tree.
        """
        session = _FlightCameraController(20)
        tab = self._make_tab(session, FakeRenderer())
        self.assertTrue(tab.fly_to_bounds(self.GOAL, "first"))
        tab._advance_flight()
        tab._advance_flight()
        was = list(session.focus_calls[-1])
        self.assertEqual(box_numbers(session.camera_box()), was, "the session did not follow")
        target = box_numbers([[6.0, 6.0, 6.0], [7.0, 7.0, 7.0]])
        first = len(session.focus_calls)
        self.assertTrue(tab.fly_to_bounds([[6.0, 6.0, 6.0], [7.0, 7.0, 7.0]], "second"))
        self.assertEqual(tab.flight_state()["flights"], 2, tab.flight_state())
        while tab._advance_flight():
            pass
        boxes = session.focus_calls[first:]
        self.assertEqual(len(boxes), FLY_STEPS, boxes)
        self.assertEqual(boxes[-1], target, boxes[-1])
        # The very first ask of the new flight is a nudge away from where the camera got to.
        self.assertLess(abs(boxes[0][0] - was[0]), abs(target[0] - was[0]) * 0.1,
                        "the retarget jumped: from %s to %s" % (was, boxes[0]))
        self.assertGreater(abs(boxes[0][0] - target[0]), abs(was[0] - target[0]) * 0.5,
                           "the retarget started from the old box, not the live one: %s"
                           % (boxes[0],))

    # -- the shapes of a session -----------------------------------------
    def test_a_session_that_cannot_frame_a_box_is_flown_to_in_one_step(self):
        """No ``camera_box`` answer means nothing to interpolate, and the tab says so by moving.

        Refusing outright would be worse: the node the user asked to see would stay off screen.
        The box still lands on the tab's own camera, which is the camera that gets drawn.
        """
        renderer = FakeRenderer()
        plain = self._make_tab(FakeController(20), renderer)
        self.assertTrue(plain.fly_to_bounds(self.GOAL, "enter"))
        state = plain.flight_state()
        self.assertEqual(state["flights"], 1, state)
        self.assertFalse(state["running"], "a flight was scheduled with no box to start from")
        self.assertEqual(state["moves"], 1, state)
        self.assertFalse(plain._advance_flight(), state)
        center = [(0.0 + 2.0) * 0.5] * 3
        self.assertEqual(plain.camera.target, center, state)
        # The framing rule is owned by ``atreeviewer.core.camera``, so the fallback is
        # pinned against the owner's answer instead of against a second copy of the
        # number written here (section 10.2: one rule, read by the other party).
        from atreeviewer.core import camera as core_camera
        owner = core_camera.OrbitCamera()
        owner.fit(self.GOAL)
        self.assertAlmostEqual(plain.camera.distance, float(owner.distance), places=6,
                               msg="the fallback camera did not frame the box: %s" % (state,))
        self.assertGreater(plain.camera.distance, 1.0, state)

    def test_a_node_without_a_box_is_refused_and_the_camera_stays(self):
        """A half read box must not be flown to -- that is the origin, not the node (10.36)."""
        for broken in ([1.0, 2.0, 3.0], [], None, [[1.0, 2.0], [3.0, 4.0]]):
            before = self.tab.flight_state()
            self.assertFalse(self.tab.fly_to_bounds(broken, "locate"), broken)
            state = self.tab.flight_state()
            self.assertEqual(state["flights"], before["flights"],
                             "a refused box was counted as a flight: %r" % (broken,))
            self.assertFalse(state["running"], broken)
            self.assertIn("no bounds box", state["note"], state)
        self.assertEqual(self.controller.focus_calls, [], self.controller.focus_calls)
        self.assertEqual(self.tab.flight_state()["moves"], 0, self.tab.flight_state())

    def test_manual_camera_input_wins_over_a_running_flight(self):
        self.assertTrue(self.tab.fly_to_bounds(self.GOAL, "enter"))
        self.tab._advance_flight()
        self.assertTrue(self.tab.flight_state()["running"], self.tab.flight_state())
        self.tab.orbit(4.0, 4.0)
        state = self.tab.flight_state()
        self.assertFalse(state["running"], state)
        self.assertEqual(state["stopped"], 1, state)
        self.assertIn("camera input", state["note"], state)
        self.assertFalse(self.tab._advance_flight(), "the cancelled flight kept keyframing")
        self.assertFalse(self.tab.cancel_flight("again"), state)
        self.assertEqual(self.tab.flight_state()["stopped"], 1,
                         "canceling nothing counts as a stopped flight")

    # -- the window ------------------------------------------------------
    def test_the_window_hands_the_ask_to_the_viewport_and_nothing_else(self):
        """The outliner names a box; only the window is allowed to put it on a camera.

        Selection is the half that matters: a click that moved the viewport would make the tree
        unusable on a deep asset, which is one of the reasons the graph is gone.
        """
        settings = _fresh_settings()
        window = MainWindow(controller=self.controller, settings=settings,
                            restore_layout=False)
        self.addCleanup(self._close_window, window, settings)
        window.set_renderer(self.renderer)
        _load(window, "C:/data/Tree_Yoshino_Cherry_01_D.atree")
        window.resize(1280, 800)
        window.show()
        _pump(10)
        viewport = window.viewport_tab()
        outline = window.hierarchy_tab().view
        self.assertEqual(viewport.flight_state()["flights"], 0, viewport.snapshot()["flight"])
        outline.set_selected_nodes([8, 9])
        _pump(2)
        self.assertEqual(viewport.flight_state()["flights"], 0,
                         "selecting rows moved the camera: %s" % (viewport.flight_state(),))
        payload = outline.fly_selection("enter")
        self.assertIsNotNone(payload["bounds"], payload)
        state = viewport.flight_state()
        self.assertEqual(state["flights"], 1, state)
        self.assertEqual(state["reason"], "enter", state)
        self.assertTrue(state["running"], state)
        self.assertEqual(len(self.controller.focus_calls), 0, self.controller.focus_calls)
        window.dispose()

    @staticmethod
    def _close_window(window, settings) -> None:
        window.dispose()
        settings.clear()
        settings.sync()
        _pump()
        _destroy(window)


class TestViewportTab(unittest.TestCase):
    def setUp(self):
        self.app = _app()
        self.controller = FakeController(21)
        self.renderer = FakeRenderer()
        self.tab = ViewportTab(controller=self.controller, renderer=self.renderer)
        self.tab.resize(900, 600)
        self.tab.show()
        _pump()

    def tearDown(self):
        self.tab.dispose()
        _pump()
        _destroy(self.tab)

    def test_overlay_shows_frame_ms_and_channel(self):
        self.tab.set_available_channels(["vertex_normal", "uv0", "material_id"])
        self.tab.set_channel("vertex_normal")
        before = self.tab.frame_count()
        deadline = time.monotonic() + 0.4
        while time.monotonic() < deadline and self.tab.frame_count() == before:
            _pump(1)
        self.assertGreater(self.tab.frame_count(), before)
        text = self.tab.overlay.status_text()
        self.assertIn("RENDER", text)
        self.assertIn("vertex_normal", text)
        self.assertTrue(self.tab.overlay.is_top_right())

    def test_channel_dropdown_only_lists_available(self):
        self.tab.set_available_channels(["vertex_normal", "uv0", "base_color"])
        # The dropdown *selects* an id and *prints* a name (ruling 10.46), so the list a person
        # reads is the Title Case form and the list the renderer is handed is the id.  Both are
        # pinned: a label that stopped carrying its data would silently switch to nothing here.
        listed = [self.tab.channel_combo.itemData(i)
                  for i in range(self.tab.channel_combo.count())]
        self.assertEqual(listed, ["vertex_normal", "uv0", "base_color"])
        self.assertEqual([self.tab.channel_combo.itemText(i)
                          for i in range(self.tab.channel_combo.count())],
                         ["Vertex Normal", "UV0", "Base Color"])
        # A channel the table does not have at all, and one the asset cannot feed, are
        # both refused: the dropdown is the promise, and the renderer must be able to
        # keep it.
        self.assertFalse(self.tab.set_channel("subsurface_color"))
        self.assertTrue(self.tab.set_channel("uv0"))
        self.assertEqual(self.tab.channel(), "uv0")
        self.assertEqual(self.renderer.channels[-1], "uv0")

    def test_available_channels_from_capabilities(self):
        """The dropdown list is dev2's table, not a second copy of its rules.

        ``facade.default_available_channels`` used to mirror
        ``render.channels.available_channels`` by hand and had already drifted: it offered
        ``uv0`` even for an asset with no UV set.  Both copies cannot be right, so the ui
        half now delegates and this case pins the delegation instead of a spelling.
        """
        from atreeviewer.render import channels
        bare = {"has_tangents": False, "has_vertex_colors": False, "num_tex_coords": 1}
        names = default_available_channels(bare)
        self.assertEqual(names, list(channels.available_channels(bare)))
        # The vertex half follows what the asset *declares*: one UV set, no tangents, and
        # no authored colours -- the last of those is a value, not a hole in the layout,
        # because format 5 stores a colour field for every vertex and the flag alone says
        # whether the bytes are the asset's. The material half is unconditional, because
        # a channel that reads the shading model
        # has something to show even when no texture is bound (CONTRACT.md section 5).
        self.assertEqual(names, ["vertex_normal", "uv0", "material_id",
                                "base_color", "world_normal", "roughness", "metallic",
                                "specular", "subsurface_color"])
        self.assertNotIn("vertex_tangent", names)
        self.assertNotIn("uv1", names)
        rich_flags = {"has_tangents": True,
                      "has_vertex_colors": True,
                      "num_tex_coords": 4,
                      "base_color_map": "a.png",
                      "normal_map": "b.png"}
        rich = default_available_channels(rich_flags)
        self.assertEqual(rich, list(channels.ALL_CHANNELS))
        self.assertEqual(rich, list(channels.available_channels(rich_flags)))
        # A table that exists but assigns nothing answers the same list: the six material
        # channels are what the model evaluates, not what the disk holds.
        no_maps = default_available_channels(dict(bare, num_tex_coords=2, materials=[]))
        one_map = default_available_channels(dict(
            bare, num_tex_coords=2,
            materials=[{"name": "bark", "base_color_map": "bark.png"}]))
        self.assertEqual(no_maps, one_map)
        self.assertEqual(no_maps, ["vertex_normal", "uv0", "uv1", "material_id",
                                  "base_color", "world_normal", "roughness", "metallic",
                                  "specular", "subsurface_color"])
        # The same rows the CLI ``channel`` command answers with, so a menu entry the user
        # cannot pick comes with the renderer's own reason rather than a ui invented one.
        self.assertEqual([row["name"] for row in describe_available_channels(bare)],
                         [row["name"] for row in channels.describe_channels(bare)])
        self.assertEqual(channel_reason(dict(bare, num_tex_coords=2), "uv2"),
                         "asset has only 2 UV set(s)")
        self.assertEqual(channel_reason(bare, "vertex_tangent"),
                         "asset stream carries no tangents")
        # The colour reason is a different kind of sentence from the tangent one: format 5
        # gives a mesh the same colour field a voxel has, so nothing is missing from the
        # layout -- the bytes are the builder's fill. A reason that claimed a missing stream
        # would promise the user a file shape the container does not have.
        color_reason = channel_reason(bare, "vertex_color")
        self.assertEqual(
            color_reason,
            [row for row in channels.describe_channels(bare)
             if row["name"] == channels.VERTEX_COLOR][0]["reason"])
        self.assertIn("fill", color_reason)
        self.assertNotIn("stream", color_reason)
        self.assertEqual(
            channel_reason(dict(bare, has_vertex_colors=True), "vertex_color"), "",
            "an asset that declares colours lost the channel over what the bytes are",
        )
        self.assertEqual(channel_reason(bare, "base_color"), "")

    def test_mouse_maps_to_orbit_camera(self):
        camera = FallbackOrbitCamera()
        self.tab.set_camera(camera)
        start = (camera.azimuth, camera.elevation, list(camera.target),
                 camera.distance)
        QTest.mousePress(self.tab.host, Qt.LeftButton, Qt.NoModifier, QPoint(400, 300))
        QTest.mouseMove(self.tab.host, QPoint(460, 340))
        QTest.mouseRelease(self.tab.host, Qt.LeftButton, Qt.NoModifier, QPoint(460, 340))
        _pump()
        self.assertNotEqual((camera.azimuth, camera.elevation), start[:2])
        distance_after_orbit = camera.distance
        _send_middle_drag(self.tab.host, QPoint(400, 300), QPoint(340, 250))
        _pump()
        self.assertNotEqual(camera.target, start[2])
        self.assertEqual(camera.distance, distance_after_orbit)
        _send_wheel(self.tab.host, QPoint(450, 300), 2)
        _pump()
        self.assertNotEqual(camera.distance, distance_after_orbit)

    def test_fit_uses_controller_bounds(self):
        camera = FallbackOrbitCamera()
        self.tab.set_camera(camera)
        self.assertTrue(self.tab.fit_to_bounds())
        self.assertAlmostEqual(camera.target[1], 1.0, places=3)
        self.assertGreater(camera.distance, 1.0)

    def test_idle_stops_the_render_pump(self):
        self.tab.set_idle_ms(150.0)
        self.tab.set_pump_interval_ms(10.0)
        self.tab.mark_dirty()
        self.assertTrue(self.tab.pump_active())
        deadline = time.monotonic() + 0.3
        while time.monotonic() < deadline and self.tab.frame_count() == 0:
            _pump(1)
        self.assertGreater(self.tab.frame_count(), 0)
        # The frame has landed, so from here the threshold is no longer a window a render
        # has to be produced inside -- it only has to be wide enough that a stopped pump is
        # not mistaken for a live one.  60 ms is six ticks at the 10 ms interval this case
        # asked for and it is the figure the two resume cases below already run at; dropping
        # to it here is what keeps this case inside the module's own budget now that the drop
        # and menu entry points live in the same file.
        self.tab.set_idle_ms(60.0)
        self.assertTrue(self.tab.wait_idle(2000.0), "pump never stopped")
        self.assertTrue(self.tab.is_idle())
        self.assertTrue(self.tab.overlay.is_idle())
        baseline = self.tab.frame_count()
        renderer_calls = self.renderer.render_count
        # 90 ms is nine pump intervals at the 10 ms tick this test asked for and it is
        # longer than the idle threshold above, so a pump that never stopped -- or restarted
        # after stopping -- is still caught inside the window.
        deadline = time.monotonic() + 0.09
        while time.monotonic() < deadline:
            _pump(1)
        self.assertEqual(self.tab.frame_count(), baseline)
        self.assertEqual(self.renderer.render_count, renderer_calls,
                         "renderer must not be called while idle")

    def test_interaction_resumes_rendering(self):
        # 60 ms still has to be survived twice: once to stop the pump and once to show the
        # interaction restarted it.  The shipped default is what step 08 measures.
        self.tab.set_idle_ms(60.0)
        self.tab.set_pump_interval_ms(10.0)
        self.tab.wait_idle(2000.0)
        self.assertTrue(self.tab.is_idle())
        before = self.renderer.render_count
        self.tab.mark_dirty()
        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline and self.renderer.render_count == before:
            _pump(1)
        self.assertGreater(self.renderer.render_count, before)
        self.assertFalse(self.tab.overlay.is_idle())

    def test_selection_change_resumes_rendering(self):
        self.tab.set_idle_ms(60.0)
        self.tab.set_pump_interval_ms(10.0)
        self.tab.wait_idle(2000.0)
        before = self.renderer.render_count
        self.tab.set_render_items([(8, 17, "voxel"), (1, 5, "mesh")])
        self.assertEqual(self.tab.render_items(), [(8, 17, "voxel"), (1, 5, "mesh")])
        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline and self.renderer.render_count == before:
            _pump(1)
        self.assertGreater(self.renderer.render_count, before)

    def test_render_error_stops_pump_and_records_reason(self):
        class _Broken:
            def render(self):
                raise RuntimeError("device lost")

        self.tab.set_renderer(_Broken())
        self.tab.mark_dirty()
        self.tab.step(3)
        self.assertIn("device lost", self.tab.canvas_error())
        self.assertFalse(self.tab.pump_active())

    def test_resize_forwards_to_renderer(self):
        before = self.tab.renderer().resize_count
        self.tab.resize(1024, 768)
        _pump()
        self.assertGreaterEqual(self.tab.renderer().resize_count, before + 1)

    def test_a_right_click_leaves_no_menu_behind(self):
        """The canvas menu is built per click, so a click is also a thing to unbuild.

        :meth:`ViewportTab.build_context_menu` parents the popup to the tab -- it has to hand back
        something a caller can still read -- and :meth:`ViewportTab.context_menu` showed it and
        stopped there, so every right click left another ``QMenu`` child with its own actions and its
        export submenu attached to the tab for the rest of the session.  That is a leak whose only
        symptom is a window that gets heavier the longer it is used, which no assertion about menu
        *contents* can see: the count has to be measured around the clicks.  And the release must not
        arrive before the caller reads what was offered, so the same probe reads the menu back.
        """
        from PySide6.QtCore import QCoreApplication, QEvent, QTimer
        app = _app()

        def dismiss():
            for top in app.topLevelWidgets():
                if isinstance(top, QMenu) and top.isVisible():
                    top.close()

        def flush():
            """Run the deferred deletes, which ``processEvents`` alone does not promise."""
            _pump(8)
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
            _pump(4)

        flush()
        before = len(self.tab.findChildren(QMenu))
        self.assertLessEqual(before, 1,
                             "a menu was already attached before the first click: %d" % before)
        for _ in range(6):
            QTimer.singleShot(0, dismiss)
            menu = self.tab.context_menu(self.tab.mapToGlobal(self.tab.rect().center()))
            self.assertTrue(menu.actions(), "the returned menu had nothing to read")
        flush()
        after = len(self.tab.findChildren(QMenu))
        self.assertEqual(after, before,
                         "right clicks attached %d menus that outlived their popup" % (after - before))

    def test_placeholder_when_no_canvas(self):
        tab = ViewportTab(controller=self.controller)
        tab.resize(400, 300)
        tab.show()
        _pump()
        self.assertIsNone(tab.canvas())
        self.assertEqual(tab.snapshot()["canvas"], "")
        tab.dispose()

    def test_rendercanvas_widget_attaches_offscreen(self):
        canvas = self.tab.ensure_render_canvas()
        _pump()
        self.assertIsNotNone(canvas, self.tab.canvas_error())
        self.assertIs(self.tab.canvas(), canvas)
        # rendercanvas 3.0's Qt widget is itself the canvas object.
        self.assertTrue(hasattr(canvas, "get_context"))
        self.assertEqual(self.tab.canvas(), canvas)
        self.assertIs(canvas.parentWidget(), self.tab.host)

    def test_dispose_releases_owned_canvas(self):
        canvas = self.tab.ensure_render_canvas()
        self.assertIsNotNone(canvas, self.tab.canvas_error())
        # A rendercanvas widget left parented under a closing window segfaults
        # the process at interpreter exit, so dispose must detach it.
        self.tab.dispose()
        _pump()
        self.assertIsNone(self.tab.canvas())
        self.assertIsNone(canvas.parentWidget())

    def test_dispose_is_idempotent(self):
        self.tab.dispose()
        self.tab.dispose()
        self.assertEqual(self.renderer.dispose_count, 1)
        self.tab.mark_dirty()
        self.tab.step(2)
        self.assertTrue(self.tab.is_idle())


# ---------------------------------------------------------------------------
# status overlay
# ---------------------------------------------------------------------------

class _PixelBuffer(object):
    """The ``shape``/``dtype``/``tobytes`` face of an ``(H, W, 4)`` uint8 array.

    :meth:`ViewportTab.capture_png` reads exactly those three members of what
    ``read_pixels`` hands back, which is what lets the export be tested with a plain
    object instead of pulling numpy and a GPU into the ui suite.
    """

    def __init__(self, rows) -> None:
        self.rows = rows
        self.shape = (len(rows), len(rows[0]) if rows else 0, 4)
        self.dtype = "uint8"

    def tobytes(self) -> bytes:
        return b"".join(bytes(channel for pixel in row
                              for channel in tuple(pixel)[:4])
                        for row in self.rows)


class _PixelRenderer(FakeRenderer):
    """A frame source that publishes readable pixels, the way ``ViewerRenderer`` does.

    The image is synthetic and known pixel by pixel, because the point of the export is the
    conversion: row order, stride and the alpha byte.  ``resize`` deliberately does not
    resample the buffer (:class:`FakeRenderer` only counts the call), so the assertions can
    name the size the file has to come back with.
    """

    def __init__(self, width: int = 23, height: int = 17) -> None:
        FakeRenderer.__init__(self)
        self.width = int(width)
        self.height = int(height)
        self.rows = [[(4, 8, 15, 255)] * self.width for _ in range(self.height)]
        self.read_count = 0

    def set_pixel(self, x: int, y: int, rgba) -> None:
        self.rows[int(y)][int(x)] = tuple(rgba)

    def read_pixels(self):
        self.read_count += 1
        return _PixelBuffer(self.rows)


class _WriterRenderer(_PixelRenderer):
    """A frame source that writes the file itself, which is the door dev2 has not added.

    ``capture_png`` is probed before the tab's own conversion and ``read_pixels`` stays
    available underneath it, so the case that uses this double can assert the source's own
    writer wins: one owner decides how the image is encoded, and the tab does not re-read a
    frame the renderer had already exported.
    """

    def __init__(self, payload: bytes = b"") -> None:
        _PixelRenderer.__init__(self)
        self.payload = payload
        self.writer_calls: List = []

    def capture_png(self, path):
        self.writer_calls.append(str(path))
        if not self.payload:
            return None
        with open(str(path), "wb") as handle:
            handle.write(self.payload)
        return str(path)


class _BytesSource(object):
    """A frame source that answers ``capture_bytes`` and nothing else.

    No readback door on purpose: that way a case can tell "the byte door was rejected"
    apart from "the tab quietly fell back to reading pixels", which is the difference
    between an honest refusal and a file whose suffix lies.
    """

    def __init__(self, payload: bytes = b"") -> None:
        self.payload = payload
        self.bytes_calls = 0
        self.render_count = 0

    def capture_bytes(self):
        self.bytes_calls += 1
        return self.payload

    def render(self):
        self.render_count += 1
        return 1.0

    def resize(self, width, height):
        return None


class _UnloadedSource(object):
    """A frame source that reads pixels back but refuses to draw: the failure path of an export.

    ``render`` raises because nothing has been loaded.  An export asked of such a source has to
    speak the not-loaded wording, not the broken-exporter wording -- ruling R10 applies to this
    line exactly as it does to the status bar.  This is not what CONTRACT.md 10.22 says a launch
    looks like: an empty session with the shipped frame source presents requirement 4.3's
    gradient, and :class:`TestEmptyViewportResize` is the gate that holds it.
    """

    def __init__(self) -> None:
        self.render_count = 0

    def render(self):
        self.render_count += 1
        raise RuntimeError("no asset loaded")

    def read_pixels(self):
        return None

    def resize(self, width, height):
        return None


class TestRenderImageExport(unittest.TestCase):
    """``File > Save render image``: the viewport writes what the source drew.

    The suite must not need a GPU, and an export that only proved "a file appeared" would
    not catch the ways this can be quietly wrong: a stale frame from a target the canvas
    never wrote, a vertical flip, a 1x1 stub, raw RGBA saved under a .png suffix, or a
    refusal that leaves an empty file on disk.  Each case below pins one of those.
    """

    def setUp(self):
        self.app = _app()
        os.makedirs(_TMP_DIR, exist_ok=True)
        self.controller = FakeController(12)
        self.renderer = _PixelRenderer(23, 17)
        self.tab = ViewportTab(controller=self.controller, renderer=self.renderer)
        self.tab.resize(300, 220)
        self.tab.show()
        _pump()
        self.paths: List = []

    def tearDown(self):
        self.tab.dispose()
        _pump()
        _destroy(self.tab)
        for path in self.paths:
            try:
                if os.path.isfile(path):
                    os.remove(path)
            except OSError:  # pragma: no cover - defensive
                pass

    def _out(self, name: str) -> str:
        path = os.path.join(_TMP_DIR, name)
        self.paths.append(path)
        if os.path.isfile(path):
            os.remove(path)
        return path

    @staticmethod
    def _rgb(image, x: int, y: int):
        color = image.pixelColor(int(x), int(y))
        return (color.red(), color.green(), color.blue())

    def test_the_export_writes_the_pixels_the_source_reads_back(self):
        self.renderer.set_pixel(2, 3, (10, 200, 30, 255))
        self.renderer.set_pixel(22, 16, (250, 5, 5, 255))
        path = self._out("export_rgba.png")
        saved, line = self.tab.capture_png(path)
        self.assertEqual(line, "", line)
        self.assertEqual(saved, path)
        self.assertTrue(os.path.isfile(path), path)
        self.assertGreater(os.path.getsize(path), 0)
        image = QImage(path)
        self.assertFalse(image.isNull(), path)
        self.assertEqual((image.width(), image.height()), (23, 17))
        # Row order is the readback's own: the first array row is the first image row, the
        # same convention atreeviewer/render/offscreen.py writes PNGs with.  A flip here
        # would put the mark in the wrong corner and every screenshot review would miss it.
        self.assertEqual(self._rgb(image, 2, 3), (10, 200, 30))
        self.assertEqual(self._rgb(image, 22, 16), (250, 5, 5))
        self.assertEqual(self._rgb(image, 0, 0), (4, 8, 15))
        report = self.tab.last_capture()
        self.assertEqual((report["width"], report["height"]), (23, 17))
        self.assertEqual(report["path"], os.path.abspath(path))
        self.assertEqual(report["error"], "")

    def test_an_export_draws_a_frame_but_does_not_count_as_one(self):
        # The live canvas is fed by render_to_canvas, which never touches the readable
        # internal target, so an export has to ask for a frame instead of reading back a
        # frame that predates the camera move.
        frames = self.tab.frame_count()
        renders = self.renderer.render_count
        target = self._out("export_frame.png")
        saved, line = self.tab.capture_png(target)
        self.assertEqual(saved, target, line)
        self.assertGreater(self.renderer.render_count, renders,
                           "an export must draw the state it is asked to save")
        self.assertEqual(self.tab.frame_count(), frames,
                         "an export is not a frame the view needed: the pump counters "
                         "and the idle rule must not move")
        self.assertEqual(self.tab.last_capture()["frames"], frames)

    def test_a_second_export_follows_the_changed_frame(self):
        first = self._out("export_first.png")
        second = self._out("export_second.png")
        self.tab.capture_png(first)
        self.renderer.set_pixel(5, 8, (1, 2, 3, 255))
        self.tab.capture_png(second)
        with open(first, "rb") as handle:
            before = handle.read()
        with open(second, "rb") as handle:
            after = handle.read()
        self.assertNotEqual(before, after,
                            "the second file repeated the first: the export is cached")

    def test_a_source_with_no_readback_refuses_and_leaves_no_file(self):
        plain = FakeRenderer()
        self.tab.set_renderer(plain)
        path = self._out("export_absent.png")
        saved, line = self.tab.capture_png(path)
        self.assertEqual(saved, "")
        self.assertFalse(os.path.exists(path),
                         "a refusal must not leave an empty file with a .png name")
        self.assertTrue(line.isascii(), line)
        self.assertNotIn("\n", line, line)
        self.assertEqual(line, " ".join(line.split()), line)
        self.assertTrue(line.startswith(status_text.IMAGE_FAILED), line)
        self.assertIn("pixel readback", line, line)
        self.assertIn("no frame source publishes a pixel readback", line)
        self.assertEqual(self.tab.last_capture()["path"], "")

    def test_a_refusal_from_the_draw_door_is_reported_as_no_frame(self):
        # A source that refuses to draw says so, and the refusal is not a broken exporter: it
        # must not be worded like one (ruling R10 applies to this line as much as to the status
        # bar).  An empty session with the shipped source is not this case -- CONTRACT.md 10.22
        # gives it a gradient frame, which :class:`TestEmptyViewportResize` pins -- so the gate
        # here is about the wording of a genuine refusal.
        blind = _UnloadedSource()
        self.tab.set_renderer(blind)
        path = self._out("export_empty.png")
        saved, line = self.tab.capture_png(path)
        self.assertEqual(saved, "")
        self.assertTrue(line.startswith(status_text.NO_IMAGE), line)
        self.assertNotIn(status_text.RENDER_FAILED, line, line)
        self.assertIn("no asset loaded", line, line)
        self.assertGreater(blind.render_count, 0)
        self.assertFalse(os.path.exists(path))

    def test_raw_bytes_under_a_capture_bytes_name_are_not_saved_as_png(self):
        raw = _BytesSource(payload=bytes(bytearray(range(256))))
        self.tab.set_renderer(raw)
        path = self._out("export_raw.png")
        saved, line = self.tab.capture_png(path)
        self.assertEqual(raw.bytes_calls, 1)
        self.assertFalse(os.path.exists(path),
                         "a source that hands back raw RGBA does not get a .png file "
                         "written from it: the suffix would lie")
        self.assertEqual(saved, "")
        self.assertTrue(line.startswith(status_text.IMAGE_FAILED), line)

    def test_encoded_bytes_from_a_source_are_written_as_they_came(self):
        seed = self._out("export_seed.png")
        image = QImage(7, 5, QImage.Format_RGBA8888)
        image.fill(QColor(9, 99, 9))
        self.assertTrue(image.save(seed, "PNG"))
        with open(seed, "rb") as handle:
            payload = handle.read()
        self.assertTrue(payload.startswith(b"\x89PNG"), payload[:4])
        writer = _WriterRenderer(payload=payload)
        self.tab.set_renderer(writer)
        target = self._out("export_door.png")
        saved, line = self.tab.capture_png(target)
        self.assertEqual(saved, target, line)
        self.assertEqual(writer.writer_calls, [target])
        self.assertEqual(writer.read_count, 0,
                         "a source that exports by itself must be used, not re-read")
        with open(target, "rb") as handle:
            self.assertEqual(handle.read(), payload)
        self.assertEqual(self.tab.last_capture()["door"], "capture_png")

    def test_a_byte_door_is_used_for_bytes_that_are_actually_a_png(self):
        seed = self._out("export_seed2.png")
        image = QImage(9, 4, QImage.Format_RGBA8888)
        image.fill(QColor(3, 4, 5))
        self.assertTrue(image.save(seed, "PNG"))
        with open(seed, "rb") as handle:
            payload = handle.read()
        source = _BytesSource(payload=payload)
        self.tab.set_renderer(source)
        target = self._out("export_bytes.png")
        saved, line = self.tab.capture_png(target)
        self.assertEqual(saved, target, line)
        self.assertEqual(self.tab.last_capture()["door"], "capture_bytes")
        self.assertEqual(source.bytes_calls, 1)
        with open(target, "rb") as handle:
            self.assertEqual(handle.read(), payload,
                             "the source's own encoding is written as it came")

    def test_a_dead_readback_still_exports_the_frame_on_screen(self):
        """A door that stopped answering costs a note, not the picture (the delivery rule).

        ``b_off.png`` in the window session is the reason this exists: with the frame source
        unable to read a frame back, the export refused and the person was left holding neither a
        file nor an explanation, while the widget was showing an image a frame earlier.  The
        refused route is now the note, the kept picture is the file, and neither is quiet:
        ``note``, ``degraded`` and ``door`` all say what happened, and
        :meth:`MainWindow._on_save_image` puts the sentence in the status bar.
        """
        canvas = self.tab.ensure_render_canvas()
        self.assertIsNotNone(canvas, self.tab.canvas_error())
        _pump(2)
        self.tab.set_renderer(_ArrayPixelRenderer(9, 7))
        _pump(2)
        self.tab.step(2)
        _pump(2)
        snap = self.tab.snapshot()
        self.assertGreater(snap["presented"], 0, snap["canvas_note"])
        self.tab.set_renderer(FakeRenderer())
        _pump(2)
        path = self._out("export_held.png")
        saved, line = self.tab.capture_png(path)
        self.assertEqual(saved, path, line)
        self.assertTrue(os.path.isfile(path) and os.path.getsize(path) > 0, path)
        self.assertEqual((QImage(path).width(), QImage(path).height()), (9, 7),
                         "the file is the frame the widget was shown, at its size")
        report = self.tab.last_capture()
        self.assertEqual(report["error"], "", report)
        self.assertTrue(report["degraded"], report)
        self.assertEqual(report["door"], "presented bitmap", report)
        self.assertIn("last pushed to the widget", report["note"], report["note"])
        self.assertTrue(report["note"].isascii(), report["note"])
        self.assertNotIn("\n", report["note"], report["note"])
        self.assertIn("frame ", report["note"], report["note"])

    def test_a_refusal_names_the_doors_that_were_asked(self):
        """``no frame source publishes a pixel readback`` has to be checkable, not mysterious."""
        self.tab.set_renderer(FakeRenderer())
        path = self._out("export_probe.png")
        saved, line = self.tab.capture_png(path)
        self.assertEqual(saved, "")
        self.assertFalse(os.path.exists(path), path)
        self.assertIn("doors asked", line, line)
        self.assertTrue(line.isascii(), line)
        self.assertNotIn("\n", line, line)
        probe = self.tab.capture_probe()
        self.assertTrue(probe, "a refusal that asked no door recorded nothing")
        self.assertIn("FakeRenderer", [row["holder"] for row in probe], probe)
        for row in probe:
            self.assertIn("pixels", row, row)
            self.assertIn("render", row, row)


class TestImageExportMenu(unittest.TestCase):
    """Requirement 6: the export is a menu bar function, and it reports what it did.

    ``atreeviewer.ui.main_window._prompt_save_path`` is replaced, not bypassed: the dialog
    is the only blocking part of the action, and the handler under test has to be the one
    the menu triggers.
    """

    def setUp(self):
        self.app = _app()
        os.makedirs(_TMP_DIR, exist_ok=True)
        self.settings = _fresh_settings()
        self.controller = FakeController(21)
        self.window = MainWindow(controller=self.controller,
                                 settings=self.settings,
                                 restore_layout=False)
        self.renderer = _PixelRenderer(19, 11)
        self.window.set_renderer(self.renderer)
        self.window.resize(1000, 700)
        self.window.show()
        _pump()
        self.paths: List = []
        self.original = getattr(ui_main, "_prompt_save_path")

    def tearDown(self):
        ui_main._prompt_save_path = self.original
        self.window.dispose()
        self.settings.clear()
        self.settings.sync()
        _pump()
        _destroy(self.window)
        for path in self.paths:
            try:
                if os.path.isfile(path):
                    os.remove(path)
            except OSError:  # pragma: no cover - defensive
                pass

    def _out(self, name: str) -> str:
        path = os.path.join(_TMP_DIR, name)
        self.paths.append(path)
        if os.path.isfile(path):
            os.remove(path)
        return path

    def _file_menu(self):
        for action in self.window.menuBar().actions():
            if action.text() == "File":
                return action.menu()
        self.fail("no File menu")

    def test_the_file_menu_offers_the_export(self):
        texts = [action.text().replace("&", "")
                 for action in self._file_menu().actions()]
        self.assertIn("Save Render Image...", texts)
        # A common function belongs in the menu bar (requirement 6), which means it is
        # reachable by keyboard as well as by mouse.
        self.assertEqual(self.window.action_save_image.shortcut().toString(),
                         "Ctrl+Shift+S")
        self.assertTrue(self.window.action_save_image.isEnabled())
        self.assertTrue(self.window.action_save_image.text().isascii())
        self.assertTrue(self.window.action_save_image.toolTip().isascii())

    def test_triggering_the_item_writes_the_file_and_reports_it(self):
        target = self._out("menu_export.png")
        ui_main._prompt_save_path = lambda window, suggested="": target
        before = len(self.window.status_messages())
        self.window.action_save_image.trigger()
        _pump()
        self.assertTrue(os.path.isfile(target), "the menu item wrote no file")
        self.assertGreater(os.path.getsize(target), 0)
        image = QImage(target)
        self.assertEqual((image.width(), image.height()), (19, 11))
        lines = self.window.status_messages()
        self.assertGreater(len(lines), before)
        line = lines[-1]
        self.assertTrue(line.startswith(status_text.IMAGE_SAVED), line)
        self.assertIn(status_text.IMAGE_SAVED, line)
        self.assertIn("19x11 px", line, line)
        self.assertIn(target.replace("\\", "/").split("/")[-1],
                      line.replace("\\", "/"), line)
        self.assertTrue(line.isascii(), line)
        self.assertNotIn(status_text.RENDER_FAILED, line, line)
        self.assertEqual(self.window.suggested_image_path(),
                         os.path.join(_TMP_DIR, "render.png"),
                         "the dialog reopens where the last export went")

    def test_a_degraded_export_reports_its_note_next_to_the_file(self):
        """The delivery rule reaches the status bar: a kept picture says how it was kept.

        ``MainWindow`` never touches pixels, so the only thing the window can do with a
        degraded export is say it.  The tab is handed a written file and a note -- the shape
        :meth:`ViewportTab.capture_png` produces when the last-resort door served the frame the
        widget was already showing -- and the status line has to carry both.
        """
        tab = self.window.viewport_tab()
        self.assertIsNotNone(tab, "the window has no viewport to export from")
        target = self._out("menu_note.png")
        ui_main._prompt_save_path = lambda window, suggested="": target
        note = "the frame source published no pixels for this export"

        def fake_capture(path):
            with open(str(path), "wb") as handle:
                handle.write(b"\x89PNG\r\n\x1a\n\x00\x00")
            tab._captured = {"path": str(path), "width": 3, "height": 2, "bytes": 10,
                             "error": "", "note": note, "degraded": True,
                             "door": "presented bitmap"}
            return str(path), ""

        tab.capture_png = fake_capture
        before = len(self.window.status_messages())
        self.window.action_save_image.trigger()
        _pump()
        lines = self.window.status_messages()
        self.assertGreater(len(lines), before, "the export reported nothing at all")
        line = lines[-1]
        self.assertTrue(line.startswith(status_text.IMAGE_SAVED), line)
        self.assertIn(note, line, line)
        self.assertTrue(line.isascii(), line)
        self.assertNotIn("\n", line, line)

    def test_an_export_starts_from_a_plain_name(self):
        # No asset, no previous export: the suggestion still has to be a name a person can
        # press Return on, and it has to stay inside the current directory rather than
        # pointing at a path that does not exist.
        self.assertEqual(self.window.suggested_image_path(), "render.png")

    def test_the_suggested_name_follows_the_loaded_asset(self):
        self.assertEqual(self.window.suggested_image_path(), "render.png")
        ui_main._prompt_save_path = lambda window, suggested="": ""
        _load(self.window, "C:/data/Tree_D.atree")
        # C:/data does not exist, so the name stays bare rather than pointing a dialog at a
        # directory that cannot be written into.
        self.assertEqual(self.window.suggested_image_path(), "Tree_D_render.png")
        self.assertFalse(os.path.isdir("C:/data"))
        folder = os.path.join(_TMP_DIR, "asset_dir")
        os.makedirs(folder, exist_ok=True)
        self.window._loaded_path = os.path.join(folder, "Tree_E.atree")
        self.assertEqual(self.window.suggested_image_path(),
                         os.path.join(folder, "Tree_E_render.png"))

    def test_a_cancelled_dialog_neither_writes_nor_reports(self):
        ui_main._prompt_save_path = lambda window, suggested="": ""
        before = len(self.window.status_messages())
        self.window.action_save_image.trigger()
        _pump()
        self.assertEqual(len(self.window.status_messages()), before,
                         "a cancelled export has nothing to say")
        self.assertEqual(self.renderer.read_count, 0)

    def test_a_refused_export_is_reported_and_not_shown_as_a_render_failure(self):
        self.window.set_renderer(FakeRenderer())
        target = self._out("menu_refused.png")
        ui_main._prompt_save_path = lambda window, suggested="": target
        self.window.action_save_image.trigger()
        _pump()
        self.assertFalse(os.path.exists(target))
        line = self.window.status_messages()[-1]
        self.assertTrue(line.startswith(status_text.IMAGE_FAILED), line)
        self.assertNotIn(status_text.RENDER_FAILED, line, line)
        self.assertEqual(self.window._saved_image_path, None)


class TestStatusOverlay(unittest.TestCase):
    def test_follows_host_resize_and_stays_top_right(self):
        host = QWidget()
        host.resize(640, 480)
        overlay = StatusOverlay(host=host)
        overlay.set_frame_ms(12.5)
        overlay.set_channel("vertex_normal")
        overlay.set_idle(False)
        host.show()
        _pump()
        self.assertIn("12.50 ms", overlay.status_text())
        self.assertIn("vertex_normal", overlay.status_text())
        self.assertIn("ACTIVE", overlay.status_text())
        self.assertTrue(overlay.is_top_right())
        host.resize(1200, 900)
        _pump()
        self.assertTrue(overlay.is_top_right())
        overlay.set_idle(True)
        self.assertIn("IDLE", overlay.status_text())
        self.assertLess(overlay.overlay_geometry()["y"], host.height() // 2)
        _destroy(overlay)
        _destroy(host)


# ---------------------------------------------------------------------------
# the band the pixel baseline may leave out
# ---------------------------------------------------------------------------

class TestHudReadoutMask(unittest.TestCase):
    """The frame-time row of the HUD: the one band ``tools/visual_acceptance.py`` excludes.

    A baseline comparison of a viewport grab has to ignore the ``RENDER x.xx ms`` line and nothing
    else, because that line prints a measurement of the machine: the shipped archive was written at
    ``73.59 ms`` and a later run of the same build on the same desktop read ``0.26 ms``, which moved
    0.338 per cent of the picture against a 0.200 per cent ceiling.  The tool cannot be imported
    here (``tests/test_static_checks.py`` keeps the desktop tool out of the self test), so what is
    pinned is the geometry the tool is handed and the conversion it applies to it: the band has to
    contain every pixel of the printed readout, must not touch a single pixel of the four fields
    that share the card with it, and must be computed from the picture it is applied to rather than
    from a rectangle anyone remembers.
    """

    def setUp(self):
        # Every test here lays out real widgets, and a widget with no QApplication is a hard crash
        # rather than a failure, so the app is taken before the first rectangle is asked for.
        self.app = _app()

    def _hud(self, width: int = 1280, height: int = 652, ms: float = 73.59,
             pumps: int = 8):
        """A laid out host with the full overlay: three lines and the control rows.

        ``pumps`` is how many event loop turns the fixture is allowed to take before the caller
        looks at it.  The rectangle cases below are content with the default because they only
        read the layout, and the layout is settled by :meth:`StatusOverlay.reposition` on the
        show event.  The pixel case passes zero: CONTRACT.md section 10.26 forbids a gate that
        needs a repaint to have happened, and that case paints the frame itself.
        """
        host = QWidget()
        host.resize(width, height)
        overlay = StatusOverlay(host=host)
        overlay.set_frame_ms(ms)
        overlay.set_channel("subsurface_color")
        overlay.set_idle(False)
        overlay.set_item_count(291)
        controls = overlay.enable_controls()
        controls.set_backends(["auto", "opengl", "wgpu"], "auto")
        controls.set_channels(["vertex_normal", "base_color", "subsurface_color"],
                              "subsurface_color")
        controls.set_layers(["lod", "representation_index"], {"lod": True})
        host.show()
        _pump(pumps)
        return host, overlay, controls

    def _painted(self, host, overlay) -> QImage:
        """One synchronous paint of the laid out host, as the device pixels it was made on.

        CONTRACT.md section 10.26: the pixel evidence may not depend on the event loop having
        repainted anything, so the frame is produced here rather than requested from a window.
        The order is fixed so that the paint and the measurement cannot disagree:

        * :meth:`QWidget.ensurePolished` on the card and the host -- the accent colour of these
          labels comes from the overlay's own style sheet, and a style sheet is resolved when the
          widget is polished, which ``setStyleSheet`` may only *post*.  Asking for the polish is
          what makes the colour present without waiting for the loop to get around to it.
        * :meth:`StatusOverlay.reposition` -- the production layout call.  It activates the layout,
          resizes the card to the text it now holds and places it, so the rectangles the case
          measures and the pixels it counts come from one settled snapshot of one widget tree.
        * ``QWidget.render`` -- the documented synchronous paint: it draws the widget tree into the
          caller's paint device whether or not the widget is visible, and it neither posts an
          update, writes a backing store, nor asks a platform window to flush.  There is therefore
          no interval between painting and counting for a busy loop to reorder, which is exactly
          the interval the old ``host.grab()`` route depended on a window having filled in.

        The image is built at logical size times the device pixel ratio and carries that ratio,
        which is the shape ``QWidget.grab`` returns, so ``readout_device_rect`` converts the band
        just as it did before.  The two paths were measured against this tree on both platforms
        this suite can run on -- offscreen at ratio 1.0 and a real window at ratio 1.75 -- and put
        the same number of accent pixels in the same device band, so this only removes a
        dependency, it does not soften what is being compared.  ``render`` is spelled on the base
        class because a ``QGraphicsView`` host shadows it with a viewport renderer whose signature
        means something else entirely.
        """
        overlay.ensurePolished()
        host.ensurePolished()
        overlay.reposition()
        ratio = host.devicePixelRatioF()
        image = QImage(int(round(host.width() * ratio)),
                       int(round(host.height() * ratio)),
                       QImage.Format_ARGB32_Premultiplied)
        image.setDevicePixelRatio(ratio)
        QWidget.render(host, image)
        return image.convertToFormat(QImage.Format_RGB888)

    def _cleanup(self, host, overlay):
        _destroy(overlay)
        _destroy(host)

    def _rect_of(self, widget, ref):
        corner = widget.mapTo(ref, QPoint(0, 0))
        return {"x": int(corner.x()), "y": int(corner.y()),
                "width": int(widget.width()), "height": int(widget.height())}

    def _device(self, geometry, rect, image_w: int, image_h: int) -> dict:
        """A field rect of the same report, converted the way the baseline converts the band."""
        return readout_device_rect(dict(geometry, row=rect), image_w, image_h)

    def test_the_band_contains_the_line_it_claims_to_cover(self):
        host, overlay, controls = self._hud()
        try:
            geometry = overlay.readout_geometry(host)
            self.assertTrue(geometry.get("row"), geometry)
            self.assertTrue(geometry["text"].startswith("RENDER"), geometry)
            self.assertIn("73.59", geometry["text"], geometry)
            row = geometry["row"]
            label = geometry["label"]
            self.assertLessEqual(row["x"], label["x"], geometry)
            self.assertLessEqual(row["y"], label["y"], geometry)
            self.assertGreaterEqual(row["x"] + row["width"],
                                    label["x"] + label["width"], geometry)
            self.assertGreaterEqual(row["y"] + row["height"],
                                    label["y"] + label["height"], geometry)
            # The band is one text row of the card, not the card: the shipped card is 155 px of
            # fields that stay compared, and a band half as tall as it is still a single line.
            card = geometry["card"]
            self.assertLess(row["height"], card["height"] // 2, geometry)
            self.assertLess(row["width"], host.width() // 4, geometry)
            self.assertLessEqual(card["y"], row["y"], geometry)
            self.assertGreaterEqual(card["y"] + card["height"],
                                    row["y"] + row["height"], geometry)
        finally:
            self._cleanup(host, overlay)

    def test_the_band_leaves_every_other_hud_field_out(self):
        """Channel, idle line and the four controls: none of them may fall in the band.

        Checked twice, because the baseline works in device pixels: once on the reported logical
        rectangles and once on the rectangles after the conversion, which is the shape that is
        actually excluded from the comparison.
        """
        host, overlay, controls = self._hud()
        try:
            geometry = overlay.readout_geometry(host)
            row = geometry["row"]
            image_w, image_h = 2240, 1141
            band = readout_device_rect(geometry, image_w, image_h)
            self.assertTrue(band, geometry)
            fields = {"backend": controls.backend_combo,
                      "channel": controls.channel_combo,
                      "debug layers": controls.layers_button}
            for name, widget in fields.items():
                rect = self._rect_of(widget, host)
                vertical_overlap = not (rect["y"] + rect["height"] <= row["y"]
                                        or row["y"] + row["height"] <= rect["y"])
                self.assertFalse(vertical_overlap,
                                 "the masked band sits on the %s row: band %r, %s %r"
                                 % (name, row, name, rect))
                self.assertTrue(widget.isVisible(), name)
                device = self._device(geometry, rect, image_w, image_h)
                self.assertTrue(device, (name, rect, geometry))
                disjoint = device["y1"] <= band["y0"] or band["y1"] <= device["y0"]
                self.assertFalse(not disjoint,
                                 "the device band covers the %s field: band %r, field %r"
                                 % (name, band, device))
        finally:
            self._cleanup(host, overlay)

    def test_the_band_covers_the_ink_the_readout_actually_paints(self):
        """Pixel evidence, not rectangle arithmetic: the printed digits are inside it.

        The overlay paints accent coloured text on a dark card.  Whatever is accent coloured
        inside the readout label's own box has to fall inside the excluded band, and whatever is
        accent coloured inside the channel label's box has to fall outside it -- so the proof is
        about the pixels a comparison sees, and a band that drifted off the text would fail it.

        The frame is painted by :meth:`_painted`, which is the point of CONTRACT.md section 10.26:
        the counting happens on a picture this call produced, so the assertions below cannot be
        reached by a frame that has not been drawn yet.  The fixture is built with ``pumps=0`` for
        the same reason -- the readout text is set by this case's own fixture call, then painted,
        and no event loop turn sits between the two.
        """
        from PySide6.QtGui import QColor
        host, overlay, controls = self._hud(ms=179.21, pumps=0)
        try:
            image = self._painted(host, overlay)
            geometry = overlay.readout_geometry(host)
            ratio = image.width() / float(max(1, host.width()))
            self.assertGreaterEqual(ratio, 1.0, (image.width(), host.width()))
            band = readout_device_rect(geometry, image.width(), image.height())
            accent = QColor(theme_module.ACCENT)

            def accent_pixels(box):
                """Accent coloured pixels inside a device rectangle (x0, y0, x1, y1)."""
                hits = 0
                for y in range(box["y0"], box["y1"]):
                    for x in range(box["x0"], box["x1"]):
                        if x < 0 or y < 0 or x >= image.width() or y >= image.height():
                            continue
                        color = image.pixelColor(x, y)
                        if (abs(color.red() - accent.red()) <= 24
                                and abs(color.green() - accent.green()) <= 24
                                and abs(color.blue() - accent.blue()) <= 24):
                            hits += 1
                return hits

            def to_device(rect):
                return self._device(geometry, rect, image.width(), image.height())

            readout = to_device(self._rect_of(overlay.time_label, host))
            # The card used to print a ``CHANNEL  shade`` label right under the
            # readout; that row is gone now that the dropdown in OverlayControls
            # already names the current channel.  ``channel_combo`` is what sits
            # below the readout today, and it carries the same accent ink the
            # old label painted, so the mask contract is unchanged.
            channel = to_device(self._rect_of(controls.channel_combo, host))
            self.assertTrue(readout, (geometry, self._rect_of(overlay.time_label, host)))
            self.assertTrue(channel, (geometry, self._rect_of(controls.channel_combo, host)))
            self.assertGreater(accent_pixels(readout), 40,
                               "nothing was printed where the readout should be")
            self.assertGreater(accent_pixels(channel), 40,
                               "nothing was printed where the channel should be")
            inside_band = (readout["x0"] >= band["x0"] and readout["x1"] <= band["x1"]
                           and readout["y0"] >= band["y0"] and readout["y1"] <= band["y1"])
            self.assertTrue(inside_band, (band, readout))
            outside_band = channel["y1"] <= band["y0"] or channel["y0"] >= band["y1"]
            self.assertTrue(outside_band, (band, channel))
        finally:
            self._cleanup(host, overlay)

    def test_the_conversion_follows_the_picture_it_is_applied_to(self):
        """Same geometry, three pictures: the band is a ratio away, not a constant.

        The device pixel ratio of the desktop is not part of the answer this returns; the size of
        the picture is, because that is what the comparison walks.  1280 logical pixels become
        2240 in a grab at ratio 1.75, so the same row is 129 pixels wide in one picture and 226 in
        the other, and a band that failed to scale would leave the digits outside it.
        """
        host, overlay, controls = self._hud()
        try:
            geometry = overlay.readout_geometry(host)
            row = geometry["row"]
            self.assertGreaterEqual(geometry["dpr"], 1.0, geometry)
            at_ratio = readout_device_rect(geometry, 2240, 1141)
            self.assertEqual(at_ratio["dpr"], geometry["dpr"], (at_ratio, geometry))
            at_one = readout_device_rect(geometry, 1280, 652)
            at_double = readout_device_rect(geometry, 2560, 1304)
            self.assertEqual(at_one["x0"], row["x"], at_one)
            self.assertEqual(at_one["x1"], row["x"] + row["width"], at_one)
            self.assertEqual(at_one["ratio"], [1.0, 1.0], at_one)
            self.assertEqual(at_ratio["ratio"], [1.75, 1.75], at_ratio)
            self.assertLessEqual(at_ratio["x0"], int(row["x"] * 1.75), at_ratio)
            self.assertGreaterEqual(at_ratio["x1"],
                                    int((row["x"] + row["width"]) * 1.75), at_ratio)
            self.assertGreater(at_ratio["pixels"], at_one["pixels"], (at_ratio, at_one))
            self.assertGreater(at_double["pixels"], at_ratio["pixels"],
                               (at_double, at_ratio))
            self.assertEqual(at_double["pixels"], row["width"] * 2 * (row["height"] * 2),
                             at_double)
        finally:
            self._cleanup(host, overlay)

    def test_the_band_tracks_a_window_that_changes_size(self):
        """Three window sizes: the band keeps covering the readout and keeps releasing the rest.

        The card hangs off the host's right edge, so a resize moves the whole band.  If the
        conversion were a remembered rectangle, one of these sizes would mask the wrong pixels and
        leave the readout compared -- or swallow the channel line with it.
        """
        host = QWidget()
        host.resize(1280, 652)
        overlay = StatusOverlay(host=host)
        overlay.set_frame_ms(73.59)
        overlay.set_channel("subsurface_color")
        overlay.set_idle(False)
        controls = overlay.enable_controls()
        controls.set_backends(["auto", "opengl"], "auto")
        controls.set_channels(["base_color", "subsurface_color"], "subsurface_color")
        controls.set_layers(["lod"], {})
        host.show()
        _pump(6)
        try:
            sizes = [(1280, 652), (1040, 700), (760, 520), (1440, 820)]
            seen = []
            for width, height in sizes:
                host.resize(width, height)
                _pump(6)
                geometry = overlay.readout_geometry(host)
                image_w = int(round(width * 1.75))
                image_h = int(round(height * 1.75))
                band = readout_device_rect(geometry, image_w, image_h)
                self.assertTrue(band, geometry)
                row = geometry["row"]
                label = geometry["label"]
                # still exactly the readout line
                self.assertLessEqual(band["x0"], int(label["x"] * 1.75), (width, band, geometry))
                self.assertGreaterEqual(band["x1"],
                                        int((label["x"] + label["width"]) * 1.75),
                                        (width, band, geometry))
                # the card is right anchored, so the band reaches the right edge of the picture
                self.assertGreaterEqual(band["x1"], image_w - 2, (width, band, geometry))
                # and it is still one text row at every size
                self.assertLess(band["y1"] - band["y0"],
                                int(geometry["card"]["height"] * 1.75) // 2,
                                (width, band, geometry))
                channel = self._device(geometry, self._rect_of(controls.channel_combo, host),
                                       image_w, image_h)
                self.assertTrue(channel["y1"] <= band["y0"] or channel["y0"] >= band["y1"],
                                (width, band, channel))
                seen.append(band["x0"])
            self.assertEqual(len(set(seen)), len(sizes),
                             "the band did not move with the window: %r" % (seen,))
        finally:
            self._cleanup(host, overlay)

    def test_a_hud_that_was_never_placed_reports_nothing(self):
        """No host, no layout, no picture: the door says nothing rather than guessing."""
        overlay = StatusOverlay()
        try:
            self.assertEqual(overlay.readout_geometry(), {}, overlay.overlay_geometry())
        finally:
            _destroy(overlay)
        self.assertEqual(readout_device_rect({}, 2240, 1141), {})
        self.assertEqual(readout_device_rect(None, 2240, 1141), {})
        bare = {"row": {"x": 0, "y": 0, "width": 0, "height": 10}, "widget": [1280, 652]}
        self.assertEqual(readout_device_rect(bare, 2240, 1141), {})
        offscreen = {"row": {"x": 5000, "y": 0, "width": 40, "height": 10},
                     "widget": [1280, 652]}
        self.assertEqual(readout_device_rect(offscreen, 2240, 1141), {})
        self.assertEqual(readout_device_rect({"row": {"x": 0, "y": 0, "width": 10,
                                                      "height": 10},
                                              "widget": [0, 0]}, 2240, 1141), {})
        self.assertEqual(READOUT_SLACK, 6)


# ---------------------------------------------------------------------------
# the corner's four control rows share one left column
# ---------------------------------------------------------------------------

class TestHudControlAlignment(unittest.TestCase):
    """Every row of the corner HUD starts its label on the same pixel column.

    The card carries four controls -- the voxel backend combo, the channel
    combo, the voxel granularity combo, and the debug-layers popup button.  The
    corner only reads as a stack when their labels line up; the shipped bug was
    the tool button parking its label ~27 px further right than the two combos
    above it, because the native style reserves an icon slot on the left of every
    ``QToolButton`` and QSS does not reach it.  The card is painted once and
    the first ink column of each row is measured from the pixels, not from a
    rectangle, so a future stylesheet edit that reintroduces the slot is
    caught here rather than in the visual acceptance pass.
    """

    def setUp(self):
        self.app = _app()

    @staticmethod
    def _rect_of(widget, host) -> dict:
        """Host-relative rectangle of one row, the shape the stacking checks read."""
        origin = widget.mapTo(host, QPoint(0, 0))
        return {"x": int(origin.x()), "y": int(origin.y()),
                "width": int(widget.width()), "height": int(widget.height())}

    def _hud(self):
        host = QWidget()
        host.resize(420, 320)
        overlay = StatusOverlay(host=host)
        overlay.set_frame_ms(12.5)
        controls = overlay.enable_controls()
        controls.set_backends(["auto", "opengl", "wgpu"], "auto")
        controls.set_channels(["base_color", "subsurface_color"], "subsurface_color")
        controls.set_granularities(["voxel", "voxel_brick"], "voxel_brick")
        controls.set_layers(["lod", "representation_index"], {"lod": True})
        host.show()
        _pump(6)
        return host, overlay, controls

    @staticmethod
    def _first_ink_column(probe, band=3):
        """Widget-relative column where one row's own content starts, read off its surface.

        A row of the card is a flat fill inside a 1 px border, so "the first pixel that is not the
        fill" is where the label begins -- the edge the shipped defect moved, when the native style
        reserved an icon slot inside every ``QToolButton`` and parked its label 27 px right of the
        combos above it.  The walk starts at column 2 to stand clear of the border and skips
        ``band`` rows top and bottom to stand clear of the horizontal ones.

        A color cannot be the criterion.  The label's ink is the accent mixed with the fill, so
        whether a mixed pixel still counts as accent within a tolerance is the shape of the first
        letter's left edge: the granularity row, which opens on a diagonal ``V``, measured column 12
        on a Windows desktop where its three straight-stemmed neighbours measured 4 and 5, with
        nothing about the layout different between the four.
        """
        field = probe.surface()
        for x in range(2, probe.width):
            for y in range(band, max(band + 1, probe.height - band)):
                if probe.value(x, y) != field:
                    return x
        return -1

    def test_the_four_control_rows_share_one_label_column(self):
        host, overlay, controls = self._hud()
        try:
            columns = {}
            for name in ("backend_combo", "channel_combo", "granularity_combo", "layers_button"):
                columns[name] = self._first_ink_column(_GrabProbe(getattr(controls, name)))
            for name, column in columns.items():
                self.assertGreaterEqual(column, 0,
                                        "%s paints no label at all: %r" % (name, columns))
            # One column, to the pixel the four different first letters can cost it: the rows open
            # on ``A``, ``S``, ``V`` and ``D``, and the side bearing of a diagonal is hinted into
            # the pixel it lands on.  The defect this case exists for moved a label 27 px, so a
            # one-pixel spread is the tightest bound that is not a measurement of the font.
            spread = max(columns.values()) - min(columns.values())
            self.assertLessEqual(
                spread, 1, "the four control rows start on different columns: %r" % (columns,))
        finally:
            _destroy(overlay)
            _destroy(host)

    def test_the_granularity_row_sits_above_the_layer_button(self):
        """Ruling 10.67 put the unit switch above the debug layers, not below them.

        The order is the product decision: the granularity says what a voxel row *is*,
        and the layers still describe the file's own cell lattice either way, so the
        switch has to read as the one above the thing it does not move.
        """
        host, overlay, controls = self._hud()
        try:
            self.assertEqual([str(controls.granularity_combo.itemText(row))
                              for row in range(controls.granularity_combo.count())],
                             ["Voxel", "Voxel Brick"],
                             "the combo stopped using the display labels")
            self.assertEqual(controls.granularity(), "voxel_brick",
                             "the combo reports a different row than it shows")
            unit = self._rect_of(controls.granularity_combo, host)
            layers = self._rect_of(controls.layers_button, host)
            backend = self._rect_of(controls.backend_combo, host)
            self.assertLess(unit["y"], layers["y"], (unit, layers))
            self.assertGreater(unit["y"], backend["y"], (unit, backend))
            self.assertEqual(unit["x"], layers["x"], (unit, layers))
            self.assertEqual(unit["width"], layers["width"], (unit, layers))
            self.assertEqual(unit["height"], layers["height"], (unit, layers))
        finally:
            _destroy(overlay)
            _destroy(host)


# ---------------------------------------------------------------------------
# material editor
# ---------------------------------------------------------------------------

class TestMaterialEditor(unittest.TestCase):
    def setUp(self):
        self.app = _app()
        self.controller = FakeController(9, materials=2)
        self.tab = MaterialEditorTab(controller=self.controller)
        self.tab.resize(700, 400)
        self.tab.show()
        _pump()
        self.tab.refresh()
        _pump()

    def tearDown(self):
        _pump()
        _destroy(self.tab)

    def test_default_alpha_clip(self):
        self.assertEqual(DEFAULT_ALPHA_CLIP, 0.333)
        self.assertAlmostEqual(self.tab.alpha_clip(0), 0.333, places=6)
        self.assertAlmostEqual(self.tab.clip_spin.value(), 0.333, places=6)
        self.assertEqual(self.tab.clip_spin.singleStep(), 0.01)
        self.assertEqual((self.tab.clip_spin.minimum(),
                          self.tab.clip_spin.maximum()), (0.0, 1.0))

    def test_zero_alpha_clip_is_a_value_not_an_absence(self):
        """CONTRACT.md 10.14: 0.0 is a number the editor has to show and send.

        The rule exists because a falsy test on a float turns "clip nothing" into "no value",
        which is a different material.  The spin box keeps its own text, the tab reports 0.0,
        and the change log carries 0.0 instead of dropping the write -- all three have to hold
        for a 0.0 alpha_clip to survive the round trip.
        """
        self.tab.set_alpha_clip(0, 0.0)
        _pump()
        self.assertAlmostEqual(self.tab.alpha_clip(0), 0.0, places=6)
        self.assertAlmostEqual(self.tab.clip_spin.value(), 0.0, places=6)
        text = str(self.tab.clip_spin.lineEdit().text()).strip()
        self.assertNotIn(text, ("", "-", "--"), "the field blanked a real 0.0: %r" % text)
        self.assertIn("0", text)
        self.assertEqual(self.controller.materials()[0]["alpha_clip"], 0.0)
        self.assertIn((0, "alpha_clip", 0.0), self.tab.change_log,
                      "the 0.0 write never reached the change log: %r"
                      % (self.tab.change_log[-3:],))

    def test_lists_materials_with_usd_names(self):
        self.assertEqual(self.tab.material_combo.count(), 2)
        names = [m["name"] for m in self.tab.materials()]
        self.assertTrue(all(n.startswith("/Tree_Fake/Materials/") for n in names))

    def test_first_material_is_editable_without_reselecting(self):
        # Regression: refresh() selected row 0, which was already current, so the
        # combo signal never fired and _current stayed None; every spin box edit
        # on the first material was silently dropped.
        self.assertEqual(self.tab._current, 0)
        self.tab.clip_spin.setValue(0.8)
        _pump()
        self.assertAlmostEqual(self.controller.materials()[0]["alpha_clip"], 0.8,
                              places=6)
        self.assertEqual(self.tab.current_material()["index"], 0)
        # The form is populated for the initially selected material too.  Its name has no
        # line of its own any more (ruling 10.52), so the readout that proves the form is
        # filled is the picker's own item data, which carries the whole path.
        self.assertEqual(self.tab.material_combo.itemData(0, Qt.ToolTipRole),
                         self.controller.materials()[0]["name"])

    def test_change_callback_fires(self):
        seen = []
        self.tab.material_changed.connect(lambda i, p: seen.append((i, dict(p))))
        self.tab.select_material(1)
        self.tab.set_alpha_clip(1, 0.7)
        self.assertEqual(len(seen), 1)
        index, payload = seen[0]
        self.assertEqual(index, 1)
        self.assertAlmostEqual(payload["alpha_clip"], 0.7, places=6)
        # Controller is kept in sync.
        self.assertAlmostEqual(self.controller.materials()[1]["alpha_clip"], 0.7,
                              places=6)

    def test_spinbox_edit_routes_to_controller(self):
        self.tab.select_material(0)
        _pump()
        self.tab.clip_spin.setValue(0.55)
        _pump()
        self.assertAlmostEqual(self.controller.materials()[0]["alpha_clip"], 0.55,
                              places=6)
        self.assertIn((0, "alpha_clip", 0.55),
                      [(i, k, round(v, 6)) for i, k, v in self.tab.change_log])

    def test_value_clamped_to_unit_range(self):
        self.tab.set_alpha_clip(0, 5.0)
        self.assertEqual(self.tab.alpha_clip(0), 1.0)
        self.tab.set_alpha_clip(0, -2.0)
        self.assertEqual(self.tab.alpha_clip(0), 0.0)

    def test_map_assignment_normalizes_kind(self):
        self.assertEqual(normalize_kind("bc"), "base_color_map")
        self.assertEqual(normalize_kind("base_color"), "base_color_map")
        self.assertEqual(normalize_kind("NORMAL"), "normal_map")
        with self.assertRaises(ValueError):
            normalize_kind("roughness")
        bc = _texture("base_color.TGA")
        normal = _texture("normal.TGA")
        self.tab.apply_map(0, "bc", bc)
        self.tab.apply_map(0, "normal", normal)
        material = self.tab.material(0)
        self.assertEqual(material["base_color_map"], bc)
        self.assertEqual(material["normal_map"], normal)
        # Backslashes are collapsed so presets stay JSON portable.
        tile = _texture("tile.TGA")
        self.tab.apply_map(1, "bc", tile.replace("/", "\\"))
        self.assertEqual(self.tab.material(1)["base_color_map"], tile)
        self.assertEqual(self.controller.materials()[1]["base_color_map"], tile)

    def test_missing_map_file_is_reported_not_applied(self):
        missing = _missing_texture("absent.TGA")
        self.assertFalse(os.path.exists(missing))
        before = dict(self.tab.material(0))
        messages = []
        self.tab.error.connect(messages.append)
        self.tab.apply_map(0, "bc", missing)
        self.assertEqual(self.tab.material(0)["base_color_map"],
                         before["base_color_map"])
        self.assertEqual(self.controller.materials()[0]["base_color_map"],
                         before["base_color_map"])
        self.assertIn("no such image file", self.tab.last_map_error)
        self.assertTrue(messages, "the rejection must reach the status bar")

    def test_double_sided_switch_forwards_and_reports_unknown(self):
        # FakeController reports two_sided, so the switch is live and forwards.
        self.tab.select_material(0)
        self.assertTrue(self.tab.two_sided_check.isEnabled())
        start = self.tab.double_sided(0)
        self.tab.two_sided_check.setChecked(not start)
        _pump()
        self.assertEqual(self.tab.double_sided(0), not start)
        self.assertIn((0, "double_sided", not start), self.tab.change_log)
        # A controller that says nothing about shading leaves the switch dead
        # rather than showing a default the asset never declared.
        blind = _SilentMaterialController()
        quiet = MaterialEditorTab(controller=blind)
        quiet.refresh()
        self.assertIsNone(quiet.double_sided(0))
        self.assertFalse(quiet.two_sided_check.isEnabled())
        self.assertIn("not reported", quiet.two_sided_label.text())
        _destroy(quiet)

    def test_the_shading_switch_writes_exactly_one_row(self):
        """Every write of the shading side carries a row index, and only that row.

        dev1's finding 14 asked for the overlap between a hypothetical global
        ``set_two_sided`` and this per-row switch to be removed.  There is no global write
        in ``atreeviewer/ui`` to remove -- the guard below is what keeps it that way: with a
        controller that *can* record calls, flipping one row reaches one row, the other rows
        keep their own values, and the change log says the same.  The controller is put
        behind :func:`wrap_controller`, the bridge :class:`MainWindow` uses for a controller
        that is not already a facade, so the forwarding is covered and not just the panel.
        """
        controller = _RowSideController(3)
        tab = MaterialEditorTab(controller=wrap_controller(controller))
        tab.refresh()
        _pump()
        self.assertEqual([tab.double_sided(i) for i in range(3)],
                         [True, False, True])
        self.assertTrue(tab.set_double_sided(1, True))
        self.assertEqual(controller.side_calls, [(1, True)])
        self.assertEqual([tab.double_sided(i) for i in range(3)],
                         [True, True, True])
        self.assertEqual(controller.materials()[0]["two_sided"], True)
        self.assertEqual(controller.materials()[2]["two_sided"], True)
        self.assertEqual(controller.materials()[1]["two_sided"], True)
        self.assertEqual(tab.change_log, [(1, "double_sided", True)])
        # An unknown row writes nothing anywhere: the index is not dropped on the way.
        self.assertFalse(tab.set_double_sided(7, False))
        self.assertEqual(controller.side_calls, [(1, True)])
        _destroy(tab)

    def test_a_controller_with_only_a_global_switch_is_refused_not_used(self):
        """The ui cannot fall back to a view-wide shading write.

        A one-argument ``set_two_sided`` does not accept the index the editor sends, so the
        call raises and the row keeps its value: the switch reports the mismatch instead of
        quietly deciding that "this material is double sided" means "every material is".
        """
        controller = _GlobalSideController(3)
        tab = MaterialEditorTab(controller=wrap_controller(controller))
        tab.refresh()
        _pump()
        errors = []
        tab.error.connect(errors.append)
        self.assertFalse(tab.set_double_sided(0, False))
        self.assertEqual(controller.global_calls, [])
        self.assertEqual(tab.change_log, [])
        self.assertEqual(tab.double_sided(0), True,
                         "a refused write must not change the row it refused to write")
        self.assertEqual([controller.materials()[i]["two_sided"]
                          for i in range(3)], [True, False, True])
        self.assertTrue(errors, "the refusal has to reach the status bar")
        self.assertIn("TypeError", tab.last_map_error)
        _destroy(tab)

    def test_sanitize_rejects_non_ascii(self):
        with self.assertRaises(ValueError):
            sanitize_path("C:/tmp/\u00e9tamine.tga")

    def test_unknown_material_raises(self):
        with self.assertRaises(KeyError):
            self.tab.apply_map(77, "bc", "x.png")

    def test_the_parameter_rows_come_from_the_controller(self):
        """The editor builds sliders from ``material_models``, never from a copy.

        The brief asks for *every* material parameter.  A hardcoded list here would be a
        second ``PARAM_SPECS``, and the one that was tried before drifted; so the panel
        asks the controller what the models expose and renders that, and a session that
        cannot answer renders nothing rather than inventing a slider.
        """
        names = [row["name"] for row in self.controller.material_models()]
        self.assertEqual([self.tab.model_combo.itemData(i)
                          for i in range(self.tab.model_combo.count())], names)
        standard = sorted(self.tab._param_widgets)
        self.assertEqual(standard, sorted(
            spec["name"] for spec in self.controller.material_models()[0]["params"]))
        self.tab.set_model(0, "megaplant_leaves")
        leaves = sorted(self.tab._param_widgets)
        self.assertEqual(leaves, sorted(
            spec["name"] for spec in self.controller.material_models()[1]["params"]))
        self.assertNotEqual(leaves, standard,
                            "the two models declare the same parameters, so the "
                            "rebuild below proves nothing")
        # A float spec is one spin box; a color spec is three, in rgb order.
        float_row = self.tab._param_widgets["normal_strength"][0]
        self.assertEqual(len(float_row), 1)
        color_row = self.tab._param_widgets["base_color_controls"][0]
        self.assertEqual([spin.prefix() for spin in color_row], ["R ", "G ", "B "])
        # The spin box carries the spec's own range, so a value the renderer cannot use
        # is unreachable from the panel instead of rejected later.
        spec = [row for row in self.controller.material_models()[1]["params"]
                if row["name"] == "normal_strength"][0]
        self.assertEqual((float_row[0].minimum(), float_row[0].maximum()),
                         (spec["min"], spec["max"]))
        blind = MaterialEditorTab(controller=_SilentMaterialController())
        blind.refresh()
        self.assertEqual(sorted(blind._param_widgets), [])
        self.assertIn("No parameters", blind.params_host.findChild(QLabel).text())
        _destroy(blind)

    def test_a_parameter_edit_reaches_the_controller(self):
        seen = []
        self.tab.material_changed.connect(lambda i, p: seen.append((i, dict(p))))
        self.tab.set_model(0, "megaplant_leaves")
        self.tab.set_param(0, "normal_strength", 2.5)
        self.assertAlmostEqual(self.controller.materials()[0]["params"]["normal_strength"],
                               2.5, places=6)
        self.assertAlmostEqual(self.tab.param(0, "normal_strength"), 2.5, places=6)
        self.tab.set_param(0, "base_color_controls", (1.0, 0.5, 0.25))
        self.assertEqual(tuple(self.controller.materials()[0]["params"]
                               ["base_color_controls"]), (1.0, 0.5, 0.25))
        # Writing the widget is the same write, so the panel is not a display only.
        self.tab._param_widgets["normal_strength"][0][0].setValue(4.0)
        self.assertAlmostEqual(self.controller.materials()[0]["params"]["normal_strength"],
                               4.0, places=6)
        self.assertEqual([index for index, _payload in seen], [0, 0, 0, 0])
        self.assertEqual([(i, key) for i, key, _v in self.tab.change_log][-3:],
                         [(0, "normal_strength"), (0, "base_color_controls"),
                          (0, "normal_strength")])

    def test_load_material_applies_one_t3d_file_to_one_row(self):
        """The single Load Material button, and what it records on the row."""
        self.assertTrue(self.tab.load_button.isVisibleTo(self.tab))
        self.assertEqual(self.tab.load_button.text(), "Load Material")
        # A stand-in material file: the fake controller records the path and switches to
        # the foliage model for it, it does not parse.  The real parse is dev1's and is
        # covered by the CLI suite against the shipped .T3D files.
        target = os.path.join(_TMP_DIR, "ui_material_probe_foliage.T3D")
        os.makedirs(os.path.dirname(target), exist_ok=True)
        loaded = []
        self.tab.material_loaded.connect(lambda i, p: loaded.append((i, p)))
        try:
            with open(target, "w", encoding="ascii") as handle:
                handle.write("MaterialInstanceCustomizedProperties {\n}")
            reply = self.tab.load_material_file(0, target.replace("\\", "/"))
            self.assertIsInstance(reply, dict)
            row = self.tab.material(0)
            self.assertEqual(row["source_material"], target.replace("\\", "/"))
            self.assertEqual(row["model"], "megaplant_leaves")
            self.assertEqual(self.controller.materials()[0]["model"], "megaplant_leaves")
            self.assertEqual(loaded, [(0, target.replace("\\", "/"))])
            self.assertEqual(os.path.basename(self.tab.source_label.text()),
                             "ui_material_probe_foliage.T3D")
            self.assertIn((0, "load_material", target.replace("\\", "/")),
                          self.tab.change_log)
        finally:
            if os.path.isfile(target):
                os.remove(target)

    def test_a_missing_material_file_is_reported_not_applied(self):
        missing = os.path.join(_TMP_DIR, "absent_material.T3D").replace("\\", "/")
        self.assertFalse(os.path.exists(missing))
        before = dict(self.tab.material(0))
        messages = []
        self.tab.error.connect(messages.append)
        self.tab.load_material_file(0, missing)
        self.assertEqual(self.tab.material(0)["model"], before["model"])
        self.assertNotIn("source_material", before)
        self.assertNotEqual(self.tab.material(0).get("source_material", ""), missing)
        self.assertIn("no such material file", self.tab.last_map_error)
        self.assertTrue(messages, "the rejection must reach the status bar")

    def test_the_preset_buttons_are_gone(self):
        """Requirement: the preset pair is replaced, not added to.

        A viewer-private JSON preset of three fields was a second format to keep in
        sync; the ``.T3D`` the artist already has is what loads now.  This pins the
        removal so the old widgets cannot come back alongside the new button.
        """
        for name in ("save_preset_button", "load_preset_button"):
            self.assertFalse(hasattr(self.tab, name))
        for name in ("save_preset", "load_preset", "preset_state", "apply_preset_state"):
            self.assertFalse(callable(getattr(self.tab, name, None)))
        texts = [button.text() for button in self.tab.findChildren(QPushButton)]
        self.assertNotIn("Save Preset", texts)
        self.assertNotIn("Load Preset", texts)
        self.assertIn("Load Material", texts)

    def test_empty_state_disables_without_crash(self):
        empty = MaterialEditorTab(controller=FakeController(4, materials=0))
        self.addCleanup(_destroy, empty)
        empty.resize(500, 300)
        empty.show()
        _pump()
        empty.refresh()
        _pump()
        self.assertEqual(empty.materials(), [])
        self.assertFalse(empty.clip_spin.isEnabled())
        self.assertFalse(empty.load_button.isEnabled())
        self.assertFalse(empty.model_combo.isEnabled())
        self.assertTrue(empty.hint.isVisibleTo(empty))
        self.assertIn("No asset loaded", empty.hint.text())
        # Editing an empty table must not explode.
        self.assertFalse(empty.select_material(0))
        with self.assertRaises(KeyError):
            empty.set_param(0, "roughness", 0.5)
        with self.assertRaises(KeyError):
            empty.load_material_file(0, "anything.T3D")

    # ------------------------------------------------------- P0: one flat list
    def test_the_rows_are_one_flat_scroll_list(self):
        """P0-1: the maps and the parameters are one list, not a form plus a sub-scroll.

        The old panel buried the parameters behind a second scroll inside a capped form
        row, which made a ten-slider model unusable and put the two things an artist
        compares furthest apart.  The rewrite is a single :class:`QScrollArea` whose host
        holds the fixed rows and the parameter host as siblings, so a nested params scroll
        must be gone and the parameter rows must live under the same scroll.
        """
        self.assertEqual(type(self.tab.props_scroll).__name__, "QScrollArea")
        self.assertFalse(hasattr(self.tab, "params_scroll"),
                         "a second scrolling list came back beside the flat one")
        # The parameter host is a child of the scroll's content, not its own viewport.
        self.assertIs(self.tab.props_scroll.widget(), self.tab.props_host)
        parent = self.tab.params_host.parent()
        seen = []
        while parent is not None:
            seen.append(parent)
            parent = parent.parent()
        self.assertIn(self.tab.props_host, seen,
                      "the parameter rows are not inside the one flat list")
        # The fixed rows and the parameter host share the one vertical layout.
        self.assertGreaterEqual(self.tab.props_layout.indexOf(self.tab._model_row), 0,
                                "the shading model row is not in the flat list")
        self.assertGreaterEqual(self.tab.props_layout.indexOf(self.tab.params_host), 0,
                                "the parameter host is not in the flat list")
        self.assertGreaterEqual(self.tab.props_layout.count(), 5)

    # ------------------------------------------------------- P0: next-frame sync
    def test_editing_a_material_asks_the_viewport_to_sync_once_per_frame(self):
        """P0-2: many edits in one frame collapse to a single material push.

        The contract is "next frame, merged", not "immediately per keystroke" and not a
        120 ms debounce.  :meth:`ViewportTab.request_material_sync` only flags the panel
        dirty; the push happens once, at the head of the next draw, however many edits
        asked for it.
        """
        tab = ViewportTab(controller=self.controller, renderer=FakeRenderer())
        self.addCleanup(_destroy, tab)
        tab.resize(320, 240)
        tab.show()
        _pump()
        start = tab.material_sync_count()
        tab.request_material_sync()
        tab.request_material_sync()
        tab.request_material_sync()
        self.assertTrue(tab._materials_stale,
                        "a request must mark the panel for one push")
        self.assertEqual(tab.material_sync_count(), start,
                         "the request pushed before the frame was drawn")
        tab._push_materials_once()
        self.assertEqual(tab.material_sync_count(), start + 1,
                         "three edits have to become exactly one push")
        self.assertFalse(tab._materials_stale)
        tab._push_materials_once()
        self.assertEqual(tab.material_sync_count(), start + 1,
                         "a clean panel must not push again")

    # ------------------------------------------------------- P1: reset, one row
    def test_reset_all_goes_back_to_the_asset_and_the_model(self):
        """P0-3 / P1: Reset All returns the authored rows and the model defaults.

        Two authorities: a texture, the clip and the shading answer go back to what the
        asset declared at load (the snapshot), while the parameters go to what the shading
        model declares (the controller's ``reset_material``), because a ``.T3D`` can carry
        any subset and there is no per-asset statement to fall back to.
        """
        real = _texture("reset_bc.TGA")
        self.tab.set_alpha_clip(0, 0.9)
        self.tab.set_model(0, "megaplant_leaves")
        self.tab.set_param(0, "normal_strength", 5.0)
        self.tab.apply_map(0, "bc", real)
        authored = self.tab._authored[0]
        self.assertAlmostEqual(authored["alpha_clip"], DEFAULT_ALPHA_CLIP, places=6)
        self.assertEqual(authored["model"], "standard")
        self.tab.reset_all(0)
        _pump()
        self.assertAlmostEqual(self.tab.alpha_clip(0), DEFAULT_ALPHA_CLIP, places=6)
        self.assertEqual(self.tab.model(0), "standard")
        self.assertEqual(self.tab.material(0)["base_color_map"], "")
        # The parameters are the standard model's defaults, re-keyed by the controller.
        params = self.tab.material(0)["params"]
        self.assertAlmostEqual(float(params["roughness"]), 0.5, places=6)
        self.assertAlmostEqual(float(params["metallic"]), 0.0, places=6)
        self.assertNotIn("normal_strength", params,
                         "reset to standard must drop the leaves-only parameter")
        self.assertIn("reset_all", [key for _i, key, _v in self.tab.change_log])

    def test_a_single_row_reset_moves_only_its_own_row(self):
        """P1: the per-row mark resets one value and leaves the rest of the row alone."""
        self.tab.set_alpha_clip(0, 0.9)
        self.tab.set_model(0, "megaplant_leaves")
        before_model = self.tab.model(0)
        self.tab._on_reset_clip()
        _pump()
        self.assertAlmostEqual(self.tab.alpha_clip(0), DEFAULT_ALPHA_CLIP, places=6)
        self.assertEqual(self.tab.model(0), before_model,
                         "the clip mark reached into the model row")

    def test_clearing_the_shading_answer_hands_it_back_to_the_asset(self):
        """P1: dropping the shading answer is not the same as re-checking the box.

        The authored state is usually "the table declared nothing", which a checkbox cannot
        restore -- only the controller's clearing door can.  ``clear_shading`` enters that
        door and records a ``cleared`` write rather than a boolean one.
        """
        self.tab.set_double_sided(0, True)
        self.tab.change_log.clear()
        seen = []
        self.tab.material_changed.connect(lambda i, p: seen.append(i))
        reply = self.tab.clear_shading(0)
        _pump()
        self.assertIn((0, "double_sided", "cleared"), self.tab.change_log)
        self.assertEqual(seen, [0], "the viewport has to be told to redraw")
        self.assertIsInstance(reply, dict)

    # ------------------------------------------------------- P1: thumbnails
    def test_a_decoded_thumbnail_reaches_its_row(self):
        """P1: the texture row shows the file itself, decoded off the GUI thread.

        The shipped bark map is 4096 px; reading it on the panel thread froze the dock, so
        the pixels come back through the facade's optional door and the panel only converts
        them.  This drives the conversion and paint path directly, which is what the pool
        worker's signal reaches on the GUI thread.
        """
        real = _texture("thumb_probe.TGA")
        payload = self.controller.texture_pixels(real, 64)
        self.assertIsInstance(payload, dict)
        image = image_from_block(payload)
        self.assertIsNotNone(image)
        self.assertFalse(image.isNull())
        self.tab.apply_map(0, "bc", real)
        self.tab._on_thumb_ready(real, image)
        self.assertIn(real, self.tab._thumbs)
        self.tab._show_thumbs(self.tab.current_material())
        self.assertIsNotNone(self.tab.bc_thumb.pixmap(),
                             "the decoded picture never reached the row")

    def test_a_thumbnail_that_cannot_be_decoded_is_not_requeued(self):
        """P1: a decode that answers with nothing is remembered, so it is asked once."""
        self.tab._on_thumb_ready("missing_probe.tga", None)
        self.assertIn("missing_probe.tga", self.tab._thumb_miss)
        self.tab._request_thumb("missing_probe.tga")
        self.assertNotIn("missing_probe.tga", self.tab._thumb_tasks,
                         "a refused decode was queued again")

    def test_the_thumbnail_door_is_optional(self):
        """A session that cannot hand back pixels gets no picture, never an invented one.

        Same rule that keeps an unanswered parameter catalog from drawing sliders: the
        thumbnail reads the pixels through the facade's optional door and a controller that
        has no such door simply yields no task.
        """
        quiet = MaterialEditorTab(controller=_SilentMaterialController())
        self.addCleanup(_destroy, quiet)
        quiet.refresh()
        quiet._request_thumb("anything.tga")
        self.assertEqual(quiet._thumb_tasks, {})

    # ------------------------------------------------------- P1: per-row drops
    def test_a_row_takes_only_the_file_kind_it_means(self):
        """P1: where the pointer is released picks the slot, by extension.

        A ``.TGA`` cannot land on the ``.T3D`` door and the other way round, so the accept
        predicate is split per row and the drop reaches the same method the button calls.
        """
        self.assertTrue(self.tab._wants_image_file("x.TGA"))
        self.assertTrue(self.tab._wants_image_file("/a/b/c.png"))
        self.assertFalse(self.tab._wants_image_file("x.t3d"))
        self.assertTrue(self.tab._wants_material_file("x.T3D"))
        self.assertFalse(self.tab._wants_material_file("x.png"))
        real = _texture("drop_bc.TGA")
        self.tab._drop_map("bc", real)
        _pump()
        self.assertEqual(self.tab.material(0)["base_color_map"], real)
        target = os.path.join(_TMP_DIR, "drop_probe_foliage.T3D").replace("\\", "/")
        os.makedirs(os.path.dirname(target), exist_ok=True)
        try:
            with open(target, "w", encoding="ascii") as handle:
                handle.write("MaterialInstanceCustomizedProperties {\n}")
            self.tab._drop_material_file(target)
            _pump()
            self.assertEqual(self.tab.material(0)["source_material"], target)
            self.assertEqual(self.tab.material(0)["model"], "megaplant_leaves")
        finally:
            if os.path.isfile(target):
                os.remove(target)

    # ------------------------------------------------------- P1: ignored report
    def test_ignored_names_stay_on_screen_after_a_load(self):
        """P1: a loader that drops names says which, and the report outlives the load.

        A material that half applied has to read as half: the row states the count and the
        tooltip carries every refused name, and the row stays until the next load rather
        than living in a status bar that moves on.
        """
        self.tab.last_ignored = ["SubsurfaceColor", "Roughness", "Metallic", "Anisotropy"]
        self.tab._show_ignored()
        self.assertTrue(self.tab.ignored_label.isVisibleTo(self.tab))
        self.assertIn("4", self.tab.ignored_label.text())
        for name in ("SubsurfaceColor", "Anisotropy"):
            self.assertIn(name, self.tab.ignored_label.toolTip())
        self.tab.last_ignored = []
        self.tab._show_ignored()
        self.assertFalse(self.tab.ignored_label.isVisibleTo(self.tab))

    # ------------------------------------------------------- P1: colour swatch
    def test_a_colour_row_has_a_swatch_and_the_fields_keep_above_one(self):
        """P1: the chip shows 0..1, but the number fields still take a factor above one.

        ``QColorDialog`` cannot say 2.0 and this asset family brightens a map with factors
        above one, so the swatch clamps what it paints while the spin boxes keep the spec
        range.  The two must not be conflated: a field that refused 2.0 would lose a real
        material value.
        """
        self.tab.set_model(0, "megaplant_leaves")
        _pump()
        self.assertIn("base_color_controls", self.tab._swatches)
        swatch = self.tab._swatches["base_color_controls"]
        self.assertIsInstance(swatch, QToolButton)
        spins = self.tab._param_widgets["base_color_controls"][0]
        # Drive the field itself: writing through the widget is the user's edit, and the
        # spin has to accept a factor above one rather than clamp it away.
        spins[0].setValue(2.0)
        spins[1].setValue(0.5)
        spins[2].setValue(0.0)
        _pump()
        self.assertAlmostEqual(spins[0].value(), 2.0, places=6,
                               msg="the field clamped a real above-one factor")
        self.assertEqual(tuple(self.tab.param(0, "base_color_controls")),
                         (2.0, 0.5, 0.0),
                         "the above-one value never reached the stored parameter")
        self.assertEqual(self.tab._components_of(spins), (1.0, 0.5, 0.0),
                         "the chip must show the colour, clipped to 0..1")
        self.tab._paint_swatch("base_color_controls")
        # The chip is painted by the widget now, not handed an icon, so the evidence is the
        # pixels: an orange mark has to be on it, whatever the icon API used to report.
        probe = _GrabProbe(swatch)
        self.assertGreater(
            sum(1 for y in range(probe.height) for x in range(probe.width)
                if probe.value(x, y) == "#ff8000"), 0,
            "the swatch painted no colour after a repaint: %r" % (probe.only_colors(),))


# ---------------------------------------------------------------------------
# material editor: the panel as one table
# ---------------------------------------------------------------------------

class TestMaterialEditorGrid(unittest.TestCase):
    """CONTRACT.md 10.52: the panel is one table, and the pixels are asked whether it is.

    The seven asks this pass answers are one complaint seen from seven edges: the panel read
    as nested boxes whose columns did not agree.  A header parking its combo 43 px right of
    the list's combos, a colour chip three px right of the fields beside it, row pitches
    alternating 42 and 26 because a check box is shorter than a spin box, a frame drawn round
    the list on top of the line above it, a path line repeating what the picker already
    knows, dimmed parameter names next to a bright header, and a scrollbar settled on the
    reset column -- all of them are the table failing to be one table.

    Nothing here is a stylesheet text match.  Geometry is read off the widgets after a real
    layout pass and the marks are read off an offscreen grab, so an edit that reintroduces a
    border, an icon slot or a second column is caught by a case and not by a screenshot.
    """

    def setUp(self):
        self.app = _app()
        self.controller = FakeController(9, materials=2)
        self.tab = MaterialEditorTab(controller=self.controller)
        # Tall enough that the list does not overflow, so the first cases measure the
        # ordinary columns; the overflowing case resizes the panel itself.
        self.tab.resize(700, 640)
        self.tab.show()
        _pump()
        self.tab.refresh()
        # A model that declares parameters, so both hosts of the flat list have rows.
        self.tab.set_model(0, "megaplant_leaves")
        # A model switch rebuilds the parameter grid, and a rebuild now hides each outgoing row
        # before posting its delete -- deferred, because dropping the parent of a visible widget is
        # what used to flash stray windows.  ``processEvents`` never runs a deferred delete, so
        # without this drain the rows that already left the list are still children of the host,
        # and their stale geometry reads to the probes below as a second column.
        _flush_deletes()
        _pump()

    def tearDown(self):
        _pump()
        _destroy(self.tab)

    # ------------------------------------------------------------------ probes
    def _rows(self):
        """Every property row of the flat list, top to bottom.

        A row is what carries a name column, which is the definition the panel itself uses.
        The parameter host has to be named out of the walk because it holds rows without being
        one, and the loader's refused-names label sits in the same layout on Qt's own
        say-so.
        """
        rows = []
        for host in (self.tab.props_host, self.tab.params_host):
            for child in host.children():
                if (isinstance(child, QWidget) and child.parent() is host
                        and child is not self.tab.params_host
                        and child.findChildren(_RowLabel)):
                    rows.append(child)
        self.assertTrue(rows)
        rows.sort(key=self._top)
        return rows

    def _label_of(self, row):
        """The row's name column, which is the one thing every row has."""
        found = row.findChildren(_RowLabel)
        self.assertEqual(len(found), 1,
                         "row {0} has {1} name columns".format(row, len(found)))
        return found[0]

    def _mark_of(self, row):
        """The row's way back: the reset mark, named and never a text button."""
        found = [button for button in row.findChildren(QToolButton)
                 if str(button.accessibleName()).startswith("Reset")]
        self.assertEqual(len(found), 1,
                         "row {0} has {1} reset marks".format(row, len(found)))
        return found[0]

    @staticmethod
    def _origin(widget, host):
        """Where ``widget`` starts inside ``host``, as an (x, y) pair of ints."""
        point = widget.mapTo(host, QPoint(0, 0))
        return int(point.x()), int(point.y())

    def _left(self, widget) -> int:
        return self._origin(widget, self.tab)[0]

    def _right(self, widget) -> int:
        return self._left(widget) + int(widget.width()) - 1

    def _top(self, widget) -> int:
        return self._origin(widget, self.tab)[1]

    # ------------------------------------------------- one line, not a box (ask 1)
    def test_the_list_is_divided_from_the_picker_by_one_rule(self):
        """The scroll area wears no frame, and the rule is the only mark between the two.

        ``QAbstractScrollArea`` draws the sheet's 1 px border on all four edges, and
        ``setFrameShape(NoFrame)`` loses that argument to the stylesheet, which is why the
        panel names the widget and takes the border back.  The evidence is the outer edge of
        a grab of the scroll area itself: a frame would ink it on every side, and the only
        thing allowed between the picker and the list is the one pixel row below.
        """
        scroll = self.tab.props_scroll
        field = theme_module.PALETTE["bg"]
        rows = self._rows()
        origin = self._origin(scroll, self.tab)
        below = (max(self._top(row) for row in rows) + ROW_H + 2) - origin[1]
        probe = _GrabProbe(self.tab, QRect(scroll.geometry()))
        self.assertLess(below, probe.height - 1,
                        "the list filled its area, so the free edge cannot be read")
        left = {probe.value(0, y) for y in range(below, probe.height)}
        bottom = {probe.value(x, probe.height - 1) for x in range(probe.width)}
        self.assertEqual(left, {field}, "the list still wears a frame on its left edge")
        self.assertEqual(bottom, {field}, "the list still wears a frame on its bottom edge")
        rule = self.tab.props_rule
        self.assertEqual(int(rule.height()), 1, "the divider is not one pixel tall")
        self.assertEqual(int(rule.width()), int(scroll.width()),
                         "the divider does not span the list it divides")
        self.assertLess(self._top(rule), self._top(scroll))
        painted = _GrabProbe(rule)
        self.assertEqual({painted.value(x, 0) for x in range(painted.width)},
                         {theme_module.PALETTE["border"]})
        # Positive control: put the sheet's own rule back on this very widget and the same two
        # walks have to find the frame.  Without it, a passing assertion above would only be
        # evidence that nothing black was measured, which is also what a blind probe reports.
        stored = scroll.styleSheet()
        scroll.setStyleSheet("")
        scroll.style().unpolish(scroll)
        scroll.style().polish(scroll)
        _pump(4)
        try:
            control = _GrabProbe(self.tab, QRect(scroll.geometry()))
            self.assertIn(theme_module.PALETTE["border"],
                          {control.value(0, y) for y in range(below, control.height)},
                          "this walk cannot see a frame, so its silence proves nothing")
            self.assertLess(int(scroll.viewport().width()), int(control.width),
                            "an inset viewport is the other half of the frame evidence")
        finally:
            scroll.setStyleSheet(stored)
            scroll.style().unpolish(scroll)
            scroll.style().polish(scroll)
            _pump(6)
        self.assertEqual(int(scroll.viewport().width()), int(scroll.width()),
                         "taking the rule back did not put the list's edge back")

    # --------------------------------------------- the chip on the control column (ask 2)
    def test_a_colour_row_chips_its_colour_on_the_control_column(self):
        """A ``QToolButton`` centres the icon it is given, so the chip stopped centring.

        The square used to be an icon inside a wider button, which put its ink three pixels
        right of the spin boxes on the same row and of the thumbnails above it.  The widget
        now paints the square itself, so the first black column of a grab is column zero and
        the widget starts where every other row's first control starts.
        """
        swatch = self.tab._swatches["base_color_controls"]
        probe = _GrabProbe(swatch)
        ink = [x for x in range(probe.width)
               if any(probe.value(x, y) == theme_module.PALETTE["border"]
                      for y in range(probe.height))]
        self.assertEqual(ink[0], 0, "the chip is inset in its own button: %r" % (ink,))
        self.assertEqual(ink[-1], SWATCH_PX - 1, "the chip is not the width it claims")
        self.assertEqual(self._left(swatch), self._left(self.tab.clip_spin),
                         "the chip left its column")

    # -------------------------------------------------- one pitch for every row (ask 3)
    def test_the_rows_all_take_the_same_height(self):
        """A row's height is stated, because its content does not state one.

        A check box is 14 px and a spin box is 36, so the list used to alternate between two
        pitches and the distance between two names depended on which control sat between
        them -- the measured series was 42, 42, 42, 42, 26, 42.  Pinning every row to ``ROW_H``
        makes the pitch ``ROW_H + SPACING`` everywhere, fixed rows and parameters alike.
        """
        rows = self._rows()
        self.assertGreaterEqual(len(rows), 6,
                                "the list is too short for the pitch to prove anything")
        self.assertEqual({int(row.height()) for row in rows}, {ROW_H})
        tops = sorted(self._top(self._label_of(row)) for row in rows)
        pitches = {later - earlier for earlier, later in zip(tops, tops[1:])}
        self.assertEqual(pitches, {ROW_H + theme_module.SPACING},
                         "the names do not walk at one pitch: %r" % (tops,))

    # ------------------------------------------- the header is the table's first row (asks 4, 7)
    def test_the_header_row_shares_the_list_columns(self):
        """Three columns, and the header is their first entry rather than a caption above.

        The header used to run its own layout with the sheet's default margins and spacing,
        so its label started 11 px and its combo 43 px left of the rows beneath it.  It now
        takes the row metrics -- the same name column, the same half spacing, the same reset
        edge -- so one word describes what the panel is lined up against.
        """
        tab = self.tab
        rows = self._rows()
        labels = [self._label_of(row) for row in rows]
        self.assertEqual({self._left(label) for label in labels}
                         | {self._left(tab.material_label)},
                         {self._left(tab.material_label)},
                         "the names do not start under the word Material")
        starts = set()
        for row in rows:
            label = self._label_of(row)
            rest = [child for child in row.children()
                    if isinstance(child, QWidget) and child is not label
                    and int(child.width()) > 0]
            self.assertTrue(rest, "row {0} has no control at all".format(row))
            starts.add(min(self._left(child) for child in rest))
        self.assertEqual(starts, {self._left(tab.material_combo)},
                         "the header combo is not on the control column: %r" % (starts,))
        rights = {self._right(self._mark_of(row)) for row in rows}
        rights.add(self._right(tab.reset_all_button))
        self.assertEqual(len(rights), 1,
                         "the reset marks do not end on one edge: %r" % (rights,))

    def test_a_scrolling_list_keeps_the_reset_column_out_of_the_bar(self):
        """Ask 7, and the reason the header needs the list's gutter instead of a constant.

        A row ends where the viewport ends, and the viewport is a scrollbar inside the area
        once the list overflows.  Two defects were living there: the rows were wider than the
        viewport, so the last column was cut off, and the header kept its own edge, so it
        drifted a bar's width right of the rows it titles.  Both are measured here on a panel
        too short for its content.
        """
        tab = self.tab
        tab.resize(700, 240)
        _pump(10)
        scroll = tab.props_scroll
        bar = scroll.verticalScrollBar()
        self.assertTrue(bar.isVisible(), "the list did not overflow, so this proved nothing")
        self.assertGreater(bar.maximum(), 0, "the bar can scroll to nothing")
        gutter = int(scroll.width()) - int(scroll.viewport().width())
        self.assertGreaterEqual(gutter, theme_module.SCROLL_W)
        self.assertEqual(tab._header_gutter, gutter,
                         "the header was not told the room the bar took")
        rows = self._rows()
        rights = {self._right(self._mark_of(row)) for row in rows}
        rights.add(self._right(tab.reset_all_button))
        self.assertEqual(len(rights), 1,
                         "an overflowing list splits the reset column: %r" % (rights,))
        (right,) = rights
        self.assertLess(right, self._left(bar),
                        "the bar is parked on the reset column again")

    def test_a_texture_row_pays_for_its_doors_out_of_the_mark_column(self):
        """Ask 7 takes back the overflow, so something on the row has to give -- and it is
        not the file name.

        Once a row ends inside the viewport, its pixels are all spoken for.  A ``QPushButton``
        reading Browse measures 98 px and one reading Clear 86, and the two of them left the
        texture name 55 px: six characters of a thirty character file name, painted and then
        clipped by the widget too narrow to hold it.  The doors are marks on the same column
        as the way back now, and the name field cuts until what it paints fits the box it was
        given, so both halves are measured here at the panel's two extremes.
        """
        tab = self.tab
        name = "T_Yoshino_Cherry_01_Bark_C.TGA"
        tab.apply_map(0, "bc", _texture(name))
        _pump(6)
        row = tab.bc_edit.parentWidget()
        doors = [button for button in row.findChildren(QToolButton)
                 if str(button.accessibleName()).startswith(("Browse", "Clear"))]
        self.assertEqual(len(doors), 2, "the texture row lost its two file doors")
        marks = doors + [self._mark_of(row)]
        self.assertEqual({int(mark.width()) for mark in marks},
                         {int(self._mark_of(row).width())},
                         "the row's marks are not one column: %r"
                         % ([int(mark.width()) for mark in marks],))
        self.assertLessEqual(int(doors[0].width()), theme_module.CONTROL_H,
                             "a door is wider than the mark column it belongs to")
        self.assertEqual([str(door.text()) for door in doors], ["", ""],
                         "a door prints a word again, and the word costs 90 px")
        for door in doors:
            self.assertTrue(str(door.toolTip()).strip()
                            and str(door.accessibleName()).strip(),
                            "a glyph with no words behind it is not a control")
        self.assertEqual(str(tab.bc_edit.text()), name,
                         "a row with room for the whole tail cut it anyway")
        self.assertLessEqual(int(tab.bc_edit.sizeHint().width()), int(tab.bc_edit.width()),
                             "the name is clipped where the doors could be paid for")
        # The other extreme: the tightest panel that still hands a texture row its whole
        # width -- below the list's own floor the viewport clips every row for a reason that
        # belongs to the widest row in it, not to this one.  At the floor the name paints a
        # shorter tail, never a clipped one, and the row keeps its three marks on screen.
        tight = int(tab.props_host.minimumWidth()) + 4 * theme_module.SPACING + 1
        stored = int(tab.width())
        tab.resize(tight, 640)
        _pump(8)
        try:
            self.assertLessEqual(int(tab.props_host.width()),
                                 int(tab.props_scroll.viewport().width()),
                                 "the floor was measured wrong, so the row is clipped here")
            self.assertTrue(str(tab.bc_edit.text()).startswith("~"),
                            "a squeezed row printed the whole name: %r"
                            % str(tab.bc_edit.text()))
            self.assertLessEqual(int(tab.bc_edit.sizeHint().width()),
                                 int(tab.bc_edit.width()),
                                 "a squeezed row clips its name instead of shortening it")
            for mark in marks:
                self.assertLessEqual(self._right(mark),
                                     self._right(tab.props_scroll.viewport()),
                                     "a squeezed row pushed a mark past the list's edge")
        finally:
            tab.resize(stored, 640)
            _pump(8)

    # ------------------------------------------- the name is said once, in one color (asks 5, 6)
    def test_the_full_path_is_the_picker_tooltip_and_nothing_else(self):
        """The line under the list went away; the reachability it existed for did not.

        The path was on screen twice -- once abbreviated in the entry, once in full on a
        selectable line -- and the full copy cost a row, a frame's worth of vertical room and
        the alignment of everything above it.  The whole name now rides on the entry as the
        tooltip Qt shows for it, which is where a value that is already on screen belongs.
        """
        tab = self.tab
        self.assertFalse(hasattr(tab, "name_label"), "the path line came back")
        names = [str(row["name"]) for row in tab.materials()]
        self.assertTrue(names)
        self.assertEqual([label.text() for label in tab.findChildren(QLabel)
                          if label.text() in names], [],
                         "a label prints the material path again")
        for position, name in enumerate(names):
            self.assertEqual(tab.material_combo.itemData(position, Qt.ToolTipRole), name)

    def test_a_parameter_name_is_inked_like_the_header(self):
        """The names are one text, not two: no ``dim`` role on a row label.

        ``QLabel`` carrying the sheet's ``dim`` role is the quiet voice, and it belongs to a
        readout rather than to the name of the thing the user is being asked to edit -- next
        to a black "Material" it only read as a row that could not be clicked.  Both are
        grabbed and their ink compared, because asserting the stylesheet text would only prove
        that the sheet still says it.
        """
        targets = [("header", self.tab.material_label)]
        for index, row in enumerate(self._rows()):
            targets.append(("row %d" % index, self._label_of(row)))
        seen = {}
        for name, widget in targets:
            probe = _GrabProbe(widget)
            seen[name] = {probe.value(x, y) for y in range(probe.height)
                          for x in range(probe.width) if probe.value(x, y) != "clear"}
        self.assertEqual(set(seen["header"]), {theme_module.PALETTE["fg"]})
        for name, colors in seen.items():
            self.assertNotIn(theme_module.PALETTE["fg_dim"], colors,
                             "%s is dimmed where the header is not" % name)
            self.assertEqual(colors, seen["header"], "%s inks another color" % name)


# ---------------------------------------------------------------------------
# the wheel edits nothing, and focuses nothing, it only passes over (10.53)
# ---------------------------------------------------------------------------

class TestWheelDoesNotEdit(unittest.TestCase):
    """A notch meant for the list scrolls the list, whatever happens to be under it.

    The property rows live inside a scroll area, and both of Qt's defaults there rewrote the
    asset: one notch over the Alpha Clip field moved it from 0.333 to 0.343, and one over the
    Shading Model dropdown changed the model, which rebuilds every parameter row under it.
    Neither needed the control to have focus -- a hover was enough.  What the panel's controls
    do now is hand the notch on: the value stays, nothing reaches the material, and the event
    comes back unaccepted, which is Qt's condition for sending a wheel event to the parent --
    the list in this case, whose scrollbar the notch was aimed at all along.  The follow-up ask
    is the quieter half of the same hover: the field must not take the cursor either, which is
    a focus-policy bit and not an event handler.
    """

    def setUp(self):
        self.app = _app()
        self.controller = FakeController(9, materials=2)
        self.tab = MaterialEditorTab(controller=self.controller)
        # The size a person reads a long model at: the list overflows, so the fields under
        # the pointer are the ones a notch is really aimed past.
        self.tab.resize(505, 300)
        self.tab.show()
        _pump()
        self.tab.refresh()
        self.tab.set_model(0, "megaplant_leaves")
        # Drain the rows the model switch retired, so the sweep below walks the fields that are
        # actually in the list and not the hidden ones awaiting their deferred delete.
        _flush_deletes()
        _pump(8)

    def tearDown(self):
        _pump()
        _destroy(self.tab)

    def _centre(self, widget) -> QPoint:
        return QPoint(int(widget.width()) // 2, int(widget.height()) // 2)

    def test_a_notch_over_a_number_field_leaves_the_value_alone(self):
        """Alpha Clip and every parameter field, focused or not.

        The field is the one control a person scrolls past while reading the list, and it is
        the one Qt lets the wheel turn.  Both the fixed row and the model's own rows are
        checked, because they are built at different places in the panel.
        """
        tab = self.tab
        fields = [tab.clip_spin]
        fields.extend(field for field in tab.params_host.findChildren(type(tab.clip_spin))
                      if field is not tab.clip_spin)
        self.assertGreater(len(fields), 1,
                           "the model declared no parameter fields, so half went unmeasured")
        for field in fields:
            for focused in (False, True):
                if focused:
                    field.setFocus()
                    _pump(4)
                before = float(field.value())
                logged = len(tab.change_log)
                event = _send_wheel(field, self._centre(field), 1)
                _pump(4)
                self.assertEqual(float(field.value()), before,
                                 "a notch over %s stepped it to %.3f"
                                 % ("focused" if focused else "hovered", field.value()))
                self.assertEqual(len(tab.change_log), logged,
                                 "the hover wrote the material through the %s field"
                                 % ("focused" if focused else "hovered"))
                self.assertFalse(event.isAccepted(),
                                 "the field swallowed the notch instead of passing it on")
                field.clearFocus()
                _pump(4)

    def test_a_notch_over_a_dropdown_leaves_the_choice_alone(self):
        """The two dropdowns, including the one that redraws the whole list.

        The shading model is not one value but the source of every row under it, so a hover
        on that one line was the most destructive place in the panel.  The material picker is
        checked as well, because it is the app's other combo and shares the rule.
        """
        tab = self.tab
        for combo in (tab.model_combo, tab.material_combo):
            before = int(combo.currentIndex())
            logged = len(tab.change_log)
            event = _send_wheel(combo, self._centre(combo), -1)
            _pump(4)
            self.assertEqual(int(combo.currentIndex()), before,
                             "a notch over %s moved it to %r"
                             % (str(combo.objectName()) or combo.__class__.__name__,
                                combo.currentText()))
            self.assertEqual(len(tab.change_log), logged,
                             "the hover wrote the material through a dropdown")
            self.assertFalse(event.isAccepted(), "the dropdown swallowed the notch")

    def test_a_plain_control_takes_the_same_notch(self):
        """The control that makes the two cases above evidence rather than blindness.

        ``sendEvent`` reaches the widget it is handed to, and Qt walks an ignored notch up to
        the parent only for an event that came off a real device, so a value that stayed put
        could in principle mean the notch never arrived.  It arrives: the same delivery steps a
        plain ``QDoubleSpinBox`` and moves a plain ``QComboBox``, which is just what the
        panel's own field and dropdowns refused to do.
        """
        field = QDoubleSpinBox(self.tab)
        field.setRange(0.0, 1.0)
        field.setSingleStep(0.01)
        field.setValue(0.5)
        field.resize(60, theme_module.CONTROL_H)
        field.show()
        combo = QComboBox(self.tab)
        combo.addItems(["alpha", "beta", "gamma"])
        combo.setCurrentIndex(1)
        combo.resize(120, theme_module.CONTROL_H)
        combo.show()
        _pump(4)
        stepped = _send_wheel(field, self._centre(field), 1)
        self.assertTrue(stepped.isAccepted(),
                        "a plain field passed the notch on, so it was never delivered")
        self.assertNotEqual(float(field.value()), 0.5,
                            "a plain field took no step from this delivery: %.3f"
                            % field.value())
        moved = _send_wheel(combo, self._centre(combo), 1)
        self.assertTrue(moved.isAccepted(), "a plain dropdown passed the notch on")
        self.assertNotEqual(int(combo.currentIndex()), 1,
                            "a plain dropdown took no notch either: %r" % combo.currentText())

    def test_a_hover_takes_no_focus_either(self):
        """The other half of the ask: the field under the pointer stopped lighting up.

        ``Qt.WheelFocus`` is ``Qt.StrongFocus`` plus the bit that tells Qt to move the cursor
        into a widget when the wheel rolls over it, and both a spin box and a combo box are born
        with it -- so handing the notch on still left the caret in a number nobody meant to edit,
        in a panel whose focused widget ``dock_manager`` reads to pick what ``Ctrl+W`` closes.
        The two classes now declare StrongFocus, which is measured against the numbers Qt itself
        names rather than a magic 11.
        """
        tab = self.tab
        params = tab.params_host.findChildren(type(tab.clip_spin))
        self.assertTrue(params, "the model left no parameter field to read")
        targets = [("number field", tab.clip_spin),
                   ("parameter field", params[0]),
                   ("shading dropdown", tab.model_combo),
                   ("material dropdown", tab.material_combo),
                   ("the app's combo", icons.make_combo(tab))]
        for label, widget in targets:
            policy = int(widget.focusPolicy())
            self.assertEqual(policy, int(Qt.StrongFocus),
                             "%s answers focus policy %d" % (label, policy))
            self.assertFalse(policy & (int(Qt.WheelFocus) & ~int(Qt.StrongFocus)),
                             "%s still lets the wheel move the cursor" % label)
        # A widget that could not be focused at all would pass the loop above, so the half that
        # has to stay -- the keyboard -- is asked to do it.  ``hasFocus`` is read off the widget
        # rather than compared against ``app.focusWidget()``, which names the focus of whichever
        # window the platform last raised and not of this panel.
        field = tab.clip_spin
        tab.activateWindow()
        _pump(4)
        field.setFocus()
        _pump(4)
        self.assertTrue(field.hasFocus(), "the field lost its cursor with the bit")


# ---------------------------------------------------------------------------
# the same rule for the panels 10.53 did not name, and for the list underneath
# ---------------------------------------------------------------------------

#: The Qt handlers that step a value.  A control whose wheel resolves to one of these is the
#: defect whatever class it was built as: ``QComboBox`` moves an entry, ``QAbstractSpinBox``
#: steps a number and ``QAbstractSlider`` moves a handle, and all three do it on a hover that
#: nobody meant as an edit.
_QT_STEPPING_WHEELS = (
    "QAbstractButton.wheelEvent", "QAbstractSpinBox.wheelEvent", "QAbstractSlider.wheelEvent",
    "QComboBox.wheelEvent", "QDoubleSpinBox.wheelEvent", "QSlider.wheelEvent",
    "QSpinBox.wheelEvent",
)

#: The classes whose instances hold a value a notch could corrupt.  A ``QScrollBar`` is
#: deliberately absent: the bar is what the notch was aimed at, and a wheel over it belongs to
#: the bar.
_EDITABLE_KINDS = (QComboBox, QAbstractSpinBox, QSlider, QLineEdit, QCheckBox, QRadioButton)


def _wheel_walk(widget: QWidget, pos: QPoint, steps: int):
    """One notch at ``pos`` in ``widget`` coordinates, handed up the parents until accepted.

    ``QApplication.sendEvent`` stops at the widget it is given -- the walk to the parent that
    :func:`_send_wheel`'s ``ignore()`` exists to trigger happens in ``QWidgetWindow``, before any
    widget sees the event, and PySide6 binds no way to post a spontaneous wheel at a child
    (CONTRACT.md 10.53 records the limit and the same conclusion).  So the documented rule is
    replayed here hop by hop, which is the only way the half the ruling is *about* -- the list
    moving -- becomes an observation instead of a quotation.

    Returns ``(accepted_by, hops)``: the widget that finally took the notch, or ``None`` when
    nothing did, and how many widgets the notch went through to get there.
    """
    global_pos = widget.mapToGlobal(pos)
    receiver = widget
    hops = 0
    while receiver is not None and hops < 24:
        local = receiver.mapFromGlobal(global_pos)
        event = QWheelEvent(QPointF(local), QPointF(global_pos), QPoint(0, 0),
                            QPoint(0, 120 * steps), Qt.NoButton, Qt.NoModifier,
                            Qt.NoScrollPhase, False)
        QApplication.sendEvent(receiver, event)
        hops += 1
        if event.isAccepted():
            return receiver, hops
        receiver = receiver.parentWidget()
    return None, hops


def _scroll_host(child: QWidget, height: int = 1600):
    """``child`` on a tall page inside a visible scroll area, with the bar primed mid-range.

    The bar is parked away from both ends on purpose: a notch at the top of a list that cannot
    scroll up is indistinguishable from a notch the list never received.
    """
    area = QScrollArea()
    area.setWidgetResizable(False)
    area.resize(360, 320)
    page = QWidget()
    page.setFixedSize(320, height)
    layout = QVBoxLayout(page)
    layout.setContentsMargins(8, 8, 8, 8)
    layout.addWidget(child)
    layout.addSpacing(height - 160)
    area.setWidget(page)
    area.show()
    _pump(8)
    bar = area.verticalScrollBar()
    bar.setValue((int(bar.minimum()) + int(bar.maximum())) // 2)
    _pump(4)
    return area, page, bar


def _wheel_guard_calls(module_name: str, class_name: str) -> list:
    """What ``class_name.wheelEvent`` in ``atreeviewer/ui/<module_name>.py`` hands the event to.

    The attribute names the method calls, empty when the class defines no such method.  Reading
    the method out of the source rather than off the live widget is what makes an inherited
    guard visible to a gate: behaviour alone cannot tell "this panel hands the wheel on" from
    "the shared widget file happens to, today".  ``accept`` in the list is the mistake the
    ruling names -- a notch the panel swallows never reaches the list it was aimed at.
    """
    path = os.path.join(_PKG_ROOT, "atreeviewer", "ui", "%s.py" % module_name)
    with open(path, "r", encoding="utf-8") as handle:
        tree = ast.parse(handle.read(), filename=path)
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            for member in node.body:
                if isinstance(member, ast.FunctionDef) and member.name == "wheelEvent":
                    return [child.attr for child in ast.walk(member)
                            if isinstance(child, ast.Attribute)
                            and isinstance(child.ctx, ast.Load)]
    return []


class TestWheelHandsOnAcrossPanels(unittest.TestCase):
    """The panels 10.53 reached by inheritance, plus the half it had to take on faith.

    :class:`TestWheelDoesNotEdit` covers the material panel's rows and stops at the widget: it
    proves the control handed the notch on and cites Qt for the list then scrolling, because a
    synthetic event cannot be made to walk.  The user widened the complaint from that one panel
    to the application, so this class adds what that leaves open.  The HUD's three dropdown rows
    are the sharpest case in the program -- the card floats over the viewport, so the notch a
    person makes with the pointer on a row is the viewport's own camera zoom, and a row that kept
    it changed the visualization channel instead of pulling the camera in.  The outliner's search
    field is the one editable control Qt already refuses the wheel for, which is worth measuring
    rather than assuming.  And the scroll half is measured by replaying the walk against a plain
    ``QDoubleSpinBox`` in the same list, so that "the bar did not move" cannot quietly mean "the
    notch never arrived".
    """

    def setUp(self):
        self.app = _app()

    def _centre(self, widget) -> QPoint:
        return QPoint(int(widget.width()) // 2, int(widget.height()) // 2)

    def _editor(self, width: int = 505, height: int = 300) -> MaterialEditorTab:
        """A material panel with a model loaded, so the list has rows and a bar to scroll."""
        tab = MaterialEditorTab(controller=FakeController(9, materials=2))
        self.addCleanup(_destroy, tab)
        tab.resize(width, height)
        tab.show()
        _pump(8)
        tab.refresh()
        tab.set_model(0, "megaplant_leaves")
        _flush_deletes()
        _pump(8)
        return tab

    def _hud(self):
        """The corner's control stack in a scroll area it does not normally have.

        ``OverlayControls`` is the class the card builds and the one that holds the three rows.
        Giving it a scroll area is what makes the pass-on half measurable at all: inside
        :class:`StatusOverlay` the parent chain ends at the viewport, which has no bar to move.
        """
        controls = ui_overlay.OverlayControls()
        self.addCleanup(_destroy, controls)
        controls.set_backends(["compute", "hardware"], "hardware")
        controls.set_channels(["vertex_normal", "world_normal", "depth"], "world_normal")
        controls.set_granularities(["Voxel", "Voxel Brick"], "Voxel")
        area, page, bar = _scroll_host(controls)
        self.addCleanup(_destroy, area)
        self.addCleanup(_destroy, page)
        return controls, area, bar

    # -- the scroll half: a notch handed on has to arrive somewhere useful ------
    def test_an_ignored_notch_moves_the_list_it_was_aimed_at(self):
        """The panel's own field passes the notch down to the list, in both directions.

        A value that merely stayed put is half of 10.53; the other half is the row the person was
        aiming at actually arriving.  The notch is walked up the chain here, so the bar under
        ``clip_spin`` and under the Shading Model row has to move, and the widget that ends the
        walk has to be the list's own machinery rather than another control.
        """
        tab = self._editor()
        bar = tab.props_scroll.verticalScrollBar()
        self.assertGreater(int(bar.maximum()), 0,
                           "the list does not overflow, so it has no scroll to be handed")
        for label, control in (("Alpha Clip", tab.clip_spin),
                               ("Shading Model", tab.model_combo)):
            for steps in (1, -1):
                bar.setValue((int(bar.minimum()) + int(bar.maximum())) // 2)
                _pump(4)
                before = int(bar.value())
                value = (float(control.value())
                         if isinstance(control, QAbstractSpinBox) else control.currentIndex())
                logged = len(tab.change_log)
                accepted_by, hops = _wheel_walk(control, self._centre(control), steps)
                _pump(4)
                self.assertNotEqual(int(bar.value()), before,
                                    "%s handed the notch on and the list still did not scroll"
                                    % label)
                self.assertEqual(value, float(control.value())
                                 if isinstance(control, QAbstractSpinBox)
                                 else control.currentIndex(), "%s took the notch after all" % label)
                self.assertEqual(len(tab.change_log), logged,
                                 "the hover wrote the material through %s" % label)
                self.assertIsNotNone(accepted_by,
                                     "%s: %d hops and nothing ever took the notch" % (label, hops))
                self.assertNotIsInstance(accepted_by, _EDITABLE_KINDS,
                                         "%s: the notch stopped at a %s, not at the list"
                                         % (label, type(accepted_by).__name__))

    def test_a_plain_field_in_the_same_list_eats_the_same_notch(self):
        """The control that keeps the case above from passing on an undelivered event.

        Same scroll area, same walk, one difference: a bare ``QDoubleSpinBox`` in that list steps
        itself, ends the walk at itself and leaves the bar exactly where it was.  If this ever
        reports a moved bar, the guarded rows above are scrolling for some reason that has
        nothing to do with ``ignore()``.
        """
        tab = self._editor()
        bar = tab.props_scroll.verticalScrollBar()
        plain = QDoubleSpinBox(tab.props_host)
        self.addCleanup(_destroy, plain)
        plain.setRange(0.0, 1.0)
        plain.setSingleStep(0.01)
        plain.setValue(0.5)
        tab.props_layout.addWidget(plain)
        _pump(6)
        bar.setValue((int(bar.minimum()) + int(bar.maximum())) // 2)
        _pump(4)
        before = int(bar.value())
        accepted_by, hops = _wheel_walk(plain, self._centre(plain), 1)
        _pump(4)
        self.assertEqual(hops, 1, "the plain field handed the notch on: %d hops" % hops)
        self.assertIs(accepted_by, plain, "something else took a notch a plain field takes")
        self.assertAlmostEqual(float(plain.value()), 0.51, places=6,
                               msg="the notch never reached the plain field")
        self.assertEqual(int(bar.value()), before,
                         "the bar moved under a field that swallows, so the walk proves nothing")

    def test_a_notch_over_a_hud_row_leaves_the_choice_and_scrolls_the_list(self):
        """The card's three dropdowns: no new selection, and the notch lands below them.

        These rows are the ones 10.53 handed to ``icons.ThemedComboBox`` as a side effect -- "the
        HUD's two dropdowns inherited both halves unasked" -- and the inheritance is stated in
        ``status_overlay.py`` as well now, because the card sits on the viewport and a notch kept
        here was a camera zoom lost there.
        """
        controls, _area, bar = self._hud()
        for combo in (controls.backend_combo, controls.channel_combo,
                      controls.granularity_combo):
            self.assertGreater(combo.count(), 1,
                               "the row is empty, so a still index proves nothing")
            for steps in (1, -1):
                bar.setValue((int(bar.minimum()) + int(bar.maximum())) // 2)
                _pump(4)
                before = int(bar.value())
                index = combo.currentIndex()
                event = _send_wheel(combo, self._centre(combo), steps)
                self.assertFalse(event.isAccepted(),
                                 "the %s row kept the notch" % combo.objectName())
                accepted_by, hops = _wheel_walk(combo, self._centre(combo), steps)
                _pump(4)
                self.assertEqual(combo.currentIndex(), index,
                                 "a hover moved the %s row to %r"
                                 % (combo.objectName(), combo.currentText()))
                self.assertNotEqual(int(bar.value()), before,
                                    "the row ignored the notch and the list did not take it")
                self.assertIsNotNone(accepted_by,
                                     "the notch was dropped after %d hops" % hops)

    def test_a_notch_over_the_outline_search_box_leaves_the_text_alone(self):
        """The outliner's field: measured, not subclassed, because Qt already hands it on.

        ``QLineEdit`` implements no ``wheelEvent`` -- the handler a notch resolves to is
        ``QWidget``'s, which ignores -- and its focus policy is born ``Qt.StrongFocus`` rather
        than the ``Qt.WheelFocus`` a spin box and a combo box carry.  So the panel keeps the plain
        class, and this case is what notices if that default ever changes: the text stays, the
        event comes back unaccepted, and the list underneath still scrolls.
        """
        tab = HierarchyOutlineTab(controller=FakeController(12))
        self.addCleanup(_destroy, tab)
        edit = tab.search
        edit.setText("leaf")
        _pump(6)
        event = _send_wheel(edit, self._centre(edit), 1)
        self.assertFalse(event.isAccepted(), "the search field took the notch")
        self.assertEqual(edit.text(), "leaf", "the hover edited the filter")
        self.assertFalse(int(edit.focusPolicy()) & (int(Qt.WheelFocus) & ~int(Qt.StrongFocus)),
                         "the hover moves the cursor into the search field")
        area, page, bar = _scroll_host(edit)
        self.addCleanup(_destroy, area)
        self.addCleanup(_destroy, page)
        before = int(bar.value())
        accepted_by, hops = _wheel_walk(edit, self._centre(edit), 1)
        _pump(4)
        self.assertEqual(edit.text(), "leaf", "the walk edited the filter")
        self.assertNotEqual(int(bar.value()), before,
                            "the field handed the notch on and nothing scrolled")
        self.assertIsNotNone(accepted_by, "the notch was dropped after %d hops" % hops)

    # -- the guards: what the tree is built from, and what the file says --------
    def test_every_editable_widget_in_the_three_panels_answers_for_the_wheel(self):
        """The live tree is walked, so a control nobody thought to list still has to answer.

        Two answers are allowed.  ``QWidget.wheelEvent`` is Qt's own ignore, which is what a line
        edit, a check box and a button resolve to and what makes a subclass of those so much
        ceremony around a default.  Anything else has to be a method this repository wrote.  A
        handler that resolves to one of Qt's stepping classes -- ``QComboBox``,
        ``QAbstractSpinBox``, ``QAbstractSlider`` -- is the defect, and this catches it even when
        the value happens to sit where a notch cannot move it today.
        """
        tab = self._editor(505, 900)
        overlay = StatusOverlay()
        self.addCleanup(_destroy, overlay)
        controls = overlay.enable_controls()
        controls.set_backends(["compute", "hardware"], "hardware")
        controls.set_channels(["vertex_normal", "world_normal"], "world_normal")
        controls.set_granularities(["Voxel", "Voxel Brick"], "Voxel")
        overlay.resize(560, 380)
        overlay.show()
        _pump(8)
        outline = HierarchyOutlineTab(controller=FakeController(12))
        self.addCleanup(_destroy, outline)
        outline.resize(560, 460)
        outline.show()
        _pump(8)
        walked = 0
        for label, panel in (("material editor", tab), ("status overlay", overlay),
                             ("hierarchy outliner", outline)):
            for widget in panel.findChildren(QWidget):
                if not isinstance(widget, _EDITABLE_KINDS) or not widget.isVisible():
                    continue
                walked += 1
                handler = type(widget).wheelEvent
                qual = getattr(handler, "__qualname__", "") or ""
                module = getattr(handler, "__module__", "") or ""
                if qual == "QWidget.wheelEvent":
                    continue
                self.assertNotIn(qual, _QT_STEPPING_WHEELS,
                                 "%s: a %s resolves the wheel to Qt's %s"
                                 % (label, type(widget).__name__, qual))
                self.assertTrue(module.startswith("atreeviewer.ui."),
                                "%s: a %s answers the wheel with %s, which this repository did "
                                "not write" % (label, type(widget).__name__, qual))
        # Measured on this tree: 13 in the material panel with a model loaded (five number
        # fields, the five line edits inside them, two dropdowns and the two-sided switch), 3 in
        # the HUD card, 1 in the outliner.  A walk that built no rows at all would pass every
        # assertion above, so the floor is stated rather than inferred.
        self.assertGreaterEqual(walked, 17,
                                "the walk saw %d editable widgets, not the three panels" % walked)

    def test_the_two_panels_state_their_own_wheel_guard(self):
        """The source, not the behaviour: an inherited guard is one shared-file edit away.

        ``_SpinBox``, ``_ComboBox`` and ``HudComboBox`` each name the notch and each say
        ``ignore()`` for themselves, so neither panel depends on what ``atreeviewer/ui/icons.py``
        happens to do for the rest of the app -- and the rows the panels build really are
        instances of those classes, not of a Qt class that inherits the rule from somewhere else.
        """
        for module_name, class_name in (("material_editor", "_SpinBox"),
                                        ("material_editor", "_ComboBox"),
                                        ("status_overlay", "HudComboBox")):
            calls = _wheel_guard_calls(module_name, class_name)
            self.assertTrue(calls, "%s.%s defines no wheelEvent of its own"
                            % (module_name, class_name))
            self.assertIn("ignore", calls,
                          "%s.%s does not call ignore(): the notch is swallowed, not handed on"
                          % (module_name, class_name))
            self.assertNotIn("accept", calls,
                             "%s.%s accepts the event, which stops the list from scrolling"
                             % (module_name, class_name))
        tab = self._editor(505, 900)
        for combo in (tab.material_combo, tab.model_combo):
            self.assertIs(type(combo), ui_material._ComboBox,
                          "the panel builds a %s, so its guard is not on this row's path"
                          % type(combo).__name__)
        spins = tab.findChildren(QDoubleSpinBox)
        self.assertTrue(spins, "the panel built no number field to check")
        for spin in spins:
            self.assertIs(type(spin), ui_material._SpinBox,
                          "a number field is a plain %s" % type(spin).__name__)
        overlay = StatusOverlay()
        self.addCleanup(_destroy, overlay)
        overlay.enable_controls().set_backends(["compute", "hardware"], "hardware")
        overlay.show()
        _pump(6)
        combos = overlay.findChildren(QComboBox)
        self.assertEqual(3, len(combos), "the HUD card has %d dropdown rows" % len(combos))
        for combo in combos:
            self.assertIs(type(combo), ui_overlay.HudComboBox,
                          "the HUD builds a %s" % type(combo).__name__)

    def _arp(self) -> AdvancedRenderTab:
        """The Advanced Render panel, shown, at a width where its rows lay out whole.

        ``controller=None`` is the documented "no session yet" state: the rows come up on the
        table's defaults and no notch here can reach a renderer, which keeps this guard about
        the widget and not about the bridge.
        """
        tab = AdvancedRenderTab(controller=None)
        self.addCleanup(_destroy, tab)
        tab.resize(480, 780)
        tab.show()
        _pump(8)
        return tab

    def test_the_arp_panel_hands_the_wheel_past_every_control(self):
        """Fifty rows inside a scroll area, and every editable one passes the notch on.

        The panel is the longest list in the application and the one the 10.113 wheel clause was
        written for: a slider answers a notch by moving the value it stands for, and a float row
        mirrors that value into a command.  The walk is over the live tree, so a control nobody
        thought to list -- the vector cell, the count dropdown -- still has to answer.
        """
        tab = self._arp()
        walked = 0
        for widget in tab.findChildren(QWidget):
            if not isinstance(widget, _EDITABLE_KINDS) or not widget.isVisible():
                continue
            walked += 1
            handler = type(widget).wheelEvent
            qual = getattr(handler, "__qualname__", "") or ""
            module = getattr(handler, "__module__", "") or ""
            if qual == "QWidget.wheelEvent":
                continue
            self.assertNotIn(qual, _QT_STEPPING_WHEELS,
                             "arp: a %s resolves the wheel to Qt's %s"
                             % (type(widget).__name__, qual))
            self.assertTrue(module.startswith("atreeviewer.ui."),
                            "arp: a %s answers the wheel with %s, which this repository did "
                            "not write" % (type(widget).__name__, qual))
        # Measured on this tree: 28 sliders, 28 fields, 4 vector rows x 3 cells, 6 dropdowns and
        # the line edits inside every spin -- a walk under 100 did not reach the rows at all.
        self.assertGreaterEqual(walked, 100,
                                "the walk saw %d editable widgets, not the arp panel" % walked)

    def test_a_notch_over_an_arp_slider_field_cell_or_choice_changes_nothing(self):
        """The behaviour, not the class list: values stay, the notch stays unaccepted.

        An unaccepted event is the whole point -- it is Qt's condition for handing the notch to
        the parent, and the parent chain here ends at the panel's own scroll area.  The focus
        policy is read with it because ``Qt.WheelFocus`` is the same complaint's quieter half:
        the caret landing in a row nobody meant to edit, in a dock whose focused widget decides
        what ``Ctrl+W`` closes.
        """
        tab = self._arp()
        row = tab.row_widget("ground.size")
        slider = row.findChild(QSlider)
        field = row.findChild(QAbstractSpinBox)
        self.assertIsNotNone(slider, "the float row built no slider to aim at")
        self.assertIsNotNone(field, "the float row built no field to aim at")
        before = (int(slider.value()), float(field.value()))
        for widget in (slider, field):
            event = _send_wheel(widget, self._centre(widget), 1)
            _pump(4)
            self.assertFalse(event.isAccepted(),
                             "the %s swallowed the notch instead of passing it on"
                             % type(widget).__name__)
        self.assertEqual(before, (int(slider.value()), float(field.value())),
                         "a notch over the float row moved it")
        cell = tab.row_widget("ground.color").findChildren(QAbstractSpinBox)[2]
        was = float(cell.value())
        event = _send_wheel(cell, self._centre(cell), -1)
        _pump(4)
        self.assertFalse(event.isAccepted(), "the vector cell swallowed the notch")
        self.assertEqual(was, float(cell.value()), "a notch over the Z cell stepped it")
        combo = tab.row_widget("shadow.mode").findChild(QComboBox)
        index = combo.currentIndex()
        event = _send_wheel(combo, self._centre(combo), 1)
        _pump(4)
        self.assertFalse(event.isAccepted(), "the mode dropdown swallowed the notch")
        self.assertEqual(index, combo.currentIndex(), "a notch over the dropdown moved it")
        for label, widget in (("slider", slider), ("field", field),
                              ("cell", cell), ("combo", combo)):
            policy = int(widget.focusPolicy())
            self.assertFalse(policy & (int(Qt.WheelFocus) & ~int(Qt.StrongFocus)),
                             "the arp %s still lets the wheel move the cursor" % label)
            self.assertTrue(policy & int(Qt.StrongFocus),
                            "the arp %s lost its keyboard with the wheel bit" % label)


# ---------------------------------------------------------------------------
# duplicated control text (one visible string per control)
# ---------------------------------------------------------------------------

#: Words that say nothing about which control they belong to.  A state annotation built
#: from them ("(not reported)") is not repeating a control name, so it is filtered out of
#: the comparison instead of being special cased at every call site.
_TEXT_STOP = ("and", "are", "for", "not", "off", "on", "the", "yes", "no", "none",
              "reported", "shown")

#: Controls that print their own name on screen.  A spin box shows a number and a form row
#: label shows a field name, so neither belongs here: the defect this guards is a text
#: bearing control whose own words come back at it from a label in the same container.
#: A combo box is out for the same reason it shows a value rather than a name, and the two
#: places that echo a value back (the material detail line and the HUD channel readout) are
#: declared in :meth:`TestControlTextHygiene.test_the_value_readouts_are_declared`.
_TEXTUAL_CONTROLS = (QCheckBox, QRadioButton, QPushButton, QToolButton)


def _shown_text(widget) -> str:
    """The words ``widget`` puts on screen: a combo's current item, else its text."""
    if isinstance(widget, QComboBox):
        return widget.currentText()
    getter = getattr(widget, "text", None)
    if not callable(getter):
        return ""
    try:
        value = getter()
    except RuntimeError:
        return ""
    return value if isinstance(value, str) else ""


def _text_words(value: str) -> set:
    """The meaningful lower case words of a visible string."""
    words = set()
    for chunk in str(value or "").replace("(", " ").replace(")", " ").split():
        word = "".join(ch for ch in chunk.lower() if ch.isalnum())
        if len(word) >= 3 and word not in _TEXT_STOP:
            words.add(word)
    return words


def _echoed_control_text(root) -> List[str]:
    """Every label under ``root`` that repeats the words of the control beside it.

    A control and a state annotation are allowed to sit on one row -- the annotation is how
    the panel reports what the asset declared -- but it must add information.  So the rule
    is the strict one: the label's words have to be a subset of what the control already
    prints, which is exactly the "Two sided" checkbox carrying a "two sided" note.  Words
    outside that subset (a field name, a material name, a unit) are detail, not an echo.
    """
    findings: List[str] = []
    for control in [root] + list(root.findChildren(QWidget)):
        if not isinstance(control, _TEXTUAL_CONTROLS):
            continue
        named = _text_words(_shown_text(control))
        if not named:
            continue
        container = control.parentWidget()
        if container is None:
            continue
        for label in container.findChildren(QLabel):
            shown = _shown_text(label)
            echoed = _text_words(shown)
            if echoed and echoed <= named:
                findings.append("{0} '{1}' is repeated by the label '{2}' in {3}".format(
                    type(control).__name__, _shown_text(control), shown,
                    type(container).__name__))
    return findings


#: Widgets that put a word on screen by themselves.  A spin box shows a number, so it is
#: not here; the defect class is two visible strings that read as one line.
_TEXT_PRINTERS = (QLabel, QCheckBox, QRadioButton, QPushButton, QToolButton, QComboBox,
                  QGroupBox)


def _duplicated_row_texts(root) -> List[str]:
    """Every container that prints the same visible string twice inside itself.

    A "row" is the parent container: a form row, a box layout's host widget and a panel
    line all group their widgets under one ``QWidget``, which is the line the eye reads.
    The rule is the strict one the shading row failed -- ``Two sided`` on the check box and
    ``two sided`` on the note beside it put one string on one line twice, which reads as two
    controls -- so it is exact case-folded text equality, not a word overlap, and it needs no
    stop list: a genuine value readout ("(on)") is never the label's own words.
    """
    groups: dict = {}
    for widget in [root] + list(root.findChildren(QWidget)):
        if not isinstance(widget, _TEXT_PRINTERS) or not widget.isVisibleTo(root):
            continue
        text = _shown_text(widget).strip().casefold()
        if len(text) < 3:
            continue
        container = widget.parentWidget()
        groups.setdefault(id(container), (type(container).__name__, []))[1].append(
            (container, text, _shown_text(widget)))
    findings: List[str] = []
    for _name, entries in groups.values():
        seen: dict = {}
        for container, folded, original in entries:
            seen.setdefault(folded, []).append(original)
        for folded, printed in seen.items():
            if len(printed) > 1:
                findings.append("{0} prints '{1}' {2} times: {3}".format(
                    type(container).__name__, printed[0], len(printed),
                    " | ".join(repr(item) for item in printed)))
    return findings


def _visible_printers(root) -> List:
    """``(left, top, right, bottom, shown text)`` for every printer root paints on screen."""
    out = []
    for widget in [root] + list(root.findChildren(QWidget)):
        if not isinstance(widget, _TEXT_PRINTERS) or not widget.isVisibleTo(root):
            continue
        text = _shown_text(widget).strip()
        if len(text) < 3:
            continue
        size = widget.size()
        try:
            corner = widget.mapTo(root, QPoint(0, 0))
        except RuntimeError:
            continue
        out.append((float(corner.x()), float(corner.y()),
                    float(corner.x()) + float(size.width()),
                    float(corner.y()) + float(size.height()), text))
    return out


def _duplicated_band_texts(root) -> List[str]:
    """Every horizontal band in which one string is painted by two widgets.

    The geometric reading of the same rule as :func:`_duplicated_row_texts`.  That one asks Qt
    who owns the widget; this one asks where the pixels land, because a form can parent a label
    and its readout differently and still draw them on one line, which is exactly what
    ``31_09_material_editor.png`` showed.  Two printers share a band when their rectangles
    overlap vertically by at least half the shorter one, so a row is a row the way the eye reads
    it, not the way the widget tree is nested.
    """
    printers = _visible_printers(root)
    bands: List[list] = []
    for left, top, right, bottom, text in sorted(printers, key=lambda row: (row[1], row[0])):
        height = max(1.0, bottom - top)
        placed = False
        for band in bands:
            overlap = min(bottom, band[3]) - max(top, band[1])
            if overlap >= 0.5 * min(height, band[3] - band[1]):
                band[0] = min(band[0], left)
                band[1] = min(band[1], top)
                band[2] = max(band[2], right)
                band[3] = max(band[3], bottom)
                band[4].append(text)
                placed = True
                break
        if not placed:
            bands.append([left, top, right, bottom, [text]])
    findings: List[str] = []
    for band in bands:
        seen: dict = {}
        for text in band[4]:
            seen.setdefault(text.casefold(), []).append(text)
        for folded, printed in seen.items():
            if len(printed) > 1:
                findings.append("y=%.0f prints %s" % (
                    band[1], " | ".join(repr(item) for item in printed)))
    return findings


def _repeated_item_words(list_widget) -> List[str]:
    """Item rows whose own text says the same word twice, or spells out a check state.

    Written for the retired ``RepresentationPicker``, which drew the bool column as the item's
    check indicator so the row text carried the name only.  A word repeated inside one item
    ("alpha  alpha") is the same defect one level down -- the row prints its label twice -- and
    a state word in the text of a checkable item ("visible", "hidden") restates what the
    indicator already says.  The outliner applies the same two rules to the column strings it
    composes, and the positive control below keeps this helper from passing because nothing is
    ever compared.
    """
    findings: List[str] = []
    for row in range(list_widget.count()):
        item = list_widget.item(row)
        if item is None:
            continue
        text = str(item.text() or "")
        words: List[str] = []
        for chunk in text.replace("(", " ").replace(")", " ").split():
            word = "".join(ch for ch in chunk.lower() if ch.isalnum())
            if len(word) >= 3:
                words.append(word)
        doubled = sorted({word for word in words if words.count(word) > 1})
        if doubled:
            findings.append("row {0} '{1}' repeats {2}".format(row, text, doubled))
        if item.flags() & Qt.ItemIsUserCheckable:
            spelled = [word for word in words if word in _CHECK_STATE_WORDS]
            if spelled:
                findings.append("row {0} '{1}' writes the checked state {2} in text"
                                .format(row, text, spelled))
    return findings


#: Words a check indicator already conveys, so a checkable row must not print them.
_CHECK_STATE_WORDS = ("visible", "hidden", "checked", "unchecked", "enabled",
                      "disabled", "shown")


def _outline_row_words(model) -> List[str]:
    """Outliner rows that repeat a word across their columns, or spell out the eye state.

    The outliner composes its column strings in the model and paints them through a delegate, so
    there is no item widget for :func:`_repeated_item_words` to read -- this is the same two rules
    on the only source they can be checked against.  The duplicate rule is limited to what the
    row actually draws, because the tooltip is a paragraph and repeats its own unit words by
    design ("triangles 0 own, 0 in subtree  voxels 0 own").

    Ruling 10.42 left the row two texts: the name and the subtree count.  A third would be the
    same defect this helper was written to catch.
    """
    findings: List[str] = []
    for row in range(model.rows):
        drawn = " ".join((model.name(row), model.count(row)))
        words: List[str] = []
        for chunk in drawn.replace("(", " ").replace(")", " ").split():
            word = "".join(ch for ch in chunk.lower() if ch.isalnum())
            if len(word) >= 3:
                words.append(word)
        doubled = sorted({word for word in words if words.count(word) > 1})
        if doubled:
            findings.append("row {0} '{1}' repeats {2}".format(row, drawn, doubled))
        spoken = words + ["".join(ch for ch in chunk.lower() if ch.isalnum())
                          for chunk in model.tooltip(row).split()]
        spelled = sorted({word for word in spoken if word in _CHECK_STATE_WORDS})
        if spelled:
            findings.append("row {0} writes the toggle state {1} in text"
                            .format(row, spelled))
    return findings


class TestControlTextHygiene(unittest.TestCase):
    """No control in the ui is shown twice: the sweep the shading row failed.

    ``31_09_material_editor.png`` rendered ``Two sided`` twice on one row -- the checkbox
    text and the state word beside it -- which reads as two controls and tells the user
    nothing the tick box does not.  The fix keeps one visible string, pins the accessible
    name so a wording change cannot move it, and this class keeps the whole panel set from
    growing the same shape again.
    """

    def setUp(self):
        self.app = _app()
        self.widgets: List = []

    def tearDown(self):
        _pump()
        for widget in self.widgets:
            _destroy(widget)
        self.widgets = []

    def _material_panel(self, controller=None):
        tab = MaterialEditorTab(controller=controller or FakeController(9,
                                                                       materials=2))
        self.widgets.append(tab)
        tab.resize(700, 400)
        tab.show()
        _pump()
        tab.refresh()
        _pump()
        tab.select_material(0)
        _pump()
        return tab

    def _viewport_panel(self):
        """A viewport with its HUD built and filled, which is where the switches live."""
        tab = ViewportTab()
        self.widgets.append(tab)
        tab.set_controller(FakeController(9, materials=2))
        tab.resize(700, 400)
        tab.show()
        _pump(2)
        tab.controls.set_backends(["wgpu", "cpu"], "wgpu")
        tab.controls.set_channels(["vertex_normal", "subsurface_color"], "vertex_normal")
        tab.controls.set_layers(["normals", "voxels"], {"normals": True})
        tab.overlay.set_channel("vertex_normal")
        tab.overlay.set_frame_ms(1.5)
        tab.overlay.set_item_count(4)
        _pump()
        return tab

    def _hierarchy_panel(self):
        tab = HierarchyOutlineTab(controller=FakeController(24))
        self.widgets.append(tab)
        tab.resize(700, 400)
        tab.show()
        _pump(2)
        tab.set_selected_nodes([0])
        _pump()
        return tab

    def test_no_label_repeats_the_words_of_the_control_beside_it(self):
        panels = (("material editor", self._material_panel()),
                  ("viewport hud", self._viewport_panel()),
                  ("hierarchy panel", self._hierarchy_panel()))
        for name, panel in panels:
            with self.subTest(panel=name):
                self.assertEqual(_echoed_control_text(panel), [])

    def test_no_label_repeats_a_control_inside_the_window(self):
        """The same sweep over the shell, so dock titles and menu rows are covered."""
        settings = _fresh_settings()
        window = MainWindow(controller=FakeController(24, materials=2),
                            settings=settings, restore_layout=False)
        self.widgets.append(window)
        window.resize(1280, 800)
        window.show()
        for kind, title in (("hierarchy", "Hierarchy"), ("material", "Materials")):
            window.add_tab(kind, title)
        _pump(2)
        self.assertEqual(window.docks.count(), 3, window.tab_titles())
        self.assertEqual(_echoed_control_text(window), [])
        # A dock title is the panel's name; nothing inside it may print that name back as
        # a state.  Checked against the titles rather than a hardcoded list, because the
        # titles are what the View menu and the saved layout use.
        for panel in window.docks.panels():
            title = panel.title_text()
            named = _text_words(title)
            if not named:
                continue
            content = panel.widget()
            for label in content.findChildren(QLabel):
                echoed = _text_words(_shown_text(label))
                with self.subTest(dock=title, label=_shown_text(label)):
                    self.assertFalse(echoed and echoed <= named,
                                     "panel echoes its own dock title")

    def test_the_shading_row_prints_the_flag_name_once(self):
        """The row from the acceptance shot: one string, and the a11y name pinned."""
        tab = self._material_panel()
        check = tab.two_sided_check
        self.assertEqual(check.text(), "Two sided")
        # Stable across the wording change below and any future one: what a screen reader
        # announces is declared, not inherited from whatever the state note says.
        self.assertEqual(check.accessibleName(), "Two sided")
        self.assertTrue(check.isEnabled())
        for wanted in (True, False):
            self.assertTrue(tab.set_double_sided(0, wanted))
            self.assertTrue(tab.select_material(0))
            note = tab.two_sided_label.text()
            with self.subTest(state=wanted):
                self.assertEqual(wanted, tab.double_sided(0))
                self.assertNotIn("sided", note.lower(), note)
                printed = " ".join((check.text(), note)).lower().split()
                self.assertEqual(printed.count("sided"), 1, printed)
                self.assertIn(note, ("(on)", "(off)"), note)

    def test_a_flag_the_asset_never_declared_stays_readable(self):
        """The unknown state keeps its own words and still prints the name once."""
        tab = self._material_panel(controller=_SilentMaterialController())
        self.assertFalse(tab.two_sided_check.isEnabled())
        self.assertIn("not reported", tab.two_sided_label.text().lower())
        self.assertEqual(_echoed_control_text(tab), [])

    def test_no_row_prints_the_same_words_twice(self):
        """Row scoped: every label a panel creates appears exactly once in its row.

        :func:`_echoed_control_text` compares a label against the control beside it, which
        is the wording a state annotation may share.  This sweep is the mechanical half the
        acceptance shot failed, and it runs on two views of "one row":
        :func:`_duplicated_row_texts` asks Qt which container owns each printer, and
        :func:`_duplicated_band_texts` asks where the pixels land.  A duplicate only has to
        survive one reading to be on the screen, so both have to be clean -- the form rows,
        the button rows and the header row of the material editor, and the toolbar rows of the
        outliner, which is the panel that grew a tool strip in place of the retired graph.
        """
        controller = FakeController(12, materials=2)
        # The two panels the ruling names.  The HUD sweep is already covered by
        # :meth:`test_no_label_repeats_the_words_of_the_control_beside_it`, and building it
        # again here would spend UI tier seconds on a second fixture set.
        panels = (("material editor", self._material_panel(controller=controller)),
                  ("hierarchy outliner", self._hierarchy_panel()))
        for name, panel in panels:
            with self.subTest(panel=name):
                self.assertEqual(_duplicated_row_texts(panel)
                                 + _duplicated_band_texts(panel), [])

    def test_the_band_sweep_fires_on_the_shape_it_is_written_for(self):
        """Positive control for the geometric half, so it cannot pass by being blind.

        Two strings printed at the same height in different containers: the parent grouped
        sweep cannot see it, and the band sweep must.
        """
        panel = self._material_panel()
        before = _duplicated_band_texts(panel)
        first = QLabel("Two sided", panel)
        first.move(8, 24)
        first.resize(120, 18)
        second = QLabel("Two sided", panel)
        second.move(160, 30)
        second.resize(120, 18)
        for widget in (first, second):
            widget.show()
            self.widgets.append(widget)
        _pump()
        after = _duplicated_band_texts(panel)
        self.assertEqual(before, [])
        self.assertGreater(len(after), len(before),
                           "a duplicated string drawn on one band was not reported")
        self.assertTrue(any("Two sided" in item for item in after), after)

    def test_the_outline_rows_print_their_words_once(self):
        """The outliner's row text, on the two rules the retired picker was written for.

        The delegate paints the columns, so there is no ``QListWidgetItem`` to read and the
        sweeps above cannot see a row at all: the strings have to come from the model, which is
        the only place they are made.  Rule one is the word count -- a row that says ``branch``
        twice has a label and a value sharing one word.  Rule two is the state word: the eye
        glyph already carries drawn/undrawn, so no column and no tooltip may spell it out.
        """
        tab = self._hierarchy_panel()
        model = tab.view.model
        self.assertGreater(model.rows, 6, "the outline built no rows")
        self.assertEqual(_outline_row_words(model), [])
        # The sweep has to be able to fail, or it is decoration: break one rule at a time and
        # read the report back through the same call.
        model._name[3] = "#3 branch branch"
        doubled = _outline_row_words(model)
        self.assertTrue([item for item in doubled if "repeats" in item], doubled)
        model._name[3] = "#3 branch"
        self.assertEqual(_outline_row_words(model), [])
        # Rule two on the text the row actually draws.  The badge and the material tag left the
        # row with ruling 10.42, so injecting into them would no longer be a real violation --
        # the count column is what a state word could come back in.
        keep = model._detail[4]
        model._detail[4] = "n1 visible"
        self.assertTrue([item for item in _outline_row_words(model) if "toggle state" in item],
                        _outline_row_words(model))
        model._detail[4] = keep
        self.assertEqual(_outline_row_words(model), [])

    def test_the_row_sweep_fires_on_the_shape_it_is_written_for(self):
        """A positive control: a duplicated row label has to be reported.

        Without this the sweep could pass because nothing on screen is ever compared, which
        is how ``31_09_material_editor.png`` reached a review.  The first host is the shipped
        wording, the second is the replacement, and the third says a distinct field name is
        not a duplicate.
        """
        host = QWidget()
        self.widgets.append(host)
        row = QWidget(host)
        layout = QHBoxLayout(row)
        QCheckBox("Two sided", row)
        note = QLabel("two sided", row)
        row.show()
        host.show()
        _pump()
        self.assertEqual(len(_duplicated_row_texts(host)), 1,
                         _duplicated_row_texts(host))
        note.setText("(on)")
        self.assertEqual(_duplicated_row_texts(host), [])
        QLabel("Shading", row)
        self.assertEqual(_duplicated_row_texts(host), [])
        # And the item sweep needs the same proof: a repeated word and a spelled out state
        # both fire, a plain name does not.
        list_widget = QListWidget()
        self.widgets.append(list_widget)
        plain = QListWidgetItem("node 12 dense mesh", list_widget)
        plain.setFlags(plain.flags() | Qt.ItemIsUserCheckable)
        self.assertEqual(_repeated_item_words(list_widget), [])
        plain.setText("node 12 dense dense")
        self.assertTrue(_repeated_item_words(list_widget))
        plain.setText("node 12 dense mesh")
        state = QListWidgetItem("node 13 voxel visible", list_widget)
        state.setFlags(state.flags() | Qt.ItemIsUserCheckable)
        self.assertTrue(_repeated_item_words(list_widget),
                        _repeated_item_words(list_widget))

    def test_the_sweep_fires_on_the_shape_it_is_written_for(self):
        """A positive control, so the sweep cannot pass by being blind.

        The first assertion is the wording that shipped in ``31_09_material_editor.png``;
        the second is what replaced it.  A guard that reports nothing either way is worth
        nothing, so this pins the difference.
        """
        host = QWidget()
        self.widgets.append(host)
        box = QCheckBox("Two sided", host)
        echo = QLabel("two sided", host)
        findings = _echoed_control_text(host)
        self.assertEqual(len(findings), 1, findings)
        self.assertIn("Two sided", findings[0])
        echo.setText("(on)")
        self.assertEqual(_echoed_control_text(host), [])
        # A field name beside a control is detail, not an echo: it says what the row is.
        QCheckBox("Alpha Clip", host)
        echo.setText("Shading")
        self.assertEqual(_echoed_control_text(host), [])

    def test_the_value_readouts_are_declared(self):
        """Where one value is on screen twice, the reason is written down and asserted.

        Two places show a word that a picker also shows, and both are the panel reporting
        the authoritative value rather than restating a control name, which is what keeps
        them out of :func:`_echoed_control_text`:

        * the material picker's item tooltip carries the name the table holds -- the full
          path, which an entry abbreviated to ``index  shortname`` cannot show.  It used to
          be spelled out again on a selectable line under the list; ruling 10.52 took that
          line away, so the entry's own tooltip is the readout and the name is on screen
          exactly once;
        * the HUD prints the active channel, because section 4.3 puts a channel readout in
          the top right corner, while the combo is the way that channel gets changed.
        """
        tab = self._material_panel(controller=_SilentMaterialController())
        name = str(tab.materials()[0]["name"])
        self.assertTrue(name)
        self.assertEqual(tab.material_combo.itemData(0, Qt.ToolTipRole), name)
        self.assertFalse([label for label in tab.findChildren(QLabel)
                          if label.text() == name],
                         "a second line prints the material name again")
        hud = self._viewport_panel()
        # The row selects the id and prints its Title Case name, so the readback is the item's
        # data -- what the controller is switched with -- not the painted label.
        self.assertEqual(hud.channel(), hud.channel_combo.currentData())
        self.assertIn("CHANNEL", hud.overlay.status_text())
        self.assertIn(hud.channel(), hud.overlay.status_text())


# ---------------------------------------------------------------------------
# integration inside the window
# ---------------------------------------------------------------------------

class _EventSource(object):
    """The smallest controller the bridge's forwarding half can be read against."""

    def __init__(self):
        self.listeners = []

    def add_listener(self, callback):
        self.listeners.append(callback)

    def emit(self, event, payload=None):
        for callback in list(self.listeners):
            callback(event, payload if payload is not None else {})


class TestSelectionForwarding(unittest.TestCase):
    """Ruling 10.77: the bridge forwards one channel, and forwards it whole.

    The controller broadcasts every event name it has; the UI's door is the selection channel,
    which is one name -- ``facade.SELECTION_EVENT`` -- and every verb that moves the band publishes
    under it, ``pick`` included now that a pick can reach a new row.  A second name on this list
    would mean the whitelist and the events had started to disagree, which is how the outliner
    would come to miss a change it was being told about.
    """

    def setUp(self):
        self.app = _app()
        self.source = _EventSource()
        self.bridge = ControllerBridge(self.source)
        self.seen = []
        self.bridge.add_selection_listener(self.seen.append)

    def test_the_selection_event_reaches_a_listener_as_integers(self):
        self.source.emit(SELECTION_EVENT, {"selected": ["3", 4]})
        self.assertEqual(self.seen, [[3, 4]], self.seen)

    def test_another_event_name_reaches_nobody(self):
        for event, payload in (("pick", {"node": 3, "representation_index": 9}),
                               ("loaded", {"path": "x.atree"}),
                               ("camera", {"action": "fit"}),
                               ("material", {"index": 0})):
            self.source.emit(event, payload)
        self.assertEqual(self.seen, [], "a non selection event reached the selection channel")

    def test_the_channel_is_one_name_not_a_list_to_grow(self):
        """A whitelist that names the events keeps the UI and the CLI from drifting apart.

        ``tests/test_cli_end_to_end.py`` compares this literal with the events a real pick
        publishes; here the same name is what a listener is registered under -- once, so one
        change answers one callback.
        """
        self.assertEqual(SELECTION_EVENT, "selection")
        self.source.emit(SELECTION_EVENT, {"selected": [1]})
        self.assertEqual(self.seen, [[1]], "the listener was registered more than once")
        self.assertEqual(len(self.source.listeners), 1, self.source.listeners)
        self.bridge.add_selection_listener(self.seen.append)
        self.assertEqual(len(self.source.listeners), 1, "a repeat subscribe doubled the channel")


class TestWindowWiring(unittest.TestCase):
    def setUp(self):
        self.app = _app()
        self.settings = _fresh_settings()
        self.controller = FakeController(21)
        self.renderer = FakeRenderer()
        self.window = MainWindow(controller=self.controller,
                                 settings=self.settings, restore_layout=False)
        self.window.set_renderer(self.renderer)
        _load(self.window, "C:/data/Tree_Yoshino_Cherry_01_D.atree")
        self.window.resize(1280, 800)
        self.window.show()
        _pump(10)

    def tearDown(self):
        self.window.dispose()
        self.settings.clear()
        self.settings.sync()
        _pump()
        _destroy(self.window)

    def test_the_default_arrangement_puts_the_tree_beside_the_viewport(self):
        """Ruling 10.42: viewport left, outliner and materials tabified right, tree raised.

        A fresh window used to build the hierarchy on the same side as the viewport and behind
        the material editor, so the panel a user is told to read was neither visible nor one
        click away -- the presentation complaint at the level of the window itself.
        """
        docks = self.window.docks
        tabs = self.window._tabs
        for kind in ("viewport", "hierarchy", "material"):
            self.assertIn(kind, tabs, list(tabs))
            panel = docks.panel(tabs[kind])
            self.assertIsNotNone(panel, kind)
            self.assertTrue(panel.isVisibleTo(self.window), kind)
        for kind, area in (("viewport", Qt.LeftDockWidgetArea),
                           ("hierarchy", Qt.RightDockWidgetArea),
                           ("material", Qt.RightDockWidgetArea)):
            self.assertEqual(self.window.dockWidgetArea(docks.panel(tabs[kind])), area, kind)
        right = [p for p in docks.panels()
                 if self.window.dockWidgetArea(p) == Qt.RightDockWidgetArea]
        self.assertEqual(len(right), 2, [p.title_text() for p in right])
        bar = self.window.findChild(QTabBar)
        self.assertIsNotNone(bar, "tabified docks built no tab strip")
        self.assertEqual(bar.count(), 2, bar.count())
        self.assertEqual(sorted(bar.tabText(i) for i in range(bar.count())),
                         ["Hierarchy Outliner", "Material Editor"])
        self.assertEqual(bar.tabText(bar.currentIndex()), "Hierarchy Outliner",
                         "a fresh load showed the texture table, not the tree")
        self.window.resize(1280, 800)
        # Wall clock, not a pump: the arrangement was balanced against the window the tabs
        # arrived in, and this fixture resizes it afterwards, so the shares are only true of
        # 1280 once the backstop pass has re-asked them against the size the window has now.
        # (Ruling 10.68 put the first ask inside the call; this wait is about the resize.)
        _settle(SETTLE_MS + 40, 6)
        self.assertLess(docks.panel(tabs["viewport"]).geometry().right(),
                        docks.panel(tabs["hierarchy"]).geometry().left(),
                        "the viewport is not on the left of the tree")
        # The tree gets the width the arrangement promises it, not a strip.
        outline = self.window.hierarchy_tab()
        self.assertGreaterEqual(outline.view.width(), row_minimum(4),
                                "the outliner is too narrow to read at the default layout")
        # And the frame gets VIEWPORT_RATIO times the column (ruling 10.55), which the pair is
        # measured to after the backstop re-asked it here.  The request is what is pinned exactly;
        # the widgets are pinned to be wider than the column and off the equal split, because a
        # window resized out from under its arrangement is Qt's redistribution to reckon with.
        frame = docks.panel(tabs["viewport"])
        column = docks.panel(tabs["hierarchy"])
        wanted = docks._frame_shares([frame, column], self.window.width())
        self.assertEqual(wanted[0] + wanted[1], self.window.width(), wanted)
        self.assertGreater(wanted[0], wanted[1], wanted)
        self.assertGreater(frame.width(), column.width(),
                           "%dx%d beside %dx%d" % (frame.width(), frame.height(),
                                                   column.width(), column.height()))
        self.assertGreaterEqual(column.width(), MIN_COLUMN_W, column.size())
        # Raising the materials instead keeps the tree mounted behind the tab bar.
        docks.raise_tab(tabs["material"])
        _pump(4)
        self.assertEqual(bar.tabText(bar.currentIndex()), "Material Editor")
        self.assertIn(tabs["hierarchy"], docks.tab_ids())

    def test_the_shares_are_honoured_in_a_narrow_window(self):
        """Ruling 10.68's replay, at a width the default ratio does not fit into.

        The promise the arrangement makes is about the shape of the pair, so it has to survive the
        window being taken 1280 -> 900 -> 1280.  It did not: the ask was built from a cardinal that
        counted panels nobody was looking at, and the column was asked for :data:`MIN_COLUMN_W` px
        when the outliner's own toolbar refuses to fold below 436, so every pass re-asked a number
        Qt answered by shaving both members and the pair stayed at ``[471,584]`` forever.  The gate
        is the read back agreeing with the ask at each width -- and the ask being the room the group
        has, not a ceiling this file invents for it.
        """
        docks = self.window.docks
        tabs = self.window._tabs
        frame = docks.panel(tabs["viewport"])
        column = docks.panel(tabs["hierarchy"])
        self.window.resize(900, 800)
        _settle(SETTLE_MS + 60, 8)
        self.assertEqual(_unconverged(docks), [], self._widths(docks))
        self.assertLessEqual(frame.width() + column.width(), 900 + 2 * BALANCE_SLACK_PX,
                             self._widths(docks))
        self.assertGreater(frame.width(), column.width(), self._widths(docks))
        self.window.resize(1280, 800)
        _settle(SETTLE_MS + 60, 8)
        self.assertEqual(_unconverged(docks), [], self._widths(docks))
        side = docks._group_side([frame, column], Qt.Horizontal)
        self.assertLessEqual(side, 1280, self._widths(docks))
        asked = docks._wanted_shares([frame, column], side, Qt.Horizontal, docks._frame_shares)
        for panel, want in zip((frame, column), asked):
            self.assertLessEqual(abs(panel.width() - want), BALANCE_SLACK_PX,
                                 "asked {0}, got {1}: {2}".format(
                                     asked, self._widths(docks), side))
        self.assertGreater(column.width(), MIN_COLUMN_W - 1, self._widths(docks))

    @staticmethod
    def _widths(docks) -> List[tuple]:
        return [(p.tab_id, p.width(), p.isVisible()) for p in docks.panels()]

    @staticmethod
    def _drop(window) -> None:
        window.dispose()
        _pump()
        _destroy(window)

    def test_a_restored_session_still_opens_on_the_outliner(self):
        """CONTRACT.md 10.44: a load shows the tree, whatever the last session left raised.

        The persisted arrangement is applied after the panels are mounted, so it carried the tab the
        previous window closed on as well: the texture table sat in front of the tree the user had
        just loaded an asset to read.  The raise belongs at the end of the load, and everything the
        state is *for* -- three panels, two of them tabified on the right, the frame on the left --
        has to come back untouched.
        """
        docks = self.window.docks
        docks.raise_tab(self.window._tabs["material"])
        _pump(6)
        raised = _live_tab_bar(self.window)
        self.assertEqual(raised.tabText(raised.currentIndex()), "Material Editor")
        docks.persist()
        self.assertIn("dock/state", self.settings.allKeys())
        second = MainWindow(controller=FakeController(21), settings=self.settings,
                            restore_layout=True)
        self.addCleanup(self._drop, second)
        second.set_renderer(FakeRenderer())
        second.resize(1280, 800)
        second.show()
        _load(second, "C:/data/Tree_Yoshino_Cherry_01_D.atree")
        _settle(60, 8)
        bar = _live_tab_bar(second)
        self.assertEqual(bar.tabText(bar.currentIndex()), "Hierarchy Outliner",
                         [bar.tabText(i) for i in range(bar.count())])
        self.assertEqual(second.docks.active_tab(), second._tabs["hierarchy"])
        mounted = [p.tab_id for p in second.docks.panels() if p.geometry().x() >= 0]
        self.assertIn(second._tabs["hierarchy"], mounted, mounted)
        self.assertNotIn(second._tabs["material"], mounted, mounted)
        # The restored arrangement itself.
        for kind in ("viewport", "hierarchy", "material"):
            self.assertIn(kind, second._tabs, kind)
            self.assertTrue(second.docks.panel(second._tabs[kind]).isVisibleTo(second), kind)
        right = [p for p in second.docks.panels()
                 if second.dockWidgetArea(p) == Qt.RightDockWidgetArea]
        self.assertEqual(len(right), 2, [p.tab_id for p in right])
        self.assertEqual(second.dockWidgetArea(second.docks.panel(second._tabs["viewport"])),
                         Qt.LeftDockWidgetArea)

    def test_a_panel_the_user_put_away_stays_away_after_a_restart(self):
        """The archive is a preference, and two startup routes voted against it.

        :meth:`DockManager.add_tab` flushed the arrangement it was building, so by the time
        :meth:`DockManager.restore` read the store it held "everything a fresh window shows" and the
        hide was gone before anything could apply it; and the raise at the end of startup treated a
        panel the person put away like a tab they merely switched off, because
        :meth:`DockManager.raise_tab` *is* a visibility route -- it un-hid the outliner and wrote
        that back as the new preference.  The raise stays for the case it was asked for: a session
        that left the tree merely unraised still opens on it.  Both halves are pinned, because
        either one alone re-creates the complaint.
        """
        docks = self.window.docks
        tab_id = self.window._tabs["hierarchy"]
        docks.set_tab_visible(tab_id, False)
        _pump(6)
        docks.persist()
        self.assertNotIn(tab_id, list(self.settings.value("dock/visible") or []),
                         "the hide was never written, so this restart proves nothing")
        second = MainWindow(controller=FakeController(21), settings=self.settings,
                            restore_layout=True)
        self.addCleanup(self._drop, second)
        second.set_renderer(FakeRenderer())
        second.resize(1280, 800)
        second.show()
        _load(second, "C:/data/Tree_Yoshino_Cherry_01_D.atree")
        _settle(60, 8)
        self.assertTrue(second.docks.is_hidden(tab_id),
                        "startup revived a panel the user put away")
        self.assertFalse(second.docks.panel(tab_id).isVisible(),
                         [p.tab_id for p in second.docks.panels()
                          if p.isVisibleTo(second)])
        self.assertNotIn(tab_id, list(self.settings.value("dock/visible") or []),
                         "the revived panel was re-solidified as shown")
        # Asking for it is still the way back, and it is a preference change like any other.
        self.assertTrue(second.focus_outline())
        _pump(6)
        self.assertTrue(second.docks.panel(tab_id).isVisibleTo(second))
        self.assertFalse(second.docks.is_hidden(tab_id))
        self.assertIn(tab_id, list(self.settings.value("dock/visible") or []))

    def test_the_title_bar_button_puts_the_outliner_away_without_losing_it(self):
        """Hiding is a window gesture, so the tree keeps its folds, its text and its cursor.

        The renderer release CONTRACT 9.2 asks for belongs to ``close_tab`` (and Ctrl+W), which
        :class:`TestTabDisposal` pins; this is the other half of that split.
        """
        docks = self.window.docks
        tab_id = self.window._tabs["hierarchy"]
        outline = self.window.hierarchy_tab()
        outline.view.expand_all()
        outline.view.set_selected_nodes([4])
        outline.search.setText("leaf")
        _pump(4)
        opened = list(outline.view.open_nodes())
        picked = list(outline.selected_nodes())
        self.assertTrue(opened and picked)

        hidden = []
        docks.tab_hidden.connect(hidden.append)
        docks.panel(tab_id).close()
        _pump(6)
        self.assertEqual(hidden, [tab_id], hidden)
        self.assertIn(tab_id, docks.tab_ids(), "the X destroyed the panel")
        self.assertFalse(docks.panel(tab_id).isVisible())
        # Asking for the outliner returns the same widget, not a rebuilt one.
        self.assertTrue(self.window.focus_outline())
        _pump(6)
        self.assertIs(self.window.hierarchy_tab(), outline)
        self.assertTrue(docks.panel(tab_id).isVisible())
        self.assertEqual(outline.view.open_nodes(), opened, "putting the panel away folded it")
        self.assertEqual(outline.selected_nodes(), picked, "or lost the selection")
        self.assertEqual(outline.search.text(), "leaf", "or the search text")
        # A load after the hide still finds the tree it is supposed to describe.
        _load(self.window, "C:/data/Tree_Yoshino_Cherry_01_D.atree")
        _pump(8)
        self.assertTrue(docks.panel(tab_id).isVisible(),
                        "a load left the hierarchy hidden behind a panel nobody raised")

    def test_the_frame_is_empty_and_stays_empty_after_a_load(self):
        """The user's ruling, at window level: a loaded asset draws nothing until asked.

        No hint line takes the space either -- an empty viewport with a sentence in it is still
        a viewport that is not showing the thing the user loaded.
        """
        self.assertEqual(self.window.viewport_tab().render_items(), [])
        self.assertEqual(self.controller.drawn_nodes(), [])
        self.assertEqual(self.window.hierarchy_tab().scene_stats()["drawn"], 0)
        _pump(6)
        self.assertEqual(self.window.viewport_tab().render_items(), [],
                         "the window drew something on its own after the load")
        # And the keyboard of a loaded asset belongs to the tree, so the next keystroke is a
        # row command.  This is a real second load, not a hand-called refresh: the focus only
        # moves along the path a user takes, and ``show`` after a load hands it to the viewport.
        _load(self.window, "C:/data/Tree_Yoshino_Cherry_01_B.atree")
        _pump(6)
        self.assertTrue(self.window.hierarchy_tab().view.hasFocus(),
                        "after a load the keyboard still belonged to nothing")

    def test_the_outliner_frame_follows_the_draw_set(self):
        """The window-level half of ruling 10.42: selecting is not drawing.

        Raise the viewport first: the idle pump is gated on visibility, so a frame is only
        produced for a view somebody can see.  Raising the panel is what the user does, and it
        is the documented way (``add_tab`` of an open kind).
        """
        outline = self.window.hierarchy_tab().view
        self.window.add_tab("viewport")
        outline.set_selected_nodes([8])
        _pump()
        self.assertEqual(self.window.selected_nodes, [8])
        self.assertEqual(self.window.viewport_tab().render_items(), [],
                         "a click put geometry on the frame")
        self.window.hierarchy_tab().draw_selection()
        _pump()
        items = self.window.viewport_tab().render_items()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0][0], 8)
        # The renderer saw a frame request after the draw.  Frames come from the
        # idle pump, so this waits one real pump interval rather than pretending
        # processEvents is a clock: a hidden viewport is not handed GPU time, and a
        # visible one only draws once the interval has actually expired.
        _settle(60.0)
        self.assertGreater(self.renderer.render_count, 0,
                           self.window.viewport_tab().snapshot())

    def test_drawing_several_nodes_yields_one_item_per_node(self):
        outline = self.window.hierarchy_tab().view
        self.window.add_tab("viewport")
        outline.set_selected_nodes([8, 9, 10, 1])
        _pump()
        self.window.hierarchy_tab().draw_selection()
        _pump()
        nodes = sorted(node for node, _c, _k in self.window.viewport_tab().render_items())
        self.assertEqual(nodes, [1, 8, 9, 10])
        # The cursor moving on does not empty the frame the user just filled.
        outline.set_selected_nodes([1])
        _pump()
        self.assertEqual(sorted(node for node, _c, _k in
                                self.window.viewport_tab().render_items()), [1, 8, 9, 10])

    def test_a_drawn_rows_representation_reaches_the_frame(self):
        """The representation switch is a submenu now and still answers for what is drawn.

        The retired panel was a second widget holding a second copy of the rule; the menu asks
        the session through the same facade door, so the observable is unchanged: the node keeps
        its row, the representation and the kind both move.
        """
        outline = self.window.hierarchy_tab().view
        self.window.add_tab("viewport")
        outline.set_selected_nodes([8])
        _pump()
        self.window.hierarchy_tab().draw_selection()
        _pump()
        row = outline.model.row_of_node(8)
        self.assertGreaterEqual(row, 0)
        reps = self.controller.representations(8)
        before = self.window.viewport_tab().render_items()[0]
        other = [rep for rep in reps if int(rep.get("representation_index", -1)) != before[1]]
        self.assertTrue(other, "the asset offers no second representation: %r" % (reps,))
        reply = outline.choose_representation(row, other[0]["representation_index"])
        self.assertFalse(reply["refusal"], reply)
        _pump()
        after = self.window.viewport_tab().render_items()[0]
        self.assertEqual(after[0], 8)
        self.assertNotEqual(after[1], before[1])
        self.assertEqual(after[2], other[0]["kind"])

    def test_undrawing_a_node_removes_its_item(self):
        """The pair switch went with the picker; the draw door reaches the same list.

        What the contract keeps is the shape, not the control: one item per drawn node, and an
        undrawn node leaves the frame instead of being drawn transparently (10.42).
        """
        outline = self.window.hierarchy_tab().view
        self.window.add_tab("viewport")
        outline.set_selected_nodes([8, 9])
        _pump()
        self.window.hierarchy_tab().draw_selection()
        _pump()
        self.assertEqual(len(self.window.viewport_tab().render_items()), 2)
        reply = outline.set_draw([outline.model.row_of_node(8)], False)
        self.assertFalse(reply["refusal"], reply)
        _pump()
        remaining = self.window.viewport_tab().render_items()
        self.assertEqual([node for node, _c, _k in remaining], [9])
        self.assertEqual(self.window.selected_nodes, [8, 9],
                         "undrawing moved the user's place in the tree")

    def test_the_outliner_is_the_only_hierarchy_host(self):
        tab = self.window.hierarchy_tab()
        self.assertIs(tab, self.window.outline_tab())
        self.assertIs(tab.view.model, tab.view._model)
        # Nothing of the retired pair is reachable from the shell any more.
        self.assertFalse(hasattr(self.window, "picker"))
        self.assertFalse(hasattr(tab, "graph"))
        self.assertFalse(hasattr(tab, "picker_widget"))
        # Only the three contract tab kinds are registered.
        kinds = set(t.split(":", 1)[0] for t in self.window.tab_ids())
        self.assertTrue(kinds.issubset({"hierarchy", "viewport", "material"}), kinds)

    def test_snapshot_is_json_friendly(self):
        import json
        self.window.set_selected_nodes([8, 9])
        _pump()
        self.window.set_layout_mode("grid")
        _pump()
        blob = json.dumps(self.window.snapshot(), sort_keys=True)
        self.assertIn("hierarchy", blob.lower())
        self.assertTrue(_is_ascii(blob))

    def test_set_controller_rebinds_tabs(self):
        replacement = FakeController(9)
        self.window.set_controller(replacement)
        _pump()
        self.assertIs(self.window.controller, replacement)
        self.assertEqual(self.window.hierarchy_tab().scene_stats()["rows"], 9)
        # The swap reloads the same path through the background route, so the report is
        # about the new session and has left the loading state, not a half one.
        state = self.window.load_state()
        self.assertEqual(state.get("phase"), "ready", state)
        self.assertEqual(state.get("mode"), "async", state)
        self.assertEqual(state.get("loaded_path"), "C:/data/Tree_Yoshino_Cherry_01_D.atree")
        self.assertEqual(replacement.load_count, 0,
                         "the controller swap fell back to a synchronous load")
        self.assertEqual(replacement.async_load_count, 1)


# ---------------------------------------------------------------------------
# module hygiene
# ---------------------------------------------------------------------------

#: Names ``unittest.TestCase`` itself provides.  Taken from the installed class rather than
#: typed out by hand, so a Python that adds an assertion does not make the gate below cry
#: about a phantom attribute.
_UNITTEST_API = frozenset(name for name in dir(unittest.TestCase))


def _self_bound_names(node) -> set:
    """Names a class can legally reach through ``self``: its body plus every ``self.x`` store.

    Method locals are excluded on purpose.  ``x = 1`` inside a method is not ``self.x``, and
    counting it is exactly how an audit of this shape hides the gate it was written to find.
    """
    got = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Attribute) and isinstance(child.value, ast.Name) \
                and child.value.id == "self":
            if isinstance(child.ctx, (ast.Store, ast.Del)):
                got.add(child.attr)
        elif isinstance(child, ast.Call) and isinstance(child.func, ast.Name) \
                and child.func.id in ("setattr", ) and len(child.args) > 1 \
                and isinstance(child.args[0], ast.Name) and child.args[0].id == "self" \
                and isinstance(child.args[1], ast.Constant):
            got.add(str(child.args[1].value))
        elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            got.add(child.name)
    for child in node.body:
        if isinstance(child, ast.Assign):
            for target in child.targets:
                if isinstance(target, ast.Name):
                    got.add(target.id)
        elif isinstance(child, ast.AnnAssign) and isinstance(child.target, ast.Name):
            got.add(child.target.id)
        elif isinstance(child, (ast.AugAssign, ast.For, ast.With, ast.Try)):
            # A class body statement that binds names without an Assign node (a loop over
            # constants, for instance) is rare here; nothing is audited through it.
            continue
    return got


def _self_read_names(node) -> dict:
    """``{attribute: first line number}`` for every ``self.<name>`` the class reads."""
    reads = {}
    for child in ast.walk(node):
        if isinstance(child, ast.Attribute) and isinstance(child.value, ast.Name) \
                and child.value.id == "self" and isinstance(child.ctx, ast.Load):
            reads.setdefault(child.attr, child.lineno)
    return reads


def _phantom_self_reads(path: str) -> list:
    """Test classes in ``path`` that read a ``self`` attribute nothing in the file sets.

    Returns one string per read, ``"file:line Class.self.name"``, empty when the file is
    clean.  A class whose bases are outside the module (a Qt widget, a renderer double) is
    skipped rather than guessed at: this gate has to be free of false positives to be worth
    running, and the shape it exists to catch -- a ``unittest`` case reading a name no case
    ever assigned -- only needs the ``TestCase`` line to be checked.
    """
    with open(path, "r", encoding="utf-8") as handle:
        tree = ast.parse(handle.read(), filename=path)
    declared = {node.name: node for node in tree.body if isinstance(node, ast.ClassDef)}
    findings = []
    for name, node in sorted(declared.items()):
        allowed = _self_bound_names(node)
        audited = False
        skip = False
        for base in node.bases:
            base_name = (base.id if isinstance(base, ast.Name)
                         else base.attr if isinstance(base, ast.Attribute) else None)
            if base_name in declared:
                allowed |= _self_bound_names(declared[base_name])
                continue
            if base_name == "TestCase":
                allowed |= _UNITTEST_API
                audited = True
                continue
            skip = True
        if skip and not audited:
            continue
        for attr, lineno in sorted(_self_read_names(node).items(), key=lambda kv: kv[1]):
            if attr in allowed:
                continue
            findings.append("%s:%d %s.self.%s"
                            % (os.path.basename(path), lineno, name, attr))
    return findings


class TestModuleHygiene(unittest.TestCase):
    UI_DIR = os.path.join(_PKG_ROOT, "atreeviewer", "ui")
    OWNED = (
        os.path.join(UI_DIR, "__init__.py"),
        os.path.join(UI_DIR, "theme.py"),
        os.path.join(UI_DIR, "facade.py"),
        os.path.join(UI_DIR, "dock_manager.py"),
        os.path.join(UI_DIR, "main_window.py"),
        os.path.join(UI_DIR, "hierarchy_outline.py"),
        os.path.join(UI_DIR, "viewport_tab.py"),
        os.path.join(UI_DIR, "status_overlay.py"),
        os.path.join(UI_DIR, "status_text.py"),
        os.path.join(UI_DIR, "material_editor.py"),
        # dev7's Advanced Render panel: same package, same ASCII and sibling-import audits.
        os.path.join(UI_DIR, "advanced_render.py"),
        os.path.join(_PKG_ROOT, "tests", "test_ui_docks.py"),
    )
    #: The test modules this owner's UI tier ships, audited for dead gates below.  The second
    #: entry was retired in round 9, so the audit reads one module and says so rather than
    #: pointing at a path that no longer resolves.
    TEST_FILES = (
        os.path.join(_PKG_ROOT, "tests", "test_ui_docks.py"),
    )

    def test_all_owned_files_exist(self):
        for path in self.OWNED:
            self.assertTrue(os.path.isfile(path), path)

    def test_all_owned_files_are_pure_ascii(self):
        for path in self.OWNED:
            with open(path, "rb") as handle:
                raw = handle.read()
            self.assertTrue(_is_ascii_bytes(raw),
                            "non ASCII byte in {0}: {1}".format(
                                path, _first_non_ascii(raw)))

    def test_ui_package_has_no_hard_sibling_imports(self):
        # Module scope only: lazy imports inside functions are allowed and used.
        pattern = re.compile(
            r"^(?:from|import)\s+atreeviewer\.(core|render|cli)", re.MULTILINE)
        for entry in sorted(os.listdir(self.UI_DIR)):
            if not entry.endswith(".py"):
                continue
            path = os.path.join(self.UI_DIR, entry)
            with open(path, "r", encoding="utf-8") as handle:
                source = handle.read()
            self.assertIsNone(pattern.search(source),
                              "hard sibling import in {0}".format(entry))

    def test_future_annotations_everywhere(self):
        for entry in sorted(os.listdir(self.UI_DIR)):
            if not entry.endswith(".py"):
                continue
            path = os.path.join(self.UI_DIR, entry)
            with open(path, "r", encoding="utf-8") as handle:
                source = handle.read()
            self.assertIn("from __future__ import annotations", source, entry)

    def test_the_shading_side_is_written_only_with_a_row_index(self):
        """No ui module but the material editor may touch the shading side at all.

        dev1's finding 14 asked for a global ``set_two_sided`` write in ``main_window.py``
        to be deleted or marked as an override.  There is no such write to delete -- the
        merged tree has exactly one ui writer, the row switch in ``material_editor.py`` -- so
        what the finding can actually have is this guard: a second spelling appearing anywhere
        else in the package fails the suite instead of being reviewed by eye.  ``facade.py``
        is allowed to name the door because it is the bridge, and the bridge has to carry an
        index, which the second half of this case checks in the source itself.
        """
        speaking = ("two_sided", "double_sided")
        for entry in sorted(os.listdir(self.UI_DIR)):
            if not entry.endswith(".py") or entry in ("facade.py",
                                                      "material_editor.py"):
                continue
            path = os.path.join(self.UI_DIR, entry)
            with open(path, "r", encoding="utf-8") as handle:
                source = handle.read()
            for name in speaking:
                self.assertNotIn(name, source,
                                 "{0} mentions {1}: the shading side belongs to the "
                                 "material rows only".format(entry, name))
        with open(os.path.join(self.UI_DIR, "facade.py"), "r",
                  encoding="utf-8") as handle:
            lines = handle.read().splitlines()
        forwarded = [line for line in lines if "set_two_sided" in line
                     or "def set_double_sided" in line]
        self.assertTrue(forwarded, "the bridge no longer forwards the shading door")
        for line in forwarded:
            if "def " in line:
                self.assertIn("index: int", line, line)
                continue
            self.assertIn("int(index)", line,
                          "the shading door is forwarded without a row index: {0}"
                          .format(line))

    def test_no_gate_reads_an_attribute_nothing_sets(self):
        """A check that raises AttributeError is a check that never asserted anything.

        Phase 8 found one here: the canvas exit filter read ``self.probe_ok``, an attribute no
        code in the UI suites ever assigned, so on the runs where the rendercanvas exit
        race actually appeared the tolerated line became an error, and on every other run the
        filter's three real rules -- exact text, after the child's marker, under the cap --
        were never executed.  That shape is invisible to a green suite and easy to miss in a
        review that reads only assertions, so it is caught structurally: every ``self.<name>``
        a test class reads has to be unittest's own API, a binding in that class's body, an
        attribute some method stores on ``self``, or a binding in a base class this module
        declares.
        """
        findings = []
        for path in self.TEST_FILES:
            findings.extend(_phantom_self_reads(path))
        self.assertEqual(findings, [],
                         "test gates reading an attribute nothing sets: %r" % (findings,))

    def test_the_selection_channel_has_no_subscriber_in_the_product(self):
        """Ruling 10.77 records an unwired door instead of describing it away.

        ``add_selection_listener`` is the only way onto the session's selection channel, and after
        this batch nothing in :mod:`atreeviewer` takes it: the outliner pushes its rows and reads
        them back from its own model -- ruling 10.42's one way door -- so a band that moved
        somewhere else never re highlights an open panel.  The claim is structural, so a reader
        finds it where the code is rather than in a comment nobody executes, and the day a widget
        does subscribe this case says the ruling has to be rewritten with the chain it now has.
        """
        callers = []
        for base, _dirs, files in os.walk(os.path.join(_PKG_ROOT, "atreeviewer")):
            for entry in sorted(files):
                if not entry.endswith(".py"):
                    continue
                path = os.path.join(base, entry)
                with open(path, "r", encoding="utf-8") as handle:
                    source = handle.read()
                # The gate flags an ``ast.Attribute`` whose name is exactly this, and such a
                # node cannot exist in a file whose text does not spell it, so the 44 modules
                # that never mention the door cost a read instead of a parse.  Measured on
                # this box: 927 ms of parses and walks for the whole product, 311 ms now.
                if "add_selection_listener" not in source:
                    continue
                tree = ast.parse(source, filename=path)
                for node in ast.walk(tree):
                    # A definition is a ``FunctionDef``; only a load of the name is a call.
                    if isinstance(node, ast.Attribute) and node.attr == "add_selection_listener":
                        callers.append("{0}:{1}".format(
                            os.path.relpath(path, _PKG_ROOT).replace("\\", "/"), node.lineno))
        self.assertEqual(callers, [],
                         "the selection channel gained a subscriber: %r" % (callers,))

    def test_import_works_in_clean_subprocess(self):
        script = (
            "import sys\n"
            "import atreeviewer.ui.main_window as mw\n"
            "import atreeviewer.ui.viewport_tab, atreeviewer.ui.material_editor\n"
            "bad = [m for m in sys.modules if m.startswith(('atreeviewer.core',"
            "'atreeviewer.render','atreeviewer.cli'))]\n"
            "assert not bad, bad\n"
            "assert not any(m.startswith('wgpu') for m in sys.modules), 'wgpu pulled in'\n"
            "print('OK', mw.DEFAULT_WIDTH, mw.DEFAULT_HEIGHT)\n"
        )
        env = dict(os.environ)
        env["PYTHONPATH"] = _PKG_ROOT + os.pathsep + env.get("PYTHONPATH", "")
        env["QT_QPA_PLATFORM"] = "offscreen"
        result = subprocess.run([sys.executable, "-c", script],
                                capture_output=True, text=True, env=env,
                                timeout=120, cwd=_PKG_ROOT)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("OK 1280 800", result.stdout)


def _overlaps(a, b) -> bool:
    """True when two (x, y, w, h) rects share area; a 1px seam does not count."""
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return (ax + 2 < bx + bw and bx + 2 < ax + aw
            and ay + 2 < by + bh and by + 2 < ay + ah)


def _is_ascii(text: str) -> bool:
    try:
        text.encode("ascii")
    except UnicodeEncodeError:
        return False
    return True


def _is_ascii_bytes(raw: bytes) -> bool:
    return all(byte < 128 for byte in raw)


def _first_non_ascii(raw: bytes):
    for index, byte in enumerate(raw):
        if byte >= 128:
            return (index, byte)
    return None


def main() -> int:
    app = _app()
    del app
    os.makedirs(_TMP_DIR, exist_ok=True)
    start = time.perf_counter()
    suite = unittest.defaultTestLoader.loadTestsFromModule(
        sys.modules[__name__])
    runner = unittest.TextTestRunner(verbosity=VERBOSITY,
                                     resultclass=_TimedResult)
    result = runner.run(suite)
    elapsed = time.perf_counter() - start
    _flush_deletes()
    leaked = len(QApplication.instance().topLevelWidgets())
    _remove_temp_dir()
    _print_timing(result, elapsed, leaked)
    return _exit_code(result, elapsed, leaked)


def _flush_deletes() -> None:
    """Run the deferred deletions the fixtures posted, so the leak count is honest.

    A fixture that tears itself down with ``deleteLater()`` only queues the work:
    Qt performs it on the next event loop turn, and this suite never enters one.
    Counting top level widgets without flushing therefore reports widgets that are
    already scheduled to die, which would force a meaningless budget.
    """
    instance = QApplication.instance()
    if instance is not None:
        instance.sendPostedEvents(None, QEvent.DeferredDelete)


def _live_top_names(limit: int = 8) -> str:
    """Class names of the live top level widgets, for the leak report."""
    instance = QApplication.instance()
    if instance is None:
        return ""
    names = [type(widget).__name__ for widget in instance.topLevelWidgets()]
    return ", ".join(names[:limit]) + (" ..." if len(names) > limit else "")


def _logical_surface(widget, rect=None):
    """One widget, or one rectangle of it, painted onto the logical grid it was laid out on.

    ``widget.grab()`` is the capture every pixel ruling here is written against, but it answers
    at the ratio of the screen the widget sits on: on a 1.75 desktop an 18x14 button comes back
    32x25 device pixels, while ``rect``, the geometry getters and every count in CONTRACT.md
    10.32/10.44/10.46 are logical pixels.  ``grab()`` and ``render()`` are the same paint path --
    the first is the second into a surface sized by the screen -- so asking for the surface
    ourselves at ratio 1.0 gets the picture the rulings describe, drawn by the platform's own
    style, fonts and metrics, in the unit the assertions state.  Measured on this desktop, the
    branch fold profile of ``test_a_selected_row_still_paints_its_fold_mark`` reads
    ``[9, 9, 9, 7, 7, 5, 3, 3, 1]`` through this path and ``[9, 9, 7, 7, 5, 5, 3, 3, 1]`` through
    a rescaled grab: the grab is the same picture at a different scale, and no scale makes the
    two grids coincide, so the paint has to be asked for at the grid instead of converted onto it.

    ``DrawChildren`` and ``DrawWindowBackground`` are what ``grab()`` does by default, and the
    difference matters: the material editor and the menu cases measure a child's rectangle inside
    its parent, so a render that stopped at the parent would read the parent's background.
    """
    box = QRect(rect) if rect is not None else QRect(0, 0, widget.width(), widget.height())
    if box.isNull():
        # A widget that has not been laid out yet has no size to render into, and grab() is the
        # call that still answers something for it.  The alignment cases read the status bar
        # before it is ever shown; they keep their old measurement rather than a black sheet.
        return widget.grab(box) if rect is not None else widget.grab()
    sheet = QImage(box.size(), QImage.Format_ARGB32_Premultiplied)
    sheet.fill(0)
    sheet.setDevicePixelRatio(1.0)
    painter = QPainter(sheet)
    widget.render(painter, QPoint(0, 0), box,
                  QWidget.RenderFlag.DrawChildren | QWidget.RenderFlag.DrawWindowBackground)
    painter.end()
    return sheet


def _logical_image(source):
    """One image on the logical grid, whatever ratio the platform painted it at.

    The pixmap-only sibling of :func:`_logical_surface`, for an icon or a bare canvas that has no
    widget to ask.  A grab on a high-dpi desktop comes back in device pixels -- ``QIcon.pixmap(14,
    14)`` answers 24 device pixels wide at ratio 1.75 -- and every ink count here is stated in the
    logical pixels the rulings speak of, so the image is brought onto that grid once, here, and the
    two platforms then answer the same question in the same unit instead of a factor of the screen
    ratio apart.  Rescaling is the only conversion available for an image that is already painted,
    and it is approximate: the nearest transform, because a smooth one blends the theme colors into
    edge colors no palette constant names -- the failure :meth:`_GrabProbe.surface` already argues
    about -- and the counts that follow are then pinned to within a grid step, not exactly.
    """
    image = source if isinstance(source, QImage) else source.toImage()
    ratio = float(image.devicePixelRatio() or 1.0)
    if ratio <= 1.0 + 1e-9:
        return image
    width = max(1, int(round(image.width() / ratio)))
    height = max(1, int(round(image.height() / ratio)))
    scaled = image.scaled(width, height, Qt.IgnoreAspectRatio, Qt.FastTransformation)
    scaled.setDevicePixelRatio(1.0)
    return scaled


class _GrabProbe(object):
    """Row by row pixel evidence for one widget, or for one rectangle of it.

    CONTRACT.md 10.32 asks for the icon acceptance to be a pixel measurement instead of a
    stylesheet text match, and that is the right bar: the sheet said the correct thing while
    Qt painted a black square, which is the bug the user reported.  ``widget.grab()`` is the
    offscreen equivalent of the desktop capture, and counting a run of pixels per row is what
    separates a drawn triangle from a filled box -- a color count alone cannot, because the
    old transparent-border rule filled the area with the theme's own ink.
    """

    def __init__(self, widget, rect=None) -> None:
        self._set(_logical_surface(widget, rect))

    @classmethod
    def from_pixmap(cls, pixmap):
        """The same probe over an icon pixmap, or a bare canvas, which has no widget to grab."""
        probe = cls.__new__(cls)
        probe._set(pixmap)
        return probe

    def _set(self, pixmap) -> None:
        image = _logical_image(pixmap)
        self.image = image
        self.width = image.width()
        self.height = image.height()
        self._surface = None

    def value(self, x: int, y: int) -> str:
        color = self.image.pixelColor(int(x), int(y))
        if color.alpha() < 8:
            return "clear"
        return "#%06x" % (color.rgb() & 0xFFFFFF)

    def surface(self) -> str:
        """The color this surface is painted over, which is what "no ink" has to mean.

        An anti-aliased glyph (ruling 10.46) spends most of its edge on blend colors that are
        nobody's theme constant, so an exact color match reports a fraction of the mark -- the
        closed eye measured 26 exact pixels as a block fill and 3 as a stroked curve.  Coverage
        asks the question the shape rules actually need: is this pixel different from the field
        it was drawn on.  The field is measured as the most common value here rather than typed,
        because a glyph on a transparent pixmap, on a white combo and on a selected tree row all
        sit on a different one, and a constant would have to be kept in sync with all three.
        """
        if self._surface is None:
            seen: dict = {}
            for y in range(self.height):
                for x in range(self.width):
                    value = self.value(x, y)
                    seen[value] = seen.get(value, 0) + 1
            self._surface = max(seen.items(), key=lambda item: item[1])[0] if seen else "clear"
        return self._surface

    def on(self, x: int, y: int, hexcolor: str, coverage: bool = False) -> bool:
        """Whether one pixel belongs to ``hexcolor``'s mark, core exact and edge optional."""
        value = self.value(x, y)
        if value == str(hexcolor).lower():
            return True
        if not coverage:
            return False
        # The blended ring is the glyph's own outline mixing with the field, so anything that is
        # neither the field nor an untouched corner of the surface counts as its ink.
        return value != "clear" and value != self.surface()

    def count(self, hexcolor: str, coverage: bool = False) -> int:
        return sum(1 for y in range(self.height) for x in range(self.width)
                   if self.on(x, y, hexcolor, coverage))

    def row_widths(self, hexcolor: str, coverage: bool = False) -> list:
        """How many pixels of ``hexcolor`` each row holds, empty rows included."""
        return [sum(1 for x in range(self.width)
                    if self.on(x, y, hexcolor, coverage))
                for y in range(self.height)]

    def col_widths(self, hexcolor: str, coverage: bool = False) -> list:
        """The same walk turned through a quarter: pixels of ``hexcolor`` per column.

        A glyph drawn twice with its axes swapped -- the outline's expanded and collapsed fold
        marks -- has one series as rows and the other as columns, so this is what lets a case say
        "congruent" instead of trusting that both look triangular.
        """
        return [sum(1 for y in range(self.height)
                    if self.on(x, y, hexcolor, coverage))
                for x in range(self.width)]

    def count_in(self, hexcolor: str, box: QRect, coverage: bool = False) -> int:
        """Pixels of ``hexcolor`` inside ``box``, for a feature at a known place.

        "There is ink above the middle row" is a claim about a half of the glyph, and a total
        count cannot make it: the closed eye and the open one differ by where their pixels sit
        as much as by how many there are.
        """
        return sum(1 for y in range(max(0, box.top()), min(self.height, box.bottom() + 1))
                   for x in range(max(0, box.left()), min(self.width, box.right() + 1))
                   if self.on(x, y, hexcolor, coverage))

    def covered_rows(self) -> list:
        """How many pixels of each row differ from the field underneath them.

        No color is asked for, because the question is whether a mark is there at all: an ink
        painted in the same color as its own background scores a flat zero (ruling 10.47 found
        that on a selected outliner row, where the fold triangle was drawn in the accent across
        the accent).  ``count(color, coverage=True)`` cannot answer it, because an exact match of
        the field color counts as the mark.
        """
        field = self.surface()
        return [sum(1 for x in range(self.width)
                    if self.value(x, y) not in ("clear", field))
                for y in range(self.height)]

    def runs_at(self, x: int, hexcolor: str, coverage: bool = False) -> list:
        """The lengths of the vertical ink runs down one column, top to bottom.

        A column that crosses a glyph reads one run per line it meets, and the length of a run is
        that line's thickness where it is nearly horizontal -- which is what tells "one stroke of
        this pen" apart from "two strokes fused into one band" (ruling 10.48).
        """
        runs = []
        run = 0
        for y in range(self.height):
            if self.on(x, y, hexcolor, coverage):
                run += 1
            elif run:
                runs.append(run)
                run = 0
        if run:
            runs.append(run)
        return runs

    def only_colors(self) -> set:
        """Every distinct color on the surface, ``clear`` included.

        10.32 lets these glyphs carry one color, so a set larger than ``{clear, ink}`` means
        something blended, shaded or anti-aliased its way onto the mark.
        """
        seen = set()
        for y in range(self.height):
            for x in range(self.width):
                seen.add(self.value(x, y))
        return seen

    def filled_block(self, hexcolor: str, min_width: int = 5,
                     min_rows: int = 3, coverage: bool = False) -> bool:
        """True when ``min_rows`` consecutive rows all hold the *same* ``min_width`` pixels.

        Equal widths are the point.  A box repeats its width on every row; a tapered arrow
        never repeats one, and a 1px border strip repeats a width too small to be a glyph.
        """
        run = 0
        previous = None
        for width in self.row_widths(hexcolor, coverage):
            if width >= min_width and width == previous:
                run += 1
            else:
                run = 1 if width >= min_width else 0
            previous = width
            if run >= min_rows:
                return True
        return False

    def tapering(self, hexcolor: str, min_rows: int = 3,
                 max_repeat: Optional[int] = None, coverage: bool = False) -> bool:
        """True when the color's rows shrink from base to point and never grow back.

        That is the drawn arrow: widest at one edge, one pixel wide at the other.  The step is
        bounded rather than fixed at one row, because ``icons.FOLD_STEP`` gives the fold triangle
        two rows per step so the mark is as tall as it is wide; a filled box repeats one width
        for far longer than that, and so does the border-triangle rule the theme used to carry,
        which is what the two negative controls in this class measure.
        """
        repeat = icons.FOLD_STEP if max_repeat is None else max_repeat
        widths = [value for value in self.row_widths(hexcolor, coverage) if value]
        if len(widths) < min_rows:
            return False
        if widths != sorted(widths, reverse=True) or widths[0] <= widths[-1]:
            return False
        run = 1
        for first, second in zip(widths, widths[1:]):
            run = run + 1 if second == first else 1
            if run > repeat:
                return False
        return True

    def bbox(self, hexcolor: str, coverage: bool = False):
        """Tight ``(x0, y0, x1, y1)`` around ``hexcolor``, or ``None`` when there is none.

        Geometry rather than a count: the questions this answers are where a painted thing
        sits, not how much of it is there, which ``count`` already covers.
        """
        box = None
        for y in range(self.height):
            for x in range(self.width):
                if not self.on(x, y, hexcolor, coverage):
                    continue
                if box is None:
                    box = [x, y, x, y]
                else:
                    box[0] = min(box[0], x)
                    box[1] = min(box[1], y)
                    box[2] = max(box[2], x)
                    box[3] = max(box[3], y)
        return tuple(box) if box else None

    def stray_colors(self, hexcolor: str, tol: int = 8) -> set:
        """Pixels in no shade of ``hexcolor`` and not the field: a color that snuck in.

        10.32 lets these glyphs carry one color, and 10.46 keeps that promise for a *shape*
        instead of for a raster.  A stroked, anti-aliased path painted onto a premultiplied
        canvas reads its own edge back a few units off the asked-for color -- the fold triangle
        requested ``#5a5a5a`` and its seam measures ``#5c5c5c`` -- so a raw distinct-color set
        reports the rasterizer rather than a defect.  A second hue still lands here, which is
        the thing the rule is guarding against.
        """
        want = QColor(str(hexcolor))
        field = self.surface()
        seen = set()
        for y in range(self.height):
            for x in range(self.width):
                value = self.value(x, y)
                if value == "clear" or value == field:
                    continue
                got = QColor(value)
                if max(abs(got.red() - want.red()), abs(got.green() - want.green()),
                       abs(got.blue() - want.blue())) > tol:
                    seen.add(value)
        return seen

    def summary(self, *hexcolors) -> str:
        return "probe %dx%d %s" % (
            self.width, self.height,
            " ".join("%s=%d" % (color, self.count(color)) for color in hexcolors))


def _dock_button(widget, name: str):
    """One of a dock's two internal title bar buttons, by Qt's own object name."""
    for button in widget.findChildren(QAbstractButton):
        if str(button.objectName()) == name:
            return button
    return None


def _pixmap_ink(pixmap) -> int:
    """Opaque pure-black pixels in an icon pixmap: the drawn glyph's signature.

    Compared against the factory rather than against a constant, so the assertion says "this
    is the program's glyph" instead of hard coding a shape nobody is changing by hand.  The count
    runs on the logical grid for the same reason: ``QIcon.pixmap(14, 14)`` hands back a pixmap of
    14 logical pixels, which is 24 device pixels wide on a ratio 1.75 screen, and comparing that
    against a 14 pixel pixmap would compare a big glyph with a small one.
    """
    image = _logical_image(pixmap)
    total = 0
    for y in range(image.height()):
        for x in range(image.width()):
            color = image.pixelColor(x, y)
            if color.alpha() > 200 and (color.rgb() & 0xFFFFFF) == 0x000000:
                total += 1
    return total


def _icon_ink(icon, size: int = 14) -> int:
    """``_pixmap_ink`` of one icon, asked for on the grid the icon was painted on.

    ``icon.pixmap(14, 14)`` takes its device pixel ratio from the screen, so on a high-dpi desktop
    the engine scales the armed 14x14 glyph up to 24 device pixels and answers that: a second
    rendering of one glyph through interpolation, whose saturated count is 38 where the factory's
    painting counts 36.  Passing the ratio explicitly asks for the pixmap the icon already holds,
    which is the only version of this comparison that can be exact on both platforms (measured:
    14x14 at ratio 1.0, image-equal to :func:`atreeviewer.ui.icons.close_pixmap`).
    """
    return _pixmap_ink(icon.pixmap(QSize(size, size), 1.0))


class TestThemedIcons(unittest.TestCase):
    """CONTRACT.md 10.32: the two icons QSS cannot produce are painted by the program.

    Every case here is a pixel measurement of a widget that was never shown on a real screen,
    and each of the two defects carries its own revert control: the transparent-border rule
    re-applied for the combo arrow, and for the dock corner an un-armed ``QDockWidget`` under the
    ``titlebar-*-icon: none`` properties, which is the state :func:`atreeviewer.ui.icons.arm_titlebar`
    replaces.  Those two cases are the RED half of the pair the ruling asks for, and they restore
    the sheet through ``addCleanup`` so no other case can inherit them.
    """

    #: The rule the theme used to carry, verbatim, for the negative control only.
    OLD_DOWN_ARROW = (
        "QComboBox::down-arrow { width: 0px; height: 0px;"
        " border-left: 4px solid transparent; border-right: 4px solid transparent;"
        " border-top: 5px solid %s; }" % theme_module.PALETTE["fg"])
    #: The two properties the theme used to carry, verbatim, for the negative control only.
    OLD_TITLEBAR = ("QDockWidget { titlebar-close-icon: none;"
                    " titlebar-normal-icon: none; }")

    def setUp(self):
        self.app = _app()
        self.window = QWidget()
        self.window.resize(420, 260)
        self.window.show()
        _pump(3)
        self.addCleanup(_destroy, self.window)

    def _sheet(self, extra: str) -> None:
        """Install the theme sheet plus ``extra``, restored on cleanup.

        Used only by the two revert controls.  ``apply_theme`` compares text before setting,
        and these cases leave it different, so the cleanup really does put the committed sheet
        back -- which the re-measure at the end of each case then proves.
        """
        committed = theme_module.build_qss()
        self.app.setStyleSheet(committed + extra)
        self.addCleanup(theme_module.apply_theme, self.app)

    def _combo(self, widget_class=None):
        combo = (widget_class or icons.make_combo)(self.window)
        combo.addItems(["alpha", "beta"])
        combo.resize(240, 26)
        combo.show()
        _pump(3)
        return combo

    # -- the sheet -----------------------------------------------------------
    def test_the_sheet_no_longer_asks_qt_for_the_two_glyphs(self):
        """Both tricks are gone from the text, and the boxes that held them stayed.

        Deleting the arrow rule is not the fix on its own -- the strip still has to be
        reserved, or the combo text runs under whatever is drawn.  Asserting both halves keeps
        the sheet from being "fixed" by dropping the whole subcontrol.
        """
        qss = theme_module.build_qss()
        # The combo's own arrow is what this guard was written for, so it is what stays named:
        # a sheet that asks Qt for that glyph puts a platform pixmap back over the drawn one.
        # The spin boxes size an arrow box and deliberately leave it empty for the widget to
        # paint, so naming the subcontrol is not the offence -- naming a file is, which is the
        # half that generalizes: 10.32 forbids an asset directory, so no rule may reach one.
        for absent in ("QComboBox::down-arrow", "QComboBox::up-arrow",
                       "titlebar-close-icon", "titlebar-normal-icon"):
            self.assertNotIn(absent, qss)
        self.assertNotIn("url(", qss, "the sheet reaches for an asset file")
        # The triangle used to be built out of three borders, two of them transparent.  The
        # dock button box still carries an honest "border: 1px solid transparent", so the
        # signature has to be the side border with a width, not the word transparent.
        self.assertIsNone(re.search(r"border-[a-z-]+: \d+px solid transparent", qss),
                          "a border-triangle rule is back in the sheet")
        self.assertIn("QComboBox::drop-down", qss)
        self.assertIn("QDockWidget::close-button, QDockWidget::float-button", qss)
        self.assertIn(icons.ACCENT, qss)

    def test_the_theme_does_not_wrap_the_application_style(self):
        """The glyphs are armed onto the buttons, and ``app.style()`` stays Qt's own object.

        An earlier shape of this fix installed a ``QProxyStyle`` so ``standardIcon`` answered the
        drawn glyphs.  That puts a Python override under every style query the whole ui makes, and
        a paired run measured it at +52 ms on 1.3 s of widget-heavy cases
        inside a file that has no 0.3 s of slack against its own budget.  Two corner buttons are
        not worth that, so the theme writes the icons on the buttons and leaves the style alone --
        which is what this checks from both sides, including that arming is idempotent, because the
        dock calls it on every polish.
        """
        style = self.app.style()
        self.assertIs(style, self.app.style(), "the application style is not a stable object")
        self.assertNotIn("atreeviewer", type(style).__module__,
                         "the ui wrapped the application style again: %s" % type(style))
        for gone in ("install_style", "style_installed", "ThemedStyle"):
            self.assertFalse(hasattr(icons, gone),
                             "icons still exports %s, which nothing can call now" % gone)
        panel = self._panel()
        self.assertEqual(icons.arm_titlebar(panel), 2)
        for button in icons.titlebar_buttons(panel):
            name = str(button.objectName())
            self.assertTrue(icons.is_armed(button), name)
            self.assertEqual(button.property(icons.ARMED_ATTRIBUTE), True,
                             "%s takes another guard filter on every arm" % name)
        self.assertEqual(icons.arm_titlebar(panel), 2, "a second arm stopped arming")
        self.assertEqual(icons.titlebar_icon("no-such-button"), None)
        first = icons.titlebar_icon(icons.CLOSE_BUTTON_NAME)
        self.assertIs(first, icons.titlebar_icon(icons.CLOSE_BUTTON_NAME),
                      "the glyph is rebuilt per call, so identity checks cannot work")

    def test_the_factory_icons_are_theme_colors_and_nothing_else(self):
        """Each drawn glyph is one theme color on a transparent field, at every size.

        The multi-size pixmap is not decoration: ``QIcon`` resamples a lone pixmap smoothly,
        and a resampled edge keeps no exact theme color, which is what every gate below counts
        (a 14px pixmap at icon size 16 loses all of them).
        """
        ink = theme_module.PALETTE["fg"]
        # The two file doors of a texture row are here too (10.52): they replaced the words
        # Browse and Clear, so a glyph that came back blank or grey would take a control off
        # the panel with nothing left to point at.
        cases = ((icons.close_pixmap, ink, icons.close_icon),
                 (icons.float_pixmap, ink, icons.float_icon),
                 (icons.arrow_pixmap, icons.ACCENT, icons.arrow_icon),
                 (icons.browse_pixmap, ink, icons.browse_icon),
                 (icons.clear_pixmap, ink, icons.clear_icon))
        # The per-pixel walk runs on the smallest and the largest size only: 12px is where a
        # drawn cross can vanish, 24px is where it can grow out of its box.  Every size still
        # has to come back at the requested width, which is the resampling guarantee.
        walked = (icons.ICON_SIZES[0], icons.ICON_SIZES[-1])
        for factory, color, icon_factory in cases:
            name = factory.__name__
            for size in icons.ICON_SIZES:
                pixmap = factory(size)
                # The vector arrow is drawn at ``icons.PIXEL_SUPERSAMPLE`` x its size and hands
                # the extra pixels back through the device pixel ratio, so the pixmap still
                # covers the requested logical square and ``QIcon`` resamples nothing -- the
                # guarantee this line records, in the unit a scaled pixmap answers in (10.46).
                self.assertEqual(pixmap.width() / pixmap.devicePixelRatio(), size, name)
                self.assertEqual(pixmap.height() / pixmap.devicePixelRatio(), size, name)
                if size not in walked:
                    continue
                probe = _GrabProbe.from_pixmap(pixmap)
                painted = probe.count(color)
                self.assertGreaterEqual(painted, 8, "%s %d: %s" % (name, size, probe.summary(color)))
                self.assertLess(painted, probe.width * probe.height,
                                "%s %d fills its box: %s" % (name, size, probe.summary(color)))
                corner = (probe.value(0, 0), probe.value(probe.width - 1, probe.height - 1))
                self.assertIn("clear", corner, "%s %d has no transparent corner: %r"
                              % (name, size, corner))
            icon = icon_factory(color)
            self.assertFalse(icon.isNull(), name)
            self.assertGreater(_pixmap_ink(icon.pixmap(14, 14)) if color == ink
                               else 1, 0, name)

    # -- the combo arrow -----------------------------------------------------
    def test_the_combo_arrow_tapers_and_carries_the_accent(self):
        """The arrow the user saw as a black square is now a themed triangle.

        Two independent properties, both measured on the style's own arrow rectangle: the
        accent is present (the old rule painted none of it), and its widths fall from the base to
        the point without ever returning (a box cannot).  The rectangle comes from
        ``SC_ComboBoxArrow`` so the shape is judged where Qt puts the affordance, not where the
        test guesses it.
        """
        combo = self._combo()
        rect = icons.combo_arrow_rect(combo)
        self.assertTrue(rect.isValid(), combo.size())
        self.assertGreaterEqual(rect.width(), 5, rect)
        probe = _GrabProbe(combo, rect)
        self.assertGreaterEqual(probe.count(icons.ACCENT), 12, probe.summary(icons.ACCENT))
        self.assertTrue(probe.tapering(icons.ACCENT),
                        "%s rows=%s" % (probe.summary(icons.ACCENT),
                                        probe.row_widths(icons.ACCENT)))
        self.assertFalse(probe.filled_block(icons.ACCENT), probe.summary(icons.ACCENT))
        widths = [value for value in probe.row_widths(icons.ACCENT) if value]
        self.assertLess(max(widths), rect.width(),
                        "the arrow spans the whole strip: %s" % probe.summary(icons.ACCENT))
        # The point is one pixel wide and the mark is sqrt(3)/2 as tall as its base, which is what
        # lets the outline turn the same triangle sideways for a collapsed branch instead of
        # drawing a flat wedge twice (10.44, and 10.47 for the ratio).  The row count is bounded
        # rather than equated: the combo strip measured [9, 7, 7, 5, 5, 3, 1, 1] against the fold
        # canvas's [9, 7, 6, 5, 4, 2, 1] -- one triangle, one rasterizer apart -- and a flat wedge
        # is what ``tapering`` and ``filled_block`` above catch.
        self.assertEqual(widths[-1], 1, widths)
        self.assertEqual(widths[0], max(widths), widths)
        rise = int(round(max(widths) * icons.FOLD_RISE))
        self.assertGreaterEqual(len(widths), rise - 1, widths)
        self.assertLessEqual(len(widths), rise + 1, widths)

    def test_the_transparent_border_rule_is_what_made_a_black_square(self):
        """The revert control: put the old rule back and the same probe reports a block.

        This is the RED half of the pair, on the shape the bug had: a plain combo under the
        border-triangle rule draws several rows of one identical width in the theme's ink and
        not one accent pixel.  The themed combo is measured again after the sheet is restored,
        so the case cannot pass on a fixture that quietly kept the fix.
        """
        self._sheet(self.OLD_DOWN_ARROW)
        plain = self._combo(widget_class=QComboBox)
        rect = icons.combo_arrow_rect(plain)
        probe = _GrabProbe(plain, rect)
        self.assertEqual(probe.count(icons.ACCENT), 0, probe.summary(icons.ACCENT))
        ink = theme_module.PALETTE["fg"]
        self.assertTrue(probe.filled_block(ink),
                        "old rule did not reproduce the block: %s rows=%s"
                        % (probe.summary(ink), probe.row_widths(ink)))
        self.assertFalse(probe.tapering(ink), probe.summary(ink))
        # A themed combo in the same sheet still tapers: the widget is the last word, which is
        # the whole reason the fix cannot be undone by a stylesheet edit alone.
        themed = self._combo()
        themed_probe = _GrabProbe(themed, icons.combo_arrow_rect(themed))
        self.assertTrue(themed_probe.tapering(icons.ACCENT), themed_probe.summary(icons.ACCENT))
        theme_module.apply_theme(self.app)
        self.assertEqual(self.app.styleSheet(), theme_module.build_qss())
        restored = _GrabProbe(themed, icons.combo_arrow_rect(themed))
        self.assertTrue(restored.tapering(icons.ACCENT), restored.summary(icons.ACCENT))
        self.assertFalse(restored.filled_block(ink), restored.summary(ink))

    def test_no_plain_combo_box_is_left_in_the_product(self):
        """Every combo the ui builds draws its own arrow, or its arrow is simply gone.

        ``QStyleSheetStyle`` does not delegate the combo arrow, so a plain ``QComboBox`` under
        the committed sheet shows nothing at all (measured: no accent pixel, no block, only the
        1px drop-down border).  That makes this a real gate rather than a style preference: one
        missed site is one invisible affordance.
        """
        surfaces = []
        tab = ViewportTab(controller=_SessionStateFacade(asset="a.atree"))
        self.addCleanup(_destroy, tab)
        surfaces.append(("viewport tab", tab))
        # The outliner carries no combo today -- the representation choice it inherited from
        # the retired picker is a ``QMenu`` on the row badge -- but it stays in the walk so the
        # day its toolbar grows a mode selector that selector has to be themed too.
        outline = HierarchyOutlineTab(controller=FakeController(12))
        self.addCleanup(_destroy, outline)
        surfaces.append(("hierarchy outliner", outline))
        editor = MaterialEditorTab()
        self.addCleanup(_destroy, editor)
        surfaces.append(("material editor", editor))
        overlay = StatusOverlay()
        self.addCleanup(_destroy, overlay)
        # ``enable_controls`` is what builds the HUD dropdowns; without it the
        # card has no combos and the walk would only ever see the ones the
        # viewport tab happens to have already wired up.
        overlay.enable_controls()
        surfaces.append(("status overlay", overlay))
        found = 0
        for label, surface in surfaces:
            for combo in surface.findChildren(QComboBox):
                found += 1
                self.assertIsInstance(combo, icons.ThemedComboBox,
                                      "%s builds a plain %s named %r" % (
                                          label, type(combo).__name__, combo.objectName()))
        # Measured on this tree: one combo in the viewport tab (``channelCombo``), one in the
        # material editor (``materialCombo``), two in the overlay (backend, color mode).  The
        # picker and its popup used to add two more; they are gone with ruling 10.36, so the
        # floor is the four sites that remain rather than a loosened guess.
        self.assertGreaterEqual(found, 4, "the walk found %d combos: %r"
                                % (found, [label for label, _ in surfaces]))

    # -- the dock title bar corner ------------------------------------------
    def _panel(self):
        panel = TabPanel("viewport", "Viewport", QLabel("content"), self.window)
        panel.resize(420, 260)
        panel.adjustSize()
        _pump(3)
        return panel

    def test_the_dock_corner_carries_a_visible_drawn_glyph(self):
        """The invisible tab corner: a real 14px button, holding the program's glyph.

        Three things are asserted because the defect had three parts: the button had a
        collapsed height, no pixels of its own, and whatever Qt drew was not the theme's.  The
        provenance check is the theme glyph twice over -- by pixels, comparing the button's own
        icon against the factory's pixmap on the grid the factory drew it (``QSize(14, 14)`` at
        ratio 1.0, so the icon engine's high-dpi rescaling of that same glyph cannot be mistaken
        for the glyph: measured 38 saturated pixels for the rescaling, 36 for the painting), and by
        :func:`atreeviewer.ui.icons.is_armed`, which is the cache-key comparison the production
        guard itself makes.
        """
        panel = self._panel()
        for name, factory in ((icons.CLOSE_BUTTON_NAME, icons.close_pixmap),
                              (icons.FLOAT_BUTTON_NAME, icons.float_pixmap)):
            button = _dock_button(panel, name)
            self.assertIsNotNone(button, "%s has no title button" % name)
            self.assertGreaterEqual(button.height(), 10,
                                    "%s collapsed to %dx%d" % (name, button.width(),
                                                               button.height()))
            ink = theme_module.PALETTE["fg"]
            probe = _GrabProbe(button)
            drawn = probe.count(ink)
            self.assertGreaterEqual(drawn, 8, "%s paints nothing: %s" % (name, probe.summary(ink)))
            self.assertLess(drawn, probe.width * probe.height,
                            "%s is a filled box: %s" % (name, probe.summary(ink)))
            self.assertEqual(_icon_ink(button.icon()),
                             _pixmap_ink(factory(14)),
                             "%s is not the drawn glyph" % name)
            self.assertTrue(icons.is_armed(button), "%s holds another icon" % name)

    def test_a_panel_carries_the_glyph_from_the_moment_it_is_built(self):
        """The corner is themed before the panel has been shown once, which is what a restore reads.

        ``TabPanel`` can be built and queried without ever being shown -- a saved layout restore,
        a grab, a state dump -- and the reported glyph must be the theme's in that state, not
        Qt's.  Nothing is dispatched by this fixture: the panel is parented to a widget that stays
        hidden, so the icon and the guard that is installed with it can only have come from the
        arming at construction.  That is a weaker claim than it looks, and it is measured: Qt
        delivers a ``Polish`` to a hidden dock during its own construction (a never-shown
        panel is handed QChildEvent, Polish, FontChange and PaletteChange), so
        the dock-level hook in :mod:`atreeviewer.ui.dock_manager` reaches the same state and either
        site alone turns the paired source revert green.  The revert that discriminates the corner
        is the mechanism itself (switching the arming mechanism off leaves five RED
        cases), and the resting state asserted here is what the product guarantees.
        """
        host = QWidget()
        host.resize(420, 260)
        self.addCleanup(_destroy, host)
        panel = TabPanel("viewport", "Viewport", QLabel("content"), host)
        panel.resize(420, 260)
        panel.adjustSize()
        self.assertFalse(panel.isVisible(), "the fixture showed the panel: no event is excluded")
        buttons = icons.titlebar_buttons(panel)
        self.assertEqual(len(buttons), 2, "Qt has not built the two title buttons yet")
        for name, factory in ((icons.CLOSE_BUTTON_NAME, icons.close_pixmap),
                              (icons.FLOAT_BUTTON_NAME, icons.float_pixmap)):
            button = _dock_button(panel, name)
            self.assertIsNotNone(button, "%s has no title button" % name)
            self.assertIs(button.property(icons.ARMED_ATTRIBUTE), True,
                          "%s has no guard installed: the guard travels with the arming" % name)
            self.assertTrue(icons.is_armed(button),
                            "%s does not rest on the theme glyph before it is shown" % name)
            self.assertEqual(_icon_ink(button.icon()),
                             _pixmap_ink(factory(14)),
                             "%s rests on another icon before it is shown" % name)

    def test_the_platform_answer_is_not_a_theme_glyph(self):
        """Arming is load bearing: a dock nobody arms draws Qt's own pixmaps, in no theme color.

        Under the committed sheet an ordinary ``QDockWidget`` still shows *something* in the
        corner, but it is the platform glyph -- 92 anti-aliased pixels whose top colors are
        ``#2b2a29`` and ``#161515``, none of them in the palette, and 0 of them theme ink.
        The sheet cannot name an image file (CONTRACT.md 7.1), which is
        the whole reason :func:`atreeviewer.ui.icons.arm_titlebar` exists, so the gate is measured
        on an un-armed dock and on the style answer it gets.

        "0 theme ink in the pixmap" is the offscreen number and it is not the invariant.  On a
        Windows desktop the style's own title-bar cross is drawn in literal black, so an unarmed
        corner both holds a black icon and paints one; the claim that survives both platforms is the
        one the corner has to satisfy for the user, which is that the picture it carries is not the
        program's painting -- the icon read pixel for pixel against both factories, and the painted
        corner row by row against the factory's profile -- and that the guard is what puts the
        theme's glyph there.  Arming is what changes it, and the paired cases above measure the armed
        corner against the same two paintings and require the opposite.
        """
        dock = QDockWidget("plain", self.window)
        dock.setWidget(QLabel("content"))
        dock.setFeatures(QDockWidget.DockWidgetClosable | QDockWidget.DockWidgetFloatable)
        dock.resize(420, 260)
        dock.show()
        _pump(3)
        self.addCleanup(_destroy, dock)
        ink = theme_module.PALETTE["fg"]
        glyphs = {icons.CLOSE_BUTTON_NAME: icons.close_pixmap(14),
                  icons.FLOAT_BUTTON_NAME: icons.float_pixmap(14)}
        glyph_images = [pixmap.toImage() for pixmap in glyphs.values()]
        self.assertEqual(len(icons.titlebar_buttons(dock)), 2,
                         "Qt did not build the two title buttons")
        for button in icons.titlebar_buttons(dock):
            name = str(button.objectName())
            self.assertFalse(button.icon().isNull(),
                             "%s is null without the old properties: the sheet is wrong again" % name)
            self.assertNotIn(button.icon().pixmap(QSize(14, 14), 1.0).toImage(), glyph_images,
                             "%s rests on the theme glyph nobody armed" % name)
            # "The unarmed corner paints no theme ink" was the offscreen measurement, and it is not
            # a property of arming: a Windows desktop draws its own title-bar cross in literal black,
            # so the corner of an un-armed dock counts 32 pixels of #000000 there and 0 under the
            # offscreen plugin.  The invariant both platforms answer is that the painted picture is
            # not the program's -- row by row against the factory's painting -- which is what the
            # user sees, and the identity of the icon the button holds says the same thing exactly.
            painted = _GrabProbe(button)
            self.assertIsNotNone(glyphs.get(name), "%s is not a title button this case knows" % name)
            self.assertNotEqual(painted.row_widths(ink),
                                _GrabProbe.from_pixmap(glyphs[name]).row_widths(ink),
                                "%s paints the theme glyph unarmed: %s"
                                % (name, painted.summary(ink)))
            self.assertFalse(icons.is_armed(button), name)
        style = self.app.style()
        self.assertNotIn("atreeviewer", type(style).__module__, type(style))
        for standard in (QStyle.StandardPixmap.SP_TitleBarCloseButton,
                         QStyle.StandardPixmap.SP_TitleBarNormalButton):
            self.assertNotIn(style.standardIcon(standard).pixmap(QSize(14, 14), 1.0).toImage(),
                             glyph_images, "the style started answering a theme glyph: %s" % standard)

    def test_an_unarmed_dock_under_the_old_properties_loses_the_corner(self):
        """The revert control: put the trick back where the fix does not reach, and it is invisible.

        A dock the ui does not arm, under the two ``none`` properties the theme used to carry, is
        exactly the reported defect: ``QStyleSheetStyle`` answers the properties itself and never
        asks the style below it, so both buttons hold a null icon, their size hint collapses to
        18x4 and the corner paints nothing but the title bar.  Arming
        that same dock under that same sheet is the GREEN half, which is the half a stylesheet edit
        on its own never delivered -- and it is why the committed ``TabPanel`` keeps its glyph even
        with these properties re-applied.
        """
        self._sheet(self.OLD_TITLEBAR)
        dock = QDockWidget("unarmed", self.window)
        dock.setWidget(QLabel("content"))
        dock.setFeatures(QDockWidget.DockWidgetClosable | QDockWidget.DockWidgetFloatable)
        dock.resize(420, 260)
        dock.show()
        _pump(3)
        self.addCleanup(_destroy, dock)
        ink = theme_module.PALETTE["fg"]
        self.assertEqual([str(button.objectName()) for button in icons.titlebar_buttons(dock)],
                         [icons.CLOSE_BUTTON_NAME, icons.FLOAT_BUTTON_NAME])
        for button in icons.titlebar_buttons(dock):
            name = str(button.objectName())
            self.assertTrue(button.icon().isNull(), "%s kept an icon under : none" % name)
            # 18x4 is the offscreen answer and it is the style's, not the sheet's: a Windows
            # desktop hands its title buttons a 21x10 box whatever the properties say, so the
            # collapsed height is a measurement of one plugin rather than a property of the fix.
            # What the nulling does decide, and what the report was about, is that the corner holds
            # no icon and paints nothing, which the two assertions around this one measure on both
            # platforms.  The bound that does hold everywhere is that a corner nobody arms never
            # grows past the floor an armed one has to clear.
            self.assertLessEqual(button.height(), 10,
                                 "%s grew past the armed corner: %dx%d"
                                 % (name, button.width(), button.height()))
            self.assertEqual(_GrabProbe(button).count(ink), 0,
                             "%s still drew: %s" % (name, _GrabProbe(button).summary(ink)))
        self.assertEqual(icons.arm_titlebar(dock), 2)
        _pump(2)
        for button in icons.titlebar_buttons(dock):
            name = str(button.objectName())
            self.assertFalse(button.icon().isNull(),
                             "%s stayed empty after arming" % name)
            self.assertTrue(icons.is_armed(button), name)
            self.assertGreaterEqual(button.height(), 10,
                                    "%s stayed %dx%d after arming"
                                    % (name, button.width(), button.height()))
            probe = _GrabProbe(button)
            self.assertGreaterEqual(probe.count(ink), 8,
                                    "%s stayed invisible after arming: %s"
                                    % (name, probe.summary(ink)))

    def test_the_glyph_survives_a_float(self):
        """Floating is the state that wipes a one-time icon, and the guard is what keeps it.

        ``QDockWidget`` re-reads its style's title pixmaps inside ``setFloating``, after the last
        event the dock itself is handed, so arming from ``TabPanel.event()`` loses that race: a
        dock armed once and floated came back with 0 ink pixels on both buttons; widening the
        dock-level event list to ParentChange and
        LayoutRequest changed nothing.  :func:`arm_titlebar` therefore leaves a filter on
        each button that re-puts the glyph before it paints.  That filter has to be able to say
        "already armed" cheaply, because ``setIcon`` posts an ``update``: the test is on
        ``QIcon.cacheKey()``, since PySide6 compares a ``QIcon`` by wrapper identity, which is true
        of nothing and would turn the paint hook into a repaint loop.

        The gate is therefore the painted corner, which is what the user sees, and not the resting
        ``icon()``: after a float the button can still hold the pixmap Qt wrote while the button has
        not been drawn since, and the first draw is where the guard puts the theme's glyph back.
        """
        panel = self._panel()
        ink = theme_module.PALETTE["fg"]
        panel.setFloating(True)
        _pump(3)
        for name in (icons.CLOSE_BUTTON_NAME, icons.FLOAT_BUTTON_NAME):
            button = _dock_button(panel, name)
            self.assertIsNotNone(button, "%s vanished with the float" % name)
            probe = _GrabProbe(button)
            self.assertGreaterEqual(probe.count(ink), 8,
                                    "%s painted the platform glyph: %s" % (name, probe.summary(ink)))
            self.assertLess(probe.count(ink), probe.width * probe.height,
                            "%s painted a filled box: %s" % (name, probe.summary(ink)))
        panel.setFloating(False)
        _pump(3)
        back = _dock_button(panel, icons.CLOSE_BUTTON_NAME)
        self.assertIsNotNone(back, "the dock came back without its title button")
        self.assertGreaterEqual(_GrabProbe(back).count(ink), 8,
                                "un-floating lost the glyph: %s" % back.size())
        self.assertTrue(icons.is_armed(back), "the docked corner is not the armed glyph")

    def test_the_drawn_glyph_survives_a_repolish_and_the_old_trick(self):
        """The corner is armed, not asked for: re-polishing cannot take it back.

        An icon set on a button once used to be wiped by the next polish, which is what the sheet
        re-asking its style on every theme change did to the corner (the icon came back ``null``
        and the geometry collapsed to 18x4).  Arming after the event is what the fix is built on,
        and the second half of this case is the proof it works through the *reason* the corner went
        missing: the two ``none`` properties are re-applied to the live app, and the panel keeps the
        theme's glyph, because the dock re-puts it there instead of asking the sheet, which is the
        case a re-applied ``none`` property still holds the corner.
        """
        panel = self._panel()
        before = _dock_button(panel, icons.CLOSE_BUTTON_NAME)
        self.assertIsNotNone(before)
        ink = theme_module.PALETTE["fg"]
        baseline = _GrabProbe(before).count(ink)
        self.assertGreaterEqual(baseline, 8, before.size())
        self.app.setStyleSheet(theme_module.build_qss() + " QWidget { margin: 0px; }")
        _pump(4)
        after = _dock_button(panel, icons.CLOSE_BUTTON_NAME)
        self.assertIsNotNone(after, "the re-polish destroyed the title button")
        self.assertIs(after, before, "Qt rebuilt the button, so the comparison moved")
        self.assertGreaterEqual(_GrabProbe(after).count(ink), baseline,
                                "the glyph shrank across the polish")
        self.assertTrue(icons.is_armed(after), "the re-polish moved the icon")
        self._sheet(self.OLD_TITLEBAR)
        _pump(4)
        self.assertTrue(icons.is_armed(after), "the old properties took the glyph back")
        self.assertGreaterEqual(_GrabProbe(after).count(ink), baseline,
                                "the old properties hid the corner again")
        self.assertGreaterEqual(after.height(), 10, "%dx%d" % (after.width(), after.height()))

    # -- the row's two marks ---------------------------------------------
    def _canvas_probe(self, draw, box: QRect, color: str, **kwargs) -> _GrabProbe:
        """One ``paint_*`` call alone on a transparent field, so nothing else can be counted.

        The canvas is the box's own extent from the origin, which keeps the inset the delegate
        applies to the fold rectangle -- a glyph is judged where it is actually painted, and the
        marks are anchored to their box's centre.
        """
        canvas = QImage(box.right() + 1, box.bottom() + 1, QImage.Format_ARGB32_Premultiplied)
        canvas.fill(Qt.transparent)
        draw(canvas, box, color, **kwargs)
        return _GrabProbe.from_pixmap(canvas)

    def test_the_fold_triangle_has_three_equal_sides(self):
        """CONTRACT.md 10.47: the mark is equilateral, and that is a claim about the path.

        Every surface that draws a fold reaches :func:`icons._fold_path` through ``_paint_fold``
        -- the outline's two states, the combo's affordance, the HUD's three rows and
        ``arrow_pixmap`` -- so the three sides being one length is checked where it is decided,
        exactly, rather than inferred from a raster that can only land a 7.79 pixel height on
        whole rows.  The centering is here too, because it is what makes the quarter turn land
        the shape back on its own grid instead of off by half a pixel.
        """
        for span in range(2, icons.FOLD_SPAN + 1):
            half = float(span) + 0.5
            path = icons._fold_path(half)
            points = [(path.elementAt(index).x, path.elementAt(index).y)
                      for index in range(3)]
            sides = [
                ((points[index][0] - points[(index + 1) % 3][0]) ** 2 +
                 (points[index][1] - points[(index + 1) % 3][1]) ** 2) ** 0.5
                for index in range(3)]
            self.assertAlmostEqual(sides[0], sides[1], delta=1e-9, msg=span)
            self.assertAlmostEqual(sides[1], sides[2], delta=1e-9, msg=span)
            self.assertAlmostEqual(sides[0], 2.0 * half, delta=1e-9, msg=span)
            rise = points[2][1] - points[0][1]
            self.assertAlmostEqual(rise / (2.0 * half), icons.FOLD_RISE, places=9, msg=span)
            # Centred on the origin on both axes, which is the half turn the fold mark keeps.
            self.assertAlmostEqual((points[0][1] + points[2][1]) / 2.0, 0.0, places=9, msg=span)
            self.assertAlmostEqual((points[0][0] + points[1][0]) / 2.0, 0.0, places=9, msg=span)
            self.assertAlmostEqual(points[2][0], 0.0, places=9, msg=span)

    def test_the_fold_marks_are_one_triangle_turned_a_quarter(self):
        """CONTRACT.md 10.44 and 10.47: the two fold states carry the same mark at the same size.

        The outline used to taper one pixel per row, which makes a triangle twice as wide as it is
        tall: the open branch read as a smudge and the closed one as a different, smaller shape, so
        folding changed the bulk of the control.  10.47 then squared the mark on its three sides,
        so its height is ``sqrt(3) / 2`` of its base rather than the base again, and a path turned
        through a quarter is congruent by construction -- which is measurable as coverage, the
        pixels the mark leaves on its field, in both orientations at once.
        """
        ink = theme_module.PALETTE["fg_dim"]
        box = QRect(0, 0, BRANCH_W, row_height(theme_module.FONT_SIZE)).adjusted(2, 3, -2, -3)
        self.assertGreaterEqual(box.width(), 5, box)
        down = self._canvas_probe(icons.paint_arrow, box, ink)
        right = self._canvas_probe(icons.paint_right_arrow, box, ink)
        down_rows = [value for value in down.row_widths(ink, coverage=True) if value]
        right_cols = [value for value in right.col_widths(ink, coverage=True) if value]
        self.assertEqual(down_rows, right_cols,
                         "%r vs %r" % (down.row_widths(ink, coverage=True),
                                       right.col_widths(ink, coverage=True)))
        self.assertEqual(
            [value for value in down.col_widths(ink, coverage=True) if value],
            [value for value in right.row_widths(ink, coverage=True) if value],
            "%r vs %r" % (down.col_widths(ink, coverage=True),
                          right.row_widths(ink, coverage=True)))
        self.assertEqual(down.count(ink, coverage=True), right.count(ink, coverage=True),
                         down.summary(ink))
        self.assertGreaterEqual(down.count(ink, coverage=True), 20, down.summary(ink))
        # The exact core comes out one pixel apart -- 34 down, 33 right -- because the rotated
        # path lands its edges on different rows.  Coverage is the congruent half (10.46).
        self.assertLessEqual(abs(down.count(ink) - right.count(ink)), 1,
                             "%d / %d" % (down.count(ink), right.count(ink)))
        self.assertGreaterEqual(down.count(ink), 20, down.summary(ink))
        # Equilateral, and the raster says so: nine pixels of base, seven rows of exact ink to the
        # point, where 10.44's square mark measured nine rows of [9, 7, 7, 5, 5, 3, 3, 1, 1].
        exact = [value for value in down.row_widths(ink) if value]
        self.assertEqual(exact, [9, 7, 6, 5, 4, 2, 1], down.row_widths(ink))
        self.assertLess(len(exact), max(exact), exact)
        self.assertEqual(down_rows[0], max(down_rows), down_rows)
        self.assertEqual(down_rows[-1], 1, down_rows)
        self.assertTrue(down.tapering(ink), down.summary(ink))
        self.assertFalse(down.filled_block(ink), down.summary(ink))
        self.assertFalse(right.filled_block(ink), right.summary(ink))
        # One color, and the box's corners left clear: no second hue, no frame (10.32).  The set
        # equality is what the raster glyph could afford; the path is judged by ``stray_colors``,
        # which still reports an accent that wandered onto an ink mark and still bounds how far
        # the blending reaches.
        for probe in (down, right):
            self.assertEqual(probe.stray_colors(ink), set(), probe.summary(ink))
            # Six values and all of them this ink: the asked-for gray, the shades the
            # anti-aliasing mixed with the field, and the clear corners.  10.46 bounded it at
            # three; the steeper slant leaves more half-covered pixels, and ``stray_colors`` is
            # the assertion that still means "one color" rather than a count of them.
            self.assertLessEqual(len(probe.only_colors()), 6, probe.summary(ink))
            self.assertEqual(probe.value(0, 0), "clear")

    def test_the_two_eye_states_are_two_shapes_not_one_fill(self):
        """CONTRACT.md 10.44: undrawn inks nothing above its seam, drawn carries a pupil.

        The old mark was a lid with a square inside it, and the square was the only difference
        between the states, so the toggle that says what is on the frame looked the same either
        way.  The closed form is one lid across the lower half of the box; the open form is the
        almond with a 3x3 pupil, which is the heavier mark because "drawn" is the state worth
        seeing at the end of a long row.  Where the pixels sit is the claim, so the case counts
        halves of the box rather than totals, and mirrors the columns because an asymmetric arc is
        the way this shape breaks.

        Both states draw with one pen and one line at a time (ruling 10.48).  The closed form used
        to carry a second arc 0.9 pixels under the first, which fused into a band of four and read
        as the open eye's outline drawn twice as thick; separating them fixed the weight and drew an
        eyelid crease instead, so the second arc went away.
        """
        ink = theme_module.PALETTE["fg"]
        box = QRect(0, 0, EYE_W, row_height(theme_module.FONT_SIZE))
        center = box.center()
        opened = self._canvas_probe(icons.paint_eye, box, ink, open=True)
        closed = self._canvas_probe(icons.paint_eye, box, ink, open=False)
        above = QRect(0, 0, box.width(), center.y())
        pupil = QRect(center.x() - 1, center.y() - 1, 3, 3)
        self.assertEqual(closed.count_in(ink, above), 0,
                         "a closed eye painted an upper lid: %r" % closed.row_widths(ink))
        self.assertGreaterEqual(opened.count_in(ink, above), 8,
                         "an open eye painted no upper lid: %r" % opened.row_widths(ink))
        self.assertEqual(opened.count_in(ink, pupil), 9,
                         "the pupil is missing: %r" % opened.row_widths(ink))
        self.assertLess(closed.count_in(ink, pupil), 9,
                        "a closed eye holds a pupil: %r" % closed.row_widths(ink))
        self.assertGreater(opened.count(ink), closed.count(ink),
                           "%s / %s" % (opened.summary(ink), closed.summary(ink)))
        self.assertGreater(closed.count(ink), 8, closed.summary(ink))
        # The weight, measured down the middle column and six columns either side of it, where a
        # lid runs horizontally: the almond crosses its upper lid, the pupil and the lower lid --
        # [2, 5, 2] -- and the closed form crosses its one lid -- [2].  Two pixels of ink per line
        # in both states and one line in the lighter one, which is the whole claim: the fused pair
        # this replaced reported one band of four, and the pair held apart reported [2, 2].
        opened_runs = opened.runs_at(center.x(), ink, coverage=True)
        closed_runs = closed.runs_at(center.x(), ink, coverage=True)
        self.assertEqual(opened_runs, [2, 5, 2], opened.summary(ink))
        self.assertEqual(closed_runs, [2], closed.summary(ink))
        for step in range(-3, 4):
            if step:
                self.assertEqual(closed.runs_at(center.x() + step, ink, coverage=True), [2],
                                 "column %+d of the closed lid is not one line" % step)
        for probe in (opened, closed):
            columns = [value for value in probe.col_widths(ink) if value]
            # Mirrored, but only to the pixel the rasterizer could reach: an almond built from two
            # arcs lands each of its columns on one of two candidate pixels, and the closed eye
            # came back exactly symmetric while the open one differed by one -- ``[... 6, 5, 9 ...]``
            # against ``[... 9, 4, 6 ...]``.  A lopsided arc, which is the way this shape actually
            # breaks, steps by more than that.
            skew = [abs(first - second) for first, second in zip(columns, columns[::-1])]
            self.assertLessEqual(max(skew), 1,
                                 "the almond is lopsided: %r" % probe.col_widths(ink))
            widths = [value for value in probe.row_widths(ink) if value]
            self.assertLess(max(widths), box.width(), "the glyph spans its whole zone")
            self.assertEqual(probe.only_colors(), set(["clear", ink.lower()]),
                             probe.summary(ink))


class TestMenuCheckBoxInset(unittest.TestCase):
    """Every dropdown check box is inset, not welded to the menu edge (the user's ruling).

    The sheet had the box at 0 px from the menu's own 1px frame while its row gave it 5 px
    above and below, so the two borders read as one line and the box looked cut off.  The bar
    here is the inset the sheet declares at the left, measured on pixels and related to the
    vertical pair the row's own height makes -- in the same spirit as ``TestThemedIcons``: a
    stylesheet text match cannot see where Qt actually parked the subcontrol.

    The only thing the cases change about the committed sheet is the box's *fill*, to a colour
    the sheet never uses, because the black 1px border of an unchecked box is the same black as
    the menu frame and the label ink.  A fill colour moves no geometry.
    """

    #: Not in PALETTE, so every pixel of it is the box.
    ISOLATE = "#ff00ff"

    def setUp(self):
        self.app = _app()
        self.addCleanup(theme_module.apply_theme, self.app)
        self.app.setStyleSheet(theme_module.build_qss() + (
            " QMenu::indicator, QMenu::indicator:checked { background: %s; }" % self.ISOLATE))

    def _gaps(self, menu):
        """White pixels between the check box and the menu edge, its row top and its row bottom.

        The menu draws a 1px frame, so the content area starts at 1 on every side; the box's
        own 1px border sits one pixel outside the isolated fill.  Both are subtracted.

        The sheet is cut to the menu's own ``sizeHint`` rather than to ``menu.size()``: a menu
        nobody has popped up yet carries whatever box Qt left on it (this desktop answered 640x440
        for a two-row menu), and the surface the ruling is about is the hinted one.
        """
        hint = menu.sizeHint()
        probe = _GrabProbe(menu, QRect(0, 0, hint.width(), hint.height()))
        box = probe.bbox(self.ISOLATE)
        self.assertIsNotNone(box, "no check box was painted at all: %s"
                             % probe.summary(self.ISOLATE, "#000000"))
        x0, y0, x1, y1 = box
        return {"left": x0 - 1 - 1, "top": y0 - 1 - 1,
                "bottom": (probe.height - 2) - (y1 + 1), "box": box}

    def _menu(self, *labels):
        menu = QMenu()
        for label in labels:
            action = menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(label == labels[0])
        self.addCleanup(_destroy, menu)
        return menu

    def test_a_checkable_row_insets_the_box_as_much_as_it_pads_it(self):
        """The box keeps the sheet's own inset at the left and never less of it above or below.

        ``SPACING - 1`` is the ``margin-left`` the sheet gives ``QMenu::indicator``: the pixel the
        box's own border already carries is subtracted, so the white between box and menu frame
        equals the white the row's padding gives above and below it, and that is what measured
        5 / 5 / 5 under the offscreen plugin.  A Windows desktop row is taller than the 12 px box
        by more than the sheet's padding, because the native style sizes a menu row from the font
        it draws, and the box is centred in the row it is given: the same menu reads 5 at the left
        and 7 above and below there.  The left inset is what the sheet decides, so it is pinned to
        the declared value; the vertical pair is what centering decides, so it is pinned as the
        relation that has to hold on every platform -- equal above and below, and no tighter than
        the sheet's own inset.  The defect this case was written for, a box welded to the menu
        frame, fails the first of them on any platform.
        """
        inset = theme_module.SPACING - 1
        gaps = self._gaps(self._menu("Tabs", "Stacked"))
        self.assertEqual(gaps["left"], inset,
                         "the box is inset %d px at the left, not the sheet's %d px: %r"
                         % (gaps["left"], inset, gaps))
        self.assertEqual(gaps["top"], gaps["bottom"],
                         "the box is not centred in its row: %r" % (gaps,))
        self.assertGreaterEqual(gaps["top"], inset,
                                "the box is tighter to its row than the sheet insets it: %r"
                                % (gaps,))
        self.assertGreaterEqual(gaps["left"], 1,
                                "the box still touches the menu frame: %r" % (gaps,))

    def test_the_layout_menu_of_a_live_window_is_inset_too(self):
        """The menu the ruling names, built by the window rather than by this file.

        A menu owned by a live ``QMainWindow`` is polished through the window's style chain, so
        this is the case that says the product's rows are inset rather than a detached ``QMenu``.
        The other product menus were read the same way once by hand and agree: the Render
        submenu and the HUD's layers menu, which carries a local ``QMenu`` block of its own on
        the dark panel, both measure 5 / 5 / 5.  The relation
        is the same one :meth:`test_a_checkable_row_insets_the_box_as_much_as_it_pads_it` states,
        for the same reason: the sheet decides the left inset, the row's font decides the vertical
        pair.
        """
        inset = theme_module.SPACING - 1
        window = QMainWindow()
        window.resize(420, 260)
        self.addCleanup(_destroy, window)
        menu = window.menuBar().addMenu("Layout")
        self.addCleanup(_destroy, menu)
        for label in ("Tabs", "Stacked"):
            action = menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(label == "Tabs")
        gaps = self._gaps(menu)
        self.assertEqual(gaps["left"], inset, "the Layout menu box is inset %r" % (gaps,))
        self.assertEqual(gaps["top"], gaps["bottom"], "the Layout menu box is inset %r" % (gaps,))
        self.assertGreaterEqual(gaps["top"], inset, "the Layout menu box is inset %r" % (gaps,))


class _EvidenceFacade(object):
    """A frame door that declares CONTRACT.md 10.32's ``pixel_evidence`` keyword.

    Every call is recorded as ``(door, width, height, evidence)``, which is what lets a case
    count frames, name the route the tab chose and read whether evidence was asked for -- the
    three claims the ruling makes about the pump.  The reply deliberately carries no ``pixels``
    block when evidence is off: that is the shape dev4's controller answers with, and it is the
    shape that used to send the tab chasing ``stats()`` on every tick.
    """

    def __init__(self, *, ms: float = 3.5) -> None:
        self.ms = float(ms)
        self.calls: List[tuple] = []
        self.stats_calls = 0

    def render_to_target(self, width: int, height: int, *,
                         pixel_evidence: bool = True) -> dict:
        self.calls.append(("render_to_target", int(width), int(height),
                           bool(pixel_evidence)))
        return self._reply(width, height, pixel_evidence)

    def render(self, width: int, height: int) -> dict:
        self.calls.append(("render", int(width), int(height), None))
        return self._reply(width, height, True)

    def _reply(self, width: int, height: int, evidence: bool) -> dict:
        payload = {"ms": self.ms, "width": int(width), "height": int(height),
                   "asset": "C:/data/a.atree", "pixels": {}}
        if evidence:
            payload["pixels"] = {"width": int(width), "height": int(height),
                                 "covered_pixels": 42, "coverage": 0.5}
        return payload

    def stats(self) -> dict:
        self.stats_calls += 1
        return {"pixels": {"covered_pixels": 99, "coverage": 0.9}}


class _KwargsFacade(_EvidenceFacade):
    """The same keyword reached through ``**extra`` instead of a named parameter."""

    def render_to_target(self, width: int, height: int, **extra) -> dict:
        self.calls.append(("render_to_target", int(width), int(height),
                           bool(extra.get("pixel_evidence", True))))
        return self._reply(width, height, "pixel_evidence" not in extra
                           or bool(extra["pixel_evidence"]))


class _BlindFacade(_EvidenceFacade):
    """A frame door that does not know the keyword yet: today's merged controller.

    The capability probe exists for this shape.  :func:`facade_attempt` swallows the
    ``TypeError`` an unknown keyword raises, so passing it blindly would move the tab from
    ``render_to_target`` onto ``render`` -- a different frame path, chosen because of a keyword
    nobody honored.  The doubles the rest of this file uses have this same signature.
    """

    def render_to_target(self, width: int, height: int) -> dict:
        self.calls.append(("render_to_target", int(width), int(height), None))
        return self._reply(width, height, True)


class TestInteractiveFrameEvidence(unittest.TestCase):
    """CONTRACT.md 10.32: an interactive frame is presented, not measured.

    The pump is the frame path a user feels, so it asks the controller's documented door once
    per frame and says "no evidence" while it does.  Pixel evidence has exactly one entry point
    left, :meth:`ViewportTab.last_pixels`, and a door that has not declared the keyword must
    keep the route it has.  Fake doors only: no window, no GPU, no asset file.
    """

    def setUp(self):
        self.app = _app()

    def _tab(self, facade) -> ViewportTab:
        tab = ViewportTab(controller=facade)
        self.addCleanup(_destroy, tab)
        tab.resize(320, 240)
        return tab

    def _frames(self, tab: ViewportTab, count: int) -> int:
        """Drive ``count`` pump ticks, one interaction each.

        :meth:`ViewportTab.step` runs the tick body directly, and the tick body is the idle
        gate: one pending request is one frame.  Marking dirty per tick is what a drag does
        from the outside, so this asks for ``count`` frames instead of counting the one the
        tab was already owed.
        """
        for _ in range(int(count)):
            tab.mark_dirty()
            tab.step(1)
        return tab._frame_count

    def test_the_pump_asks_once_per_frame_without_evidence(self):
        facade = _EvidenceFacade()
        tab = self._tab(facade)
        self.assertEqual(self._frames(tab, 3), 3, facade.calls)
        doors = [call for call in facade.calls if call[0] != "render"]
        self.assertEqual(len(facade.calls), 3, facade.calls)
        self.assertEqual(len(doors), 3, facade.calls)
        self.assertTrue(all(call[0] == "render_to_target" for call in facade.calls),
                        "the pump left the documented door: %r" % (facade.calls,))
        self.assertTrue(all(call[3] is False for call in facade.calls),
                        "an interactive frame asked for evidence: %r" % (facade.calls,))
        self.assertEqual(tab.frame_source(), "render_to_target", tab.snapshot())
        self.assertEqual(tab.snapshot()["frames"], 3, tab.snapshot())

    def test_no_stats_call_lands_on_the_frame_path(self):
        """A reply that says "no evidence" must not send the tab asking for any.

        ``stats()`` is a full controller status report -- backends, camera, metrics, counters.
        It is the right answer for a canvas draw that returns a bare number and has no block by
        contract, and it is the wrong thing to chase on every tick because a dict came back
        without one.
        """
        facade = _EvidenceFacade()
        tab = self._tab(facade)
        self.assertEqual(self._frames(tab, 4), 4, facade.calls)
        self.assertEqual(facade.stats_calls, 0, facade.calls)
        self.assertEqual(tab.last_pixels().get("covered_pixels"), 42, tab.snapshot())

    def test_last_pixels_is_the_only_forced_evidence_entry(self):
        facade = _EvidenceFacade()
        tab = self._tab(facade)
        self.assertEqual(self._frames(tab, 2), 2, facade.calls)
        self.assertEqual(len(facade.calls), 2, facade.calls)
        pixels = tab.last_pixels()
        self.assertEqual(len(facade.calls), 3, facade.calls)
        self.assertEqual(facade.calls[-1][0], "render_to_target", facade.calls)
        self.assertTrue(facade.calls[-1][3], "the forced entry did not ask for evidence")
        self.assertEqual(pixels.get("covered_pixels"), 42, pixels)
        # Held afterwards: a second reader of the same frame costs no second GPU submit.
        again = tab.last_pixels()
        self.assertEqual(len(facade.calls), 3, facade.calls)
        self.assertEqual(again.get("covered_pixels"), 42, again)

    def test_a_door_without_the_keyword_keeps_the_documented_route(self):
        """The capability gate, in both shapes of the same answer.

        A door with a fixed signature is called exactly as before -- no keyword, same door --
        and a door that takes ``**extra`` is told evidence is off.  Neither one ever falls
        through to ``render``, which is the route change the blind call would have caused.
        """
        for factory in (_BlindFacade, _KwargsFacade):
            facade = factory()
            tab = self._tab(facade)
            self.assertEqual(self._frames(tab, 2), 2, facade.calls)
            self.assertEqual([call[0] for call in facade.calls],
                             ["render_to_target", "render_to_target"],
                             "%s moved the tab off the door" % factory.__name__)
            if factory is _BlindFacade:
                self.assertTrue(all(call[3] is None for call in facade.calls), facade.calls)
            else:
                self.assertTrue(all(call[3] is False for call in facade.calls), facade.calls)
            self.assertEqual(tab.frame_source(), "render_to_target", factory.__name__)

    def test_one_frame_is_read_back_from_the_gpu_once(self):
        """The bitmap route's readback is memoized per frame, and not reused across draws.

        ``_blit_bitmap`` already refuses to push the same frame twice; what it could not
        prevent was two *different* readers in one tick each downloading the same texture.  The
        export path is the one caller that must not accept a held array -- it has just drawn a
        frame this tab does not count -- so ``reuse=False`` is asserted as a second read.
        Nothing is shown here, so no canvas is mounted and the pump itself never reads: every
        count below belongs to an explicit caller, which is what makes the delta meaningful.
        """
        renderer = _PixelRenderer()
        tab = self._tab(_EvidenceFacade())
        tab._renderer = renderer
        self.assertEqual(self._frames(tab, 1), 1, renderer.read_count)
        self.assertEqual(renderer.read_count, 0, renderer.read_count)
        first = tab._readback_array()
        self.assertIsNotNone(first, tab.snapshot())
        self.assertEqual(renderer.read_count, 1, renderer.read_count)
        self.assertIs(tab._readback_array(), first, "the second reader re-downloaded the frame")
        self.assertEqual(renderer.read_count, 1, renderer.read_count)
        self.assertEqual(self._frames(tab, 1), 2, renderer.read_count)
        second = tab._readback_array()
        self.assertIsNot(second, first, "a new frame reused the held array")
        self.assertEqual(renderer.read_count, 2, renderer.read_count)
        self.assertIsNot(tab._readback_array(reuse=False), first,
                         "an export accepted the held array")
        self.assertEqual(renderer.read_count, 3, renderer.read_count)
        tab.dispose()
        self.assertIsNone(tab._readback_memo, "a disposed tab still holds a frame")


class TestProbeGrid(unittest.TestCase):
    """The instruments are measured too, so a green pixel ruling means what it claims.

    Every ink ruling in this file is taken through :func:`_logical_surface` and
    :func:`_logical_image`, both of which convert.  A probe that answered in device pixels would not
    fail loudly: it would report twice the rows and half the runs, and the shape assertions written
    against the logical grid would start measuring a picture that no ruling describes.  These two
    cases pin the unit of the ruler rather than the thing it measures.
    """

    def setUp(self):
        self.app = _app()

    def test_a_widget_probe_answers_the_grid_the_widget_was_laid_out_on(self):
        """40x24 logical is 40x24 to the probe, and a rectangle of it is that rectangle.

        A child at a fixed geometry, because that is what every ruling here measures -- a
        viewport, a button, a combo -- and a top-level window is not the same object: the window
        manager hands a shown bare ``QWidget`` its own minimum width (measured 121 px for a widget
        asked to be 40), so the number asserted would be the platform's floor rather than the grid.
        ``QWidget.grab()`` is asked for alongside, because on a screen whose ratio is not one the
        two differ by that factor -- and that difference is the whole reason the probe does not use
        the grab.  Where the platform answers ratio 1.0 the pair coincides, which is asserted
        rather than assumed so the case still reports something honest on a plain display.
        """
        host = QWidget()
        child = QWidget(host)
        self.addCleanup(_destroy, child, host)
        child.setGeometry(6, 4, 40, 24)
        host.resize(240, 160)
        host.show()
        _pump(2)
        probe = _GrabProbe(child)
        self.assertEqual((probe.width, probe.height), (40, 24), probe.summary("ink"))
        sub = _GrabProbe(child, QRect(2, 2, 20, 12))
        self.assertEqual((sub.width, sub.height), (20, 12), sub.summary("ink"))
        raw = child.grab()
        ratio = float(child.devicePixelRatioF())
        if ratio > 1.0 + 1e-9:
            self.assertGreater(raw.width(), probe.width,
                               "ratio %s grab came back at the logical width" % ratio)
        else:
            self.assertEqual(raw.width(), probe.width, (raw.width(), ratio))

    def test_an_image_probe_untags_a_ratio_and_leaves_a_plain_image_alone(self):
        """A device-pixel-tagged image is brought to the grid; a ratio 1.0 image is untouched.

        :func:`_logical_image` is the only conversion available for a pixmap that is already
        painted, and it rounds: 24 device pixels at ratio 1.75 answer 14 logical ones, and the
        image keeps a ratio of 1.0 afterwards so nothing downstream scales it a second time.  An
        image already on the grid is returned as it came -- the icons in this suite are drawn at
        ratio 1.0, and a conversion that resized them would make every glyph measurement wrong in
        the same direction on one platform only.
        """
        tagged = QImage(24, 24, QImage.Format_ARGB32_Premultiplied)
        tagged.fill(QColor("#20242a"))
        tagged.setDevicePixelRatio(1.75)
        moved = _logical_image(tagged)
        self.assertEqual((moved.width(), moved.height()), (14, 14), (moved.width(), moved.height()))
        self.assertAlmostEqual(float(moved.devicePixelRatio()), 1.0, places=6)
        flat = QImage(14, 14, QImage.Format_ARGB32_Premultiplied)
        flat.fill(QColor("#20242a"))
        kept = _logical_image(flat)
        self.assertEqual((kept.width(), kept.height()), (14, 14), (kept.width(), kept.height()))
        self.assertAlmostEqual(float(kept.devicePixelRatio()), 1.0, places=6)
        probe = _GrabProbe.from_pixmap(tagged)
        self.assertEqual((probe.width, probe.height), (14, 14), probe.summary("ink"))


class _TimedResult(unittest.TextTestResult):
    """Per test wall clock, so the suite can prove it fits the time budget."""

    def startTest(self, test):
        self._timings = getattr(self, "_timings", [])
        self._started = time.perf_counter()
        super().startTest(test)

    def stopTest(self, test):
        self._timings.append(
            ((time.perf_counter() - self._started) * 1000.0,
             "{0}.{1}".format(test.__class__.__name__,
                              getattr(test, "_testMethodName", "setUpClass"))))
        super().stopTest(test)


#: Set to 2 for a normal run, 1 when only the timing summary matters.
VERBOSITY = 2
#: Hard ceiling for the whole offscreen UI process, in seconds.  CONTRACT.md section
#: 10.8 pays the UI tier 16 s of the 45 s default run; this file carries no GPU child, so it
#: has always held itself well inside its share.  Every pair figure quoted below is history:
#: this file shared that allocation with a second UI suite until round 9 retired it, and the
#: tier's UI seconds are now this module plus dev6's warm-up suite.  3.0 s was set when the
#: file last measured 2.3 s.  The CONTRACT.md 10.20 close-path cases (``TestFirstFrameAfterClose``)
#: and the empty-resize pixel case (``TestEmptyViewportResize``) build real windows with a
#: mounted canvas, which put the measured run at 3.02-3.21 s, so the ceiling moved to 3.4 s
#: rather than cutting an assertion.  When the row sweeps and the alpha_clip case were added
#: the run crossed the ceiling, so the same commit trimmed waits instead of assertions: the
#: idle-stop confirmation window went 250 ms -> 160 ms (still 16 ticks at the 10 ms interval
#: and still longer than the 150 ms idle threshold it is checking) and the two resume cases
#: idle at 60 ms instead of 120 ms, which measures 3.10-3.17 s.  The pair sat inside the 10.8
#: allocation then, and a change here had to be checked against the other file.
#: Requirement 1's two entry point gates (phase 12) cost 110 ms for the pair, paid for by
#: retuning the idle stop case rather than moving an assertion: it now drops to the 60 ms
#: threshold the two resume cases already use *after* a frame has landed, so no window a
#: render has to be produced inside got shorter, and its confirmation stays at nine 10 ms
#: ticks.  That was not enough to keep the ceiling honest.  Forty standalone runs of the
#: finished file: sixteen while the team was loading the box measured 3.26-3.56 s with a
#: 3.32 s median and six of them crossed 3.4 s, twenty four on a quiet box measured
#: 3.25-3.42 s with a 3.30 s median.  Every one of the forty reported 167 tests, 0 failures
#: and 0 errors, so the ceiling was complaining about the box, not about a test.  The
#: delivered tier says the same thing from the other side - it times this suite at 3.195 s
#: in one process and the merged phase 11 run recorded 3.621 s of process wall for it - so
#: the ceiling moves to 3.8 s instead of an assertion being cut.
#: The pair sat inside the 10.8 allocation then: 3.8 s here plus the 5.49 s the same run
#: measured for the retired suite is 9.3 s of the 16 s they shared.  What this
#: number does not bound is contention - a deliberately saturated box (24 spinners plus two
#: concurrent delivered runs) took 18.70 s and reported only this ceiling.
#: Ruling 10.36 replaced the graph panel and the picker with the outliner, and the suite
#: grew with it: 190 tests now, of which ``TestHierarchyOutline`` costs 570 ms and
#: ``TestCameraFlight`` 141 ms.  Those are the behaviours the ruling asks for (row painting,
#: multi-select with subtrees, the badge menu, the visibility column, the hand-off to the
#: camera flight), so the honest option was the ceiling, not a shorter wait: five standalone
#: runs of the finished file measured 4.26-4.48 s with 190 tests, 0 failures and 0 errors
#: every time, and the ten runs taken while the work was still landing reached 4.55 s.  The
#: ceiling moves to 4.6 s on that evidence.  It is a ceiling, not a share: that delivered run
#: billed this file 4.03 s and the retired suite 5.55 s, which is 9.58 s of the 11 s the 10.26
#: re-cut gave the pair (the 16 s in the paragraph above predates that re-cut, and the retired
#: suite's own ceiling note carried the current split).
#: The material editor grew a shading model picker, one widget row per authored parameter
#: and the .T3D load door, so the panel is built four more times per run: five standalone
#: runs of the finished file measured 4.32-5.00 s with 194 tests, 0 failures and 0 errors
#: every time, and ``TestMaterialEditor`` accounts for 280 ms of it (it was 221 ms before).
#: The spread between the fastest and slowest of those five is larger than the class cost,
#: which is the same box noise the paragraphs above record, so the ceiling moves to 5.2 s
#: rather than a case being cut.
#: Round 9 retired the suite every pair figure above compares this file to, and left this
#: number alone on purpose.  Measured on 56b44a5 with no platform exported, a direct run of the
#: finished file takes 7.90 s for 281 tests, 0 failures and 0 errors, and the delivered tier
#: times the same module at 17.72 s with QT_QPA_PLATFORM=windows: the guard is complaining about
#: the pixel gates round 8 added, not about a case, and it only ever bites on a direct run,
#: because the tier loader measures the suite against its own budget and never reads this
#: constant.  Re-cutting it is a CONTRACT.md 10.8 allocation decision with a different owner.
TIME_BUDGET_S = 5.2
#: Live top level widgets after the suite.  Every fixture owns the windows it builds
#: and destroys them through ``_destroy``, and the count is taken after a DeferredDelete
#: flush, so nothing at all is allowed to survive.
WIDGET_BUDGET = 0


def _print_timing(result, elapsed: float, leaked: int = 0) -> None:
    timings = getattr(result, "_timings", []) or []
    total = sum(ms for ms, _ in timings)
    print("\nUI tests finished in {0:.2f} s (budget {1:.1f} s)".format(
        elapsed, TIME_BUDGET_S))
    print("tests run: {0}  failures: {1}  errors: {2}  skipped: {3}".format(
        result.testsRun, len(result.failures), len(result.errors),
        len(result.skipped)))
    print("timed body: {0:.0f} ms over {1} tests, process {2:.0f} ms, "
          "live widgets {3} (budget {4})".format(
              total, len(timings), elapsed * 1000.0, leaked, WIDGET_BUDGET))
    for ms, name in sorted(timings, reverse=True)[:10]:
        print("  slowest  {0:8.1f} ms  {1}".format(ms, name))
    by_class = {}
    for ms, name in timings:
        key = name.split(".")[0]
        by_class[key] = by_class.get(key, 0.0) + ms
    for name, ms in sorted(by_class.items(), key=lambda kv: -kv[1]):
        print("  class    {0:8.1f} ms  {1}".format(ms, name))


def _exit_code(result, elapsed: float, leaked: int = 0) -> int:
    if elapsed >= TIME_BUDGET_S:
        print("FAIL: over the time budget")
        return 1
    if leaked > WIDGET_BUDGET:
        print("FAIL: {0} top level widgets outlived their fixture: {1}".format(
            leaked, _live_top_names() or "unnamed"))
        return 1
    return 0 if result.wasSuccessful() else 1


def _remove_temp_dir() -> None:
    import shutil
    if os.path.isdir(_TMP_DIR):
        shutil.rmtree(_TMP_DIR, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
