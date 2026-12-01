"""Tab/dock creation, visibility, named layouts and persistence.

The window is built entirely out of ``QDockWidget`` panels on top of a
``QMainWindow`` that has *no* central widget: verified on this machine, removing
the central widget lets the docks fill the whole client area, and
``setDockNestingEnabled(True)`` makes the four layout modes below expressible as
pure dock arrangements.  That keeps one drag/reorder mechanism (native dock
dragging, including dragging to the outer edges and floating) instead of two.

Layout modes
    tabs     every panel tabified into one group
    split_h  panels side by side (horizontal split chain)
    split_v  panels stacked (vertical split chain)
    grid     two columns, panels split vertically inside each column

Panel ids are ASCII slugs; titles are free text but also sanitized to ASCII so
``QSettings`` keys and object names stay portable.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence

from PySide6.QtCore import QByteArray, QEvent, QObject, QSettings, Qt, QTimer, Signal
from PySide6.QtWidgets import QDockWidget, QMainWindow, QWidget

from . import icons

#: Events after which a dock has been (re)polished, and therefore has had its title bar button
#: icons replaced by whatever its style answers.  ``StyleChange`` is what a sheet edit sends.
_TITLEBAR_EVENTS = (QEvent.Polish, QEvent.Show, QEvent.StyleChange)

#: Supported layout modes, in menu order.
LAYOUT_MODES: Sequence[str] = ("tabs", "split_h", "split_v", "grid")

_ORG = "ATreeViewer"
_APP = "ATreeViewer"
_KEY_STATE = "dock/state"
_KEY_MODE = "dock/layout_mode"
_KEY_VISIBLE = "dock/visible"
_KEY_ORDER = "dock/order"

_SLUG_RE = re.compile(r"[^A-Za-z0-9_]+")


def ascii_slug(text: str, fallback: str = "panel") -> str:
    """Turn arbitrary text into an ASCII object-name friendly slug."""
    cleaned = _SLUG_RE.sub("_", (text or "").strip()).strip("_")
    return cleaned or fallback


class TabPanel(QDockWidget):
    """One closable, floatable, draggable tab wrapping a content widget."""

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
        # Closing through the title bar button must run the same bookkeeping as
        # close_tab(); QDockWidget hides itself instead of emitting anything.
        self._internal_close = False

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
        filter, which is the part that survives ``setFloating``: floating replaces the icon after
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
    tab_raised = Signal(str)
    order_changed = Signal()
    layout_mode_changed = Signal(str)

    def __init__(self, main_window: QMainWindow,
                 settings: Optional[QSettings] = None) -> None:
        super().__init__(main_window)
        self._window = main_window
        self._settings = settings if settings is not None else QSettings(_ORG, _APP)
        self._panels: Dict[str, TabPanel] = {}
        self._order: List[str] = []
        self._hidden: List[str] = []
        # tab_id -> dock area the user dropped it in.  Tracked explicitly because
        # a layout rebuild has to re-add panels somewhere, and hardcoding one area
        # would silently undo every drag to the right/top/bottom edge.
        self._areas: Dict[str, Qt.DockWidgetArea] = {}
        self._mode = "tabs"
        self._counter = 0
        self._persist_enabled = True
        # Set by the shell through :meth:`set_close_handler`.  The manager knows how to
        # unmount a panel; only the shell knows what a panel is holding.
        self._on_closing = None
        #: One line per close that could not be completed, never swallowed silently.
        self._close_errors: List[str] = []
        main_window.setDockNestingEnabled(True)
        # No central widget means the dock areas own the full client rect.
        main_window.setCentralWidget(None)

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

    def active_tab(self) -> Optional[str]:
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
            if select:
                self.raise_tab(tab_id)
            return tab_id

        panel = TabPanel(tab_id, title, content, self._window)
        panel.closed.connect(self._handle_panel_closed)
        # Deliberately NOT tracking visibilityChanged here: tabifying and raising
        # a panel hide its group siblings, so that signal cannot tell a user hide
        # apart from ordinary tab churn.  _hidden is maintained only by the
        # explicit set_tab_visible()/close_tab() paths.
        self._panels[tab_id] = panel
        self._order.append(tab_id)
        self._areas.setdefault(tab_id, Qt.LeftDockWidgetArea)
        self._window.addDockWidget(self._areas[tab_id], panel)
        self.apply_layout_mode(self._mode, persist=False)
        panel.show()
        if select:
            panel.raise_()
            self.tab_raised.emit(tab_id)
        self.tab_added.emit(tab_id)
        self.order_changed.emit()
        self.persist()
        return tab_id

    def replace_content(self, tab_id: str, content: QWidget) -> bool:
        panel = self._panels.get(tab_id)
        if panel is None:
            return False
        panel.setWidget(content)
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
        self._areas.pop(tab_id, None)
        # Released *before* the unmount, while the content widget is still alive.
        # CONTRACT.md section 9.2: a rendercanvas whose Qt widget is deleted while a
        # renderer still holds its texture aborts the process (exit 139), and that
        # release sequence only exists inside the panel's own ``dispose()``.  Qt's
        # deferred delete cannot play that part: it runs from the event loop, which the
        # bootstrap and headless teardown paths never enter, and by then the object the
        # shell needs to hear from may already be gone.
        self._notify_closing(tab_id, content)
        self._window.removeDockWidget(panel)
        panel.closed.disconnect(self._handle_panel_closed)
        panel.deleteLater()
        self.tab_closed.emit(tab_id)
        self.apply_layout_mode(self._mode, persist=False)
        self.order_changed.emit()
        self.persist()
        return True

    def set_close_handler(self, handler: Optional[Any]) -> None:
        """Install ``handler(tab_id, content_widget)``, called before a panel is unmounted.

        Both ways of closing a tab come through here: the shell's ``close_tab`` and the
        title bar's own close button, whose ``closeEvent`` is turned into a
        :meth:`close_tab` call by :meth:`_handle_panel_closed`.  A release step that only
        hung on one of the two would leave the other one leaking.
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
        self.close_tab(tab_id)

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
        self.persist()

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
        panel = self._panels.get(tab_id)
        if panel is None:
            return False
        panel.setVisible(True)
        panel.raise_()
        self.tab_raised.emit(tab_id)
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
        self.persist()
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
        if panels:
            # Detach first: tabify/split state is sticky, and re-adding in the
            # requested order is the only reliable way to switch modes.
            for panel in panels:
                self._window.removeDockWidget(panel)
            # Arrange each dock area on its own so a panel the user dragged to
            # the right/top/bottom edge keeps that edge.
            groups: Dict[Qt.DockWidgetArea, List[TabPanel]] = {}
            for panel in panels:
                area = self._areas.setdefault(panel.tab_id, Qt.LeftDockWidgetArea)
                self._window.addDockWidget(area, panel)
                groups.setdefault(area, []).append(panel)
            for group in groups.values():
                self._arrange_group(group)
            for panel in panels:
                if panel.tab_id not in self._hidden:
                    panel.setVisible(True)
            visible = [p for p in panels if p.tab_id not in self._hidden]
            if visible:
                visible[0].raise_()
        if persist:
            self.persist()
        return self._mode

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

    def _balance(self, panels: List[TabPanel],
                 orientation: Qt.Orientation) -> None:
        """Ask for equal shares.

        ``resizeDocks`` is applied against the *current* layout, so calling it in
        the same pass as the splits lands on the pre-split geometry.  It is run
        once immediately and once more from a zero timer, after Qt has activated
        the new arrangement.
        """
        if len(panels) < 2:
            return

        def apply_sizes() -> None:
            if not self._window_alive():
                return
            side = (self._window.width() if orientation == Qt.Horizontal
                    else self._window.height())
            share = max(120, int(side / len(panels)))
            try:
                self._window.resizeDocks(panels, [share] * len(panels), orientation)
            except Exception:  # pragma: no cover - deleted dock or odd signature
                pass

        apply_sizes()
        QTimer.singleShot(0, apply_sizes)

    # ---- persistence ------------------------------------------------------
    def _window_alive(self) -> bool:
        """False once the host QMainWindow's C++ side is gone.

        Qt can still deliver a queued signal to a dock after the window has been
        destroyed, and touching it then raises RuntimeError from inside the
        binding rather than returning.
        """
        try:
            from shiboken6 import isValid
            return bool(isValid(self._window))
        except Exception:  # pragma: no cover - shiboken always ships with PySide6
            return True

    def persist(self) -> None:
        if not self._persist_enabled or not self._window_alive():
            return
        state = self._window.saveState()
        self._settings.setValue(_KEY_STATE, state)
        self._settings.setValue(_KEY_MODE, self._mode)
        self._settings.setValue(_KEY_ORDER, self._order)
        self._settings.setValue(
            _KEY_VISIBLE,
            [t for t in self._order
             if self._panels.get(t) is not None and self._panels[t].isVisible()])
        self._settings.sync()

    def restore(self) -> bool:
        """Re-apply a persisted arrangement; safe to call with nothing stored."""
        mode = self._settings.value(_KEY_MODE, self._mode)
        if isinstance(mode, str) and mode in LAYOUT_MODES:
            self._mode = mode
        raw = self._settings.value(_KEY_STATE)
        restored = False
        if isinstance(raw, QByteArray):
            restored = bool(self._window.restoreState(raw))
        elif raw is not None:
            try:
                restored = bool(self._window.restoreState(QByteArray(raw)))
            except Exception:  # pragma: no cover - corrupt settings
                restored = False
        return restored

    def clear_persisted(self) -> None:
        self._settings.remove(_KEY_STATE)
        self._settings.remove(_KEY_MODE)
        self._settings.remove(_KEY_VISIBLE)
        self._settings.remove(_KEY_ORDER)
        self._settings.sync()

    def set_persist_enabled(self, enabled: bool) -> None:
        self._persist_enabled = bool(enabled)

    def snapshot(self) -> Dict[str, Any]:
        """Debug/inspection view of the current arrangement."""
        return {
            "mode": self._mode,
            "order": list(self._order),
            "titles": self.tab_titles(),
            "visible": [t for t in self._order
                        if self._panels.get(t) is not None and self._panels[t].isVisible()],
            "floating": [t for t in self._order
                         if self._panels.get(t) is not None and self._panels[t].isFloating()],
        }
