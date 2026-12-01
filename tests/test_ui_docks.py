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
    QEvent, QMimeData, QPoint, QPointF, QSettings, Qt, QUrl,
)
from PySide6.QtGui import QColor, QImage, QWheelEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QAbstractButton, QApplication, QCheckBox, QComboBox, QDockWidget, QGraphicsItem, QGroupBox,
    QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMainWindow, QPushButton,
    QRadioButton, QStyle, QToolButton, QWidget,
)
import shiboken6  # noqa: E402

from atreeviewer.ui import icons  # noqa: E402
from atreeviewer.ui import status_text  # noqa: E402
from atreeviewer.ui import theme as theme_module  # noqa: E402
from atreeviewer.ui.dock_manager import (  # noqa: E402
    DockManager, LAYOUT_MODES, TabPanel, ascii_slug,
)
from atreeviewer.ui.facade import (  # noqa: E402
    FallbackOrbitCamera, FakeController, FakeRenderer,
    channel_reason, controller_target, default_available_channels,
    describe_available_channels, facade_attempt, facade_probe, facade_value,
    wrap_controller,
)
from atreeviewer.ui.hierarchy_graph import (  # noqa: E402
    LABEL_MIN_BOX_PX, LABEL_ZOOM, MAX_ZOOM, MIN_ZOOM, NODE_W, ZOOM_STEP,
    HierarchyGraph, HierarchyGraphTab,
)
from atreeviewer.ui.main_window import MainWindow, _first_supported_file  # noqa: E402
import atreeviewer.ui.main_window as ui_main  # noqa: E402  (for the dialog seams)
from atreeviewer.ui.material_editor import (  # noqa: E402
    DEFAULT_ALPHA_CLIP, MaterialEditorTab, normalize_kind, sanitize_path,
)
from atreeviewer.ui.representation_picker import (  # noqa: E402
    RepresentationPicker, RepresentationPopup, default_choice,
)
from atreeviewer.ui.status_overlay import (  # noqa: E402
    READOUT_SLACK, StatusOverlay, readout_device_rect,
)
from atreeviewer.ui.viewport_tab import FIRST_FRAME_ATTEMPTS, ViewportTab  # noqa: E402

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
    is for.  It stays short: CONTRACT.md section 10.8 pays the two UI suites 16 s of the
    45 s default run together (phase 8 re-cut: core 4 s, render 4 s, ui 16 s, cli 16 s,
    static 3 s, steps 2 s; requirement 8.2's ceiling for the whole default run is 60 s),
    and this file is the cheaper half of that (3.02-3.21 s measured against 11.54 s for
    ``test_ui_app``).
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


def _send_wheel(widget: QWidget, pos: QPoint, steps: int) -> None:
    global_pos = widget.mapToGlobal(pos)
    event = QWheelEvent(QPointF(pos), QPointF(global_pos), QPoint(0, 0),
                        QPoint(0, 120 * steps), Qt.NoButton, Qt.NoModifier,
                        Qt.NoScrollPhase, False)
    QApplication.sendEvent(widget, event)


def _send_middle_drag(view: QWidget, start: QPoint, end: QPoint) -> None:
    QTest.mousePress(view, Qt.MiddleButton, Qt.NoModifier, start)
    QTest.mouseMove(view, end)
    QTest.mouseRelease(view, Qt.MiddleButton, Qt.NoModifier, end)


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
                         "QComboBox", "QMenu", "QToolTip", "QDockWidget"):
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
        self.assertEqual(self.window.tab_titles(), ["3D viewport"])
        tab = self.window.viewport_tab()
        self.assertIsNotNone(tab)
        self.assertIs(self.window.add_tab("viewport", "3D viewport"), tab)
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
        self.assertIn("Hierarchy graph", titles)
        self.assertIn("3D viewport", titles)
        self.assertIn("Material editor", titles)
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
        self.assertEqual(self.window.tab_titles(), ["3D viewport"])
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
        widget = self.window.add_tab("material", "Material editor")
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
        self.assertEqual(titles,
                         ["File", "View", "Layout", "Render", "Tabs", "Help"])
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
                         ["Load atree...", "Reload current", "--",
                          "Save render image...", "--", "Close active tab", "--",
                          "Quit"])
        layout_menu = self._menu("Layout")
        self.assertEqual([a.text() for a in layout_menu.actions()],
                         ["Tabs", "Split horizontal", "Split vertical", "Grid"])
        help_menu = self._menu("Help")
        self.assertIn("About", [a.text() for a in help_menu.actions()])

        render_menu = self._menu("Render")
        self.assertEqual([a.text() for a in render_menu.actions()],
                         ["Fit view", "Channel", "Voxel backend", "Vertex color",
                          "Debug layers", "Stop rendering when still", ""])
        self.assertTrue(render_menu.actions()[0].isEnabled())

        layout_menu.actions()[2].trigger()
        _pump()
        self.assertEqual(self.window.layout_mode(), "split_v")
        self.assertTrue(self.window.action_load.isEnabled())

    def test_view_menu_toggles_tab_visibility(self):
        _load(self.window, "C:/data/Tree_D.atree")
        self.window._sync_view_actions()
        _pump()
        view_menu = self._menu("View")
        toggle = [a for a in view_menu.actions()
                  if a.text() == "Hierarchy graph"]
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

        content = self.window.add_tab("viewport", "3D viewport")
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

    def test_the_title_bar_close_releases_the_same_way(self):
        """Qt's own close button has to reach the same handler as ``close_tab``.

        The button emits ``QDockWidget.closed``, which the manager turns into a
        ``close_tab`` call; a release step hung only on the shell's method would leak
        for every user who clicks the X on the tab.
        """
        panel_widget = _ReleasePanel(self.log)
        tab_id = self.window.docks.add_tab("probe", "Panel X", panel_widget,
                                           tab_id="probe:1")
        _pump()
        panel = self.window.docks.panel(tab_id)
        self.log.clear()

        panel.close()
        _pump(8)

        self.assertNotIn(tab_id, self.window.docks.tab_ids())
        self.assertEqual(self.log, ["dispose"],
                         "the title bar close skipped the panel's release step")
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
    the bound exists to contain.  The ruled empty session -- gradient presented, then quiet --
    is pinned in ``tests/test_ui_app.py::TestFirstFrameObligation``.
    """

    def render(self):
        raise RuntimeError("no asset loaded, run 'load <path>' first")


class TestFirstFrameAfterClose(unittest.TestCase):
    """CONTRACT.md 10.20 through the shell: closing a tab re-arms the viewport ask.

    The ruling names two moments -- a target attached (proved at tab level in
    ``tests/test_ui_app.py``) and the last tab closed -- and the second one only exists in
    the window: the dock geometry is redistributed when a panel goes away, so the surviving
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
        # reserved for a frame that died with the widget -- that branch is proved on a tab
        # that never got one, in tests/test_ui_app.py -- because a shell reporting the close
        # over a met obligation would hide that the viewport did show something.
        self.assertEqual(state["owed"], 0, state)
        self.assertEqual(state["settled"], "presented", state)
        self.assertEqual(state["reason"], armed, state)
        self.assertEqual(state["unmet_count"], 0, state)
        self.assertEqual(self.window.docks.close_errors(), [])
        self.assertEqual(self.window.dispose_errors(), [], state)

        rebuilt = self.window.add_tab("viewport", "3D viewport")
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
        size = self.tab.physical_size()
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


# ---------------------------------------------------------------------------
# hierarchy graph
# ---------------------------------------------------------------------------

class TestHierarchyGraph(unittest.TestCase):
    def setUp(self):
        self.app = _app()
        self.controller = FakeController(20)
        self.tab = HierarchyGraphTab(controller=self.controller)
        self.tab.resize(1000, 700)
        self.graph = self.tab.graph
        self.tab.show()
        _pump()

    def tearDown(self):
        _pump()
        _destroy(self.tab)

    def test_constructor_controller_is_drawn_immediately(self):
        # Regression: the scene stayed empty until someone called rebuild().
        self.assertGreater(self.graph.scene_stats()["nodes"], 0)
        bare = HierarchyGraph()
        self.assertEqual(bare.scene_stats()["nodes"], 0)
        bare.set_controller(self.controller)
        self.assertEqual(bare.scene_stats()["nodes"], 20)

    def test_node_and_edge_counts_match_controller(self):
        stats = self.graph.scene_stats()
        self.assertEqual(stats["nodes"], 20)
        # A tree of n nodes has n-1 edges.
        self.assertEqual(stats["edges"], 19)
        self.assertEqual(stats["labels"], 40)
        self.assertEqual(self.graph.node_count(), 20)
        for node in self.controller.node_ids():
            self.assertTrue(self.graph.has_node(node), node)

    def test_root_is_leftmost_and_depth_increases(self):
        # Root at column 0, its children one column to the right.
        root = 0
        children = self.controller.node_info(root)["children"]
        self.assertTrue(children)
        for child in children:
            self.assertLess(self.graph.node_rect(root).x(),
                            self.graph.node_rect(child).x())
        self.assertEqual(self.graph.scene_stats()["depth"], 4)

    def test_wheel_zoom_changes_transform(self):
        before = self.graph.transform().m11()
        _send_wheel(self.graph.viewport(), QPoint(500, 350), 3)
        _pump()
        after = self.graph.transform().m11()
        self.assertGreater(after, before)
        self.assertGreater(self.graph.zoom_level(), 1.0)
        _send_wheel(self.graph.viewport(), QPoint(500, 350), -3)
        _pump()
        self.assertAlmostEqual(self.graph.transform().m11(), before, places=4)

    def test_zoom_is_clamped(self):
        for _ in range(80):
            self.graph.zoom_by(ZOOM_STEP)
        self.assertEqual(self.graph.zoom_level(), MAX_ZOOM)
        for _ in range(140):
            self.graph.zoom_by(1.0 / ZOOM_STEP)
        self.assertEqual(self.graph.zoom_level(), MIN_ZOOM)

    def test_middle_drag_pans_scene(self):
        origin = self.graph.mapToScene(QPoint(0, 0))
        _send_middle_drag(self.graph.viewport(), QPoint(600, 400),
                          QPoint(430, 260))
        _pump()
        moved = self.graph.mapToScene(QPoint(0, 0))
        self.assertNotAlmostEqual(origin.x(), moved.x(), places=1)
        self.assertNotAlmostEqual(origin.y(), moved.y(), places=1)

    def test_click_select_ctrl_toggle_and_clear(self):
        self.graph.set_selected_nodes([5])
        self.assertEqual(self.graph.selected_nodes(), [5])
        self.graph.toggle_node(5)
        self.assertEqual(self.graph.selected_nodes(), [])
        self.graph.toggle_node(7)
        self.graph.add_nodes([2, 9])
        self.assertEqual(self.graph.selected_nodes(), [2, 7, 9])
        # Selection is forwarded to the controller.
        self.assertEqual(self.controller.selected_nodes(), [2, 7, 9])
        self.graph.clear_selection()
        self.assertEqual(self.graph.selected_nodes(), [])

    def test_rubber_band_selects_and_replaces(self):
        node = 8
        rect = self.graph.node_view_rect(node)
        self.assertIsNotNone(rect)
        # Drag a band around a single node box: replaces the selection.
        self.graph.set_selected_nodes([1, 2, 3])
        start = rect.topLeft() + QPoint(-12, -12)
        end = rect.bottomRight() + QPoint(12, 12)
        QTest.mousePress(self.graph.viewport(), Qt.LeftButton, Qt.NoModifier, start)
        QTest.mouseMove(self.graph.viewport(), end)
        QTest.mouseRelease(self.graph.viewport(), Qt.LeftButton, Qt.NoModifier, end)
        _pump()
        self.assertIn(node, self.graph.selected_nodes())
        self.assertNotIn(1, self.graph.selected_nodes())
        # Additive band keeps the previous members.
        QTest.mousePress(self.graph.viewport(), Qt.LeftButton,
                         Qt.ControlModifier, start)
        # mouseMove's third argument is a delay, not modifiers; the release
        # carries ControlModifier, which is what decides additive behaviour.
        QTest.mouseMove(self.graph.viewport(), end)
        QTest.mouseRelease(self.graph.viewport(), Qt.LeftButton,
                           Qt.ControlModifier, end)
        _pump()
        self.assertIn(node, self.graph.selected_nodes())

    def test_pan_moves_exactly_with_the_cursor(self):
        # The build auto-frames the tree, so the view is usually not at 1:1.
        # A pixel drag has to move the scene by pixel / zoom, whichever level is
        # active; asserting against a hardcoded 1.0 here would hide a scale bug.
        zoom = self.graph.zoom_level()
        before = self.graph.mapToScene(QPoint(0, 0))
        QTest.mousePress(self.graph.viewport(), Qt.MiddleButton, Qt.NoModifier,
                         QPoint(500, 500))
        QTest.mouseMove(self.graph.viewport(), QPoint(400, 300))
        QTest.mouseRelease(self.graph.viewport(), Qt.MiddleButton, Qt.NoModifier,
                           QPoint(400, 300))
        _pump()
        after = self.graph.mapToScene(QPoint(0, 0))
        # Dragging up-left by (100, 200) reveals more of the scene, not less.
        self.assertGreater(after.x(), before.x())
        self.assertGreater(after.y(), before.y())
        self.assertAlmostEqual((after.x() - before.x()) * zoom, 100.0, places=1)
        self.assertAlmostEqual((after.y() - before.y()) * zoom, 200.0, places=1)

    def test_build_frames_the_tree_in_the_viewport(self):
        # Regression: the first build framed against a viewport that had not been
        # laid out yet, so the root box sat off screen until the user panned.
        vp = self.graph.viewport()
        self.assertTrue(_overlaps((0, 0, vp.width(), vp.height()),
                                  self._rect_tuple(0)))
        for node in self.controller.node_ids():
            rect = self._rect_tuple(node)
            self.assertGreaterEqual(rect[0], 0, "node %d cropped left" % node)
            self.assertGreaterEqual(rect[1], 0, "node %d cropped top" % node)
            self.assertLessEqual(rect[0] + rect[2], vp.width(),
                                 "node %d cropped right" % node)
            self.assertLessEqual(rect[1] + rect[3], vp.height(),
                                 "node %d cropped bottom" % node)

    def _rect_tuple(self, node):
        rect = self.graph.node_view_rect(node)
        self.assertIsNotNone(rect, "node %d has no box" % node)
        return (rect.x(), rect.y(), rect.width(), rect.height())

    def test_refit_follows_a_shrinking_pane(self):
        # Regression: fitting only at first show left the tree cropped when the
        # dock was later narrowed by a layout change.
        self.graph.resize(200, 200)
        _pump()
        vp = self.graph.viewport()
        self.assertTrue(vp.width() <= 260, "resize did not take: %dx%d"
                        % (vp.width(), vp.height()))
        self.assertTrue(_overlaps((0, 0, vp.width(), vp.height()),
                                  self._rect_tuple(0)))

    def test_user_framing_survives_a_resize(self):
        # Auto framing must stop once the user navigates, otherwise every splitter
        # drag yanks the view back to the fit zoom.
        before = self.graph.zoom_level()
        self.graph.zoom_by(2.0)
        _pump()
        self.assertGreater(self.graph.zoom_level(), before)
        kept = self.graph.zoom_level()
        self.graph.resize(200, 200)
        _pump()
        self.assertAlmostEqual(self.graph.zoom_level(), kept, places=6)
        # A different tree is not "a resize": framing the new content wins.
        self.graph.set_controller(FakeController(12))
        _pump()
        self.assertLess(self.graph.zoom_level(), kept)
        vp = self.graph.viewport()
        self.assertTrue(_overlaps((0, 0, vp.width(), vp.height()),
                                  self._rect_tuple(0)))

    def test_left_click_on_background_clears(self):
        # Regression: _node_at reports -1, and "is not None" turned every
        # background press into a phantom node selection.
        self.graph.set_selected_nodes([4])
        _pump()
        blank = QPoint(5, 5)
        self.assertLess(self.graph._node_at(blank), 0)
        QTest.mousePress(self.graph.viewport(), Qt.LeftButton, Qt.NoModifier, blank)
        QTest.mouseRelease(self.graph.viewport(), Qt.LeftButton, Qt.NoModifier, blank)
        _pump()
        self.assertEqual(self.graph.selected_nodes(), [])

    def test_left_drag_mode_pan(self):
        self.graph.set_left_drag_mode("pan")
        self.assertEqual(self.graph.left_drag_mode(), "pan")
        origin = self.graph.mapToScene(QPoint(0, 0))
        _send_middle_drag(self.graph.viewport(), QPoint(500, 300),
                          QPoint(360, 220))
        _pump()
        self.assertNotAlmostEqual(origin.y(),
                                  self.graph.mapToScene(QPoint(0, 0)).y(),
                                  places=1)
        with self.assertRaises(ValueError):
            self.graph.set_left_drag_mode("magic")

    def test_selection_signal_reports_sorted_nodes(self):
        seen = []
        self.tab.selection_changed.connect(lambda nodes: seen.append(list(nodes)))
        self.graph.set_selected_nodes([9, 4, 4])
        _pump()
        self.assertEqual(seen, [[4, 9]])

    def test_rebuild_is_idempotent_and_survives_no_controller(self):
        before = self.graph.scene_stats()["nodes"]
        self.graph.rebuild()
        self.assertEqual(self.graph.scene_stats()["nodes"], before)
        self.assertEqual(self.graph.scene_stats()["builds"], 2)
        orphan = HierarchyGraph()
        orphan.rebuild()
        self.assertEqual(orphan.scene_stats()["nodes"], 0)
        orphan.set_controller(FakeController(0))
        self.assertEqual(orphan.scene_stats()["nodes"], 0)

    def test_large_tree_stays_responsive(self):
        big = FakeController(1181)
        view = HierarchyGraph(controller=big)
        view.resize(1280, 800)
        view.show()
        _pump()
        start = time.perf_counter()
        view.rebuild()
        build_ms = (time.perf_counter() - start) * 1000.0
        start = time.perf_counter()
        for index in range(20):
            view.set_selected_nodes([(index * 37) % 1181 + i for i in range(40)])
        select_ms = (time.perf_counter() - start) * 1000.0
        self.assertEqual(view.scene_stats()["nodes"], 1181)
        self.assertEqual(view.scene_stats()["edges"], 1180)
        # Budgets are generous on purpose; the point is "no seconds-long stalls".
        self.assertLess(build_ms, 3000.0, "rebuild took {0:.0f} ms".format(build_ms))
        self.assertLess(select_ms, 1500.0,
                        "selection churn took {0:.0f} ms".format(select_ms))


# ---------------------------------------------------------------------------
# label visibility criterion (ruling R9)
# ---------------------------------------------------------------------------

class TestLabelWidthCriterion(unittest.TestCase):
    """Ruling R9: node text follows the projected box width, and the nodes in play always keep it.

    ``LABEL_ZOOM`` used to be the whole rule: one comparison, every node the same answer, so a
    graph fitted to a wide tree named nothing -- including the node that had just been
    clicked.  The criterion is now the width a box is actually painted at in device pixels,
    which follows the zoom, the layout and the screen density, and a selected or hovered node
    is exempt.  Both halves are asserted on the view's own numbers and then on pixels, because
    a flag flip in a scene item is only worth anything if the glyphs land on the surface.
    """

    def setUp(self):
        self.app = _app()
        self.controller = FakeController(20)
        self.tab = HierarchyGraphTab(controller=self.controller)
        self.tab.resize(460, 320)
        self.graph = self.tab.graph
        self.tab.show()
        _pump()
        self.graph.fit_to_scene()
        _pump()

    def tearDown(self):
        _pump()
        _destroy(self.tab)

    # -- helpers ---------------------------------------------------------
    def _zoom_below_width(self):
        """Drive the projected box width under the threshold and hand back (left, right)."""
        view = self.graph
        view.set_selected_nodes([])
        view.set_hover_node(-1)
        view.set_labels_visible(True)
        width = view.label_box_width_px()
        self.assertTrue(width, view.scene_stats())
        if width > LABEL_MIN_BOX_PX:
            view.zoom_by(0.5 * LABEL_MIN_BOX_PX / width)
        _pump()
        built = view.built_nodes()
        self.assertGreater(len(built), 2, built)
        left = min(built, key=lambda node: view.node_view_rect(node).x())
        right = max(built, key=lambda node: view.node_view_rect(node).x())
        self.assertNotEqual(left, right, built)
        self.assertFalse(view.label_allowed(None), view.scene_stats())
        return left, right

    def _grab(self):
        image = self.graph.viewport().grab().toImage()
        self.assertFalse(image.isNull())
        return image.convertToFormat(QImage.Format_RGB32)

    def _scan(self, image, area):
        """(count, bbox) of exact theme-foreground pixels in a device rect of the viewport."""
        target = QColor(theme_module.PALETTE["fg"]).rgb() & 0xFFFFFF
        x0 = max(0, int(area[0]))
        y0 = max(0, int(area[1]))
        x1 = min(image.width(), int(area[2]))
        y1 = min(image.height(), int(area[3]))
        self.assertLessEqual(x0, x1, area)
        self.assertLessEqual(y0, y1, area)
        hits = 0
        box = None
        for y in range(y0, y1):
            for x in range(x0, x1):
                if (image.pixel(x, y) & 0xFFFFFF) == target:
                    hits += 1
                    if box is None:
                        box = [x, y, x, y]
                    else:
                        box[0] = min(box[0], x)
                        box[1] = min(box[1], y)
                        box[2] = max(box[2], x)
                        box[3] = max(box[3], y)
        return hits, box

    def _viewport_ink(self):
        image = self._grab()
        return self._scan(image, (0, 0, image.width(), image.height()))

    def _box_ink(self, node, inset=2):
        """Ink inside one node box, in device pixels: a scaled label belongs on its own box.

        The interior is inset so the box border -- painted in the same theme foreground --
        cannot be mistaken for text.
        """
        rect = self.graph.node_view_rect(node)
        self.assertIsNotNone(rect, node)
        dpr = float(self.graph.devicePixelRatioF())
        self.assertGreater(dpr, 0.0)
        area = (rect.x() * dpr + inset, rect.y() * dpr + inset,
                rect.right() * dpr - inset, rect.bottom() * dpr - inset)
        hits, box = self._scan(self._grab(), area)
        return hits, box, rect, dpr

    def _label_flags(self, node):
        """Whether each of a node's text lines keeps its own size instead of the scene's.

        Reads the scene items directly: :meth:`label_allowed` is the decision, the item flag
        is the consequence, and an exemption whose text stayed scaled to a fifth of its size
        would be a name nobody can read -- which is the whole reason the callout mode exists.
        """
        flag = QGraphicsItem.ItemIgnoresTransformations
        return [bool(item.flags() & flag) for item in self.graph._labels[node]]

    # -- the criterion ---------------------------------------------------
    def test_the_criterion_is_the_measured_projected_box_width(self):
        view = self.graph
        width = view.label_box_width_px()
        self.assertIsNotNone(width, view.scene_stats())
        # It is the mapped box, not a constant times a zoom number: whatever the painter used
        # for node 0, expressed in device pixels.
        rect = view.node_view_rect(0)
        self.assertIsNotNone(rect)
        self.assertAlmostEqual(width, rect.width() * view.devicePixelRatioF(), places=3)
        self.assertEqual(view.label_allowed(None), width >= LABEL_MIN_BOX_PX,
                         view.scene_stats())
        self.assertEqual(view.scene_stats()["labels_visible"],
                         width >= LABEL_MIN_BOX_PX, view.scene_stats())
        self.assertEqual(view.scene_stats()["label_box_px"], width)

    def test_the_labels_are_painted_in_the_theme_foreground(self):
        """The pixel scan below counts theme fg; the text items have to actually use it."""
        fg = QColor(theme_module.PALETTE["fg"])
        for node in self.graph.built_nodes()[:3]:
            items = self.graph._labels[node]
            self.assertEqual(len(items), 2, node)
            for item in items:
                self.assertEqual(item.brush().color().rgb() & 0xFFFFFF,
                                 fg.rgb() & 0xFFFFFF, node)

    def test_the_threshold_measures_the_reference_box_the_labels_are_anchored_to(self):
        """Guard on the threshold's derivation: it is a box width, not an arbitrary pixel count.

        The number was picked as "the old zoom gate, expressed as the width a node box is
        painted at", which is only coherent while the box the criterion measures is the box the
        labels are anchored to.  A layout that changed the box without the threshold would move
        the readability cutoff in silence.
        """
        view = self.graph
        rect = view.node_rect(0)
        self.assertIsNotNone(rect)
        self.assertAlmostEqual(rect.width(), NODE_W, places=3)
        self.assertAlmostEqual(LABEL_MIN_BOX_PX, rect.width() * LABEL_ZOOM, delta=2.0)

    def test_zooming_past_the_width_drops_every_label_and_zooming_back_restores_them(self):
        view = self.graph
        view.set_labels_visible(True)
        view.set_selected_nodes([])
        view.set_hover_node(-1)
        _pump()
        self.assertTrue(view.label_allowed(None), view.scene_stats())
        self.assertEqual(view.scene_stats()["labels_drawn"],
                         view.scene_stats()["labels"], view.scene_stats())
        for node in view.built_nodes():
            self.assertTrue(view.label_visible(node), node)
        width = view.label_box_width_px()
        view.zoom_by(0.4 * LABEL_MIN_BOX_PX / width)
        _pump()
        self.assertLess(view.label_box_width_px(), LABEL_MIN_BOX_PX)
        self.assertFalse(view.label_allowed(None), view.scene_stats())
        self.assertEqual(view.scene_stats()["labels_drawn"], 0, view.scene_stats())
        for node in view.built_nodes():
            self.assertFalse(view.label_visible(node), node)
        view.zoom_by(width / view.label_box_width_px())
        _pump()
        self.assertTrue(view.label_allowed(None), view.scene_stats())
        self.assertEqual(view.scene_stats()["labels_drawn"],
                         view.scene_stats()["labels"], view.scene_stats())

    def test_the_fallback_zoom_gate_only_applies_when_no_width_can_be_measured(self):
        """LABEL_ZOOM is the fallback, and it is reachable only when the box is unmeasurable."""

        class _BlindGraph(HierarchyGraph):
            def label_box_width_px(self, node=None):
                return None

        view = _BlindGraph(controller=self.controller)
        view.resize(460, 320)
        self.addCleanup(_destroy, view)
        view.show()
        _pump()
        self.assertIsNone(view.label_box_width_px())
        self.assertIsNone(view.scene_stats()["label_box_px"], view.scene_stats())
        view.set_labels_visible(True)
        view._zoom = LABEL_ZOOM * 0.5
        self.assertFalse(view.label_allowed(None), view.zoom_level())
        view._zoom = LABEL_ZOOM * 4.0
        self.assertTrue(view.label_allowed(None), view.zoom_level())
        # A measurable view never consults it: the same zoom with a real width decides.
        self.assertTrue(self.graph.label_box_width_px() > 0.0,
                        self.graph.scene_stats())

    def test_labels_turned_off_hide_the_exempt_nodes_too(self):
        left, right = self._zoom_below_width()
        self.graph.set_selected_nodes([left])
        _pump()
        self.assertTrue(self.graph.label_allowed(left))
        self.graph.set_labels_visible(False)
        _pump()
        self.assertFalse(self.graph.label_allowed(None))
        self.assertFalse(self.graph.label_allowed(left),
                         "the user switch outranks the exemption")
        self.assertEqual(self.graph.scene_stats()["labels_drawn"], 0,
                         self.graph.scene_stats())

    # -- the exemptions --------------------------------------------------
    def test_a_selected_node_keeps_its_name_below_the_width(self):
        left, right = self._zoom_below_width()
        view = self.graph
        self.assertFalse(view.label_allowed(left), view.scene_stats())
        view.set_selected_nodes([left])
        _pump()
        self.assertTrue(view.label_allowed(left), view.scene_stats())
        self.assertTrue(view.label_visible(left), view.scene_stats())
        self.assertFalse(view.label_allowed(right), view.scene_stats())
        self.assertFalse(view.label_visible(right), view.scene_stats())
        # Exactly one node's two lines, not the whole tree.
        self.assertEqual(view.scene_stats()["labels_drawn"], 2, view.scene_stats())
        self.assertFalse(view.label_allowed(None), view.scene_stats())
        view.set_selected_nodes([])
        _pump()
        self.assertFalse(view.label_visible(left), view.scene_stats())
        self.assertEqual(view.scene_stats()["labels_drawn"], 0, view.scene_stats())

    def test_a_hovered_node_keeps_its_name_and_the_cursor_loses_it(self):
        left, right = self._zoom_below_width()
        view = self.graph
        view.center_on_node(left)
        _pump()
        rect = view.node_view_rect(left)
        self.assertIsNotNone(rect)
        QTest.mouseMove(view.viewport(), QPoint(int(rect.center().x()),
                                                int(rect.center().y())))
        _pump()
        self.assertEqual(view.hover_node(), left, view.view_state())
        self.assertTrue(view.label_allowed(left), view.scene_stats())
        self.assertTrue(view.label_visible(left), view.scene_stats())
        self.assertEqual(view.scene_stats()["labels_drawn"], 2, view.scene_stats())
        QTest.mouseMove(view.viewport(), QPoint(1, 1))
        _pump()
        self.assertEqual(view.hover_node(), -1, view.view_state())
        self.assertFalse(view.label_visible(left), view.scene_stats())
        self.assertEqual(view.scene_stats()["labels_drawn"], 0, view.scene_stats())

    def test_selected_and_hovered_nodes_are_both_named(self):
        left, right = self._zoom_below_width()
        view = self.graph
        view.set_selected_nodes([left])
        view.set_hover_node(right)
        _pump()
        self.assertTrue(view.label_visible(left), view.scene_stats())
        self.assertTrue(view.label_visible(right), view.scene_stats())
        self.assertEqual(view.scene_stats()["labels_drawn"], 4, view.scene_stats())
        third = next(node for node in view.built_nodes()
                     if node not in (left, right))
        self.assertFalse(view.label_visible(third), view.scene_stats())

    def test_a_rebuild_rejudges_the_new_items_and_keeps_the_selection(self):
        """The exemption cache cannot survive a scene swap, and must not try to.

        ``rebuild`` throws the scene away and re-frames the tree, so every text item the cache
        described is gone with it.  The remembered *selection* is still the user's, so it has to
        earn its label again on the new items; the *hover* pointer is not, because the node id
        it holds belonged to a scene that no longer exists.
        """
        view = self.graph
        left, right = self._zoom_below_width()
        view.set_selected_nodes([left])
        view.set_hover_node(right)
        _pump()
        self.assertEqual(view.scene_stats()["labels_drawn"], 4, view.scene_stats())
        view.rebuild()
        _pump()
        self.assertEqual(view.hover_node(), -1, view.scene_stats())
        self.assertEqual(view.selected_nodes(), [left], view.scene_stats())
        self.assertTrue(view.label_allowed(None), view.scene_stats())
        self.assertEqual(view.scene_stats()["labels_drawn"],
                         view.scene_stats()["labels"], view.scene_stats())
        view.zoom_by(0.4 * LABEL_MIN_BOX_PX / view.label_box_width_px())
        _pump()
        self.assertFalse(view.label_allowed(None), view.scene_stats())
        self.assertTrue(view.label_visible(left), view.scene_stats())
        self.assertFalse(view.label_visible(right), view.scene_stats())
        self.assertEqual(view.scene_stats()["labels_drawn"], 2, view.scene_stats())

    def test_the_view_reports_the_numbers_the_criterion_ran_on(self):
        view = self.graph
        for key in ("label_box_px", "labels_shown", "hover_node", "labels_visible"):
            self.assertIn(key, view.view_state())
        left, right = self._zoom_below_width()
        view.set_hover_node(right)
        state = view.view_state()
        self.assertEqual(state["hover_node"], right)
        self.assertFalse(state["labels_shown"], state)
        self.assertLess(state["label_box_px"], LABEL_MIN_BOX_PX, state)
        # The switch round-trips through a saved state; the measurements do not, because
        # they describe what the view was doing, not what the user asked it to do.
        view.set_labels_visible(False)
        saved = view.view_state()
        self.assertFalse(saved["labels_visible"], saved)
        view.set_labels_visible(True)
        view.set_selected_nodes([left])
        view.set_hover_node(right)
        view.set_view_state(saved)
        _pump()
        self.assertFalse(view.labels_enabled(), view.scene_stats())
        self.assertFalse(view.label_allowed(left), view.scene_stats())
        self.assertEqual(view.scene_stats()["labels_drawn"], 0, view.scene_stats())

    # -- pixels ----------------------------------------------------------
    def test_the_exempt_label_is_painted_and_nothing_else_is(self):
        """The pixel half of ruling R9: the name is on the surface, and only for the node in play.

        Counted over the whole viewport, because a constant-size callout is wider than a
        zoomed-out box and a region test around the box alone would miss it.  With nothing
        selected and nothing hovered the grab holds no text at all -- the "non selected have
        none" half -- and exempting one node adds one callout, anchored on that node's box and
        clear of it.  The theme foreground is also the box border colour, so the band has to be
        judged by where it is, not only by how much of it there is.
        """
        left, right = self._zoom_below_width()
        view = self.graph
        view.center_on_node(left)
        _pump()
        bare, bare_box = self._viewport_ink()
        self.assertEqual(bare, 0, "a zoomed-out graph must paint no text at all: %r"
                         % (bare_box,))
        self.assertIsNone(bare_box, view.scene_stats())
        view.set_selected_nodes([left])
        _pump()
        hits, box = self._viewport_ink()
        rect = view.node_view_rect(left)
        dpr = float(view.devicePixelRatioF())
        self.assertGreater(hits, 200, "the selected node painted no text: %r" % (box,))
        self.assertIsNotNone(box, rect)
        # Anchored at the box it belongs to: the label starts at its own box's left edge, and
        # a band as wide as two boxes would mean the heap of every node's text again.
        self.assertLessEqual(abs(box[0] - int(rect.x() * dpr) - 5), 6, (box, rect, dpr))
        self.assertLessEqual(box[2] - box[0], NODE_W * dpr + 8.0, (box, rect, dpr))
        # Lifted clear of the box as a callout, and tall enough to be both lines.
        self.assertLessEqual(box[3], int(rect.y() * dpr) + 6, (box, rect, dpr))
        self.assertGreaterEqual(box[3] - box[1], 10, (box, rect, dpr))
        self.assertEqual(self._label_flags(left), [True, True], left)
        # Move the exemption to another node: the first name disappears, the second appears on
        # its own box.  A leftover band is the old heap bug back again.
        view.set_selected_nodes([])
        view.set_hover_node(right)
        _pump()
        other_hits, other_box = self._viewport_ink()
        other_rect = view.node_view_rect(right)
        self.assertGreater(other_hits, 200, "the hovered node painted no text")
        self.assertLessEqual(abs(other_box[0] - int(other_rect.x() * dpr) - 5), 6,
                             (other_box, other_rect, dpr))
        self.assertLessEqual(other_box[3], int(other_rect.y() * dpr) + 6,
                             (other_box, other_rect, dpr))
        self.assertGreater(other_box[0], box[0], (other_box, box))

    def test_a_normal_zoom_paints_every_label_on_its_own_box(self):
        """The other side of the ruling: at a readable width the tree keeps its scaled names.

        The exempt callout mode must not leak into the case the old gate already allowed, and
        the scaled label has to be painted inside its own box -- which is the part that was
        broken before this task, because the boxes carry their layout position in item
        coordinates, so a child at (5, 3) landed at the scene origin for every node at once.
        """
        view = self.graph
        view.set_labels_visible(True)
        view.set_selected_nodes([])
        view.set_hover_node(-1)
        self.assertTrue(view.label_allowed(None), view.scene_stats())
        self.assertEqual(view.scene_stats()["labels_drawn"],
                         view.scene_stats()["labels"], view.scene_stats())
        node = view.built_nodes()[0]
        other = max(view.built_nodes(), key=lambda n: view.node_view_rect(n).x())
        self.assertNotEqual(node, other, view.built_nodes())
        hits, box, rect, dpr = self._box_ink(node)
        self.assertGreater(hits, 20, "no scaled text inside the box: %r %r" % (box, rect))
        self.assertIsNotNone(box, rect)
        other_hits, other_box, other_rect, _ = self._box_ink(other)
        self.assertGreater(other_hits, 20, "the second box painted no text: %r" % (other_box,))
        # Each name sits on its own box.  Before this task the boxes carried their layout
        # position in item coordinates while the labels were offset from the parent's origin, so
        # every node's text landed at the same scene point -- one heap instead of a labelled
        # tree.  Two boxes holding their own ink, at different places, is the proof that ended.
        self.assertNotEqual(box, other_box, (rect, other_rect))
        self.assertGreater(other_box[0], box[0] + 20, (box, other_box, rect, other_rect))
        self.assertEqual(self._label_flags(node), [False, False],
                         "a readable box must keep the scaled label, not a callout")
        view.set_labels_visible(False)
        _pump()
        off, off_box = self._box_ink(node)[:2]
        self.assertEqual(off, 0, "switching labels off left text on the box: %r" % (off_box,))


# ---------------------------------------------------------------------------
# representation picker
# ---------------------------------------------------------------------------

class TestRepresentationPicker(unittest.TestCase):
    def setUp(self):
        self.app = _app()
        self.controller = FakeController(21)
        self.picker = RepresentationPicker(controller=self.controller)
        self.picker.resize(320, 400)
        self.picker.show()
        _pump()

    def tearDown(self):
        _pump()
        _destroy(self.picker)

    def _multi_rep_node(self, want_mesh=True):
        """A leaf exposes voxel levels plus a mesh; an internal node only voxels."""
        for node in self.controller.node_ids():
            reps = self.controller.representations(node)
            if len(reps) <= 2:
                continue
            kinds = [r["kind"] for r in reps]
            if want_mesh:
                if kinds[-1] == "mesh":
                    return node
            elif kinds[-1] != "mesh":
                return node
        self.fail("fixture has no suitable multi representation node")

    def test_lists_every_representation_of_focused_node(self):
        node = self._multi_rep_node()
        reps = self.controller.representations(node)
        self.picker.set_nodes([node], focus=node)
        _pump()
        self.assertEqual(self.picker.combo.count(), len(reps))
        labels = [self.picker.combo.itemText(i) for i in range(self.picker.combo.count())]
        for rep in reps:
            self.assertIn(rep["label"], labels)

    def test_default_is_finest_voxel_and_mesh_last(self):
        node = self._multi_rep_node()
        reps = self.controller.representations(node)
        kinds = [r["kind"] for r in reps]
        self.assertEqual(kinds[-1], "mesh", "a leaf must expose its mesh last")
        self.assertIn("voxel", kinds[:-1])
        expected = max(i for i, k in enumerate(kinds) if k == "voxel")
        self.assertEqual(default_choice(reps), expected)
        self.picker.set_nodes([node], focus=node)
        self.assertEqual(self.picker.combo.currentIndex(), expected)
        self.assertEqual(self.picker.current_choice(node)["kind"], "voxel")

    def test_default_mesh_when_no_voxels(self):
        reps = [{"kind": "mesh", "cluster": 4, "label": "mesh only", "node": 1}]
        self.assertEqual(default_choice(reps), 0)
        self.assertEqual(default_choice([]), -1)

    def test_mesh_only_node_picks_mesh(self):
        class _MeshOnly(FakeController):
            def representations(self, node):
                return [{"node": node, "cluster": 900 + node, "kind": "mesh",
                         "space": "part", "lod_error": 0.0,
                         "label": "node {0} mesh".format(node)}]

        picker = RepresentationPicker(controller=_MeshOnly(6))
        picker.set_nodes([3], focus=3)
        self.assertEqual(picker.current_choice(3)["kind"], "mesh")
        self.assertEqual(picker.render_list(), [(3, 903, "mesh")])

    def test_each_pair_has_independent_visibility(self):
        nodes = [self._multi_rep_node(), 2, 4]
        self.picker.set_nodes(nodes, focus=nodes[0])
        pairs = self.picker.render_list()
        self.assertEqual(len(pairs), len(nodes))
        node, cluster, _kind = pairs[0]
        self.picker.set_pair_visible(node, cluster, False)
        after = self.picker.render_list()
        self.assertEqual(len(after), len(pairs) - 1)
        self.assertNotIn((node, cluster), [(n, c) for n, c, _ in after])
        self.assertFalse(self.picker.is_visible(node, cluster))
        self.picker.set_pair_visible(node, cluster, True)
        self.assertEqual(len(self.picker.render_list()), len(pairs))

    def test_multi_selection_keeps_own_choice_per_node(self):
        nodes = [self._multi_rep_node(), self._multi_rep_node() + 1]
        self.picker.set_nodes(nodes, focus=nodes[0])
        first = self.picker.current_choice(nodes[0])
        second = self.picker.current_choice(nodes[1])
        self.picker.choose(nodes[0], 0)
        self.assertNotEqual(self.picker.current_choice(nodes[0])["cluster"],
                            first["cluster"])
        self.assertEqual(self.picker.current_choice(nodes[1])["cluster"],
                         second["cluster"], "other nodes keep their own choice")

    def test_choose_cluster_and_invalid_choice(self):
        node = self._multi_rep_node()
        reps = self.controller.representations(node)
        self.picker.set_nodes([node], focus=node)
        self.assertTrue(self.picker.choose_cluster(node, reps[0]["cluster"]))
        self.assertEqual(self.picker.current_choice(node)["cluster"],
                         reps[0]["cluster"])
        self.assertFalse(self.picker.choose(node, 999))
        self.assertFalse(self.picker.choose_cluster(node, -5))

    def test_changed_signal_emits_render_list(self):
        seen = []
        self.picker.changed.connect(lambda pairs: seen.append(list(pairs)))
        node = self._multi_rep_node()
        self.picker.set_nodes([node], focus=node)
        self.picker.choose(node, 0)
        self.assertTrue(seen)
        self.assertEqual(seen[-1], self.picker.render_list())

    def test_render_spaces_exposes_part_vs_assembly(self):
        leaf = next(n for n in self.controller.node_ids()
                    if self.controller.node_info(n)["is_leaf"]
                    and len(self.controller.representations(n)) > 1)
        internal = next(n for n in self.controller.node_ids()
                        if not self.controller.node_info(n)["is_leaf"])
        self.picker.set_nodes([leaf, internal])
        spaces = self.picker.render_spaces()
        values = sorted(spaces.values())
        self.assertEqual(values, ["assembly", "part"])

    def test_popup_lists_all_and_emits_choice(self):
        node = self._multi_rep_node()
        reps = self.controller.representations(node)
        popup = RepresentationPopup(self.picker)
        picked = []
        popup.chosen.connect(lambda n, i: picked.append((n, i)))
        rect = self.picker.rect()
        shown = popup.show_for(node, reps, 1, rect, host=self.picker)
        self.assertTrue(shown)
        self.assertEqual(popup.count(), len(reps))
        self.assertEqual(popup.currentIndex(), 1)
        popup.setCurrentIndex(0)
        _pump()
        self.assertEqual(picked, [(node, 0)])
        popup.hide()
        # A single representation node needs no popup.
        single = [{"node": 1, "cluster": 2, "kind": "mesh", "label": "m"}]
        self.assertFalse(popup.show_for(1, single, 0, rect, host=self.picker))

    def test_empty_controller_does_not_crash(self):
        picker = RepresentationPicker(controller=FakeController(0))
        picker.set_nodes([])
        self.assertEqual(picker.render_list(), [])
        self.assertEqual(picker.combo.count(), 0)


# ---------------------------------------------------------------------------
# viewport
# ---------------------------------------------------------------------------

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
        self.tab.set_available_channels(["shade", "vertex_normal", "uv0"])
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
        self.tab.set_available_channels(["shade", "uv0", "base_color"])
        listed = [self.tab.channel_combo.itemText(i)
                  for i in range(self.tab.channel_combo.count())]
        self.assertEqual(listed, ["shade", "uv0", "base_color"])
        self.assertFalse(self.tab.set_channel("detailed_normal"))
        self.assertTrue(self.tab.set_channel("uv0"))
        self.assertEqual(self.tab.channel(), "uv0")
        self.assertEqual(self.renderer.channels[-1], "uv0")

    def test_available_channels_from_capabilities(self):
        """The dropdown list is dev2's table, not a second copy of its rules.

        ``facade.default_available_channels`` used to mirror
        ``render.channels.available_channels`` by hand and had already drifted: it offered
        ``uv0`` even for an asset with no UV set, and it ignored the material table that
        decides the two map channels.  Both copies cannot be right, so the ui half now
        delegates and this case pins the delegation instead of a spelling.
        """
        from atreeviewer.render import channels
        bare = {"has_tangents": False, "has_vertex_colors": False, "num_tex_coords": 1}
        names = default_available_channels(bare)
        self.assertEqual(names, list(channels.available_channels(bare)))
        # No material information is reachable from this dict, so the two map channels stay
        # listed as degrading entries (CONTRACT.md section 5) while the uv sets the asset
        # does not have are gone.
        self.assertEqual(names, ["shade", "vertex_normal", "uv0", "base_color",
                                "detailed_normal"])
        self.assertNotIn("vertex_tangent", names)
        self.assertNotIn("uv1", names)
        rich_flags = {"has_tangents": True,
                      "has_vertex_colors": True,
                      "num_tex_coords": 4,
                      "base_color_map": "a.png",
                      "normal_map": "b.png"}
        rich = default_available_channels(rich_flags)
        self.assertEqual(rich, ["shade", "vertex_normal", "vertex_tangent",
                               "vertex_color", "uv0", "uv1", "uv2", "uv3",
                               "base_color", "detailed_normal"])
        self.assertEqual(rich, list(channels.available_channels(rich_flags)))
        # A table that exists but assigns nothing is the case the local copy could not
        # express, and it has to hide the channel instead of painting flat white.
        no_maps = default_available_channels(dict(bare, num_tex_coords=2, materials=[]))
        self.assertEqual(no_maps, ["shade", "vertex_normal", "uv0", "uv1"])
        one_map = default_available_channels(dict(
            bare, num_tex_coords=2,
            materials=[{"name": "bark", "base_color_map": "bark.png"}]))
        self.assertEqual(one_map, ["shade", "vertex_normal", "uv0", "uv1", "base_color"])
        self.assertNotIn("detailed_normal", one_map)
        # The same rows the CLI ``channel`` command answers with, so a menu entry the user
        # cannot pick comes with the renderer's own reason rather than a ui invented one.
        self.assertEqual([row["name"] for row in describe_available_channels(bare)],
                         [row["name"] for row in channels.describe_channels(bare)])
        self.assertEqual(channel_reason(dict(bare, num_tex_coords=2), "uv2"),
                         "asset has only 2 UV set(s)")
        self.assertEqual(channel_reason(bare, "vertex_tangent"),
                         "asset stream carries no tangents")
        self.assertEqual(channel_reason(bare, "shade"), "")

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
        self.assertIn("Save render image...", texts)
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
        overlay.set_channel("detailed_normal")
        overlay.set_idle(False)
        overlay.set_item_count(291)
        controls = overlay.enable_controls()
        controls.set_backends(["auto", "opengl", "wgpu"], "auto")
        controls.set_channels(["shade", "vertex_normal", "detailed_normal"],
                              "detailed_normal")
        controls.set_layers(["lod", "cluster"], {"lod": True})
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
        overlay.set_channel("detailed_normal")
        overlay.set_idle(False)
        controls = overlay.enable_controls()
        controls.set_backends(["auto", "opengl"], "auto")
        controls.set_channels(["shade", "detailed_normal"], "detailed_normal")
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
# the corner's three control rows share one left column
# ---------------------------------------------------------------------------

class TestHudControlAlignment(unittest.TestCase):
    """Every row of the corner HUD starts its label on the same pixel column.

    The card carries three controls -- the voxel backend combo, the channel
    combo, and the debug-layers popup button.  The corner only reads as a
    stack when their labels line up; the shipped bug was the tool button
    parking its label ~27 px further right than the two combos above it,
    because the native style reserves an icon slot on the left of every
    ``QToolButton`` and QSS does not reach it.  The card is painted once and
    the first ink column of each row is measured from the pixels, not from a
    rectangle, so a future stylesheet edit that reintroduces the slot is
    caught here rather than in the visual acceptance pass.
    """

    def setUp(self):
        self.app = _app()

    def _hud(self):
        host = QWidget()
        host.resize(420, 320)
        overlay = StatusOverlay(host=host)
        overlay.set_frame_ms(12.5)
        controls = overlay.enable_controls()
        controls.set_backends(["auto", "opengl", "wgpu"], "auto")
        controls.set_channels(["shade", "detailed_normal"], "detailed_normal")
        controls.set_layers(["lod", "cluster"], {"lod": True})
        host.show()
        _pump(6)
        return host, overlay, controls

    @staticmethod
    def _first_ink_column(image, host, widget, accent, band=3):
        """Widget-relative column of the first accent pixel inside the middle rows.

        The border is 1 px on every side and paints the whole left column, so
        the walk starts at column 2.  Skipping ``band`` rows on the top and
        bottom keeps the horizontal border out of the sample; whatever is
        left is the label's ink.
        """
        origin = widget.mapTo(host, QPoint(0, 0))
        x0, y0 = int(origin.x()), int(origin.y())
        w, h = int(widget.width()), int(widget.height())
        for dx in range(2, w):
            for dy in range(band, h - band):
                col = image.pixelColor(x0 + dx, y0 + dy)
                if (abs(col.red() - accent.red()) <= 24
                        and abs(col.green() - accent.green()) <= 24
                        and abs(col.blue() - accent.blue()) <= 24):
                    return dx
        return -1

    def test_the_three_control_rows_share_one_label_column(self):
        host, overlay, controls = self._hud()
        try:
            image = QImage(host.width(), host.height(), QImage.Format_RGB888)
            QWidget.render(host, image)
            accent = QColor(theme_module.ACCENT)
            columns = {
                "backend_combo": self._first_ink_column(
                    image, host, controls.backend_combo, accent),
                "channel_combo": self._first_ink_column(
                    image, host, controls.channel_combo, accent),
                "layers_button": self._first_ink_column(
                    image, host, controls.layers_button, accent),
            }
            for name, column in columns.items():
                self.assertGreaterEqual(column, 0,
                                        "%s paints no label at all: %r" % (name, columns))
            self.assertEqual(
                len(set(columns.values())), 1,
                "the three control rows start on different columns: %r" % (columns,))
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
        # The form is populated for the initially selected material too.
        self.assertEqual(self.tab.name_label.text(),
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

    def test_preset_round_trip_is_ascii_json(self):
        texture = _texture("preset_base.png")
        self.tab.apply_map(0, "bc", texture)
        self.tab.set_alpha_clip(0, 0.42)
        target = os.path.join(_TMP_DIR,
                              "ui_preset_probe.json")
        os.makedirs(os.path.dirname(target), exist_ok=True)
        try:
            saved = self.tab.save_preset(target)
            with open(saved, "rb") as handle:
                raw = handle.read()
            self.assertTrue(_is_ascii_bytes(raw))
            other = MaterialEditorTab(controller=FakeController(9, materials=2))
            self.addCleanup(_destroy, other)
            other.refresh()
            self.assertEqual(other.load_preset(saved), 2)
            self.assertAlmostEqual(other.alpha_clip(0), 0.42, places=6)
            self.assertEqual(other.material(0)["base_color_map"], texture)
        finally:
            if os.path.isfile(target):
                os.remove(target)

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
        self.assertFalse(empty.save_preset_button.isEnabled())
        self.assertTrue(empty.hint.isVisibleTo(empty))
        self.assertIn("No asset loaded", empty.hint.text())
        # Editing an empty table must not explode.
        self.assertFalse(empty.select_material(0))
        empty.apply_preset_state({"version": 1, "materials": []})

    def test_preset_version_guard(self):
        target = os.path.join(_TMP_DIR,
                              "ui_preset_bad.json")
        os.makedirs(os.path.dirname(target), exist_ok=True)
        try:
            with open(target, "w", encoding="ascii") as handle:
                handle.write('{"version": 99, "materials": []}')
            with self.assertRaises(ValueError):
                self.tab.load_preset(target)
        finally:
            if os.path.isfile(target):
                os.remove(target)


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

    ``RepresentationPicker`` draws the bool column as the item's check indicator, so the row
    text carries the name only.  A word repeated inside one item ("alpha  alpha") is the same
    defect one level down -- the row prints its label twice -- and a state word in the text of
    a checkable item ("visible", "hidden") restates what the indicator already says.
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
        tab.controls.set_channels(["shade", "vertex_normal"], "shade")
        tab.controls.set_layers(["normals", "voxels"], {"normals": True})
        tab.overlay.set_channel("shade")
        tab.overlay.set_frame_ms(1.5)
        tab.overlay.set_item_count(4)
        _pump()
        return tab

    def _picker_panel(self):
        """A representation picker with rows built, so the row sweep has something to read."""
        picker = RepresentationPicker(controller=FakeController(21))
        self.widgets.append(picker)
        picker.resize(320, 400)
        picker.show()
        _pump(2)
        nodes = picker._facade.node_ids()[:6]
        picker.set_nodes(nodes, focus=nodes[0] if nodes else None)
        _pump(2)
        return picker

    def _hierarchy_panel(self):
        tab = HierarchyGraphTab(controller=FakeController(24))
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
        the button rows and the header row of the material editor, and every row of the
        representation picker.
        """
        controller = FakeController(12, materials=2)
        # The two panels the ruling names.  The HUD and the hierarchy sweep are already
        # covered by :meth:`test_no_label_repeats_the_words_of_the_control_beside_it`, and
        # building them again here would spend UI tier seconds on a second fixture set.
        panels = (("material editor", self._material_panel(controller=controller)),
                  ("representation picker", self._picker_panel()))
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

    def test_the_picker_rows_print_their_words_once(self):
        """The bool column belongs to the check indicator, never to the row text."""
        picker = self._picker_panel()
        self.assertGreater(picker.list.count(), 0, "the picker built no rows")
        checkable = [row for row in range(picker.list.count())
                     if picker.list.item(row).flags() & Qt.ItemIsUserCheckable]
        self.assertGreater(len(checkable), 0, "no row has a check indicator")
        self.assertEqual(_repeated_item_words(picker.list), [])
        # The row text is the representation name, so the state has to be readable from the
        # indicator alone -- flipping it must not change one character of the text.
        row = checkable[0]
        item = picker.list.item(row)
        before = item.text()
        item.setCheckState(Qt.Unchecked if item.checkState() == Qt.Checked
                           else Qt.Checked)
        _pump(2)
        self.assertEqual(item.text(), before,
                         "toggling the check changed the row wording")
        self.assertEqual(_repeated_item_words(picker.list), [])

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

        * the material detail line prints the name the table holds -- the full path, which
          a list entry abbreviated to ``index  shortname`` cannot show, and which this line
          exists to let the user select and copy;
        * the HUD prints the active channel, because section 4.3 puts a channel readout in
          the top right corner, while the combo is the way that channel gets changed.
        """
        tab = self._material_panel(controller=_SilentMaterialController())
        name = tab.name_label.text()
        self.assertTrue(name)
        self.assertEqual(name, str(tab.materials()[0]["name"]))
        self.assertTrue(tab.name_label.textInteractionFlags()
                        & Qt.TextSelectableByMouse)
        hud = self._viewport_panel()
        self.assertEqual(hud.channel(), hud.channel_combo.currentText())
        self.assertIn("CHANNEL", hud.overlay.status_text())
        self.assertIn(hud.channel(), hud.overlay.status_text())


# ---------------------------------------------------------------------------
# integration inside the window
# ---------------------------------------------------------------------------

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

    def test_graph_selection_drives_picker_and_viewport(self):
        graph = self.window.hierarchy_tab().graph
        # Raise the viewport: the idle pump is gated on visibility, so a frame is only
        # produced for a view somebody can see.  Raising the panel is what the user
        # does, and it is the documented way (``add_tab`` of an open kind).
        self.window.add_tab("viewport")
        graph.set_selected_nodes([8])
        _pump()
        self.assertEqual(self.window.selected_nodes, [8])
        items = self.window.viewport_tab().render_items()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0][0], 8)
        # The renderer saw a frame request after the selection.  Frames come from the
        # idle pump, so this waits one real pump interval rather than pretending
        # processEvents is a clock: a hidden viewport is not handed GPU time, and a
        # visible one only draws once the interval has actually expired.
        _settle(60.0)
        self.assertGreater(self.renderer.render_count, 0,
                           self.window.viewport_tab().snapshot())

    def test_multi_selection_yields_one_item_per_node(self):
        graph = self.window.hierarchy_tab().graph
        graph.set_selected_nodes([8, 9, 10, 1])
        _pump()
        nodes = sorted(node for node, _c, _k in
                       self.window.viewport_tab().render_items())
        self.assertEqual(nodes, [1, 8, 9, 10])

    def test_picker_choice_updates_render_items(self):
        graph = self.window.hierarchy_tab().graph
        graph.set_selected_nodes([8])
        _pump()
        picker = self.window.picker()
        reps = self.controller.representations(8)
        before = self.window.viewport_tab().render_items()[0]
        self.assertTrue(picker.choose(8, 0))
        _pump()
        after = self.window.viewport_tab().render_items()[0]
        self.assertEqual(after[0], 8)
        self.assertNotEqual(after[1], before[1])
        self.assertEqual(after[2], reps[0]["kind"])

    def test_hiding_a_pair_removes_its_item(self):
        graph = self.window.hierarchy_tab().graph
        graph.set_selected_nodes([8, 9])
        _pump()
        self.assertEqual(len(self.window.viewport_tab().render_items()), 2)
        node, cluster, _kind = self.window.viewport_tab().render_items()[0]
        self.window.picker().set_pair_visible(node, cluster, False)
        _pump()
        remaining = self.window.viewport_tab().render_items()
        self.assertEqual(len(remaining), 1)
        self.assertNotEqual(remaining[0][1], cluster)

    def test_picker_panel_is_hosted_in_hierarchy_tab(self):
        tab = self.window.hierarchy_tab()
        self.assertIsNotNone(tab.picker_widget())
        self.assertIs(tab.picker_widget(), self.window.picker())
        # Only the three contract tab kinds are registered.
        kinds = set(t.split(":", 1)[0] for t in self.window.tab_ids())
        self.assertTrue(kinds.issubset({"hierarchy", "viewport", "material"}))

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
        self.assertEqual(self.window.hierarchy_tab().graph.scene_stats()["nodes"], 9)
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
        os.path.join(UI_DIR, "hierarchy_graph.py"),
        os.path.join(UI_DIR, "representation_picker.py"),
        os.path.join(UI_DIR, "viewport_tab.py"),
        os.path.join(UI_DIR, "status_overlay.py"),
        os.path.join(UI_DIR, "status_text.py"),
        os.path.join(UI_DIR, "material_editor.py"),
        os.path.join(_PKG_ROOT, "tests", "test_ui_docks.py"),
    )
    #: The two modules the UI tier ships, both audited for dead gates below.
    TEST_FILES = (
        os.path.join(_PKG_ROOT, "tests", "test_ui_docks.py"),
        os.path.join(_PKG_ROOT, "tests", "test_ui_app.py"),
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
        code in either UI test module ever assigned, so on the runs where the rendercanvas exit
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
        pixmap = widget.grab(rect) if rect is not None else widget.grab()
        self._set(pixmap)

    @classmethod
    def from_pixmap(cls, pixmap):
        """The same probe over an icon pixmap, which has no widget to grab."""
        probe = cls.__new__(cls)
        probe._set(pixmap)
        return probe

    def _set(self, pixmap) -> None:
        self.image = pixmap.toImage()
        self.width = self.image.width()
        self.height = self.image.height()

    def value(self, x: int, y: int) -> str:
        color = self.image.pixelColor(int(x), int(y))
        if color.alpha() < 8:
            return "clear"
        return "#%06x" % (color.rgb() & 0xFFFFFF)

    def count(self, hexcolor: str) -> int:
        return sum(1 for y in range(self.height)
                   for x in range(self.width) if self.value(x, y) == hexcolor)

    def row_widths(self, hexcolor: str) -> list:
        """How many pixels of ``hexcolor`` each row holds, empty rows included."""
        target = str(hexcolor).lower()
        return [sum(1 for x in range(self.width) if self.value(x, y) == target)
                for y in range(self.height)]

    def filled_block(self, hexcolor: str, min_width: int = 5,
                     min_rows: int = 3) -> bool:
        """True when ``min_rows`` consecutive rows all hold the *same* ``min_width`` pixels.

        Equal widths are the point.  A box repeats its width on every row; a tapered arrow
        never repeats one, and a 1px border strip repeats a width too small to be a glyph.
        """
        run = 0
        previous = None
        for width in self.row_widths(hexcolor):
            if width >= min_width and width == previous:
                run += 1
            else:
                run = 1 if width >= min_width else 0
            previous = width
            if run >= min_rows:
                return True
        return False

    def tapering(self, hexcolor: str, min_rows: int = 3) -> bool:
        """True when the color's rows form a strictly shrinking sequence.

        That is the drawn arrow: one pixel wide at the point, widest at the base, no two rows
        alike.  ``sorted(reverse)`` plus uniqueness is what a filled box cannot satisfy.
        """
        widths = [value for value in self.row_widths(hexcolor) if value]
        if len(widths) < min_rows:
            return False
        return widths == sorted(widths, reverse=True) and len(set(widths)) == len(widths)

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
    is the program's glyph" instead of hard coding a shape nobody is changing by hand.
    """
    image = pixmap.toImage()
    total = 0
    for y in range(image.height()):
        for x in range(image.width()):
            color = image.pixelColor(x, y)
            if color.alpha() > 200 and (color.rgb() & 0xFFFFFF) == 0x000000:
                total += 1
    return total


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
        for absent in ("down-arrow", "titlebar-close-icon", "titlebar-normal-icon"):
            self.assertNotIn(absent, qss)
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
        a paired run measured it at +52 ms on 1.3 s of widget-heavy cases (``cache/p16_paired.log``)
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
        (``cache/p16_probe4.log`` measured a 14px pixmap at icon size 16 losing all of them).
        """
        ink = theme_module.PALETTE["fg"]
        cases = ((icons.close_pixmap, ink), (icons.float_pixmap, ink),
                 (icons.arrow_pixmap, icons.ACCENT))
        # The per-pixel walk runs on the smallest and the largest size only: 12px is where a
        # drawn cross can vanish, 24px is where it can grow out of its box.  Every size still
        # has to come back at the requested width, which is the resampling guarantee.
        walked = (icons.ICON_SIZES[0], icons.ICON_SIZES[-1])
        for factory, color in cases:
            name = factory.__name__
            for size in icons.ICON_SIZES:
                pixmap = factory(size)
                self.assertEqual(pixmap.width(), size, name)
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
            icon = icons.close_icon() if color == ink else icons.arrow_icon(color)
            self.assertFalse(icon.isNull(), name)
            self.assertGreater(_pixmap_ink(icon.pixmap(14, 14)) if color == ink
                               else 1, 0, name)

    # -- the combo arrow -----------------------------------------------------
    def test_the_combo_arrow_tapers_and_carries_the_accent(self):
        """The arrow the user saw as a black square is now a themed triangle.

        Two independent properties, both measured on the style's own arrow rectangle: the
        accent is present (the old rule painted none of it), and its rows shrink by one width
        each (a box cannot).  The rectangle comes from ``SC_ComboBoxArrow`` so the shape is
        judged where Qt puts the affordance, not where the test guesses it.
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
        picker = RepresentationPicker(controller=None)
        self.addCleanup(_destroy, picker)
        surfaces.append(("representation picker", picker))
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
        popup = RepresentationPopup()
        self.addCleanup(_destroy, popup)
        surfaces.append(("representation popup", popup))
        found = 0
        for label, surface in surfaces:
            for combo in surface.findChildren(QComboBox):
                found += 1
                self.assertIsInstance(combo, icons.ThemedComboBox,
                                      "%s builds a plain %s named %r" % (
                                          label, type(combo).__name__, combo.objectName()))
        self.assertGreaterEqual(found, 5, "the walk found %d combos: %r"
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
        icon against the factory's pixmap, and by :func:`atreeviewer.ui.icons.is_armed`, which is
        the cache-key comparison the production guard itself makes.  A platform glyph has 0 pure
        ink pixels at 14px (``cache/p16_arm9.log``), so it fails both.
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
            self.assertEqual(_pixmap_ink(button.icon().pixmap(14, 14)),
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
        delivers a ``Polish`` to a hidden dock during its own construction (``cache/p16_arm11.log``
        records events QChildEvent, Polish, FontChange, PaletteChange on a never-shown panel), so
        the dock-level hook in :mod:`atreeviewer.ui.dock_manager` reaches the same state and either
        site alone turns the paired source revert green.  The revert that discriminates the corner
        is the mechanism itself (``cache/p16_revert3.log``: the arming mechanism off leaves five RED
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
            self.assertEqual(_pixmap_ink(button.icon().pixmap(14, 14)),
                             _pixmap_ink(factory(14)),
                             "%s rests on another icon before it is shown" % name)

    def test_the_platform_answer_is_not_a_theme_glyph(self):
        """Arming is load bearing: a dock nobody arms draws Qt's own pixmaps, in no theme color.

        Under the committed sheet an ordinary ``QDockWidget`` still shows *something* in the
        corner, but it is the platform glyph -- 92 anti-aliased pixels whose top colors are
        ``#2b2a29`` and ``#161515``, none of them in the palette, and 0 of them theme ink
        (``cache/p16_arm9.log``).  The sheet cannot name an image file (CONTRACT.md 7.1), which is
        the whole reason :func:`atreeviewer.ui.icons.arm_titlebar` exists, so the gate is measured
        on an un-armed dock and on the style answer it gets.
        """
        dock = QDockWidget("plain", self.window)
        dock.setWidget(QLabel("content"))
        dock.setFeatures(QDockWidget.DockWidgetClosable | QDockWidget.DockWidgetFloatable)
        dock.resize(420, 260)
        dock.show()
        _pump(3)
        self.addCleanup(_destroy, dock)
        ink = theme_module.PALETTE["fg"]
        self.assertEqual(len(icons.titlebar_buttons(dock)), 2,
                         "Qt did not build the two title buttons")
        for button in icons.titlebar_buttons(dock):
            name = str(button.objectName())
            self.assertFalse(button.icon().isNull(),
                             "%s is null without the old properties: the sheet is wrong again" % name)
            self.assertEqual(_pixmap_ink(button.icon().pixmap(14, 14)), 0,
                             "%s holds a theme glyph nobody armed" % name)
            self.assertEqual(_GrabProbe(button).count(ink), 0,
                             "%s drew theme ink unarmed: %s"
                             % (name, _GrabProbe(button).summary(ink)))
            self.assertFalse(icons.is_armed(button), name)
        style = self.app.style()
        self.assertNotIn("atreeviewer", type(style).__module__, type(style))
        for standard in (QStyle.StandardPixmap.SP_TitleBarCloseButton,
                         QStyle.StandardPixmap.SP_TitleBarNormalButton):
            self.assertEqual(_pixmap_ink(style.standardIcon(standard).pixmap(14, 14)), 0,
                             "the style started answering a theme glyph: %s" % standard)

    def test_an_unarmed_dock_under_the_old_properties_loses_the_corner(self):
        """The revert control: put the trick back where the fix does not reach, and it is invisible.

        A dock the ui does not arm, under the two ``none`` properties the theme used to carry, is
        exactly the reported defect: ``QStyleSheetStyle`` answers the properties itself and never
        asks the style below it, so both buttons hold a null icon, their size hint collapses to
        18x4 and the corner paints nothing but the title bar (``cache/p16_probe3.log``).  Arming
        that same dock under that same sheet is the GREEN half, which is the half a stylesheet edit
        on its own never delivered -- and it is why the committed ``TabPanel`` keeps its glyph even
        with these properties re-applied (``cache/p16_arm9.log``).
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
            self.assertLess(button.height(), 10,
                            "%s stayed %dx%d" % (name, button.width(), button.height()))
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
        dock armed once and floated came back with 0 ink pixels on both buttons (row C of
        ``cache/p16_arm5.log``; widening the dock-level event list to ParentChange and
        LayoutRequest changed nothing, row A).  :func:`arm_titlebar` therefore leaves a filter on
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
        re-asking its style on every theme change did to the corner (``cache/p16_probe3.log``:
        ``null=True``, geometry back to 18x4).  Arming after the event is what the fix is built on,
        and the second half of this case is the proof it works through the *reason* the corner went
        missing: the two ``none`` properties are re-applied to the live app, and the panel keeps the
        theme's glyph, because the dock re-puts it there instead of asking the sheet (measured in
        the ``: none applied`` row of ``cache/p16_arm9.log``).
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
#: 10.8 pays the two UI suites 16 s of the 45 s default run together; this one carries no GPU
#: child, so it holds itself far below its share and leaves the rest to ``test_ui_app``,
#: whose own ceiling tracks the measured canvas child.  3.0 s was set when the file last
#: measured 2.3 s.  The CONTRACT.md 10.20 close-path cases (``TestFirstFrameAfterClose``)
#: and the empty-resize pixel case (``TestEmptyViewportResize``) build real windows with a
#: mounted canvas, which put the measured run at 3.02-3.21 s, so the ceiling moved to 3.4 s
#: rather than cutting an assertion.  When the row sweeps and the alpha_clip case were added
#: the run crossed the ceiling, so the same commit trimmed waits instead of assertions: the
#: idle-stop confirmation window went 250 ms -> 160 ms (still 16 ticks at the 10 ms interval
#: and still longer than the 150 ms idle threshold it is checking) and the two resume cases
#: idle at 60 ms instead of 120 ms, which measures 3.10-3.17 s.  The pair still sits inside
#: the 10.8 allocation, and a change here has to be checked against the other file.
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
#: The pair still sits inside the 10.8 allocation: 3.8 s here plus the 5.49 s the same run
#: measured for ``test_ui_app`` is 9.3 s of the 16 s the two UI suites share.  What this
#: number does not bound is contention - a deliberately saturated box (24 spinners plus two
#: concurrent delivered runs) took 18.70 s and reported only this ceiling.
TIME_BUDGET_S = 3.8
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
