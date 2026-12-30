"""Tab/dock creation, visibility, named layouts and persistence.

The window is built entirely out of ``QDockWidget`` panels on top of a
``QMainWindow`` that has *no* central widget: verified on this machine, removing
the central widget lets the docks fill the whole client area, and
``setDockNestingEnabled(True)`` makes the four layout modes below expressible as
pure dock arrangements.  That keeps one drag/reorder mechanism (native dock
dragging, including dragging to the outer edges and floating) instead of two.

Layout modes
    tabs     panels tabified inside their own dock area -- ruling 10.42: a viewport on
             the left, the panels you read beside it tabified on the right
    split_h  panels side by side (horizontal split chain)
    split_v  panels stacked (vertical split chain)
    grid     two columns, panels split vertically inside each column

Who decides how wide a panel is
    Three numbers, and they are not the same ones.  ``VIEWPORT_RATIO`` and ``MIN_COLUMN_W`` choose
    the *share* of the window the frame and the panel column are asked to take; ``MIN_VIEWPORT_W``
    is the floor under the share that shows the plant, so a panel's rows cannot eat the viewport;
    and a dock then obeys nothing but its own minimum, which is why a column can be promised 474 px
    and delivered 99.  So :meth:`DockManager._apply_floors` writes the floor a scrolling panel hides
    from its own ``minimumSizeHint`` (:meth:`DockManager._apply_content_floor`) beside the floor the
    frame needs (:meth:`DockManager._apply_frame_floor`), :meth:`DockManager._extent_floor` reads
    the figure for the whole tabbed group rather than for the head dock, and
    :meth:`DockManager._fit_shares` fits the ask to what that leaves by trimming the members that
    are furthest above their own floor rather than the ones that happen to be listed first.  Where
    the split still cannot be had, :meth:`DockManager.balance_note` says which dock's rows took the
    room and from whom, instead of a panel quietly losing its right-hand column.  A panel that knows
    its own rows -- the Advanced Render panel, since CONTRACT.md 10.116 -- states that minimum itself
    on the scroll area, so a container which is not this class refuses a clipping size too; this
    module's write then lands on the same number and adds only the tab chrome.

Panel ids are ASCII slugs; titles are free text but also sanitized to ASCII so
``QSettings`` keys and object names stay portable.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from PySide6.QtCore import (
    QByteArray, QEvent, QObject, QPoint, QSettings, Qt, QTimer, Signal,
)
from PySide6.QtWidgets import QDockWidget, QMainWindow, QScrollArea, QTabBar, QWidget

from . import icons

#: Events after which a dock has been (re)polished, and therefore has had its title bar button
#: icons replaced by whatever its style answers.  ``StyleChange`` is what a sheet edit sends.
_TITLEBAR_EVENTS = (QEvent.Polish, QEvent.Show, QEvent.StyleChange)

#: Supported layout modes, in menu order.
LAYOUT_MODES: Sequence[str] = ("tabs", "split_h", "split_v", "grid")

#: Where each kind of tab starts out (ruling 10.42).  The viewport is the thing being looked
#: at, so it owns the left half; the outliner, the material editor and the advanced render panel
#: are read while looking at it, so they share the right half as one tabbed group.  Before this,
#: every kind defaulted to the left area and ``tabs`` collapsed all three into a single group,
#: which is why a fresh load showed a tree with no frame or a frame with no tree, never both.
DEFAULT_AREAS: Dict[str, Qt.DockWidgetArea] = {
    "viewport": Qt.LeftDockWidgetArea,
    "hierarchy": Qt.RightDockWidgetArea,
    "material": Qt.RightDockWidgetArea,
    # Listed even though the window builds this panel on demand: an unlisted kind falls back to
    # the left area and lands on top of the viewport, which is the wrong half of the window for a
    # table of shading parameters.  Being in the table says where it goes, not that it exists.
    "advanced_render": Qt.RightDockWidgetArea,
}


def default_area(tab_id: str) -> Qt.DockWidgetArea:
    """The starting dock area for a panel id, whose prefix is its kind.

    An id this table does not know joins the viewport on the left: the kinds in
    :data:`DEFAULT_AREAS` are the product's, and anything else is a caller's own panel
    that has no opinion about where it belongs.
    """
    kind = str(tab_id or "").split(":", 1)[0]
    return DEFAULT_AREAS.get(kind, Qt.LeftDockWidgetArea)

#: The settings root the layout is persisted under, spelled to match the identity the launcher
#: declares -- ``atreeviewer.app`` sets ``PerLeafLab`` / ``ATreeViewer`` on the QApplication, and
#: naming the same pair here is what puts the saved arrangement in the store the program actually
#: owns.  It used to read ``ATreeViewer`` / ``ATreeViewer``, a near identical second key that
#: nothing else opened, so the layout looked lost on the machine that wrote it.  A test that wants
#: its own scope passes ``settings=`` and never reaches this pair.
_ORG = "PerLeafLab"
_APP = "ATreeViewer"

_KEY_STATE = "dock/state"
_KEY_MODE = "dock/layout_mode"
_KEY_VISIBLE = "dock/visible"
_KEY_ORDER = "dock/order"
_KEY_VERSION = "dock/version"

#: Words the naming ruling retired, and what this build says instead (NAMING.md 2.B, 2.C).
#: The archive is a document, so it is readable on a machine that ran an older build, and a key
#: spelled with a retired word is proof that whatever wrote it is not this reader.  Measured rather
#: than assumed: ``git show 4d19774:atreeviewer/ui/dock_manager.py`` lists the same five keys with
#: the same spellings, and the panel ids stored in :data:`_KEY_ORDER` are the kind prefixes
#: ``viewport`` / ``hierarchy`` / ``material``, none of which the rename wave touched -- so this
#: product never wrote a retired word here, no migration is owed, and none is offered.  A store
#: that still carries one is foreign or hand-edited, and reading past the key it does not name
#: would report an arrangement this manager never applied -- the substitution 10.71 rules out.
RETIRED_STORE_TOKENS: Dict[str, Optional[str]] = {
    "cluster": "representation",
    "clusters": "representations",
    "part": None,
    "parts": None,
}

#: The prefix every key of this namespace shares.  Scoping the sweep to it keeps another product's
#: key in the same QSettings root -- and the English words in it -- out of this reader's report.
_KEY_PREFIX = "dock/"


def retired_store_keys(keys: Sequence[str]) -> List[str]:
    """Keys of this namespace that spell a word the naming ruling retired.

    Whole tokens only, so ``dock/partial_layout`` is not reported as a claim about a part.  A note
    that fires on an innocent key trains whoever reads it to ignore the note.
    """
    out: List[str] = []
    for key in keys:
        name = str(key or "")
        if not name.startswith(_KEY_PREFIX):
            continue
        tokens = [tok for tok in re.split(r"[^a-z0-9]+", name.lower()) if tok]
        if any(tok in RETIRED_STORE_TOKENS for tok in tokens):
            out.append(name)
    return sorted(out)


def retired_token_note(names: Sequence[str]) -> str:
    """One line naming each retired spelling and what replaces it, or where nothing does."""
    parts = []
    for name in names:
        hits = []
        for token in (tok for tok in re.split(r"[^a-z0-9]+", str(name).lower()) if tok):
            if token not in RETIRED_STORE_TOKENS:
                continue
            current = RETIRED_STORE_TOKENS[token]
            if current is None:
                hits.append("'%s', which no v5 store answers" % token)
            else:
                hits.append("'%s', which this build spells '%s'" % (token, current))
        parts.append("%s (%s)" % (name, "; ".join(sorted(hits))))
    return ", ".join(parts)


#: What the persisted arrangement in :data:`_KEY_STATE` describes.  Bump this when a shipped
#: default changes the geometry a saved state was written against: a state from before the bump
#: would put the user back on the arrangement they reported as wrong, and the new default could
#: never be seen.  The stored version is replaced on the next persist, so only the one launch
#: after a bump is rebuilt from defaults, which is what View > Reset layout does by hand.
#: Version 4 is the reader side of the same rule: ``dock/visible`` stopped meaning "which panel is
#: painted" and started meaning "which panel the user asked for", and a store written against the
#: first reading would hide every background tab of a tabbed group on the next launch.
#: Version 5 is the width a state was written at: :meth:`DockManager._balance` now lands the
#: shares inside the call, and ``persist`` runs at the end of that call, so a state saved before
#: this recorded the equal split the arrangement had not left yet.  Dropping it is what lets the
#: shipped ratio be seen at all.
LAYOUT_VERSION = 5

#: Least room the panel column keeps regardless of viewport ratio (``_frame_shares``).  The
#: outliner's row zones need 178px unfolded at depth 0 and 274px at depth 8, and its toolbar
#: holds eight buttons, so this floor is what keeps a wide frame from starving the panel.
#: It is arithmetic on the ask only.  What stops a dock from being *made* narrower than its
#: content is the dock's own minimum, which :meth:`DockManager._apply_content_floor` writes from
#: what the mounted panel asks for -- measured before that, a 700 px window drove the Advanced
#: Render dock to 99 px of a body whose rows demand 432 px, so the ratio below was a wish the
#: layout never kept.
MIN_COLUMN_W = 360

#: Default width ratio of the 3D Viewport to the Hierarchy Outliner panel column.
VIEWPORT_RATIO = 1.7

#: Least room the 3D Viewport keeps, whatever the panels beside it demand.  It exists because
#: :meth:`_apply_content_floor` made the panels expensive: measured on this tree with all four
#: panels mounted in a 1280 px window, the Advanced Render column asks 468 (a 432 px body + a
#: 12 px bar), and the frame was handed whatever the column left -- ``tabs`` 629,
#: ``grid`` 291, ``split_h`` **93**.  A 93 px canvas cannot show a tree: the status readout card
#: alone is 126 px wide plus its 6 px margin, the frame-time card wants ~208 px over a live frame
#: and the placeholder label 102, so 224 px is where the frame's own overlays start clipping.
#:
#: 360 is the number the shipped window allows.  :meth:`_fit_shares` asks the frame for
#: ``VIEWPORT_RATIO * MIN_COLUMN_W`` = 612, but an ask is not a floor: a floor is written into
#: ``minimumWidth`` and therefore into the *window's* minimum, and the three-tab split chain
#: measured 819 px of panel floors plus handle (outliner 425, materials 393 offscreen, 274 + 337
#: with real fonts).  A 512 px floor inflated the default 1280 window to 1331 and a 612 px floor
#: to 1431 -- both refused by ``test_three_tabs_do_not_inflate_the_window``, whose whole point is
#: that a split layout must not grow the window on load -- so the ceiling is 461 px at the shipped
#: default size.  Inside [224, 461], 360 is chosen because it is :data:`MIN_COLUMN_W`: the shell
#: refuses to hand a panel column less than that, so the frame is given no less than it gives a
#: panel.  A dock is never promised less than it is denied.
#:
#: Four panels in one chain still cannot be honoured at 1280 -- 360 + 425 + 393 + 740 = 1918 px of
#: minimum -- and Qt answers that by growing the window rather than by starving the frame, which is
#: the outcome :meth:`balance_note` reports instead of a panel quietly losing its right-hand column.
MIN_VIEWPORT_W = MIN_COLUMN_W

#: How long :meth:`DockManager._balance` waits for its backstop pass, and how long
#: :meth:`DockManager.eventFilter` waits at the end of a resize before it re-asks the shares.  An
#: ask issued against a window whose geometry is not live yet (hidden, mid show, mid restore) has
#: nothing to redistribute, so one more pass runs after the arrangement has been on screen; it
#: asks for the same shares, which is a no-op once :meth:`_apply_balance` has landed them.
SETTLE_MS = 40

#: Room :meth:`DockManager._balance` reads as the ask having landed.  The handle between two
#: docks and the rounding a redistributed shortfall leaves behind cost three pixels at a 1280
#: wide window, so the geometry that comes back is never the ask to the pixel.
BALANCE_SLACK_PX = 3

#: How many asks one arrangement may spend chasing that read back.  A pass that agrees is
#: stopped on, so this only bounds the case where a dock's minimum width outranks the share.
BALANCE_PASSES = 4

_SLUG_RE = re.compile(r"[^A-Za-z0-9_]+")

#: Dynamic property name holding the minimum width a widget had before this manager wrote a floor
#: over it.  It travels on the widget on purpose: the record then dies with the widget, a rebuilt
#: panel cannot inherit the previous panel's figure, and a manager that outlives its window holds
#: nothing.  See :meth:`DockManager._floor_base`.
_FLOOR_BASE = "atvFloorBase"

#: Dynamic property a panel sets on one of its own scroll areas to say *this minimum is a figure I
#: derived from my rows, and I re-derive it whenever they change*.  It carries the figure, so a
#: reader can tell a derived floor from an author's pin without guessing: :data:`_FLOOR_BASE` keeps
#: the pin and a claim is re-derived.  The distinction is what makes a collapsible panel honest -- a
#: frozen derived figure is a lie from the moment the body changes shape (a section folded, a note
#: line shown, a row rebuilt), and only the panel that stated it can keep it current.  Written by
#: :meth:`atreeviewer.ui.advanced_render.AdvancedRenderTab._apply_row_floor`, read back by
#: :meth:`DockManager._apply_content_floor`, which lands its own live reading beside it.
FLOOR_CLAIM = "atvFloorClaim"


def _panel_kind(tab_id: Any) -> str:
    """The kind prefix of a panel id -- ``viewport`` for ``viewport:1``."""
    return str(tab_id or "").split(":", 1)[0]


def ascii_slug(text: str, fallback: str = "panel") -> str:
    """Turn arbitrary text into an ASCII object-name friendly slug."""
    cleaned = _SLUG_RE.sub("_", (text or "").strip()).strip("_")
    return cleaned or fallback


class TabPanel(QDockWidget):
    """One closable, floatable, draggable tab wrapping a content widget."""

    #: Fires when the user presses the panel's own close button.  The manager answers by
    #: hiding the panel (ruling 10.42): the content widget keeps its state, and the View menu
    #: or :meth:`DockManager.show_index` puts it back.
    closed = Signal(str)

    def __init__(self, tab_id: str, title: str, content: QWidget,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(title, parent)
        self.tab_id = tab_id
        self._title = title
        self.setObjectName("tab_" + ascii_slug(tab_id))
        self.setAllowedAreas(Qt.AllDockWidgetAreas)
        self.setFeatures(
            QDockWidget.DockWidgetClosable
            | QDockWidget.DockWidgetMovable
            | QDockWidget.DockWidgetFloatable
        )
        # QDockWidget reparents the content widget into its layout.
        self.setWidget(content)
        # Arm the title glyphs at construction as well as on the polish events below.  Qt does
        # deliver a Polish to a hidden dock during its own construction (``cache/p16_arm11.log``),
        # so the hook would reach this state a few calls later; asking here is the site that does
        # not depend on that, and the panel is then themed before anything can read it -- a saved
        # layout restore, a grab, a state dump all ask about a panel that was never shown.
        icons.arm_titlebar(self)
        self.closed.connect(self._on_closed)
        # The title bar button hides the panel; :meth:`DockManager.close_tab` is the only path
        # that unmounts one.  Qt hides the dock itself as part of the close, so the bookkeeping
        # has to happen here rather than in a slot that runs after the widget is already gone.

    def title_text(self) -> str:
        return self._title

    def set_title_text(self, title: str) -> None:
        self._title = title
        self.setWindowTitle(title)

    def closeEvent(self, event):  # noqa: N802 - Qt naming
        self.closed.emit(self.tab_id)
        super().closeEvent(event)

    def event(self, event):  # noqa: N802 - Qt naming
        """Re-arm the title bar glyphs after Qt has had its turn with the event.

        ``QDockWidget`` owns the two title buttons and refreshes their icons from its style
        whenever it is polished or shown, which is what wipes an icon handed to a button once.
        Asking after ``super()`` has run puts the theme's glyph back in the same pass, and
        :func:`atreeviewer.ui.icons.arm_titlebar` is a no-op when the button already carries it
        (CONTRACT.md 10.32; the measured alternative was an application-wide style proxy, which
        costs every style query in the ui).  Arming is also what attaches each button's own guard
        filter, which is the piece that survives ``setFloating``: floating replaces the icon after
        the last event the dock itself is given.
        """
        handled = super().event(event)
        if event.type() in _TITLEBAR_EVENTS:
            icons.arm_titlebar(self)
        return handled

    def _on_closed(self, tab_id: str) -> None:
        return None


class DockManager(QObject):
    """Owns the tab set and the arrangement of the hosting main window."""

    tab_added = Signal(str)
    tab_closed = Signal(str)
    tab_hidden = Signal(str)
    tab_raised = Signal(str)
    order_changed = Signal()
    layout_mode_changed = Signal(str)
    #: Fires the moment :meth:`balance_note` goes from empty to non-empty, with the line that
    #: appeared.  The note existed before this signal did and nothing read it: a refusal was
    #: reachable from two snapshot calls and from nowhere a person looks, which is how a 93 px
    #: viewport stayed invisible through a whole review.  Only the empty-to-non-empty edge is
    #: emitted, so a resize that re-answers the same refusal is not a new announcement; the shell
    #: owns what the disclosure costs (a status bar line, :meth:`atreeviewer.ui.main_window
    #: .MainWindow._on_balance_note`).
    balance_note_changed = Signal(str)


    def __init__(self, main_window: QMainWindow,
                 settings: Optional[QSettings] = None) -> None:
        super().__init__(main_window)
        self._window = main_window
        self._settings = settings if settings is not None else QSettings(_ORG, _APP)
        self._panels: Dict[str, TabPanel] = {}
        self._order: List[str] = []
        self._hidden: List[str] = []
        #: tab_ids this session was told to open by name, after the archive was written.
        self._requested: List[str] = []
        # tab_id -> dock area the user dropped it in.  Tracked explicitly because
        # a layout rebuild has to re-add panels somewhere, and hardcoding one area
        # would silently undo every drag to the right/top/bottom edge.
        self._areas: Dict[str, Qt.DockWidgetArea] = {}
        self._mode = "tabs"
        self._counter = 0
        # The store is read once, by :meth:`restore`, and the manager may not write before that
        # read.  This starts closed: an automatic write issued by :meth:`add_tab` during startup
        # replaced the archived ``dock/visible`` with "everything a fresh window shows", so the
        # panel the user put away came back and was immediately recorded as shown, the geometry
        # the archive carried was overwritten by the new default before anything applied it, and
        # the :data:`LAYOUT_VERSION` gate in :meth:`restore` compared a version this very session
        # had just written -- dead code in the only sequence that runs it.  :meth:`restore` opens
        # the gate; a shell that will never read the store says so with
        # ``set_persist_enabled(True)`` at construction.
        self._persist_enabled = False
        # Set by the shell through :meth:`set_close_handler`.  The manager knows how to
        # unmount a panel; only the shell knows what a panel is holding.
        self._on_closing = None
        #: One line per close that could not be completed, never swallowed silently.
        self._close_errors: List[str] = []
        #: The share asks the current arrangement made, outermost last.  Replay is what keeps a
        #: window resize from leaving the docks on Qt's proportional guess (ruling 10.68).
        self._balance_targets: List[tuple] = []
        #: group key -> the one line saying why that group is not at the split it asked for.  A
        #: split the layout refused is a geometry nobody chose, and an arrangement that quietly
        #: settles somewhere else is the silent fallback ruling 10.71 forbids, so the refusal is
        #: kept where a caller can read it (:meth:`balance_note`).
        self._balance_notes: Dict[str, str] = {}
        #: group key -> the (room, floors) that produced the note on record.  A settle replay runs a
        #: beat after the pass that took a caller's split back, and by then the split on screen *is*
        #: the arrangement's own, so that pass has nothing new to report.  The refusal it would
        #: repeat is no less true for being re-checked, so an unchanged anchor keeps the note instead
        #: of retiring it; a changed room or a changed floor means the numbers in the line are stale,
        #: and then it goes (ruling 10.116).
        self._note_anchors: Dict[str, tuple] = {}
        #: tab_id -> (px, axis) a caller last asked that dock to be.  An ask under the dock's own
        #: minimum is clamped away inside ``QMainWindowLayout`` -- nothing moves, no ``Resize`` event
        #: is sent, and the settle timer never learns the ask happened -- so the refusal has to be
        #: written down at the window's own entry point (:meth:`_watch_caller_asks`) and read back
        #: against the geometry that came to be (ruling 10.116).
        self._caller_asks: Dict[str, tuple] = {}
        #: Whether the ``resizeDocks`` passing through that wrapper is this manager's own ask.  The
        #: arrangement re-asking itself is not a caller to disclose a refusal to.
        self._own_ask = False
        #: The last line handed to :attr:`balance_note_changed`.  The signal announces a change of
        #: content rather than a value, so this is what keeps a re-asked refusal with an unchanged
        #: sentence from being announced twice.
        self._balance_note_sent = ""
        #: Whether a replay is running right now.  A pass moves docks, moving docks sends the
        #: panels' own ``Resize`` events, and this filter is one of the things those events arm.
        self._rebalancing = False

        #: Why the arrangement on screen is not the one the archive described; "" when it is.
        #: A rebuild that goes unreported is a silent fallback, which ruling 10.71 forbids.
        self._restore_note = ""
        #: Whether the window changed size since the arrangement was last written.  A resize makes
        #: the archived geometry stale even when the replay has nothing left to move, because Qt
        #: redistributes the pair itself and can land on the ratio by luck -- the store would then
        #: keep the widths of the old window while the screen shows the new ones.
        self._geometry_stale = False
        #: One trailing-edge replay for both triggers: an arrangement that was just built and a
        #: window that was just resized get the same ordered ask, at most once.
        self._settle_balance = QTimer(self)
        self._settle_balance.setSingleShot(True)
        self._settle_balance.setInterval(SETTLE_MS)
        self._settle_balance.timeout.connect(self._rebalance)
        #: The same trailing edge for the tab strips: showing or hiding a dock makes Qt move
        #: titles on and off the group's bar, so a strip retired for the *previous* group only
        #: becomes identifiable once this settle has let the change land.
        self._retire_bars = QTimer(self)
        self._retire_bars.setSingleShot(True)
        self._retire_bars.setInterval(SETTLE_MS)
        self._retire_bars.timeout.connect(self._retire_tab_bars)
        main_window.setDockNestingEnabled(True)
        # No central widget means the dock areas own the full client rect.
        main_window.setCentralWidget(None)
        main_window.installEventFilter(self)
        self._watch_caller_asks()

    # ---- introspection ----------------------------------------------------
    @property
    def window(self) -> QMainWindow:
        return self._window

    def tab_ids(self) -> List[str]:
        return list(self._order)

    def tab_titles(self) -> List[str]:
        return [self._panels[t].title_text() for t in self._order if t in self._panels]

    def count(self) -> int:
        return len(self._order)

    def panel(self, tab_id: str) -> Optional[TabPanel]:
        return self._panels.get(tab_id)

    def content(self, tab_id: str) -> Optional[QWidget]:
        panel = self._panels.get(tab_id)
        return panel.widget() if panel is not None else None

    def panels(self) -> List[TabPanel]:
        return [self._panels[t] for t in self._order if t in self._panels]

    def find_by_kind(self, kind: str) -> List[str]:
        return [t for t in self._order
                if t.split(":", 1)[0] == kind and t in self._panels]

    def layout_mode(self) -> str:
        return self._mode

    def restore_note(self) -> str:
        """What the archive could not be trusted to describe, or ``""`` when it could.

        :meth:`restore` keeps a stored mode and rebuilds an arrangement the stored geometry
        cannot cover.  That is a substitution, and a substitution a caller cannot read is the
        one 10.71 rules out -- the window would report the mode it was handed while showing a
        different one.
        """
        return self._restore_note

    def is_hidden(self, tab_id: str) -> bool:
        """Whether the user asked for this panel to stay put away, as opposed to merely unraised.

        :meth:`snapshot` answers what is painted; this answers what was *asked for*, which is the
        question a caller has to ask before it shows something the person hid.  A background tab
        of a tabbed group reads hidden-but-paintable and unraised-but-shown, so no read of a
        widget's own visibility distinguishes the two.
        """
        return tab_id in self._hidden

    def active_tab(self) -> Optional[str]:
        """The panel a command should act on: the one holding the keyboard, else the first shown.

        Ruling 10.42 puts the frame and the panels beside it in two tabbed groups, and a tabbed
        group has no current-tab answer that Qt will give the window: a dock sitting behind its
        tab is still visible to Qt, only pushed off screen.  So "active" follows the focus,
        which is the one signal that says which half of the window the user is working in, and
        ``Ctrl+W`` closes the panel they are looking at instead of always the first one built.
        """
        focused = self._window.focusWidget()
        if focused is not None:
            for tab_id in self._order:
                panel = self._panels.get(tab_id)
                if panel is None or not panel.isVisible() or panel.isFloating():
                    continue
                if panel is focused or panel.isAncestorOf(focused):
                    return tab_id
        for tab_id in self._order:
            panel = self._panels.get(tab_id)
            if panel is not None and panel.isVisible() and not panel.isFloating():
                return tab_id
        return None

    # ---- tab lifecycle ----------------------------------------------------
    def add_tab(self, kind: str, title: str, content: QWidget,
                tab_id: Optional[str] = None, select: bool = True) -> str:
        """Register ``content`` as a tab and return its id."""
        self._counter += 1
        tab_id = tab_id or "{0}:{1}".format(ascii_slug(kind, "tab"), self._counter)
        existing = self._panels.get(tab_id)
        if existing is not None:
            # Reusing a tab keeps its slot in the order, only the title updates.
            existing.set_title_text(title)
            if existing.widget() is not content:
                existing.setWidget(content)
                self._apply_floors(existing)
            if select:
                self.raise_tab(tab_id)
            return tab_id

        panel = TabPanel(tab_id, title, content, self._window)
        panel.closed.connect(self._handle_panel_closed)
        # A dock that changes size on its own has just changed the ask every group it sits in was
        # fitted to, so it gets the same debounced settle the window has (:meth:`eventFilter`).
        panel.installEventFilter(self)
        # Deliberately NOT tracking visibilityChanged here: tabifying and raising
        # a panel hide its group siblings, so that signal cannot tell a user hide
        # apart from ordinary tab churn.  _hidden is maintained only by the
        # explicit set_tab_visible()/dismiss paths.
        self._panels[tab_id] = panel
        self._order.append(tab_id)
        self._areas.setdefault(tab_id, default_area(tab_id))
        self._window.addDockWidget(self._areas[tab_id], panel)
        self.apply_layout_mode(self._mode, persist=False)
        panel.show()
        if select:
            panel.raise_()
            self.tab_raised.emit(tab_id)
        self.tab_added.emit(tab_id)
        self.order_changed.emit()
        self.record_arrangement()
        return tab_id

    def replace_content(self, tab_id: str, content: QWidget) -> bool:
        panel = self._panels.get(tab_id)
        if panel is None:
            return False
        panel.setWidget(content)
        # The new widget is the one that knows how wide its rows are, and the arrangement was
        # balanced against the old panel's floor.  Rebuilding the dock's minimum here is what
        # keeps a content swap from re-opening the silent clip :meth:`_apply_content_floor` closes.
        self._apply_floors(panel)
        return True

    def close_tab(self, tab_id: str) -> bool:
        panel = self._panels.pop(tab_id, None)
        if panel is None:
            return False
        content = panel.widget()
        if tab_id in self._order:
            self._order.remove(tab_id)
        if tab_id in self._hidden:
            self._hidden.remove(tab_id)
        if tab_id in self._requested:
            self._requested.remove(tab_id)
        self._areas.pop(tab_id, None)
        # The dock is leaving the arrangement, so its refusal and its recorded author's minimum go
        # with it: a note keyed to a panel that is no longer on screen describes nothing.
        try:
            panel.removeEventFilter(self)
        except Exception:  # pragma: no cover - deleted dock
            pass
        self._balance_notes = {key: note for key, note in self._balance_notes.items()
                              if tab_id not in str(key).split("|", 1)[0].split(",")}
        self._note_anchors = {key: shape for key, shape in self._note_anchors.items()
                             if key in self._balance_notes}
        self._caller_asks.pop(str(tab_id), None)
        # Released *before* the unmount, while the content widget is still alive.
        # CONTRACT.md section 9.2: a rendercanvas whose Qt widget is deleted while a
        # renderer still holds its texture aborts the process (exit 139), and that
        # release sequence only exists inside the panel's own ``dispose()``.  Qt's
        # deferred delete cannot play that role: it runs from the event loop, which the
        # bootstrap and headless teardown paths never enter, and by then the object the
        # shell needs to hear from may already be gone.
        self._notify_closing(tab_id, content)
        self._window.removeDockWidget(panel)
        panel.closed.disconnect(self._handle_panel_closed)
        panel.deleteLater()
        self.tab_closed.emit(tab_id)
        self.apply_layout_mode(self._mode, persist=False)
        self.order_changed.emit()
        self.record_arrangement()
        return True

    def set_close_handler(self, handler: Optional[Any]) -> None:
        """Install ``handler(tab_id, content_widget)``, called before a panel is unmounted.

        :meth:`close_tab` is the only way to unmount a panel now: the title bar's own button
        hides instead (see :meth:`_handle_panel_closed`), so a shell with a GPU resource to
        release hears about it from the shell's own action and the CLI, not from a click that
        means "get this out of my way".
        """
        self._on_closing = handler

    def close_errors(self) -> List[str]:
        """Lines recorded when a close could not be completed, oldest first."""
        return list(self._close_errors)

    def _notify_closing(self, tab_id: str, content: Any) -> None:
        """Hand one closing panel to the shell, and keep going if it raises."""
        handler = self._on_closing
        if handler is None:
            return
        try:
            handler(tab_id, content)
        except Exception as exc:  # pragma: no cover - a panel that cannot release
            note = "close {0}: {1}: {2}".format(tab_id, type(exc).__name__, exc)
            self._close_errors.append(note)
            # The layout still has to lose the panel: leaving it mounted on a half
            # released content widget is worse than a recorded failure.

    def _handle_panel_closed(self, tab_id: str) -> None:
        """The title bar's close button hides the panel instead of unmounting it.

        Ruling 10.42.  The button used to run :meth:`close_tab`, which deleted the content
        widget, so the X on the outliner cost the user their search text, their folded
        branches and their place in the tree -- and the only way back was Tabs > New, which
        builds a different widget and shows it empty.  A control that puts a panel away has to
        be a control that can bring it back, which is what :meth:`set_tab_visible` and the View
        menu are for.  Releasing a render canvas stays on :meth:`close_tab` (CONTRACT.md
        section 9.2), reached by Ctrl+W and by the CLI.
        """
        self.set_tab_visible(tab_id, False)
        self.tab_hidden.emit(tab_id)

    def set_tab_visible(self, tab_id: str, visible: bool) -> None:
        panel = self._panels.get(tab_id)
        if panel is None:
            return
        if visible:
            if tab_id in self._hidden:
                self._hidden.remove(tab_id)
            panel.show()
            if panel.isFloating():
                panel.setFloating(False)
            panel.raise_()
        else:
            if tab_id not in self._hidden:
                self._hidden.append(tab_id)
            panel.hide()
        # Which tabs a group holds decides how wide it has to be (:meth:`_extent_floor`), so the
        # shares are re-asked on the same trailing edge a resize uses.  Qt clamps the geometry by
        # itself either way; asking is what keeps the recorded split and the screen agreeing, which
        # is what stops the next :meth:`_rebalance` reporting a refusal it did not cause.
        self._settle_balance.start()
        self._retire_bars.start()
        self.record_arrangement()

    def toggle_tab(self, tab_id: str) -> None:
        panel = self._panels.get(tab_id)
        if panel is not None:
            self.set_tab_visible(tab_id, not panel.isVisible())

    def hide_index(self, index: int) -> bool:
        if 0 <= index < len(self._order):
            self.set_tab_visible(self._order[index], False)
            return True
        return False

    def show_index(self, index: int) -> bool:
        if 0 <= index < len(self._order):
            self.set_tab_visible(self._order[index], True)
            return True
        return False

    def raise_tab(self, tab_id: str) -> bool:
        """Bring one panel to the front of its group, showing it first if it was hidden.

        Raising is a visibility route exactly like :meth:`set_tab_visible`, so it has to keep the
        hidden list honest.  It used to leave the id behind: the panel came on screen while still
        counted as hidden, which ticked it unchecked in View and dropped it out of the next
        arrangement rebuild -- the tab a person had just clicked, gone on the next mode change.
        """
        panel = self._panels.get(tab_id)
        if panel is None:
            return False
        was_hidden = tab_id in self._hidden
        if was_hidden:
            self._hidden.remove(tab_id)
        panel.setVisible(True)
        panel.raise_()
        self.tab_raised.emit(tab_id)
        # The raised tab is a member of the group whose width the group now has to hold, so the
        # split is re-asked whether or not this panel was put away first.
        self._settle_balance.start()
        if was_hidden:
            # Only a real change of state is an arrangement change; a raise inside an already
            # visible group moves a tab and writes nothing the store does not already hold.
            self.record_arrangement()
        return True

    def reorder(self, source: int, target: int) -> bool:
        """Move the panel at index ``source`` to index ``target``.

        Native dock dragging produces the same effect by hand; this API exists so
        the CLI and tests can reorder deterministically.  The arrangement is
        rebuilt from the new order.
        """
        if not (0 <= source < len(self._order)) or not self._order:
            return False
        target = max(0, min(len(self._order) - 1, target))
        if source == target:
            return True
        tab_id = self._order.pop(source)
        self._order.insert(target, tab_id)
        self.apply_layout_mode(self._mode, persist=False)
        self.order_changed.emit()
        self.record_arrangement()
        return True

    def move_to_area(self, tab_id: str, area: Qt.DockWidgetArea) -> bool:
        panel = self._panels.get(tab_id)
        if panel is None:
            return False
        self._areas[tab_id] = area
        self._window.removeDockWidget(panel)
        self._window.addDockWidget(area, panel)
        self.apply_layout_mode(self._mode, persist=False)
        return True

    def set_floating(self, tab_id: str, floating: bool) -> bool:
        panel = self._panels.get(tab_id)
        if panel is None:
            return False
        panel.setFloating(bool(floating))
        return True

    # ---- layout modes -----------------------------------------------------
    def set_layout_mode(self, mode: str) -> str:
        if mode not in LAYOUT_MODES:
            raise ValueError("unknown layout mode: {0}".format(mode))
        changed = mode != self._mode
        self._mode = mode
        self.apply_layout_mode(mode)
        if changed:
            self.layout_mode_changed.emit(mode)
        return self._mode

    def apply_layout_mode(self, mode: Optional[str] = None,
                          persist: bool = True) -> str:
        """Rebuild the dock arrangement for ``mode``."""
        self._mode = mode or self._mode
        panels = self.panels()
        # The record describes the arrangement being built, so the old one is dropped before the
        # docks are detached; a replay of a stale pair would fight the rebuild.
        self._balance_targets = []
        # And so are the refusals: a note about a split this rebuild is replacing is a report about
        # an arrangement that is no longer on screen.
        self._balance_notes = {}
        self._note_anchors = {}
        self._caller_asks = {}
        self._publish_balance_note()
        if panels:
            # Detach first: tabify/split state is sticky, and re-adding in the
            # requested order is the only reliable way to switch modes.
            for panel in panels:
                self._window.removeDockWidget(panel)
                # Before the dock goes back into an arrangement that will be asked to hold it:
                # a panel that scrolls asks for less room than its rows need, and the shares are
                # fitted to that number (:meth:`_apply_content_floor`).
                self._apply_floors(panel)
            # Arrange each dock area on its own so a panel the user dragged to
            # the right/top/bottom edge keeps that edge.
            groups: Dict[Qt.DockWidgetArea, List[TabPanel]] = {}
            for panel in panels:
                area = self._areas.setdefault(panel.tab_id, default_area(panel.tab_id))
                self._window.addDockWidget(area, panel)
                groups.setdefault(area, []).append(panel)
            for group in groups.values():
                self._arrange_group(group)
            for panel in panels:
                if panel.tab_id not in self._hidden:
                    panel.setVisible(True)
            # Raise one head per area, not one head per window: the right group has to come
            # up showing the outliner while the left group keeps showing the frame.  Raising
            # a single panel across all areas is what made the old default look like the
            # outliner had been closed.
            heads: List[TabPanel] = []
            for group in groups.values():
                visible = [p for p in group if p.tab_id not in self._hidden]
                if visible:
                    visible[0].raise_()
                    heads.append(visible[0])
            if len(heads) > 1:
                # The frame is the wider half of the pair, not one of two equal strips.
                self._balance(heads, Qt.Horizontal, sizes=self._frame_shares)
            self._retire_tab_bars()
        if persist:
            self.record_arrangement()
        return self._mode

    def _retire_tab_bars(self) -> None:
        """Hide the tab strips that belong to no group of the arrangement just built.

        ``removeDockWidget`` takes a dock group's ``QMainWindowTabBar`` out of the layout's cache
        without hiding it, and the re-add builds a fresh bar for the group it lands in.  The
        leftover keeps its last geometry and its old tab list, so it paints an empty rounded box
        wherever the new arrangement puts a panel, and it stays there through every later resize
        because nothing owns it any more.  Measured in the shipped shell: adding the ARP panel
        left a two-tab bar at ``(807, 742, 473, 37)`` while the live three-tab bar went to
        ``(360, 562, 468, 37)`` when the window reached 828x620 -- the stale one outside the
        window, still visible, still painted over the panel's left edge.

        Bars a live group claims are kept, with one exception: when two visible bars claim the
        same group, the one not drawn against the group's dock area is a leftover of an
        arrangement gone by and is retired too.  The strip is the only way a user switches a
        tabbed panel, so nothing here may take a group's only strip away -- which is what an
        earlier version of this method did to the close-tab path, hiding the bar Qt had reused
        for the survivors because a newer one existed.
        """
        groups = set()
        seen = set()
        heads: List[Tuple[Tuple[str, ...], TabPanel]] = []
        claims: Dict[Tuple[str, ...], List[QTabBar]] = {}
        hidden = self._hidden
        for tab_id, panel in self._panels.items():
            if tab_id in hidden:
                continue
            mates = [d for d in self._window.tabifiedDockWidgets(panel)
                     if d is not panel and getattr(d, "tab_id", None) not in hidden]
            members = frozenset([id(panel)] + [id(d) for d in mates])
            if members in seen:
                continue  # the same group, reached from another one of its docks
            seen.add(members)
            titles = tuple(sorted([str(d.windowTitle()) for d in mates]
                                  + [str(panel.windowTitle())]))
            groups.add(titles)
            heads.append((titles, panel))
        for bar in self._window.findChildren(QTabBar):
            if str(bar.metaObject().className()) != "QMainWindowTabBar":
                continue
            if not bar.isVisible():
                continue
            titles = tuple(sorted(bar.tabText(i) for i in range(bar.count())))
            if titles not in groups:
                bar.hide()
                continue
            claims.setdefault(titles, []).append(bar)
        # Two bars can claim the same group: a rebuild beside a hidden tab leaves the strip of
        # the old group beside the strip of the new one, with identical tab lists, and at that
        # moment they even coincide.  They part at the next resize -- the bar the layout drew
        # moves with the group's dock area, the leftover keeps the geometry of an arrangement
        # gone by -- so the claimant that is *not* against its group's dock area is the one to
        # retire, and when they still coincide nothing can be told apart and both stay.
        for titles, claimants in claims.items():
            if len(claimants) < 2:
                continue
            anchors = [panel for key, panel in heads if key == titles]
            if len(anchors) != 1:
                continue  # two live groups carry the same titles: whose is whose is unknowable
            dock = anchors[0].mapTo(self._window, QPoint(0, 0))
            bottom = dock.y() + anchors[0].height()
            for bar in claimants:
                pos = bar.mapTo(self._window, QPoint(0, 0))
                same_x = abs(pos.x() - dock.x()) <= 2
                against = (same_x
                           and (abs(pos.y() + bar.height() - dock.y()) <= 2
                                or abs(pos.y() - bottom) <= 2))
                if not against:
                    bar.hide()

    def _arrange_group(self, panels: List[TabPanel]) -> None:
        if self._mode == "tabs":
            self._arrange_tabs(panels)
        elif self._mode == "split_h":
            self._arrange_chain(panels, Qt.Horizontal)
        elif self._mode == "split_v":
            self._arrange_chain(panels, Qt.Vertical)
        elif self._mode == "grid":
            self._arrange_grid(panels)

    def _arrange_tabs(self, panels: List[TabPanel]) -> None:
        head = panels[0]
        for panel in panels[1:]:
            self._window.tabifyDockWidget(head, panel)

    def _arrange_chain(self, panels: List[TabPanel],
                       orientation: Qt.Orientation) -> None:
        for previous, current in zip(panels, panels[1:]):
            self._window.splitDockWidget(previous, current, orientation)
        self._balance(panels, orientation)

    def _arrange_grid(self, panels: List[TabPanel]) -> None:
        """Two columns of ceil(n/2), distributed round robin by position.

        Each column is one horizontal dock area; inside a column the panels are
        chained vertically off that column's head.  Splitting strictly against
        the head (rather than the previous panel) keeps the nesting two levels
        deep instead of a diagonal staircase, which is what reads as a grid.
        """
        left: List[TabPanel] = []
        right: List[TabPanel] = []
        for index, panel in enumerate(panels):
            (left if index % 2 == 0 else right).append(panel)
        heads = [head for head in (left[0] if left else None,
                                   right[0] if right else None)
                 if head is not None]
        if len(heads) == 2:
            self._window.splitDockWidget(heads[0], heads[1], Qt.Horizontal)
        for column in (left, right):
            for previous, current in zip(column, column[1:]):
                self._window.splitDockWidget(previous, current, Qt.Vertical)
        if len(heads) == 2:
            self._balance(heads, Qt.Horizontal)
        for column in (left, right):
            self._balance(column, Qt.Vertical)

    def _activate_layout(self) -> None:
        """Make the dock layout read the arrangement that was just built.

        ``resizeDocks`` redistributes against the geometry that is currently *activated*, and a
        split made a moment earlier is not activated until something asks for it, so an ask
        issued beside a fresh split is aimed at the pre-split geometry.  Activating is what lets
        the same call that asked also read the answer.
        """
        try:
            layout = self._window.layout()
            if layout is not None:
                layout.activate()
        except Exception:  # pragma: no cover - deleted host window
            pass

    def _extents(self, panels: Sequence[TabPanel],
                 orientation: Qt.Orientation) -> List[int]:
        """The width (or height) of each dock, in the order asked; empty when unreadable.

        A dock in the back of a tab group holds no pixels of its own: Qt parks it at negative
        coordinates and freezes its geometry (:meth:`_raised_dock` measured a parked dock
        reporting 1288 px in a 1280 px window), so the number read here for a group's head was
        the width of a resize long gone.  Measured on the shell at 1280 with the Advanced Render
        tab raised, the head ``hierarchy:2`` kept answering 473 px through a 1280 -> 828 -> 1280
        cycle while the column it stands in moved 473 -> 468 -> 619: :meth:`_group_side` then
        divided a span 146 px short of the window and the window drifted to a 1.066 viewport
        ratio -- and at 1600 the stale readback agreed with an equal split inside
        :data:`BALANCE_SLACK_PX`, so a 1.001 ratio went out with an empty note.  The group's
        rectangle is what the raised member holds, so a parked member is read through
        :meth:`_raised_dock`, the same substitution :meth:`_shown_width` already reports with.
        A member standing on the frame -- every dock of a chain or grid arrangement, and the
        raised tab itself -- reads its own geometry exactly as before.
        """
        try:
            out: List[int] = []
            for panel in panels:
                head = self._raised_dock(panel)
                if head is not None and head is not panel:
                    panel = head
                out.append(int(panel.width() if orientation == Qt.Horizontal
                               else panel.height()))
            return out
        except Exception:  # pragma: no cover - deleted dock
            return []

    def _competing(self, panels: Sequence[Optional[TabPanel]],
                   orientation: Optional[Qt.Orientation] = None) -> List[TabPanel]:
        """The docks of this group that actually hold room in the arrangement.

        Two kinds of member do not: one the user put away keeps the extents it had at the moment it
        left the layout -- so summing the group counted space nobody was sitting in -- and one that
        is floating lives in its own window, outside the split the ask is about.  A dock whose C++
        side is gone is neither, it is a ``RuntimeError`` waiting inside a :data:`QTimer` slot.
        """
        out: List[TabPanel] = []
        for panel in panels:
            if panel is None or not self._alive(panel):
                continue
            try:
                if panel.tab_id in self._hidden or panel.isFloating():
                    continue
            except Exception:  # pragma: no cover - deleted dock
                continue
            out.append(panel)
        return out

    def _group_side(self, panels: List[TabPanel],
                    orientation: Qt.Orientation) -> int:
        """The room this group has, which is the number its shares divide.

        The window width is the wrong number for a pair nested inside another split: asking the
        two docks of a 471 px column for equal shares of 1280 takes the frame down to a strip.
        Once the layout is activated the group's own extents add up to what it was allocated,
        handle and all; with nothing measured yet the window is the only candidate.

        The extents that are summed belong to the docks that hold room (:meth:`_competing`), and
        while the window is on screen the total is capped by it: a docked group is never wider
        than the canvas it sits in, so an ask built from this number is one Qt can honour
        instead of one it answers by shaving every member, which is how a 900 px window came to be
        handed a 1055 px cardinal and never agreed with an ask in four passes.  A window that has
        never been shown has no delivered geometry, so its extents are the only thing worth
        dividing -- capping them by a size the layout has not applied yet is an ask against a
        geometry nobody is sitting in, and the show that follows brings a resize that re-asks.
        """
        span = sum(max(0, one) for one in self._extents(self._competing(panels), orientation))
        canvas = 0
        try:
            if self._window.isVisible():
                canvas = int(self._window.width() if orientation == Qt.Horizontal
                             else self._window.height())
        except Exception:  # pragma: no cover - deleted host window
            canvas = 0
        if span <= 0:
            return max(1, canvas)
        return max(1, min(span, canvas)) if canvas > 0 else span

    def _apply_content_floor(self, panel: TabPanel) -> int:
        """Write a dock's real minimum from what the mounted panel's own rows demand.

        Returns the widest demand found in pixels, ``0`` when the panel hides nothing.

        The reported defect -- "the controls extend far past the window's visible area; the right
        side is cut off" -- is not the ratio.  :meth:`_frame_shares` already asks for
        :data:`MIN_COLUMN_W`, and the dock obeys nothing but its own minimum.  A
        ``QScrollArea`` answers ``minimumSizeHint`` with its *own* chrome and never with what it
        holds: measured on the Advanced Render panel on this tree, the body asks 432 px, the area
        answers 24 through :meth:`minimumSizeHint` (and 24 again with a floor written, which is
        the whole reason the defect was invisible to every reader of that number), while the
        property that actually moves is :meth:`minimumWidth`: 0 unread, 444 floored, and the dock
        on top of it 468 -- beside an outliner that says 274 and a material editor that says 337.
        ``setWidgetResizable(True)`` then *forces* that 432 px body into whatever width the area
        was handed, and with the horizontal bar switched off there is no bar to appear when it does
        not fit: 50 of 50 rows lost their reset mark past the panel's edge.

        The outliner and the material editor do not have this problem, and the way they avoid it is
        the idiom this copies rather than a new one: their rows are laid out inside the tab, so the
        demand reaches the dock as an honest minimum and the tab shrinks instead of clipping
        (:class:`atreeviewer.ui.material_editor._RowLabel` fixes its width and elides, and its
        ``_PathLabel`` asks for :data:`QSizePolicy.Ignored`).  The Advanced Render panel now states
        its own figure the same way
        (:meth:`atreeviewer.ui.advanced_render.AdvancedRenderTab.row_floor_width`), which is what
        makes the panel honest to a container that is not this class -- a dialog, a splitter, the
        capture harness.  This write is the belt for the panels that do not, and for the chrome a
        panel cannot know about from the inside: where a panel derives its own floor and says so with
        a :data:`FLOOR_CLAIM`, this pass reads the same rows from the other side, lands the fresher
        reading, and stamps the claim with what landed.  Nothing here is hardcoded, and nothing here
        is larger than the panel itself says it needs.

        Set on the scroll area rather than on the dock: the area's frame, the room its vertical bar
        takes, and the tab's own margins then add up inside Qt's layout instead of being guessed
        here, which is the only version of this that stays true when a panel is re-laid-out.  The
        scroll area keeps scrolling vertically; nothing here touches that, and the horizontal bar
        stays off, because a sideways bar under a 440 px parameter column is the same failure with
        a handle on it.

        Only the combination that hides a demand is answered, and the answer is *withdrawn* when
        the combination breaks.  An area allowed to show a horizontal bar already fails loudly --
        the bar *is* the report -- and one that is not resizable sizes itself to its content, so
        neither needs a floor written for it; both branches now hand the room back through
        :meth:`_release_floor` instead of leaving the last written figure standing.  That matters
        because this write lands on ``minimumWidth``, which is a number a panel author is entitled
        to set deliberately: an area pinned to 300 px to keep a heading on one line would have that
        intention overwritten by the first pass, and would keep the *floor's* figure after the floor
        stopped applying.  Two things follow for an area nobody claims.  The write takes the larger
        of the row demand and :meth:`_floor_base`, so an author's wider pin is never shaved here, and
        the withdrawal restores that recorded figure rather than zero, so the author's number survives
        the whole episode instead of only the part the manager did not touch.  A claimed area is the
        other case, and it is the one a collapsible panel is: the number standing there was derived
        from rows that may no longer be on show, so freezing it is the defect rather than the
        courtesy, and this pass writes its own live reading and stamps the claim with it.  The
        withdrawal still restores the panel's own figure rather than zero, because a panel that
        derives a floor is entitled to the room it derived even where this manager stops insisting.

        The floor is a real one, so it costs room somewhere, and that is the point: measured on this
        tree with all four panels mounted, the shipped ``tabs`` arrangement takes the frame from 806
        px to 629 px at a 1280 px window and never clips, and a window dragged under the sum of the
        floors stops moving rather than drawing the panel narrower.  ``split_h`` puts all four floors
        in one chain, so the window's own minimum rises to their sum and Qt answers a
        ``resize(1280)`` by keeping the chain whole -- which is where :data:`MIN_VIEWPORT_W` earns
        its keep, because the chain it keeps whole now includes a frame that can be looked at.  Both
        of those are the arrangement saying out loud what the panel used to swallow in silence;
        :meth:`balance_note` is where it is said, and CONTRACT.md 10.116 is the ruling.
        """
        widest = 0
        try:
            content = panel.widget()
            scrolls = list(content.findChildren(QScrollArea)) if content is not None else []
        except Exception:  # pragma: no cover - deleted panel
            return 0
        for scroll in scrolls:
            try:
                claim = self._floor_claim(scroll)
                base = self._floor_base(scroll) if claim is None else claim
                inner = scroll.widget()
                if inner is None or not scroll.widgetResizable():
                    self._release_floor(scroll, base)
                    continue
                if scroll.horizontalScrollBarPolicy() != Qt.ScrollBarAlwaysOff:
                    self._release_floor(scroll, base)
                    continue
                need = int(inner.minimumSizeHint().width()) + 2 * int(scroll.frameWidth())
                if scroll.verticalScrollBarPolicy() != Qt.ScrollBarAlwaysOff:
                    # ``AsNeeded`` is a promise the bar can appear, and these bodies are far taller
                    # than any dock, so the room it takes is part of what the rows need to be read
                    # in.  Reserving it is the safe direction: a floor 12 px short clips again.
                    need += max(0, int(scroll.verticalScrollBar().sizeHint().width()))
                # Written every pass, not widened: a panel whose rows were re-laid-out to fit
                # narrower must hand the room back, or the stale floor starves the viewport forever.
                # Writing is only half of handing it back -- the branches above are the other half,
                # and both need an event route to run on, which is why :meth:`eventFilter` arms the
                # settle on a panel's own resize and not only on the window's.
                if claim is None:
                    # Nothing derives this minimum, so it is a pin somebody set on purpose and an
                    # arrangement may only ever raise it.
                    need = max(need, base)
                scroll.setMinimumWidth(need)
                if claim is not None:
                    # The figure that was standing here came from the same rows this pass just read,
                    # and this reading is the fresher of the two, so it stands in *both* directions:
                    # a fold hands the room back and an unfold asks for it again.  The claim is stamped
                    # with what landed so the panel's next derivation starts from the truth, and the
                    # room handed back is real -- the dock's minimum follows the area's own.
                    self._stamp_claim(scroll, need)
                widest = max(widest, need)
            except Exception:  # pragma: no cover - deleted scroll area or odd widget
                continue
        return widest

    @staticmethod
    def _floor_claim(widget: QWidget) -> Optional[int]:
        """The width a panel derived for ``widget`` itself, or ``None`` when nobody claims it.

        A claim is not a pin.  It says the number came out of the rows this widget holds and that the
        panel re-derives it when they change shape, so the frozen record :meth:`_floor_base` keeps for
        an author's literal must not be laid over it -- that freezing is how a floor written while a
        section was open goes on holding its room after the section is folded shut.
        """
        try:
            stored = widget.property(FLOOR_CLAIM)
        except Exception:  # pragma: no cover - deleted widget
            return None
        if stored is None:
            return None
        try:
            return int(stored)
        except (TypeError, ValueError):  # pragma: no cover - foreign property value
            return None

    @staticmethod
    def _stamp_claim(widget: QWidget, width: int) -> None:
        """Record the figure a claimed minimum now holds, so a claim cannot outlive the write.

        Only a widget the panel already claims is stamped: an unclaimed one keeps its author's
        literal in :data:`_FLOOR_BASE`, and this manager never turns a pin into a claim.
        """
        try:
            if int(widget.property(FLOOR_CLAIM)) != int(width):
                widget.setProperty(FLOOR_CLAIM, int(width))
        except Exception:  # pragma: no cover - deleted widget or foreign property value
            return

    @staticmethod
    def _floor_base(widget: QWidget) -> int:
        """The minimum width ``widget`` had before this manager first wrote one over it.

        Read once and cached on the widget as a dynamic property, because the write in
        :meth:`_apply_content_floor` destroys the evidence: after it, ``minimumWidth()`` answers
        with this manager's own figure, so a second pass cannot tell a floor it wrote from a floor
        the panel author pinned.  Caching on the widget rather than in a dict here is what keeps
        the record honest across a panel that is rebuilt -- a new scroll area has no property and
        records its own truth, and a dead one takes the stale figure with it.
        """
        try:
            stored = widget.property(_FLOOR_BASE)
        except Exception:  # pragma: no cover - deleted widget
            return 0
        if stored is not None:
            try:
                return int(stored)
            except (TypeError, ValueError):  # pragma: no cover - foreign property value
                pass
        try:
            base = int(widget.minimumWidth())
        except Exception:  # pragma: no cover - deleted widget
            return 0
        try:
            widget.setProperty(_FLOOR_BASE, base)
        except Exception:  # pragma: no cover - deleted widget
            pass
        return base

    @staticmethod
    def _release_floor(widget: QWidget, base: int) -> None:
        """Give back the room a floor of this manager's is no longer entitled to hold.

        Restores the recorded author's minimum rather than zero -- or, for an area the panel claims,
        the figure the panel derived -- so withdrawing a floor cannot itself be a change of the
        panel's own layout contract.
        """
        try:
            if int(widget.minimumWidth()) != int(base):
                widget.setMinimumWidth(int(base))
        except Exception:  # pragma: no cover - deleted widget
            return

    def _apply_frame_floor(self, panel: TabPanel) -> int:
        """Pin the 3D viewport dock to :data:`MIN_VIEWPORT_W` and return that floor.

        Returns ``0`` for a dock that is not the frame, so a caller can run it across the whole
        panel set without asking which one owns the canvas.

        :data:`MIN_COLUMN_W` has always been arithmetic on the *ask* -- the comment beside it says
        so -- and that is exactly why a panel whose rows demand more than the ask can take the
        frame to its own chrome: the ask is fitted to the floors, and the frame's floor was its own
        chrome.  (The Advanced Render rows demanded 650 px before ruling 10.116 gave the panel a
        floor of its own; they ask 432 px of a 468 px dock today.)  Writing
        the floor on the dock is what makes it a fact the arrangement has to reckon with, on the
        same footing as the scroll area's :meth:`_apply_content_floor`.  ``max`` against the
        recorded base keeps a wider minimum somebody set on purpose from being shaved down here.
        """
        if _panel_kind(panel.tab_id) != "viewport":
            return 0
        try:
            base = self._floor_base(panel)
            need = max(int(base), int(MIN_VIEWPORT_W))
            if int(panel.minimumWidth()) != need:
                panel.setMinimumWidth(need)
            return need
        except Exception:  # pragma: no cover - deleted dock
            return 0

    def _apply_floors(self, panel: TabPanel) -> int:
        """Write every minimum this dock is entitled to be measured against, and return the rows'.

        One entry point on purpose: a route that refreshed the scrolling demand but not the frame
        floor is how a panel's rows end up outranking the picture they are beside.
        """
        demand = self._apply_content_floor(panel)
        self._apply_frame_floor(panel)
        return demand

    def _group_members(self, panel: TabPanel,
                       orientation: Optional[Qt.Orientation] = None) -> List[TabPanel]:
        """Every dock that shares this one's slot, the panel itself included.

        A tabbed group is one rectangle holding several panels, so the room it must keep is what
        its widest member's rows demand, not what the tab currently on top happens to need.  Qt
        already computes its minimum that way, so an ask built from the head alone is a promise the
        layout will not keep, and :meth:`_apply_balance` spends all of :data:`BALANCE_PASSES` chasing
        a number the group can never take.  A panel the user put away is not in the slot any more and
        does not hold its width hostage, and a floating one has its own window.

        Tabification is only one of the two ways a dock shares a slot, and reading only that one
        under-asked the arrangement.  A *chain* sibling -- one stacked in the same column, or in the
        same row -- is not tabified and was invisible here, which is what made a measured
        ``split_v`` ask ``[854, 501]`` of a column whose Advanced Render rows demanded 650 px
        before ruling 10.116 (432 px now): the note then printed the unnamed demand of
        ``the layout answers [705, 650] px`` because the
        code that asked had never seen the dock that demanded it.  So when the caller says which
        axis is being divided, this walks the panel set for the docks whose *span across that axis*
        is the panel's own -- same left edge and same width for a width split, same top edge and
        same height for a height split -- and counts them.  Geometry is what makes a dock a chain
        sibling; Qt offers no door that names the chain a dock sits in, and a dock that shares the
        span the split is being asked to divide shares the room it costs.

        ``orientation=None`` keeps the older, narrower reading for any caller that has not decided
        an axis yet.
        """
        members = [panel]
        try:
            siblings = list(self._window.tabifiedDockWidgets(panel) or [])
        except Exception:  # pragma: no cover - no such door on this Qt
            return members
        if orientation is not None:
            siblings = siblings + self._span_partners(panel, orientation)
        for sibling in siblings:
            if sibling is panel or not isinstance(sibling, TabPanel):
                continue
            if not self._alive(sibling):
                continue
            if any(one is sibling for one in members):
                continue
            try:
                if sibling.tab_id in self._hidden or sibling.isFloating():
                    continue
            except Exception:  # pragma: no cover - deleted dock
                continue
            members.append(sibling)
        return members

    def _span_partners(self, panel: TabPanel,
                       orientation: Qt.Orientation) -> List[TabPanel]:
        """The chained docks that occupy the same column (or row) as ``panel``.

        Compared on the span the ask is about, so a dock still being laid out -- zero width, zero
        height -- joins nothing, and a background tab holding a stale rectangle from before it was
        tabified joins nothing either unless it still sits where the panel does.
        """
        out: List[TabPanel] = []
        try:
            own = panel.geometry()
        except Exception:  # pragma: no cover - deleted dock
            return out
        if orientation == Qt.Horizontal:
            if int(own.width()) <= 1:
                return out
            span = (int(own.x()), int(own.width()))
            edge = lambda rect: (int(rect.x()), int(rect.width()))  # noqa: E731
        else:
            if int(own.height()) <= 1:
                return out
            span = (int(own.y()), int(own.height()))
            edge = lambda rect: (int(rect.y()), int(rect.height()))  # noqa: E731
        for other in self.panels():
            if other is panel or not self._alive(other):
                continue
            try:
                if other is not panel and edge(other.geometry()) == span:
                    out.append(other)
            except Exception:  # pragma: no cover - deleted dock
                continue
        return out

    def _extent_floor(self, panel: TabPanel, orientation: Qt.Orientation) -> int:
        """The least room this dock accepts, which is the clamp Qt actually honours."""
        return self._extent_floor_owner(panel, orientation)[0]

    def _extent_floor_owner(self, panel: TabPanel,
                            orientation: Qt.Orientation) -> Tuple[int, str]:
        """``(floor, tab_id)``: the group's least room and the member that demands it.

        The second half exists because a group's floor is a maximum over its members, and the member
        that sets it is usually not the one the note is written against.  In ``tabs`` the ARP column's
        head is the outliner while the 468 px belongs to the Advanced Render rows behind it, and a
        note that says ``'hierarchy:1' must keep 468 px for what it holds`` sends a reader to fix the
        wrong panel.  The name is only ever used for attribution inside one line; the number is the
        same one :meth:`_extent_floor` has always returned.

        :data:`MIN_COLUMN_W` is the product's floor for a panel column and stays arithmetic on the
        ask; the dock's own minimum is the binding one when it asks for more -- the outliner's
        toolbar folds no further than 274 px on this machine, while the Advanced Render rows push
        their column to 468 (650 px before ruling 10.116 gave the panel its own floor) -- and an
        ask under it is a promise the arrangement cannot keep.  The
        minimum read here is the group's, not just the head dock's, and the group now includes the
        chain siblings that share the column (:meth:`_group_members`).  A panel that hides its
        demand behind a scroll area has that minimum written down for it by
        :meth:`_apply_content_floor`, and the frame has :data:`MIN_VIEWPORT_W` written into its own
        dock by :meth:`_apply_frame_floor`, both of which run on every arrangement rebuild.
        """
        widest = 1
        owner = panel.tab_id
        for member in self._group_members(panel, orientation):
            try:
                hint = member.minimumSizeHint()
                if orientation == Qt.Horizontal:
                    room = max(int(member.minimumWidth()), int(hint.width()))
                else:
                    room = max(int(member.minimumHeight()), int(hint.height()))
            except Exception:  # pragma: no cover - deleted dock
                continue
            if room > widest:
                widest = room
                owner = member.tab_id
        return widest, owner

    def _fit_shares(self, wanted: Sequence[int], floors: Sequence[int], side: int) -> List[int]:
        """Raise each share to its dock's floor and take the surplus back off the flexible ones.

        A share list that sums past ``side`` asks for room the group does not have, and Qt answers
        that by shrinking every member, so the read back can never match the ask and every pass
        re-asks the same impossible thing.  Trimming the surplus off the members that are above
        their own floor is the move that leaves a geometry the next read back can agree with.

        *Which* of them pays is a product decision, and it used to be made by the loop counter:
        walking ``range(len(shares))`` handed the whole bill to the first member with slack, and
        the 3D viewport is that member in every arrangement this class builds, so a panel asking
        for 650 px of rows took the frame to its own chrome minimum of 93 px (measured before
        ruling 10.116 wrote the panel's own floor; the shipped rows ask 432 px of a 468 px dock
        today).  The donor is now
        whoever has the most room above their own floor, which is the member that can least claim
        the money was promised elsewhere; an exact tie goes to the *later* index for the same
        reason -- index 0 is the frame.  What is left over when every member sits on its floor is
        a split the group cannot be given at all, and that is what :meth:`_refusal_note` is asked
        to say rather than this function silently rounding into.
        """
        shares = [max(int(one), int(floor)) for one, floor in zip(wanted, floors)]
        floors = [int(one) for one in floors]
        surplus = sum(shares) - int(side)
        while surplus > 0:
            donor = -1
            room = 0
            for index in range(len(shares)):
                slack = shares[index] - floors[index]
                # ``>=`` so an exact tie goes to the later member, and the frame never donates a
                # tie it did not lose on the numbers.
                if slack >= room and slack > 0:
                    donor = index
                    room = slack
            if donor < 0:
                break
            take = min(room, surplus)
            shares[donor] -= take
            surplus -= take
        return [max(1, one) for one in shares]

    def _asked_shares(self, panels: List[TabPanel], side: int,
                      orientation: Qt.Orientation,
                      sizes: Optional[Callable]) -> List[int]:
        """What the arrangement itself wants, before any dock's floor has been consulted.

        Kept apart from :meth:`_wanted_shares` because the gap between the two *is* the disclosure:
        a split fitted to a floor is a different split from the one the mode promised, and comparing
        a read back against the fitted figure alone can only ever agree with itself.
        """
        wanted: List[int] = []
        if callable(sizes):
            asked = sizes(list(panels), side)
            wanted = [int(one) for one in asked]
        if len(wanted) != len(panels):
            # No opinion from the caller, or one that does not cover the group: divide the room
            # the group has, which is the only number that can be honoured.
            wanted = [int(side / len(panels))] * len(panels)
        return wanted

    def _wanted_shares(self, panels: List[TabPanel], side: int,
                       orientation: Qt.Orientation,
                       sizes: Optional[Callable]) -> List[int]:
        """The shares to ask for: the arrangement's answer, fitted to what the docks accept."""
        return self._fit_shares(
            self._asked_shares(panels, side, orientation, sizes),
            [self._extent_floor(panel, orientation) for panel in panels],
            side)

    def _apply_balance(self, panels: List[TabPanel], orientation: Qt.Orientation,
                       sizes: Optional[Callable] = None,
                       overridden: Optional[Sequence[int]] = None) -> bool:
        """Ask for the group's shares until the read back agrees with the ask.

        Each pass activates first, so the side it divides and the geometry it compares against are
        both the live ones.  A pass that agrees returns, which is what makes a repeated call --
        from the deferred pass or from a resize -- a no-op instead of another nudge.

        ``overridden`` is the split already on screen when a *replay* was asked to put the recorded
        arrangement back, position for position with ``panels``: what a caller's ``resizeDocks`` or a
        hand on a splitter managed to leave there.  The replay replaces it, so it belongs to the note
        (:meth:`_refusal_note`), and nothing passes it on a build, where there is no caller to
        contradict.

        Returns whether the read back agreed.  A pass whose answer did not change at all since the
        last one is the layout saying the limit is not the number of passes but the room, so the
        loop stops there rather than spending :data:`BALANCE_PASSES` on an immovable split.  That
        refusal is written to :meth:`balance_note` rather than dropped: the arrangement on screen is
        then not the one this class asked for, and 10.71 is about exactly that gap.
        """
        if not self._window_alive():
            return False
        live = self._competing(panels, orientation)
        if len(live) < 2:
            return False
        key = self._group_key(live, orientation)
        # What a caller asked each of these docks to be, position for position, while the record of
        # it stands: the landed split is compared against it, not against the arrangement's own ask.
        asks = self._caller_ask_shares(live, orientation)
        previous: Optional[List[int]] = None
        raw: List[int] = []
        asked: List[int] = []
        got: List[int] = []
        floors: List[int] = []
        owners: List[str] = []
        side = 0
        for _ in range(BALANCE_PASSES):
            self._activate_layout()
            side = self._group_side(live, orientation)
            try:
                detailed = [self._extent_floor_owner(panel, orientation) for panel in live]
                floors = [one[0] for one in detailed]
                # ...and who asked for it, so the note can blame the rows rather than whichever dock
                # happens to sit at the front of the group (:meth:`_extent_floor_owner`).
                owners = [one[1] for one in detailed]
                # The *unfitted* ask is kept next to the fitted one because the comparison this
                # function used to make -- read back against the ask -- was made against a figure
                # this same function had just raised to the floors.  It can only ever agree, which
                # is why the two most-used modes landed starved and silent.
                raw = self._asked_shares(live, side, orientation, sizes)
                asked = self._fit_shares(raw, floors, side)
                before = self._extents(live, orientation)
                if self._agrees(before, asked):
                    # The geometry on screen is already the ask, so this call is a report and not a
                    # nudge: returning here keeps a resize-triggered replay from handing ``resizeDocks``
                    # a split it already has.  That is not a saving of one Qt call, it is the removal
                    # of a side effect -- a redundant ``resizeDocks`` re-delivers resize events down
                    # the dock widgets, and the viewport arms and presents a frame for each of them,
                    # which is exactly the "one ask, one presented frame" accounting of ruling 10.34.
                    got = before
                else:
                    self._own_ask = True
                    try:
                        self._window.resizeDocks(live, asked, orientation)
                    finally:
                        self._own_ask = False
                    self._activate_layout()
                    if not self._window_alive():
                        return False
                    got = self._extents(live, orientation)
            except Exception as exc:
                # A pass that threw and returned ``False`` is a refusal nobody can read: the note
                # kept holding whatever an earlier group wrote.  Say what broke, and name the docks.
                self._balance_notes[key] = "{0} could not be asked for a split: {1}".format(
                    ", ".join("'{0}'".format(one.tab_id) for one in live), exc)
                # Not a refusal the current room and floors explain, so it is not anchored: the next
                # pass that has nothing to say retires it rather than hiding behind its shape.
                self._note_anchors.pop(key, None)
                self._publish_balance_note()
                return False
            if self._agrees(got, asked):
                note = self._refusal_note(live, orientation, raw, asked, got, floors, side,
                                          landed=True, owners=owners, overridden=overridden,
                                          asks=asks)
                shape = (int(side), tuple(floors), tuple(asks))
                if note:
                    self._balance_notes[key] = note
                    self._note_anchors[key] = shape
                elif overridden is not None and self._note_anchors.get(key) == shape:
                    # Nothing to report on *this* pass because the split on screen is already the one
                    # the arrangement asked for -- which is what the pass that wrote the note delivered
                    # a beat ago.  The caller's ask is still the thing being refused, and neither the
                    # room nor the floors that decide that answer moved, so the line stays on record.
                    # Without this, the replay a settle runs after its own ``resizeDocks`` clears the
                    # only disclosure there is and a narrow ask goes silently.
                    pass
                else:
                    self._balance_notes.pop(key, None)
                    self._note_anchors.pop(key, None)
                for index, panel in enumerate(live):
                    # A caller whose number is now the width on screen has nothing left to be told
                    # about, and a record of a satisfied ask would report a refusal that is not
                    # happening.  This is the only place the answer is measurable, so it is the only
                    # place the record dies.
                    if (asks[index] is not None and got and index < len(got)
                            and abs(int(got[index]) - int(asks[index])) <= BALANCE_SLACK_PX):
                        self._caller_asks.pop(str(panel.tab_id), None)
                self._publish_balance_note()
                return True
            if got == previous:
                break
            previous = got
        self._balance_notes[key] = self._refusal_note(
            live, orientation, raw, asked, got, floors, side, owners=owners,
            overridden=overridden, asks=asks)
        self._note_anchors[key] = (int(side), tuple(floors), tuple(asks))
        self._publish_balance_note()
        return False

    def _watch_caller_asks(self) -> None:
        """Keep a record of every ``resizeDocks`` this class did not make.

        :meth:`_apply_balance` can only report a substitution it learns about, and the most common
        one in this panel is a substitution it cannot learn about: an ask below a dock's own minimum
        is clamped inside ``QMainWindowLayout``, the dock keeps the width its rows demand, no
        ``Resize`` event is sent, and the settle timer that carries every other disclosure never
        arms.  The caller is left holding a number that was never on screen.  So the window's own
        entry point is wrapped once, by the manager that owns the window, and the ask is written
        down before the layout gets the chance to refuse it.

        The wrapper calls straight through and records; it does not decide anything.  The refusal is
        read where the geometry is measurable -- :meth:`_apply_balance` -- and the record of an ask
        that landed is dropped there, so a caller who got what it asked for leaves nothing on file.
        Wrapping is idempotent by a marker on the function: a second manager over one window would
        otherwise record the same ask twice, which is harmless but a lie about who is watching.
        """
        window = self._window
        try:
            original = window.resizeDocks
        except Exception:  # pragma: no cover - a window that will not answer at all
            return
        if getattr(original, "_atv_caller_watch", False):
            return

        def resize_docks(widgets, sizes, orientation, *args, **kwargs):
            out = original(widgets, sizes, orientation, *args, **kwargs)
            if not self._own_ask:
                try:
                    self._record_caller_asks(widgets, sizes, orientation)
                except Exception:  # pragma: no cover - a caller's list is not ours to police
                    pass
            return out

        resize_docks._atv_caller_watch = True
        try:
            window.resizeDocks = resize_docks
        except Exception:  # pragma: no cover - a window that will not be shadowed
            pass

    def _record_caller_asks(self, widgets: Sequence[QWidget], sizes: Sequence[int],
                            orientation: Qt.Orientation) -> None:
        """Write down the ask, then re-arm the trailing edge whether or not anything moved.

        Only the question is kept, never the answer: the answer is whatever the next pass measures,
        and an ask that lands is retired there.  The timer is armed even when the geometry came back
        unchanged, because an ask the frame refused produces no resize event at all -- without this
        beat there would be no moment at which the refusal could be read.
        """
        axis = "w" if orientation == Qt.Horizontal else "h"
        for widget, wanted in zip(widgets, sizes):
            if not isinstance(widget, TabPanel):
                continue
            try:
                self._caller_asks[str(widget.tab_id)] = (int(wanted), axis)
            except Exception:  # pragma: no cover - a size this class cannot name
                continue
        self._settle_balance.start()

    def _caller_ask_shares(self, panels: Sequence[TabPanel],
                           orientation: Qt.Orientation) -> List[Optional[int]]:
        """The ask on record for each dock of this group, position for position, else ``None``.

        Another axis is another question: a recorded width does not contradict a height ask, so the
        pair is stored together and matched here.
        """
        axis = "w" if orientation == Qt.Horizontal else "h"
        out: List[Optional[int]] = []
        for panel in panels:
            record = self._caller_asks.get(str(panel.tab_id))
            out.append(int(record[0]) if record is not None and record[1] == axis else None)
        return out

    @staticmethod
    def _agrees(got: Sequence[int], asked: Sequence[int]) -> bool:
        """Whether the geometry already on screen is the ask, within :data:`BALANCE_SLACK_PX`."""
        return (len(got) == len(asked)
                and all(abs(one - ask) <= BALANCE_SLACK_PX for one, ask in zip(got, asked)))

    @staticmethod
    def _group_key(panels: Sequence[TabPanel], orientation: Qt.Orientation) -> str:
        """Identity of one balanced group, so its refusal can be replaced and not merely appended."""
        return "%s|%s" % (",".join(str(panel.tab_id) for panel in panels),
                          "w" if orientation == Qt.Horizontal else "h")

    @staticmethod
    def _refusal_note(panels: Sequence[TabPanel], orientation: Qt.Orientation,
                      raw: Sequence[int], asked: Sequence[int], got: Sequence[int],
                      floors: Sequence[int], side: int, landed: bool = False,
                      owners: Optional[Sequence[str]] = None,
                      overridden: Optional[Sequence[int]] = None,
                      asks: Optional[Sequence[Optional[int]]] = None) -> str:
        """One line naming the split that could not be had, the dock that took the room, and whom
        it took it from -- with the axis spelled out in every clause.

        Empty only when the group landed the split the arrangement actually asked for *and* found no
        other split standing where it landed.  Everything else is a substitution, and 10.71 asks that
        a substitution a caller cannot read not be one.

        ``owners`` is the tab id of the member whose content sets each group's floor, position for
        position with ``panels``.  A tabbed group is measured as one rectangle, so the head dock is
        usually *not* the one whose rows cost the room, and a note that says "the outliner must keep
        468 px for what it holds" while the Advanced Render rows are what need it sends the reader to
        the wrong panel.  Where the two differ the clause names both, because the head is still the
        dock that is standing in the split.

        ``overridden`` is the split this group was *found* in when a replay re-asked it, position for
        position with ``panels`` -- what a caller's ``resizeDocks`` or a hand on a splitter managed to
        leave on screen.  A group can land its own recorded ask to the pixel and still be refusing
        something a caller asked for, and that is exactly the case a floor makes ordinary: an ask
        below the minimum never moves the dock, so nothing about the landed geometry mentions it.
        Comparing the found split against the landed one is what turns a silent substitution into a
        reported one -- the half of the disclosure CONTRACT.md 10.116 promises and this function used
        to skip.

        ``asks`` is what a caller last asked each dock to be, position for position, from the record
        :meth:`_record_caller_asks` keeps.  It catches the half that ``overridden`` cannot see: an
        ask under the minimum never reaches the screen, so the found split and the landed one are the
        same number and nothing about the geometry mentions the caller at all.  Comparing the landed
        width against the ask is what makes a refusal the layout absorbed by itself reportable.
        """
        names = ", ".join("'{0}'".format(panel.tab_id) for panel in panels)
        axis = "width" if orientation == Qt.Horizontal else "height"
        span = min(len(panels), len(asked))
        raw = [int(one) for one in (list(raw) + [0] * span)[:span]]
        asked = [int(one) for one in asked][:span]
        floors = [int(one) for one in (list(floors) + [0] * span)[:span]]
        owners = list(owners or []) + [panels[index].tab_id for index in range(span)]
        got = [int(one) for one in got]
        over = ([int(one) for one in overridden][:span]
                if overridden is not None and len(overridden) >= span else [])
        want = ([None if one is None else int(one) for one in asks][:span]
                if asks is not None and len(asks) >= span else [])

        def blamed(index: int) -> str:
            """The clause's subject: the dock in the split, plus the member that needs the room."""
            head = panels[index].tab_id
            owner = owners[index] if index < len(owners) else head
            if owner and owner != head:
                return "'{0}' (the rows of '{1}')".format(head, owner)
            return "'{0}'".format(head)
        takers = [(index, floors[index] - raw[index])
                  for index in range(span) if floors[index] > raw[index]]
        donors = [(index, raw[index] - asked[index])
                  for index in range(span) if raw[index] - asked[index] > 0]
        replaced = [(index, over[index]) for index in range(span)
                    if over and abs(over[index] - asked[index]) > BALANCE_SLACK_PX]
        refused = [(index, want[index]) for index in range(span)
                   if want[index] is not None and index < len(got)
                   and abs(want[index] - got[index]) > BALANCE_SLACK_PX]
        short = sum(floors) - int(side) if any(floors) else 0
        if landed and not takers and not donors and not replaced and not refused and short <= 0:
            return ""
        if landed and not takers and not donors and short <= 0 and replaced:
            # Nothing on the arrangement's own side was contradicted -- it landed exactly what it
            # asked -- so the whole of the disclosure is that a caller put something else there.
            lead = ("{0} was found split into {1} px of {2}, which is not the split on record; this "
                    "arrangement lands {3} px".format(names, over, axis, asked))
        elif landed and not takers and not donors and short <= 0:
            # ...or that a caller asked for a split the frame never let onto the screen: the widths
            # on the docks are the arrangement's own, and the only refusal here is the caller's.
            lead = ("{0} stands at {1} px of {2}, which is the split this arrangement asked for; "
                    "the split a caller asked for is not on screen".format(names, asked, axis))
        elif landed:
            lead = "{0} holds {1} px of {2} instead of the {3} this arrangement asked for".format(
                names, asked, axis, raw)
        else:
            lead = "{0} could not be split into {1} px of {2}".format(names, asked, axis)
        parts: List[str] = []
        for index, found in replaced:
            clause = ("{0} was left at {1} px of {2} by the ask that reached it and this "
                      "arrangement lands it at {3} px: the recorded split outranks the one a caller "
                      "asked for".format(blamed(index), found, axis, asked[index]))
            if floors[index] and found <= floors[index] + BALANCE_SLACK_PX:
                clause += ("; it sits on the {0} px its own content refuses to give up, so an ask "
                           "under that is answered with the minimum and not with the ask".format(
                               floors[index]))
            parts.append(clause)
        for index, wanted in refused:
            clause = ("{0} was asked by a caller to be {1} px of {2} and stands at {3} px: the ask "
                      "never reached the screen, and what is on it is the arrangement's own "
                      "split".format(blamed(index), wanted, axis, got[index]))
            if floors[index] and wanted < floors[index]:
                clause += ("; {0} px of that is the minimum {1} refuses to give up, "
                           "so an ask under it is answered with the floor and not with the "
                           "ask".format(floors[index], blamed(index)))
            parts.append(clause)
        if short > 0:
            binding = max(range(span), key=lambda index: (floors[index], index))
            parts.append("the {0} px of {1} the group holds is {2} px short of the {3} px its "
                         "docks refuse to give up, {4} px of that asked for by {5} for the "
                         "content it holds".format(
                             side, axis, short, sum(floors), floors[binding], blamed(binding)))
        for index, taken in takers:
            parts.append("{0} must keep {1} px of {2} for what it holds, {3} px more than the "
                         "arrangement offered it".format(
                             blamed(index), floors[index], axis, taken))
        for index, given in donors:
            parts.append("{0} px of {1} was taken from '{2}': {3} -> {4}".format(
                given, axis, panels[index].tab_id, raw[index], asked[index]))
        if not landed:
            if not got:
                parts.append("the layout answered nothing at all for this {0}".format(axis))
            else:
                pinned = ["'{0}'".format(panels[index].tab_id)
                          for index in range(min(span, len(got)))
                          if got[index] <= floors[index] + BALANCE_SLACK_PX]
                said = ("; the layout answers {0} px of {1}".format(got, axis))
                if pinned:
                    said += ("; {0} {1} sitting on that minimum, so this arrangement is at the "
                             "limit of what the docks will move to".format(
                                 " and ".join(pinned),
                                 "is" if len(pinned) == 1 else "are"))
                else:
                    said += ("; no dock here is at its minimum, so the split this group was asked "
                             "to divide is not the geometry the layout is using")
                parts.append(said.lstrip("; "))
        return "; ".join([lead] + parts)

    def balance_note(self) -> str:
        """Why the splits on screen are not the splits this arrangement asked for, or ``""``.

        The companion of :meth:`restore_note`, and read the same way.  Three different things make
        this non-empty, and each is a substitution the caller is entitled to know about:
        :meth:`_apply_balance` giving up after :data:`BALANCE_PASSES` because a dock's own minimum
        outranks the share the ratio offered it; a split that *did* land, but landed on the
        floor-fitted ask rather than on the ask the mode made -- the case that used to be silent; and
        a replay taking back a split somebody else put on screen, whether they reached it by
        :meth:`QMainWindow.resizeDocks` or by hand on a splitter, or an ask of theirs the frame
        refused before it reached the layout at all.  The last is what a refused ask produces: a dock
        that will not go under its own content sits still while the caller believes it moved, and the
        only trace of the refusal is the geometry that came back -- which is why the ask itself is
        recorded, and why the line stands for as long as that ask is unanswered.  That line outlives
        the pass which wrote it for as long as the room and the floors it names are unchanged, because
        the pass that puts the arrangement back is followed by one that finds the split already in
        place, and that one would otherwise report the refusal cleared.
        The second one is what the Advanced Render panel does to the frame at the default window:
        the ratio promises 806 px and the rows take 177 of them, and the read back agrees with an
        ask that had already been cut, so the only way to see it is this note.  Empty whenever every
        group landed the split it asked for, so a healthy window reports nothing.

        Read it through :meth:`atreeviewer.ui.main_window.MainWindow.snapshot`, or watch the status
        bar: the window says the line out loud the moment one appears
        (:attr:`DockManager.balance_note_changed` is the door), because a note nobody can reach is a
        fact about a layout rather than a report.  The alternative it replaces -- drawing the panel
        narrower than its rows -- is the defect CONTRACT.md 10.116 was written for.
        """
        return "; ".join(self._balance_notes[key] for key in sorted(self._balance_notes))

    def _publish_balance_note(self) -> None:
        """Emit :attr:`balance_note_changed` whenever the line's content changes.

        Cheap and idempotent, which is why every site that can change a note calls it instead of
        trying to remember which branch it is in: comparing the joined line is one string test.
        The edge the signal used to carry was the empty-to-non-empty one, and that made the
        status bar a liar the moment a refusal's *reason* moved under it: at 1100 the bar took
        the 61 px sentence, a resize to 900 then derived the 108 px sentence into
        :meth:`balance_note`, and nobody was told -- the bar went on stating a room it was no
        longer in.  So the comparison is on the content itself: a sentence that changed is
        announced again, an identical sentence on every relayout is not (the replay a settle
        runs re-derives the same line over and over, and re-announcing it is the spam this
        method's string test exists to stop), and an empty line only clears the remembered
        text -- which is what keeps the *next* refusal an announcement.
        """
        note = self.balance_note()
        if note == self._balance_note_sent:
            return
        self._balance_note_sent = note
        if not note:
            return
        try:
            self.balance_note_changed.emit(note)
        except Exception:  # pragma: no cover - shell disconnected mid-teardown
            return

    def _balance(self, panels: List[TabPanel], orientation: Qt.Orientation,
                 sizes: Optional[Callable] = None) -> None:
        """Ask for shares and land them before returning, then remember the ask.

        :meth:`_apply_balance` is run here rather than only on timers, because an arrangement
        that reaches its ratio at an unspecified later moment is an arrangement whose width
        depends on when it was looked at -- the same panel measured 767, 669 and 581 wide across
        runs of one tree.  One replay is still scheduled, on the shared trailing edge
        :data:`SETTLE_MS`: an arrangement built against a window that is not on screen yet has no
        geometry to divide, and the record is what lets that later pass put the whole arrangement
        back in one order rather than nudging one pair at a time.  The record also lets
        :meth:`_rebalance` answer a resize, the other way the split goes stale.

        What is recorded is the group's competing members, not the group as handed over: a chain
        whose second panel the user put away is one panel wide, and there is nothing to divide.
        """
        live = self._competing(panels, orientation)
        if len(live) < 2:
            return
        target = (live, orientation, sizes)
        if target not in self._balance_targets:
            self._balance_targets.append(target)
        self._apply_balance(live, orientation, sizes)
        self._settle_balance.start()

    def _rebalance(self) -> bool:
        """Put every recorded set of shares back, outermost group first.

        Qt redistributes a resized dock pair in proportion to the widths it happens to have, so
        a window taken 1280 -> 900 -> 1280 comes back an equal split rather than the arrangement
        it was built with.  The heads are balanced last during a build, which makes them the
        outermost ask, so the record is replayed backwards: the frame takes its share of the
        window first and a nested group divides the column it is left with.

        Groups that no longer have two docks holding room are dropped from the record on the way
        through -- the panels were put away or unmounted since it was written, and a replay against
        them was only ever rescued by :meth:`_apply_balance` giving up.  And because a replay is
        the answer to a resize, the arrangement that ends up on screen is a different one from the
        arrangement in the store, so a pass records whenever it moved anything or the window had
        changed size since the last write; a balance that lived only until the window closed was not
        a settled arrangement.  The second condition is the one that matters in practice: Qt
        redistributes a resized pair by itself and sometimes lands on the ratio, the replay then has
        nothing to move, and the store is left holding the widths of a window that no longer exists.
        """
        if not self._window_alive() or self._rebalancing:
            return False
        self._rebalancing = True
        try:
            return self._replay_shares()
        finally:
            self._rebalancing = False

    def _replay_shares(self) -> bool:
        """The body of :meth:`_rebalance`, held apart so the re-entrancy flag can cover all of it.

        Split rather than indented because every early return inside it has to clear the flag: a
        replay that died with :attr:`_rebalancing` up would silence the panel-resize trigger for the
        rest of the session, which is the same silent-disclosure bug 10.116 is about, in the fix.
        """
        # The demand is re-read, not remembered: a panel whose rows were re-laid-out to fit a
        # narrower slot has to hand the room back, and this is the one pass that runs after every
        # route into that state (a resize, a raise, a show, a rebuild) rather than only before one.
        for panel in self.panels():
            self._apply_floors(panel)
        self._balance_targets = [target for target in self._balance_targets
                                 if len(self._competing(target[0], target[1])) >= 2]
        # A group that stopped competing never reaches :meth:`_apply_balance` again, so the note it
        # left would outlive the arrangement it described -- a refusal about a pair of docks of which
        # one is no longer on screen.  Dropped with the record it came from.
        held = set()
        for panels, orientation, _sizes in self._balance_targets:
            live = self._competing(panels, orientation)
            if len(live) >= 2:
                held.add(self._group_key(live, orientation))
        self._balance_notes = {key: note for key, note in self._balance_notes.items()
                               if key in held}
        self._note_anchors = {key: shape for key, shape in self._note_anchors.items()
                             if key in self._balance_notes}
        named = set()
        for panels, _orientation, _sizes in self._balance_targets:
            named.update(str(one.tab_id) for one in self._competing(panels, _orientation))
        self._caller_asks = {tab_id: record for tab_id, record in self._caller_asks.items()
                            if tab_id in named}
        self._publish_balance_note()
        moved = False
        # A replay takes back a split somebody else put on screen, and the note has to say so -- but
        # only when it really was somebody else.  A window resize arms this timer too, and there Qt
        # moved the pair by itself rather than because a caller asked: the geometry found is a
        # redistribution, not an overridden ask, and reporting it would spend the disclosure on a
        # resize of the whole window.  :attr:`_geometry_stale` tells the two apart, read here before
        # the pass below clears it.
        from_caller = not self._geometry_stale
        for panels, orientation, sizes in reversed(self._balance_targets):
            live = self._competing(panels, orientation)
            before = self._extents(live, orientation)
            self._apply_balance(live, orientation, sizes,
                                overridden=before if from_caller else None)
            if self._extents(live, orientation) != before:
                moved = True
        stale = self._geometry_stale
        self._geometry_stale = False
        if moved or stale:
            self.record_arrangement()
        return moved or stale

    def eventFilter(self, obj, event):  # noqa: N802 - Qt naming
        """Re-ask the shares at the trailing edge of a resize of the window *or of a panel*.

        Qt redistributes a resized dock pair in proportion to the widths it happens to have, so a
        window taken 1280 -> 900 -> 1280 comes back an equal split rather than the arrangement it
        was built with.  The replay is debounced by :data:`SETTLE_MS`, so dragging an edge costs
        one re-ask rather than one per pixel, and only the host window's own resize marks the
        archived geometry stale, which is what makes :meth:`_rebalance` write the result back even
        when its own ask turned out to need no moving.

        A panel's own resize is the other way the arrangement leaves the screen, and until now it
        was not a trigger at all.  A caller's ``resizeDocks`` is the third, armed at the wrapper
        :meth:`_watch_caller_asks` installs, because an ask the frame clamps away sends no event here
        or anywhere.  A dock can be moved without touching the window -- by hand on a
        splitter, by :meth:`atreeviewer.ui.main_window.MainWindow.set_layout_mode` from another
        group, by a ``resizeDocks`` a caller issues after a refusal -- and each of those left
        :meth:`balance_note` printing the ask and the answer of the geometry that used to be there.
        The same 40 ms trailing edge covers them, and :attr:`_rebalancing` keeps the replay from
        feeding itself: a pass that moves a dock resends this event to every dock in the group.

        This does make the arrangement outrank a hand drag more often than ruling 10.68's closing
        paragraph assumed, and 10.116 says so: what a drag leaves behind is now a re-asked split
        with a note that explains it, rather than a stale note about a split nobody is looking at.
        """
        try:
            if event.type() != QEvent.Resize:
                return False
            if obj is self._window:
                self._geometry_stale = True
                self._settle_balance.start()
                self._retire_bars.start()
            elif isinstance(obj, TabPanel) and not self._rebalancing:
                self._settle_balance.start()
                self._retire_bars.start()
        except Exception:  # pragma: no cover - deleted host window
            return False
        return False

    def _frame_shares(self, panels: List[TabPanel], side: int) -> List[int]:
        """The frame width is ``VIEWPORT_RATIO`` times the panel column width.

        The viewport is the thing being looked at, so it gets the larger share.  The panel
        column still respects :data:`MIN_COLUMN_W` as a floor so the outliner's row zones
        remain usable at narrow window sizes.

        Every branch returns shares that divide ``side`` and nothing more: a floor invented here
        (a minimum pixel width this function believes in) would be an ask past the room the group
        has, and the dock's real minimum is applied where it can be measured --
        :meth:`_fit_shares`, the one place that sees the widgets.
        """
        equal = max(1, int(side / len(panels)))
        if len(panels) != 2:
            return [equal] * len(panels)
        frame = next((panel for panel in panels
                      if str(panel.tab_id).split(":", 1)[0] == "viewport"), None)
        if frame is None:
            return [equal] * len(panels)
        # viewport_width = VIEWPORT_RATIO * column_width
        # viewport_width + column_width = side
        # => column_width = side / (1 + VIEWPORT_RATIO)
        column_w = max(MIN_COLUMN_W, int(side / (1.0 + VIEWPORT_RATIO)))
        wanted = side - column_w
        # Ensure the viewport never gets less than the equal share.
        if wanted < equal:
            wanted = equal
            column_w = side - wanted
        return [wanted, column_w] if panels[0] is frame else [column_w, wanted]

    # ---- persistence ------------------------------------------------------
    @staticmethod
    def _alive(widget: Any) -> bool:
        """False once a Qt object's C++ side is gone.

        Qt can still deliver a queued signal to a dock or a window after it has been destroyed,
        and touching it then raises ``RuntimeError`` from inside the binding rather than returning.
        """
        try:
            from shiboken6 import isValid
            return bool(isValid(widget))
        except Exception:  # pragma: no cover - shiboken always ships with PySide6
            return True

    def _window_alive(self) -> bool:
        """False once the host QMainWindow's C++ side is gone."""
        return self._alive(self._window)

    @staticmethod
    def _stored_ids(value: Any) -> List[str]:
        """A persisted id list, whether Qt answered with a list or with one bare string.

        ``QSettings`` collapses a single element list to a scalar on the round trip, so a reader
        that assumed a list worked while two panels were open and stopped working the moment a
        person closed one -- the shape nobody's test session passes through.
        """
        if value is None:
            return []
        if isinstance(value, str):
            return [value] if value else []
        try:
            return [str(item) for item in value]
        except TypeError:
            return [str(value)]

    def _restore_order(self, order: Sequence[str]) -> bool:
        """Put the live panels back in the saved sequence; True when that changed anything.

        An id the saved arrangement does not mention -- a panel opened since the last write --
        keeps the tail, and one it mentions that no longer exists is dropped.  Nothing is
        reordered against a store that named no panel a person can still see.
        """
        known = [tab_id for tab_id in order if tab_id in self._panels]
        if not known:
            return False
        fresh = [tab_id for tab_id in self._order if tab_id not in known]
        wanted = known + fresh
        if wanted == self._order:
            return False
        self._order = wanted
        return True

    def mark_requested(self, tab_id: str) -> None:
        """Record that this session was told, by name, to open ``tab_id``.

        :meth:`restore` reads an archive that describes an *older* session, and
        :meth:`_restore_visibility` hides whatever that archive named as put away.  A panel
        somebody asked for after the archive was written is the newer instruction, so hiding it
        would undo a click that has not been recorded anywhere and report nothing: the panel
        arrives and vanishes on the next load.  Marked ids survive the read and :meth:`restore_note`
        says so.  Automatic construction does not mark -- the startup viewport and the load-time
        outliner are the window's own doing, and ruling 10.42 wants those to answer to the
        arrangement a person left.
        """
        if tab_id not in self._requested:
            self._requested.append(tab_id)

    def _restore_visibility(self, visible: Sequence[str],
                            named: Sequence[str] = ()) -> int:
        """Hide the panels the saved session kept hidden; returns how many.

        Routed through :meth:`set_tab_visible` rather than ``panel.hide()`` because the hidden
        list is what the View menu reads for its ticks and what an arrangement rebuild filters
        on: a panel hidden by hand would come back on the next mode change while still reading
        unchecked.  Persisting is paused for the loop so one restore costs one write.

        Only a panel the store *named* can be hidden by it.  A panel this session built and the
        last session never had -- the material editor on a window that opened no asset -- is absent
        from the shown list because it was absent from the archive, which is unstated rather than
        put away, and reading it as a choice hides a panel nobody touched.  ``named`` is the panel
        list as the archive left it, so a hiding the person asked for still arrives.
        """
        wanted = set(visible)
        stated = set(visible) | set(named)
        requested = set(self._requested)
        declined = [tab_id for tab_id in self._order
                    if tab_id not in wanted and tab_id in stated and tab_id in requested]
        if declined:
            sentence = ("the archive kept %s hidden; this session asked for %s by name, so the "
                        "newer request won and the panel stays open"
                        % (", ".join(declined), "it" if len(declined) == 1 else "them"))
            self._restore_note = (self._restore_note + "; " + sentence) if self._restore_note else sentence
        hidden = [tab_id for tab_id in self._order
                  if tab_id not in wanted and tab_id in stated and tab_id not in requested]
        if not hidden:
            return 0
        self.set_persist_enabled(False)
        try:
            for tab_id in hidden:
                self.set_tab_visible(tab_id, False)
        finally:
            self.set_persist_enabled(True)
        return len(hidden)

    def record_arrangement(self) -> bool:
        """Offer the current arrangement to the store; deferred until the store has been read.

        Every write that an arrangement change brings with it goes through here -- the manager's
        own, and the shell's reactions to it (a View menu rebuilt because a tab arrived is the same
        churn wearing a different hat) -- so the rule "the archive is read before it is
        overwritten" has one place to live.  :meth:`persist` is the unconditional write a caller
        asks for by name: the session ending, or a test that wants something to read back.
        """
        if not self._persist_enabled:
            return False
        self.persist()
        return True

    def persist(self) -> None:
        """Write the arrangement to the store now, because the caller said so.

        Not the route an arrangement change takes -- that is :meth:`record_arrangement`, which is deferred
        until the store has been read.  This one is for the shell saving on close and for a test
        that wants something to read back.
        """
        if not self._window_alive():
            return
        state = self._window.saveState()
        self._settings.setValue(_KEY_STATE, state)
        self._settings.setValue(_KEY_VERSION, str(LAYOUT_VERSION))
        self._settings.setValue(_KEY_MODE, self._mode)
        self._settings.setValue(_KEY_ORDER, self._order)
        # The panel list the user asked to see, which is the order less what was hidden, not the
        # set that is painted this instant: a tabified dock reads ``isVisible() == False`` while it
        # sits as the background tab of its group, so the old question recorded "which tab is up"
        # and a reader of that list would close every panel the person merely switched away from.
        # :meth:`snapshot` is where the on-screen answer belongs.
        self._settings.setValue(
            _KEY_VISIBLE, [t for t in self._order if t not in self._hidden])
        self._settings.sync()

    def restore(self) -> bool:
        """Re-apply a persisted arrangement; safe to call with nothing stored.

        This call is *the read*, and the manager's own writes are deferred until it has happened
        (see :meth:`record_arrangement`): a window that wrote the fresh default first was reading its own
        write back, which is how a panel the user put away came on screen, was recorded as shown,
        and came back put-away-in-name-only on every launch after.

        An arrangement saved by an earlier :data:`LAYOUT_VERSION` is dropped rather than
        applied: it is a picture of geometry the product no longer opens with, and keeping it
        would hide the default the user is about to judge.  The mode is read first, because a
        mode the user chose (grid, split) is an instruction, not a geometry.  Both the drop and
        the refusal to follow an unknown mode are reported through :meth:`restore_note`, because
        an archive that was ignored silently is an arrangement that lies about its own history.

        Three things are persisted and all three are read back.  ``restoreState`` carries the
        geometry -- which dock is floating, how wide each half is -- and the tab *order* and the
        hidden set ride beside it because Qt's state does not know this manager's bookkeeping:
        the order is what :meth:`panels` arranges by, and :attr:`_hidden` is what the View menu
        ticks and every rebuild filters on.  A restore that applied only the geometry reopened
        the window with the panels in creation order and every closed panel shown again, so the
        arrangement the person left was the arrangement they did not get.
        """
        self._restore_note = ""
        retired = retired_store_keys(self._settings.allKeys())
        if retired:
            # Nothing is read from a store this build cannot name, including its mode: the keys are
            # one namespace, and honouring half of a document that spells a field with a retired
            # word is how an archive ends up steering an arrangement nobody inspected.  The state
            # goes, so the same unreadable key is not reported on every launch after this one; the
            # offending key itself stays, because this manager does not delete keys it never wrote.
            self._restore_note = (
                "the layout store carries %s: a key spelled with a word this build retired, so the "
                "archived arrangement was refused and the window opened on the %r default"
                % (retired_token_note(retired), self._mode))
            self._settings.remove(_KEY_STATE)
            self._settings.sync()
            self._persist_enabled = True
            self.apply_layout_mode(self._mode, persist=False)
            return False
        mode = self._settings.value(_KEY_MODE, self._mode)
        if isinstance(mode, str) and mode in LAYOUT_MODES:
            self._mode = mode
        elif mode not in (self._mode, ""):
            # A stored instruction this build has no way to follow.  Applied silently it would be a
            # mode the menu does not tick and the window does not show; dropped silently it would be
            # a choice the user made and cannot see the reason for losing.
            self._restore_note = (
                "the layout store asked for the mode %r, which this build does not have (%s); the "
                "arrangement opens on %r instead"
                % (str(mode), ", ".join(LAYOUT_MODES), self._mode))
        stored = self._settings.value(_KEY_VERSION, "")
        # The archive has now been consulted, which is what the manager's own writes were waiting
        # for; from here on a change to the arrangement is worth recording, whether or not this
        # store turns out to be one the product still recognises.
        self._persist_enabled = True
        if str(stored) != str(LAYOUT_VERSION):
            self._settings.remove(_KEY_STATE)
            self._settings.sync()
            # The dropped geometry has to be *readable as dropped*: an unreported rebuild is the
            # silent fallback 10.71 forbids, and this one is invisible twice over -- the arrangement
            # on screen is a default, and nothing says the archive the user left is not it.
            if stored == "":
                self._restore_note = (
                    "no layout version is stamped in the store, so its geometry could have been "
                    "written against any default; it was not applied and the window opens on %r"
                    % (self._mode,))
            else:
                self._restore_note = (
                    "the archived arrangement was written for layout version %s, this build is %s; "
                    "the geometry was dropped and the %r mode the store names was rebuilt from "
                    "defaults" % (str(stored), str(LAYOUT_VERSION), self._mode))
            # The mode above is kept and has to be built: a window that reports "grid" while
            # showing the tabbed group it was assembled with would be the arrangement lying
            # about itself, which is the class of bug ruling 10.42 was written against.
            self.apply_layout_mode(self._mode, persist=False)
            return False
        order = self._stored_ids(self._settings.value(_KEY_ORDER, []))
        visible = self._stored_ids(self._settings.value(_KEY_VISIBLE, list(self._order)))
        raw = self._settings.value(_KEY_STATE)
        restored = False
        if isinstance(raw, QByteArray):
            restored = bool(self._window.restoreState(raw))
        elif raw is not None:
            try:
                restored = bool(self._window.restoreState(QByteArray(raw)))
            except Exception:  # pragma: no cover - corrupt settings
                restored = False
        # After ``restoreState``, in both directions: the geometry it puts back can raise a dock
        # this session is supposed to open without, and an arrangement rebuilt from the saved
        # order is what makes that order mean something again rather than being a list on disk.
        named = [tab_id for tab_id in order if tab_id in self._panels]
        uncovered = [tab_id for tab_id in self._order if tab_id not in named]
        reordered = self._restore_order(order)
        # A geometry archived for fewer panels than this window holds describes a smaller window.
        # ``restoreState`` has no nesting recorded for the panels it never saw, so it puts them
        # wherever its leftover state lands -- measured here as a vertical chain inside the right
        # column while ``dock/layout_mode`` said ``tabs`` and the Layout menu ticked "Tabs".  The
        # order is what the archive does speak to, so the arrangement is rebuilt from the mode,
        # which is an instruction rather than a picture (ruling 10.42's class), and the widths the
        # archive did name stay its own business.
        if uncovered:
            self._restore_note = (
                "the archive described %d of %d panels this window has (%s were never named); "
                "the arrangement was rebuilt from the %r mode"
                % (len(named), len(self._order), ", ".join(uncovered), self._mode))
        if reordered or uncovered:
            self.apply_layout_mode(self._mode, persist=False)
        if reordered:
            self.order_changed.emit()
        if self._restore_visibility(visible, order):
            restored = True
        if restored:
            self.persist()
        return restored

    def clear_persisted(self) -> None:
        self._settings.remove(_KEY_STATE)
        self._settings.remove(_KEY_VERSION)
        self._settings.remove(_KEY_MODE)
        self._settings.remove(_KEY_VISIBLE)
        self._settings.remove(_KEY_ORDER)
        self._settings.sync()

    def set_persist_enabled(self, enabled: bool) -> None:
        """Open or close the gate on the manager's *own* writes (:meth:`record_arrangement`).

        Off until :meth:`restore` has read the archive, so nothing a registration does at startup
        can overwrite the arrangement this session has not looked at yet.  A shell that is not
        going to read the store -- ``restore_layout=False``, or a throwaway window -- opens the
        gate itself.  :meth:`persist` ignores this switch; pausing it around a batch of changes is
        how :meth:`_restore_visibility` costs one write instead of one per panel.
        """
        self._persist_enabled = bool(enabled)

    def _raised_dock(self, panel: TabPanel) -> Optional[TabPanel]:
        """The member of *panel*'s tab group that is on screen, or ``None``.

        A tab group draws one dock at a time.  Qt parks the others at negative
        coordinates and stops updating their geometry, so a background tab's own
        ``width()`` describes nothing anybody can see: measured on the four-panel
        ``tabs`` arrangement at a 1280 px window, the hidden material dock reported
        1288 px -- wider than the window -- while the column it would occupy is 468 px,
        the Advanced Render dock's own floor.
        ``isVisible`` does not separate them (every dock of a shown group reports
        visible, which is why the probe reads below had to use the origin), so the
        raised member is found the way the existing guards find it: the dock whose
        geometry starts on the frame rather than off it.
        """
        if int(panel.geometry().x()) >= 0:
            return panel
        try:
            kin = list(self._window.tabifiedDockWidgets(panel))
        except Exception:
            return None
        for one in kin:
            try:
                if int(one.geometry().x()) >= 0:
                    return one
            except Exception:
                continue
        return None

    def _shown_width(self, panel: TabPanel) -> Tuple[int, str]:
        """(*width*, *state*) as drawn: what :meth:`snapshot` reports, and why.

        The state is the part that keeps the number readable.  ``"shown"`` is this
        dock's own pixels; ``"tabbed"`` means it sits in the back of a group and the
        number is the column its group holds -- the width it would have if raised, not
        a width it is currently drawn at; ``"hidden"`` means nothing shows it, so the
        number is the stale own-geometry and is worth as much as any stale number;
        ``"floating"`` is its own window.
        """
        try:
            if panel.isFloating():
                return int(panel.width()), "floating"
        except Exception:
            pass
        head = self._raised_dock(panel)
        if head is panel:
            return int(panel.width()), "shown"
        if head is not None:
            return int(head.width()), "tabbed"
        return int(panel.width()), "hidden"

    def snapshot(self) -> Dict[str, Any]:
        """Debug/inspection view of the current arrangement."""
        widths: Dict[str, int] = {}
        states: Dict[str, str] = {}
        for panel in self.panels():
            widths[panel.tab_id], states[panel.tab_id] = self._shown_width(panel)
        return {
            "mode": self._mode,
            "order": list(self._order),
            "titles": self.tab_titles(),
            # What each dock actually got, in the order the arrangement lists them: the widths are
            # the fact the reported defect was about, and a note alone cannot say how wide a panel
            # ended up.  A dock hidden behind a tab has no width of its own -- Qt leaves it holding
            # an off-frame rect -- so the column its group holds is reported instead and
            # ``width_states`` says which numbers are that substitution rather than pixels on
            # screen.  A raw ``panel.width()`` here was the trap CONTRACT.md 10.71 forbids: a
            # number the caller cannot tell from a shown one.
            "widths": widths,
            "width_states": states,
            "visible": [t for t in self._order
                        if self._panels.get(t) is not None and self._panels[t].isVisible()],
            "floating": [t for t in self._order
                         if self._panels.get(t) is not None and self._panels[t].isFloating()],
            "balance_note": self.balance_note(),
        }
