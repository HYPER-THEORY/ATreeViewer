"""Application main window.

Delivers the CONTRACT.md section 5 surface:

    MainWindow(controller)
    open_path(path, wait_ms=0) -> dict
    load_state() -> dict
    add_tab(kind, title) -> QWidget
    tab_titles() -> list[str]
    set_layout_mode(mode) -> None
    selected_nodes -> list[int]

Plus the behaviours the brief asks for: 1280x800 default size, loading an
``.atree`` through the File menu or by dropping the file onto the window, a menu
bar holding the common actions, and resource release on exit.

The controller is the duck typed facade from :mod:`atreeviewer.ui.facade`; no
module in ``atreeviewer/ui`` imports ``atreeviewer.core``, ``atreeviewer.render``
or ``atreeviewer.cli`` at module scope.  A renderer, camera or canvas can be
injected into the viewport tab by the integration layer at any time.

Loading runs on the controller's worker thread (CONTRACT.md section 5):
:meth:`MainWindow.open_path` starts the controller's own background command, polls
the controller's own readiness report from a QTimer, and refreshes the tabs when the
load is adopted.  Nothing here decodes or parses: :meth:`MainWindow.load_state` only
reports what the session says, and a session without a background command loads
synchronously with the fallback reported instead of hidden.
"""

from __future__ import annotations

import os
import time
from typing import Any, Dict, List, Optional, Sequence

from PySide6.QtCore import QEvent, QTimer, QSettings, Signal
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QMainWindow, QMessageBox, QWidget,
)

from .advanced_render import AdvancedRenderTab
from .dock_manager import DockManager, LAYOUT_MODES, ascii_slug
from .facade import (
    FakeController, assets_dir, async_load_pending, await_async_load,
    boundary_shape_note, controller_target, facade_call, facade_value,
    render_triples, reset_boundary_shape_note, start_async_load,
    supports_async_load, wrap_controller,
)
from .hierarchy_outline import HierarchyOutlineTab
from .material_editor import MaterialEditorTab
from . import status_text, theme
from .viewport_tab import ViewportTab


def _label(text: str) -> str:
    """The Title Case form of a menu bar string, from the one rule in :mod:`.theme`.

    Item 2 of the label ruling: what a person reads is capitalized, and what the app routes on
    is not.  Every call here passes display text; the layout mode, the channel name and the
    representation id travel on the action as data, so the shell's spelling is untouched.
    """
    return theme.title_case(text)


def _node_count_or_unreported(value: Any) -> Optional[int]:
    """The node count a session published, or ``None`` when what it published is not one.

    Both status line routes -- ``stats()["nodes"]`` and ``draw_state()["nodes"]`` -- read the
    same claim through this one coercion, so a door that answered with a list, a string or
    anything else that is not a number cannot be printed as ``nodes 0``. Contract 10.71: an
    unstated value is reported as unstated, and a stated-but-unusable one is the same thing.
    """
    if value is None:
        return None
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return None


def _published_asset_name(stats: Any) -> str:
    """The asset the controller says it holds, as a bare file name, or ``""``.

    ``MainWindow._loaded_path`` is written only by the window's own load route, so every other
    way into a loaded session -- a controller the CLI or a script loaded, a restored session, the
    timing instruments under ``tools/`` -- left the status line printing "no asset loaded" above a
    drawn canopy.  The controller publishes the same fact on two doors with two spellings,
    ``stats()["loaded"]`` and ``summary()["path"]``, so both are read, in that order.  A reply that
    is not a usable string is no answer: a report has nobody to hand an error back to, and the line
    must not invent a path it was not handed (CONTRACT 10.71, the same rule the node count reads).
    """
    if not isinstance(stats, dict):
        return ""
    for key in ("loaded", "path"):
        value = stats.get(key)
        if isinstance(value, str) and value.strip():
            return os.path.basename(value.replace("\\", "/").rstrip("/"))
    return ""


#: File extensions accepted by the drop target and the load dialog.
SUPPORTED_SUFFIXES = (".atree",)
DEFAULT_WIDTH = 1280
DEFAULT_HEIGHT = 800

#: Tab kind -> (default title, menu label).
#:
#: The fourth entry is the Advanced Render panel, and it is the only kind here that the
#: window does not build.  ``hierarchy``/``viewport``/``material`` are the shipped three and are
#: put there by :meth:`MainWindow._ensure_default_tabs`; ``advanced_render`` exists the first time
#: its Tabs menu item is clicked and never before, because a panel that exists is a panel
#: :class:`DockManager` writes to the dock archive and re-shows on the next launch.  The order of
#: this mapping is the grammar: ``tests/test_static_rules.py`` pins it against
#: ``cli/protocol.py``'s ``TABS``, which is also ordered with the new kind last.
TAB_KINDS = {
    "hierarchy": ("Hierarchy", "Hierarchy Outliner"),
    "viewport": ("Viewport", "3D Viewport"),
    "material": ("Materials", "Material Editor"),
    "advanced_render": ("Advanced Render", "Advanced Render"),
}

#: Milliseconds between two readiness polls of an in-flight background load.  The
#: decode itself never runs here: CONTRACT.md section 5 puts it on a worker thread,
#: and this timer only asks the controller whether that thread has reported.  15 ms
#: is under the interval a responsiveness probe uses, so a pump that is starved by a
#: blocking load shows up as a missing tick rather than as a passing test.
LOAD_POLL_MS = 15

#: Upper bound for one background load before the window stops waiting and reports.
#: Generous on purpose: the measured self test asset decodes in tens of milliseconds,
#: so anything approaching this is a hung worker, not a slow disk.
LOAD_TIMEOUT_S = 20.0

#: How long an entry point that never enters ``QApplication.exec()`` is allowed to
#: drive the same readiness poll by hand.  Used by ``atreeviewer.app.launch_once``
#: and the reload-on-controller-swap path, both of which have no event loop to hand
#: the QTimer to; it changes where the polling happens, never where the decoding
#: happens.
LOAD_AWAIT_MS = 8000


class MainWindow(QMainWindow):
    """Qt main window hosting the tabbed docks."""

    loaded = Signal(str)
    selection_changed = Signal(list)

    def __init__(self, controller: Any = None, settings: Optional[QSettings] = None,
                 restore_layout: bool = True, title: str = "ATreeViewer",
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        # A controller that already speaks the facade (FakeController, and
        # HeadlessController once the section 9.6 additions land) is used as is;
        # anything else is name translated, never logic copied.
        self._controller: Any = wrap_controller(
            controller if controller is not None else FakeController(0))
        self._loaded_path: Optional[str] = None
        #: Last image this window exported, so the save dialog reopens where the user
        #: was working instead of at the asset directory every time.
        self._saved_image_path: Optional[str] = None
        self._last_error = ""
        self._status_log: List[str] = []
        self._viewport_error = ""
        #: Last neutral "nothing to draw yet" line pushed to the status bar, so the
        #: empty session is reported once per change and never as a failure.
        self._viewport_note = ""
        #: Fidelity notes already put in the log. The renderer's lists persist across
        #: frames, so each line is reported the first time it is seen and not again.
        self._frame_notes_seen: set = set()
        #: Background loading report: path, mode, phase, timings, worker, error.
        self._load_state: Dict[str, Any] = {}
        #: Loads refused because one was already in flight (section 5 reentry).
        self._load_rejections = 0
        self._load_timer: Optional[QTimer] = None
        self._sync_load_reported = False
        self._disposed = False
        #: Panels whose ``dispose()`` raised.  Teardown still finishes, but a release
        #: that failed is a fact the report has to carry (CONTRACT.md section 9.2).
        self._dispose_errors: List[str] = []
        self._layout_restored = False
        self._restore_layout = bool(restore_layout)
        self._tabs: Dict[str, str] = {}       # kind -> tab id (single per kind)
        self._outline: Optional[HierarchyOutlineTab] = None
        self._viewport: Optional[ViewportTab] = None
        self._materials: Optional[MaterialEditorTab] = None
        #: The ARP panel, and the one panel of this window that starts out absent.  It is
        #: built by :meth:`_ensure_advanced` on a Tabs menu click, not by
        #: :meth:`_ensure_default_tabs`, so a window that never asks for it has nothing in the
        #: dock archive for the next launch to resurrect.
        self._advanced: Optional[AdvancedRenderTab] = None
        self._injected_renderer: Any = None
        self._injected_camera: Any = None

        self.setWindowTitle(title)
        self.setObjectName("ATreeViewerMainWindow")
        self.resize(DEFAULT_WIDTH, DEFAULT_HEIGHT)
        self.setAcceptDrops(True)

        self.docks = DockManager(self, settings=settings)
        # :class:`DockManager` defers its own writes until the persisted arrangement has been read,
        # because a startup write would overwrite the archive before anything applied it.  This
        # window is not going to read it when ``restore_layout`` is off, so there is no read to
        # wait for and the gate opens now; the load path leaves it closed until
        # :meth:`DockManager.restore` runs.
        if not self._restore_layout:
            self.docks.set_persist_enabled(True)
        self.docks.layout_mode_changed.connect(self._on_layout_mode)
        # A dock that keeps its rows instead of the share it was offered is a fact the person in
        # front of the window should hear, not only a field in a snapshot: the manager emits on the
        # empty-to-non-empty edge, so one change is announced once rather than on every replayed
        # split (ruling 10.115).
        self.docks.balance_note_changed.connect(self._on_balance_note)
        # The manager unmounts panels; the shell releases what a panel holds.
        self.docks.set_close_handler(self._release_closed_tab)

        self._build_actions()
        self._build_menus()
        self._sync_outline_actions()
        self._build_status()
        # The viewport exists from the first frame, not only after a load: the
        # contract (section 9.2) makes the canvas lifetime a startup concern, and
        # an empty window still has to be able to present, resize and tear down.
        self.add_tab("viewport", TAB_KINDS["viewport"][1])

    # ------------------------------------------------------------------ setup
    def _build_actions(self) -> None:
        self.action_load = QAction("Load atree...", self)
        self.action_load.setShortcut(QKeySequence("Ctrl+O"))
        self.action_load.setToolTip(
            "Open an .atree file, or drop one anywhere on this window")
        self.action_load.triggered.connect(self._on_load_clicked)

        self.action_reload = QAction(_label("reload current"), self)
        self.action_reload.setShortcut(QKeySequence("Ctrl+R"))
        self.action_reload.triggered.connect(self._on_reload_clicked)

        # Requirement 6 puts the common functions in the menu bar, and an export is a
        # file operation, so it lives beside the load rather than in the Render menu
        # (which holds switches that change what is drawn, not what leaves the app).
        self.action_save_image = QAction(_label("save render image..."), self)
        self.action_save_image.setShortcut(QKeySequence("Ctrl+Shift+S"))
        self.action_save_image.setToolTip(
            "Write the viewport's current frame to a PNG file")
        self.action_save_image.triggered.connect(self._on_save_image)

        self.action_close_tab = QAction(_label("close active tab"), self)
        self.action_close_tab.setShortcut(QKeySequence("Ctrl+W"))
        self.action_close_tab.triggered.connect(self._on_close_active_tab)

        self.action_quit = QAction("Quit", self)
        self.action_quit.setShortcut(QKeySequence("Ctrl+Q"))
        self.action_quit.triggered.connect(self._on_quit)

        self.action_about = QAction("About", self)
        self.action_about.triggered.connect(self._on_about)

        self.action_layouts: Dict[str, QAction] = {}
        for mode in LAYOUT_MODES:
            action = QAction(_layout_label(mode), self)
            action.setCheckable(True)
            action.triggered.connect(
                lambda _checked=False, m=mode: self.set_layout_mode(m))
            self.action_layouts[mode] = action
        first = self.action_layouts.get("tabs")
        if first is not None:
            first.setChecked(True)

        self.action_reset_layout = QAction(_label("reset layout"), self)
        self.action_reset_layout.triggered.connect(self._on_reset_layout)

        # Outliner commands (ruling 10.42).  Every one of these is the same method the panel's
        # own button calls, so a command reached from the menu, from the shortcut and from the
        # toolbar cannot drift into three slightly different behaviours.  The shortcuts are all
        # Ctrl-modified: a bare letter is what a person types into the search field, and a
        # window-wide shortcut would be the one thing standing between them and the letter F.
        self.action_outline_find = QAction(_label("find in the outliner"), self)
        self.action_outline_find.setShortcut(QKeySequence("Ctrl+F"))
        self.action_outline_find.triggered.connect(self._on_outline_find)

        self.action_outline_focus = QAction(_label("focus the outliner"), self)
        self.action_outline_focus.setShortcut(QKeySequence("Ctrl+Alt+H"))
        self.action_outline_focus.triggered.connect(lambda: self.focus_outline())

        self.action_outline_draw = QAction(_label("draw the selection"), self)
        self.action_outline_draw.setShortcut(QKeySequence("Ctrl+D"))
        self.action_outline_draw.setToolTip(
            "put the selected rows on the frame (Space on the current row does the same)")
        self.action_outline_draw.triggered.connect(
            lambda: self._outline_command("draw_selection"))

        self.action_outline_undraw = QAction(_label("undraw the selection"), self)
        self.action_outline_undraw.setShortcut(QKeySequence("Ctrl+Shift+D"))
        self.action_outline_undraw.triggered.connect(
            lambda: self._outline_command("undraw_selection"))

        self.action_outline_all = QAction(_label("draw the whole asset"), self)
        self.action_outline_all.setShortcut(QKeySequence("Ctrl+Alt+D"))
        self.action_outline_all.setToolTip(
            "one row per node that stores geometry: the session picks the level, "
            "the whole asset is on the frame")
        self.action_outline_all.triggered.connect(
            lambda: self._outline_command("draw_everything"))

        self.action_outline_clear = QAction(_label("clear the frame"), self)
        self.action_outline_clear.setShortcut(QKeySequence("Ctrl+Alt+X"))
        self.action_outline_clear.setToolTip("draw nothing; the selection stays where it is")
        self.action_outline_clear.triggered.connect(
            lambda: self._outline_command("clear_frame"))

        self.action_outline_locate = QAction(_label("fly to the selection"), self)
        self.action_outline_locate.setShortcut(QKeySequence("Ctrl+Alt+F"))
        self.action_outline_locate.triggered.connect(
            lambda: self._outline_command("locate_selection"))

        self.action_outline_open = QAction(_label("open every branch"), self)
        self.action_outline_open.triggered.connect(
            lambda: self._outline_command("open_every_branch"))

        self.action_outline_close = QAction(_label("close every branch"), self)
        self.action_outline_close.triggered.connect(
            lambda: self._outline_command("close_every_branch"))

        # The selected-representation overlay (Render > Render Settings).  Off by default and
        # never written to QSettings: the only thing this window persists is the dock arrangement
        # (:mod:`.dock_manager`), and a highlight is a way of looking at one frame rather than a
        # part of the workspace.  The viewport holds the real state and
        # :meth:`refresh_render_menu` copies it back here, so a refused switch cannot leave a
        # ticked box in front of a frame that never changed.
        self.action_highlight_selection = QAction(
            _label("highlight the selected representation"), self)
        self.action_highlight_selection.setCheckable(True)
        self.action_highlight_selection.setToolTip(
            "lay a translucent theme-green wash over the selected node's own geometry, "
            "drawn over everything else in the frame")
        self.action_highlight_selection.triggered.connect(
            self._on_selection_highlight)

    def _build_menus(self) -> None:
        bar = self.menuBar()
        file_menu = bar.addMenu("File")
        file_menu.addAction(self.action_load)
        file_menu.addAction(self.action_reload)
        file_menu.addSeparator()
        file_menu.addAction(self.action_save_image)
        file_menu.addSeparator()
        file_menu.addAction(self.action_close_tab)
        file_menu.addSeparator()
        file_menu.addAction(self.action_quit)

        self.view_menu = bar.addMenu("View")
        self._view_actions: Dict[str, QAction] = {}
        self.view_menu.addSeparator()
        self.view_menu.addAction(self.action_reset_layout)
        self.docks.tab_added.connect(self._sync_view_actions)
        self.docks.tab_closed.connect(self._sync_view_actions)
        self.docks.tab_hidden.connect(self._sync_view_actions)

        # The outliner's commands, in the order a person reaches for them: find something,
        # put it on the frame, get rid of it, then look at it.  Nothing here duplicates a
        # toolbar button's behaviour -- each item calls the panel's own method.
        outline_menu = bar.addMenu("Hierarchy")
        outline_menu.addAction(self.action_outline_find)
        outline_menu.addAction(self.action_outline_focus)
        outline_menu.addSeparator()
        outline_menu.addAction(self.action_outline_draw)
        outline_menu.addAction(self.action_outline_undraw)
        outline_menu.addAction(self.action_outline_all)
        outline_menu.addAction(self.action_outline_clear)
        outline_menu.addSeparator()
        outline_menu.addAction(self.action_outline_locate)
        outline_menu.addAction(self.action_outline_open)
        outline_menu.addAction(self.action_outline_close)
        self.outline_menu = outline_menu

        layout_menu = bar.addMenu("Layout")
        for mode in LAYOUT_MODES:
            layout_menu.addAction(self.action_layouts[mode])

        self.render_menu = bar.addMenu("Render")
        self.action_fit_view = QAction(_label("fit view"), self)
        self.action_fit_view.setShortcut(QKeySequence("F"))
        self.action_fit_view.triggered.connect(self._on_fit_view)
        self.render_menu.addAction(self.action_fit_view)
        self.channel_menu = self.render_menu.addMenu(_label("channel"))
        self.backend_menu = self.render_menu.addMenu(_label("voxel backend"))
        self.granularity_menu = self.render_menu.addMenu(_label("voxel granularity"))
        self.color_menu = self.render_menu.addMenu(_label("vertex color"))
        self.layers_menu = self.render_menu.addMenu(_label("debug layers"))
        self.action_continuous = QAction(_label("stop rendering when still"), self)
        self.action_continuous.setCheckable(True)
        self.action_continuous.setChecked(True)
        self.action_continuous.triggered.connect(self._on_idle_stop)
        # The two switches that say *how* the frame is drawn rather than *what* is in it get a
        # submenu of their own, in the top level slot the idle halt used to hold: the five groups
        # above them are lists the controller fills, and a permanent checkbox lost among those
        # reads like another entry in a list of names.  Debug Layers keeps its own submenu because
        # its contents come and go with the session; this one is static, so it does not share.
        self.render_settings_menu = self.render_menu.addMenu(_label("render settings"))
        self.render_settings_menu.addAction(self.action_highlight_selection)
        self.render_settings_menu.addAction(self.action_continuous)
        self.render_menu.addSeparator()
        self.render_menu.aboutToShow.connect(self.refresh_render_menu)
        self._render_actions: Dict[str, List[QAction]] = {}
        #: Submenus the controller could not fill, with the reason why.
        self._render_unavailable: Dict[str, str] = {}

        tab_menu = bar.addMenu("Tabs")
        # The list is written here rather than read off ``TAB_KINDS``: the dictionary also carries
        # the kinds the window builds on its own at startup, and a menu generated from it would
        # offer a second Hierarchy dock under a name that suggests one is missing.  Advanced Render
        # is the one kind the menu alone can bring into being -- see ``_ensure_advanced``.
        for kind in ("hierarchy", "viewport", "material", "advanced_render"):
            action = QAction(_label("new {0}".format(theme.option_label(kind))), self)
            action.triggered.connect(
                lambda _checked=False, k=kind: self.add_tab(k, TAB_KINDS[k][1], requested=True))
            tab_menu.addAction(action)

        help_menu = bar.addMenu("Help")
        help_menu.addAction(self.action_about)

    def _build_status(self) -> None:
        status = self.statusBar()
        status.setObjectName("mainStatus")
        self.status_file = status
        # One spelling for the empty session, owned by :mod:`atreeviewer.ui.status_text`.
        # This is the first line a person reads, and it used to be written inline here while
        # the viewport tab was busy describing the same state as a render failure.
        status.showMessage(status_text.NO_ASSET_HINT)
        # A transient line is shown with a timeout, and when that timeout runs out Qt clears the
        # field instead of restoring what was there: eight seconds after a refused load, a saved
        # image or a channel switch, the bar went empty on a window that still had an asset, a
        # node count and a layout to report.  The empty message is the only notice Qt gives that a
        # timed line expired, so it is what puts the session line back.
        status.messageChanged.connect(self._on_status_message_expired)

    def _on_status_message_expired(self, text: str) -> None:
        """Restore the session line when a timed status message runs out.

        Only the empty answer counts: :meth:`_update_status` writes a message with no timeout, so
        the line it installs arrives here as text and stops at once -- there is no loop to break.
        """
        if str(text or ""):
            return
        if self._disposed:
            return
        self._update_status()

    def _sync_view_actions(self, *_ignored: Any) -> None:
        """Rebuild the View menu's per-tab show/hide checkable actions."""
        for action in self._view_actions.values():
            # ``removeAction`` only takes the item out of the menu; the action was created with the
            # menu as its parent, so it stays alive as its child until the window dies.  Every tab
            # add, close and hide rebuilt this menu, so each of them left another invisible twin
            # behind -- and a twin still carries the lambda below, which reaches back into a panel
            # that no longer exists.
            self.view_menu.removeAction(action)
            action.setParent(None)
            action.deleteLater()
        self._view_actions = {}
        # Rebuild order: drop the separator anchor then re-add actions after it.
        actions = self.view_menu.actions()
        anchor = actions[0] if actions else None
        for tab_id in self.docks.tab_ids():
            panel = self.docks.panel(tab_id)
            if panel is None:
                continue
            action = QAction(panel.title_text(), self.view_menu)
            action.setCheckable(True)
            # Asked of the window, not of the panel: a tab that shares a group with another one is
            # not painted this instant, and the old reading ticked it as though the person had
            # closed it.  The menu item answers "is this panel part of the layout".
            action.setChecked(panel.isVisibleTo(self))
            action.triggered.connect(
                lambda checked, tid=tab_id: self._toggle_tab(tid, checked))
            self._view_actions[tab_id] = action
            if anchor is not None:
                self.view_menu.insertAction(anchor, action)
            else:
                self.view_menu.addAction(action)
        # Part of the tab churn, not a save the user asked for: this runs from ``tab_added``, so on
        # a startup it fires before the persisted arrangement has been read and writing here is what
        # replaced the archive with the fresh default.  ``record_arrangement`` defers until then.
        self.docks.record_arrangement()

    def _toggle_tab(self, tab_id: str, visible: bool) -> None:
        self.docks.set_tab_visible(tab_id, bool(visible))
        action = self._view_actions.get(tab_id)
        if action is not None:
            panel = self.docks.panel(tab_id)
            if panel is not None:
                action.setChecked(panel.isVisibleTo(self))

    # ------------------------------------------------------------- outliner
    def focus_outline(self) -> bool:
        """Show the outliner, raise it, and hand it the keyboard (ruling 10.42).

        A panel put away by its title bar button is still mounted, so this brings the *same*
        widget back -- search text, folds and selection included -- which is the reason that
        button hides instead of closing.
        """
        if self._outline is None:
            self.add_tab("hierarchy", TAB_KINDS["hierarchy"][1])
        tab = self._outline
        if tab is None:
            self.report_status("hierarchy: no outliner to focus")
            return False
        tab_id = self._tabs.get("hierarchy")
        if tab_id is not None:
            self.docks.set_tab_visible(tab_id, True)
            self.docks.raise_tab(tab_id)
        self._sync_view_actions()
        return tab.focus_tree()

    def _on_outline_find(self) -> bool:
        """Ctrl+F: reach the tree and get into its search field in one keystroke."""
        self.focus_outline()
        return bool(self._outline.focus_search()) if self._outline is not None else False

    def _outline_command(self, name: str) -> Dict[str, Any]:
        """Run one outliner command by name, for a menu item or a shortcut.

        A command with no panel answers in words rather than doing nothing: the outliner only
        exists once something is loaded, and a dead key is indistinguishable from a broken one.
        """
        tab = self._outline
        if tab is None:
            self.report_status("hierarchy: no outliner yet, load an asset first")
            return {}
        call = getattr(tab, name, None)
        if not callable(call):
            self.report_status("hierarchy: no such command {0}".format(name))
            return {}
        return call() or {}

    def _sync_outline_actions(self) -> None:
        """Gray the Hierarchy menu out when there is no tree to run a command on."""
        available = self._outline is not None
        for action in (self.action_outline_focus, self.action_outline_draw,
                       self.action_outline_undraw, self.action_outline_all,
                       self.action_outline_clear, self.action_outline_locate,
                       self.action_outline_open, self.action_outline_close):
            action.setEnabled(available)

    # ---------------------------------------------------------- render menu
    def refresh_render_menu(self) -> None:
        """Rebuild the Render submenus from whatever the controller reports.

        The viewport tab owns the switch surface, so the menu reads its live
        capability lists instead of asking the controller a second time.  An
        empty list means the controller exposes no such accessor and the submenu
        says so rather than offering a control that does nothing.
        """
        tab = self._viewport
        groups: Dict[str, List[QAction]] = {}
        unavailable: Dict[str, str] = {}
        for key, menu in (("channel", self.channel_menu),
                          ("backend", self.backend_menu),
                          ("granularity", self.granularity_menu),
                          ("color", self.color_menu),
                          ("layers", self.layers_menu)):
            menu.clear()
            if tab is None:
                menu.addAction(_label("(no viewport)")).setEnabled(False)
                unavailable[key] = "viewport"
                continue
            names, current, state = self._render_options(key, tab)
            if not names:
                # The submenu says what is true instead of silently offering
                # nothing: an empty menu cannot be told apart from a broken one
                # by a person, and a test must be able to tell "the controller
                # exposes no such accessor" from "the menu was never built".
                menu.addAction(_label("(not offered by controller)")).setEnabled(False)
                unavailable[key] = "controller"
                continue
            for name in names:
                # ``name`` is the controller's own id (``vertex_normal``, ``compute``,
                # ``bvh_box``).  It goes on the action as data and only the text is Title
                # Cased, so the switch still routes on the underscored spelling and
                # :meth:`render_menu_state` keeps reporting ids rather than labels.
                action = QAction(theme.option_label(name), menu)
                action.setData(str(name))
                action.setCheckable(True)
                if key == "layers":
                    action.setChecked(bool(state.get(str(name), False)))
                else:
                    action.setChecked(str(name) == str(current))
                action.triggered.connect(
                    lambda _checked=False, key=key, name=str(name):
                    self._apply_render_option(key, name))
                menu.addAction(action)
            groups[key] = list(menu.actions())
        self._render_actions = groups
        self._render_unavailable = unavailable
        if tab is not None:
            self.action_continuous.blockSignals(True)
            self.action_continuous.setChecked(tab.idle_stop_enabled())
            self.action_continuous.blockSignals(False)
            # The overlay checkbox follows the tab for the same reason the idle halt does: the
            # viewport owns the switch, and a holder that refused it must not be reported as a
            # tick.  Signals are blocked because this is a copy of the truth and not a user click
            # -- letting it through would push the value straight back down the door.
            # Render Settings itself is never cleared: unlike the five groups above, its two rows
            # belong to this window and not to whatever the session happens to report.
            self.action_highlight_selection.blockSignals(True)
            self.action_highlight_selection.setChecked(
                bool(tab.selection_highlight_enabled()))
            self.action_highlight_selection.blockSignals(False)

    def _render_options(self, key: str, tab: Any):
        """(names, current, layer_state) for one submenu, all controller-fed.

        The vertex-color sub-mode used to come out of ``tab.controls``; that
        dropdown is off the corner now (:meth:`ViewportTab._force_semantic_color_mode`
        pins it to ``semantic``), so this menu reads it straight from the
        facade.  A user who still wants the raw lane gets it here, not from
        the HUD.
        """
        values = tab.controls.values()
        if key == "channel":
            return tab.available_channels(), tab.channel(), {}
        if key == "backend":
            return _menu_items(values.get("backends")), values.get("backend"), {}
        if key == "granularity":
            return (_menu_items(values.get("granularities")),
                    values.get("granularity"), {})
        if key == "color":
            facade = self._controller
            modes = facade_value(facade, ("color_modes", "vertex_color_modes")) or []
            current = facade_value(facade, ("color_mode", "vertex_color_mode")) or ""
            return _menu_items(modes), str(current), {}
        return values.get("layer_names") or [], "", values.get("layers") or {}

    def render_menu_state(self) -> Dict[str, Any]:
        """Checkable state of the Render menu, for tests and bug reports.

        All five groups are always present, along with the two Render Settings
        switches -- ``idle_stop`` and ``selection_highlight`` -- which are reported
        as plain booleans because they name a switch rather than a choice from a
        controller list.  ``granularity`` is the voxel cell vs
        brick switch (contract 10.67), read from the same corner state the HUD
        dropdown writes.  ``unavailable`` names the groups that
        could not be filled and why (``"controller"`` when the live session exposes
        no such accessor, ``"viewport"`` when there is no tab to ask), which is a
        different fact from "the group is empty" and the only way a test can check
        the menu without hardcoding what this build of the controller offers.
        """
        out: Dict[str, Any] = {}
        for key, actions in self._render_actions.items():
            out[key] = {str(action.data() if action.data() is not None
                                else action.text()): bool(action.isChecked())
                        for action in actions}
        for key in ("channel", "backend", "granularity", "color", "layers"):
            out.setdefault(key, {})
        out["idle_stop"] = bool(self.action_continuous.isChecked())
        # The overlay is a checkbox, not a controller-fed group, so it is reported beside the
        # idle halt rather than inside ``layers``: it is independent of the ``selection_hull``
        # debug layer and both can be on at once.  Read from the action, which
        # :meth:`refresh_render_menu` keeps equal to what the viewport actually holds.
        out["selection_highlight"] = bool(self.action_highlight_selection.isChecked())
        out["unavailable"] = dict(self._render_unavailable)
        return out

    def _apply_render_option(self, key: str, name: str) -> None:
        """Route one menu choice through the viewport and the controller."""
        tab = self._viewport
        if tab is None:
            self.report_status("no viewport tab")
            return
        if key == "channel":
            if not tab.set_channel(name):
                self.report_status("channel '%s' refused by controller" % name)
            else:
                self.report_status("channel: %s" % name, 4000)
                self._push_selection()
        elif key == "backend":
            error = tab.select_backend(name)
            self.report_status(error or ("voxel backend: %s" % name))
        elif key == "granularity":
            error = tab.select_granularity(name)
            self.report_status(error or ("voxel granularity: %s" % name))
        elif key == "color":
            # Marked as the person's own choice, which is what stops the next attach from
            # pinning the sub-mode back to the viewer default.
            error = tab.select_color_mode(name, chosen_by_user=True)
            self.report_status(error or ("vertex color: %s" % name))
        else:
            wanted = not bool(tab.controls.layer_state().get(name, False))
            error = tab.toggle_layer(name, wanted)
            self.report_status(error or ("debug layer %s: %s"
                                         % (name, "on" if wanted else "off")))
        # One door for every branch.  The menu refreshes itself when it is opened, so the route
        # that skipped it stayed invisible until a person clicked the menu -- and
        # :meth:`render_menu_state` is read by a test and by a bug report without anyone opening
        # it, where a tick still naming the previous channel is a wrong answer on the record.
        self.refresh_render_menu()

    def _on_idle_stop(self, checked: bool) -> None:
        if self._viewport is not None:
            self._viewport.set_idle_stop_enabled(bool(checked))
        self.report_status("stop rendering when still: %s"
                           % ("on" if checked else "off"), 4000)

    def _on_selection_highlight(self, checked: bool) -> None:
        """Send the overlay switch down the viewport door and report what came back.

        The viewport owns the state, so the menu is refreshed from it rather than from the click:
        a frame source that has no such door yet still holds the value and says so, and the tick a
        person sees is that held value.  Turning the overlay on also hands over the current
        selection, because a switch with no ids behind it has nothing to wash and would read as a
        dead control; turning it off sends nothing, which leaves the selection aware debug layers
        on the list the controller already fed them.
        """
        tab = self._viewport
        if tab is None:
            self.report_status("no viewport tab")
            return
        on = bool(tab.set_selection_highlight_enabled(bool(checked)))
        if on:
            tab.push_selection_highlight(self.selected_nodes)
        note = str(tab.selection_highlight_note() or "")
        line = "highlight selected representation: %s" % ("on" if on else "off")
        self.report_status("%s (%s)" % (line, note) if note else line, 6000)
        self.refresh_render_menu()

    def _on_fit_view(self) -> None:
        if self._viewport is None:
            return
        if self._viewport.fit_to_bounds():
            self.report_status("viewport fitted to asset bounds", 3000)
        else:
            self.report_status("fit view: no bounds from controller", 3000)

    # ------------------------------------------------------------- controller
    @property
    def controller(self) -> Any:
        return self._controller

    def set_controller(self, controller: Any) -> None:
        """Swap the facade (used when dev4's real controller arrives)."""
        wrapped = wrap_controller(controller)
        if wrapped is None or wrapped is self._controller:
            return
        self._controller = wrapped
        for widget in (self._outline, self._viewport, self._materials, self._advanced):
            if widget is not None:
                binder = getattr(widget, "set_controller", None)
                if callable(binder):
                    binder(wrapped)
        if self._loaded_path:
            # The swap reloads the same asset on the new session.  A controller can be
            # installed from a path that never enters an event loop (the launch check,
            # a test fixture), so this caller uses the bounded hand driven wait instead
            # of leaving the window showing the old session's data.
            self.open_path(self._loaded_path, wait_ms=LOAD_AWAIT_MS)
        self.refresh_render_menu()

    # ----------------------------------------------------------- status report
    def report_status(self, message: str, timeout_ms: int = 8000) -> str:
        """Show one ASCII line in the status bar and keep it in the log."""
        text = str(message).strip()
        if not text:
            return ""
        self.statusBar().showMessage(text, int(timeout_ms))
        self._status_log.append(text)
        del self._status_log[:-24]
        return text

    def status_messages(self) -> List[str]:
        """Recent status lines, oldest first (tests assert on degradation)."""
        return list(self._status_log)

    def controller_error(self) -> str:
        """A controller side failure the bridge swallowed on a read."""
        value = getattr(self._controller, "last_error", "")
        if callable(value):
            try:
                value = value()
            except Exception:
                return ""
        return str(value or "")

    # ------------------------------------------------------------------- tabs
    def add_tab(self, kind: str, title: Optional[str] = None,
                requested: bool = False) -> QWidget:
        """Create (or raise) a tab of ``kind`` and return its content widget.

        ``requested`` says a person asked for this tab -- the Tabs menu is the only caller that
        says it -- which is what lets :meth:`DockManager.restore` keep a panel the archive put
        away open instead of un-asking a click nobody recorded.
        """
        if kind not in TAB_KINDS:
            raise ValueError("unknown tab kind: {0}".format(kind))
        default_title = TAB_KINDS[kind][1]
        title = title or default_title
        existing = self._tabs.get(kind)
        if existing is not None and self.docks.panel(existing) is not None:
            self.docks.raise_tab(existing)
            return self.docks.content(existing)

        content = self._create_content(kind, title)
        tab_id = self.docks.add_tab(kind, title, content, select=True)
        if requested:
            self.docks.mark_requested(tab_id)
        self._tabs[kind] = tab_id
        self._sync_view_actions()
        return content

    def _create_content(self, kind: str, title: str) -> QWidget:
        if kind == "hierarchy":
            return self._ensure_hierarchy()
        if kind == "viewport":
            return self._ensure_viewport()
        if kind == "material":
            return self._ensure_materials()
        if kind == "advanced_render":
            return self._ensure_advanced()
        raise ValueError(kind)

    def _ensure_hierarchy(self) -> HierarchyOutlineTab:
        if self._outline is not None:
            return self._outline
        # Panels are built parentless and mounted by the tab code, which reparents
        # them into the window's own tree.  They must not be constructed with
        # ``parent=self``: a parented panel that a path builds without ever mounting
        # (selection handling only needs the object) is laid out inside the window
        # and paints over its content as soon as the window is shown.  A parentless
        # widget is a top level window to Qt, so the ones that never get a tab are
        # released explicitly in :meth:`_release_widgets`.
        tab = HierarchyOutlineTab(controller=self._controller)
        tab.selection_changed.connect(self._on_outline_selection)
        tab.focus_requested.connect(self._on_outline_focus)
        tab.draw_changed.connect(self._on_outline_draw)
        tab.node_activated.connect(self._on_node_activated)
        # Every refusal, degraded bundle and capped subtree is reported here rather than
        # silently shrinking the tree, which is what the ruling asked for.
        tab.status_message.connect(self.report_status)
        self._outline = tab
        self._sync_outline_actions()
        # The tab built its rows inside its own constructor, before the slot above existed.
        tab.reannounce()
        return tab

    def _ensure_viewport(self) -> ViewportTab:
        if self._viewport is not None:
            return self._viewport
        tab = ViewportTab(controller=self._controller,
                          camera=self._injected_camera)
        # A frame that cannot be produced must be visible in the status bar the
        # moment it happens, not only the next time the status line refreshes.
        tab.render_failed.connect(self._on_render_failed)
        # Capability lists can appear with the first real frame (the controller
        # builds its renderer lazily), so the menu follows the tab's signal.
        tab.capabilities_changed.connect(self._on_capabilities_changed)
        # The viewport's right click menu asks; the window is the only thing that can name
        # a file, because the dialog and the suggested name belong to the session rather
        # than to a frame. Without this the menu's "Save the image..." item was a door
        # with nothing behind it.
        tab.capture_requested.connect(self._on_save_image)
        tab.fidelity_notes_changed.connect(self._on_fidelity_notes)
        if self._injected_renderer is not None:
            tab.set_renderer(self._injected_renderer)
        self._viewport = tab
        return tab

    def _on_render_failed(self, message: str) -> None:
        """Surface one viewport frame failure, once per distinct message.

        A frame source that refused because the session holds no asset is not a failure and
        never reaches this slot as one (``ViewportTab._apply_frame`` keeps it in
        :meth:`ViewportTab.idle_note`).  The guard stays anyway: a controller whose refusal
        arrives through another route must not turn an empty window into a red line, because
        the two claims have to stay distinguishable in the log a report is built from.
        """
        text = str(message or "")
        if not text:
            return
        if status_text.is_not_loaded(text):
            note = status_text.not_loaded_note(text)
            if note != self._viewport_note:
                self._viewport_note = note
                self.report_status(note, 6000)
            return
        if text == self._viewport_error:
            return
        self._viewport_error = text
        self.report_status(text)

    def _on_capabilities_changed(self, _state: Any = None) -> None:
        """Rebuild the Render menu when the controller starts offering more.

        The controller builds its renderer on the first frame, so a capability list
        that was empty at load time can fill in right after.  Rebuilding only on a
        reported change keeps the menu from being reconstructed every frame.
        """
        self.refresh_render_menu()

    def _ensure_materials(self) -> MaterialEditorTab:
        if self._materials is not None:
            return self._materials
        tab = MaterialEditorTab(controller=self._controller)
        tab.error.connect(self._on_editor_error)
        # A material is not a panel-private note: it is an input to the next frame.  Both
        # signals reach the same slot because loading a .T3D changes rows the editor never
        # exposed, and the viewport decides when to spend the request, so a slider drag
        # between two frames costs one hand-off instead of one per value.
        tab.material_changed.connect(self._on_material_edited)
        tab.material_loaded.connect(self._on_material_edited)
        self._materials = tab
        return tab

    def _on_material_edited(self, *_args: Any) -> None:
        """Tell the viewport its next frame has to be drawn from the edited table."""
        tab = self._viewport
        if tab is None:
            # No viewport built yet: it reads the controller when it is, so there is
            # nothing stale to mark and no reason to build a tab the user has not asked for.
            return
        asker = getattr(tab, "request_material_sync", None)
        if callable(asker):
            asker()

    # ---------------------------------------------------------- advanced render
    def _ensure_advanced(self) -> AdvancedRenderTab:
        """Build the Advanced Render panel, which nothing except this call creates.

        This is the one tab kind the window refuses to mount at startup, and the reason is the
        archive rather than the layout: :meth:`DockManager.restore` pushes a panel the persisted
        arrangement did not cover through ``apply_layout_mode`` and then shows it, so a panel that
        exists and is merely hidden comes back on the next launch.  Not building it is the only
        durable "hidden by default".  The parameter values are never persisted at all -- SPEC 8
        limits this repository's QSettings traffic to the dock layout, and the panel's own docstring
        states the rule the tests enforce.

        Calling it twice returns the same widget, so a second Tabs menu click raises the panel that
        is already mounted instead of stacking a second one.
        """
        if self._advanced is not None:
            return self._advanced
        tab = AdvancedRenderTab(controller=self._controller)
        tab.error.connect(self._on_arp_error)
        # The panel never reaches for the canvas: a change the session took is announced here and
        # the window decides what a redraw costs, exactly as it does for a material edit.
        tab.frames_requested.connect(self._on_arp_frames_requested)
        self._advanced = tab
        return tab

    def _on_arp_error(self, message: str) -> None:
        """One refused ARP parameter: the row already rolled back, the bar says why."""
        text = str(message or "").strip()
        if text:
            self.report_status("arp: " + text, 6000)

    def _on_arp_frames_requested(self, *_args: Any) -> None:
        """The session took a parameter, so the next viewport frame has to be drawn with it."""
        tab = self._viewport
        if tab is None:
            return
        # ``request_arp_sync`` is the door the render side owns for re-reading the parameter table
        # before a frame (the material panel's equivalent is ``request_material_sync``); until it
        # exists, marking the frame dirty is the honest half: the redraw happens, from whatever the
        # renderer already holds.
        asker = getattr(tab, "request_arp_sync", None)
        if not callable(asker):
            asker = getattr(tab, "mark_dirty", None)
        if callable(asker):
            asker()

    def advanced_state(self) -> Dict[str, Any]:
        """The Advanced Render block of :meth:`snapshot`.

        ``created`` and ``dirty`` are shell facts and answer for a window whose Qt side is gone;
        ``visible`` is a dock question, so it reads ``False`` once :meth:`dispose` has run.  The
        distinction the shape exists for is the one SPEC 8 asks a test to make: a panel that was
        never built and a panel that was built and hidden are both invisible, and only ``created``
        says which.
        """
        tab = self._advanced
        if tab is None:
            return {"created": False, "visible": False, "dirty": 0, "state": {}}
        state = tab.panel_state()
        visible = False
        if not self._disposed:
            tab_id = self._tabs.get("advanced_render")
            panel = self.docks.panel(tab_id) if tab_id is not None else None
            visible = bool(panel.isVisibleTo(self)) if panel is not None else False
        return {"created": True, "visible": visible,
                "dirty": int(state.get("dirty", 0)), "state": state}

    def hierarchy_tab(self) -> Optional[HierarchyOutlineTab]:
        return self._outline

    def viewport_tab(self) -> Optional[ViewportTab]:
        return self._viewport

    def material_tab(self) -> Optional[MaterialEditorTab]:
        return self._materials

    def advanced_render_tab(self) -> Optional[AdvancedRenderTab]:
        """The panel a Tabs menu click built, or ``None`` while nobody asked for it.

        A reader, never a builder: :meth:`_ensure_advanced` is the only door that mounts it, so no
        accessor, status refresh or snapshot can bring the tab into being by accident.
        """
        return self._advanced

    def outline_tab(self) -> Optional[HierarchyOutlineTab]:
        """``hierarchy_tab`` under the name that matches what the panel now is."""
        return self._ensure_hierarchy()

    def tab_titles(self) -> List[str]:
        return self.docks.tab_titles()

    def tab_ids(self) -> List[str]:
        return self.docks.tab_ids()

    def close_tab(self, tab_id: str) -> bool:
        for kind, known in list(self._tabs.items()):
            if known == tab_id:
                self._tabs.pop(kind, None)
        return self.docks.close_tab(tab_id)

    def set_layout_mode(self, mode: str) -> str:
        if mode not in LAYOUT_MODES:
            raise ValueError("unknown layout mode: {0}".format(mode))
        self.docks.set_layout_mode(mode)
        for name, action in self.action_layouts.items():
            action.setChecked(name == mode)
        return mode

    def layout_mode(self) -> str:
        return self.docks.layout_mode()

    # ---------------------------------------------------------------- loading
    def open_path(self, path: str, wait_ms: int = 0) -> Dict[str, Any]:
        """Start a background load of ``path``; the tabs refresh when it reports.

        CONTRACT.md section 5 puts the decode on a worker thread and asks the window
        for a loading state instead of a blocked UI.  This method therefore hands the
        path to the controller's own background command, watches the controller's own
        readiness report from a QTimer, and only then runs the refresh that used to
        happen inline.  Every entry point (menu, drop, ``--load``, reload, controller
        swap) comes through here, which is what keeps one in-flight load and exactly
        one finished state.

        ``wait_ms`` is the documented escape for a caller that has no event loop to
        hand the timer to (:func:`atreeviewer.app.launch_once`, the controller swap
        reload).  It drives the same readiness poll by hand; the decoding still happens
        on the controller's worker thread, and a load that has not reported when the
        wait ends is reported as failed rather than left silently pending.

        Returns the controller's load summary once the asset is in, ``{}`` when the
        load was refused or did not start.  A second call while one load is in flight
        is refused with a visible status line: two half-initialised states never
        coexist.
        """
        started = self._start_load(path)
        if not started.get("started"):
            return {}
        if started.get("mode") == "sync" or int(wait_ms) > 0:
            self.wait_for_load(int(wait_ms) if int(wait_ms) > 0 else LOAD_AWAIT_MS)
        state = self._load_state
        if state.get("phase") == "ready":
            summary = state.get("summary")
            return dict(summary) if isinstance(summary, dict) else {}
        return {"pending": True, "path": str(path),
                "mode": str(state.get("mode", ""))}

    def _start_load(self, path: str) -> Dict[str, Any]:
        """Hand one path to the controller's background load, or say why not."""
        if self._disposed:
            # A queued drop or a late menu activation after teardown: there is no
            # widget left to refresh, and asking for one raises inside Qt.
            self._last_error = "window disposed"
            return {"started": False, "reason": "disposed"}
        if not path:
            return {"started": False, "reason": "no path"}
        if not _supported(path):
            self._last_error = "unsupported file type: {0}".format(path)
            self.report_status(self._last_error, 6000)
            return {"started": False, "reason": "unsupported"}
        if self._load_state.get("phase") == "running":
            # Single flight rule: the load already in progress owns the session, so a
            # second path is refused with a report instead of racing the first.  The
            # existing state is left untouched, which is what keeps the window from
            # holding two half-initialised assets.
            busy = str(self._load_state.get("path") or path)
            note = status_text.load_refused(
                "{0} is still loading".format(os.path.basename(busy) or busy))
            self._load_rejections += 1
            self._load_state["rejected"] = note
            self._load_state["rejected_path"] = str(path)
            self._last_error = note
            self.report_status(note, 8000)
            return {"started": False, "reason": "busy"}
        self._last_error = ""
        async_capable = supports_async_load(self._controller)
        reply: Dict[str, Any] = {}
        if async_capable:
            try:
                reply = start_async_load(self._controller, str(path))
            except Exception as exc:
                # dev4's own refusal arrives here ("an async load of ... is still
                # running, run 'wait' first"): quote the controller, keep the loaded
                # asset, and start nothing.
                note = _one_line("{0}: {1}".format(type(exc).__name__, exc))
                self._load_rejections += 1
                self._last_error = note
                if self._load_state:
                    self._load_state["rejected"] = note
                    self._load_state["rejected_path"] = str(path)
                self.report_status(status_text.load_refused(note), 8000)
                return {"started": False, "reason": "refused"}
            if not reply.get("pending"):
                # The command exists but nothing was queued.  Loading inline is still
                # correct, but only with the mode reported.
                async_capable = False
        state: Dict[str, Any] = {
            "path": str(path),
            "mode": "async" if async_capable else "sync",
            "phase": "running",
            "clock0": time.perf_counter(),
            "elapsed_ms": 0.0,
            "polls": 0,
            "worker": str(reply.get("thread") or ""),
            "backend": str(reply.get("backend") or ""),
            "error": "",
            "summary": {},
            "rejected": "",
            "rejected_path": "",
        }
        self._load_state = state
        self.report_status("loading {0} ...".format(
            os.path.basename(str(path))), 0)
        # The viewport has to hear about this even though nothing about it is drawn: its idle
        # note is written by its frame paths, a running decode gives the pump no reason to draw,
        # and the sentence standing there is the offer to load the file this call just started.
        self._refresh_viewport_note()
        if not async_capable:
            self._report_sync_fallback()
            self._load_sync(path)
            return {"started": True, "mode": "sync"}
        self._arm_load_timer()
        return {"started": True, "mode": "async"}

    def _report_sync_fallback(self) -> None:
        """State once, out loud, that this session has no background load.

        A silent fallback would make the CONTRACT.md section 5 guarantee untestable
        and unreadable: the mode is in :meth:`load_state` and the reason is in the
        status bar.
        """
        if self._sync_load_reported:
            return
        self._sync_load_reported = True
        self.report_status(
            "controller has no background load: loading synchronously", 6000)

    def _load_sync(self, path: str) -> None:
        """The explicit synchronous fallback, same completion handler as async."""
        try:
            result = facade_call(self._controller,
                                 ("load", "open_file", "open_path", "load_file"),
                                 str(path))
        except Exception as exc:
            self._fail_load(exc)
            return
        self._finish_load(result if isinstance(result, dict) else {})

    def _arm_load_timer(self) -> None:
        timer = self._load_timer
        if timer is None:
            timer = QTimer(self)
            timer.setInterval(int(LOAD_POLL_MS))
            timer.timeout.connect(self._poll_load)
            self._load_timer = timer
        timer.start()

    def _stop_load_timer(self) -> None:
        timer = self._load_timer
        if timer is None:
            return
        try:
            timer.stop()
        except Exception:  # pragma: no cover - wrapper already gone
            pass

    def _poll_load(self) -> None:
        """Collect the background load once the controller reports it finished."""
        state = self._load_state
        if self._disposed or state.get("phase") != "running":
            self._stop_load_timer()
            return
        state["polls"] = int(state.get("polls", 0)) + 1
        state["elapsed_ms"] = self._load_elapsed_ms()
        pending = async_load_pending(self._controller)
        if pending.get("running"):
            self._show_loading_progress()
            if float(state["elapsed_ms"]) >= LOAD_TIMEOUT_S * 1000.0:
                self._fail_load("load did not finish within {0:.0f} s"
                                .format(LOAD_TIMEOUT_S))
            return
        self._stop_load_timer()
        try:
            summary = await_async_load(self._controller, LOAD_TIMEOUT_S)
        except Exception as exc:
            # A failed background load is the controller's report, not a crash: the
            # asset that is already loaded stays loaded.
            self._fail_load(exc)
            return
        self._finish_load(summary if isinstance(summary, dict) else {})

    def _load_elapsed_ms(self) -> float:
        clock0 = float(self._load_state.get("clock0", 0.0) or 0.0)
        if not clock0:
            return 0.0
        return round((time.perf_counter() - clock0) * 1000.0, 3)

    def _show_loading_progress(self) -> None:
        """Keep the loading line honest while the worker runs (adds no log entry)."""
        name = os.path.basename(str(self._load_state.get("path") or ""))
        try:
            self.statusBar().showMessage("loading {0} ... {1:.0f} ms".format(
                name, self._load_elapsed_ms()), 0)
        except Exception:  # pragma: no cover - status bar gone with the window
            pass

    def _refresh_viewport_note(self) -> None:
        """Ask the viewport to re-read its empty-session sentence; nothing is drawn.

        :meth:`ViewportTab.refresh_idle_note` is the door: the tab's note follows the session, and
        the session's answer about a load changes when *this* window starts or ends one.  Both ends
        of the wait are covered -- a started load must stop offering the file it is opening, and a
        load that ended in a refusal must stop promising a frame that is never coming.
        """
        tab = self._viewport
        if tab is None:
            return
        try:
            tab.refresh_idle_note()
        except Exception:  # pragma: no cover - a tab torn down under the window has no note
            pass

    def _fail_load(self, error: Any) -> None:
        """Turn any load rejection into exactly one readable status line."""
        if isinstance(error, BaseException):
            text = "{0}: {1}".format(type(error).__name__, error)
        else:
            text = str(error)
        for prefix in ("CommandError: async load failed: ", "async load failed: "):
            if prefix in text:
                text = text.split(prefix, 1)[1]
                break
        line = _one_line(text)
        state = self._load_state
        state["phase"] = "failed"
        state["error"] = line
        state["elapsed_ms"] = self._load_elapsed_ms()
        self._last_error = line
        self._stop_load_timer()
        self._refresh_viewport_note()
        self.report_status(status_text.load_failure(line), 8000)

    def _finish_load(self, summary: Dict[str, Any]) -> None:
        """Adopt a reported load: the one place a dependent tab is refreshed."""
        state = self._load_state
        self._loaded_path = str(state.get("path") or self._loaded_path or "")
        state["phase"] = "ready"
        state["elapsed_ms"] = self._load_elapsed_ms()
        state["error"] = ""
        state["summary"] = dict(summary)
        # A fresh asset starts with a clean boundary report: a violation recorded
        # against the previous controller must not follow it here.  Only this window's
        # lane is cleared -- another tab's session still has its own refusals to show.
        reset_boundary_shape_note(facade=controller_target(self._controller))
        self._viewport_error = ""
        # ... and the empty session note goes with it: a loaded asset has its own
        # state to report.
        self._viewport_note = ""
        # ... and so do the notes of the previous asset's frames: they describe a
        # renderer that may not even be the one drawing this file.
        self._frame_notes_seen = set()
        self._ensure_default_tabs()
        self._refresh_after_load(summary)
        self.loaded.emit(self._loaded_path)

    def load_state(self) -> Dict[str, Any]:
        """Report of the current or last load: mode, phase, timings, refusals.

        ``phase`` is ``running`` / ``ready`` / ``failed`` / ``abandoned`` (closed
        mid-load), ``mode`` says whether the
        session decoded on its own worker (``async``) or the window had to fall back
        to the synchronous command (``sync``, reported through
        :meth:`_report_sync_fallback`), ``worker`` names the thread that did the
        decoding, and ``rejections`` counts the loads this window refused because one
        was already in flight.  This is the loading state CONTRACT.md section 5 asks
        the UI to report.
        """
        out = dict(self._load_state)
        out.pop("clock0", None)
        out["pending"] = bool(out.get("phase") == "running")
        out["rejections"] = int(self._load_rejections)
        out["loaded_path"] = self._loaded_path or ""
        out["summary"] = None
        if out.get("phase") == "running":
            out["elapsed_ms"] = self._load_elapsed_ms()
        timer = self._load_timer
        polling = False
        if timer is not None:
            try:
                # After teardown the QTimer's C++ side is gone with the window, and a
                # report accessor must still answer for a disposed window.
                polling = bool(timer.isActive())
            except Exception:  # pragma: no cover - wrapper already delivered
                polling = False
        out["polling"] = polling
        return out

    def wait_for_load(self, timeout_ms: int = LOAD_AWAIT_MS) -> Dict[str, Any]:
        """Drive the readiness poll by hand until the load reports or time runs out.

        For callers that never enter ``QApplication.exec()``; only *where the polling is driven*
        differs from the timer, the worker thread is still the controller's.

        A ceiling of zero or less means "no ceiling of mine", not "give up now".  The caller who
        arrives here has usually computed a *remaining* budget, and a remainder that hit zero used
        to fall out of the loop on the first pass and write ``load did not finish within 0 ms``
        into the load report -- a failure this window invented about an asset that was still
        decoding, in front of the real answer the worker was about to give.  :meth:`_poll_load`
        carries the timeout that matters (:data:`LOAD_TIMEOUT_S`) and the controller's own refusal,
        so waiting on it cannot hang.  Returns :meth:`load_state`.
        """
        limit = max(0, int(timeout_ms))
        deadline = None if limit <= 0 else time.perf_counter() + limit / 1000.0
        while self._load_state.get("phase") == "running":
            self._poll_load()
            if self._load_state.get("phase") != "running":
                break
            if deadline is not None and time.perf_counter() >= deadline:
                self._fail_load("load did not finish within {0} ms".format(limit))
                break
            time.sleep(0.002)
        return self.load_state()

    def _ensure_default_tabs(self) -> None:
        """Hierarchy plus viewport exist after a load; materials too if present.

        The order below is the arrangement, not a detail: :class:`DockManager` groups by dock
        area and tabifies inside each group, so the viewport (left, built at startup) stands
        alone while the outliner and the material editor (right) share one tabbed group with
        the outliner as its head -- which is what ruling 10.42 asks a fresh window to look
        like: a frame you can see and the tree that describes it, both on screen.
        """
        self.add_tab("hierarchy", TAB_KINDS["hierarchy"][1])
        self.add_tab("viewport", TAB_KINDS["viewport"][1])
        if self._materials is None and self._has_materials():
            self.add_tab("material", TAB_KINDS["material"][1])
        if self._restore_layout and not self._layout_restored:
            self._layout_restored = True
            self.docks.restore()
        # ``add_tab`` raises what it adds and a restored arrangement carries the tab the last
        # session left up, so both of those put something other than the tree on top of the
        # right hand group.  A load is the moment the outliner is asked for -- it is the panel
        # that says what just arrived -- so the raise is said last, after the restore, and the
        # restored tab order is what loses.  Ruling 10.42 keeps the user's own tab choice for
        # every other moment.
        # Raising a panel the person put away is not the same courtesy as raising a tab they
        # merely switched off: :meth:`DockManager.raise_tab` treats a raise as a visibility route,
        # so doing it here un-hid the outliner on every load and wrote that back as the preference.
        # Saying the tree comes up is the View menu's job; the load only declines to contradict the
        # hiding, which is the arrangement as read.
        outline_id = self._tabs.get("hierarchy")
        if outline_id is not None and not self.docks.is_hidden(outline_id):
            self.docks.raise_tab(outline_id)

    def _material_table_for_flags(self):
        """The controller's material table, or ``None`` when there is nothing to read.

        ``None`` is a real answer and has to stay distinguishable from an empty table: it is
        what tells ``render.channels.map_presence`` the UI has no material information at all,
        as opposed to a session where every material simply has no texture assigned.
        """
        getter = getattr(self._controller, "materials", None)
        if not callable(getter):
            return None
        try:
            table = getter()
        except Exception:  # pragma: no cover - controller specific
            return None
        return table if table else None

    def _has_materials(self) -> bool:
        getter = getattr(self._controller, "materials", None)
        try:
            return bool(callable(getter) and getter())
        except Exception:  # pragma: no cover - defensive
            return False

    def _refresh_after_load(self, summary: Dict[str, Any]) -> None:
        if self._outline is not None:
            self._outline.rebuild()
        if self._viewport is not None:
            self._viewport.set_controller(self._controller)
            flags = {
                "has_tangents": bool(summary.get("has_tangents")),
                "has_vertex_colors": bool(summary.get("has_vertex_colors")),
                "num_tex_coords": int(summary.get("num_tex_coords", 0) or 0),
            }
            # The channel table decides its two map channels from the material state, so the
            # fallback list is handed the controller's table when it has one.  Without it
            # ``render.channels`` legitimately reports "no material information" and keeps
            # both channels as degrading entries; with it, an asset that assigns no texture
            # loses the channel instead of offering a flat white frame.
            table = self._material_table_for_flags()
            if table is not None:
                flags["materials"] = table
            self._viewport.apply_capabilities(flags)
            self._viewport.fit_to_bounds()
        if self._materials is not None:
            self._materials.refresh()
        self._select_root_by_default()
        # The tree is where the next command comes from, so a load leaves the keyboard there --
        # but only when the panel is on screen.  A person who put the outliner away asked for it
        # to stay away, and stealing focus back is not what "hidden" means.
        if self._outline is not None and self._outline.isVisible():
            self._outline.focus_tree()
        self._update_status()
        self._push_selection()
        self.refresh_render_menu()

    def _select_root_by_default(self) -> None:
        """Put the cursor on the first node of a fresh asset, and draw nothing.

        Ruling 10.42 splits these two: a load leaves the frame empty, so this exists to give
        the outliner somewhere to start reading from -- Space or Ctrl+D then puts that row on
        the frame.  The representation is still nobody's business here: the session answers for
        its default (CONTRACT.md section 9.5) and the row's context menu is the only place a
        user changes it.
        """
        if self._outline is None or self.selected_nodes:
            return
        node_ids = facade_call(self._controller, ("node_ids", "nodes")) or []
        root = int(node_ids[0]) if node_ids else 0
        self._outline.set_selected_nodes([root])

    def _update_status(self) -> None:
        stats = facade_call(self._controller, ("stats", "summary"), ) or {}
        published = stats.get("nodes") if isinstance(stats, dict) else None
        nodes = _node_count_or_unreported(published)
        if nodes is None:
            nodes = self._status_node_count()
        name = os.path.basename(self._loaded_path) if self._loaded_path else ""
        if not name:
            name = _published_asset_name(stats)
        idle = self._viewport.idle_note() if self._viewport is not None else ""
        fidelity = self._frame_note_summary()
        if idle and fidelity:
            note = "%s; %s" % (idle, fidelity)
        else:
            note = idle or fidelity
        message = status_text.session_line(
            name=name, nodes=nodes, tabs=len(self.docks.tab_ids()),
            layout=self.docks.layout_mode(), note=note)
        self.statusBar().showMessage(message)
        self._surface_frame_notes()
        self._surface_viewport_error()

    def _status_node_count(self) -> Optional[int]:
        """How many nodes the session line reports, or ``None`` when nothing answered.

        ``node_ids`` is a node verb: an empty session refuses it, which is the right reply to a
        typed command and the wrong one here, because this line is reached by routes an empty
        session has -- the timed status note expiring after startup, a layout switch, a selection
        in an outliner with no rows.  A report has no caller to hand an error back to, so a
        refusal used to leave a traceback in a Qt slot and a status bar stuck on the note that
        just expired.  ``draw_state`` is the state the controller documents the status line reads,
        and it answers 0 for "nothing loaded" instead of refusing, so an empty session still
        prints ``nodes 0``.

        What may not print as 0 is a session that never answered.  ``status_text.session_line``
        renders ``nodes not reported`` for ``None`` precisely because the two facts differ -- an
        asset with no nodes is empty, a session that did not reply is unknown -- and returning
        ``0`` from every failure path made that branch unreachable, which is contract 10.71's
        "an unstated value reads as an answer" in the one place the user looks for a count.  So a
        door that answered with something that is not a count, and a session that answers neither
        door, report ``None`` here; a refusal of the node verb is a refusal, not an empty asset.
        """
        state = facade_call(self._controller, ("draw_state",))
        published = state.get("nodes") if isinstance(state, dict) else None
        if published is not None:
            return _node_count_or_unreported(published)
        getter = getattr(self._controller, "node_ids", None)
        if not callable(getter):
            return None
        try:
            return len(getter())
        except Exception:
            return None

    def _frame_note_lines(self) -> List[str]:
        """The render layer's substitution notes for the frame on screen."""
        if self._viewport is None or not hasattr(self._viewport, "frame_notes"):
            return []
        try:
            lines = self._viewport.frame_notes()
        except Exception:
            return []
        return [str(line) for line in lines or ()]

    def _frame_note_summary(self) -> str:
        """The permanent line's tail: how many substitutions this frame was drawn from.

        A number rather than the text because the text is longer than the status bar and
        belongs in the log; the count has to stay visible, though, or a frame that quietly
        fell back to a placeholder reads as a clean one.
        """
        lines = self._frame_note_lines()
        return status_text.fidelity_summary(len(lines))

    def _surface_frame_notes(self) -> None:
        """Put each new fidelity note in the log, once."""
        self._publish_frame_notes(self._frame_note_lines())

    def _publish_frame_notes(self, lines: List[str]) -> None:
        """Put each new fidelity note in the log, once.

        Same dedup discipline as :meth:`_surface_viewport_error`: the notes persist across
        frames, so reprinting them every tick would bury the lines that are actual news.
        """
        status = self.statusBar()
        if hasattr(status, "setToolTip"):
            status.setToolTip("\n".join(lines))
        fresh = False
        for line in lines:
            if line in self._frame_notes_seen:
                continue
            self._frame_notes_seen.add(line)
            self.report_status("render note: %s" % line, 8000)
            fresh = True
        if fresh:
            # The permanent line carries the count, so it is wrong until it is rewritten.
            self._update_status()

    def _on_fidelity_notes(self, lines: Any) -> None:
        """React to the frame the viewport just drew, rather than to the next click.

        A substitution leaves a picture on screen, so nothing else in this window notices:
        no failure, no selection change, no repaint request.  The note signal is the only
        moment the count in the status bar can be kept honest.
        """
        self._publish_frame_notes([str(line) for line in lines or ()])

    def _surface_viewport_error(self) -> str:
        """Put the viewport's frame failure in the status bar, once per change.

        A controller that refuses the frame leaves a black viewport, which reads as
        a UI bug unless the reason is visible; repeating the same line every frame
        would be noise, so only a changed message is reported.  A CONTRACT.md
        section 10.1 boundary violation (a representation that crossed as a tuple
        instead of a dict) is reported the same way: the UI survived it, but the
        user and the test suite get to see that the controller owns the defect.
        """
        error = ""
        if self._viewport is not None:
            error = (self._viewport.frame_error()
                     or self._viewport.canvas_error()
                     or self._viewport.switch_error())
        note = boundary_shape_note(facade=controller_target(self._controller))
        if note:
            error = error or note
        if error and error != self._viewport_error:
            self._viewport_error = error
            self.report_status(error)
            return error
        # Nothing failed, there is just nothing to draw yet: say so, in the window's own
        # neutral words, and only when that state changed.  Requirement 4 of this phase is
        # precisely that this line and ``render failed:`` cannot be confused for one another.
        idle = self._viewport.idle_note() if self._viewport is not None else ""
        if idle != self._viewport_note:
            self._viewport_note = idle
            if idle and not self._loaded_path:
                self.report_status(idle, 6000)
        return error

    def loaded_path(self) -> Optional[str]:
        return self._loaded_path

    def last_error(self) -> str:
        return self._last_error

    # ------------------------------------------------------------- selection
    @property
    def selected_nodes(self) -> List[int]:
        return self._outline.selected_nodes() if self._outline is not None else []

    def set_selected_nodes(self, nodes: Sequence[int]) -> List[int]:
        if self._outline is None:
            self._ensure_hierarchy()
        return self._outline.set_selected_nodes(nodes)

    def _on_outline_selection(self, nodes: List[int]) -> None:
        """Announce a selection change, and nothing to the frame.

        The outliner has already written the selection to the session
        (:meth:`HierarchyOutline._push_to_session`).  Ruling 10.42 separates that from the
        draw set: selecting a row marks where you are in the tree, it does not put geometry
        on the screen, so this path re-reports status and leaves the viewport alone.  Only
        :meth:`_on_outline_draw` re-reads the render list.

        The one viewport call this path makes is the selected-representation overlay, and it is
        not the exception 10.42 forbids.  The render list is read back from the session by
        :meth:`_push_selection` and is never derived from the selection, so the set of geometry on
        the frame cannot move here; what moves is a wash drawn over rows the session already said
        to draw, and only while the person holds the switch on.  A redraw of what is already drawn
        is the ruling's own wording of "selecting marks where you are", not a second draw door.
        """
        self.selection_changed.emit(list(nodes))
        tab = self._viewport
        if tab is not None and self.action_highlight_selection.isChecked():
            tab.push_selection_highlight(list(nodes))
        self._update_status()

    def _on_outline_focus(self, payload: Dict[str, Any]) -> None:
        """Fly the viewport camera to the box the outliner asked to locate (ruling 10.36).

        The outliner never touches the camera: it names a box and this is the one place
        allowed to hand it to the viewport, which keeps the framing rule with the session.
        A flight the viewport could not start is a status line, not a silent no-op.
        """
        tab = self._viewport
        bounds = payload.get("bounds") if isinstance(payload, dict) else None
        if tab is None or not bounds:
            return
        reason = str(payload.get("reason") or "")
        if not tab.fly_to_bounds(bounds, reason):
            note = str(tab.flight_state().get("note") or "")
            self.report_status(note or "the viewport refused the camera flight")

    def _on_outline_draw(self, payload: Any = None) -> None:
        """Re-read the frame after the draw set moved, however it moved (ruling 10.42).

        The payload is the outliner's own report -- which rows, whether a branch went with
        them, and whether the session refused -- and the camera has no say in it.  The
        triples are read back from the session rather than assembled here so the viewport
        cannot end up holding a list the controller does not agree with.
        """
        self._push_selection()
        self._update_status()

    def _on_node_activated(self, node: int) -> None:
        if self._viewport is not None:
            self._viewport.mark_dirty()

    def _push_selection(self) -> None:
        """Hand the viewport the triples the session says to draw.

        The retired picker assembled this list from its own copy of the representation
        rule, which section 10.2 forbids in the UI: the draw list is read back from the
        session, so it also works with the outliner tab closed and undrawn nodes need no
        filter here because the controller never put them in the list.
        """
        if self._viewport is None:
            return
        items, note = render_triples(self._controller)
        if note:
            self.report_status("draw list: {0}".format(note))
        self._viewport.set_render_items(items)

    # ------------------------------------------------------------- injection
    def set_renderer(self, renderer: Any) -> Any:
        """Inject dev2's ViewerRenderer (integration step)."""
        self._injected_renderer = renderer
        if self._viewport is None:
            self.add_tab("viewport", TAB_KINDS["viewport"][1])
        self._viewport.set_renderer(renderer)
        return renderer

    def set_camera(self, camera: Any) -> Any:
        self._injected_camera = camera
        if self._viewport is not None:
            self._viewport.set_camera(camera)
            self._viewport.fit_to_bounds()
        return camera

    def attach_viewport_canvas(self) -> Optional[QWidget]:
        """Create the rendercanvas widget for the viewport, if available."""
        if self._viewport is None:
            self.add_tab("viewport", TAB_KINDS["viewport"][1])
        return self._viewport.ensure_render_canvas()

    # ------------------------------------------------------------------ misc
    def _on_layout_mode(self, mode: str) -> None:
        for name, action in self.action_layouts.items():
            action.setChecked(name == mode)
        self.docks.record_arrangement()
        self._update_status()

    def _on_balance_note(self, note: str) -> None:
        """Read the dock manager's balance note out to the person using the window.

        The note is already in :meth:`MainWindow.snapshot`, which is where a test or a
        post-mortem looks; someone watching the screen only sees a panel whose rows were cut.  The
        line is the note verbatim under a source prefix -- the note names the dock whose rows took
        the room, the pixels and the dock that paid them (ruling 10.115), so every number in the
        status bar here carries its own provenance and none of it is the window's minimum or a
        controller value in disguise.
        """
        text = str(note or "").strip()
        if not text:
            return
        self.report_status("layout note: " + text, 8000)

    def _on_reset_layout(self) -> None:
        self.docks.clear_persisted()
        self.docks.apply_layout_mode("tabs")
        self.set_layout_mode("tabs")

    def _on_load_clicked(self) -> None:
        path = _prompt_open_path(self, self._loaded_path)
        if path:
            # Entry point 1 of 3 (menu): the same background load as the drop and the
            # command line switch, no separate code path.
            self.open_path(path)

    def _on_reload_clicked(self) -> None:
        if self._loaded_path:
            # Reload is a load: the event loop is running when a person asks for it, so
            # the readiness timer is what collects it.
            self.open_path(self._loaded_path)

    def _on_save_image(self) -> None:
        """File > Save render image...: hand a path to the viewport and report the line.

        The window never touches pixels: :meth:`ViewportTab.capture_png` owns the doors
        that reach the frame source, because the viewport is what knows whether a renderer
        is attached and what it can read back.  A cancelled dialog reports nothing -- the
        user asked for no file -- and a refusal is reported in the status bar, never as a
        dialog that steals focus.
        """
        if self._viewport is None:
            self.report_status(status_text.image_refused(
                "this window has no viewport tab open"), 6000)
            return
        path = _prompt_save_path(self, self.suggested_image_path())
        if not path:
            return
        saved, line = self._viewport.capture_png(path)
        if not saved:
            self.report_status(line, 8000)
            return
        self._saved_image_path = saved
        info = self._viewport.last_capture()
        line = status_text.image_saved(
            saved, info.get("width"), info.get("height"), info.get("bytes"))
        note = str(info.get("note") or "")
        if note:
            # The file exists, so this is not a refusal; it is the delivery rule's other half --
            # the export says which door gave the pixels instead of reporting a clean save.
            line = "%s; %s" % (line, note)
        self.report_status(line, 8000)

    def suggested_image_path(self) -> str:
        """The name the save dialog starts with, next to the file being viewed.

        Derived from the loaded asset so an export of ``Tree_D.atree`` offers
        ``Tree_D_render.png`` beside it; with no asset loaded the window still offers a
        usable name rather than an empty field.
        """
        stem = ""
        directory = ""
        if self._loaded_path:
            full = str(self._loaded_path)
            stem = os.path.splitext(os.path.basename(full))[0]
            directory = os.path.dirname(full)
        elif self._saved_image_path:
            directory = os.path.dirname(str(self._saved_image_path))
        if not directory or not os.path.isdir(directory):
            directory = ""
        slug = ascii_slug(stem) if stem else ""
        name = "{0}_render.png".format(slug) if slug else "render.png"
        return os.path.join(directory, name) if directory else name

    def _on_close_active_tab(self) -> None:
        active = self.docks.active_tab()
        if active:
            self.close_tab(active)

    def _on_quit(self) -> None:
        self.close()

    def _on_editor_error(self, message: str) -> None:
        self.statusBar().showMessage("material: " + message, 6000)

    def about_text(self) -> str:
        return (
            "ATreeViewer\n"
            "Interactive viewer for AssemblyTree (.atree) assets.\n"
        )

    def _on_about(self) -> None:
        QMessageBox.about(self, "About ATreeViewer", self.about_text())

    # ----------------------------------------------------------- drag and drop
    def dragEnterEvent(self, event) -> None:  # noqa: N802 - Qt naming
        if _event_has_supported_file(event):
            event.acceptProposedAction()
            return
        event.ignore()

    def dragMoveEvent(self, event) -> None:  # noqa: N802 - Qt naming
        if _event_has_supported_file(event):
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802 - Qt naming
        path = _first_supported_file(event)
        if not path:
            event.ignore()
            return
        event.acceptProposedAction()
        # Entry point 2 of 3 (drag and drop): identical background load path, so a drop
        # onto a window that is already loading is refused rather than queued twice.
        self.open_path(path)

    # ------------------------------------------------------------- lifecycle
    def dispose(self) -> None:
        """Release every owned widget once, in the order that exits cleanly.

        CONTRACT.md section 9.2: a ``rendercanvas`` Qt widget still parented when
        the interpreter unwinds segfaults the process (exit 139), so the canvas
        has to be released before the window itself goes away.  ``atreeviewer.app``
        calls this from its teardown path; closing the window by hand runs the
        same code through :meth:`closeEvent`.
        """
        if self._disposed:
            # Reached by the path where closeEvent already released the widgets (the
            # auto close timer, a window manager close).  Releasing is done, but a
            # posted delete is only a request until a loop runs it and the caller may
            # never enter one, so the delivery still has to happen here.
            self._delete_widgets()
            return
        self._disposed = True
        self._release_widgets()
        try:
            self.close()
        except Exception:  # pragma: no cover - defensive
            pass
        self._delete_widgets()

    def _delete_widgets(self) -> None:
        """Return the widget tree to Qt and flush the deferred delete events.

        ``deleteLater()`` is only honoured from a running event loop, but the
        bootstrap path and the headless tests tear the window down without ever
        entering ``exec()``, so the posted events are flushed explicitly here.
        That keeps the canvases from outliving the renderer that owns them and
        keeps the process free of leaked top level windows at exit.
        """
        try:
            self.deleteLater()
            app = QApplication.instance()
            if app is not None:
                app.sendPostedEvents(None, QEvent.DeferredDelete)
        except Exception:  # pragma: no cover - defensive
            pass

    def is_disposed(self) -> bool:
        return self._disposed

    def _release_widgets(self) -> None:
        # Stop asking about the load before anything is released: a readiness poll
        # that outlives the widgets it refreshes would rebuild panels on a dead window.
        # The worker thread itself belongs to the controller, which disposes it.
        if self._load_state.get("phase") == "running":
            # Closed while the worker still decoded.  Nothing is refreshed any more and
            # the report says so: a load that can never be adopted is not "running".
            self._load_state["phase"] = "abandoned"
            self._load_state["elapsed_ms"] = self._load_elapsed_ms()
        self._stop_load_timer()
        self.docks.persist()
        for widget in (self._viewport, self._materials, self._outline, self._advanced):
            self._dispose_widget(widget)
            self._release_unmounted(widget)

    def _dispose_widget(self, widget: Any) -> bool:
        """Ask one panel to release what it owns, and keep any failure it reports.

        The one difference that is allowed to pass quietly is a panel that has no
        ``dispose`` at all: the tabs are duck typed, the hierarchy and material panels
        own no GPU resource, and :meth:`DockManager.close_tab` documents that a panel
        without a release step is a normal shape rather than a defect.  A panel that
        *does* expose ``dispose`` and raises is the opposite case, and this is where it
        used to be swallowed: ``except Exception: pass`` turned a half released
        rendercanvas into a clean exit, so the phase 4 "VRAM after closing a tab" gap
        could never show up in a report.  The line is recorded instead, teardown keeps
        going (a widget that is never detached is worse than one that is detached late),
        and the caller can read it back from :meth:`dispose_errors`.
        """
        if widget is None:
            return False
        dispose = getattr(widget, "dispose", None)
        if not callable(dispose):
            return False
        try:
            dispose()
        except Exception as exc:  # pragma: no cover - driver dependent
            note = "dispose {0} failed: {1}: {2}".format(
                type(widget).__name__, type(exc).__name__, exc)
            if note not in self._dispose_errors:
                self._dispose_errors.append(note)
            if not self._last_error:
                self._last_error = note
            return False
        return True

    def dispose_errors(self) -> List[str]:
        """Release failures recorded by teardown or by closing a tab."""
        return list(self._dispose_errors)

    def _release_closed_tab(self, tab_id: str, content: Any) -> None:
        """Release one panel the dock manager is about to unmount.

        Reached by :meth:`close_tab`, which is the only path that unmounts a panel now that
        the title bar button hides instead (ruling 10.42): the canvas release order in
        CONTRACT.md section 9.2 has to run whether the tab was closed by the menu or by
        ``Ctrl+W``.

        The cached panel reference goes first.  ``deleteLater`` really does take the
        C++ side away, so a shell that kept pointing at a closed viewport would hand
        ``add_tab("viewport")`` a deleted widget on the next View menu click; clearing it
        makes a rebuild the only possible answer, and every reader of ``self._viewport``
        already treats ``None`` as "no viewport tab".
        """
        kind = str(tab_id).split(":", 1)[0]
        cached = {"viewport": "_viewport", "hierarchy": "_outline",
                  "material": "_materials",
                  "advanced_render": "_advanced"}.get(kind)
        if cached is not None and getattr(self, cached, None) is content:
            setattr(self, cached, None)
            self._sync_outline_actions()
        self._dispose_widget(content)
        # CONTRACT.md section 10.20: a close changes what the surviving viewport shows --
        # the dock geometry is redistributed, and closing the last side panel leaves it
        # alone in the window -- so the panel still on screen is owed a fresh frame.  A
        # closed viewport needs nothing here: ``_ensure_viewport`` and ``attach_canvas``
        # reopen that obligation when a replacement is built and mounted.
        viewport = self._viewport
        if (viewport is not None and viewport is not content
                and not viewport.is_disposed()):
            reason = ("last tab closed" if self.docks.count() <= 1 else "tab closed")
            # ``rearm`` because destroying a panel already redistributed the dock geometry,
            # which is itself a surface change: the viewport may be sitting on an open
            # "viewport resized" ask when this line runs.  The close is the event the user
            # performed and the one CONTRACT.md 10.20 names, so it owns the reason, and it
            # gets its own attempt budget rather than spending the one a relayout tick took.
            viewport.request_base_frame(reason, rearm=True)

    def _release_unmounted(self, widget: Any) -> None:
        """Delete a panel that never got a tab so it cannot outlive the window.

        The window's teardown walks its own widget tree, and a panel that no tab
        ever adopted is not in it: Qt treats a parentless widget as a top level
        window, which stays on screen after ``close()`` and keeps the process from
        ending with the free-of-windows guarantee the UI tests measure.  Mounted
        panels have a parent by then and are deleted with the window, so this only
        ever fires on the panel nobody showed.
        """
        if widget is None:
            return
        try:
            if widget.parentWidget() is not None:
                return
            widget.close()
            widget.deleteLater()
        except Exception:  # pragma: no cover - wrapper already gone
            pass
        # The viewport already disposes the renderer it was given; only fall back
        # to an explicit dispose when no viewport tab ever existed.
        if self._viewport is None:
            self._dispose_widget(self._injected_renderer)

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        was = self._disposed
        self._disposed = True
        if not was:
            self._release_widgets()
            """Request the deletion, do not deliver it here.

            Closing by hand has to end up with the same release order dispose()
            documents, so the deferred delete is posted as soon as the widgets are
            out of the way.  It is not flushed inside this handler: deleting a widget
            while its own closeEvent is still running is not safe, and the entry point
            calls dispose() after the event loop has returned, which is where the
            delivery happens.
            """
            try:
                self.deleteLater()
            except Exception:  # pragma: no cover - wrapper already gone
                pass
        super().closeEvent(event)

    def snapshot(self) -> Dict[str, Any]:
        """Everything the CLI and the self tests need about the window.

        A snapshot asked for after :meth:`dispose` is a report about a window whose Qt side is
        gone -- the release order CONTRACT.md section 9.2 requires delivers the widgets, and every
        read of a title, a size or a dock then raises ``RuntimeError`` out of the one function a
        post-mortem is written from.  So the state the shell keeps in Python is answered first and
        the live widget reads are added only while the window exists, with ``disposed`` saying which
        of the two a caller is looking at: an empty ``tabs`` from a dead window and an empty
        ``tabs`` from a window with nothing open are different facts, and a report must be able to
        tell them apart.
        """
        out: Dict[str, Any] = {
            "disposed": bool(self._disposed),
            "path": self._loaded_path or "",
            "selected_nodes": list(self.selected_nodes),
            # CONTRACT.md section 5: the loading state is part of what the window is,
            # so a snapshot has to carry it (mode, phase, worker, timings, refusals).
            "load": self.load_state(),
            "layout": self.docks.layout_mode(),
            # Which is not necessarily the arrangement the archive described: a restore that
            # refused a partial geometry says so here rather than leaving the mode to imply it.
            "layout_note": self.docks.restore_note(),
            # And not necessarily the split the arrangement asked for, either: a dock will not be
            # drawn narrower than the rows it holds, and when that minimum outranks the share the
            # viewport ratio offered, the split that lands is the honest one and not the pretty one.
            # Readable rather than inferred from a screenshot (CONTRACT.md 10.71).
            "balance_note": self.docks.balance_note(),
            "close_errors": self.docks.close_errors(),
            "status": self.status_messages(),
            "error": self._last_error,
            # A release that raised is reported, not hidden: section 9.2 makes the
            # release order a correctness property, so "it threw and we moved on" has to
            # be visible to the CLI, the tests and the capture tool.
            "dispose_errors": self.dispose_errors(),
            # A CONTRACT 10.1 violation the UI survived but must not hide.
            "boundary": boundary_shape_note(facade=controller_target(self._controller)),
            "title": "",
            "size": [0, 0],
            "tabs": {},
            "render_items": [],
            "viewport": {},
            "outline": {},
            "render_menu": {},
            # SPEC 8: the panel's state is part of what the window is.  Read from the shell rather
            # than the widget tree, so a disposed window still answers the key.
            "advanced_render": self.advanced_state(),
        }
        if out["disposed"]:
            return out
        out.update({
            "title": self.windowTitle(),
            "size": [self.width(), self.height()],
            "tabs": self.docks.snapshot(),
            "render_items": (self._viewport.render_items()
                             if self._viewport else []),
            "viewport": self._viewport.snapshot() if self._viewport else {},
            "outline": self._outline.scene_stats() if self._outline else {},
            "render_menu": self.render_menu_state(),
        })
        return out


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _prompt_open_path(window: "MainWindow",
                      current: Optional[str] = None) -> str:
    """Open file dialog limited to supported suffixes."""
    start = os.path.dirname(current) if current else ""
    if not start or not os.path.isdir(start):
        try:
            start = assets_dir()
        except Exception:  # pragma: no cover - defensive
            start = ""
    patterns = " ".join("*{0}".format(s) for s in SUPPORTED_SUFFIXES)
    return QFileDialog.getOpenFileName(
        window, "Load atree", start,
        "AssemblyTree ({0});;All files (*)".format(patterns))[0]


def _prompt_save_path(window: "MainWindow", suggested: str = "") -> str:
    """Save dialog for the rendered image, forced onto a ``.png`` name.

    A module function for the same reason :func:`_prompt_open_path` is one: the dialog is
    the only blocking thing an export does, and replacing it is how a test drives the
    handler without a mouse.  The suffix is appended here rather than trusted from the
    dialog, because a user who types ``frame`` and gets ``frame`` written as a PNG is a
    file that does not open under the name it has.
    """
    start = str(suggested or "").strip() or "render.png"
    if not start.lower().endswith(".png"):
        start = start + ".png"
    return QFileDialog.getSaveFileName(
        window, "Save render image", start, "PNG image (*.png)")[0]


def _supported(path: str) -> bool:
    return str(path).lower().endswith(SUPPORTED_SUFFIXES)


def _one_line(value: Any, limit: int = 240) -> str:
    """Fold ``value`` into one ASCII line that fits the status bar.

    A controller load error carries the whole absolute path and may span several
    lines.  The window owes the user a single readable line, so whitespace is folded,
    non-ASCII is escaped rather than dropped, and the text is cut to ``limit``.  This
    is presentation only: the reason for the failure still comes from the controller.
    """
    text = " ".join(str(value).split())
    if not text.isascii():
        text = text.encode("ascii", "backslashreplace").decode("ascii")
    if len(text) > limit:
        text = text[:limit].rstrip() + "..."
    return text


def _event_has_supported_file(event) -> bool:
    return bool(_first_supported_file(event))


def _first_supported_file(event, existence_check: bool = True) -> str:
    data = event.mimeData()
    if data is None or not data.hasUrls():
        return ""
    for url in data.urls():
        if not url.isLocalFile():
            continue
        local = url.toLocalFile()
        if not _supported(local):
            continue
        if existence_check and not os.path.isfile(local):
            continue
        return local
    return ""


def _layout_label(mode: str) -> str:
    """The Layout menu's text for one mode.  ``mode`` itself stays the routing value."""
    return _label({
        "tabs": "Tabs",
        "split_h": "split horizontal",
        "split_v": "split vertical",
        "grid": "Grid",
    }.get(mode, ascii_slug(mode, mode)))


def _menu_items(names: Any) -> List[str]:
    """Combo item list minus the disabled placeholder, ready for a submenu."""
    return [str(name) for name in (names or ()) if str(name) not in ("", "-")]
