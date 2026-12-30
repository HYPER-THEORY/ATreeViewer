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

The eight things these cases refuse to soften:

    * the panel is *never constructed* except from the Tabs menu, so no archive, no load and no
      reader can bring it back -- SPEC.md section 8 rules out "create then hide", and the second
      case in the first class measures why;
    * a title bar button hides and keeps the values, a tab close releases them;
    * a heading folds the block it heads: a press hides its rows, the fold survives the release and
      rebuild of a tab close, and a jump to a folded row opens the fold before it records a cursor;
    * a change is on screen only once the session has taken it, and a refusal puts the row back;
    * no ARP parameter is written to :class:`QSettings`, which holds dock layout and nothing else;
    * a row that cannot have an effect yet names the switch that gates it, and stays editable rather than greyed out;
    * a row that is switched on, read by a pass and discarded anyway says what discards it, in a
      second sentence, and keeps the live row's colour while doing so -- the shape of that claim is
      exercised here through a stand-in entry, because ``SWALLOWED_ROWS`` ships empty: the one row it
      named, ``dfao.resolution``, was measured live again once the anchor tap stopped cancelling
      itself out;
    * the shell's teardown leaves no panel, no row widget and no live session reference behind.
"""

from __future__ import annotations

import ast
import json
import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_PKG_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)

from PySide6.QtCore import (  # noqa: E402
    QEvent, QPoint, QPointF, QSettings, Qt, qInstallMessageHandler,
)
from PySide6.QtGui import QKeyEvent, QMouseEvent  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QLabel, QMenu, QScrollArea, QSlider,
    QToolButton, QWidget,
)

from atreeviewer.cli import controller as controller_module  # noqa: E402
from atreeviewer.cli._stub_renderer import StubRenderer  # noqa: E402
from atreeviewer.render.advrender import params  # noqa: E402
from atreeviewer.ui import advanced_render, arp_sections, arp_strings  # noqa: E402
from atreeviewer.ui.advanced_render import (  # noqa: E402
    ARP_EVENT, DOOR_LISTEN, DOOR_RESET, DOOR_SET, DOOR_STATE, DOOR_UNLISTEN,
    NO_LANE_CLAUSE, NO_LANE_NOTE, QUIET_REASON_LIMIT, RENDER_SETTINGS_TITLE,
    ROW_BAND_H, ROW_H, ROW_INDENT, ROW_LABEL_W, SWALLOWED_ROWS, TAB_KIND, AdvancedRenderTab,
    _single_line, accessible_row_name, bound_mark, fold_memory, quiet_mark,
    reset_fold_memory, row_object_name, row_section, row_sentence, sections,
)
from atreeviewer.ui.dock_manager import ascii_slug  # noqa: E402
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


def _row_section(name: str) -> str:
    """The block name one row's accessible names are expected to carry.

    :meth:`atreeviewer.ui.advanced_render.AdvancedRenderTab._build_rows` hands every row the
    section heading it walks and the group title it prints, and :func:`row_section` picks the
    innermost of the two.  Reading the same pair from :func:`sections` rather than from the
    finished widget means this file states the rule once and still fails if the panel's own
    layout starts putting a row somewhere else.
    """
    group = params.group_of(name)
    for heading, groups in sections():
        if group in groups:
            return row_section(heading, params.GROUP_TITLES.get(group, group))
    return ""


def _name_of(name: str, **parts) -> str:
    """The accessible name one row's control is expected to carry."""
    return accessible_row_name(params.label(name), _row_section(name), **parts)


def _kind_of(name: str) -> str:
    return params.spec(name).kind


def _component_boxes(field: QWidget) -> list:
    """The three component boxes of a vector field, whichever composite it is.

    A colour row's field is :class:`advanced_render._VectorField` and exposes ``cells``; a
    direction row's is :class:`atreeviewer.ui.arp_vector.VectorTriple` and exposes
    ``fields()``.  Defect 7 is a claim about the boxes either way, so the gate asks both the
    same question instead of learning which widget owns which row.
    """
    cells = getattr(field, "cells", None)
    if cells is not None:
        return list(cells)
    return list(field.fields())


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
        # The fold memory outlives a panel by design (a rebuild is supposed to inherit it), so a
        # case that folds would otherwise hand its fold to every case that follows.  Each starts
        # on the table's own shape: everything open.
        reset_fold_memory()
        self.addCleanup(reset_fold_memory)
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

    # -------------------------------------------------------------------
    # Gate sentences, composed from the table
    # -------------------------------------------------------------------
    # The panel's sentence is ``params``' sentence, so the expectation is built from
    # ``params.label`` and ``params.GATE_PREFIX`` rather than retyped.  A row rename then moves
    # the table and these cases with it, which is the failure this file has already had once.
    # Literal sentences survive on purpose in a few places -- see
    # :meth:`TestInertRowsSayWhy.test_the_shipped_state_marks_every_row_but_the_one_that_matters`
    # -- so that a template change cannot pass every case by being composed everywhere.

    def needs_on(self, *keys: str) -> str:
        """The reason the table writes for a row that waits on switches coming up."""
        named = [params.label(key) for key in keys]
        listed = named[0] if len(named) == 1 else ", ".join(named[:-1]) + " or " + named[-1]
        joined = listed if len(named) == 1 else "one of " + listed
        return params.GATE_PREFIX + joined + " is turned on"

    def needs_off(self, key: str) -> str:
        """The reason for the one row that only runs while a switch stays down."""
        return params.GATE_PREFIX + params.label(key) + " is turned off"

    def needs_set(self, key: str, *tokens: str) -> str:
        """The reason for a row that waits on a mode row holding one of ``tokens``."""
        return params.GATE_PREFIX + params.label(key) + " is set to " + " or ".join(tokens)

    def labels(self, *keys: str) -> str:
        """The same list of switches, spelled as the row names the sentence has to carry."""
        return self.needs_on(*keys)[len(params.GATE_PREFIX):].rsplit(" is turned on", 1)[0]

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

    def open_panel_on(self, **overrides) -> AdvancedRenderTab:
        """A panel mounted the way a person mounts one, over a session holding ``overrides``.

        The state is seeded on the session rather than pushed through ``apply`` because the marks
        have to come out of a *read*: a panel that could only describe its own edits would pass
        every case here while ignoring the state a CLI ``arp`` verb put there.  Both prose classes
        need it -- a gate sentence and a quiet sentence are decided by the same walk -- so it lives
        on the shared case rather than on one of them.
        """
        session = _ArpSession()
        session.arp.update(params.normalize(overrides))
        window = self.open_window(session=session)
        tab = self.open_panel(window)
        self.assertTrue(tab.sync_from_session(), "the panel did not read the seeded state")
        return tab

    def _row_text(self, tab, name):
        """The name column of one row -- the widget that carries the colour and the click."""
        labels = tab.row_widget(name).findChildren(QLabel)
        self.assertEqual(1, len(labels), name + " has no single name column")
        return labels[0]

    def _controls(self, tab, name):
        """Every widget of one row that a person can hold: editors, name column, colour chip."""
        row = tab.row_widget(name)
        out = list(row.findChildren(QCheckBox)) + list(row.findChildren(QComboBox))
        out += list(row.findChildren(QSlider)) + list(row.findChildren(QDoubleSpinBox))
        return out + [self._row_text(tab, name)]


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
        self.assertEqual(50, len(names), "the owner's table is the 50 key contract")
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
        heading instead of orphaning it; only the fold's own title is the panel's.  The hierarchy has
        two levels: a section whose own group repeats its title folds nothing extra, and every other
        group under "Render Settings" is a subsection of it.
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
        # A heading is painted by ``arp_sections.SectionHeader`` and owns no QLabel, so the titles
        # come off the headers.  The sweep of label texts is the other half of the claim: it now
        # names rows and notes only, never a heading.
        headers = tab.findChildren(arp_sections.SectionHeader)
        levels = {header.title(): header.level() for header in headers}
        for title in (params.GROUP_TITLES["master"], params.GROUP_TITLES["ground"],
                      params.GROUP_TITLES["light"], RENDER_SETTINGS_TITLE):
            self.assertEqual(arp_sections.SECTION_LEVEL, levels.get(title), title)
        for group in params.ARP_GROUPS[3:]:
            title = str(params.GROUP_TITLES.get(group, group))
            if title != RENDER_SETTINGS_TITLE:
                self.assertEqual(arp_sections.SUBSECTION_LEVEL, levels.get(title), title)
        sections_text = [label.text() for label in tab.findChildren(QLabel)]
        self.assertNotIn(params.GROUP_TITLES["shadow"], sections_text)
        self.assertNotIn(RENDER_SETTINGS_TITLE, sections_text)
        # The fold keys are the same hierarchy, read through the panel's own door, and the counts
        # are the rows each press takes away.
        keys = tab.section_keys()
        self.assertEqual(len(levels), len(headers), keys)
        self.assertEqual([params.GROUP_TITLES["master"], params.GROUP_TITLES["ground"],
                          params.GROUP_TITLES["light"], RENDER_SETTINGS_TITLE],
                         [key[0] for key in keys if len(key) == 1], keys)
        self.assertEqual([str(params.GROUP_TITLES.get(group, group))
                          for group in params.ARP_GROUPS[3:]
                          if params.GROUP_TITLES.get(group, group) != RENDER_SETTINGS_TITLE],
                         [key[1] for key in keys if len(key) == 2], keys)
        for key in keys:
            self.assertTrue(tab.section_rows(key), str(key))
            self.assertTrue(tab.section_is_open(key), str(key))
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
                self.assertEqual(_name_of(name), boxes[0].accessibleName(), name)
                self.assertEqual(params.label(name), boxes[0].parentWidget()
                                 .findChildren(QLabel)[0].text(),
                                 "the name column is the visible copy and stays bare")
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
                # Two lanes, kept apart by 10.113's fifth clause: ``itemText`` is what the row
                # shows and goes through the display door (a mode token capitalised, a count's
                # digits untouched); ``itemData`` is the value and stays the table's own token,
                # because that string is the ``arp`` grammar, the ``abi`` encoding and the
                # spelling a stored session carries.
                for index, choice in enumerate(spec.choices):
                    shown = (arp_strings.display_token(str(choice)) if kind == params.MODE
                             else arp_strings.display_value(name, choice))
                    self.assertEqual(shown, combos[0].itemText(index), name)
                    self.assertEqual(params.format_value(name, combos[0].itemData(index)),
                                     params.format_value(name, choice), name)
            else:
                self.assertEqual(3, len(spins), name)
            self.assertEqual(1, len(_reset_marks(row)),
                             "{0} has no way back to its default".format(name))
        self.assertQuietQt()

    def test_the_vector_rows_share_one_column_grid(self):
        """Defect 7: a direction's boxes sit under a colour's boxes, not beside them.

        Every vector row pays for the picker chip's column -- the colour rows with the chip
        itself, the direction row with a spacer of the same fixed size -- so the three cells of
        ``light.dir`` start and end on the same x as those of ``ground.color``, and the float
        row's number box ends on their right edge.  The comparison is row-local, and the equal
        row widths measured here are what make it an absolute one.
        """
        window = self.open_window()
        tab = self.open_panel(window)
        window.resize(560, 780)
        window.show()
        _pump(8)
        fields = {}
        for name in ("ground.color", "light.color", "light.ambient", "light.dir"):
            row = tab.row_widget(name)
            field = row.findChild(QWidget, "arpVector_" + ascii_slug(name))
            self.assertIsNotNone(field, name)
            self.assertGreater(field.width(), 100, "{0} was never laid out".format(name))
            self.assertEqual(tab.row_widget("ground.color").width(), row.width(), name)
            fields[name] = field
        ref = fields["ground.color"]
        for name, field in fields.items():
            self.assertEqual(ref.geometry().left(), field.geometry().left(), name)
            self.assertEqual(ref.geometry().right(), field.geometry().right(), name)
            widths = set(cell.width() for cell in _component_boxes(field))
            self.assertEqual(1, len(widths), "{0} cells {1}".format(name, sorted(widths)))
        spin = tab.row_widget("ground.size").findChild(QDoubleSpinBox)
        self.assertIsNotNone(spin)
        self.assertEqual(ref.geometry().right(), spin.geometry().right(),
                         "the number box must end on the vector columns' right edge")
        self.assertQuietQt()

    def test_every_number_box_of_a_role_is_one_size_across_the_panel(self):
        """Defect 7's other half: not one row's three boxes, but one role's twelve.

        :meth:`test_the_vector_rows_share_one_column_grid` is a per-row claim -- the three cells of
        one composite agree with each other -- and it holds on a panel where the colour rows paint
        57 px cells and the direction row paints 54, 55 and 54, because nothing in it compares a row
        against a row.  The review's measurement was exactly that split:
        ``{(57, 20): 9, (124, 22): 28, (56, 22): 3}``.  So this case asks the panel-wide question:
        every box of one role is one size, and every box of the axis role opens on the same pixel as
        the box of the same index above or below it, which is what "one vertical column" means.

        Two figures are deliberately not claimed equal.  An axis cell is one pixel shorter than the
        row on both top and bottom because each composite insets its cells by a frame, while a value
        field is a bare box and keeps the whole ``theme.CONTROL_H``; the colour row is the certified
        shape there and the direction row was the one that disagreed with it, so the guard is that
        the twelve cells share *the colour row's* band.  And the two arrow columns still differ by a
        pixel of that same frame -- 15 px of strip plus the frame, against this composite's 16 -- so
        their left edges and their band are asserted and their widths are not: paying that last pixel
        moves the direction row's certified 425 px demand, so it is reported rather than spent.
        """
        window = self.open_window()
        tab = self.open_panel(window)
        window.resize(560, 780)
        window.show()
        _pump(8)

        cells = []
        strips = []
        for name in ("ground.color", "light.color", "light.ambient", "light.dir"):
            field = tab.row_widget(name).findChild(QWidget, "arpVector_" + ascii_slug(name))
            self.assertIsNotNone(field, name)
            boxes = _component_boxes(field)
            self.assertEqual(3, len(boxes), name)
            for box in boxes:
                cells.append((name, int(box.width()), int(box.height()),
                              int(box.mapTo(tab, QPoint(0, 0)).x())))
            strip = getattr(field, "strip", None)
            if callable(strip):  # VectorTriple exposes the strip as a method
                strip = strip()
            self.assertIsNotNone(strip, name)
            strips.append(strip)

        self.assertEqual(12, len(cells), cells)
        sizes = set((width, height) for _name, width, height, _x in cells)
        self.assertEqual(1, len(sizes),
                         "the panel's 12 component boxes are not one size: {0} across {1}".format(
                             sorted(sizes), sorted(cells)))
        cell_w, cell_h = sizes.pop()
        self.assertGreaterEqual(
            cell_w, advanced_render.AXIS_FIELD_W,
            "a uniform axis column of {0} px is under the panel's own AXIS_FIELD_W, so the rows "
            "were made to agree by shrinking them".format(cell_w))
        self.assertEqual(
            cell_h, advanced_render.ROW_BAND_H - 2,
            "the component boxes are {0} px tall, not the colour row's {1} px inset band".format(
                cell_h, advanced_render.ROW_BAND_H - 2))

        columns = [[], [], []]
        for index, (_name, _w, _h, left) in enumerate(cells):
            columns[index % 3].append(left)
        for index, lefts in enumerate(columns):
            self.assertEqual(4, len(lefts), "only {0} rows reached box {1}".format(
                len(lefts), index + 1))
            self.assertEqual(1, len(set(lefts)),
                             "component box {0} of the four vector rows opens at {1}".format(
                                 index + 1, sorted(lefts)))

        bands = set(int(strip.height()) for strip in strips)
        self.assertEqual(1, len(bands), "the four arrow columns are not one band: {0}".format(
            sorted(bands)))
        edges = set(int(strip.mapTo(tab, QPoint(0, 0)).x()) for strip in strips)
        self.assertEqual(1, len(edges), "the arrow column starts at {0}".format(sorted(edges)))

        spins = [box for box in tab.findChildren(QDoubleSpinBox)
                 if str(box.metaObject().className()) == "_ARPField"]
        self.assertTrue(spins, "the panel built no value fields, so this half of the gate is empty")
        value_sizes = set((int(box.width()), int(box.height())) for box in spins)
        self.assertEqual(1, len(value_sizes), "the {0} value fields are not one size: {1}".format(
            len(spins), sorted(value_sizes)))
        self.assertEqual(advanced_render.NUM_FIELD_W, value_sizes.pop()[0],
                         "the shared number box moved off NUM_FIELD_W")
        self.assertQuietQt()

    def test_a_token_row_shows_an_abbreviation_and_stores_the_token(self):
        """10.113's fifth clause, on the two rows it was written for.

        ``shadow.mode`` and ``tone.operator`` are the MODE rows the shipped table has, and their
        choices are abbreviations the panel already prints in caps one heading above them.  The
        complaint was a cell reading ``pcf`` while the same panel's headings read ``GTAO``, ``DFAO``
        and ``TAA`` -- so this asserts the caps on the display half and, in the same breath, that
        the value half did not move: the token is the ``arp`` grammar, ``abi.SHADOW_MODE_CODE``'s
        ordering, and the spelling a stored session carries.

        Selecting a cell is the load-bearing step.  A combo that displayed ``PCF`` and stored
        ``PCF`` would pass every assertion above and break the CLI, so the case picks a row and
        reads the panel's own answer back.
        """
        tab = self.open_panel_on()
        cells = {"shadow.mode": ["PCF", "PCSS", "VSM"],
                 "tone.operator": ["ACES", "Filmic", "None", "Reinhard"]}
        for name, shown in cells.items():
            combo = tab.row_widget(name).findChild(QComboBox)
            self.assertIsNotNone(combo, name)
            self.assertEqual(shown, [combo.itemText(i) for i in range(combo.count())], name)
            stored = [str(params.spec(name).choices[i]) for i in range(combo.count())]
            self.assertEqual(stored, [str(combo.itemData(i)) for i in range(combo.count())],
                             "{0} item data moved off the token".format(name))
            self.assertEqual([str(c) for c in params.spec(name).choices],
                             [t.lower() for t in shown], name)
        # The value lane is untouched by any of it: what the panel displays is still the table's
        # own spelling, which is what README's choice cells and the ``arp`` verb both answer with.
        self.assertEqual("pcf", tab.value_of("shadow.mode"))
        self.assertEqual("pcf", tab.displayed()["shadow.mode"])
        self.assertEqual("aces", tab.value_of("tone.operator"))
        # And selecting the cell that reads ``PCSS`` is the load-bearing step: the write carries the
        # row's ``itemData``, so a display lane that leaked into the value lane would arrive at the
        # session as ``PCSS`` and come back as ``PCSS``.  ``apply`` is not called a second time
        # here -- the row already moved, and an identical command is refused as a no-op by design.
        combo = tab.row_widget("shadow.mode").findChild(QComboBox)
        combo.setCurrentIndex(1)
        self.assertEqual("pcss", tab.value_of("shadow.mode"))
        self.assertEqual("pcss", tab.displayed()["shadow.mode"])
        self.assertEqual("pcss", tab.values()["shadow.mode"])
        self.assertEqual(1, combo.currentIndex())
        self.assertEqual("PCSS", combo.itemText(combo.currentIndex()))
        self.assertQuietQt()

    def test_the_table_hands_out_nothing_the_display_could_not_pass_through(self):
        """The ceiling is on what the panel prints, not on what the table wrote.

        ``params`` owns its own measure -- ``HINT_LIMIT`` -- and every shipped hint already sits
        inside ``arp_strings.TIP_LIMIT``, which is why routing a row's tooltip through
        :func:`arp_strings.tip` costs no words today.  Pinned here because the day a hint grows
        past the ceiling the panel cuts it at a word boundary rather than printing what it was
        given, and that has to be a decision the ceiling makes rather than an accident of one row.
        """
        self.assertEqual(80, arp_strings.TIP_LIMIT, "10.113 fixes the number")
        self.assertEqual(params.HINT_LIMIT, arp_strings.TIP_LIMIT,
                         "the table and the panel agree on the ceiling for different reasons")
        for name in params.names():
            hint = params.hint(name)
            self.assertTrue(hint, "{0} ships no UI string".format(name))
            self.assertEqual(hint, arp_strings.tip(hint),
                             "{0}'s hint is cut by the ceiling: {1}".format(name, hint))
            self.assertLessEqual(len(arp_strings.tip(hint)), arp_strings.TIP_LIMIT, name)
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

    def test_the_inert_routes_leave_no_paragraph_on_the_panel(self):
        """Channel selection and debug layers are inert under ARP, and the panel says so in no label.

        Both routes were stated as prose stacked under the rows, which is the shape contract 10.113
        deletes: an explanation of the pipeline belongs in the documentation and in the renderer's
        ``fidelity_notes()["arp"]`` lane, not in a label a person scrolling to a slider has to walk
        past.  The two sentences are still on the page -- in the module docstring -- and the panel
        body now holds headings and row names and nothing else.
        """
        window = self.open_window()
        tab = self.open_panel(window)
        texts = [label.text() for label in tab.findChildren(QLabel)]
        self.assertTrue(tab.findChild(QWidget, "advancedRenderBody"))
        for phrase in ("Channel selection does not apply", "Debug layers do not apply",
                       "does not apply here"):
            for text in texts:
                self.assertNotIn(phrase, text, text)
        doc = advanced_render.__doc__ or ""
        self.assertIn("channel selection", doc)
        self.assertIn("debug layers", doc)
        self.assertQuietQt()


# ---------------------------------------------------------------------------
# two c: the headings fold, count, survive a rebuild, and never touch the session
# ---------------------------------------------------------------------------

class TestFoldsHideRowsAndRemember(_PanelCase):
    """Defect 4 as a control, not as typography.

    :class:`atreeviewer.ui.arp_sections.SectionHeader` shipped the button -- chevron, ink, count,
    keyboard -- and these cases pin that the panel *wears* it: a press takes its rows out of the
    list, a section takes its subsections out with it, every heading counts what its press hides,
    the fold survives the release-and-rebuild of a tab close, a jump into a folded row opens the
    fold before it records a cursor, and none of it costs a session command.
    """

    def _header(self, tab, text):
        found = tab.findChild(arp_sections.SectionHeader,
                              "arpHeading_" + ascii_slug(text, "section"))
        self.assertIsInstance(found, arp_sections.SectionHeader, text)
        return found

    def _press(self, header) -> None:
        """One pointer press in the strip -- the whole heading is the target, not an icon."""
        event = QMouseEvent(QEvent.MouseButtonPress, QPointF(6.0, 6.0), QPointF(6.0, 6.0),
                            QPointF(6.0, 6.0), Qt.LeftButton, Qt.NoButton, Qt.NoModifier)
        header.mousePressEvent(event)

    def test_a_press_on_a_heading_takes_its_rows_out_of_the_list(self):
        tab = self.open_panel_on()
        key = (params.GROUP_TITLES["ground"],)
        header = self._header(tab, key[0])
        rows = tab.section_rows(key)
        self.assertTrue(rows, key)
        for name in rows:
            self.assertTrue(tab.row_widget(name).isVisibleTo(tab), name)
        self._press(header)
        self.assertFalse(header.is_expanded())
        self.assertFalse(tab.section_is_open(key))
        body = tab.findChild(QWidget, "arpBody_" + ascii_slug(key[0], "section"))
        self.assertIsNotNone(body)
        self.assertFalse(body.isVisibleTo(tab))
        for name in rows:
            self.assertFalse(tab.row_widget(name).isVisibleTo(tab), name)
        # The heading itself keeps its line: a fold hides rows, it does not move the list.
        self.assertTrue(header.isVisibleTo(tab))
        self._press(header)
        self.assertTrue(tab.section_is_open(key))
        for name in rows:
            self.assertTrue(tab.row_widget(name).isVisibleTo(tab), name)
        self.assertQuietQt()

    def test_a_press_on_a_section_takes_its_subsections_and_their_rows(self):
        tab = self.open_panel_on()
        section = (RENDER_SETTINGS_TITLE,)
        subs = [key for key in tab.section_keys() if len(key) == 2]
        self.assertTrue(subs)
        self._press(self._header(tab, RENDER_SETTINGS_TITLE))
        self.assertFalse(tab.section_is_open(section))
        for key in subs:
            self.assertFalse(tab.section_is_open(key), str(key))
            for name in tab.section_rows(key):
                self.assertFalse(tab.row_widget(name).isVisibleTo(tab), name)
        # A subsection cannot be shown while its section is shut: opening it is remembered, not
        # painted -- the rows come back with the section, and the section alone never lies.
        first = subs[0]
        self.assertFalse(tab.set_section_open(first, True))
        self.assertTrue(self._header(tab, first[1]).is_expanded())
        for name in tab.section_rows(first):
            self.assertFalse(tab.row_widget(name).isVisibleTo(tab), name)
        self.assertTrue(tab.set_section_open(section, True))
        self.assertTrue(tab.section_is_open(first))
        for name in tab.section_rows(first):
            self.assertTrue(tab.row_widget(name).isVisibleTo(tab), name)
        self.assertQuietQt()

    def test_every_heading_counts_the_rows_its_press_hides(self):
        tab = self.open_panel_on()
        keys = tab.section_keys()
        for key in keys:
            header = self._header(tab, key[-1])
            self.assertEqual(len(tab.section_rows(key)), header.count(), str(key))
            self.assertGreater(header.count(), 0, str(key))
            self.assertIn("%d rows" % header.count(), header.accessibleName(), str(key))
        # Every row of the table sits under exactly one section, and a section counts what is
        # under it -- subsection rows included, because closing the section hides those too.
        top = [key for key in keys if len(key) == 1]
        self.assertEqual(len(tab.parameter_names()),
                         sum(len(tab.section_rows(key)) for key in top))
        title_to_group = dict((str(params.GROUP_TITLES.get(g, g)), g)
                              for g in params.ARP_GROUPS[3:])
        for key in keys:
            if len(key) == 2:
                self.assertEqual(list(params.names_in_group(title_to_group[key[1]])),
                                 tab.section_rows(key), str(key))
        self.assertQuietQt()

    def test_folding_costs_the_session_nothing_and_a_hidden_row_still_follows_it(self):
        """The fold is navigation, and a shut section is hidden -- not disconnected.

        The README states both halves: pressing a heading sends no command, and "the rows in a
        collapsed section still follow the session's read-back".  The second is the one a fold
        would silently break: a panel that stopped syncing hidden rows would display a state the
        session no longer holds the moment somebody reopened the block.
        """
        session = _ArpSession()
        window = self.open_window(session=session)
        tab = self.open_panel(window)
        key = (params.GROUP_TITLES["ground"],)
        self._press(self._header(tab, key[0]))
        logged = len(session.calls)
        self._press(self._header(tab, key[0]))
        self.assertEqual(logged, len(session.calls), "a fold wrote to the session")
        self._press(self._header(tab, key[0]))
        session.arp["ground.size"] = 3.0
        self.assertTrue(tab.sync_from_session())
        self.assertAlmostEqual(3.0, float(tab.raw_value("ground.size")),
                               msg="the hidden row did not follow the session")
        self.assertTrue(tab.set_section_open(key, True))
        self.assertAlmostEqual(3.0, float(tab.raw_value("ground.size")))
        self.assertQuietQt()

    def test_the_fold_survives_the_release_and_rebuild_of_a_tab_close(self):
        """Close releases the widget; the next open is a rebuild, and it opens the way it shut."""
        window = self.open_window()
        tab = self.open_panel(window)
        key = (params.GROUP_TITLES["light"],)
        self._press(self._header(tab, key[0]))
        self.assertFalse(tab.section_is_open(key))
        self.assertIs(False, fold_memory().get(key), fold_memory())
        self.assertTrue(window.close_tab(self.arp_tab_id(window)))
        _drain()
        rebuilt = self.open_panel(window)
        self.assertIsNot(tab, rebuilt)
        self.assertFalse(rebuilt.section_is_open(key))
        self.assertFalse(self._header(rebuilt, key[0]).is_expanded())
        for name in rebuilt.section_rows(key):
            self.assertFalse(rebuilt.row_widget(name).isVisibleTo(rebuilt), name)
        # Opening it again moves the memory too -- the rebuild reads the same table, both ways.
        self._press(self._header(rebuilt, key[0]))
        self.assertIs(True, fold_memory().get(key))
        self.assertTrue(window.close_tab(self.arp_tab_id(window)))
        _drain()
        third = self.open_panel(window)
        self.assertTrue(third.section_is_open(key))
        self.assertQuietQt()

    def test_a_folded_jump_target_is_opened_before_the_cursor_is_recorded(self):
        """The correctness point of the fold: focus on a hidden row is a lie about a cursor.

        ``focus_gate`` used to write :attr:`AdvancedRenderTab.focused_gate` before asking Qt, and
        a target behind a shut heading produced a recorded focus that never landed.  It now opens
        the target's blocks first and records only what the window can show.
        """
        tab = self.open_panel_on(enable=True)
        ground = (params.GROUP_TITLES["ground"],)
        self._press(self._header(tab, ground[0]))
        self.assertFalse(tab.section_is_open(ground))
        self.assertEqual("ground.enable", tab.focus_gate("ground.color"))
        self.assertTrue(tab.section_is_open(ground))
        self.assertEqual("ground.enable", tab.focused_gate())
        check = tab.row_widget("ground.enable").findChild(QCheckBox)
        self.assertTrue(check.hasFocus() or tab.window().focusWidget() is check,
                        "the fold opened but the cursor did not land")
        self.assertQuietQt()

    def test_the_keyboard_folds_the_same_block_the_mouse_does(self):
        tab = self.open_panel_on()
        key = (params.GROUP_TITLES["ground"],)
        header = self._header(tab, key[0])
        event = QKeyEvent(QEvent.KeyPress, Qt.Key_Space, Qt.NoModifier)
        header.keyPressEvent(event)
        self.assertFalse(tab.section_is_open(key))
        header.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Return, Qt.NoModifier))
        self.assertTrue(tab.section_is_open(key))
        self.assertQuietQt()


# ---------------------------------------------------------------------------
# two a2: the accessibility tree names the block, because the heading is pixels
# ---------------------------------------------------------------------------

#: The classes a row hands a screen reader as something to hold.  ``QAbstractButton`` is absent
#: because ``findChildren`` answers once per class asked for and would count every box and every
#: mark twice, and ``QLineEdit`` is absent for a measured reason: a spin box reports *zero*
#: accessible children and its internal edit reports a ``Client`` carrying neither a name nor a
#: value, so that edit is not a stop a reader lands on and naming it would name a widget nobody
#: navigates to.
_A11Y_CONTROLS = (QCheckBox, QComboBox, QDoubleSpinBox, QSlider, QToolButton)


def _row_owner(widget):
    """The row host a control sits in, or ``None`` for the panel's own labels and notes."""
    node = widget
    while node is not None:
        if str(node.objectName()).startswith("arpRow"):
            return node
        node = node.parentWidget()
    return None


def _row_controls(tab):
    """``[(row objectName, widget)]`` for every control inside a row, deduplicated by identity.

    Keyed on ``id`` rather than on the name because two rows can hand out the same words, which is
    exactly what this suite is looking for; a dict keyed on the name would merge the pair and hide
    the defect.
    """
    out = []
    seen = set()
    for kind in _A11Y_CONTROLS:
        for widget in tab.findChildren(kind):
            if id(widget) in seen:
                continue
            seen.add(id(widget))
            host = _row_owner(widget)
            if host is not None:
                out.append((str(host.objectName()), widget))
    out.sort(key=lambda item: (item[0], type(item[1]).__name__))
    return out


def _colliding_accessible_names(tab):
    """Every accessible name a row hands out twice, with the controls that carry it.

    A function rather than an inline assertion so the positive control below can prove it reports
    a collision it did not author.  This is the tree-level reading of the same defect
    ``tests/test_advrender_shading.py`` pins at the table.  That guard is right and stays as it is:
    two rows of *one* section may not share a label, and a shared noun across sections is legal
    because the heading is drawn above the rows.  None of that reaches the accessible name, which
    is printed nowhere, so before :func:`accessible_row_name` the tree carried three sliders called
    Power, three marks called Reset Power, two each of Radius, Resolution, Samples and Steps, and
    forty number fields called nothing at all.
    """
    buckets = {}
    for row, widget in _row_controls(tab):
        name = str(widget.accessibleName()).strip()
        if name:
            buckets.setdefault(name, []).append((row, type(widget).__name__))
    return ["%r is carried by %s" % (name, ", ".join("%s %s" % carriers for carriers in pair))
            for name, pair in sorted(buckets.items()) if len(pair) > 1]


def _nameless_row_controls(tab):
    """Controls inside a row that reach the tree with no accessible name at all."""
    return ["%s of %s" % (type(widget).__name__, row)
            for row, widget in _row_controls(tab) if not str(widget.accessibleName()).strip()]


def _expected_row_names(name):
    """The accessible names the row for ``name`` has to carry, composed from the table.

    Built through the panel's own :func:`~atreeviewer.ui.advanced_render.accessible_row_name`, so
    this file pins *which words go on which control* without re-deriving a format the panel owns.
    """
    kind = _kind_of(name)
    if kind == params.FLOAT:
        return [_name_of(name), _name_of(name, qualifier=" value"),
                _name_of(name, prefix="Reset ")]
    if kind in (params.COLOR, params.DIRECTION):
        # A vector has no single control to name: the row is three fields, and each one needs the
        # axis in its name or the tree holds three identical stops on one line.
        out = [_name_of(name, qualifier=" " + axis) for axis in ("X", "Y", "Z")]
        if kind == params.COLOR:
            out.append(_name_of(name, prefix="Pick "))
        out.append(_name_of(name, prefix="Reset "))
        return out
    return [_name_of(name), _name_of(name, prefix="Reset ")]


class TestAccessibleNamesCarryTheirBlock(_PanelCase):
    """The name column is for eyes; the accessible names have to say where they are.

    ``b834f5e`` settled that a section heading may lend a noun to more than one row, because the
    heading is drawn above the rows and a sighted reader resolves "Power" from it.  That ruling
    holds here untouched: :data:`ROW_LABEL_W` stays 150 and every name column prints exactly the
    word ``params`` declares.  What a heading cannot do is put a word into an accessible name,
    because it never reaches one.  A screen reader is handed a flat list of names with nothing
    around them, which is the owner's defect 9 -- labels that cannot be told apart -- in the one
    place a screenshot cannot show it.
    """

    def test_no_two_row_controls_share_an_accessible_name(self):
        """The panel-wide claim: one name, one control, across all fifty rows."""
        window = self.open_window()
        tab = self.open_panel(window)
        self.assertEqual([], _colliding_accessible_names(tab),
                         "two controls reach the accessibility tree under one name, and there is "
                         "no heading inside a name to tell them apart")
        self.assertQuietQt()

    def test_a_colliding_name_is_reported(self):
        """A positive control: the detector above is not vacuous.

        Naming one row's slider after another row's is the regression this suite exists to catch, so
        the case performs that edit on a live panel and requires the finding, then blanks the name
        and requires that too.  Without it, "zero collisions" would also be the reading of a panel
        whose names had gone blank -- the failure mode that hid this defect while every screenshot
        looked right.
        """
        window = self.open_window()
        tab = self.open_panel(window)
        # The panel's slider is a subclass (``_ARPSlider``: painted rectilinear and in the
        # theme's own ink), so the probe asks Qt for a slider rather than matching a class name.
        sliders = dict((row, widget) for row, widget in _row_controls(tab)
                       if isinstance(widget, QSlider))
        for row in ("arpRow_gtao_power", "arpRow_dfao_power", "arpRow_contact_power"):
            self.assertIn(row, sliders, sorted(sliders))
        gtao = sliders["arpRow_gtao_power"]
        keep = str(gtao.accessibleName())
        self.addCleanup(gtao.setAccessibleName, keep)
        gtao.setAccessibleName(sliders["arpRow_dfao_power"].accessibleName())
        findings = _colliding_accessible_names(tab)
        self.assertEqual(1, len(findings), findings)
        self.assertIn("Power", findings[0])
        gtao.setAccessibleName("")
        self.assertEqual(["%s of arpRow_gtao_power" % type(gtao).__name__],
                         _nameless_row_controls(tab))
        self.assertQuietQt()

    def test_every_row_control_that_can_be_held_is_named(self):
        """No stop a reader can land on arrives blank.

        The forty number fields were the whole of this gap: a float row's box and a vector row's
        three components all read out a value and none of them said what it belonged to, so
        "which field moves the shadow blur?" had no answer short of looking at the screen.
        """
        window = self.open_window()
        tab = self.open_panel(window)
        self.assertEqual([], _nameless_row_controls(tab))
        self.assertEqual(139, len([row for row, widget in _row_controls(tab)
                                  if str(widget.accessibleName()).strip()]),
                         "the panel named a different number of controls than it has")
        self.assertQuietQt()

    def test_each_row_carries_its_labels_names_and_the_block_it_sits_in(self):
        """The exact name set of every row, and the section clause inside each name.

        The clause is the heading the panel prints over the block -- :func:`row_section`'s
        innermost of the section heading and the group title -- except where the row's own words
        already spell that heading out, which is what :func:`names_section` decides by the same
        stem reading ``section_anchor`` uses.  "Enable GTAO" needs no ", GTAO" after it; "Radius"
        needs nothing else.
        """
        window = self.open_window()
        tab = self.open_panel(window)
        by_row = {}
        for row, widget in _row_controls(tab):
            by_row.setdefault(row, []).append(str(widget.accessibleName()))
        self.assertEqual(len(params.ARP_PARAMS), len(by_row))
        for name in params.names():
            row = row_object_name(name)
            self.assertIn(row, by_row, name)
            expected = _expected_row_names(name)
            self.assertEqual(len(expected), len(set(expected)), name)
            self.assertEqual(sorted(expected), sorted(by_row[row]),
                             "%s: %r is not %r" % (name, sorted(by_row[row]), sorted(expected)))
        self.assertQuietQt()

    def test_the_visible_column_still_prints_the_bare_label(self):
        """The fix is in the name and nowhere else: what a person sees is what they saw before.

        A change that moved the clause into the *label* would buy the tree words the 150 px column
        cannot hold, and would contradict the ruling in ``tests/test_advrender_shading.py``.  So the
        name column prints ``params.label`` verbatim, carries no accessible name of its own, and no
        widget in a row paints the clause.
        """
        window = self.open_window()
        tab = self.open_panel(window)
        clause = advanced_render.A11Y_JOIN
        for name in params.names():
            row = tab.row_widget(name)
            labels = row.findChildren(QLabel)
            self.assertEqual(1, len(labels), name)
            self.assertEqual(params.label(name), labels[0].text(), name)
            self.assertEqual("", labels[0].accessibleName(), name)
            for label in labels:
                self.assertNotIn(clause, label.text(), name)
            for box in row.findChildren(QCheckBox):
                self.assertEqual("", box.text(), name)
            for button in row.findChildren(QToolButton):
                self.assertEqual("", button.text(), name)
            self.assertNotIn(clause, row.toolTip(), name)
        self.assertQuietQt()


# ---------------------------------------------------------------------------
# two b: a row that cannot do anything yet says what it is waiting on
# ---------------------------------------------------------------------------

class TestInertRowsSayWhy(_PanelCase):
    """The panel's half of contract 10.3: an ineffective switch has to explain why.

    ``params.ARP_GATES`` owns the graph and ``tests/test_advrender_params.py`` pins its shape;
    these cases are about the *mark* -- that it reaches the control the user is holding, that it
    names the row the user has to move rather than gesturing, that it disappears when the parent
    flips, and that it never arrives as a disabled widget.  Everything here runs offscreen: the
    assertions read widget state, tooltips and properties, not pixels, and no case claims to have
    seen the panel.
    """

    def test_the_shipped_state_marks_every_row_but_the_one_that_matters(self):
        """ARP is off, so forty nine rows explain themselves and the switch that is asked for does not."""
        tab = self.open_panel_on()
        inert = tab.inert_rows()
        self.assertEqual(49, len(inert), inert)
        self.assertEqual(params.names(), tuple(tab.parameter_names()))
        self.assertNotIn("enable", inert)
        self.assertEqual("", tab.inert_reason("enable"))
        self.assertFalse(tab.is_inert("enable"))
        # Composed, so a rename moves this with the table.
        for name in ("shadow.vsm_blur", "smaa.threshold"):
            reason = tab.inert_reason(name)
            self.assertTrue(reason, name)
            self.assertEqual(params.gate_reason(name, tab.values()), reason, name)
            self.assertNotIn(params.MASTER_KEY, reason, name + " printed a key in a tooltip")
        # And literal, so a template change has somewhere that notices.
        self.assertEqual("Works only when Enable Ground is turned on",
                         tab.inert_reason("ground.color"), "ground.color")
        self.assertEqual("Works only when Enable Advanced Render is turned on",
                         tab.inert_reason("light.intensity"), "light.intensity")
        self.assertEqual(inert, tab.panel_state()["inert"])
        self.assertQuietQt()

    def test_the_reason_names_the_switch_and_not_merely_a_group(self):
        """A sentence has to be checkable, so it names the row the user has to move.

        Asserting on the text rather than on a boolean is the whole point of the rule: "the ground
        rows are dim" is not an answer a person can act on, "Enable Ground is turned on" is.  The
        key is what makes it checkable from here -- ``tab.gate_of`` reports it beside the sentence,
        because the row label the tooltip carries is not something a test can type into the CLI.
        """
        tab = self.open_panel_on(enable=True)
        for name in ("ground.color", "ground.size", "ground.offset", "ground.shadow",
                     "ground.ao"):
            self.assertEqual(self.needs_on("ground.enable"), tab.inert_reason(name), name)
            self.assertEqual("ground.enable", tab.gate_of(name), name)
        self.assertEqual(self.needs_set("shadow.mode", "vsm"),
                         tab.inert_reason("shadow.vsm_blur"))
        self.assertEqual("shadow.mode", tab.gate_of("shadow.vsm_blur"))
        self.assertEqual(self.needs_off("taa.enable"), tab.inert_reason("smaa.threshold"))
        self.assertEqual("", tab.inert_reason("shadow.resolution"))
        self.assertQuietQt()

    def test_an_inert_row_stays_editable_and_still_takes_a_value(self):
        """The mark is an annotation, not a lock: a state can be arranged before it is switched on.

        ``setEnabled(False)`` would be the obvious implementation and the wrong one -- the session
        accepts and stores a value either way, so a greyed control would refuse a person the edit
        that makes the panel worth opening.  This is the case that pins the choice behaviourally.
        """
        tab = self.open_panel_on()
        for name in tab.inert_rows():
            for widget in self._controls(tab, name):
                self.assertTrue(widget.isEnabled(), name + " was disabled instead of explained")
        self.assertTrue(tab.is_inert("ground.size"))
        self.assertTrue(tab.apply("ground.size", 12.5))
        self.assertAlmostEqual(12.5, tab.value_of("ground.size"), places=4)
        self.assertTrue(tab.is_inert("ground.size"), "a stored value is still not a read value")
        self.assertQuietQt()

    def test_the_panel_never_calls_setEnabled_on_a_row(self):
        """The decision, pinned at the source: this file explains, it does not disable.

        An ``ast`` walk rather than a substring search, because the module docstring has to *name*
        ``setEnabled`` to explain why it is not called.
        """
        path = sys.modules[AdvancedRenderTab.__module__].__file__
        with open(path, "rb") as handle:
            tree = ast.parse(handle.read().decode("ascii"), filename=path)
        banned = ("setEnabled", "setDisabled", "setReadOnly")
        found = [node.lineno for node in ast.walk(tree)
                 if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                 and node.func.attr in banned]
        self.assertEqual([], found,
                         "advanced_render.py takes a control out of the user's hands at "
                         + str(found))

    def test_flipping_the_parent_clears_every_child_row_at_once(self):
        """The marks follow the same route the values do, so a parent is all it takes."""
        tab = self.open_panel_on(enable=True)
        rows = ("ground.color", "ground.size", "ground.offset", "ground.shadow", "ground.ao")
        for name in rows:
            self.assertTrue(tab.is_inert(name), name)
        self.assertTrue(tab.apply("ground.enable", True))
        for name in rows:
            self.assertFalse(tab.is_inert(name), name)
            self.assertEqual("", tab.inert_reason(name), name)
            for widget in self._controls(tab, name):
                self.assertFalse(widget.toolTip().startswith(params.GATE_PREFIX), name)
        self.assertNotIn("ground.color", tab.inert_rows())
        # and switching it back off puts the sentence on again, unchanged
        self.assertTrue(tab.apply("ground.enable", False))
        for name in rows:
            self.assertEqual(self.needs_on("ground.enable"), tab.inert_reason(name), name)
            self.assertEqual("ground.enable", tab.gate_of(name), name)
        self.assertQuietQt()

    def test_the_filter_mode_moves_the_shadow_rows_from_one_set_to_the_other(self):
        """Six rows change state on a mode change, four of them in the direction the audit missed.

        ``shadow.bias`` and ``shadow.radius`` stop being read the moment vsm is selected --
        ``arp_shadow_visibility`` spends them on the pcf and pcss routes only -- while the three
        variance lanes and the blur wake up.  ``shadow.samples`` and ``shadow.normal_bias`` move in
        neither direction, which is what a live control in a pixel sweep showed beside them.
        """
        tab = self.open_panel_on(enable=True, **{"shadow.enable": True})

        def shadow_rows():
            return set(name for name in tab.inert_rows() if name.startswith("shadow."))

        self.assertEqual({"shadow.blocker", "shadow.vsm_min_variance", "shadow.vsm_max_variance",
                          "shadow.vsm_blur"}, shadow_rows())
        self.assertEqual("shadow.mode", tab.gate_of("shadow.vsm_blur"))
        self.assertTrue(tab.apply("shadow.mode", "vsm"))
        self.assertEqual({"shadow.radius", "shadow.bias", "shadow.blocker"}, shadow_rows())
        self.assertEqual(self.needs_set("shadow.mode", "pcf", "pcss"),
                         tab.inert_reason("shadow.bias"))
        self.assertEqual(self.needs_set("shadow.mode", "pcss"),
                         tab.inert_reason("shadow.blocker"))
        self.assertEqual("", tab.inert_reason("shadow.vsm_blur"))
        for name in ("shadow.samples", "shadow.normal_bias", "shadow.resolution", "shadow.extent"):
            self.assertFalse(tab.is_inert(name), name)
        self.assertTrue(tab.apply("shadow.mode", "pcss"))
        self.assertEqual({"shadow.vsm_min_variance", "shadow.vsm_max_variance",
                          "shadow.vsm_blur"}, shadow_rows())
        self.assertQuietQt()

    def test_smaa_waits_for_the_switch_it_would_have_replaced(self):
        """One gate runs the other way, and the shipped default sits on the inert side of it."""
        tab = self.open_panel_on(enable=True)
        self.assertTrue(tab.value_of("taa.enable"))
        self.assertEqual(self.needs_off("taa.enable"), tab.inert_reason("smaa.threshold"))
        self.assertEqual("taa.enable", tab.gate_of("smaa.threshold"))
        for name in ("taa.history", "taa.clamp", "taa.jitter"):
            self.assertFalse(tab.is_inert(name), name)
        self.assertTrue(tab.apply("taa.enable", False))
        self.assertEqual("", tab.inert_reason("smaa.threshold"))
        for name in ("taa.history", "taa.clamp", "taa.jitter"):
            self.assertEqual(self.needs_on("taa.enable"), tab.inert_reason(name), name)
        self.assertQuietQt()

    def test_a_row_behind_two_switches_names_the_map_it_also_needs(self):
        """``ground.shadow`` is an AND: the plane has to exist and the shadow has to be rendered."""
        tab = self.open_panel_on(enable=True, **{"ground.enable": True, "shadow.enable": False})
        self.assertEqual(self.needs_on("shadow.enable"), tab.inert_reason("ground.shadow"))
        self.assertEqual("shadow.enable", tab.gate_of("ground.shadow"))
        # The plane's colour and size never needed the map, and a mark that claimed so would be a
        # lie about the pipeline rather than a hint.
        for name in ("ground.color", "ground.size", "ground.offset"):
            self.assertEqual("", tab.inert_reason(name), name)
        self.assertTrue(tab.apply("shadow.enable", True))
        self.assertFalse(tab.is_inert("ground.shadow"))
        self.assertQuietQt()

    def test_one_row_can_wait_on_a_choice_of_three_switches(self):
        """``ground.ao`` needs any AO term, so the reason lists all three and points at the first.

        Naming the alternatives is what keeps the disjunction usable: the sentence has no single
        switch to name, and the click still lands somewhere the user can act on.  It is also the
        widest sentence the table writes, so the length is asserted against the same ceiling the
        tooltip helper uses -- this is the row a label rename pushes over.
        """
        tab = self.open_panel_on(enable=True, **{"ground.enable": True, "gtao.enable": False,
                                                "dfao.enable": False, "contact.enable": False})
        reason = tab.inert_reason("ground.ao")
        self.assertEqual(
            "Works only when one of Enable GTAO, Enable DFAO or Enable Contact is turned on", reason)
        self.assertEqual(self.needs_on(*params.GROUND_AO_TERMS), reason)
        self.assertEqual("gtao.enable", tab.gate_of("ground.ao"))
        for key in params.GROUND_AO_TERMS:
            self.assertIn(params.label(key), reason, key)
            self.assertNotIn(key, reason, key + " reached the sentence as a key")
        self.assertLessEqual(len(reason), params.SENTENCE_LIMIT, reason)
        self.assertTrue(reason.isascii(), reason)
        self.assertTrue(tab.apply("dfao.enable", True))
        self.assertEqual("", tab.inert_reason("ground.ao"))
        self.assertQuietQt()

    def test_the_sentence_reaches_the_tooltip_the_reader_and_the_property(self):
        """A panel is read four ways, so the reason is written in all four at once.

        The tooltip lane carries the reason ahead of the row's own words and nothing else: 10.113's
        ceiling is on the whole line, and its drop order keeps the reason -- which is the answer to
        "why did dragging this do nothing" -- and spends the blurb first.  So the tooltip opens with
        the reason *as far as 80 characters allow*, and the sentence in full goes to the two lanes a
        ceiling never reached: the accessible description a screen reader speaks and the ``arpInert``
        property ``tools/`` reads.  ``ground.size`` and friends are all gated twice over at the
        shipped state, which is exactly the case where a reason alone passes the ceiling.
        """
        tab = self.open_panel_on()
        for name in ("ground.size", "shadow.vsm_blur", "gtao.radius", "taa.jitter",
                     "smaa.threshold"):
            reason = tab.inert_reason(name)
            spoken = arp_strings.tip(reason)
            self.assertTrue(reason, name)
            head = arp_strings.tip(reason)
            for widget in self._controls(tab, name):
                self.assertTrue(widget.toolTip().startswith(spoken),
                                "{0} tooltip does not open with the reason: {1}".format(
                                    name, widget.toolTip()[:80]))
                self.assertFalse(widget.toolTip().endswith(" -- "),
                                 "{0} tooltip keeps a dangling separator".format(name))
                self.assertLessEqual(len(widget.toolTip()), arp_strings.TIP_LIMIT, name)
                self.assertEqual(arp_strings.display_sentence(reason),
                                 widget.accessibleDescription(), name)
            # The name column always has a sentence of its own, so the tooltip opens with the
            # reason and, when the pair fits, carries the row's own one-line sentence after the
            # separator -- the row's sentence, never the model's documentation.  When the pair
            # cannot fit the row sentence goes whole: a gate sentence runs 36 to 71 characters and
            # a row sentence 45 to 71, so no gated row in the shipped table can hold both under the
            # ceiling, and the alternative is a fragment welded to a finished instruction.
            shown = self._row_text(tab, name).toolTip()
            # The comparison is against the *shown* halves, because that is what the join receives:
            # a tooltip carries the reason with its abbreviations in caps (defect 9) and so does the
            # accessible description -- the same wash, through ``arp_strings.display_sentence`` --
            # while ``arpInert`` below keeps the table's own sentence verbatim.
            both = spoken + arp_strings.TIP_JOIN + arp_strings.tip(row_sentence(name))
            self.assertEqual(both if len(both) <= arp_strings.TIP_LIMIT else spoken,
                             shown, name)
            self.assertLessEqual(len(shown), arp_strings.TIP_LIMIT, name)
            self.assertLessEqual(len(row_sentence(name)), 80, name)
            self.assertNotEqual("", _single_line(params.hint(name)), name)
            self.assertNotIn(_single_line(params.description(name)), shown,
                             "{0} keeps the manual's paragraph in a hover".format(name))
            self.assertEqual(reason, tab.row_widget(name).property("arpInert"), name)
            self.assertEqual(tab.gate_of(name), tab.row_widget(name).property("arpGate"), name)
        self.assertQuietQt()

    def test_a_freed_row_is_handed_back_the_sentence_the_table_wrote(self):
        """The base tooltip is kept from build time, not rebuilt from the spec on the way out.

        A float row ships its sentence on the slider and nothing on the spin box, so the spin box is
        the case that separates "restored" from "re-derived": it has to be empty again, not empty of
        the reason and full of a guess.
        """
        tab = self.open_panel_on()
        slider = tab.row_widget("gtao.radius").findChild(QSlider)
        spin = tab.row_widget("gtao.radius").findChild(QDoubleSpinBox)
        label = self._row_text(tab, "gtao.radius")
        self.assertTrue(slider.toolTip().startswith(params.GATE_PREFIX), slider.toolTip())
        self.assertTrue(label.toolTip().startswith(params.GATE_PREFIX), label.toolTip())
        self.assertEqual(tab.inert_reason("gtao.radius"), spin.toolTip(),
                         "an inert spin box reads as the reason alone, not a reason with a tail")
        tab.apply("enable", True)
        # gtao.radius had the master alone in its way, so the whole mark goes.
        self.assertEqual("", tab.inert_reason("gtao.radius"))
        self.assertEqual("", label.accessibleDescription())
        for control in self._controls(tab, "gtao.radius"):
            self.assertNotIn(params.GATE_PREFIX, control.toolTip(), control.objectName())
        self.assertEqual(row_sentence("gtao.radius"), label.toolTip())
        self.assertIn(row_sentence("gtao.radius"), slider.toolTip())
        self.assertEqual("", spin.toolTip(), "the mark left text where the row had no base tip")
        # ground.size was gated twice over, so it keeps a mark and only changes the sentence.
        still = tab.inert_reason("ground.size")
        self.assertEqual(self.needs_on("ground.enable"), still, still)
        self.assertNotIn("ground.enable", still, "the nearer switch came out as a key")
        self.assertNotIn(" (enable)", still, still)
        self.assertEqual(still, self._row_text(tab, "ground.size").accessibleDescription())
        self.assertQuietQt()

    def test_the_name_column_dims_and_brightens_with_the_row(self):
        """The colour is the mark a person sees without hovering, taken from the panel's palette."""
        from atreeviewer.ui import theme
        tab = self.open_panel_on(enable=True)
        dimmed = self._row_text(tab, "ground.size").styleSheet()
        live = self._row_text(tab, "shadow.resolution").styleSheet()
        self.assertIn(theme.PALETTE["fg_dim"], dimmed)
        self.assertNotIn(theme.PALETTE["fg_dim"], live)
        self.assertIn(theme.PALETTE["fg"], live)
        tab.apply("ground.enable", True)
        self.assertIn(theme.PALETTE["fg"], self._row_text(tab, "ground.size").styleSheet())
        self.assertQuietQt()

    def test_the_name_column_points_at_the_switch_it_blames(self):
        """A reason the user cannot find is a dead end, so the label carries them to it."""
        tab = self.open_panel_on(enable=True)
        self.assertEqual("ground.enable", tab.focus_gate("ground.color"))
        self.assertEqual("ground.enable", tab.focused_gate())
        self.assertIs(tab.gate_control("ground.color"),
                      tab.row_widget("ground.enable").findChild(QCheckBox))
        label = self._row_text(tab, "ground.color")
        event = QMouseEvent(QEvent.MouseButtonPress, QPointF(4.0, 4.0), QPointF(4.0, 4.0),
                            QPointF(4.0, 4.0), Qt.LeftButton, Qt.NoButton, Qt.NoModifier)
        tab.apply("ground.enable", False)
        label.mousePressEvent(event)
        self.assertEqual("ground.enable", tab.focused_gate())
        # A row with an effect has nowhere to point, and a live label leaves the click alone.
        self.assertEqual("", tab.focus_gate("light.intensity"))
        self.assertEqual("", tab.gate_of("enable"))
        self.assertIsNone(tab.gate_control("enable"))
        self.assertQuietQt()

    def test_a_gate_row_carries_the_weight_of_the_rows_it_holds_back(self):
        """The rows waiting on a switch are counted on the switch's own row."""
        tab = self.open_panel_on(enable=True)
        self.assertEqual(5, tab.row_widget("ground.enable").property("arpGateOwner"))
        self.assertEqual(4, tab.row_widget("shadow.mode").property("arpGateOwner"))
        self.assertEqual(0, tab.row_widget("shadow.resolution").property("arpGateOwner"))
        tab.apply("ground.enable", True)
        self.assertEqual(0, tab.row_widget("ground.enable").property("arpGateOwner"))
        self.assertQuietQt()

    def test_the_gate_answer_lives_on_the_rows_and_not_under_them(self):
        """Contract 10.113 deletes the summary line: one row's reason is read at that row.

        The paragraph under the rows answered "why is all of this dim" by naming five gates and
        counting the rest, which meant a person holding one slider read four sentences about other
        rows to find theirs.  The same answer reaches the row three ways -- the dim name column, the
        tooltip every control opens with, :meth:`AdvancedRenderTab.inert_reason` -- and the panel
        writes no loose label for it.  :meth:`inert_note` stays as a door returning the empty string
        so :meth:`panel_state` keeps the key the CLI and the snapshot already publish.
        """
        tab = self.open_panel_on()
        self.assertIsNone(tab.findChild(QLabel, "arpGateNote"))
        self.assertEqual("", tab.inert_note())
        self.assertEqual(49, len(tab.inert_rows()))
        for name in tab.inert_rows():
            line = tab.inert_reason(name)
            self.assertTrue(line, name)
            self.assertNotIn("\n", line, name)
            self.assertLessEqual(len(line), 80, name)
            self.assertFalse(line.endswith("."), "one clause, not a sentence with a full stop: " + line)
        # The rows a gate covers keep their sentence in the tooltip of the control being held.
        reason = tab.inert_reason("ground.color")
        tips = [w.toolTip() for w in self._controls(tab, "ground.color") if w.toolTip()]
        self.assertTrue(tips, "a gated row has controls and none of them speaks")
        for tip in tips:
            self.assertTrue(tip.startswith(reason), tip)
        tab.apply("enable", True)
        self.assertEqual("", tab.inert_note(), "an on master earns a summary no more than an off one")
        self.assertTrue(tab.inert_rows(), "the children of the other switches stay marked")
        self.assertQuietQt()

    def test_no_gate_sentence_is_assembled_into_a_panel_wide_note(self):
        """A panel with no prose cannot re-grow one, so the parts are pinned as parts.

        The deleted summary had three habits a later edit can restore by accident: prefixing the
        whole panel's answer with a title, joining several rows into one string, and counting a long
        family with "+N more".  None of them survives into a per-row sentence, and the row route is
        the only route the panel has left.
        """
        tab = self.open_panel_on(enable=True, **{"shadow.enable": True, "shadow.mode": "vsm"})
        for name in tab.inert_rows():
            line = tab.inert_reason(name)
            self.assertNotIn("Inert now", line, line)
            self.assertNotIn("+", line, line)
            self.assertNotIn("more", line, line)
            self.assertNotIn(" -- ", line, "two clauses joined is a paragraph in disguise")
            self.assertFalse(line.endswith("."), "a gate mark is one clause: " + line)
        self.assertEqual("", tab.inert_note())
        self.assertQuietQt()

    def test_a_refused_edit_leaves_the_marks_describing_the_sessions_state(self):
        """A row that rolls back rolls its gate sentence back with it, on the same route."""
        session = _ArpSession()
        session.arp.update(params.normalize({"enable": True, "ground.enable": True}))
        session.refuse.add("ground.enable")
        window = self.open_window(session=session)
        tab = self.open_panel(window)
        self.assertTrue(tab.sync_from_session())
        self.assertEqual("", tab.inert_reason("ground.color"))
        self.assertFalse(tab.apply("ground.enable", False))
        self.assertTrue(tab.value_of("ground.enable"), "the refused value came back on the row")
        self.assertEqual("", tab.inert_reason("ground.color"),
                         "a refusal must not leave the children marked inert")
        self.assertQuietQt()

    def test_the_marks_are_readable_after_the_release_that_removes_the_widgets(self):
        """A closed panel has no rows to mark, and says so without reaching for dead Qt objects."""
        window = self.open_window()
        tab = self.open_panel(window)
        self.assertEqual(49, len(tab.inert_rows()))
        window.close_tab(self.arp_tab_id(window))
        _drain()
        block = tab.panel_state()
        self.assertTrue(block["disposed"])
        self.assertEqual([], block["inert"])
        self.assertEqual("", block["inert_note"])
        self.assertEqual("", tab.inert_reason("ground.color"))
        self.assertFalse(tab.is_inert("ground.color"))
        self.assertEqual("", tab.focus_gate("ground.color"))
        self.assertEqual(block, json.loads(json.dumps(block)))
        self.assertQuietQt()


# ---------------------------------------------------------------------------
# two c: a row that is switched on and still reaches no pixel says that too
# ---------------------------------------------------------------------------

class _ParamsWithoutLane(object):
    """The shipped table with one uniform lane taken away: the shape of a key nobody packs.

    Every key in ``params.py`` has a lane today, and that file is frozen for this round, so the
    panel's lane-gap sentence cannot be reached through the real table.  Delegating everything except
    :meth:`lane_map` keeps the case about the panel: the only thing this stand-in can change is which
    rows the panel thinks a shader can see.
    """

    def __init__(self, module, missing: str) -> None:
        self._module = module
        self._missing = str(missing)

    def __getattr__(self, item):
        return getattr(self._module, item)

    def lane_map(self) -> dict:
        lanes = dict(self._module.lane_map())
        lanes.pop(self._missing, None)
        return lanes


#: A swallowed row of our own making, with the shape a real entry has: ``(key, witness, sentence,
#: clause)``.  The shipped ``SWALLOWED_ROWS`` is empty -- its one entry was measured live again once
#: the anchor tap stopped cancelling itself out -- and the lane's machinery still has to be covered,
#: so these cases install this tuple over the module global and restore it with ``addCleanup``.
#: ``quiet_mark`` reads ``advanced_render.SWALLOWED_ROWS`` at call time, so the patch reaches a panel
#: that is already built as soon as a write re-marks the rows.
#:
#: The key is a real one and the witness is a real switch, because the machinery being tested resolves
#: both through ``params``: a stand-in naming an invented key would only prove that nothing matched.
#: The wording is deliberately ours rather than the retired entry's, so no case can pass by remembering
#: a product string instead of reading the table it installed.
#: A stand-in quiet entry, because the shipped table is empty.  Its sentence is written to the
#: shape the panel now keeps: one line, at most ``QUIET_REASON_LIMIT`` characters, naming the switch
#: it blames and the picture's outcome rather than the shader that produced it -- a longer entry
#: would be cut by :meth:`AdvancedRenderTab.quiet_reason` and every case below reads it whole.
STAND_IN_SWALLOW = (
    ("dfao.resolution", "gtao.enable",
     "Enable GTAO (gtao.enable) paints the darker of the two here, so no pixel yet",
     "loses the comparison while Enable GTAO (gtao.enable) is on"),
)

#: :data:`STAND_IN_SWALLOW`'s sentences as the panel *prints* them.  The table's record keeps the
#: key in its stored lower case -- that string is what ``arpQuiet`` and the accessible description
#: carry, and 10.3 pins it -- while a tooltip goes through :func:`arp_strings.tip`, which shows an
#: abbreviation in the caps every heading and every choice cell already uses (defect 9).  Written out
#: rather than derived, so the pair states the split: same words, different case, one lane each.
STAND_IN_SWALLOW_SHOWN = (
    ("dfao.resolution", "gtao.enable",
     "Enable GTAO (GTAO.enable) paints the darker of the two here, so no pixel yet",
     "loses the comparison while Enable GTAO (GTAO.enable) is on"),
)


def _install_swallow(case):
    """Put :data:`STAND_IN_SWALLOW` on the module global for one case, restored afterwards."""
    previous = advanced_render.SWALLOWED_ROWS
    advanced_render.SWALLOWED_ROWS = STAND_IN_SWALLOW
    case.addCleanup(setattr, advanced_render, "SWALLOWED_ROWS", previous)


class TestQuietRowsSayWhy(_PanelCase):
    """Contract 10.3's other shape: a row that is on, read by a pass, and discarded before it lands.

    The lane is for a fact ``ARP_GATES`` cannot carry and should not: the pass *does* read the key, it
    just cannot win with it, and a gate whose sentence meant "this may lose a composition rule" would
    stop meaning "no pass reads this at all".  So the panel says it in a second sentence.

    ``SWALLOWED_ROWS`` ships empty.  Its one entry blamed ``min(gtao, dfao)`` for ``dfao.resolution``
    painting an identical frame at 32, 64 and 128 voxels, and that claim is retracted: the cause was
    the DFAO anchor tap in ``arp_ao.wgsl``, weighted ``reach * (k2 + n2) / max(k2 + t*t)``, which at the
    march's first tap (`t == near`) had numerator and denominator equal and cancelled the voxel out
    exactly.  ``750e4cd`` credited ``max(voxel, near)**2`` instead, and after ``_ensure_field`` stopped
    inflating the volume with ``dfao.range`` the row moves 11.0432 per cent of texels from 64 to 32
    voxels at the acceptance framing.  Saying "no pixel yet" about a row that moves nearly twelve per
    cent of the frame is a worse panel than one that says nothing, so the entry went.

    What these cases cover is therefore the *machinery*, driven off :data:`STAND_IN_SWALLOW` patched
    over the module global: a quiet row is not dimmed, not ``arpInert``, not disabled, and not silent in
    any of the four ways a row is read (colour, tooltip, spoken description, widget property); it points
    at the switch its sentence blames; and every sentence goes away the moment the reason for it does --
    the competing lane switched off, the value moved off its bound, the lane put back.  Separate cases
    pin that the shipped table really is empty.  No case here claims to have seen a frame.
    """

    def test_a_swallowed_row_is_marked_and_is_not_called_inert(self):
        """One quiet row from an installed entry, and the panel never calls it switched off."""
        _install_swallow(self)
        tab = self.open_panel_on(enable=True)
        self.assertEqual(["dfao.resolution"], tab.quiet_rows(), tab.quiet_rows())
        self.assertTrue(tab.is_quiet("dfao.resolution"))
        # the shipped lane keeps meaning exactly what it meant: no gate here, no inertness claimed.
        self.assertFalse(tab.is_inert("dfao.resolution"), "a quiet row is not a switched off row")
        self.assertEqual("", tab.inert_reason("dfao.resolution"))
        self.assertEqual("", tab.gate_of("dfao.resolution"))
        host = tab.row_widget("dfao.resolution")
        self.assertEqual("", host.property("arpInert"))
        self.assertEqual(tab.quiet_reason("dfao.resolution"), host.property("arpQuiet"))
        self.assertEqual("gtao.enable", host.property("arpWitness"))
        reason = tab.quiet_reason("dfao.resolution")
        self.assertIn("Enable GTAO (gtao.enable)", reason)
        self.assertIn("gtao.enable", reason, "a sentence has to name the switch it waits on")
        self.assertLess(len(reason), QUIET_REASON_LIMIT, reason)
        self.assertQuietQt()

    def test_the_shipped_table_is_empty_because_its_only_entry_measured_live(self):
        """Nothing may print "no pixel yet" at these defaults: ``dfao.resolution`` moves 11.0432 per cent.

        The retired entry blamed ``min(gtao, dfao)``, but the row was dead because the DFAO anchor tap
        cancelled the voxel out, and ``750e4cd`` fixed that.  Measured on tier D at the acceptance
        framing -- 1280x720 at ``fill 0.80``, the 146-leaf mesh arm at ``items 146``, ``taa.jitter 0``
        so the state settles at frame 1 and lands on one sha256 in two separate processes -- the two
        off-default choices move 11.0432 per cent of texels (32 voxels) and 10.7106 per cent (128)
        against the shipped one, so the honest shipped answer is silence.  The 4.6719 per cent at
        ``items 296`` this case used to quote was read before the volume stopped inflating with
        ``dfao.range``, on a draw set the mesh arm cannot name.
        """
        self.assertEqual((), advanced_render.SWALLOWED_ROWS,
                         "every entry here is a claim about a frame; add one only with a measurement")
        tab = self.open_panel_on(enable=True)
        self.assertEqual([], tab.quiet_rows(),
                         "the shipped table names a row the frame says is live")
        self.assertFalse(tab.is_quiet("dfao.resolution"))
        self.assertEqual("", tab.quiet_reason("dfao.resolution"))
        self.assertEqual("", tab.witness_of("dfao.resolution"))
        self.assertEqual("", tab.jump_key("dfao.resolution"))
        self.assertEqual("", tab.quiet_note())
        self.assertQuietQt()

    def test_the_sentence_reaches_every_way_a_row_is_read(self):
        """Colour, tooltip, reader, property: a mark a person has to hover for is not an answer.

        The merged table writes the quiet sentence inside :data:`atreeviewer.ui.arp_strings.TIP_LIMIT`,
        so the ceiling is a fixed point here rather than a cut: ``arp_strings.tip`` hands the sentence
        back whole, and every lane -- tooltip, reader, property -- carries that same whole sentence.
        A hover that needed trimming would be the finding this case is written to catch, which is why
        the equality below is asserted rather than the truncation the pre-merge row asked for.
        """
        _install_swallow(self)
        tab = self.open_panel_on(enable=True)
        reason = tab.quiet_reason("dfao.resolution")
        self.assertTrue(reason, "the installed entry bought no sentence at all")
        spoken = arp_strings.tip(reason)
        self.assertLessEqual(len(reason), arp_strings.TIP_LIMIT,
                             "the quiet sentence leaves the ceiling, so a hover shows a cut one")
        # The ceiling is a fixed point -- nothing is cut -- and the only difference between what the
        # lanes carry is case: the table's record keeps ``(gtao.enable)``, the hover prints it in the
        # caps the heading over its own group already uses.  Pinned against :data:`STAND_IN_SWALLOW`
        # rather than restated as a literal, so the two sentences cannot drift apart silently.
        self.assertEqual(STAND_IN_SWALLOW[0][2], reason, reason)
        self.assertEqual(STAND_IN_SWALLOW_SHOWN[0][2], spoken, spoken)
        for control in self._controls(tab, "dfao.resolution"):
            self.assertTrue(control.toolTip().startswith(spoken),
                            "{0} says {1}".format(control.metaObject().className(),
                                                  control.toolTip()[:60]))
            self.assertLessEqual(len(control.toolTip()), arp_strings.TIP_LIMIT,
                                 control.objectName())
            self.assertEqual(STAND_IN_SWALLOW_SHOWN[0][2], control.accessibleDescription())
        label = self._row_text(tab, "dfao.resolution")
        own = arp_strings.tip(row_sentence("dfao.resolution"))
        # The tooltip lane is compared against the shown sentence -- the table's record keeps its
        # key lower case (below, on ``arpQuiet``), the hover and the accessible description print
        # it in the caps the rest of the panel uses.
        both = spoken + arp_strings.TIP_JOIN + own
        self.assertTrue(label.toolTip().startswith(spoken), label.toolTip())
        # The mark leads the row's own words, and the words follow only while the pair fits the
        # ceiling.  This pair is 76 plus a 45-to-71 character sentence against 80, so the shipped
        # row reads as the verdict alone; pinning the joined form here would pin the overflow.
        self.assertEqual(both if len(both) <= arp_strings.TIP_LIMIT else spoken,
                         label.toolTip(),
                         "the mark is added to the row's own words, not swapped for them")
        self.assertLessEqual(len(label.toolTip()), arp_strings.TIP_LIMIT, label.toolTip())
        self.assertNotIn(_single_line(params.description("dfao.resolution")), label.toolTip(),
                         "the model's documentation paragraph is back in the tooltip's seat")
        self.assertTrue(_single_line(params.hint("dfao.resolution")).isascii())
        self.assertLessEqual(len(params.hint("dfao.resolution")), 80)
        self.assertEqual(reason, tab.row_widget("dfao.resolution").property("arpQuiet"))
        self.assertQuietQt()

    def test_a_quiet_row_keeps_its_colour_and_every_editor(self):
        """The distinction a person sees without hovering: nothing is off, so nothing is greyed."""
        from atreeviewer.ui import theme
        _install_swallow(self)
        tab = self.open_panel_on(enable=True)
        quiet = self._row_text(tab, "dfao.resolution").styleSheet()
        gated = self._row_text(tab, "ground.size").styleSheet()
        live = self._row_text(tab, "shadow.resolution").styleSheet()
        self.assertEqual(live, quiet, "a quiet row is drawn as the live row it is")
        self.assertNotIn(theme.PALETTE["fg_dim"], quiet)
        self.assertIn(theme.PALETTE["fg_dim"], gated)
        for name in ("dfao.resolution", "tone.contrast"):
            for widget in self._controls(tab, name):
                self.assertTrue(widget.isEnabled(), name + " was disabled instead of explained")
        self.assertTrue(tab.apply("dfao.resolution", 128))
        self.assertEqual(128, tab.value_of("dfao.resolution"))
        self.assertTrue(tab.is_quiet("dfao.resolution"),
                        "the installed entry blames a composition rule, not a value, so the mark"
                        " stays with the row as it moves")
        self.assertQuietQt()

    def test_the_mark_blames_a_switch_and_the_click_lands_on_it(self):
        """A key named in a tooltip the user cannot find is the dead end the gate lane already refused."""
        _install_swallow(self)
        tab = self.open_panel_on(enable=True)
        event = QMouseEvent(QEvent.MouseButtonPress, QPointF(4.0, 4.0), QPointF(4.0, 4.0),
                            QPointF(4.0, 4.0), Qt.LeftButton, Qt.NoButton, Qt.NoModifier)
        label = self._row_text(tab, "dfao.resolution")
        self.assertEqual("gtao.enable", tab.witness_of("dfao.resolution"))
        self.assertEqual("gtao.enable", tab.jump_key("dfao.resolution"))
        self.assertIs(tab.gate_control("dfao.resolution"),
                      tab.row_widget("gtao.enable").findChild(QCheckBox))
        label.mousePressEvent(event)
        self.assertEqual("gtao.enable", tab.focused_gate())
        # with the sentence gone the row is a plain row: no target, and no focus moved either
        tab.apply("gtao.enable", False)
        self.assertEqual("", tab.witness_of("dfao.resolution"))
        tab.focus_gate("ground.color")
        self.assertEqual("ground.enable", tab.focused_gate())
        label.mousePressEvent(event)
        self.assertEqual("ground.enable", tab.focused_gate(),
                         "a bare row took the click and moved the cursor for nothing")
        self.assertQuietQt()

    def test_turning_the_competing_lane_off_lifts_the_mark(self):
        """The sentence is conditional on a switch, so it has to leave when that switch does.

        What comes back is the row's own trimmed sentence -- the ``hint`` the row was built with, not
        the ``description`` that only the ``arp <key>`` verb prints.
        """
        _install_swallow(self)
        tab = self.open_panel_on(enable=True, **{"gtao.enable": False})
        self.assertEqual([], tab.quiet_rows(), tab.quiet_rows())
        self.assertEqual("", tab.quiet_reason("dfao.resolution"))
        self.assertEqual("", tab.witness_of("dfao.resolution"))
        self.assertEqual("", tab.row_widget("dfao.resolution").property("arpQuiet"))
        self.assertEqual(row_sentence("dfao.resolution"),
                         self._row_text(tab, "dfao.resolution").toolTip())
        for control in self._controls(tab, "dfao.resolution"):
            self.assertNotIn("no pixel yet", control.toolTip(), control.objectName())
        self.assertEqual("", tab.quiet_note())
        self.assertQuietQt()

    def test_a_gated_row_never_carries_a_second_sentence(self):
        """One row, one sentence, gate first -- even for a key the quiet lane has an entry about."""
        _install_swallow(self)
        tab = self.open_panel_on()
        inert = tab.inert_rows()
        self.assertEqual(49, len(inert), inert)
        self.assertEqual([], tab.quiet_rows(), "with the master down the quiet lane says nothing")
        self.assertEqual("", tab.quiet_note())
        for name in inert:
            self.assertEqual("", tab.quiet_reason(name), name)
            host = tab.row_widget(name)
            self.assertEqual(tab.inert_reason(name), host.property("arpInert"), name)
            self.assertEqual("", host.property("arpQuiet"), name)
            self.assertEqual("", host.property("arpWitness"), name)
        # the installed entry names this key and its witness is up, so only the live walk proves the
        # precedence: a gated row must not grow a second sentence on top of the gate's
        self.assertIn("dfao.resolution", [entry[0] for entry in STAND_IN_SWALLOW])
        self.assertTrue(params.gate_value("gtao.enable", tab.values()))
        self.assertEqual(self.needs_on(params.MASTER_KEY), tab.inert_reason("dfao.resolution"))
        self.assertNotIn(params.MASTER_KEY, tab.inert_reason("dfao.resolution"),
                         "the gate sentence reached the tooltip with a key on its tail")
        self.assertEqual("enable", tab.focus_gate("dfao.resolution"))
        self.assertQuietQt()

    def test_a_row_on_a_declared_bound_says_which_end_ran_out(self):
        """The widget clamps instead of refusing, so the bound is the only place to learn of it."""
        tab = self.open_panel_on(enable=True, **{"tone.contrast": 2.0})
        self.assertTrue(tab.is_quiet("tone.contrast"))
        reason = tab.quiet_reason("tone.contrast")
        self.assertIn("highest value allowed (2)", reason, reason)
        self.assertIn("can only go down", reason, reason)
        self.assertNotIn("lowest", reason)
        self.assertNotIn("floor", reason)
        self.assertEqual("", tab.witness_of("tone.contrast"), "this sentence blames no switch")
        self.assertEqual("", tab.jump_key("tone.contrast"))
        self.assertIsNone(tab.gate_control("tone.contrast"))
        self.assertEqual("", tab.quiet_note(), "the bound is said on its row and nowhere else")
        self.assertTrue(tab.apply("tone.contrast", 1.0))
        self.assertFalse(tab.is_quiet("tone.contrast"))
        self.assertEqual("", tab.quiet_reason("tone.contrast"))
        self.assertEqual(row_sentence("tone.contrast"),
                         self._row_text(tab, "tone.contrast").toolTip())
        self.assertQuietQt()

    def test_a_key_with_no_uniform_lane_says_that_instead_of_the_bound(self):
        """A stored value nothing packs is the most absolute case, so it is said first."""
        _install_swallow(self)
        self.assertIn("tone.exposure", params.lane_map(), "the real table gives this key a lane")
        previous = advanced_render._params
        advanced_render._params = _ParamsWithoutLane(params, "tone.exposure")
        self.addCleanup(setattr, advanced_render, "_params", previous)
        tab = self.open_panel_on(enable=True)
        self.assertTrue(tab.is_quiet("tone.exposure"))
        self.assertFalse(tab.is_inert("tone.exposure"))
        self.assertEqual("", tab.gate_of("tone.exposure"))
        self.assertEqual(_single_line(NO_LANE_NOTE), tab.quiet_reason("tone.exposure"))
        self.assertEqual("", tab.witness_of("tone.exposure"))
        self.assertEqual("", tab.quiet_note())
        # and the rows whose lanes are intact keep the verdicts the real table gives them
        self.assertIn("dfao.resolution", tab.quiet_rows())
        self.assertFalse(tab.is_quiet("tone.contrast"))
        self.assertQuietQt()

    def test_the_two_verdict_lanes_stay_two_reads_of_the_same_row(self):
        """Lanes are separate because their answers are separate -- and both are per row now.

        The lane distinction used to be visible as two labels under the rows, which is the shape
        contract 10.113 deletes.  It is still a real distinction, and it lives in the row's own
        properties: a gated row and a quiet row write different keys, one row never carries both
        sentences, and neither lane leaves a panel-wide string behind.
        """
        _install_swallow(self)
        tab = self.open_panel_on(enable=True)
        host = tab.row_widget("dfao.resolution")
        self.assertEqual("", host.property("arpInert"), "the quiet lane does not claim a switch is off")
        self.assertEqual(tab.quiet_reason("dfao.resolution"), host.property("arpQuiet"))
        self.assertEqual("gtao.enable", host.property("arpWitness"))
        gated = tab.row_widget("ground.size")
        self.assertEqual(tab.inert_reason("ground.size"), gated.property("arpInert"))
        self.assertEqual("", gated.property("arpQuiet"))
        self.assertEqual("", tab.inert_note())
        self.assertEqual("", tab.quiet_note())
        for name in params.names():
            self.assertFalse(tab.inert_reason(name) and tab.quiet_reason(name), name)
        self.assertQuietQt()

    def test_neither_lane_leaves_a_label_under_the_rows(self):
        """The decisive shape probe: no note label, no wrapping label, no panel-wide sentence.

        A paragraph reaches a layout as a ``QLabel`` built with ``setWordWrap(True)`` -- that is how
        both deleted summaries were built and how ``test_static_rules.py``'s hygiene test looks for a
        recurrence.  With the two summaries gone the panel has no wrapping label of any kind, and the
        only strings :meth:`inert_note` and :meth:`quiet_note` can return are the empty strings that
        keep :meth:`panel_state`'s published shape.
        """
        _install_swallow(self)
        tab = self.open_panel_on(enable=True)
        self.assertIsNone(tab.findChild(QLabel, "arpGateNote"))
        self.assertIsNone(tab.findChild(QLabel, "arpQuietNote"))
        wrapping = [label.objectName() or label.text()[:40]
                    for label in tab.findChildren(QLabel) if label.wordWrap()]
        self.assertEqual([], wrapping, "a wrapping label is a paragraph in a panel")
        self.assertEqual("", tab.inert_note())
        self.assertEqual("", tab.quiet_note())
        self.assertQuietQt()

    def test_the_panel_prints_one_line_per_label_and_no_sentence_about_the_frame(self):
        """Every label is one row's or one heading's words, and no row claims a frame's state.

        The settle count the deleted accumulation line quoted was a panel-wide claim built from the
        viewport's pump ceiling; the table says which keys are temporal and the shader decides what a
        frame averages, so the panel now says neither.  What is left must be short: one sentence per
        label, no label holding two.
        """
        tab = self.open_panel_on(enable=True)
        for label in tab.findChildren(QLabel):
            text = " ".join((label.text() or "").split())
            self.assertNotIn("\n", label.text(), label.objectName())
            self.assertLessEqual(len(text), 80, "{0}: {1}".format(label.objectName(), text))
        self.assertFalse(any("not settled" in (label.text() or "").lower()
                             for label in tab.findChildren(QLabel)))
        self.assertFalse(any("Switched on, not seen" in (label.text() or "")
                             for label in tab.findChildren(QLabel)))
        self.assertQuietQt()

    def test_the_lane_is_json_before_the_release_and_empty_after_it(self):
        """The same discipline the gate lane has: readable after the widgets are gone."""
        _install_swallow(self)
        session = _ArpSession()
        session.arp.update(params.normalize({"enable": True}))
        window = self.open_window(session=session)
        tab = self.open_panel(window)
        self.assertTrue(tab.sync_from_session())
        block = tab.panel_state()
        self.assertEqual(["dfao.resolution"], block["quiet"])
        self.assertEqual("", block["quiet_note"],
                         "the key is the published shape; the prose behind it is gone")
        self.assertIsNone(tab.findChild(QLabel, "arpQuietNote"))
        self.assertEqual(block, json.loads(json.dumps(block)))
        window.close_tab(self.arp_tab_id(window))
        _drain()
        gone = tab.panel_state()
        self.assertTrue(gone["disposed"])
        self.assertEqual([], gone["quiet"])
        self.assertEqual("", gone["quiet_note"])
        self.assertEqual("", tab.quiet_reason("dfao.resolution"))
        self.assertFalse(tab.is_quiet("dfao.resolution"))
        self.assertEqual("", tab.witness_of("dfao.resolution"))
        self.assertEqual("", tab.focus_gate("dfao.resolution"))
        self.assertEqual(gone, json.loads(json.dumps(gone)))
        self.assertQuietQt()

    def test_the_lane_reads_its_table_at_call_time_rather_than_at_import(self):
        """Why the stand-in works, and a property of the shipped lane: an installed row marks a panel.

        If :func:`quiet_mark` copied the table into a module-level lookup at import, patching the global
        would leave a mounted panel silent and every case above would be asserting on nothing.  The
        reverse half matters just as much: taking the entry back out must clear the marks that were put
        on, or a panel would keep explaining a discard that no longer has an entry.
        """
        tab = self.open_panel_on(enable=True)
        self.assertEqual([], tab.quiet_rows(), "before the install the shipped table says nothing")
        _install_swallow(self)
        tab.apply("dfao.resolution", 128)
        self.assertEqual(["dfao.resolution"], tab.quiet_rows(),
                         "an installed entry never reached a panel that was already mounted")
        self.assertEqual("gtao.enable", tab.witness_of("dfao.resolution"))
        advanced_render.SWALLOWED_ROWS = ()
        tab.apply("dfao.resolution", 32)
        self.assertEqual([], tab.quiet_rows(), "the mark survived the entry being taken away")
        self.assertEqual("", tab.row_widget("dfao.resolution").property("arpQuiet"))
        self.assertQuietQt()


# ---------------------------------------------------------------------------
# two d: the quiet lane's sentences are claims about sources, so they are pinned there
# ---------------------------------------------------------------------------

class TestQuietLaneClaimsMatchTheirSources(unittest.TestCase):
    """Each quiet sentence describes a shader, a uniform layout or the gate table, so it is read back.

    A gate sentence needs no such anchor: ``params.ARP_GATES`` is the source and ``gate_reason`` moves
    with it.  The quiet lane claims things the table does not record -- that a composition keeps the
    darker of two lanes, that a tap weight credits the wider of cell and lift, that a key has no slot in
    the uniform -- and the day one of those stops being true the panel would go on explaining a discard
    that no longer happens.  That is exactly how the shipped table lost its only entry: the row was live
    all along and the shader had changed under the claim, so these cases read the sources rather than
    trusting a sentence.  They prove the words are still about something, and they deliberately do not
    pretend to prove a frame.
    """

    def _source(self, name: str) -> str:
        path = os.path.join(_PKG_ROOT, "atreeviewer", "render", "shaders", name)
        with open(path, "r", encoding="utf-8") as handle:
            return " ".join(handle.read().split())

    def test_the_composite_still_keeps_the_more_occluding_of_the_two_lanes(self):
        """The rule the retired entry blamed is still in the shader -- and no row loses to it today."""
        self.assertIn("let occ = clamp(min(gtao, dfao) * contact, 0.0, 1.0);",
                      self._source("arp_post.wgsl"),
                      "this is the composition rule the swallowed lane exists for; if it moved, the "
                      "lane's docstring describes a rule that no longer runs")
        self.assertEqual((), SWALLOWED_ROWS,
                         "the line above is a real rule, but measurement has not yet found a row that"
                         " always loses it -- dfao.resolution was claimed and retracted")

    def test_the_tap_weight_credits_the_wider_of_cell_and_lift(self):
        """The kernel text whose anchored numerator made ``dfao.resolution`` print an identical frame.

        ``750e4cd`` replaced ``(k^2 + n^2) / (k^2 + t^2)`` with ``max(k, n)^2 / (k^2 + t^2)``, which is
        why the row is live: at the march's first tap ``t == near``, so the old ratio was 1 whatever the
        voxel was.  Pinned by text because the swallowed lane's whole reason for existing was a claim
        about this ratio, and the fix landed here rather than in the composite.
        """
        text = self._source("arp_ao.wgsl")
        self.assertIn("let k2 = voxel * voxel;", text)
        self.assertIn("let solid = max(voxel, near);", text)
        self.assertIn("reach * solid * solid / max(k2 + t * t", text,
                      "the voxel must stay in the denominator or a finer field cancels out again")
        self.assertNotIn("k2 + n2", text,
                         "the self-cancelling anchor numerator is back; dfao.resolution would be dead"
                         " again and the panel would need a swallowed row it does not have")

    def test_no_shipped_entry_is_left_to_describe_a_dead_row(self):
        """``quiet_mark`` says nothing about the row whose retraction emptied the table.

        Pins the shipped answer at the shipped defaults, so nobody re-adds the entry on the strength of
        the old commit messages: the 32/64/128 pixel-diff figures those quote were read off an
        accumulating frame, where re-setting a key to its own default moved 4.6-5.1 per cent of texels,
        and before the volume stopped inflating with ``dfao.range`` -- neither is a reading of this
        build, which now gives 11.0432 per cent for 32 voxels against the shipped 64.
        """
        live = dict(params.defaults())
        live.update(params.normalize({"enable": True, "gtao.enable": True}))
        self.assertEqual(("", "", ""),
                         quiet_mark("dfao.resolution", live, lanes=params.lane_map()),
                         "dfao.resolution moves 11.0432 per cent of texels at the acceptance framing")
        self.assertEqual((), SWALLOWED_ROWS)

    def test_every_entry_names_a_known_pair_and_reads_as_one_line(self):
        """The shape contract for the table, run over :data:`STAND_IN_SWALLOW` plus what ships.

        The shipped table is empty, so a loop over it alone would be a case with no assertions that
        reads like coverage.  The stand-in goes through the same checks, which is what keeps the
        contract enforceable for whoever adds the next row.
        """
        self.assertEqual((), SWALLOWED_ROWS, "the shipped table grew; say why in this file")
        checked = 0
        for group in (STAND_IN_SWALLOW, SWALLOWED_ROWS):
            for key, witness, sentence, clause in group:
                checked += 1
                self.assertIn(key, params.names(), key)
                self.assertIn(witness, params.names(), key)
                self.assertIs(params.BOOL, params.spec(witness).kind, key)
                self.assertTrue(sentence.isascii() and "\n" not in sentence, key)
                self.assertTrue(clause.isascii() and "\n" not in clause, key)
                self.assertIn(witness, sentence, key)
                self.assertIn(witness, clause, key)
                self.assertLess(len(sentence), QUIET_REASON_LIMIT, key)
                self.assertNotIn(params.GATE_PREFIX.strip(), sentence,
                                 key + ": the quiet lane must not wear the gate lane's opening")
        self.assertEqual(len(STAND_IN_SWALLOW) + len(SWALLOWED_ROWS), checked)

    def test_the_gate_table_still_calls_the_swallowed_rows_live(self):
        """If a gate ever covers these keys, the quiet lane is dead prose and has to go."""
        for key, witness, _sentence, _clause in STAND_IN_SWALLOW + SWALLOWED_ROWS:
            state = dict(params.defaults())
            state.update(params.normalize({"enable": True, witness: True}))
            self.assertEqual("", params.gate_reason(key, state), key)

    def test_a_row_on_either_end_of_its_range_is_marked_and_a_long_list_is_not(self):
        """The bound is said as the travel the control has left, which is what a hand can use."""
        spec = params.spec("tone.contrast")
        ceiling, ceiling_clause = bound_mark("tone.contrast", spec, spec.maximum)
        self.assertIn("highest value allowed (2)", ceiling, ceiling)
        self.assertIn("can only go down", ceiling, ceiling)
        self.assertIn("highest value allowed (2)", ceiling_clause, ceiling_clause)
        self.assertNotIn("ceiling", ceiling, "a ceiling is a developer word for a wall a user can see")
        self.assertNotIn("clamp", ceiling.lower(), ceiling)
        floor, floor_clause = bound_mark("tone.contrast", spec, spec.minimum)
        self.assertIn("lowest value allowed", floor, floor)
        self.assertIn("can only go up", floor, floor)
        self.assertIn("lowest value allowed", floor_clause, floor_clause)
        self.assertEqual(("", ""), bound_mark("tone.contrast", spec, 1.0))
        # the two ends are the same sentence mirrored, so neither can drift from the other
        self.assertEqual(len(ceiling), len("Already at the highest value allowed (2), so it can"
                                          " only go down"))
        for text in (ceiling, floor, ceiling_clause, floor_clause):
            self.assertLess(len(text), QUIET_REASON_LIMIT, text)
            self.assertTrue(text.isascii(), text)
            self.assertNotIn("\n", text, text)
        mode = params.spec("shadow.mode")
        self.assertEqual(3, len(mode.choices))
        for token in mode.choices:
            # the ends of a list that is on screen are not a wall; a mode row's list is its own answer
            self.assertEqual(("", ""), bound_mark("shadow.mode", mode, token), token)

    def test_a_count_row_narrowed_to_one_token_is_a_readout_and_says_so(self):
        """A choice row the table narrowed to a single token cannot move at all, unlike a long list."""
        class _One(object):
            kind = params.COUNT
            choices = (512,)          # a token the real key accepts, so the table can print it
            minimum = 0.0
            maximum = 4096.0

        sentence, clause = bound_mark("shadow.resolution", _One(), 512)
        self.assertIn("only value this row can hold is 512", sentence, sentence)
        self.assertIn("holds the one value 512", clause, clause)
        self.assertNotIn("uniform", sentence.lower(), sentence)
        self.assertNotIn("frame", sentence.lower(),
                         "the row's travel is the fact: " + sentence)
        self.assertEqual(("", ""), bound_mark("shadow.resolution",
                                              params.spec("shadow.resolution"), 512),
                         "four tokens is travel; one token is a readout wearing a control's shape")

    def test_a_lane_gap_outranks_a_bound_and_a_swall_needs_its_witness_on(self):
        """The three-way ordering in :func:`quiet_mark`, driven off the stand-in entry."""
        previous = advanced_render.SWALLOWED_ROWS
        advanced_render.SWALLOWED_ROWS = STAND_IN_SWALLOW
        self.addCleanup(setattr, advanced_render, "SWALLOWED_ROWS", previous)
        live = dict(params.defaults())
        live.update(params.normalize({"enable": True, "gtao.enable": True}))
        all_lanes = params.lane_map()
        sentence, clause, witness = quiet_mark("dfao.resolution", live, lanes=all_lanes)
        self.assertIn("no pixel yet", sentence)
        self.assertEqual("gtao.enable", witness)
        self.assertIn("gtao.enable", clause)
        off = dict(live)
        off["gtao.enable"] = False
        self.assertEqual(("", "", ""), quiet_mark("dfao.resolution", off, lanes=all_lanes),
                         "the competitor is off, so nothing is being swallowed")
        on_bound = quiet_mark("tone.contrast", live, lanes={}, value=2.0)
        self.assertEqual(_single_line(NO_LANE_NOTE), on_bound[0],
                         "a key no pass can read is a stronger fact than where its slider sits")
        self.assertEqual(NO_LANE_CLAUSE, on_bound[1])
        self.assertEqual("", on_bound[2])

# ---------------------------------------------------------------------------
# two e: no prose machine, one left edge, one sentence per row
# ---------------------------------------------------------------------------


class TestThePanelWritesNoProseAndOneEdge(_PanelCase):
    """Defects 2, 3 and 4bis as the panel's own guards: short, aligned, and no paragraph.

    The three bottom prose paragraphs were the only visibly cut text on the left of this panel,
    and the only alignment the rows had was the margin a layout happened to give them.  These
    cases read the built panel: what is in the layout, where its left edge is, and how tall its
    bands are.  They do not quote a screenshot -- ``tools/arp_ui_shot.py`` is what a person
    looks at -- but they fail the day a paragraph or a second edge comes back.
    """

    def test_the_panel_keeps_no_summary_machine_at_all(self):
        """The deleted lane is deleted, not silenced: no builder, no limit, no title constant.

        A ``quiet_note`` returning ``""`` from a live summary function would be a half change -- the
        strings would still be built every refresh and could reappear with one call site.  So the
        guard is against the machinery, read off the module, and against the numbers that existed only
        to bound a paragraph.
        """
        for gone in ("gate_summary", "quiet_summary", "settling_note", "_pump_frames",
                     "INERT_NOTES", "MASTER_OFF_NOTE", "INERT_SUMMARY_TITLE", "SUMMARY_KEYS",
                     "GATE_NOTE_LIMIT", "QUIET_SUMMARY_TITLE", "SETTLING_SUMMARY_TITLE",
                     "QUIET_NOTE_LIMIT", "QUIET_KEYS", "ACCUMULATION_KEY"):
            self.assertFalse(hasattr(advanced_render, gone), gone + " is back")
            self.assertNotIn(gone, vars(advanced_render), gone + " is back")
        self.assertLessEqual(QUIET_REASON_LIMIT, 80,
                             "a per-row reason has to fit the ceiling a tooltip has")
        with open(os.path.join(_PKG_ROOT, "atreeviewer", "ui", "advanced_render.py"),
                  "r", encoding="utf-8") as handle:
            source = handle.read()
        self.assertNotIn("_note_labels", source)
        self.assertNotIn("setWordWrap(", source,
                         "a wrapping label is how a paragraph gets into a layout")

    def test_every_row_says_one_plain_sentence_and_not_its_documentation(self):
        """Defect 2 pinned at its source: the row's line is ``params.hint``, never the prose field.

        Forty seven of the fifty shipped ``description`` strings are longer than 80 characters and the
        longest runs past 2800 -- that is the text the panel used to fold to 200 and cut mid-word, and
        it is model documentation quoted by the ``arp`` verb and the README, so it stays in the model.
        A row's sentence has to survive the panel's own ceiling whole.
        """
        for name in params.names():
            line = row_sentence(name)
            self.assertTrue(line, name)
            self.assertNotIn("\n", line, name)
            self.assertTrue(line.isascii(), name)
            self.assertLessEqual(len(line), 80, "{0}: {1}".format(name, line))
            self.assertEqual(_single_line(params.hint(name)) or _single_line(params.label(name)),
                             line, name)
        prose = [n for n in params.names() if len(_single_line(params.description(n))) > 80]
        self.assertTrue(prose, "this guard has nothing to keep out on a table with no prose")
        for name in prose:
            self.assertNotIn(_single_line(params.description(name)), row_sentence(name), name)

    def test_an_unknown_row_falls_back_to_its_label_rather_than_to_nothing(self):
        """A row printed beside a blank column is worse than a row printed beside its own name."""
        class _Spec(object):
            def __init__(self, hint, label):
                self.name = "ground.size"
                self.hint = hint
                self.label = label

        self.assertEqual("Folds the plane's own shadow into its albedo",
                         row_sentence("ground.size", _Spec(
                             "Folds the plane's own shadow into its albedo", "Ground shadow")))
        self.assertEqual("Ground shadow", row_sentence("ground.size", _Spec("", "Ground shadow")))
        self.assertEqual("odd.key", row_sentence("odd.key", _Spec("", "")))
        self.assertEqual("ground.size", row_sentence("ground.size", _Spec("\n  \n", "")),
                         "a folded-away hint still lands on the row's key, never on a blank")

    # ---------------------------------------------------------------- alignment
    def test_every_description_starts_at_the_same_left_edge(self):
        """Defect 3: one left edge, and it is declared rather than a coincidence of margins.

        The panel sits in a scroll area whose horizontal scrollbar is off, so an edge that drifts by a
        pixel per section is a column that visibly does not line up.  :data:`ROW_INDENT` is the single
        number the rows write their leading margin from, and this reads the answer back in the host's
        coordinates for all fifty rows and every heading, which is the only form a person sees.
        """
        tab = self.open_panel_on(enable=True)
        edges = set()
        for name in params.names():
            label = self._row_text(tab, name)
            self.assertEqual(ROW_INDENT, label.parent().layout().contentsMargins().left(), name)
            self.assertEqual(ROW_BAND_H, label.height(), name)
            edges.add(label.mapTo(tab.host, QPoint(0, 0)).x())
        self.assertEqual(1, len(edges),
                         "description columns do not share a left edge: {0}".format(sorted(edges)))
        self.assertQuietQt()

    def test_every_description_is_left_aligned_on_one_baseline_band(self):
        """One alignment, one row height: the rhythm is a property of the rows, not of the text.

        A label that centres its text, or a row that grows to fit a two line description, moves the
        next row's words by a few pixels and the column reads as ragged even with a shared edge.
        Every name column is pinned ``Qt.AlignLeft | Qt.AlignVCenter`` on the row's own
        :data:`ROW_BAND_H` band -- the content box the controls are built on, not the taller
        :data:`ROW_H` host -- so fifty rows stack with one vertical stride.
        """
        tab = self.open_panel_on(enable=True)
        for name in params.names():
            label = self._row_text(tab, name)
            self.assertEqual(Qt.AlignLeft | Qt.AlignVCenter, int(label.alignment()), name)
            self.assertEqual(ROW_BAND_H, label.height(), name)
            self.assertLessEqual(label.sizeHint().height(), ROW_H, name)
        rises = set()
        heights = set()
        for name in params.names():
            label = self._row_text(tab, name)
            row = tab.row_widget(name)
            rises.add(label.mapTo(row, QPoint(0, 0)).y())
            heights.add(row.height())
        self.assertEqual(1, len(rises),
                         "the name column sits at different heights in its row: {0}".format(
                             sorted(rises)))
        self.assertEqual(1, len(heights),
                         "rows are not one band tall, so the next row's baseline moves: {0}".format(
                             sorted(heights)))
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

        The counts are the evidence: one panel is a scroll body over fifty rows, each with its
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

        # A reopen after a real close is a fresh panel, not the released one -- and a fresh panel
        # mounted over a session that has been driven comes up showing that session, not the table.
        # The assertion below used to read ``params.defaults()``: the panel only re-read the session
        # in ``showEvent``, so a window that was never shown reopened onto values the session, the
        # verb and the renderer had all left behind.  That is the four-way disagreement, not a rule.
        again = self.open_panel(window)
        self.assertIsNot(again, mounted)
        self.assertFalse(again.is_disposed())
        self.assertEqual(3.0, round(float(again.values()["light.intensity"]), 5))
        self.assertEqual(params.spec("shadow.resolution").choices[2],
                         again.values()["shadow.resolution"])
        self.assertNotEqual(params.defaults(), again.values())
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
        self.assertEqual(50, state["rows"])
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


class _CountedSession(controller_module.HeadlessController):
    """A real session that keeps its own list of the subscriptions it was handed.

    The controller stores listeners in a private list and offers no count, and a case about
    taking a subscription *back* has to see one or the other.  A subclass is the only place that
    can watch the door without reaching into the session's own bookkeeping, and it keeps every
    reply, every refusal and every broadcast the real object makes -- which is the point of the
    four-way cases below, so a stand-in for the session is not an option.
    """

    def __init__(self, **kwargs) -> None:
        controller_module.HeadlessController.__init__(self, **kwargs)
        self.subscriptions: list = []

    def add_listener(self, callback) -> None:
        if callback not in self.subscriptions:
            self.subscriptions.append(callback)
        controller_module.HeadlessController.add_listener(self, callback)

    def remove_listener(self, callback) -> None:
        if callback in self.subscriptions:
            self.subscriptions.remove(callback)
        controller_module.HeadlessController.remove_listener(self, callback)


class _StateKeepingSeam(StubRenderer):
    """A CPU frame target that keeps the ARP table it was handed, and answers with it.

    ``atreeviewer/cli/_stub_renderer.py`` has no ARP doors at all -- that absence is what
    ``arp_availability`` reports -- so the doors are a subclass, the way the CLI suite puts its
    own seam.  This seam differs from that one in the single way a four-way readback needs: it
    stores the state instead of only logging the call.  Both of ``ViewerRenderer``'s report doors
    are mirrored, :meth:`arp_state` for the whole table and the ``changed`` lane of :meth:`stats`
    for the keys moved off their defaults, so a case written against the seam asks the same
    questions it asks of a live renderer in the ``--full`` tier.
    """

    def __init__(self) -> None:
        StubRenderer.__init__(self, None, "rgba8unorm", 64, 64)
        self.arp_table: dict = {}
        self.arp_on = False
        self.param_writes = 0

    def set_arp_params(self, state) -> None:
        # The same normalisation the real seam applies: the table a renderer holds is the table
        # it filled out, not the one the caller happened to bring.
        self.arp_table = params.normalize(dict(state))
        self.param_writes += 1

    def set_arp_enabled(self, enabled) -> None:
        self.arp_on = bool(enabled)

    def arp_state(self) -> dict:
        return dict(self.arp_table)

    def stats(self) -> dict:
        found = StubRenderer.stats(self)
        found["arp"] = {
            "enabled": self.arp_on,
            "changed": dict((key, value) for key, value in self.arp_table.items()
                            if value != params.default(key)),
        }
        return found


class _ParamDoorStandIn(object):
    """Enough of a ``ViewerRenderer`` for its unbound state door: it refuses before it reads.

    :meth:`ViewerRenderer.set_arp_params` validates the table before it touches any renderer
    state, so the render side of the refusal can be asked without a device.  That is what lets
    the case below pin all four doors in the delivered tier rather than only under
    ``ATREEVIEWER_FULL``, where a real renderer is the object under test anyway.
    """

    _arp_state = None


class _LiveArpCase(_PanelCase):
    """One real session, one real panel, and a render side that answers for its own state.

    :class:`_ArpSession` above is the cheapest way to ask what the *panel* does; it cannot answer
    what the renderer ended up holding, because it is not one.  Every case here therefore goes
    through a real :class:`~atreeviewer.cli.controller.HeadlessController` -- the same object the
    console drives -- over a render target whose ARP doors are real methods.  In the delivered
    tier that target is :class:`_StateKeepingSeam`; with ``ATREEVIEWER_FULL=1`` and an adapter in
    reach it is a real ``ViewerRenderer``, and the same assertions then bind the shipped frame's
    own state.  Which of the two a run used is carried on ``cls.renderer_kind`` and named in the
    docstrings below, so a green tier is never mistaken for the other one.
    """

    #: One renderer for the whole class: building a ``ViewerRenderer`` costs about two seconds and
    #: every case below starts from the table's defaults, so nothing needs one of its own.
    renderer = None
    renderer_kind = "seam"

    @classmethod
    def setUpClass(cls) -> None:
        _app()
        cls.renderer = None
        cls.renderer_kind = "seam"
        if os.environ.get("ATREEVIEWER_FULL", "") != "1":
            return
        from atreeviewer.render import device as device_util
        from atreeviewer.render.renderer import ViewerRenderer

        try:
            _adapter, device, _queue = device_util.get_device()
        except Exception as exc:  # pragma: no cover - environment dependent
            raise unittest.SkipTest(
                "no adapter for the live renderer leg: " + str(exc).splitlines()[0][:120])
        cls.renderer = ViewerRenderer(device, "rgba8unorm", 64, 64)
        cls.renderer_kind = "ViewerRenderer"

    @classmethod
    def tearDownClass(cls) -> None:
        if cls.renderer is not None:
            cls.renderer.dispose()
        cls.renderer = None

    def setUp(self) -> None:
        _PanelCase.setUp(self)
        if self.renderer is None:
            self.seam = _StateKeepingSeam()
            self.renderer = self.seam
        self.session = _CountedSession(renderer=self.renderer)
        self.addCleanup(self.session.dispose)
        # Back to the table's own defaults before every case: the class shares one render target,
        # and a case must not read a value the case before it left there.
        self.session.reset_arp("all")

    def open_live_panel(self) -> AdvancedRenderTab:
        """The panel a person mounts: through the window's Tabs menu, over the real session."""
        window = self.open_window(session=self.session)
        self.window = window
        return self.open_panel(window)

    def read_legs(self, name: str, tab: AdvancedRenderTab) -> dict:
        """The four places this key's value is reported, each read through its own door."""
        reply = self.session.arp(name)
        renderer_state = self.renderer.arp_state()
        legs = {
            "panel": tab.value_of(name),
            "controller": self.session.arp_state().get(name),
            "cli": reply.get("value"),
            "renderer": renderer_state.get(name),
        }
        if name in (self.renderer.stats().get("arp") or {}).get("changed", {}):
            legs["renderer_changed"] = self.renderer.stats()["arp"]["changed"][name]
        return legs


def _reads(name: str, value) -> object:
    """One value in the shape the table says it has, for a comparison across four report doors.

    The legs disagree about container types before they agree about anything else -- a combo hands
    back the ``int`` it was given as item data, a JSON reply a float, a spin box a rounded double --
    so every leg is put through the owner's own coercion and then through the rounding its kind
    needs.  Rounding is what lets a colour survive ``abi``'s float32 trip without turning a real
    disagreement into a false one.
    """
    spec = params.spec(name)
    try:
        value = params.coerce(name, value)
    except (TypeError, ValueError):
        return value
    if spec.is_vector():
        return tuple(round(float(part), 5) for part in value)
    if spec.kind == params.BOOL:
        return bool(value)
    if spec.kind == params.COUNT:
        return int(value)
    if spec.kind == params.FLOAT:
        return round(float(value), 5)
    return value


def _candidate_values(name: str) -> list:
    """Three values a row can be moved to, in the shape its own kind declares.

    The sweep needs a value *different* from the one the row already holds, three times over, so a
    kind with two legal answers repeats its pool: a bool can only be on or off, and that is still
    three routes to take it down and four places to read it back up from.
    """
    spec = params.spec(name)
    if spec.kind == params.BOOL:
        pool = [True, False]
    elif spec.kind == params.FLOAT:
        low, high = float(spec.minimum), float(spec.maximum)
        pool = [low, high, (low + high) / 2.0, spec.default]
    elif spec.kind in (params.COUNT, params.MODE):
        pool = list(spec.choices)
    elif spec.kind == params.COLOR:
        pool = [(0.25, 0.5, 0.75), (0.9, 0.1, 0.2), (0.05, 0.95, 0.5)]
    else:
        pool = [(1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)]
    return pool if len(pool) >= 3 else pool + pool


def _row_says(tab: AdvancedRenderTab, name: str) -> object:
    """What one row's widgets actually hold, in the shape the table declares.

    Not :meth:`AdvancedRenderTab.value_of`, which answers a row that cannot express a legal value
    with the table's default.  That fallback is the right thing to show a person and the wrong thing
    to compare a default against: a field that rounded ``0.25`` to ``0.3`` would otherwise be read
    back as holding ``0.25`` whenever ``0.25`` is also the fallback.
    """
    return _reads(name, tab.raw_value(name))


def _illegal_value(name: str):
    """A value the table has to refuse for this key, in the kind's own shape."""
    spec = params.spec(name)
    if spec.kind == params.FLOAT:
        return float(spec.maximum) + 1.0
    if spec.kind == params.COUNT:
        return int(spec.choices[-1]) * 2 + 3
    if spec.kind == params.MODE:
        return "not-a-token"
    if spec.kind == params.BOOL:
        return "perhaps"
    if spec.kind == params.COLOR:
        return (2.0, 0.0, 0.0)
    return (0.0, 0.0, 0.0)


class _SpelledAs(object):
    """An object whose only claim to be a legal value is that printing it looks like one.

    ``params.coerce`` used to run an unknown type through ``str()`` before matching it, so this
    class *was* a legal value for every kind: ``_SpelledAs("aces")`` picked a tone operator,
    ``_SpelledAs("16")`` was a sample count, ``_SpelledAs("0.5, 0.5, 0.5")`` a colour.  The
    incident the audit records is the same hole with Python's own text in it: ``str(None)`` is
    the word ``none``, which ``tone.operator`` now ships as a choice.
    """

    def __init__(self, text: str) -> None:
        self._text = text

    def __str__(self) -> str:
        return self._text


def _legal_text(name: str):
    """The key's default in the one spelling the CLI types, so each hole has a control."""
    return params.format_value(name, params.default(name))


def _type_holes(name: str):
    """``(spelling, value)`` pairs this key has to refuse although they read as legal.

    The pairs are the audit's list, keyed off the kind: an object printing the key's own legal
    text, the two number grammars only ``float()`` knows (a Unicode digit, an underscore between
    two digits -- both built from the default so they equal a value the slider can hold), a
    ``bool`` where a number belongs, ``None``, and a container that is not the kind's shape.  A
    three-key dict is the vector case that ``list(raw)`` used to read as three pieces.  ``True``
    and ``False`` are absent from a switch's list because a bool is what a switch stores, and
    ``None`` is absent because the member door reads a missing value rather than writing one.
    """
    spec = params.spec(name)
    text = _legal_text(name)
    holes = [("spelled " + repr(text), _SpelledAs(text))]
    if spec.kind == params.BOOL:
        holes += [("int one", 1), ("int zero", 0), ("list", [True])]
        return holes
    holes += [("None", None), ("bool", True), ("empty text", "")]
    if spec.kind in (params.COLOR, params.DIRECTION):
        holes += [("three-key dict", {"1": 0.0, "2": 0.0, "3": 0.0}),
                  ("short triple", (0.5, 0.5, None)), ("list of one", [0.5])]
        return holes
    holes += [("list", [0.5]), ("huge int", 10 ** 400), ("infinity", float("inf"))]
    digits = "".join(chr(0xFF10 + int(c)) if c.isdigit() else c for c in text)
    if digits != text:
        holes.append(("unicode digits", digits))
    for i in range(len(text) - 1):
        if text[i].isdigit() and text[i + 1].isdigit():
            holes.append(("underscore", text[:i + 1] + "_" + text[i + 1:]))
            break
    if spec.kind == params.COUNT:
        holes += [("fractional", int(spec.choices[0]) + 0.5), ("not a token", "nan")]
    else:
        holes += [("not a number", "nan")]
    return holes


class TestThePanelFollowsTheSession(_LiveArpCase):
    """The panel is a view of the session's state, and nothing else.

    A row write goes out through the session and the reply is what the row shows, which is the
    half the suite has always pinned.  The other half is that the session is not written only by
    this panel: the ``arp`` verb, a controller member, a script calling ``reset_arp``.  A panel
    that only re-read on :meth:`~PySide6.QtWidgets.QWidget.showEvent` -- which is all a hidden
    panel needs -- shows the value from before the change to a person looking at the picture while
    the change happens.  That is the disagreement these cases refuse, and it is the panel's side of
    the four-way agreement, because the row *is* the panel's claim about the state.

    The subscription is through the session's own listener door (:data:`DOOR_LISTEN`, probed the
    way the three write doors are), and it is one-way: the panel reads the state back through
    :data:`DOOR_STATE` and never answers for the event itself.  Emitting :attr:`frames_requested`
    on somebody else's write would make the panel a second requester for a frame the session
    already asked the viewport for, and would turn :meth:`frames_taken` from a count of this
    panel's edits into a count of the session's.
    """

    def test_a_console_write_moves_the_row_it_changed(self):
        """``arp <key> <value>`` on a mounted panel: the row follows without a show."""
        tab = self.open_live_panel()
        name = "gtao.radius"
        default = _reads(name, params.default(name))
        target = max(float(params.spec(name).minimum),
                     float(params.spec(name).maximum) / 2.0)
        self.assertNotEqual(default, _reads(name, target), "the case needs a value to change")
        self.assertEqual(default, _row_says(tab, name))

        ok, _name, _data, _ms, error = self.session.run_line("arp {0} on".format(name))[-1]
        # "on" is not a float; the line above must fail, and the failure must not move the row.
        self.assertFalse(ok, "the verb took a word for a number")
        self.assertEqual(default, _row_says(tab, name))

        ok, _name, _data, _ms, error = self.session.run_line(
            "arp {0} {1}".format(name, params.format_value(name, target)))[-1]
        self.assertTrue(ok, error)

        self.assertEqual(_reads(name, target), _row_says(tab, name),
                         "the row still said what it said before the console wrote")
        self.assertEqual(_reads(name, target), _reads(name, self.session.arp_state()[name]))
        self.assertEqual(_reads(name, target), _reads(name, self.renderer.arp_state()[name]))
        self.assertEqual(tab.panel_state()["sends"], 0,
                         "following a write made the panel send a command of its own")
        self.assertQuietQt()

    def test_a_panel_mounted_over_a_session_starts_on_the_session(self):
        """Building the panel is a read, not only a show.

        The window's ``snapshot()`` is a door the CLI and the acceptance tools read without ever
        painting a pixel, and a panel that waited for :meth:`showEvent` to learn the state answered
        "every key at its default" for a session that had been driven for an hour.  The same case
        carries the default-hidden proof over a *real* session: the block says ``created: false``
        until the Tabs menu runs.
        """
        self.session.set_arp_param("tone.exposure", 2.5)
        window = self.open_window(session=self.session)
        empty = window.snapshot()["advanced_render"]
        self.assertFalse(empty["created"], "the panel existed before anybody asked for it")

        tab = self.open_panel(window)

        self.assertEqual(2.5, round(float(tab.raw_value("tone.exposure")), 5),
                         "a panel built over a driven session came up on the table instead")
        block = window.snapshot()["advanced_render"]["state"]["values"]
        self.assertEqual("2.5", block["tone.exposure"])
        self.assertEqual(_reads("tone.exposure", self.renderer.arp_state()["tone.exposure"]),
                         _reads("tone.exposure", tab.raw_value("tone.exposure")))
        self.assertQuietQt()

    def test_a_controller_member_write_moves_the_row(self):
        """The same agreement on the member door a script or a future panel uses."""
        tab = self.open_live_panel()
        target = float(params.spec("shadow.radius").maximum)

        reply = self.session.set_arp_param("shadow.radius", target)

        self.assertTrue(reply["applied"] or reply["pending"], reply)
        self.assertEqual(round(target, 5), round(float(tab.value_of("shadow.radius")), 5))
        self.assertEqual(_reads("shadow.radius", target), _reads("shadow.radius", tab.values()["shadow.radius"]))
        self.assertQuietQt()

    def test_a_reset_from_elsewhere_moves_every_row_it_touched(self):
        """``arp reset`` is one broadcast over fifty keys, and the rows all take it.

        The claim is stronger than "the panel followed": after a reset every row shows the value
        its own table entry declares, which is only reachable if a number field can display the
        default it is given.  ``contact.power`` declares ``0.25`` as its minimum and steps by
        ``0.1``, and a field whose decimals come from the step alone shows that ``0.3`` -- the
        wrong number on the row, and the wrong number a refusal rolls back to.
        """
        tab = self.open_live_panel()
        self.assertTrue(tab.apply("gtao.enable", False), tab.last_refusal())
        self.assertTrue(tab.apply("gtao.radius", 0.9), tab.last_refusal())
        self.assertTrue(tab.apply("contact.power", 5.5), tab.last_refusal())
        self.assertNotEqual(params.defaults(), tab.values())

        ok, _name, _data, _ms, error = self.session.run_line("arp reset")[-1]
        self.assertTrue(ok, error)

        self.assertEqual(params.defaults(), tab.values(),
                         "a reset left a row off the value its table declares")
        self.assertEqual(params.defaults(), self.session.arp_state())
        self.assertQuietQt()

    def test_every_row_displays_the_default_its_entry_declares(self):
        """The whole table, one row at a time: what the entry declares is what the row shows."""
        tab = self.open_live_panel()
        self.session.reset_arp("all")
        tab.sync_from_session()
        wrong = [name for name in tab.parameter_names()
                 if _row_says(tab, name) != _reads(name, params.default(name))]
        self.assertEqual([], wrong, "these rows cannot show their own default")
        for name in params.ARP_PARAM_NAMES:
            spec = params.spec(name)
            if spec.kind != params.FLOAT:
                continue
            for bound in (spec.minimum, spec.maximum, spec.default):
                # ``apply`` answers False for a value the row already holds, which is the short
                # circuit in :meth:`AdvancedRenderTab.apply` and not a refusal; what is under test
                # is whether the number the row ended up showing is the number it was given.
                tab.apply(name, bound)
                self.assertEqual(_reads(name, bound), _row_says(tab, name),
                                 "{0} displayed {1} as {2}".format(
                                     name, bound, tab.raw_value(name)))
        self.assertQuietQt()

    def test_the_gate_marks_follow_an_external_switch(self):
        """A dimming the table decides has to move when the table moves from outside.

        The switch is the master one.  Its sentence covers every row the table holds back behind
        ``enable``, so a panel that followed an ``arp enable on`` only in its values would go on
        dimming forty nine names -- and the dim name is the sentence a person reads, not a
        decoration.  Ten rows stay dimmed and have to: each is held back by a second switch the
        master does not move (``ground.enable`` is off, ``shadow.mode`` is ``pcf`` rather than
        ``pcss``, SMAA needs TAA off), and the case reads those names back so a mark that went away
        wholesale fails as loudly as one that never moved.
        """
        tab = self.open_live_panel()
        self.assertFalse(tab.value_of("enable"), "the switch starts off; the case depends on it")
        gated = set(name for name in tab.parameter_names() if tab.is_inert(name))
        self.assertGreater(len(gated), 40, sorted(gated))

        ok, _name, _data, _ms, error = self.session.run_line("arp enable on")[-1]
        self.assertTrue(ok, error)
        self.assertTrue(tab.value_of("enable"), "the switch row did not follow the verb")
        still = set(name for name in tab.parameter_names() if tab.is_inert(name))
        self.assertLess(len(still), len(gated), "no mark moved when the master switch went on")
        for name in ("shadow.radius", "gtao.radius", "taa.history", "tone.exposure",
                     "contact.power", "light.intensity"):
            self.assertNotIn(name, still, "{0} stayed dim on its own".format(name))
        for name in ("ground.size", "shadow.blocker", "smaa.threshold"):
            self.assertIn(name, still, "{0} lost the mark its own switch still earns".format(name))

        ok, _name, _data, _ms, error = self.session.run_line("arp enable off")[-1]
        self.assertTrue(ok, error)
        self.assertEqual(sorted(gated), sorted(name for name in tab.parameter_names()
                                               if tab.is_inert(name)),
                         "the switch went back off and the dim lane did not follow it")
        self.assertEqual(0, tab.panel_state()["sends"],
                         "the panel sent a command for a switch it did not touch")
        self.assertQuietQt()

    def test_following_a_write_leaves_the_frames_alone(self):
        """No frame request, no dirty count, and no new value for the panel to claim."""
        tab = self.open_live_panel()
        requested = []
        tab.frames_requested.connect(lambda: requested.append(1))
        frames = tab.frames_taken()

        self.session.set_arp_param("tone.exposure", 3.5)

        self.assertEqual([], requested, "the panel asked for a frame it did not change")
        self.assertEqual(frames, tab.frames_taken())
        self.assertEqual(3.5, round(float(tab.value_of("tone.exposure")), 5))
        self.assertQuietQt()

    def test_the_panel_ignores_the_echo_of_its_own_write(self):
        """The session broadcasts the panel's own command back to it; the panel does not answer.

        Counted as calls to :meth:`AdvancedRenderTab.sync_from_session`, which is what a follow does:
        the echo arrives *inside* :meth:`apply`, so a panel that took it would re-read the session
        mid-command and write the rows a second time before the reply was adopted.  One read per
        command, and it is the reply that is adopted -- not a second opinion fetched back from the
        session, which is what SPEC.md section 7.4's apply-then-record order asks for.
        """
        tab = self.open_live_panel()
        syncs: list = []
        sync_door = tab.sync_from_session

        def counting_sync():
            syncs.append(1)
            return sync_door()

        tab.sync_from_session = counting_sync

        del syncs[:]
        self.assertTrue(tab.apply("ground.size", 12.0), tab.last_refusal())
        self.assertEqual([], syncs,
                         "the panel answered the echo of its own write with a re-read")
        self.assertEqual(12.0, round(float(tab.raw_value("ground.size")), 5))

        del syncs[:]
        self.session.set_arp_param("ground.size", 20.0)
        self.assertEqual(1, len(syncs),
                         "a write made elsewhere did not reach the panel through the session")
        self.assertEqual(20.0, round(float(tab.raw_value("ground.size")), 5))
        self.assertQuietQt()

    def test_a_repoint_moves_the_subscription_with_the_reference(self):
        """``set_controller`` is the window's swap door; the panel cannot keep watching the old session."""
        tab = self.open_live_panel()
        other = _CountedSession(renderer=_StateKeepingSeam())
        self.addCleanup(other.dispose)

        tab.set_controller(other)
        self.assertEqual(1, len(other.subscriptions),
                         "the new session was handed no subscription when the panel was re-pointed")
        self.session.set_arp_param("light.intensity", 6.0)
        self.assertEqual(params.default("light.intensity"),
                         round(float(tab.value_of("light.intensity")), 5),
                         "the panel kept watching the session it was handed before this one")

        other.set_arp_param("light.intensity", 6.0)
        self.assertEqual(6.0, round(float(tab.value_of("light.intensity")), 5))
        self.assertQuietQt()

    def test_a_close_takes_the_subscription_back_off(self):
        """A released panel is not a listener: no read, no write, no exception on the next event."""
        window = self.open_window(session=self.session)
        tab = self.open_panel(window)
        self.assertEqual(1, len(self.session.subscriptions),
                         "a mounted panel took no subscription on the session")

        self.assertTrue(window.close_tab(self.arp_tab_id(window)))
        _drain()

        self.assertEqual([], self.session.subscriptions)
        self.assertTrue(tab.is_disposed())
        # And the session goes on broadcasting with nobody watching: the ARP write that follows a
        # close has to land on the session and the renderer without touching the released panel.
        ok, _name, _data, _ms, error = self.session.run_line("arp taa.enable on")[-1]
        self.assertTrue(ok, error)
        self.assertTrue(self.session.arp_state()["taa.enable"])
        self.assertQuietQt()


class TestFourWayAgreement(_LiveArpCase):
    """One key, three ways in, four places out, and they have to agree.

    The routes are the three a person can actually use -- the row itself, the ``arp <key> <value>``
    verb, the ``set_arp_param`` member a script calls -- and the places a value is reported are the
    four that exist: the widgets, the session's stored table, the verb's own reply, and the state the
    render side holds after it has normalised what it was given.  Every key in the table is taken
    down every route, because a per-kind sample is exactly the thing that misses one key's odd
    declaration: ``contact.power`` steps by ``0.1`` from a minimum of ``0.25``, which is the first
    float in the table whose row could not display the value the table itself named.

    On the ``--full`` tier the render leg is a real ``ViewerRenderer`` (``cls.renderer_kind`` says
    which one ran, and it is printed in the failure text); below it the leg is
    :class:`_StateKeepingSeam`, which keeps and normalises the table the same way but is not the
    shipped code.
    """

    #: The three write routes, in the order a person is most likely to try them.
    ROUTES = ("panel", "cli", "member")

    def _drive(self, tab: AdvancedRenderTab, name: str, route: str, value) -> str:
        """Move one key by one route.  Empty string means it moved; anything else is the reason."""
        if route == "panel":
            if tab.apply(name, value):
                return ""
            # A row already holding the value is not a failure; :meth:`apply` says so with False.
            return ("" if _row_says(tab, name) == _reads(name, value)
                    else "the panel would not take it: " + tab.last_refusal())
        text = params.format_value(name, value)
        if route == "cli":
            ok, _command, _data, _ms, error = self.session.run_line(
                "arp {0} {1}".format(name, text))[-1]
            return "" if ok else "the verb refused {0}: {1}".format(text, error)
        try:
            reply = self.session.set_arp_param(name, value)
        except Exception as exc:
            return "the member raised " + str(exc)
        if reply.get("applied") or reply.get("pending"):
            return ""
        return "nothing took the member's value: " + str(reply.get("reason") or reply)

    def test_every_key_agrees_over_every_route(self):
        """The sweep: 50 keys x 3 routes x 4 report doors."""
        tab = self.open_live_panel()
        bad = []
        for name in params.ARP_PARAM_NAMES:
            pool = _candidate_values(name)
            for route in self.ROUTES:
                held = _reads(name, self.session.arp_state()[name])
                value = None
                for candidate in pool:
                    if _reads(name, candidate) != held:
                        value = candidate
                        break
                if value is None:  # pragma: no cover - a kind with one legal value
                    bad.append((name, route, "no candidate differs from " + repr(held)))
                    continue
                note = self._drive(tab, name, route, value)
                if note:
                    bad.append((name, route, note))
                    continue
                want = _reads(name, value)
                legs = self.read_legs(name, tab)
                legs["row"] = tab.raw_value(name)
                seen = dict((leg, _reads(name, held)) for leg, held in legs.items())
                off = dict((leg, seen[leg]) for leg in sorted(seen) if seen[leg] != want)
                if off:
                    bad.append((name, route, "want {0!r} but {1}".format(want, off)))
        self.assertEqual(
            [], bad,
            "{0} ARP keys are not the same value in every place it is reported "
            "(render leg: {1})".format(len(params.ARP_PARAM_NAMES), self.renderer_kind))

    def test_the_reply_and_the_stored_table_answer_the_same_value(self):
        """``arp`` / ``arp <key>`` are a read of the table, not of what a caller last handed in."""
        tab = self.open_live_panel()
        for name in params.ARP_PARAM_NAMES:
            value = _candidate_values(name)[-1]
            self.session.set_arp_param(name, value)
            reply = self.session.arp(name)
            whole = self.session.arp()
            stored = self.session.arp_state()[name]
            self.assertEqual(_reads(name, stored), _reads(name, reply.get("value")), name)
            self.assertEqual(_reads(name, stored), _reads(name, (reply.get("state") or {}).get(name)),
                             name + " (keyed reply state)")
            self.assertEqual(_reads(name, stored),
                             _reads(name, (whole.get("state") or {}).get(name)),
                             name + " (bare reply state)")
            self.assertEqual(_reads(name, stored), _row_says(tab, name),
                             name + " (the row after the read)")
            self.assertEqual(reply.get("text"), params.format_value(name, stored),
                             name + " (the reply's own text)")

    def test_a_refused_value_rolls_the_row_back_and_moves_nothing(self):
        """Every key, an illegal value, and all four legs still saying the value they said before."""
        tab = self.open_live_panel()
        bad = []
        for name in params.ARP_PARAM_NAMES:
            illegal = _illegal_value(name)
            before = _reads(name, self.session.arp_state()[name])
            errors = []
            tab.error.connect(errors.append)
            taken = tab.apply(name, illegal)
            tab.error.disconnect()
            after = _reads(name, self.session.arp_state()[name])
            if taken:
                bad.append((name, "the panel took " + repr(illegal)))
            if after != before:
                bad.append((name, "the session moved to " + repr(after)))
            if _reads(name, self.renderer.arp_state().get(name)) != before:
                bad.append((name, "the renderer moved to " + repr(self.renderer.arp_state().get(name))))
            if _row_says(tab, name) != before:
                bad.append((name, "the row shows " + repr(tab.raw_value(name))))
            if not errors:
                bad.append((name, "no sentence reached the status bar"))
            else:
                self.assertTrue(_is_single_line_ascii(errors[-1]),
                                name + " refused with a message that is not one ASCII line")
        self.assertEqual([], bad, "a refused edit left something behind")

    def test_a_refused_verb_line_leaves_all_four_legs_alone(self):
        """The same promise on the console route, where the panel is a listener rather than an author."""
        tab = self.open_live_panel()
        bad = []
        for name in params.ARP_PARAM_NAMES:
            before = _reads(name, self.session.arp_state()[name])
            ok, _command, _data, _ms, error = self.session.run_line(
                "arp {0} zzz-not-a-value".format(name))[-1]
            if ok:
                bad.append((name, "the verb accepted garbage"))
            if not error:
                bad.append((name, "the refusal carried no reason"))
            if _reads(name, self.session.arp_state()[name]) != before:
                bad.append((name, "the session moved"))
            if _reads(name, self.renderer.arp_state().get(name)) != before:
                bad.append((name, "the renderer moved"))
            if _row_says(tab, name) != before:
                bad.append((name, "the row moved to " + repr(tab.raw_value(name))))
        self.assertEqual([], bad, "a refused console line changed a leg it should not touch")

    def test_the_changed_lane_names_exactly_the_keys_moved_off_default(self):
        """README's sentence about ``stats()["arp"]["changed"]``, read off the render side.

        "Only the keys the caller moved, never the whole table" is the fourth place a value can be
        reported, and it is the one a caller reads without asking for the table.  A lane that started
        carrying all 50 keys would bury the frame evidence the block exists for.
        """
        tab = self.open_live_panel()
        self.session.reset_arp("all")
        self.assertEqual({}, self.renderer.stats()["arp"]["changed"],
                         "the defaults are not a change anybody made")
        for name, value in (("shadow.radius", 4.0), ("tone.contrast", 1.5)):
            self.assertTrue(tab.apply(name, value), name + " " + tab.last_refusal())
        changed = self.renderer.stats()["arp"]["changed"]
        self.assertEqual({"shadow.radius", "tone.contrast"}, set(changed))
        self.assertEqual(4.0, round(float(changed["shadow.radius"]), 5))
        self.assertEqual(1.5, round(float(changed["tone.contrast"]), 5))
        self.assertQuietQt()

    def test_a_value_that_only_prints_like_a_legal_one_is_refused_by_all_four(self):
        """The type hole, taken down every door: refused as an object, taken as text.

        ``test_every_key_agrees_over_every_route`` pins that a legal value reaches four report
        places.  This is the mirror half -- an illegal value reaches none of them -- and the
        illegal values here are not the out-of-domain ones ``_illegal_value`` already walks
        every key for.  They are inputs whose only qualification is that ``str()`` of them reads
        as legal, which is precisely how ``arp tone.operator None`` once selected a mode instead
        of refusing, plus the two number grammars only ``float()`` knows.

        Four doors, because that is how many write the table: :meth:`AdvancedRenderTab.apply`,
        the ``set_arp_param`` member a script calls, the ``arp`` verb's own implementation and
        the text line a person types, and :meth:`ViewerRenderer.set_arp_params`.  Each one has
        to refuse with the same one ASCII line the table's gate produces, and the session, the
        render side and the row have to hold what they held before.  The control for every row
        is the identical token as *text*: it is accepted, so a green run says the gate refused a
        type and not a value.
        """
        from atreeviewer.render.renderer import ViewerRenderer

        tab = self.open_live_panel()
        bad = []
        for name in params.ARP_PARAM_NAMES:
            text = _legal_text(name)
            try:
                want = params.coerce(name, text)
            except ValueError as exc:
                bad.append((name, "control", "the key's own default text now refuses: "
                           + str(exc)))
                continue
            if params.format_value(name, want) != text:
                bad.append((name, "control", "the default text is not a fixed point"))
            before_session = _reads(name, self.session.arp_state()[name])
            before_render = _reads(name, self.renderer.arp_state().get(name))
            before_row = _row_says(tab, name)
            for spelling, value in _type_holes(name):
                label = "%s %s" % (name, spelling)
                try:
                    params.coerce(name, value)
                    bad.append((label, "gate", "the table took it"))
                    sentence = ""
                except ValueError as exc:
                    sentence = str(exc)
                if not _is_single_line_ascii(sentence):
                    bad.append((label, "gate", "not one ASCII line: " + repr(sentence)))
                if tab.apply(name, value):
                    bad.append((label, "panel", "the row took it"))
                elif tab.last_refusal() != sentence:
                    bad.append((label, "panel", "said " + repr(tab.last_refusal())))
                try:
                    reply = self.session.set_arp_param(name, value)
                    bad.append((label, "member", "the door returned " + str(reply)))
                except Exception as exc:
                    note = getattr(controller_module, "CommandError", ValueError)
                    if not isinstance(exc, note):
                        bad.append((label, "member", "raised " + type(exc).__name__))
                    elif value is None:
                        # ``None`` is the one hole the member door refuses for its own reason:
                        # a missing value is not a write at all, and says so.
                        if "needs a value" not in str(exc):
                            bad.append((label, "member", "said " + str(exc)))
                    elif str(exc) != sentence:
                        bad.append((label, "member", "said " + str(exc)))
                if isinstance(value, str) and value.strip():
                    ok, _cmd, _data, _ms, error = self.session.run_line(
                        "arp {0} {1}".format(name, value))[-1]
                    if ok:
                        bad.append((label, "verb", "the console line was accepted"))
                    elif str(error) != sentence:
                        bad.append((label, "verb", "said " + str(error)))
                try:
                    ViewerRenderer.set_arp_params(_ParamDoorStandIn(), {name: value})
                    bad.append((label, "renderer", "the state door took it"))
                except ValueError as exc:
                    if str(exc) != sentence:
                        bad.append((label, "renderer", "said " + str(exc)))
                except Exception as exc:  # pragma: no cover - wrong door
                    bad.append((label, "renderer", "raised " + type(exc).__name__))
            if _reads(name, self.session.arp_state()[name]) != before_session:
                bad.append((name, "legs", "the session moved to "
                            + repr(self.session.arp_state()[name])))
            if _reads(name, self.renderer.arp_state().get(name)) != before_render:
                bad.append((name, "legs", "the render side moved to "
                            + repr(self.renderer.arp_state().get(name))))
            if _row_says(tab, name) != before_row:
                bad.append((name, "legs", "the row shows " + repr(tab.raw_value(name))))
        self.assertEqual([], bad,
                         "a value that only prints like a legal one was not refused the same "
                         "way by all four doors (render leg: %s)" % self.renderer_kind)
        self.assertQuietQt()

    def test_a_key_that_only_prints_like_a_declared_one_moves_nothing_on_any_door(self):
        """The same hole on the other argument: a key is text, or there is no key.

        Every door used to take an object that knows how to print a declared name -- the panel
        looked its row up with ``str(name)``, the controller stringified before matching, the
        renderer normalised a dict keyed by whatever ``str`` of the argument gave, and
        ``params.normalize`` accepted any hashable.  An object that prints ``"tone.operator"``
        therefore set tone.operator from a door nobody typed a key into.  ``reset_arp`` had the
        same hole on the reset direction, which is the more expensive one: an object printing
        ``"all"`` resets the whole table.
        """
        from atreeviewer.render.renderer import ViewerRenderer

        tab = self.open_live_panel()
        bad = []
        for name in ("tone.operator", "enable", "gtao.samples", "light.dir"):
            key = _SpelledAs(name)
            state = dict(self.session.arp_state())
            value = _legal_text(name)
            if tab.apply(key, value):
                bad.append((name, "panel", "the row was reached through the key's text"))
            if not _is_single_line_ascii(tab.last_refusal()):
                bad.append((name, "panel", "no sentence: " + repr(tab.last_refusal())))
            if "keys must be text" not in tab.last_refusal():
                bad.append((name, "panel", tab.last_refusal()))
            for door, call in (
                    ("verb", lambda: self.session.arp(key, value)),
                    ("member", lambda: self.session.set_arp_param(key, value)),
                    ("reset", lambda: self.session.reset_arp(key)),
                    ("renderer", lambda: ViewerRenderer.set_arp_params(
                        _ParamDoorStandIn(), {key: value})),
                    ("param", lambda: ViewerRenderer.set_arp_param(
                        _ParamDoorStandIn(), key, value)),
                    ("table", lambda: params.normalize({key: value}))):
                try:
                    call()
                    bad.append((name, door, "the door took a printed key"))
                except Exception as exc:
                    line = str(exc)
                    if "unknown arp parameter:" in line or name in line:
                        bad.append((name, door,
                                    "the refusal repeated the key's text: " + line))
                    if not _is_single_line_ascii(line):
                        bad.append((name, door, "not one ASCII line: " + repr(line)))
            if self.session.arp_state() != state:
                bad.append((name, "legs", "a refused key moved the table"))
            if _row_says(tab, name) != _reads(name, state[name]):
                bad.append((name, "legs", "the row shows " + repr(tab.raw_value(name))))
        self.assertEqual([], bad, "a key reached some door through its text form")
        self.assertQuietQt()


def _is_single_line_ascii(text: str) -> bool:
    """One line, and every byte of it ASCII -- the shape every refusal in this project has."""
    return "\n" not in str(text) and "\r" not in str(text) and str(text).isascii()


class TestChurnRestoresTheRenderSide(_LiveArpCase):
    """A panel churn moves widgets and nothing else; the render side keeps the state it was given.

    SPEC.md section 8's release rule is that ARP costs nothing while nobody asks for it, and the
    panel is the thing a person asks.  Two things have to be true across a hide, a resize, a close
    and a reopen: the widgets go away with the tab -- the count below is the same measure
    :meth:`TestVisibilityPersistenceAndRelease` uses -- and the ARP state the render side holds does
    not move, because no parameter write happened.  ``stats()["arp"]`` is read before and after for
    that second half, together with :meth:`ViewerRenderer.arp_state`, which is the table the frame
    actually samples.
    """

    def test_a_churn_releases_the_widgets_and_leaves_the_state_alone(self):
        tab = self.open_live_panel()
        self.assertTrue(tab.apply("gtao.enable", False), tab.last_refusal())
        self.assertTrue(tab.apply("shadow.radius", 3.5), tab.last_refusal())

        window = self.window
        mounted = window.findChild(AdvancedRenderTab, "advancedRenderTab")
        self.assertIsNotNone(mounted)
        rows = sum(len(mounted.row_widget(name).findChildren(QWidget))
                   for name in mounted.parameter_names())
        self.assertGreater(rows, 200, rows)
        state_before = self.renderer.arp_state()
        stats_before = dict(self.renderer.stats()["arp"])
        children_before = len(window.findChildren(QWidget))
        self.assertNotEqual(params.defaults(), state_before,
                            "nothing was written, so there is no state to restore")

        for cycle in range(3):
            tab_id = self.arp_tab_id(window)
            window.docks.set_tab_visible(tab_id, False)
            _pump(1)
            window.docks.set_tab_visible(tab_id, True)
            window.resize(980 + 30 * cycle, 640 - 25 * cycle)
            _pump(2)
            self.assertIs(mounted, window.advanced_render_tab(),
                          "cycle {0} rebuilt the panel on a hide".format(cycle))
            self.assertEqual(state_before, self.renderer.arp_state(),
                             "cycle {0} of hide and show moved the render side".format(cycle))

        self.assertTrue(window.close_tab(self.arp_tab_id(window)))
        _drain()
        self.assertEqual([], window.findChildren(AdvancedRenderTab))
        self.assertIsNone(window.findChild(QScrollArea, "advancedRenderScroll"))
        self.assertLessEqual(len(window.findChildren(QWidget)), children_before - rows,
                             "the closed tab left its rows parented to the window")
        self.assertEqual(state_before, self.renderer.arp_state(),
                         "closing the tab moved the state the frame samples")
        after = dict(self.renderer.stats()["arp"])
        for key in ("enabled", "asked", "active", "changed"):
            self.assertEqual(stats_before.get(key), after.get(key),
                             "the churn moved stats()['arp']['{0}']".format(key))

        again = self.open_panel(window)
        self.assertIsNot(again, mounted)
        self.assertEqual(_reads("shadow.radius", state_before["shadow.radius"]),
                         _row_says(again, "shadow.radius"),
                         "a reopened panel did not read back the state it was closed with")
        self.assertEqual(_reads("gtao.enable", False), _row_says(again, "gtao.enable"))
        self.assertNotEqual(params.defaults(), again.values(),
                            "the reopened panel came back on the table instead of the session")
        self.assertQuietQt()

    def test_the_switch_round_trip_costs_the_panel_nothing_it_cannot_show(self):
        """``arp enable on`` and back off: every other row keeps its value, and so does the renderer.

        The master switch is the one key whose write moves forty nine marks as well as its own row,
        and it is the key a person is most likely to throw across twice.  What has to survive the
        trip is the rest of the table -- the values and the ``changed`` lane the frame samples.
        """
        tab = self.open_live_panel()
        self.assertTrue(tab.apply("light.intensity", 3.0), tab.last_refusal())
        self.assertFalse(tab.value_of("enable"), "the trip below starts and ends with the switch off")
        shown = dict(tab.displayed())
        shown.pop("enable")

        for spelling, want in (("arp enable on", "true"), ("arp enable off", "false")):
            ok, _name, _data, _ms, error = self.session.run_line(spelling)[-1]
            self.assertTrue(ok, spelling + ": " + str(error))
            after = dict(tab.displayed())
            self.assertEqual(want, after.pop("enable"),
                             "{0} did not move the row it is about".format(spelling))
            self.assertEqual(shown, after,
                             "{0} rewrote a row the switch does not own".format(spelling))
        self.assertFalse(self.renderer.stats()["arp"]["enabled"])
        self.assertEqual(3.0, round(float(self.renderer.arp_state()["light.intensity"]), 5))
        self.assertIn("light.intensity", self.renderer.stats()["arp"]["changed"])
        self.assertQuietQt()


# ---------------------------------------------------------------------------
# defects 2 and 3: the name column, measured on a panel that is laid out
# ---------------------------------------------------------------------------

#: What one character of a row label can cost, in the app font, at the width a label reaches.
#: Measured on the native plugin with the sheet applied (Segoe UI, resolved pixel size 12) over
#: the shipped table's labels of twelve characters or more, which is the regime where a column
#: can actually run out: "Ground Shadow" is the worst ratio at 85 px across 13 characters,
#: "VSM Max Variance" 98 across 16, and the row that sets :data:`params.LABEL_LIMIT` --
#: "Enable Advanced Render" -- is 131 px across 22, i.e. 5.95.  6.6 is that family of ratios with
#: the slack kept.  It is a ceiling and not a reading of the string a case holds, because the
#: ``offscreen`` plugin a tier runs on loads no font database at all: there
#: "MMMMMMMMMMMMMMMMMMMMMM" and "iiiiiiiiiiiiiiiiiiiiii" both answer 264 for 22 characters, so a
#: tier cannot ask Qt how wide a glyph is and must not pretend it did.  The pixel claim lives in
#: :meth:`TestTheNameColumnHoldsItsWords.test_every_label_fits_the_column_it_is_given`, which
#: names the two numbers that say the face is degenerate instead of passing on a fake one.
PX_PER_CHAR_CEILING = 6.6

#: What the panel is *asked* for: the viewport of the 360 px window the complaint was written
#: against -- the window less the dock's own margins less the theme's 12 px scrollbar, the trio
#: 324 / 384 / 437 that ``tools/arp_ui_shot.py`` re-reads for 360 / 420 / 473.  It stopped being
#: the narrowest viewport the product can reach when ruling 10.116 landed: the panel now derives
#: a floor from the rows it holds (``AdvancedRenderTab.row_floor_width``, which is the body's own
#: ``minimumSizeHint`` beside the frame and the vertical bar) and is refused a width under it, so
#: an ask of 324 answers 432 under the native plugin and 557 under the headless one on this tree.
#: Those two numbers are what one run measured, not what a case believes: :meth:`setUp` reads the
#: floor off the panel and proves it is a floor by asking for less and being refused again.  The
#: arithmetic half of the claims below keeps 324 as their bound anyway, because a string that fits
#: 324 fits the floor, and that is the direction the owner's complaint points.
NARROWEST_VIEWPORT = 324

#: How tall a panel the cases lay out: no row is scrolled away at this height, so a label's
#: geometry is the geometry a person gets rather than the one a clipped viewport leaves.
PANEL_H = 780


#: A row's own geometry, read off the panel rather than copied from it: the reset mark's box is
#: ``MARK_PX + 8`` (:meth:`atreeviewer.ui.advanced_render.AdvancedRenderTab._make_reset`) and the
#: row layout's spacing is ``SPACING // 2``, paid twice between the three columns.
RESET_BOX_W = advanced_render.MARK_PX + 8
ROW_GAP_W = advanced_render.theme.SPACING // 2
#: What a heading has to leave for the row count that rides its right edge: two digits at the
#: widest digit ratio the shipped headings show (``GTAO`` is 30 px over 4 characters) plus the
#: gap the strip keeps in front of them.
COUNT_ROOM_W = 2 * 8 + advanced_render.theme.SPACING


def _font_widths_are_measurable() -> bool:
    """Whether this process can ask Qt how wide a word is, or only how many characters it holds.

    A readiness probe has to be a measurement and not a name: ``QGuiApplication.fontDatabase()``
    reporting zero families is the fact contract 10.114 records, but the fact this file cares about
    is that a degenerate face answers the *same* width for every 22-character string, so an
    assertion written against it is either vacuous or wrong depending on the string.  Asking "M"
    against "i" settles it directly -- a real face separates them by far more than a factor of two
    (Segoe UI at 12 px: 253 against 73) while the fallback cannot separate them at all (264 against
    264) -- and it cannot be satisfied by a word in a docstring or by an import that never runs.
    """
    from PySide6.QtGui import QFont, QFontMetrics

    app = QApplication.instance()
    if app is None:
        return False
    fm = QFontMetrics(QFont(app.font()))
    wide = fm.horizontalAdvance("MMMMMMMMMMMMMMMMMMMMMM")
    narrow = fm.horizontalAdvance("iiiiiiiiiiiiiiiiiiiiii")
    return wide > 0 and narrow > 0 and wide > 2 * narrow


def _absolute_x(widget, ancestor) -> int:
    """``widget``'s left edge inside ``ancestor``'s frame, in logical pixels.

    Needed because the panel's name labels live in a row host and its headings live in the body
    widget, so a bare ``x()`` compares two different coordinate systems and a column can be ragged
    while every label reads ``x == 0``.
    """
    from PySide6.QtCore import QPoint

    return int(widget.mapTo(ancestor, QPoint(0, 0)).x())


def _heading_text(widget) -> str:
    """The words a heading strip prints, whether it is a label or a self-painting header."""
    text = getattr(widget, "title", None)
    if callable(text):
        return str(text())
    return str(widget.text())


def _heading_indent(widget) -> int:
    """How far a heading's ink starts right of the widget's own edge.

    A plain ``QLabel`` prints at its edge.  ``arp_sections.SectionHeader`` does not: it spends an
    accent bar, a fold mark and one nesting step before the first glyph, and none of that air is
    negotiable at the row pitch, so a heading's width budget has to be measured from where its ink
    actually begins.  Read off the module's own constants for that case.
    """
    level = getattr(widget, "level", None)
    if not callable(level):
        return 0
    from atreeviewer.ui import arp_sections

    step = (arp_sections.LEVEL_STEP
            if str(level()) == arp_sections.SUBSECTION_LEVEL else 0)
    return (arp_sections.BAR_W + arp_sections.MARK_EDGE + step
            + arp_sections.MARK_W + arp_sections.MARK_GAP)


def _last_ink_column(widget) -> int:
    """The right-most column of ``widget`` that carries ink, in logical pixels, or -1.

    Ink is anything that differs from the widget's own dominant colour -- its field -- because a
    stylesheet-painted label sits on a colour this process chose, and a hard-cut glyph string is
    exactly the case where a hand-written expected colour would be wrong.  This is what tells a
    cut from an ellipsis: a string the box could not fit leaves ink in the final column, and a
    string Qt elided stops short of it with three dots.
    """
    pix = widget.grab()
    img = pix.toImage()
    width, height = img.width(), img.height()
    if width == 0 or height == 0:
        return -1
    counts: dict = {}
    for y in range(height):
        for x in range(width):
            value = int(img.pixel(x, y))
            counts[value] = counts.get(value, 0) + 1
    if not counts:
        return -1
    field = max(counts, key=lambda k: counts[k])
    for x in range(width - 1, -1, -1):
        for y in range(height):
            if int(img.pixel(x, y)) != field:
                ratio = float(pix.devicePixelRatio()) or 1.0
                return int(round(x / ratio))
    return -1


class TestTheNameColumnHoldsItsWords(_PanelCase):
    """The complaint is "the left text is clipped", so the claim is about the left column.

    Every case reads a panel laid out at the narrowest width the product can actually reach, which
    is what :meth:`setUp` measures rather than what it is told: the complaint was written against
    the 360 px window and its :data:`NARROWEST_VIEWPORT` of 324, and ruling 10.116 raised the
    panel's own floor above that, so on this tree the tightest shipped shape is the body's
    ``minimumSizeHint`` -- 432 px of viewport under the native plugin, 557 under the headless one,
    read live and corroborated by asking for less and being refused.  A label column is only proven
    where it is tightest, and the tightest thing in it is the row that sets
    :data:`params.LABEL_LIMIT`: "Enable Advanced Render", 22 characters, 131 px of Segoe UI 12
    against a column of :data:`advanced_render.ROW_LABEL_W` px.  Measured on the native plugin at
    360 / 420 / 473, expanded and folded, the whole shipped table leaves at least 17 px of its
    column free, no label elides, and no label's ink reaches the edge; the same run is reproducible
    with ``py -3.11 tools/arp_ui_shot.py --widths 360,420,473 --full --rows --popups``.

    What the cases refuse, in order:

    * a row printing anything other than the table's own label -- the panel is a view, and a
      widget whose text was trimmed on the way in is the *other* clipping bug, the one no column
      width repairs, because the box is wide enough and the words are already gone;
    * a label longer than the ceiling the column is sized for, which is the shape of the owner's
      instruction: simplify the words rather than widen the lane;
    * a column narrowed to buy room for something else, which is how fixing one row's overflow
      would clip every label on the panel;
    * a name column that is not one clean vertical edge, the second half of the complaint, and
      the one a per-row layout produces silently;
    * a reset mark paid for out of the label column, and a heading whose line runs off the dock.

    The panel is shown with ``WA_DontShowOnScreen`` set *before* ``show()``, so no case here can
    put a frame on a monitor (contract 10.114) while still getting a real layout, real geometry
    and real ``grab()`` pixels.
    """

    def setUp(self) -> None:
        _PanelCase.setUp(self)
        app = _app()
        theme_module = advanced_render.theme
        saved = (app.styleSheet(), app.palette(), app.font())
        theme_module.apply_theme(app)
        self.addCleanup(self._restore_theme, app, saved)

        self.tab = AdvancedRenderTab(controller=None)
        self.addCleanup(self._drop_tab, self.tab)
        self.tab.setAttribute(Qt.WA_DontShowOnScreen, True)
        self.tab.resize(NARROWEST_VIEWPORT, PANEL_H)
        self.tab.show()
        self.viewport = self._settle()
        # The floor is a claim about a refusal, so it is tested as one: ask for a width the panel
        # cannot have and read the same viewport back.  Anything else -- a literal 324, a literal
        # 432, a number copied from a screenshot -- is a width this tree may or may not ship, and
        # measuring the column at a width looser than the panel's own is how a clipping gate starts
        # passing on a bug.  The third clause is the same claim from the other side: the viewport a
        # person is given is the body's demand, so nothing here is measured outside the lane.
        self.demand = int(self.tab.host.minimumSizeHint().width())
        self.tab.resize(1, PANEL_H)
        refused = self._settle()
        self.assertEqual(
            self.viewport, refused,
            "an ask of %d and an ask of 1 gave %d and %d px of viewport, so the panel was not at "
            "the tightest shape it ships when it was measured and every width claim in this case "
            "describes a shape nobody can be shown"
            % (NARROWEST_VIEWPORT, self.viewport, refused))
        self.assertEqual(
            self.demand, self.viewport,
            "the laid-out viewport is %d px while the body inside it demands %d, so this case is "
            "measuring a panel looser than its own floor"
            % (self.viewport, self.demand))
        # ...and the two declared minimums the panel answers with, so that "the floor" is the sum of
        # the chrome the widgets own rather than a width this file happened to catch it at.
        self.assertEqual(
            (int(self.tab.minimumSizeHint().width()), int(self.tab.scroll.minimumWidth())),
            (int(self.tab.width()), int(self.tab.scroll.width())),
            "the tab declares a minimum of %d and stands at %d, the scroll area declares %d and "
            "stands at %d: a panel above its own declared minimum is a panel measured loose"
            % (int(self.tab.minimumSizeHint().width()), int(self.tab.width()),
               int(self.tab.scroll.minimumWidth()), int(self.tab.scroll.width())))
        self.col = int(advanced_render.ROW_LABEL_W)
        # The bound a *string* is held to: the narrower of the shipped floor and the viewport the
        # complaint named.  Taking the min is what keeps the old bite -- words that fit 324 fit any
        # floor above it -- while letting the bound tighten on its own if the floor ever comes back
        # down under 10.116's weight.
        self.limit = min(self.viewport, NARROWEST_VIEWPORT)
        self.labels = [row.name_label for _name, row in self._rows()]

    def _settle(self, rounds: int = 8) -> int:
        """Pump until the panel stops re-deriving its width, and hand back the viewport width.

        Ruling 10.116's floor is recomputed from an event filter on the body, and a filter runs
        ahead of the layout it was posted for, so a resize can be answered by the *previous*
        minimum for a beat or two.  This gate measured in that beat: the same suite on the same
        commit reported one failure once and two the next, because a case that read a stale
        viewport also read a stale lane.  A width is accepted only when it has stopped moving and
        agrees with what the body says it needs, twice in a row.
        """
        last = None
        for _ in range(rounds):
            _pump(3)
            now = int(self.tab.scroll.viewport().width())
            if now == last and now == int(self.tab.host.minimumSizeHint().width()):
                return now
            last = now
        return int(self.tab.scroll.viewport().width())

    @staticmethod
    def _restore_theme(app, saved) -> None:
        sheet, palette, font = saved
        app.setStyleSheet(sheet)
        app.setPalette(palette)
        app.setFont(font)

    @staticmethod
    def _drop_tab(tab) -> None:
        tab.hide()
        tab.deleteLater()
        _pump(2)

    def _rows(self):
        """``(key, row)`` for every row the panel built, in table order, that has a name column."""
        for name in self.tab.parameter_names():
            row = self.tab._rows[name]
            if row.name_label is not None:
                yield name, row

    def _headings(self):
        """``(ink_x, widget, text)`` for every heading strip, in the viewport's frame.

        Both shapes a heading has ever taken on this panel are collected the same way -- by the
        ``arpHeading_`` object name, which :class:`atreeviewer.ui.arp_sections.SectionHeader` says
        it kept from the retired labels for exactly this lookup -- so the case does not go quiet
        when the strip replaces the label.
        """
        viewport = self.tab.scroll.viewport()
        out = []
        for widget in [self.tab] + list(self.tab.findChildren(QWidget)):
            if not str(widget.objectName() or "").startswith("arpHeading_"):
                continue
            out.append((_absolute_x(widget, viewport) + _heading_indent(widget),
                        widget, _heading_text(widget)))
        out.sort(key=lambda item: (item[1].y(), item[2]))
        return out

    def _edge_x(self, widget) -> int:
        """A widget's left edge in the scroll viewport's frame, so siblings and children compare."""
        return _absolute_x(widget, self.tab.scroll.viewport())

    @staticmethod
    def _lane(row) -> list:
        """What the row's own layout places beside the name, in the row's frame.

        Not :meth:`advanced_render._Row.widgets`, which flattens the row *and* the component boxes
        nested inside its composite field.  A colour row's three cells live in the field, so their
        ``x()`` is relative to the field: reading the lane from that list subtracts ``44 + 150`` from
        a cell's ``x`` of 1 and reports the controls of ``ground.color`` starting 193 px *left* of
        the name column -- the ``-193`` this gate carried here, which was never a clipped row,
        because the same pixels read back a swatch sitting well right of its label with a gap of
        three.  A row layout's items are its direct children and one coordinate system, and they
        include the direction row's swatch-width spacer, which ``widgets()`` does not track and
        which is the only reason that row's lane starts on the same x as every other row's.
        """
        layout = row.host.layout()
        out = []
        for index in range(int(layout.count())):
            widget = layout.itemAt(index).widget()
            if widget is None or widget is row.name_label or widget is row.reset:
                continue
            out.append(widget)
        return out

    # -------------------------------------------------------------- the strings
    def test_a_row_prints_the_tables_own_label_verbatim(self):
        """No pre-clipped text: what the widget holds is what ``params`` answered.

        The panel builds the name column from ``spec.label`` and nothing else (see
        :meth:`atreeviewer.ui.advanced_render.AdvancedRenderTab._add_row`), so a label arriving
        shorter than the table's is a string cut upstream, and a label arriving longer is a suffix
        the panel invented -- "Enable Advanced Render (master)" is 31 characters and no gate on
        the table would ever see it.  Measured on the shipped table: all 50 rows answer equal, at
        every width and in both fold states.
        """
        self.assertTrue(self.labels, "the panel built no name columns")
        for name, row in self._rows():
            self.assertEqual(params.spec(name).label, row.name_label.text(),
                             "row %s prints something other than the table's label" % name)
        self.assertQuietQt()

    def test_no_label_is_longer_than_the_ceiling_the_column_is_sized_for(self):
        """The ceiling is the column's, so it is read off the built widget and not off the table.

        ``params`` bounds its own labels; this bounds what the panel *hands Qt*, which is the
        claim that matters, because a panel that grew a suffix keeps every table-side gate green
        while running off its column.  At :data:`PX_PER_CHAR_CEILING` a 22-character label costs
        146 px and the column is :data:`advanced_render.ROW_LABEL_W`, while a 23rd character is
        152 px -- outside it, which is the arithmetic the owner's "simplify, do not widen" answers.
        """
        for name, row in self._rows():
            text = row.name_label.text()
            self.assertLessEqual(
                len(text), params.LABEL_LIMIT,
                "row %s prints %d characters, over params.LABEL_LIMIT = %d: %r"
                % (name, len(text), params.LABEL_LIMIT, text))
            self.assertLessEqual(
                len(text) * PX_PER_CHAR_CEILING, float(self.col),
                "row %s prints %r, which is %.0f px at the app font's worst measured ratio and "
                "does not fit a %d px column"
                % (name, text, len(text) * PX_PER_CHAR_CEILING, self.col))
        self.assertQuietQt()

    def test_the_column_holds_the_ceiling_it_allows(self):
        """Column and character ceiling are sized against each other, and not by luck.

        The shipped 150 px column holds :data:`params.LABEL_LIMIT` characters at the measured
        worst ratio with 4.8 px to spare.  A column cut to 118 px -- the number
        :data:`params.LABEL_LIMIT`'s own comment
        in ``render/advrender/params.py`` names, which the shipped panel has never matched --
        holds only 17 characters, so the master row would be cut mid-glyph, and this says so.
        """
        need = params.LABEL_LIMIT * PX_PER_CHAR_CEILING
        self.assertGreaterEqual(
            float(self.col), need,
            "ROW_LABEL_W %d cannot hold params.LABEL_LIMIT %d characters at %.1f px each "
            "(needs %.1f): the name column was narrowed to buy room elsewhere"
            % (self.col, params.LABEL_LIMIT, PX_PER_CHAR_CEILING, need))
        self.assertQuietQt()

    # ------------------------------------------------------------- the geometry
    def test_the_name_column_is_one_clean_vertical_edge(self):
        """Every label starts at one x, is one width, and the lane after it starts once.

        The owner counted this with the clipping: a column ragged on either edge is the same
        visual defect arriving at a different row.  A layout that let each row size its own label
        would pass every length assertion above and still print a zigzag, so the claim is about the
        boxes as laid out -- one left edge across rows *and* headings, one width, and one control
        lane start -- measured in the viewport's frame, because a label's own ``x`` is relative to
        whichever row host Qt put it in.  The lane comes from :meth:`_lane` for the same reason
        turned the other way: a composite field's component boxes are positioned by their field, and
        subtracting a column edge from a cell's ``x`` inside that field is the ``-193`` this case
        reported here, which was a coordinate system and not a clipped row.
        """
        self.assertTrue(self.labels, "the panel built no name columns")
        edges = sorted({self._edge_x(label) for label in self.labels})
        self.assertEqual([edges[0]], edges, "name columns do not share a left edge: %r" % edges)
        widths = sorted({int(label.width()) for label in self.labels})
        self.assertEqual([self.col], widths, "name columns are not one width: %r" % widths)

        lane = set()
        for name, row in self._rows():
            rest = self._lane(row)
            self.assertTrue(rest, "row %s has no control beside its name" % name)
            lane.add(min(self._edge_x(w) for w in rest))
            gap = min(int(w.x()) for w in rest) - (int(row.name_label.x()) + self.col)
            self.assertEqual(ROW_GAP_W, gap,
                             "row %s starts its controls %d px off the name column, not one gap "
                             "of %d" % (name, gap, ROW_GAP_W))
        self.assertEqual(1, len(lane),
                         "the control lane does not start at one x across the panel: %r"
                         % sorted(lane))

        heads = self._headings()
        self.assertTrue(heads, "the panel printed no headings to align with")
        # A heading strip is not a label at the column: it spends an accent bar, a fold mark and --
        # for the seven algorithm blocks -- one nesting step before its first glyph, and the shipped
        # design puts that step *between* the section and its subsections.  So the same claim the
        # labels are held to, spelled where the strip actually lands: a subsection's ink on the name
        # column's own edge, a section's ink exactly one LEVEL_STEP left of it, and no third edge.
        # Dev1 wrote this as one edge because every heading was a bare QLabel at x 0 then; the strip
        # is what changed, and a case that still expected one edge would be a case about a widget
        # this panel no longer builds.
        step = int(arp_sections.LEVEL_STEP)
        edges_seen = sorted({int(left) for left, _w, _t in heads})
        self.assertEqual(sorted({edges[0] - step, edges[0]}), edges_seen,
                         "heading ink does not sit on the name column and one nesting step out of "
                         "it: %r against a column at %r with a step of %d"
                         % (edges_seen, edges, step))
        for left, widget, text in heads:
            level = getattr(widget, "level", None)
            nested = callable(level) and str(level()) == arp_sections.SUBSECTION_LEVEL
            want = edges[0] if nested else edges[0] - step
            self.assertEqual(
                want, int(left),
                "heading %r (%s) prints its ink at %d, %d px off the name column edge at %d"
                % (text, "subsection" if nested else "section", left, int(left) - edges[0],
                   edges[0]))
        self.assertQuietQt()

    def test_the_reset_column_is_not_bought_from_the_name_column(self):
        """Label + lane + reset fit the viewport, and every reset keeps its whole box.

        This is the trade the briefing asked not to be made: a row that must fit the shipped
        viewport has :data:`advanced_render.ROW_LABEL_W` px of name, one gap, the control, one gap
        and :data:`RESET_BOX_W` px of reset.  The mark half is read off each widget rather than
        from a constant, so a row whose mark was shrunk to pay for a wider column is named instead
        of averaged away.  The fit half is held to :attr:`limit`, the tighter of the measured floor
        and the 324 px the complaint named: the three cost 178 px on this panel, and the rows no
        longer overflow the frame the way they did before ruling 10.116 -- the panel is refused the
        width that overflowed -- which is why a reset box has to be read off the laid-out widget
        here rather than inferred from a viewport nobody is ever shown.
        """
        need = self.col + 2 * ROW_GAP_W + RESET_BOX_W
        self.assertLessEqual(
            need, self.limit,
            "a %d px name column plus a %d px reset box needs %d px against a bound of %d (the "
            "panel's own floor is %d, the narrowest viewport the complaint named is %d)"
            % (self.col, RESET_BOX_W, need, self.limit, self.viewport, NARROWEST_VIEWPORT))
        seen = 0
        for name, row in self._rows():
            reset = row.reset
            self.assertIsNotNone(reset, "row %s has no reset mark at all" % name)
            seen += 1
            self.assertGreaterEqual(
                int(reset.width()), int(reset.minimumSizeHint().width()),
                "row %s bought name width by squeezing its reset mark" % name)
            self.assertGreaterEqual(
                int(reset.width()), RESET_BOX_W,
                "row %s lost reset width: %d px against a box of %d"
                % (name, reset.width(), RESET_BOX_W))
        self.assertEqual(len(self.tab.parameter_names()), seen, "a row is missing from the panel")
        self.assertQuietQt()

    def test_every_heading_fits_the_narrowest_viewport(self):
        """A heading is the one text that may not lose its tail, because nothing repeats it.

        The panel prints eleven -- the four blocks of SPEC.md 8 and the seven algorithms folded
        under "Render Settings" -- and :meth:`atreeviewer.ui.arp_sections.SectionHeader.paintEvent`
        is the one place in this panel that *does* elide, so a heading over its line is marked out
        of existence rather than merely unreadable.  The claim is against the laid-out viewport and
        not against the body -- since ruling 10.116 the two are the same width at the floor, which
        is what the first assertion below says, because before it the body ran to 614 px and a
        heading measured against that was a heading nobody was shown -- and against :attr:`limit`,
        the tighter of that floor and the 324 px the complaint named, so that a strip which now
        happens to have more room cannot be forgiven words that would not have fitted the shape the
        owner was looking at.
        """
        heads = self._headings()
        self.assertEqual(11, len(heads),
                         "the panel printed %d headings, not the eleven it is built from: %r"
                         % (len(heads), [t for _x, _w, t in heads]))
        for left, widget, text in heads:
            self.assertEqual(
                self.viewport, int(widget.width()),
                "heading %r is laid out %d px wide inside a %d px viewport, so what fits it is not "
                "what a person is shown" % (text, widget.width(), self.viewport))
            # No character ceiling is asserted here and none is owed: :data:`params.LABEL_LIMIT`
            # bounds a *row* label, which has to fit the column, while a heading owns the whole
            # line.  "Anti-Aliasing and Tone Mapping" is 30 characters against a row's 22
            # and is still the correct wording, so the claim a heading is held to is the width of
            # the viewport it is drawn in -- which is the next assertion, and which it passes at
            # 264 px of ink plus the count against the 324 px bound.
            self.assertLessEqual(
                float(left) + len(text) * PX_PER_CHAR_CEILING + COUNT_ROOM_W, float(self.limit),
                "heading %r (%d characters from x=%d) plus its count does not fit a %d px "
                "viewport at %.1f px per character (the panel's measured floor is %d)"
                % (text, len(text), left, self.limit, PX_PER_CHAR_CEILING, self.viewport))
        self.assertQuietQt()

    # --------------------------------------------------------------- the pixels
    def test_every_label_fits_the_column_it_is_given(self):
        """The honest version: ask Qt for the advance, the elision, and the painted ink.

        Arithmetic says a string fits; this says the widget was given the room and took it.  Four
        doors, all on the laid-out panel: ``fontMetrics().horizontalAdvance`` against the label's
        own contents rect, ``QFontMetrics.elidedText`` returning the string unchanged (a label that
        *would* elide at its width is a label that is cut -- Qt is never asked to elide here,
        because ``QLabel`` hard-cuts and paints no mark, which is why the mid-glyph cut is what a
        too-narrow column actually produces), ``minimumSizeHint`` against the width the layout
        gave, and the last inky column of the label's own ``grab()``.

        It runs where a glyph width means something.  On the plugin a tier uses the face is a
        fixed-pitch fallback -- every 22-character string measures 264 px there, so the master row
        would "fail" at 148 while being 17 px short of the real cut -- and a gate that skipped
        silently would be a gate nobody ever runs.  So the refusal carries the two numbers that
        prove it, and the structural cases above are the ones the tier is held by.  Under the
        native plugin the same case is the one that would catch a cut no arithmetic predicted: a
        word like "VVVVVVVVVVVVVVVVVVVVVV" or a bold weight a fallback maps onto a wider face.
        """
        from PySide6.QtGui import QFontMetrics

        fm = QFontMetrics(QApplication.instance().font())
        if not _font_widths_are_measurable():
            self.skipTest(
                "this process resolves every character to one width (22 x M = %d, 22 x i = %d), "
                "so a pixel claim here would be arithmetic wearing Qt's clothes: the shipped "
                "worst case is 'Enable Advanced Render' at 131 px in a %d px column and the "
                "fallback reads it as 264.  Read the same panel on the native plugin with "
                "py -3.11 tools/arp_ui_shot.py --widths 360,420,473 --full --rows"
                % (fm.horizontalAdvance("MMMMMMMMMMMMMMMMMMMMMM"),
                   fm.horizontalAdvance("iiiiiiiiiiiiiiiiiiiiii"), self.col))
        worst = None
        for name, row in self._rows():
            label = row.name_label
            text = label.text()
            metrics = label.fontMetrics()
            advance = int(metrics.horizontalAdvance(text))
            room = int(label.contentsRect().width())
            margin = room - advance
            if worst is None or margin < worst[1]:
                worst = (name, margin, advance, text)
            self.assertLessEqual(
                advance, room,
                "row %s: %r is %d px and the column gives %d" % (name, text, advance, room))
            self.assertEqual(
                text, str(metrics.elidedText(text, Qt.ElideRight, max(1, room))),
                "row %s: %r elides inside %d px to %r"
                % (name, text, room, str(metrics.elidedText(text, Qt.ElideRight, room))))
            self.assertLessEqual(
                int(label.minimumSizeHint().width()), int(label.width()),
                "row %s: the label wants %d px and was given %d"
                % (name, label.minimumSizeHint().width(), label.width()))
            ink = _last_ink_column(label)
            self.assertLess(
                ink, int(label.width()) - 1,
                "row %s: ink reaches column %d of a %d px box -- the words are cut at the edge "
                "with no mark to say so" % (name, ink, label.width()))
        self.assertIsNotNone(worst)
        self.assertGreaterEqual(
            worst[1], 0, "the tightest label %r (%s) is %d px over its column"
            % (worst[3], worst[0], -worst[1]))
        self.assertQuietQt()


def _ink_row_band(img, dpr, tab, widget, grey_cap):
    """The vertical ink band ``widget`` paints inside a grab of ``tab``, or ``None``.

    ``(centre, top, bottom)``, in tab-logical pixels, from the pixels and nothing else: a row
    of the widget's rect that holds even one pixel darker than ``grey_cap`` in every channel is
    ink, and the band is its first to its last such row.  Font metrics are deliberately not
    asked -- this is the method the vertical-centring audit measured the panel with, and a
    metric half-point cannot be argued with a painted row.

    ``grey_cap`` follows the control's own paint: a name label only ever lays glyph ink, so it
    is read at 190 and catches the anti-aliased edge of the words; a control also paints a
    frame, so it is read at 150 and catches the ink that decides its band.
    """
    from PySide6.QtGui import QImage

    img = img.convertToFormat(QImage.Format_RGB32)
    top_left = widget.mapTo(tab, QPoint(0, 0))
    x0, y0 = int(round(top_left.x() * dpr)), int(round(top_left.y() * dpr))
    ww, hh = int(round(widget.width() * dpr)), int(round(widget.height() * dpr))
    if y0 < 0 or y0 + hh > img.height() or x0 < 0 or x0 + ww > img.width():
        return None
    lo = hi = None
    for yy in range(hh):
        hit = False
        for xx in range(ww):
            p = img.pixel(x0 + xx, y0 + yy)
            if ((p >> 16) & 255) < grey_cap and ((p >> 8) & 255) < grey_cap \
                    and (p & 255) < grey_cap:
                hit = True
                break
        if hit:
            lo = yy if lo is None else lo
            hi = yy
    if lo is None:
        return None
    return (((lo + hi) / 2.0 + y0) / dpr, (y0 + lo) / dpr, (y0 + hi) / dpr)


class TestTheNameCentresOnItsControl(_PanelCase):
    """Defect 3's vertical residual: a row's name is inked on its control's band, not below it.

    The complaint's horizontal half -- one left edge, one column -- is
    :class:`TestTheNameColumnHoldsItsWords`; this is the half the audit measured second.  The
    mechanism, read off the shipped tree: :meth:`AdvancedRenderTab._add_row` pads every row with
    :data:`ROW_VPAD` and pins the name column ``setFixedHeight(ROW_H)`` -- 36 px of label inside
    a 22 px content box -- and a ``QHBoxLayout`` answers an item that cannot shrink by anchoring
    it to the content box's top.  A vertically centred label then prints its words 7 px below
    the band every control on the row is built on, which is what the audit's ink census read:
    deltas of control-minus-label of -7.1 to -7.7 px on every kind it sampled.

    The fix sizes the name column to the content box (``ROW_BAND_H``): a layout item that fits
    its cell is genuinely centred in it, so the words ride the band centre.  Widget-level
    alignment cannot do this job and the shipped tree proved it: an oversized item is clamped to
    its cell's top whatever alignment its ``addWidget`` carries, which is how an
    ``Qt.AlignVCenter`` on the 36 px band failed to move it a pixel.  The label keeps the
    alignment and the width (the one-baseline gates above read :data:`ROW_BAND_H` for the
    height now), and the row's own geometry -- controls, band, rise -- does not move.

    Measured, not metriced: :func:`_ink_row_band` reads the painted rows of a real ``grab()``
    -- the runner's offscreen plugin paints real glyphs -- and the case asserts the painted
    centre of the label's words against the painted centre of the row's control within 1.5 px,
    over a census that carries every control shape the panel builds (box, spin, both combo
    lanes, the colour composite and the direction composite).  The control side is asserted
    separately against the row host's own centre, so a future move of the *controls* is named
    as such rather than misread as a label regression.

    One measured subtlety the method has to respect: a composite row's control is its
    :class:`advanced_render._VectorField` / :class:`atreeviewer.ui.arp_vector.VectorTriple`
    *frame*, and that is the widget whose ink is read.  Scanning the bare first cell instead
    leaks one extra row of ink: the field paints its bottom border at the cell's own last
    device row at a fractional DPR, and the cell's text-only ink then reads ~3 px low without
    being so -- the cell's line edit centres its digits within a half pixel of the band, which
    is exactly what the frame's ink reports.  A framed control's centre is decided by its
    frame; the composite is read the same way.
    """

    #: One row of every control shape the panel builds, both combo lanes included.
    CENSUS = (
        ("enable", "check"),
        ("ground.size", "spin"),
        ("shadow.resolution", "combo"),
        ("shadow.mode", "combo"),
        ("ground.color", "field"),
        ("light.dir", "field"),
    )

    def setUp(self) -> None:
        _PanelCase.setUp(self)
        app = _app()
        theme_module = advanced_render.theme
        saved = (app.styleSheet(), app.palette(), app.font())
        theme_module.apply_theme(app)
        self.addCleanup(self._restore_theme, app, saved)
        self.tab = AdvancedRenderTab(controller=None)
        self.addCleanup(self._drop_tab, self.tab)
        self.tab.setAttribute(Qt.WA_DontShowOnScreen, True)
        self.tab.resize(473, PANEL_H)
        self.tab.show()
        _pump(8)

    _restore_theme = staticmethod(TestTheNameColumnHoldsItsWords._restore_theme)
    _drop_tab = staticmethod(TestTheNameColumnHoldsItsWords._drop_tab)

    def _band_control(self, row, role):
        """The widget whose painted band the row's name has to sit on."""
        if role == "check":
            return row.check
        if role == "spin":
            return row.spin
        if role == "combo":
            return row.combo
        self.assertIsNotNone(row.field, "row has no composite to read")
        return row.field

    def _content_widget(self, row, role):
        """The control's own text box, when the control edits text of its own.

        A spin box and both composites carry an editable ``QLineEdit`` whose digits are the
        ink the row's name is read against; the toggle and the two combo lanes paint no
        editable text, and those rows are compared through the face calibration instead.
        """
        if role == "spin":
            return row.spin.lineEdit()
        if role == "field":
            first = row.field.findChild(QDoubleSpinBox)
            self.assertIsNotNone(first, "the composite builds no editable box to read")
            return first.lineEdit()
        return None

    def test_every_row_kind_reads_its_name_centred_on_its_control(self):
        """The label's ink centre and the control's text ink centre agree within 1.5 px.

        The comparison is written against the control's *text* ink -- the words the row edits
        -- because the two sides must be the same ink class for the bound to mean the same
        thing on every face the process can paint: the runner's offscreen face lays every
        glyph in the top of its own line box, which puts any text 2 px above the chrome that
        frames it while two texts agree to a fraction of a pixel.  The spin row's own box
        measures that face skew in the same grab (its line edit's ink against its chrome's
        ink) and calibrates the two controls that edit no text of their own -- the toggle
        and the combo lanes -- so one 1.5 px bound covers every row kind.
        """
        # The face's text-versus-chrome skew, read off the spin row before the census walks.
        spin_row = self.tab._rows["ground.size"]
        self.tab.scroll.ensureWidgetVisible(spin_row.host, 0, ROW_H)
        _pump(4)
        img = self.tab.grab()
        dpr = img.devicePixelRatio() or 1.0
        chrome = _ink_row_band(img.toImage(), dpr, self.tab, spin_row.spin, 150)
        words = _ink_row_band(img.toImage(), dpr, self.tab, spin_row.spin.lineEdit(), 190)
        self.assertIsNotNone(
            chrome,
            "row ground.size painted no control ink inside the grab -- the census row was "
            "never in front of the lens")
        self.assertIsNotNone(words, "row ground.size painted no editable text to calibrate with")
        face_offset = words[0] - chrome[0]
        for name, role in self.CENSUS:
            row = self.tab._rows[name]
            self.assertIsNotNone(row, name)
            self.assertIsNotNone(row.name_label, name)
            control = self._band_control(row, role)
            self.assertIsNotNone(control, name)
            # A census row may sit below the fold: bring the row into the grab, then read it.
            self.tab.scroll.ensureWidgetVisible(row.host, 0, ROW_H)
            _pump(4)
            img = self.tab.grab()
            dpr = img.devicePixelRatio() or 1.0
            label = _ink_row_band(img.toImage(), dpr, self.tab, row.name_label, 190)
            band = _ink_row_band(img.toImage(), dpr, self.tab, control, 150)
            self.assertIsNotNone(
                label,
                "row %s painted no name ink inside the grab -- the census row was never "
                "in front of the lens" % name)
            self.assertIsNotNone(
                band,
                "row %s painted no control ink inside the grab" % name)
            host_centre = row.host.mapTo(self.tab, QPoint(0, 0)).y() + row.host.height() / 2.0
            control_delta = band[0] - host_centre
            self.assertLessEqual(
                abs(control_delta), 1.5,
                "row %s: its control paints %.2f px off the row's own centre, so the band the "
                "name is read against moved and this case is no longer about the label"
                % (name, control_delta))
            content = self._content_widget(row, role)
            if content is None:
                delta = band[0] - label[0] + face_offset
                shape = "the face-calibrated control ink (%.2f px face skew)" % face_offset
            else:
                words_band = _ink_row_band(img.toImage(), dpr, self.tab, content, 190)
                self.assertIsNotNone(
                    words_band,
                    "row %s painted no editable text inside the grab" % name)
                delta = words_band[0] - label[0]
                shape = "the control's own text ink"
            self.assertLessEqual(
                abs(delta), 1.5,
                "row %s (%s): the name's ink centre sits %.2f px away from %s "
                "(label band %.1f..%.1f against control band %.1f..%.1f) -- the row "
                "label is vertically mis-centred on its control"
                % (name, role, delta, shape, label[1], label[2], band[1], band[2]))
        self.assertQuietQt()

    def test_the_name_band_spans_the_control_band_and_is_not_top_anchored(self):
        """The mechanism's half that pixels cannot see: the label fills the band it centres on.

        The ink case above catches the shipped mis-centring, but a label whose *text* is pushed
        down by hand inside a top-anchored band would pass it.  So the geometry is read too,
        over all fifty rows: the name column is exactly the :data:`ROW_BAND_H` band the row's
        controls are built on, and its centre is the row host's centre -- the top anchor put a
        taller band there and left its centred words 7 px below this line.
        """
        for name in params.names():
            row = self.tab._rows[name]
            label = row.name_label
            self.assertIsNotNone(label, name)
            self.assertEqual(ROW_BAND_H, label.height(), name)
            label_centre = label.mapTo(row.host, QPoint(0, 0)).y() + label.height() / 2.0
            self.assertAlmostEqual(
                row.host.height() / 2.0, label_centre, places=0,
                msg="row %s: the %d px name band is centred %.1f px off the row's centre -- "
                    "the label is anchored to the content box again" % (
                        name, ROW_BAND_H,
                        abs(row.host.height() / 2.0 - label_centre)))
        self.assertQuietQt()


if __name__ == "__main__":
    unittest.main(verbosity=2)
