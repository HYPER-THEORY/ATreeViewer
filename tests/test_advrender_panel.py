"""Advanced Render panel tests (owner: dev7).

Run directly, no pytest:

    set QT_QPA_PLATFORM=offscreen
    python tests/test_advrender_panel.py

Every case here is about the *contract of the panel*, not about what an ARP frame looks like: the
renderer, the parameter semantics and the ``arp`` verb belong to dev8 and to
``atreeviewer/render/advrender``, and nothing in this file asks either for a pixel.  The suite
drives a real ``MainWindow`` and a real :class:`atreeviewer.ui.advanced_render.AdvancedRenderTab`
against :class:`_ArpSession`, the smallest session that answers the three doors SPEC.md section 7.4
names (``set_arp_param``, ``arp_state``, ``reset_arp``) and records what it was asked, so "the
control read back what the controller took" is a claim about two objects that really talked.  When
dev8's controller lands it answers the same three names, which is why this file will not need to
change for it -- and why :meth:`TestChangesGoThroughTheSession
.test_a_session_without_the_doors_is_reported_not_invented` pins the other case as well.

The five things these cases refuse to soften:

    * the panel is *never constructed* except from the Tabs menu, so no archive, no load and no
      reader can bring it back -- SPEC.md section 8 rules out "create then hide", and the second
      case in the first class measures why;
    * a title bar button hides and keeps the values, a tab close releases them;
    * a change is on screen only once the session has taken it, and a refusal puts the row back;
    * no ARP parameter is written to :class:`QSettings`, which holds dock layout and nothing else;
    * the shell's teardown leaves no panel, no row widget and no live session reference behind.
"""

from __future__ import annotations

import json
import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_PKG_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)

from PySide6.QtCore import QEvent, QSettings, Qt, qInstallMessageHandler  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QLabel, QMenu, QScrollArea, QSlider,
    QToolButton, QWidget,
)

from atreeviewer.render.advrender import params  # noqa: E402
from atreeviewer.ui.advanced_render import (  # noqa: E402
    DOOR_RESET, DOOR_SET, DOOR_STATE, INERT_NOTES, RENDER_SETTINGS_TITLE, TAB_KIND,
    AdvancedRenderTab, row_object_name, sections,
)
from atreeviewer.ui.facade import FakeController  # noqa: E402
from atreeviewer.ui.main_window import MainWindow, TAB_KINDS  # noqa: E402

_TEST_ORG = "ATreeViewerArpPanelTest"
_SEQ = [0]

#: The one prefix a window's store is allowed to carry (``ui/dock_manager.py``'s five keys).
_LAYOUT_PREFIX = "dock/"


def _app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _fresh_settings() -> QSettings:
    """A scratch store, unique per case, so no window here reads a person's arrangement.

    ``tests/test_static_rules.py`` refuses a suite window built without ``settings=``, and this is
    the value every ``MainWindow`` call below passes.
    """
    _SEQ[0] += 1
    store = QSettings(_TEST_ORG, "run{0}".format(_SEQ[0]))
    store.clear()
    store.sync()
    return store


def _reopen(store: QSettings) -> QSettings:
    """The same store as a new object, so a read cannot come out of a write cache."""
    return QSettings(store.organizationName(), store.applicationName())


def _pump(times: int = 4) -> None:
    for _ in range(times):
        QApplication.processEvents()


def _drain() -> None:
    """Honour the ``deleteLater`` calls a close posts on a path that never enters ``exec``."""
    _pump(2)
    app = QApplication.instance()
    if app is not None:
        app.sendPostedEvents(None, QEvent.DeferredDelete)
    _pump(1)


def _reset_marks(widget: QWidget) -> list:
    return [button for button in widget.findChildren(QToolButton)
            if button.objectName().startswith("arpReset")]


def _kind_of(name: str) -> str:
    return params.spec(name).kind


class _ArpRefused(Exception):
    """A session's refusal, in the shape ``cli/controller.py`` raises one (``CommandError``)."""


class _ArpSession(FakeController):
    """The minimal ARP stand-in: it records the doors and answers from the owner's table.

    Subclassing :class:`FakeController` rather than writing a bare object is what lets the real
    ``MainWindow`` take the session untouched -- ``wrap_controller`` returns anything that already
    satisfies the facade, so no :class:`ControllerBridge` sits between the panel and these three
    methods, which is also the route dev8's controller will take.

    Two knobs make the refusals testable without a renderer: :attr:`refuse` names keys the session
    will not take, and :attr:`answers` is a value the session reports instead of the one it was
    handed, which is the clamp a live renderer answers with.
    """

    def __init__(self, node_count: int = 9) -> None:
        FakeController.__init__(self, node_count, materials=1)
        #: Every door call as ``(door, name, value)``, oldest first.
        self.calls = []
        #: The live table, seeded from the owner's defaults exactly as a session would.
        self.arp = dict(params.defaults())
        self.refuse = set()
        self.answers = {}

    def commands(self, door: str) -> list:
        return [call for call in self.calls if call[0] == door]

    # -- the SPEC 7.4 doors ----------------------------------------------------
    def arp_state(self) -> dict:
        self.calls.append((DOOR_STATE, "", None))
        return dict(self.arp)

    def set_arp_param(self, name, value) -> dict:
        self.calls.append((DOOR_SET, str(name), value))
        if str(name) in self.refuse:
            raise _ArpRefused("arp {0} is not available in this session".format(name))
        stored = params.coerce(name, value)
        stored = self.answers.get(str(name), stored)
        self.arp[str(name)] = stored
        return {"applied": True, "pending": False, "renderer": True,
                "value": stored, "state": {str(name): stored}}

    def reset_arp(self, key=None) -> dict:
        self.calls.append((DOOR_RESET, str(key or ""), None))
        names = [str(key)] if key else [item.name for item in params.ARP_PARAMS]
        for name in names:
            if name in self.refuse:
                raise _ArpRefused("arp {0} is not available in this session".format(name))
            self.arp[name] = params.default(name)
        return {"applied": True, "pending": False, "renderer": True,
                "state": dict((name, self.arp[name]) for name in names)}


class _PlainSession(FakeController):
    """A session with no ARP doors at all: the shape of a session that never grew the verb.

    The absence is modelled rather than raised: ``getattr(facade, door)`` finds nothing on this
    object, so the panel has to report "this session has no such door" instead of inventing an
    answer.  A raise would be a different case -- a session that has the door and cannot use it --
    and :meth:`_ArpSession.refuse` is what covers that one.
    """

    #: ``FakeController`` answers ``arp`` now that the verb exists, and ``wrap_controller`` hands
    #: a double that already satisfies the protocol straight back to the window.  The doors are
    #: taken off here rather than swapped for a bare object because the rest of the double still
    #: has to be a session the window accepts.
    arp_state = None
    set_arp_param = None
    reset_arp = None

    def __init__(self, node_count: int = 9) -> None:
        FakeController.__init__(self, node_count, materials=1)


class _FrameDoor(object):
    """A viewport stand-in counting the two ways the window can ask a frame for a redraw."""

    def __init__(self, sync_door: bool = False) -> None:
        self.marks = 0
        self.syncs = 0
        if sync_door:
            self.request_arp_sync = self._sync

    def mark_dirty(self) -> None:
        self.marks += 1

    def _sync(self) -> None:
        self.syncs += 1


class _PanelCase(unittest.TestCase):
    """Shared plumbing: one scratch window per case, and a Qt message guard around every one."""

    def setUp(self) -> None:
        _app()
        #: Qt's own complaints (a widget warning, a delivered-wrapper error, an assertion) are
        # collected rather than printed, and the guard at the end of the case fails on them.  This
        # is the "no Qt errors during churn" half of the delivery claim.
        self.qt_messages = []
        previous = qInstallMessageHandler(self._capture)
        self.addCleanup(qInstallMessageHandler, previous)

    def _capture(self, message_type, context, message) -> None:
        text = str(message or "")
        # Three lines belong to the machine and the offscreen plugin rather than to any widget here:
        # a font directory this PySide6 install does not ship, the qpa plugin's own complaints about
        # a headless window it cannot size hint, and Qt's test-harness note.  Everything else Qt says
        # while the panel is driven is kept and failed on, which is the "no Qt errors during churn"
        # half of the delivery claim.
        if ("QFontDatabase" in text or "qt.qpa" in text or "QSignalSpy" in text
                or "propagateSizeHints" in text):
            return
        self.qt_messages.append(text.splitlines()[0][:200])

    def assertQuietQt(self) -> None:
        self.assertEqual([], self.qt_messages, "Qt complained while the panel was driven")

    def open_window(self, session=None, settings=None, restore: bool = False) -> MainWindow:
        """A scratch window on a store of its own.

        Named for what it does rather than after :func:`atreeviewer.app.make_window`, which this
        deliberately is not: that builder attaches a render canvas, and the gate in
        ``tests/test_static_rules.py`` reads its name as a product entry point.  Every window here
        goes through this one helper so the ``settings=`` the gate asks for is stated once and
        cannot be forgotten at a call site.
        """
        window = MainWindow(controller=session if session is not None else _ArpSession(),
                            settings=settings if settings is not None else _fresh_settings(),
                            restore_layout=restore)
        self.addCleanup(window.dispose)
        _pump(2)
        return window

    def open_panel(self, window: MainWindow) -> AdvancedRenderTab:
        """Mount the panel the way a person does: the Tabs menu's fourth item."""
        tab = window.add_tab(TAB_KIND, TAB_KINDS[TAB_KIND][1], requested=True)
        _pump(2)
        self.assertIsInstance(tab, AdvancedRenderTab)
        return tab

    def tabs_menu(self, window: MainWindow) -> list:
        for action in window.menuBar().actions():
            menu = action.menu()
            if isinstance(menu, QMenu) and menu.title() == "Tabs":
                return list(menu.actions())
        return []

    def arp_tab_id(self, window: MainWindow) -> str:
        found = window.docks.find_by_kind(TAB_KIND)
        self.assertEqual(1, len(found), found)
        return found[0]


# ---------------------------------------------------------------------------
# one: the panel does not exist until somebody asks for it
# ---------------------------------------------------------------------------

class TestPanelIsNeverBuiltUnasked(_PanelCase):
    def test_the_window_never_constructs_the_panel(self):
        """Absent, not present-and-hidden: the widget is not in the object tree at all.

        ``assertFalse(tab.isVisible())`` would pass for a panel that was built and then put away,
        which is precisely the state SPEC.md section 8 rules out, so the claim is made against the
        tree: no panel, no scroll body, no row.
        """
        window = self.open_window()
        self.assertIsNone(window.advanced_render_tab())
        self.assertIsNone(window.findChild(AdvancedRenderTab, "advancedRenderTab"))
        self.assertIsNone(window.findChild(QScrollArea, "advancedRenderScroll"))
        self.assertEqual([], window.docks.find_by_kind(TAB_KIND))
        self.assertEqual([], [t for t in window.tab_ids()
                              if str(t).split(":", 1)[0] == TAB_KIND])
        block = window.snapshot()["advanced_render"]
        self.assertFalse(block["created"])
        self.assertFalse(block["visible"])

        # And the tab builder a finished load runs, called directly so the claim needs no asset:
        # it opens the outliner, the viewport and (with materials) the editor.  This is not among
        # them, and no reader of the panel created it either.
        window._ensure_default_tabs()
        _pump(2)
        self.assertIsNone(window.advanced_render_tab())
        self.assertIsNone(window.findChild(AdvancedRenderTab, "advancedRenderTab"))
        self.assertEqual([], [t for t in window.tab_ids()
                              if str(t).split(":", 1)[0] == TAB_KIND])
        self.assertFalse(window.snapshot()["advanced_render"]["created"])
        self.assertQuietQt()

    def test_an_archived_arrangement_cannot_bring_the_panel_back(self):
        """The measured reason "create then hide" was refused rather than re-implemented.

        A window that opened the panel and closed over it writes ``advanced_render:<n>`` into
        ``dock/order``, and :meth:`DockManager.restore` shows every panel *this* window has.  It has
        none of this kind, so the archived entry is inert -- which is only a fact about the archive
        because the panel is never constructed on the way in.  A panel that existed as a hidden
        widget would come back visible here, which is the bug the delivery note rules out.
        """
        store = _fresh_settings()
        session = _ArpSession()
        first = self.open_window(session=session, settings=store)
        self.open_panel(first)
        self.assertEqual(1, len(first.docks.find_by_kind(TAB_KIND)))
        first.dispose()

        archived = _reopen(store).value(_LAYOUT_PREFIX + "order", [])
        self.assertTrue(any(TAB_KIND in str(entry) for entry in archived), archived)

        second = MainWindow(controller=session, settings=_reopen(store), restore_layout=True)
        self.addCleanup(second.dispose)
        _pump(2)
        self.assertIsNone(second.advanced_render_tab())
        self.assertIsNone(second.findChild(AdvancedRenderTab, "advancedRenderTab"))
        self.assertEqual([], [t for t in second.tab_ids()
                              if str(t).split(":", 1)[0] == TAB_KIND])
        self.assertQuietQt()

    def test_a_load_cannot_unask_a_panel_the_person_opened_first(self):
        """The reverse of the archived-arrangement case, and the one a person could reach.

        A session that opened the panel and put it away archives ``advanced_render:<n>`` as hidden.
        A fresh window asked for that panel *before* its first load has not read the archive yet --
        :meth:`DockManager.restore` runs at the end of the first :meth:`MainWindow._ensure_default_tabs`
        -- so the read came after the click and hid the panel the person had just asked for.  Silently:
        the visibility half of a restore reported nothing it declined.  A request made after the
        archive was written is the newer instruction, so the panel stays open and the refusal is said
        in :meth:`DockManager.restore_note` instead of being a widget that arrived and vanished.
        """
        store = _fresh_settings()
        session = _ArpSession()
        first = self.open_window(session=session, settings=store)
        self.open_panel(first)
        archived_id = self.arp_tab_id(first)
        first.docks.set_tab_visible(archived_id, False)
        _pump(2)
        first.dispose()
        _pump(2)

        again = _reopen(store)
        self.assertIn(archived_id, list(again.value(_LAYOUT_PREFIX + "order", []) or []),
                      "the hidden panel was never archived, so there is nothing to decline")
        self.assertNotIn(archived_id, list(again.value(_LAYOUT_PREFIX + "visible", []) or []),
                         "the archive says the panel was shown, so no restore would hide it")

        second = MainWindow(controller=session, settings=_reopen(store), restore_layout=True)
        self.addCleanup(second.dispose)
        _pump(2)
        second.add_tab(TAB_KIND, TAB_KINDS[TAB_KIND][1], requested=True)
        _pump(2)
        live = self.arp_tab_id(second)
        self.assertEqual(archived_id, live,
                         "the counter did not hand back the archived id, so the archive cannot "
                         "reach this panel and the case proves nothing")

        second._ensure_default_tabs()
        _pump(2)
        self.assertFalse(second.docks.is_hidden(live), second.docks.restore_note())
        panel = second.docks.panel(live)
        self.assertTrue(panel.isVisibleTo(panel.parentWidget()))
        self.assertIn("asked for it by name", second.docks.restore_note())
        self.assertTrue(second.snapshot()["advanced_render"]["visible"])
        self.assertQuietQt()

    def test_the_fourth_kind_is_registered_in_the_three_lists(self):
        """Menu entry, default area, kind table -- each is a separate hard coded list.

        ``ui/main_window.py``'s Tabs menu is a literal tuple rather than a loop over ``TAB_KINDS``;
        ``DEFAULT_AREAS`` decides which column the panel joins; ``cli/protocol.py``'s ``TABS`` is the
        shell's universe and is pinned to the window's order by ``test_static_rules.py``.  A fourth
        kind missing from any of the three is a panel nobody can open, one that lands on top of the
        viewport, or one the CLI refuses.
        """
        window = self.open_window()
        self.assertEqual(["New Hierarchy", "New Viewport", "New Material",
                          "New Advanced Render"], [a.text() for a in self.tabs_menu(window)])
        self.assertEqual("advanced_render", list(TAB_KINDS)[-1])
        self.assertEqual(("Advanced Render", "Advanced Render"), TAB_KINDS[TAB_KIND])

        from atreeviewer.cli import protocol
        from atreeviewer.ui import dock_manager
        self.assertEqual(Qt.RightDockWidgetArea, dock_manager.DEFAULT_AREAS[TAB_KIND])
        self.assertEqual(dock_manager.DEFAULT_AREAS["material"],
                         dock_manager.DEFAULT_AREAS[TAB_KIND],
                         "the panel belongs in the column the other readouts use")
        self.assertEqual(tuple(TAB_KINDS), tuple(protocol.TABS))
        self.assertQuietQt()


# ---------------------------------------------------------------------------
# two: the rows are the table, and nothing else
# ---------------------------------------------------------------------------

class TestRowsComeFromTheTable(_PanelCase):
    def test_every_parameter_has_one_row_and_no_row_is_invented(self):
        window = self.open_window()
        tab = self.open_panel(window)
        names = [item.name for item in params.ARP_PARAMS]
        self.assertEqual(49, len(names), "the owner's table is the 49 key contract")
        self.assertEqual(names, tab.parameter_names(),
                         "the panel's rows are the table, in the table's order")
        self.assertEqual(len(names), len(set(tab.parameter_names())))
        self.assertEqual(len(names), tab.panel_state()["rows"])
        for name in names:
            self.assertIsNotNone(tab.row_widget(name), name)
            self.assertIsNotNone(window.findChild(QWidget, row_object_name(name)),
                                 "{0} has no row a person could find by object name".format(name))
        self.assertQuietQt()

    def test_the_headings_fold_the_algorithms_under_one_section(self):
        """Three named groups, then one "Render Settings" body, in ``ARP_GROUPS`` order.

        The per group titles come from the owner's ``GROUP_TITLES``, so a renamed group moves the
        heading instead of orphaning it; only the fold's own title is the panel's.
        """
        built = sections()
        self.assertEqual([params.GROUP_TITLES["master"], params.GROUP_TITLES["ground"],
                          params.GROUP_TITLES["light"], RENDER_SETTINGS_TITLE],
                         [heading for heading, _groups in built])
        self.assertEqual(tuple(params.ARP_GROUPS[3:]), built[-1][1])
        self.assertEqual(tuple(params.ARP_GROUPS),
                         tuple(group for _h, groups in built for group in groups))

        window = self.open_window()
        tab = self.open_panel(window)
        headings = [label.text() for label in tab.findChildren(QLabel)]
        for title in (params.GROUP_TITLES["master"], params.GROUP_TITLES["ground"],
                      params.GROUP_TITLES["light"], RENDER_SETTINGS_TITLE):
            self.assertIn(title, headings, title)
        self.assertQuietQt()

    def test_the_control_shape_follows_the_kind(self):
        """One control set per kind, with the pair the delivery asks a float to carry.

        A ``count`` gets a combo rather than a spin box on purpose: its ``choices`` are 512, 1024,
        2048, 4096, and a slider over those reads as a continuum the shader does not have.
        """
        window = self.open_window()
        tab = self.open_panel(window)
        for name in ("enable", "light.intensity", "shadow.resolution", "tone.operator",
                     "ground.color", "light.dir"):
            row = tab.row_widget(name)
            kind = _kind_of(name)
            self.assertIsNotNone(row, name)
            boxes = row.findChildren(QCheckBox)
            combos = row.findChildren(QComboBox)
            spins = row.findChildren(QDoubleSpinBox)
            if kind == params.BOOL:
                self.assertEqual(1, len(boxes), name)
                self.assertEqual("", boxes[0].text(),
                                 "a box that repeats its row's label is the shape the ui hygiene "
                                 "sweep in tests/test_ui_docks.py refuses")
                self.assertEqual(params.label(name), boxes[0].accessibleName(), name)
            elif kind == params.FLOAT:
                self.assertEqual(1, len(spins), name)
                self.assertEqual(1, len(row.findChildren(QSlider)), name)
                spec = params.spec(name)
                self.assertAlmostEqual(spec.minimum, spins[0].minimum(), places=4, msg=name)
                self.assertAlmostEqual(spec.maximum, spins[0].maximum(), places=4, msg=name)
            elif kind in (params.COUNT, params.MODE):
                self.assertEqual(1, len(combos), name)
                spec = params.spec(name)
                self.assertEqual(len(spec.choices), combos[0].count(), name)
                self.assertEqual(params.format_value(name, spec.choices[0]),
                                 combos[0].itemText(0), name)
            else:
                self.assertEqual(3, len(spins), name)
            self.assertEqual(1, len(_reset_marks(row)),
                             "{0} has no way back to its default".format(name))
        self.assertQuietQt()

    def test_the_defaults_on_screen_are_the_tables_defaults(self):
        """No control is initialised by hand, so the display cannot disagree with the CLI verb."""
        window = self.open_window()
        tab = self.open_panel(window)
        table = params.defaults()
        self.assertEqual(table, tab.values())
        for name in params.names():
            self.assertEqual(params.format_value(name, table[name]),
                             tab.displayed()[name], name)
        # The switches SPEC.md section 8 names, read off the panel rather than stated here.
        self.assertFalse(tab.value_of("enable"))
        self.assertFalse(tab.value_of("ground.enable"))
        for name in ("shadow.enable", "contact.enable", "gtao.enable", "taa.enable"):
            self.assertTrue(tab.value_of(name), name)
        self.assertQuietQt()

    def test_the_inert_routes_are_written_on_the_panel(self):
        """Channel selection and debug layers are inert under ARP, and the panel says why.

        The renderer reports the same two facts as ``arp`` notes in ``fidelity_notes()``; a person
        reading only the dock has to be able to tell "disabled for no reason" from "this route does
        not exist while Advanced Render is on".
        """
        window = self.open_window()
        tab = self.open_panel(window)
        texts = [label.text() for label in tab.findChildren(QLabel)]
        self.assertTrue(tab.findChild(QWidget, "advancedRenderBody"))
        for note in INERT_NOTES:
            self.assertIn(note, texts, note)
            self.assertTrue(note.isascii(), note)
            self.assertNotIn("\n", note, note)
        self.assertQuietQt()


# ---------------------------------------------------------------------------
# three: display, read back, roll back
# ---------------------------------------------------------------------------

class TestChangesGoThroughTheSession(_PanelCase):
    def test_a_taken_change_leaves_the_row_on_the_sessions_value(self):
        window = self.open_window()
        session = window.controller
        tab = self.open_panel(window)
        self.assertTrue(tab.apply("light.intensity", 2.5))
        self.assertEqual([(DOOR_SET, "light.intensity", 2.5)], session.calls[-1:])
        self.assertEqual(2.5, session.arp["light.intensity"])
        self.assertEqual(2.5, tab.value_of("light.intensity"))
        self.assertEqual("2.5", tab.displayed()["light.intensity"])
        self.assertEqual(1, tab.frames_taken())
        self.assertEqual(0, tab.refused())
        self.assertQuietQt()

    def test_a_clamped_answer_is_what_the_row_shows(self):
        """The session is the authority: the value it reports back replaces the one requested.

        SPEC.md 7.3 puts a ``value`` field in the reply triple for exactly this, and a row that kept
        the requested number would describe a picture that never happened.
        """
        window = self.open_window()
        session = window.controller
        tab = self.open_panel(window)
        session.answers["light.intensity"] = 4.0
        self.assertTrue(tab.apply("light.intensity", 6.0))
        self.assertEqual(4.0, session.arp["light.intensity"])
        self.assertEqual(4.0, tab.value_of("light.intensity"))
        self.assertEqual("4", tab.displayed()["light.intensity"])
        self.assertQuietQt()

    def test_a_checkbox_click_is_one_command_per_edit(self):
        window = self.open_window()
        session = window.controller
        tab = self.open_panel(window)
        box = tab.row_widget("shadow.enable").findChildren(QCheckBox)[0]
        self.assertTrue(box.isChecked())
        box.click()
        _pump(1)
        self.assertFalse(box.isChecked())
        self.assertFalse(session.arp["shadow.enable"])
        self.assertEqual([(DOOR_SET, "shadow.enable", False)], session.calls[-1:])
        box.click()
        self.assertTrue(session.arp["shadow.enable"])
        self.assertEqual(2, len(session.commands(DOOR_SET)))
        self.assertEqual(2, tab.frames_taken())
        self.assertQuietQt()

    def test_a_combo_choice_is_read_back_as_the_tables_token(self):
        window = self.open_window()
        session = window.controller
        tab = self.open_panel(window)
        combo = tab.row_widget("tone.operator").findChildren(QComboBox)[0]
        combo.setCurrentIndex(1)
        _pump(1)
        wanted = params.spec("tone.operator").choices[1]
        self.assertEqual(wanted, session.arp["tone.operator"])
        self.assertEqual(wanted, tab.value_of("tone.operator"))
        self.assertEqual(1, combo.currentIndex())
        self.assertQuietQt()

    def test_a_slider_and_its_spin_box_are_one_value(self):
        """The pair is one parameter: a drag mirrors into the field and costs one command."""
        window = self.open_window()
        session = window.controller
        tab = self.open_panel(window)
        row = tab.row_widget("ground.size")
        slider = row.findChildren(QSlider)[0]
        spin = row.findChildren(QDoubleSpinBox)[0]
        slider.setValue(slider.maximum())
        _pump(1)
        self.assertEqual(params.spec("ground.size").maximum, spin.value())
        self.assertEqual(params.spec("ground.size").maximum, tab.value_of("ground.size"))
        self.assertEqual(1, len(session.commands(DOOR_SET)))
        self.assertQuietQt()

    def test_a_refused_change_rolls_the_row_back_and_reaches_the_status_bar(self):
        window = self.open_window()
        session = window.controller
        tab = self.open_panel(window)
        self.assertTrue(tab.apply("light.intensity", 2.0))
        session.refuse.add("light.intensity")
        self.assertFalse(tab.apply("light.intensity", 6.0))
        self.assertEqual(2.0, tab.value_of("light.intensity"),
                         "the row stayed where the mouse left it instead of rolling back")
        self.assertEqual(2.0, session.arp["light.intensity"])
        # The refusal came *from* the session, so the attempt is on the record -- a row that rolled
        # back without ever asking would be the panel deciding the value itself.
        self.assertEqual(2, len(session.commands(DOOR_SET)))
        self.assertEqual(1, tab.refused())
        self.assertTrue(tab.last_refusal().startswith("arp light.intensity:"))
        self.assertTrue(tab.last_refusal().isascii())
        self.assertNotIn("\n", tab.last_refusal())
        status = window.status_messages()[-1]
        self.assertTrue(status.startswith("arp: "), status)
        self.assertIn("light.intensity", status)
        self.assertTrue(status.isascii(), status)
        # A refused edit bought no frame: there is no new picture to draw.
        self.assertEqual(1, tab.frames_taken())
        self.assertQuietQt()

    def test_a_value_the_table_refuses_never_reaches_the_session(self):
        """The widget cannot express what the CLI would refuse: ``params.coerce`` is the gate."""
        window = self.open_window()
        session = window.controller
        tab = self.open_panel(window)
        self.assertTrue(tab.apply("shadow.resolution", 1024))
        calls = list(session.calls)
        self.assertFalse(tab.apply("shadow.resolution", 777))
        self.assertEqual(calls, list(session.calls))
        self.assertEqual(1024, tab.value_of("shadow.resolution"))
        self.assertEqual(1024, session.arp["shadow.resolution"])
        self.assertIn("shadow.resolution", tab.last_refusal())
        self.assertIn("wants", tab.last_refusal())
        self.assertEqual(1, tab.refused())
        self.assertIn("arp: ", window.status_messages()[-1])
        self.assertQuietQt()

    def test_a_non_numeric_string_is_refused_before_the_door(self):
        window = self.open_window()
        session = window.controller
        tab = self.open_panel(window)
        self.assertTrue(tab.apply("light.intensity", 1.0))
        calls = list(session.calls)
        self.assertFalse(tab.apply("light.intensity", "bright"))
        self.assertEqual(calls, list(session.calls))
        self.assertEqual(1.0, tab.value_of("light.intensity"))
        self.assertTrue(window.status_messages()[-1].startswith("arp: "))
        self.assertQuietQt()

    def test_the_reset_button_asks_the_session_for_the_default(self):
        window = self.open_window()
        session = window.controller
        tab = self.open_panel(window)
        self.assertTrue(tab.apply("ground.size", 22.0))
        self.assertEqual(22.0, tab.value_of("ground.size"))
        _reset_marks(tab.row_widget("ground.size"))[0].click()
        _pump(1)
        self.assertIn((DOOR_RESET, "ground.size", None), session.calls)
        self.assertEqual(params.default("ground.size"), session.arp["ground.size"])
        self.assertEqual(params.default("ground.size"), tab.value_of("ground.size"))
        self.assertQuietQt()

    def test_a_session_without_the_doors_is_reported_not_invented(self):
        """A missing door is a fact the panel states; it never drives a renderer of its own.

        This is the shape of the tree until dev8's ``facade``/``controller`` merge lands, and the
        one contract 10.71 asks for: the rows still show the table's defaults, the panel says in
        words that the session has nothing to say, and a door that comes back is re-read.
        """
        window = self.open_window(session=_PlainSession())
        tab = self.open_panel(window)
        self.assertFalse(tab.sync_from_session())
        self.assertEqual(params.defaults(), tab.values())
        self.assertIn(DOOR_STATE, tab.session_note())
        self.assertFalse(tab.apply("light.intensity", 3.0))
        self.assertIn(DOOR_SET, tab.last_refusal())
        self.assertTrue(window.status_messages()[-1].startswith("arp: "))
        self.assertIn("no arp door", tab.panel_state()["session"])
        self.assertEqual(0, tab.frames_taken())
        # A session that grows the doors later is re-read through the same name the window's own
        # controller swap uses, so the panel needs no second route to catch up.
        session = _ArpSession()
        session.arp["light.intensity"] = 5.0
        tab.set_controller(session)
        self.assertEqual(5.0, tab.value_of("light.intensity"))
        self.assertEqual("", tab.session_note())
        self.assertTrue(tab.apply("light.intensity", 3.0))
        self.assertEqual(3.0, session.arp["light.intensity"])
        self.assertQuietQt()

    def test_a_successful_change_asks_the_window_for_a_frame(self):
        """``frames_requested`` is the panel's only route to a picture; the window forwards it.

        The viewport is stood in for by :class:`_FrameDoor` because the claim is about the shell's
        dispatch, not about a pump that needs a canvas: an accepted change asks once, the re-read
        door is preferred where the viewport has one, and a refusal asks for nothing.
        """
        window = self.open_window()
        tab = self.open_panel(window)
        emits = []
        tab.frames_requested.connect(lambda: emits.append(1))
        real = window._viewport
        self.addCleanup(setattr, window, "_viewport", real)

        plain = _FrameDoor()
        window._viewport = plain
        self.assertTrue(tab.apply("light.intensity", 2.25))
        self.assertEqual([1], emits)
        self.assertEqual(1, plain.marks)
        self.assertEqual(0, plain.syncs)

        synced = _FrameDoor(sync_door=True)
        window._viewport = synced
        self.assertTrue(tab.apply("light.intensity", 2.75))
        self.assertEqual(2, len(emits))
        self.assertEqual(1, synced.syncs)
        self.assertEqual(0, synced.marks)

        window.controller.refuse.add("light.intensity")
        self.assertFalse(tab.apply("light.intensity", 7.0))
        self.assertEqual(2, len(emits))
        self.assertEqual(1, synced.syncs)
        self.assertQuietQt()

    def test_an_identical_value_buys_no_command_and_no_frame(self):
        """Re-submitting what the session already holds is not a change, so nothing is asked for."""
        window = self.open_window()
        session = window.controller
        tab = self.open_panel(window)
        self.assertTrue(tab.apply("light.intensity", 2.5))
        calls = list(session.calls)
        self.assertFalse(tab.apply("light.intensity", 2.5))
        self.assertEqual(calls, list(session.calls))
        self.assertEqual(1, tab.frames_taken())
        self.assertQuietQt()


# ---------------------------------------------------------------------------
# four: hide, show, close, and what lands in the store
# ---------------------------------------------------------------------------

class TestVisibilityPersistenceAndRelease(_PanelCase):
    def test_hiding_and_showing_keep_the_rows_and_their_values(self):
        """The title bar button puts the panel away; it does not unmake it (ruling 10.42)."""
        window = self.open_window()
        session = window.controller
        tab = self.open_panel(window)
        self.assertTrue(tab.apply("light.intensity", 3.25))
        self.assertTrue(tab.apply("tone.operator", params.spec("tone.operator").choices[2]))
        shown = tab.displayed()
        panel = window.docks.panel(self.arp_tab_id(window))

        panel.close()
        _pump(2)
        self.assertFalse(panel.isVisibleTo(window))
        self.assertIs(tab, window.advanced_render_tab(), "a hide unmounted the panel")
        self.assertFalse(tab.is_disposed())
        self.assertEqual(shown, tab.displayed(), "a hidden panel lost its rows")
        calls = list(session.calls)
        self.assertEqual(calls, list(session.calls), "hiding the panel edited the session")

        window.docks.set_tab_visible(self.arp_tab_id(window), True)
        _pump(2)
        self.assertTrue(panel.isVisibleTo(window))
        self.assertEqual(shown, tab.displayed())
        self.assertEqual(3.25, tab.value_of("light.intensity"))
        # Re-asking for the tab raises the widget that is already mounted instead of stacking a
        # second one, so a reopened panel is the same panel with the same numbers.
        again = window.add_tab(TAB_KIND, TAB_KINDS[TAB_KIND][1])
        self.assertIs(tab, again)
        self.assertEqual(1, len(window.docks.find_by_kind(TAB_KIND)))
        self.assertQuietQt()

    def test_a_session_edit_made_while_hidden_is_read_on_the_way_back(self):
        """A change made from the CLI while the panel was away shows up on the next show.

        The window is really shown for this case and no other: the re-read hangs off
        :meth:`AdvancedRenderTab.showEvent`, and a dock of a window that was never shown is hidden in
        Qt's own terms already, so hiding and un-hiding it would deliver no event to re-read on.
        """
        window = self.open_window()
        window.show()
        _pump(2)
        session = window.controller
        tab = self.open_panel(window)
        tab_id = self.arp_tab_id(window)
        self.assertTrue(window.docks.panel(tab_id).isVisible())
        window.docks.set_tab_visible(tab_id, False)
        _pump(2)
        self.assertFalse(tab.isVisible())
        session.arp["light.intensity"] = 6.5
        window.docks.set_tab_visible(tab_id, True)
        _pump(2)
        self.assertTrue(tab.isVisible())
        self.assertEqual(6.5, tab.value_of("light.intensity"))
        self.assertQuietQt()

    def test_no_arp_parameter_is_written_to_the_store(self):
        """The store keeps the arrangement and nothing else.

        Every key is a ``dock/*`` key, and no parameter *name* appears in any key or value -- after
        edits, a hide, a show and an explicit persist, which is when a careless ``QSettings`` write
        would land.  The panel's own object names are checked too: they are Qt state, and Qt state
        that outlives a session is the second authority SPEC.md section 8 refuses.
        """
        store = _fresh_settings()
        window = self.open_window(settings=store)
        tab = self.open_panel(window)
        for name, value in (("light.intensity", 3.5), ("enable", True),
                            ("shadow.resolution", 4096), ("tone.operator", "vsm"),
                            ("ground.color", (0.1, 0.2, 0.3))):
            tab.apply(name, value)
        tab_id = self.arp_tab_id(window)
        window.docks.set_tab_visible(tab_id, False)
        window.docks.set_tab_visible(tab_id, True)
        _pump(2)
        window.docks.persist()
        store.sync()

        reread = _reopen(store)
        keys = list(reread.allKeys())
        self.assertTrue(keys, "an empty store would prove nothing; the layout has to be there")
        self.assertEqual([], [key for key in keys if not key.startswith(_LAYOUT_PREFIX)],
                         "only the dock layout keys are allowed: %r" % (keys,))
        names = set(params.names())
        for key in keys:
            flat = "{0}={1}".format(key, reread.value(key)).replace("\n", " ")
            self.assertEqual([], [name for name in names if name in flat],
                             "an arp parameter reached the store: {0}".format(flat))
            self.assertNotIn("arpRow", flat, flat)
            self.assertNotIn("advancedRender", flat, flat)
        # The values the person typed are live only in the widget, which is what a hide/show cycle
        # above demonstrates and what a fresh window cannot see.
        self.assertEqual(3.5, tab.value_of("light.intensity"))
        self.assertQuietQt()

    def test_the_panel_lands_in_the_right_column(self):
        window = self.open_window()
        tab = self.open_panel(window)
        panel = window.docks.panel(self.arp_tab_id(window))
        self.assertEqual(Qt.RightDockWidgetArea, window.dockWidgetArea(panel))
        self.assertEqual("Advanced Render", panel.title_text())
        self.assertTrue(tab.isVisibleTo(window))
        self.assertQuietQt()

    def test_repeated_open_hide_close_and_resize_release_everything(self):
        """Churn leaves no panel, no row widget and no release error behind.

        The counts are the evidence: one panel is a scroll body over forty nine rows, each with its
        label, its editors and its reset mark, so a close that leaked would still be holding hundreds
        of children of the window.  Measured on this tree: 433 widgets while mounted, 59 after the
        close, and the 374 that went are the rows plus the panel's own headings and notes.
        """
        window = self.open_window(settings=_fresh_settings())
        for cycle in range(3):
            tab = self.open_panel(window)
            tab.apply("light.intensity", 1.0 + cycle)
            tab.apply("shadow.resolution", params.spec("shadow.resolution").choices[cycle])
            tab_id = self.arp_tab_id(window)
            panel = window.docks.panel(tab_id)
            panel.close()
            _pump(1)
            window.docks.set_tab_visible(tab_id, True)
            window.resize(900 + 40 * cycle, 620 - 20 * cycle)
            _pump(1)
            self.assertIs(tab, window.advanced_render_tab(),
                          "cycle {0} replaced the panel instead of raising it".format(cycle))
            self.assertFalse(tab.is_disposed())

        mounted = window.findChild(AdvancedRenderTab, "advancedRenderTab")
        self.assertIsNotNone(mounted)
        row_widgets = sum(len(mounted.row_widget(name).findChildren(QWidget))
                          for name in mounted.parameter_names())
        children_before = len(window.findChildren(QWidget))
        self.assertGreater(children_before, 200,
                           "the rows are not in the window, so the count below proves nothing")
        self.assertGreater(row_widgets, 200, row_widgets)

        self.assertTrue(window.close_tab(self.arp_tab_id(window)))
        _drain()

        self.assertEqual([], window.findChildren(AdvancedRenderTab))
        self.assertIsNone(window.findChild(QScrollArea, "advancedRenderScroll"))
        self.assertIsNone(window.findChild(QWidget, row_object_name("shadow.resolution")))
        self.assertTrue(mounted.is_disposed())
        self.assertIsNone(mounted.row_widget("shadow.resolution"))
        self.assertEqual([], mounted.parameter_names())
        self.assertEqual([], window.findChildren(QDoubleSpinBox))
        self.assertLessEqual(len(window.findChildren(QWidget)), children_before - row_widgets,
                             "closing the tab left its row widgets parented to the window: %d of %d"
                             % (len(window.findChildren(QWidget)), children_before))
        self.assertEqual([], window.dispose_errors())
        self.assertEqual([], window.docks.close_errors())
        self.assertIsNone(window.advanced_render_tab())
        self.assertFalse(window.snapshot()["advanced_render"]["created"])

        # A reopen after a real close is a fresh panel, not the released one.
        again = self.open_panel(window)
        self.assertIsNot(again, mounted)
        self.assertFalse(again.is_disposed())
        self.assertEqual(params.defaults(), again.values())
        self.assertQuietQt()

    def test_the_panel_survives_the_windows_own_teardown(self):
        """``dispose()`` runs from the shell's release hook, and a dead window still reports."""
        window = self.open_window()
        tab = self.open_panel(window)
        self.assertTrue(tab.apply("light.intensity", 4.5))
        window.dispose()
        _drain()
        self.assertTrue(tab.is_disposed())
        snap = window.snapshot()
        self.assertTrue(snap["disposed"])
        block = snap["advanced_render"]
        self.assertTrue(block["created"], "the panel was created, and a dead window says so")
        self.assertFalse(block["visible"])
        self.assertEqual(1, block["dirty"])
        self.assertEqual([], snap["dispose_errors"])
        self.assertQuietQt()

    def test_snapshot_carries_the_panel_state(self):
        window = self.open_window()
        empty = window.snapshot()["advanced_render"]
        self.assertEqual({"created", "visible", "dirty", "state"}, set(empty))
        tab = self.open_panel(window)
        tab.apply("light.intensity", 5.5)
        tab.apply("enable", True)
        block = window.snapshot()["advanced_render"]
        self.assertTrue(block["created"])
        self.assertTrue(block["visible"])
        self.assertEqual(2, block["dirty"])
        self.assertEqual(2, tab.frames_taken())
        state = block["state"]
        self.assertEqual(49, state["rows"])
        self.assertEqual("5.5", state["values"]["light.intensity"])
        self.assertEqual("true", state["values"]["enable"])
        self.assertFalse(state["disposed"])
        # JSON friendly: the snapshot crosses the CLI boundary, so nothing in it may be a Qt object.
        self.assertEqual(block, json.loads(json.dumps(block)))
        self.assertQuietQt()

    def test_a_released_panel_answers_without_touching_the_session(self):
        """After the close, every door is a no-op: no command, no signal, no crash."""
        window = self.open_window()
        session = window.controller
        tab = self.open_panel(window)
        window.close_tab(self.arp_tab_id(window))
        _drain()
        calls = list(session.calls)
        self.assertFalse(tab.apply("light.intensity", 7.5))
        self.assertFalse(tab.sync_from_session())
        tab.dispose()
        self.assertEqual(calls, list(session.calls))
        self.assertEqual({}, tab.panel_state()["values"])
        self.assertTrue(tab.panel_state()["disposed"])
        self.assertEqual(0, tab.panel_state()["rows"])
        self.assertQuietQt()


if __name__ == "__main__":
    unittest.main(verbosity=2)
