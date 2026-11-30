"""Representation selection for hierarchy nodes.

A node can expose several representations (multi-level voxel LODs and a mesh).
When a selected node has more than one, the user has to choose which one is
visualised, and every ``(node, representation)`` pair keeps its own visibility
switch (CONTRACT.md section 5).

Two coupled surfaces are provided, and they are always kept in sync so the
behaviour is consistent rather than two competing widgets:

* :class:`RepresentationPicker` -- the docked side panel, which is the source of
  truth.  It lists every selected node with the chosen representation and a
  visibility checkbox, and offers a rectangular ``QComboBox`` for the focused
  node.
* :class:`RepresentationPopup` -- the same ``QComboBox`` shown anchored next to
  the node rectangle in the graph, which is what the brief asks for on click.

Default choice rule, applied per node: whatever the controller says.  The initial
representation comes from ``controller.default_representation(node)`` (dev1's rule,
CONTRACT.md section 9.5), then from the entry the controller marked ``selected``,
and only from :func:`default_choice` when no controller is attached at all.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QLabel, QListWidget, QListWidgetItem,
    QSizePolicy, QVBoxLayout, QWidget,
)

from . import icons
from .facade import default_representation as facade_default_representation
from .facade import representation_items

#: A chosen pair, ready to become one RenderItem downstream.
Pair = Tuple[int, int, str]


def default_choice(reps: Sequence[Dict[str, Any]]) -> int:
    """Last resort index: finest voxel, else mesh.

    CONTRACT.md section 9.5 gives the initial representation rule to dev1's
    ``AtreeResource.default_representation``, so the picker asks the controller
    first (see :meth:`RepresentationPicker._initial_choice`) and only reaches this
    when there is no controller to ask, which is the offline fixture case.
    """
    if not reps:
        return -1
    last_voxel = -1
    for index, rep in enumerate(reps):
        if str(rep.get("kind", "")) == "voxel":
            last_voxel = index
    if last_voxel >= 0:
        return last_voxel
    for index, rep in enumerate(reps):
        if str(rep.get("kind", "")) == "mesh":
            return index
    return 0


def choice_index(reps: Sequence[Dict[str, Any]], chosen: Any) -> int:
    """Locate ``chosen`` (a representation mapping or object) inside ``reps``.

    Matched by cluster first because that is the identity the renderer uses, then
    by label, then by an explicit index.  Returns -1 when nothing matches so the
    caller can fall back instead of guessing.
    """
    if not reps or not isinstance(chosen, dict):
        return -1
    cluster = chosen.get("cluster")
    if cluster is not None:
        try:
            cluster = int(cluster)
        except (TypeError, ValueError):
            cluster = None
    if cluster is not None and cluster >= 0:
        for index, rep in enumerate(reps):
            if int(rep.get("cluster", -1)) == cluster:
                return index
    label = chosen.get("label")
    if label:
        for index, rep in enumerate(reps):
            if str(rep.get("label", "")) == str(label):
                return index
    index = chosen.get("index")
    if index is not None:
        try:
            number = int(index)
        except (TypeError, ValueError):
            return -1
        if 0 <= number < len(reps):
            return number
    return -1


def rep_label(rep: Dict[str, Any], index: int = -1) -> str:
    """ASCII label for one representation entry."""
    label = rep.get("label")
    if label:
        return str(label)
    node = rep.get("node", "?")
    kind = rep.get("kind", "?")
    err = float(rep.get("lod_error") or 0.0)
    if kind == "voxel":
        return "node {0} voxel ({1:.4f})".format(node, err)
    return "node {0} {1}".format(node, kind)


def _pair_key(rep: Dict[str, Any]) -> Tuple[int, int]:
    return (int(rep.get("node", -1)), int(rep.get("cluster", -1)))


# ---------------------------------------------------------------- state decoding
# A restored state comes back from JSON, where every key is a string and a bad
# entry must be dropped rather than raise: the panel has to survive a state file
# written by an older build.

def _int_list(value: Any) -> List[int]:
    out: List[int] = []
    for item in (value or []):
        try:
            out.append(int(item))
        except (TypeError, ValueError):
            continue
    return out


def _int_map(value: Any) -> Dict[int, int]:
    out: Dict[int, int] = {}
    for key, raw in (value or {}).items():
        try:
            out[int(key)] = int(raw)
        except (TypeError, ValueError):
            continue
    return out


def _pair_bool_map(value: Any) -> Dict[Tuple[int, int], bool]:
    out: Dict[Tuple[int, int], bool] = {}
    for key, raw in (value or {}).items():
        parts = str(key).split(":")
        if len(parts) != 2:
            continue
        try:
            out[(int(parts[0]), int(parts[1]))] = bool(raw)
        except (TypeError, ValueError):
            continue
    return out


def _single_int(value: Any, default: Optional[int]) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class RepresentationPicker(QWidget):
    """Side panel driving per-node representation choice and visibility."""

    #: Emitted with the current ``render_list()`` whenever it changes.
    changed = Signal(list)

    def __init__(self, controller: Any = None,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._facade: Any = controller
        self._nodes: List[int] = []
        self._focused: Optional[int] = None
        # node -> index into that node's representation list
        self._choices: Dict[int, int] = {}
        # (node, cluster) -> visible
        self._visible: Dict[Tuple[int, int], bool] = {}
        self._reps_cache: Dict[int, List[Dict[str, Any]]] = {}
        self._syncing = False
        #: True while :meth:`set_selector_state` rebuilds; suppresses intermediate emits.
        self._restoring = False
        #: Last controller rejection from :meth:`RepresentationPicker._push_choice`.
        self.choice_error = ""

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)
        # A usable floor rather than a content driven minimum.
        self.setMinimumWidth(200)

        self.header = QLabel("No node selected")
        self.header.setProperty("role", "dim")
        # Long representation labels must not become the panel's minimum width:
        # in a three way split that starves the graph next to it.  Ignored lets
        # the layout shrink the widget and Qt elides the content instead.
        self.header.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.header.setWordWrap(False)
        layout.addWidget(self.header)

        # A themed combo: the sheet styles the drop-down strip, and icons.ThemedComboBox
        # draws the arrow inside it (CONTRACT.md 10.32 -- the sheet cannot supply one without
        # an image file, and the transparent-border triangle it used to try paints a black
        # square).
        self.combo = icons.make_combo(self)
        self.combo.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.combo.setMinimumContentsLength(12)
        self.combo.setToolTip("Representation used for the focused node")
        self.combo.currentIndexChanged.connect(self._on_combo_changed)
        layout.addWidget(self.combo)

        self.list = QListWidget(self)
        self.list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list.setUniformItemSizes(True)
        self.list.itemChanged.connect(self._on_item_changed)
        layout.addWidget(self.list, 1)

        self.summary = QLabel("0 pairs")
        self.summary.setProperty("role", "dim")
        self.summary.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        layout.addWidget(self.summary)
        self.setWindowTitle("Representations")

    # ------------------------------------------------------------------ wiring
    def set_controller(self, controller: Any) -> None:
        self._facade = controller
        self._reps_cache.clear()
        self.set_nodes(self._nodes)

    def _representations(self, node: int) -> List[Dict[str, Any]]:
        cached = self._reps_cache.get(node)
        if cached is not None:
            return cached
        # CONTRACT 10.1: rows are dicts at the controller boundary and that
        # boundary is the only source of this list.  ``representation_items``
        # normalises them and records a loud boundary note when a row arrives as
        # something else (a tuple, say), so an upstream shape change shows up in
        # the status bar instead of silently emptying the picker.  The picker
        # keeps no representation heuristic of its own.
        reps = [dict(row) for row in representation_items(self._facade, int(node))]
        self._reps_cache[node] = reps
        return reps

    def _initial_choice(self, node: int,
                        reps: Sequence[Dict[str, Any]]) -> int:
        """Index of the representation ``node`` starts with, from the controller.

        Section 9.5 keeps the heuristic in dev1's resource, so the picker asks
        ``default_representation`` first, then accepts the entry the controller
        flagged as selected, and only without a controller falls back to
        :func:`default_choice`.
        """
        if not reps:
            return -1
        found = facade_default_representation(self._facade, int(node))
        if found:
            index = choice_index(reps, found)
            if index >= 0:
                return index
        for index, rep in enumerate(reps):
            if rep.get("selected"):
                return index
        return default_choice(reps)

    # ------------------------------------------------------------- node update
    def set_nodes(self, nodes: Sequence[int], focus: Optional[int] = None,
                  emit: bool = True) -> List[int]:
        """Synchronise the panel with a new selection."""
        clean = sorted({int(n) for n in nodes})
        added = [n for n in clean if n not in self._choices]
        self._nodes = clean
        for node in clean:
            if node not in self._choices:
                reps = self._representations(node)
                choice = self._initial_choice(node, reps)
                self._choices[node] = choice
                if 0 <= choice < len(reps):
                    # A freshly selected node is visible by default.
                    self._visible.setdefault(_pair_key(reps[choice]), True)
        for node in [n for n in self._choices if n not in clean]:
            self._choices.pop(node, None)
        if focus is not None and focus in clean:
            self._focused = focus
        elif self._focused not in clean:
            self._focused = clean[-1] if clean else None
        self._refresh()
        if emit:
            self._emit()
        return added

    def add_nodes(self, nodes: Sequence[int]) -> List[int]:
        return self.set_nodes(list(self._nodes) + [int(n) for n in nodes])

    def clear(self) -> None:
        self._nodes = []
        self._focused = None
        self._choices.clear()
        self._refresh()
        self._emit()

    @property
    def focused_node(self) -> Optional[int]:
        return self._focused

    def set_focused_node(self, node: int) -> None:
        if node in self._nodes:
            self._focused = node
            self._refresh()

    def selected_nodes(self) -> List[int]:
        return list(self._nodes)

    # ------------------------------------------------------------------- combo
    def populate_combo(self, node: int) -> int:
        """Fill the dropdown with every representation of ``node``."""
        outer = self._syncing
        self._syncing = True
        try:
            self.combo.clear()
            reps = self._representations(node)
            for rep in reps:
                self.combo.addItem(rep_label(rep))
            choice = self._choices.get(node, self._initial_choice(node, reps))
            if not (0 <= choice < len(reps)):
                choice = self._initial_choice(node, reps)
                self._choices[node] = choice
            self.combo.setCurrentIndex(choice)
            self.combo.setEnabled(bool(reps))
            return choice
        finally:
            self._syncing = outer

    def _on_combo_changed(self, index: int) -> None:
        if self._syncing or self._focused is None or index < 0:
            return
        self.choose(self._focused, index)

    def choose(self, node: int, index: int) -> bool:
        """Force a specific representation index for ``node``."""
        reps = self._representations(node)
        if not (0 <= index < len(reps)):
            return False
        previous = self._choices.get(node, -1)
        if previous == index:
            return True
        self._choices[node] = index
        self._visible.setdefault(_pair_key(reps[index]), True)
        self._push_choice(node, reps[index])
        if node == self._focused:
            # Mirror into the panel combo without re-entering this method.
            self.combo.blockSignals(True)
            self.combo.setCurrentIndex(index)
            self.combo.blockSignals(False)
        self._refresh()
        self._emit()
        return True

    def _push_choice(self, node: int, rep: Dict[str, Any]) -> None:
        """Tell the controller, so the CLI and the GUI keep one selection model.

        The cluster is sent rather than the list index: an index is a UI detail
        that changes when the representation list changes, a cluster does not.
        A controller that cannot take the choice yet is recorded in
        :attr:`choice_error` instead of blocking the view.
        """
        self.choice_error = ""
        sender = getattr(self._facade, "choose", None)
        if not callable(sender):
            return
        cluster = int(rep.get("cluster", -1))
        ref = cluster if cluster >= 0 else int(rep.get("index", -1))
        try:
            sender(int(node), ref)
        except Exception as exc:
            self.choice_error = "{0}: {1}".format(type(exc).__name__, exc)

    def choose_cluster(self, node: int, cluster: int) -> bool:
        for index, rep in enumerate(self._representations(node)):
            if int(rep.get("cluster", -1)) == int(cluster):
                return self.choose(node, index)
        return False

    def current_choice(self, node: int) -> Optional[Dict[str, Any]]:
        reps = self._representations(node)
        index = self._choices.get(node, -1)
        if 0 <= index < len(reps):
            return reps[index]
        return None

    # ------------------------------------------------------------------ list
    def _refresh(self) -> None:
        self._syncing = True
        try:
            if self._focused is not None:
                self.populate_combo(self._focused)
            else:
                self.combo.clear()
                self.combo.setEnabled(False)
            self.list.clear()
            for node in self._nodes:
                reps = self._representations(node)
                index = self._choices.get(node, -1)
                if 0 <= index < len(reps):
                    rep = reps[index]
                    key = _pair_key(rep)
                    text = "N{0}  {1}".format(node, rep_label(rep))
                    item = QListWidgetItem(text)
                    item.setData(Qt.UserRole, node)
                    item.setData(Qt.UserRole + 2, key)
                    item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                    item.setCheckState(
                        Qt.Checked if self._visible.get(key, True) else Qt.Unchecked)
                else:
                    item = QListWidgetItem("N{0}  (no representation)".format(node))
                    item.setFlags(Qt.NoItemFlags)
                if node == self._focused:
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                self.list.addItem(item)
        finally:
            self._syncing = False
        visible = len(self.render_list())
        self.summary.setText("{0} selected, {1} visible".format(
            len(self._nodes), visible))
        if self._focused is not None:
            count = len(self._representations(self._focused))
            self.header.setText("Focused node {0} ({1} representation{2})".format(
                self._focused, count, "" if count == 1 else "s"))
        elif self._nodes:
            self.header.setText("{0} nodes selected".format(len(self._nodes)))
        else:
            self.header.setText("No node selected")

    def _on_item_changed(self, item: QListWidgetItem) -> None:
        if self._syncing:
            return
        key = item.data(Qt.UserRole + 2)
        node = item.data(Qt.UserRole)
        if key is None or node is None:
            return
        self._visible[tuple(key)] = item.checkState() == Qt.Checked
        self._refresh_summary()
        self._emit()

    def _refresh_summary(self) -> None:
        self.summary.setText("{0} selected, {1} visible".format(
            len(self._nodes), len(self.render_list())))

    # ------------------------------------------------------------- visibility
    def set_pair_visible(self, node: int, cluster: int, visible: bool) -> None:
        self._visible[(int(node), int(cluster))] = bool(visible)
        self._refresh()
        self._emit()

    def is_visible(self, node: int, cluster: int) -> bool:
        return bool(self._visible.get((int(node), int(cluster)), True))

    # ------------------------------------------------------------- downstream
    # ------------------------------------------------------------ state bridge
    def selector_state(self) -> Dict[str, Any]:
        """Everything needed to put this panel back the way the user left it.

        A node id list is not the selection.  The chosen representation per node,
        the visibility of each ``(node, cluster)`` pair and which node is focused
        are what was actually set, and a reload throws them away unless they are
        captured.  Keys are flattened to strings so the whole structure survives
        JSON, which is what ``QSettings`` stores.
        """
        return {
            "nodes": list(self._nodes),
            "focused": self._focused,
            "choices": {str(node): int(index)
                        for node, index in self._choices.items()},
            "visible": {"{0}:{1}".format(int(node), int(cluster)): bool(value)
                        for (node, cluster), value in self._visible.items()},
        }

    def set_selector_state(self, state: Any) -> bool:
        """Restore :meth:`selector_state`, emitting :attr:`changed` exactly once.

        Order matters: the node list is applied first so the stored indexes land
        on nodes that exist, then the per node choices, then visibility, then the
        focus.  Anything the current asset cannot honour (an index past the end of
        a representation list, a pair the asset no longer has) is skipped rather
        than forced, so restoring across two different assets degrades to the
        normal default rule instead of an error.
        """
        if not isinstance(state, dict):
            return False
        nodes = _int_list(state.get("nodes"))
        choices = _int_map(state.get("choices"))
        visible = _pair_bool_map(state.get("visible"))
        focused = _single_int(state.get("focused"), None)
        self._restoring = True
        try:
            self._visible = visible
            self._choices = {}
            self.set_nodes(nodes, focus=focused, emit=False)
            for node in self._nodes:
                reps = self._representations(node)
                if not reps:
                    continue
                index = choices.get(node, -1)
                if not (0 <= index < len(reps)):
                    index = max(0, self._initial_choice(node, reps))
                self._choices[node] = index
                self._visible.setdefault(_pair_key(reps[index]), True)
                self._push_choice(node, reps[index])
            if focused is not None and focused in self._nodes:
                self._focused = focused
            self._refresh()
        finally:
            self._restoring = False
        self._emit()
        return True

    def render_list(self) -> List[Tuple[int, int, str]]:
        """``(node, cluster, kind)`` triples that should be drawn right now."""
        out: List[Tuple[int, int, str]] = []
        for node in self._nodes:
            rep = self.current_choice(node)
            if rep is None:
                continue
            key = _pair_key(rep)
            if not self._visible.get(key, True):
                continue
            out.append((node, key[1], str(rep.get("kind", "mesh"))))
        return out

    def render_spaces(self) -> Dict[Tuple[int, int], str]:
        """Space of every rendered cluster, so the caller picks the transform.

        Assembly-space clusters must not receive an instance transform; this map
        exists so that rule cannot be silently dropped during integration.
        """
        out: Dict[Tuple[int, int], str] = {}
        for node in self._nodes:
            rep = self.current_choice(node)
            if rep is None:
                continue
            key = _pair_key(rep)
            if self._visible.get(key, True):
                out[key] = str(rep.get("space", "part"))
        return out

    def _emit(self) -> None:
        if self._restoring:
            return
        self.changed.emit(self.render_list())

    def snapshot(self) -> Dict[str, Any]:
        return {
            "nodes": list(self._nodes),
            "focused": self._focused,
            "choices": dict(self._choices),
            "visible": {str(k): v for k, v in self._visible.items()},
            "render": self.render_list(),
        }


class RepresentationPopup(icons.ThemedComboBox):
    """Dropdown anchored next to a node, listing all its representations.

    Shown when the clicked node exposes more than one representation, per the
    brief.  It is a real ``QComboBox`` (rectangular through the theme) so the
    interaction matches the side panel, and it commits straight back into the
    owning :class:`RepresentationPicker`.  The themed arrow is the same one the
    side panel combo carries, so the two affordances cannot drift.
    """

    chosen = Signal(int, int)  # node, representation index

    #: ``QComboBox::drop-down`` width plus its 1px left border in the theme.
    _ARROW_W = 18
    #: Item view padding and box border around the text.
    _PADDING_W = 26

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._node: Optional[int] = None
        self.currentIndexChanged.connect(self._on_index)
        self.activated.connect(lambda _i: self.hide())

    def show_for(self, node: int, reps: Sequence[Dict[str, Any]],
                 current: int, anchor: QRect,
                 host: Optional[QWidget] = None) -> bool:
        """Pop up next to ``anchor`` (widget coordinates of the node box)."""
        if len(reps) < 2:
            return False
        self._node = node
        self.blockSignals(True)
        try:
            self.clear()
            for rep in reps:
                self.addItem(rep_label(rep))
            if 0 <= current < len(reps):
                self.setCurrentIndex(current)
        finally:
            self.blockSignals(False)
        reference = host if host is not None else self.parent()
        origin = anchor.topRight() + QPoint(6, 0)
        if reference is not None:
            origin = reference.mapToGlobal(origin)
        parent = self.parentWidget()
        # ``mapToGlobal`` above says the point is a screen point, so it has to be
        # converted back before ``move()``: a popup parented to the window would
        # otherwise land offset from its node by however far the window sits from the
        # screen origin.  A windowed popup already takes global coordinates directly.
        if parent is not None and not self.isWindow():
            origin = parent.mapFromGlobal(origin)
        room = int(parent.width() - origin.x() - 8) if parent is not None else 0
        self.resize_to_items(room)
        self.move(origin)
        self.show()
        self.raise_()
        return True

    def resize_to_items(self, room: int = 0) -> int:
        """Widen the box until the longest label reads without an ellipsis.

        Under a stylesheet ``QComboBox`` keeps its ~100px default hint, which truncates
        labels such as ``node 12 voxel LOD 3 (0.0123)`` exactly where the value is.  The
        panel combo may elide on purpose because a layout has to share it, but this box
        floats over the graph with its own space, so it sizes to its content.  ``room``
        is the width still available inside the parent; when it is positive it wins, so a
        long label can never push the box past the window edge.
        """
        metrics = self.fontMetrics()
        widest = 0
        for index in range(self.count()):
            widest = max(widest, metrics.horizontalAdvance(self.itemText(index)))
        wanted = widest + self._ARROW_W + self._PADDING_W
        if room > 0:
            wanted = min(wanted, room)
        width = max(self.sizeHint().width(), wanted, 120)
        self.resize(width, self.sizeHint().height())
        return width

    def _on_index(self, index: int) -> None:
        if self._node is not None and index >= 0:
            self.chosen.emit(self._node, index)
