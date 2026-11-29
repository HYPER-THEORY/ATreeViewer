"""2D directed graph tab for the BVH node hierarchy.

Root is on the left, depth grows to the right, siblings are stacked vertically.
Nodes are rectangular frames (no rounded corners, per the theme) drawn as plain
``QGraphicsRectItem`` plus two text lines showing node id, mip level, leaf flag,
owning instance/part, representation count and LOD error.

Interaction contract (CONTRACT.md section 5):
    wheel                zoom anchored under the cursor
    middle drag          pan
    left click           select one node
    ctrl + left click    toggle a node in the selection
    shift + left click   add a node to the selection
    left drag / shift    rubber band select (replace, or add with a modifier)

Selection is tracked by this widget rather than by ``QGraphicsScene`` so the
add/replace/toggle semantics are exact and a repaint touches only the items whose
state actually changed.  That is what keeps the 2361 node asset responsive:
rebuild is O(n) once, selection changes are O(delta), and text is hidden below a
zoom threshold so far-out navigation only moves rectangles.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from PySide6.QtCore import QPoint, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QPainterPath, QPen
from PySide6.QtWidgets import (
    QFrame, QGraphicsRectItem, QGraphicsScene, QGraphicsSimpleTextItem,
    QGraphicsView, QHBoxLayout, QRubberBand, QSplitter, QVBoxLayout, QWidget,
)

from . import theme

#: Box size and gaps in scene units.
NODE_W = 176.0
NODE_H = 44.0
GAP_X = 64.0
GAP_Y = 12.0
#: Zoom clamps, so a stray wheel burst cannot lose the graph entirely.
MIN_ZOOM = 0.02
MAX_ZOOM = 24.0
ZOOM_STEP = 1.18
#: Fallback text-cutoff zoom, used only when no projected box width can be measured (a view
#: that has not been laid out yet).  Ruling R9 demoted this from the criterion to the
#: fallback: the criterion is :data:`LABEL_MIN_BOX_PX`.
LABEL_ZOOM = 0.28

#: Projected width, in device pixels, one node box needs before its text is drawn.
#: This is the label criterion (ruling R9): readability follows the size the box is painted
#: at, which folds the zoom, the scene layout and the screen's pixel density into one
#: measurable number instead of a bare scale factor.  The value is the zoom fallback
#: expressed in pixels, so the two criteria agree wherever both can be measured.
#:
#: The exemption that makes this a real rule instead of a renamed constant: a selected node,
#: and the node under the cursor, keep their text at any zoom.  Ruling R9's complaint was
#: that at the fitted-out zoom of a 2300 node tree the honest answer to "which node is this"
#: was "none of them" -- including for the node the person had just clicked.
LABEL_MIN_BOX_PX = NODE_W * LABEL_ZOOM

#: Where the two label lines sit inside a node box, in scene units: the identity line first,
#: the detail line under it.
LABEL_BOX_OFFSET = (5.0, 3.0, 22.0)
#: Line pitch, in device pixels, for the same two lines when they are drawn as a callout
#: above a box too small to hold them.
LABEL_CALL_PX = 12.0

#: QGraphicsItem data role holding the node index. Kept well clear of the roles
#: Qt uses internally.
ROLE_NODE = 0x100
#: Sentinel role value stored on edges so hit testing can ignore them.
_EDGE_NODE = -1


class HierarchyGraph(QGraphicsView):
    """Interactive BVH hierarchy view."""

    #: Emitted with the sorted selection whenever it changes.
    selection_changed = Signal(list)
    #: Emitted when the user double clicks a node.
    node_activated = Signal(int)

    def __init__(self, parent: Optional[QWidget] = None,
                 controller: Any = None) -> None:
        super().__init__(parent)
        self._facade: Any = controller
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.AnchorViewCenter)
        self.setDragMode(QGraphicsView.NoDrag)
        self.setFrameShape(QFrame.NoFrame)
        # Panning is drag driven (wheel zooms, middle drag pans), so the scroll
        # bars are decorative at best.  Left enabled they also *clamp* panning:
        # QGraphicsView folds a translate() back into the scroll bar range, and
        # whenever the tree fits the viewport that range is zero, so the drag is
        # silently dropped.  Off makes free panning deterministic.
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setBackgroundBrush(QColor(theme.PALETTE["canvas_bg"]))
        self.setViewportUpdateMode(QGraphicsView.MinimalViewportUpdate)
        self.setCacheMode(QGraphicsView.CacheBackground)
        self.setOptimizationFlag(QGraphicsView.DontAdjustForAntialiasing, True)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)

        self._items: Dict[int, QGraphicsRectItem] = {}
        self._labels: Dict[int, List[QGraphicsSimpleTextItem]] = {}
        self._edges: List[Tuple[int, int, Any]] = []
        self._geometry: Dict[int, Tuple[float, float, int, bool]] = {}
        self._selected: Set[int] = set()
        self._zoom = 1.0
        self._pan_origin: Optional[QPoint] = None
        self._band_origin: Optional[QPoint] = None
        self._band: Optional[QRubberBand] = None
        self._left_drag_mode = "band"
        self._build_count = 0
        self._content_center = None
        self._pending_fit = False
        # Auto framing stops as soon as the user zooms or pans, so a resize never
        # throws away where they had navigated to.
        self._user_framed = False
        self._labels_enabled = True
        self._labels_shown = True
        #: Node currently under the cursor, -1 for none.  Hover is what makes a label
        #: exemption mean anything in a dock nobody can read at the fitted zoom, and the
        #: view already has mouse tracking on, so tracking it costs one hit test per move.
        self._hover_node = -1
        #: Last (criterion, exemptions) pair the label items were set from, so a zoom step
        #: that changes nothing does not walk every text item.
        self._label_state: Tuple[bool, Tuple[int, ...]] = (True, ())

        self._pen_normal = QPen(QColor(theme.PALETTE["node_border"]))
        self._pen_normal.setWidth(1)
        self._pen_selected = QPen(QColor(theme.ACCENT))
        self._pen_selected.setWidth(2)
        self._brush_normal = QBrush(QColor(theme.PALETTE["node_bg"]))
        self._brush_selected = QBrush(QColor(theme.PALETTE["hover"]))
        self._edge_pen = QPen(QColor(theme.PALETTE["node_edge"]))
        self._edge_pen.setWidth(1)
        self._edge_pen_selected = QPen(QColor(theme.ACCENT))
        self._edge_pen_selected.setWidth(2)
        self._text_brush = QBrush(QColor(theme.PALETTE["fg"]))

        # A controller handed to the constructor means "draw it now"; without this
        # the tab is visibly empty until some later rebuild, which makes the
        # widget unusable for embedders that only construct and show it.
        if controller is not None:
            self.rebuild()

    # ------------------------------------------------------------------ setup
    def set_controller(self, controller: Any) -> None:
        self._facade = controller
        self.rebuild()

    def set_left_drag_mode(self, mode: str) -> None:
        """``"band"`` (default) or ``"pan"`` for a left drag on background."""
        if mode not in ("band", "pan"):
            raise ValueError("left drag mode must be 'band' or 'pan'")
        self._left_drag_mode = mode

    def left_drag_mode(self) -> str:
        return self._left_drag_mode

    # ---------------------------------------------------------- construction
    def rebuild(self) -> None:
        """Recreate the whole scene from the controller's hierarchy."""
        if self._facade is None:
            self._clear()
            return
        node_ids = self._call("node_ids", default=[]) or []
        infos: Dict[int, Dict[str, Any]] = {}
        for node in node_ids:
            infos[int(node)] = dict(self._node_info(int(node)))
        if not infos:
            self._clear()
            return
        roots, children = self._derive_tree(infos)
        positions = self._layout(infos, roots, children)

        self.setUpdatesEnabled(False)
        try:
            self._clear()
            # No spatial index while populating, BspTree afterwards for picks.
            self._scene.setItemIndexMethod(QGraphicsScene.NoIndex)
            for node in sorted(positions):
                x, y, depth, leaf = positions[node]
                rect = self._scene.addRect(QRectF(x, y, NODE_W, NODE_H),
                                           self._pen_normal, self._brush_normal)
                rect.setData(ROLE_NODE, node)
                rect.setZValue(1.0)
                self._items[node] = rect
                self._geometry[node] = (x, y, depth, leaf)
                self._add_labels(rect, node, infos[node], depth, leaf)
            self._add_edges(children, positions)
            self._scene.setItemIndexMethod(QGraphicsScene.BspTreeIndex)
            bounds = self._scene.itemsBoundingRect()
            # The scroll bars are hidden but still authoritative: QGraphicsView
            # reconciles a matrix translation against the scroll range, so a scene
            # no larger than the viewport gives a zero range and drag panning is
            # thrown away.  Padding generously in every direction keeps panning
            # live at any zoom, and symmetric padding keeps the content centered.
            pad = max(2000.0, 3.0 * bounds.width(), 3.0 * bounds.height())
            self._scene.setSceneRect(bounds.adjusted(-pad, -pad, pad, pad))
            self._content_center = bounds.center()
            self._build_count += 1
            # A rebuild describes a different tree, so inherited zoom or pan from
            # the previous asset would be meaningless; always start framed at 1:1
            # and looking at the content, not at the surrounding pan padding.
            self._zoom = 1.0
            self.resetTransform()
            self._refresh_labels(force=True)
            # Framing needs a real viewport size, which a freshly built tab does
            # not have yet; fit now when possible and otherwise on first show.
            self._user_framed = False
            self._pending_fit = True
            self._maybe_fit()
            self._apply_selection_styles(set(self._selected))
        finally:
            self.setUpdatesEnabled(True)

    def _clear(self) -> None:
        self._scene.clear()
        self._items.clear()
        self._labels.clear()
        self._edges.clear()
        self._geometry.clear()
        # Node ids are the next rebuild's business, so both the hover pointer and the
        # label cache have to be forgotten with the items they described.
        self._hover_node = -1
        self._label_state = (bool(self._labels_enabled), ())

    def _call(self, method: str, default: Any = None) -> Any:
        fn = getattr(self._facade, method, None)
        return fn() if callable(fn) else default

    def _node_info(self, node: int) -> Dict[str, Any]:
        fn = getattr(self._facade, "node_info", None)
        if callable(fn):
            return dict(fn(node) or {})
        return {}

    def _add_labels(self, rect: QGraphicsRectItem, node: int,
                    info: Dict[str, Any], depth: int, leaf: bool) -> None:
        reps = _as_int(info.get("representation_count"),
                       len(info.get("representations") or []))
        mip = _as_int(info.get("mip_level"), depth)
        inst = info.get("instance")
        part = info.get("part")
        ident = "i{0}".format(inst) if inst is not None else (
            "p{0}".format(part) if part is not None else "--")
        lod = float(info.get("lod_error") or 0.0)
        line1 = QGraphicsSimpleTextItem("#{0} {1} m{2} r{3}".format(
            node, "leaf" if leaf else "node", mip, reps), rect)
        line2 = QGraphicsSimpleTextItem("{0} lod {1:.4f}".format(ident, lod), rect)
        # Anchored to the box, not to the parent's origin.  ``addRect(QRectF(x, y, ...))``
        # gives an item whose pos is (0, 0) and whose geometry carries the layout position, so
        # a child at (5, 3) lands at scene (5, 3) -- every node's text stacked in one heap near
        # the origin instead of on its own box.  The box origin has to be added explicitly, and
        # :meth:`_place_label` is the only place that knows how, because the exempt callout
        # offsets the box origin in device units instead of scene units.
        for index, label in enumerate((line1, line2)):
            label.setBrush(self._text_brush)
            label.setFlag(QGraphicsSimpleTextItem.ItemIsSelectable, False)
            label.setZValue(2.0)
            self._place_label(label, rect.rect(), index, 2, exempt=False)
        self._labels[node] = [line1, line2]

    def _place_label(self, item: QGraphicsSimpleTextItem, box: QRectF, index: int,
                     lines: int, exempt: bool) -> None:
        """Put one text line where it belongs: inside its box, or above it as a callout.

        ``exempt`` is the constant-size mode ruling R9 uses for the nodes in play.  Their
        offsets are device pixels, so they are divided by the scene scale before being added to
        the box origin; the scaled lines are plain scene units and need no such conversion.
        """
        origin_x = float(box.x())
        origin_y = float(box.y())
        if exempt:
            scale = self._scene_scale()
            item.setPos(origin_x + LABEL_BOX_OFFSET[0] / scale,
                        origin_y - LABEL_CALL_PX * float(lines - index) / scale)
            return
        item.setPos(origin_x + LABEL_BOX_OFFSET[0],
                    origin_y + (LABEL_BOX_OFFSET[1] if index == 0
                                else LABEL_BOX_OFFSET[2]))

    def _add_edges(self, children: Dict[int, List[int]],
                   positions: Dict[int, Tuple[float, float, int, bool]]) -> None:
        for parent in sorted(children):
            if parent not in positions:
                continue
            px, py = positions[parent][0], positions[parent][1]
            start = (px + NODE_W, py + NODE_H * 0.5)
            for child in children[parent]:
                if child not in positions:
                    continue
                cx, cy = positions[child][0], positions[child][1]
                end = (cx, cy + NODE_H * 0.5)
                path = self._scene.addPath(_elbow(start, end), self._edge_pen)
                path.setData(ROLE_NODE, _EDGE_NODE)
                path.setZValue(0.0)
                self._edges.append((parent, child, path))

    def _derive_tree(self, infos: Dict[int, Dict[str, Any]]
                     ) -> Tuple[List[int], Dict[int, List[int]]]:
        """Combine the declared child lists with parent links, then find roots."""
        children: Dict[int, Set[int]] = {}
        referenced: Set[int] = set()
        for node, info in infos.items():
            kids = set(int(c) for c in (info.get("children") or []) if int(c) in infos)
            children.setdefault(node, set()).update(k for k in kids if k != node)
            parent = info.get("parent")
            if parent is not None and int(parent) in infos and int(parent) != node:
                children.setdefault(int(parent), set()).add(node)
        for node, kids in children.items():
            referenced.update(k for k in kids if k != node)
        roots = [n for n in sorted(infos) if n not in referenced]
        if not roots:
            roots = [min(infos)]
        clean = {n: sorted(k for k in kids if k != n)
                 for n, kids in children.items()}
        return roots, clean

    # ---------------------------------------------------------------- layout
    def _layout(self, infos: Dict[int, Dict[str, Any]], roots: List[int],
                children: Dict[int, List[int]]
                ) -> Dict[int, Tuple[float, float, int, bool]]:
        """Tidy layered layout: column = depth, leaves packed in rows, parents
        centered on their children.

        Leaves are assigned rows by a DFS from the roots so sibling subtrees stay
        contiguous; a second pass deepest-first gives every internal node the mean
        row of its children.  This is the cheap version of Sugiyama and is enough
        for a binary BVH.
        """
        depth: Dict[int, int] = {}
        order: List[int] = []
        stack: List[Tuple[int, int]] = [(int(r), 0) for r in sorted(roots)][::-1]
        while stack:
            node, level = stack.pop()
            if node in depth:
                continue
            depth[node] = level
            order.append(node)
            kids = [c for c in children.get(node, []) if c not in depth]
            for kid in sorted(kids, reverse=True):
                stack.append((kid, level + 1))
        for node in sorted(infos):
            # Anything unreachable from a root still needs a slot.
            depth.setdefault(node, 0)
            if node not in order:
                order.append(node)

        row = 0.0
        positions: Dict[int, Tuple[float, float, int, bool]] = {}
        for node in sorted(order, key=lambda n: (-depth.get(n, 0), n)):
            kids = [c for c in children.get(node, []) if c in infos]
            x = depth.get(node, 0) * (NODE_W + GAP_X)
            if not kids:
                y = row * (NODE_H + GAP_Y)
                row += 1.0
            else:
                ys = [positions[c][1] for c in kids if c in positions]
                y = sum(ys) / len(ys) if ys else row * (NODE_H + GAP_Y)
            leaf = bool(infos.get(node, {}).get("is_leaf", not kids))
            positions[node] = (x, y, depth.get(node, 0), leaf)
        for node in sorted(order, key=lambda n: depth.get(n, 0)):
            kids = [c for c in children.get(node, []) if c in positions]
            if kids:
                _, _, level, leaf = positions[node]
                ys = [positions[c][1] for c in kids]
                positions[node] = (positions[node][0], sum(ys) / len(ys), level, leaf)
        return positions

    # ------------------------------------------------------------- selection
    def selected_nodes(self) -> List[int]:
        return sorted(self._selected)

    def set_selected_nodes(self, nodes: Iterable[int], emit: bool = True,
                           notify_controller: bool = True) -> List[int]:
        previous = set(self._selected)
        self._selected = set(int(n) for n in nodes)
        if self._selected == previous:
            return self.selected_nodes()
        self._apply_selection_styles(previous)
        # The exemption list is part of the label decision now, so a selection change
        # repaints text even when the projected width did not change.
        self._refresh_labels()
        if emit:
            self.selection_changed.emit(self.selected_nodes())
        if notify_controller:
            setter = getattr(self._facade, "set_selection", None)
            if callable(setter):
                setter(self.selected_nodes())
        return self.selected_nodes()

    def toggle_node(self, node: int) -> None:
        nodes = set(self._selected)
        if node in nodes:
            nodes.discard(node)
        else:
            nodes.add(node)
        self.set_selected_nodes(nodes)

    def set_visible_nodes(self, nodes: Iterable[int], *, replace: bool = True,
                          center_on_first: bool = False,
                          emit: bool = False) -> List[int]:
        """Restore a checked-node set without the side effects of a click.

        Reload and layout changes need the selection put back the way the user had
        it, which is not the same thing as a click: a click is one node and then a
        framing pass, and doing that per node emits one ``selection_changed`` per
        node and yanks the view to the last one.  Here the whole set is applied at
        once, the signal is emitted at most once, and centre-on-first only happens
        when it is asked for.
        """
        clean = [int(n) for n in nodes]
        if replace:
            applied = self.set_selected_nodes(clean, emit=False,
                                              notify_controller=False)
        else:
            applied = self.add_nodes(clean) if clean else self.selected_nodes()
            self.set_selected_nodes(applied, emit=False, notify_controller=False)
        setter = getattr(self._facade, "set_selection", None)
        if callable(setter):
            try:
                setter(self.selected_nodes())
            except Exception:
                # A controller that rejects the restored set must not lose the
                # view its selection, so the rejection stays unraised here; the
                # status surface reports controller errors on its own path.
                pass
        if center_on_first and applied:
            self.center_on_node(applied[0])
        if emit:
            self.selection_changed.emit(self.selected_nodes())
        return self.selected_nodes()

    # -------------------------------------------------------------- view state
    def view_state(self) -> Dict[str, Any]:
        """Zoom, scroll and selection, as far as they are observable.

        The bars are hidden but still authoritative for panning (see
        :meth:`_pan_by`), so they are the values worth storing.
        """
        return {
            "selected": self.selected_nodes(),
            "zoom": float(self._zoom),
            "scroll": [int(self.horizontalScrollBar().value()),
                       int(self.verticalScrollBar().value())],
            "labels_visible": bool(self._labels_enabled),
            # The numbers the label criterion actually ran on, so a report says what was
            # measured rather than re-deriving it from a zoom constant.
            "label_box_px": self.label_box_width_px(),
            "labels_shown": bool(self._labels_shown),
            # Which nodes the exemptions currently cover, so a reader can tell "nothing is
            # wide enough" from "only the nodes in play are named" without guessing.
            "label_exempt": list(self._label_exemptions()),
            "hover_node": int(self._hover_node),
            "left_drag_mode": self._left_drag_mode,
        }

    def set_view_state(self, state: Any, *, emit: bool = False) -> List[int]:
        """Apply :meth:`view_state`; returns the selection that survived."""
        if not isinstance(state, dict):
            return self.selected_nodes()
        self.set_left_drag_mode(str(state.get("left_drag_mode")
                                    or self._left_drag_mode))
        if "labels_visible" in state:
            self.set_labels_visible(bool(state.get("labels_visible")))
        selection = _int_list(state.get("selected"))
        held = [node for node in selection if node in self._items]
        self.set_visible_nodes(held, replace=True, emit=False)
        target = _as_float(state.get("zoom"), self._zoom)
        if target > 0 and self._zoom > 0:
            self.zoom_by(target / self._zoom)
        scroll = _int_list(state.get("scroll"))
        if len(scroll) == 2:
            self.horizontalScrollBar().setValue(scroll[0])
            self.verticalScrollBar().setValue(scroll[1])
        if emit:
            self.selection_changed.emit(self.selected_nodes())
        return self.selected_nodes()

    def add_nodes(self, nodes: Iterable[int], replace: bool = False) -> List[int]:
        current: Set[int] = set() if replace else set(self._selected)
        current.update(int(n) for n in nodes)
        return self.set_selected_nodes(current)

    def clear_selection(self) -> None:
        self.set_selected_nodes([])

    def _apply_selection_styles(self, previous: Set[int]) -> None:
        for node in (previous | self._selected):
            rect = self._items.get(node)
            if rect is None:
                continue
            if node in self._selected:
                rect.setPen(self._pen_selected)
                rect.setBrush(self._brush_selected)
            else:
                rect.setPen(self._pen_normal)
                rect.setBrush(self._brush_normal)
        for parent, child, path in self._edges:
            touched = parent in self._selected or child in self._selected
            path.setPen(self._edge_pen_selected if touched else self._edge_pen)

    # ------------------------------------------------------------------ zoom
    def showEvent(self, event):  # noqa: N802 - Qt naming
        super().showEvent(event)
        self._maybe_fit()

    def resizeEvent(self, event):  # noqa: N802 - Qt naming
        super().resizeEvent(event)
        self._maybe_fit()

    def _maybe_fit(self) -> None:
        if self._pending_fit or not self._user_framed:
            if self.viewport().width() > 1 and self._items:
                self._pending_fit = False
                self.fit_to_scene()

    def fit_to_scene(self) -> float:
        """Zoom and centre so the whole tree is visible.

        Called after a rebuild: a 2300 node BVH is far wider than any dock, so
        without this the pane opens showing empty padding.
        """
        bounds = self._scene.itemsBoundingRect()
        viewport = self.viewport().size()
        if bounds.isEmpty() or viewport.width() <= 1 or viewport.height() <= 1:
            return self._zoom
        margin = 24.0
        usable_w = max(1.0, viewport.width() - margin)
        usable_h = max(1.0, viewport.height() - margin)
        target = min(usable_w / bounds.width(), usable_h / bounds.height())
        # Never magnify past 1:1.  A two node tree would otherwise fill the dock
        # at MAX_ZOOM and blow the label glyphs up with it.
        target = min(MAX_ZOOM, max(MIN_ZOOM, min(1.0, target)))
        self.resetTransform()
        self._zoom = target
        self.scale(target, target)
        self.centerOn(bounds.center())
        self._refresh_labels(force=True)
        return self._zoom

    def zoom_level(self) -> float:
        return self._zoom

    def zoom_by(self, factor: float) -> float:
        # Marked before the clamp returns early: hitting the zoom limit is still
        # the user navigating, and auto framing must not steal the view back.
        self._user_framed = True
        target = min(MAX_ZOOM, max(MIN_ZOOM, self._zoom * factor))
        applied = target / self._zoom
        if abs(applied - 1.0) > 1.0e-9:
            self.scale(applied, applied)
            self._zoom = target
            self._refresh_labels()
        return self._zoom

    def set_labels_visible(self, visible: bool) -> None:
        self._labels_enabled = bool(visible)
        self._refresh_labels(force=True)

    def labels_enabled(self) -> bool:
        return bool(self._labels_enabled)

    def label_box_width_px(self, node: Optional[int] = None) -> Optional[float]:
        """Projected width of a node box in device pixels, None when it cannot be measured.

        Every box is :data:`NODE_W` wide in scene units, so one mapped box says what all of
        them look like on this surface.  Mapping a real box is preferred over multiplying the
        transform because it is the number the painter actually used -- it survives a scene
        item that is scaled, hidden or not laid out yet -- and the transform is the fallback.
        The device pixel ratio is folded in so a dense screen gets its labels at the physical
        size the glyphs need instead of the logical one, which is what "auto-adapting to
        resolution" means for a dock that fits to the scene.
        """
        dpr = 1.0
        try:
            dpr = float(self.devicePixelRatioF())
        except Exception:
            dpr = 1.0
        if dpr <= 0.0:
            dpr = 1.0
        sample = node
        if sample is None or int(sample) not in self._items:
            sample = next(iter(self._items), None)
        if sample is not None:
            rect = self.node_view_rect(int(sample))
            if rect is not None and float(rect.width()) > 0.0:
                return float(rect.width()) * dpr
        try:
            matrix = self.transform()
            scale = max(abs(float(matrix.m11())), abs(float(matrix.m12())))
        except Exception:
            return None
        if scale <= 0.0:
            return None
        width = NODE_W * scale * dpr
        if not (width > 0.0):
            # Also rejects a NaN, which a broken transform can absolutely produce.
            return None
        return float(width)

    def label_allowed(self, node: Optional[int] = None) -> bool:
        """Whether one node's text is drawn right now, by the rule the view itself uses.

        The criterion is :data:`LABEL_MIN_BOX_PX` (ruling R9); :data:`LABEL_ZOOM` is only the
        fallback for a view with no measurable box.  ``node`` may be omitted to ask the
        general question ("would any label be drawn"), which excludes the exemptions.
        """
        if not self._labels_enabled:
            return False
        width = self.label_box_width_px(node)
        if width is None:
            allowed = float(self._zoom) >= LABEL_ZOOM
        else:
            allowed = width >= LABEL_MIN_BOX_PX
        if allowed:
            return True
        if node is None:
            return False
        if int(node) in self._selected:
            return True
        return self._hover_node >= 0 and int(node) == self._hover_node

    def _scene_scale(self) -> float:
        """Current scene-to-device scale of the view, always greater than zero.

        Used to turn a device-pixel callout offset into the scene units an item stores, so the
        label sits the same distance off its box whatever the zoom.
        """
        scale = 0.0
        try:
            matrix = self.transform()
            scale = max(abs(float(matrix.m11())), abs(float(matrix.m12())))
        except Exception:
            scale = 0.0
        if not (scale > 0.0):
            scale = float(self._zoom)
        if not (scale > 0.0):
            scale = 1.0
        return float(scale)

    def _set_node_labels_visible(self, node: int, visible: bool,
                                 follow_zoom: bool = True) -> None:
        """Drive one node's two text items.

        ``follow_zoom`` says whether the label is readable at the width the box is currently
        painted at.  When it is not -- which only ever happens to an exempt node -- the item
        keeps its own size instead of the scene's, because text scaled to five percent of its
        scene height is not a name, it is noise: the exemption would prove nothing on screen.
        A constant-size label also has to be placed in constant-size units, so the two lines
        are lifted clear of the box as a callout; left at their scene offsets they would
        collapse onto each other and paint one label over the other.
        """
        items = self._labels.get(int(node)) or ()
        if not items:
            return
        exempt = not follow_zoom
        box = self._items.get(int(node))
        geometry = box.rect() if box is not None else QRectF()
        for index, item in enumerate(items):
            if not visible:
                item.setVisible(False)
                continue
            item.setFlag(QGraphicsSimpleTextItem.ItemIgnoresTransformations, exempt)
            self._place_label(item, geometry, index, len(items), exempt)
            item.setVisible(True)

    def label_visible(self, node: int) -> bool:
        """Whether one node's text is really on screen -- the applied form of the rule.

        :meth:`label_allowed` is the decision; this reads the items it drove, so a test or a
        report can prove the decision reached the scene instead of trusting the wiring.
        """
        items = self._labels.get(int(node)) or ()
        return bool(items) and all(bool(item.isVisible()) for item in items)

    def set_hover_node(self, node: Optional[int]) -> None:
        """Track the node under the cursor so its name survives a zoomed-out view."""
        value = -1 if node is None else int(node)
        if value == self._hover_node:
            return
        previous = self._hover_node
        self._hover_node = value
        # A plain hover moved is not a zoom step: only the two nodes it touched can change,
        # and walking 2300 text items for a cursor crossing would show up as frame hitching.
        base, exempt = self._label_state
        if base:
            self._label_state = (base, self._label_exemptions())
            return
        for node_id in (previous, value):
            if node_id >= 0:
                self._set_node_labels_visible(node_id, self.label_allowed(node_id),
                                              follow_zoom=base)
        self._label_state = (base, self._label_exemptions())

    def hover_node(self) -> int:
        return int(self._hover_node)

    def _label_exemptions(self) -> Tuple[int, ...]:
        """Nodes whose text is drawn whatever the projected width says.

        Empty when the user turned labels off: the switch outranks the exemptions, or
        "hide the names" would keep painting the selected and hovered nodes.
        """
        if not self._labels_enabled:
            return ()
        exempt = set(self._selected)
        if self._hover_node >= 0:
            exempt.add(int(self._hover_node))
        return tuple(sorted(exempt))

    def _refresh_labels(self, force: bool = False) -> None:
        """Apply the projected-width criterion, with the selected and hover nodes exempt.

        The old body compared ``self._zoom`` against :data:`LABEL_ZOOM` and gave every node
        the same answer, so a zoomed-out graph named nothing at all -- not even the node that
        was selected.  The decision is per node now, so the cheap gate has to be the whole
        (criterion, exemptions) pair, and a change that only moves the exemptions updates
        those nodes instead of every text item in the scene.
        """
        base = self.label_allowed(None)
        exempt = self._label_exemptions()
        state = (base, exempt)
        if not force and state == self._label_state:
            return
        previous = self._label_state
        self._label_state = state
        self._labels_shown = base
        if not force and previous[0] == base:
            if base:
                # Every label is drawn whichever way the exemptions moved.
                return
            for node in set(previous[1]) ^ set(exempt):
                self._set_node_labels_visible(node, node in exempt,
                                              follow_zoom=False)
            return
        for node in self._labels:
            self._set_node_labels_visible(node, base or node in exempt,
                                          follow_zoom=base)

    def center_on_node(self, node: int) -> bool:
        self._user_framed = True
        rect = self._items.get(node)
        if rect is None:
            return False
        self.centerOn(rect)
        return True

    def built_nodes(self) -> List[int]:
        """Node ids the view currently has a box for, in id order.

        Ids come from the controller and are not guaranteed to be a contiguous range, so a
        caller that wants "a node" and "another node" has to ask the view instead of counting.
        """
        return sorted(int(node) for node in self._items)

    def node_rect(self, node: int) -> Optional[QRectF]:
        rect = self._items.get(node)
        return QRectF(rect.rect()) if rect is not None else None

    def node_view_rect(self, node: int) -> Optional[QRect]:
        """Node box in viewport coordinates, for anchoring the picker popup."""
        rect = self.node_rect(node)
        if rect is None:
            return None
        return self.mapFromScene(rect).boundingRect()

    # ----------------------------------------------------------------- events
    def wheelEvent(self, event):  # noqa: N802 - Qt naming
        steps = event.angleDelta().y() / 120.0
        if steps == 0:
            super().wheelEvent(event)
            return
        self.zoom_by(ZOOM_STEP ** steps)
        event.accept()

    def mousePressEvent(self, event):  # noqa: N802 - Qt naming
        if event.button() == Qt.MiddleButton:
            self._pan_origin = event.pos()
            self.setCursor(Qt.ClosedHandCursor)
            event.accept()
            return
        if event.button() == Qt.LeftButton:
            node = self._node_at(event.pos())
            modifiers = event.modifiers()
            # _node_at reports -1 for empty background; that must fall through to
            # the pan / rubber band paths rather than selecting a phantom node.
            if node >= 0:
                if modifiers & Qt.ControlModifier:
                    self.toggle_node(node)
                elif modifiers & Qt.ShiftModifier:
                    self.add_nodes([node])
                else:
                    self.set_selected_nodes([node])
                event.accept()
                return
            if self._left_drag_mode == "pan" and not (
                    modifiers & (Qt.ControlModifier | Qt.ShiftModifier)):
                self._pan_origin = event.pos()
                self.setCursor(Qt.ClosedHandCursor)
                event.accept()
                return
            self._band_origin = event.pos()
            if self._band is None:
                self._band = QRubberBand(QRubberBand.Rectangle, self.viewport())
            self._band.setGeometry(QRect(self._band_origin, QSize()))
            self._band.show()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):  # noqa: N802 - Qt naming
        if self._band_origin is not None and self._band is not None:
            self._band.setGeometry(
                QRect(self._band_origin, event.pos()).normalized())
            event.accept()
            return
        if self._pan_origin is not None:
            delta = event.pos() - self._pan_origin
            self._pan_by(-delta.x(), -delta.y())
            self._pan_origin = event.pos()
            event.accept()
            return
        # Not a drag, so this is the cursor crossing the graph: one itemAt hit test, which is
        # the same call a click already makes, and the node it names keeps its label.
        self.set_hover_node(self._node_at(event.pos()))
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):  # noqa: N802 - Qt naming
        # The cursor left the dock, so nothing is hovered any more: an exemption for a node
        # nobody is pointing at would be a label nobody asked for.
        self.set_hover_node(-1)
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802 - Qt naming
        if event.button() == Qt.MiddleButton and self._pan_origin is not None:
            self._pan_origin = None
            self.unsetCursor()
            event.accept()
            return
        if event.button() == Qt.LeftButton:
            if self._band_origin is not None and self._band is not None:
                area = QRect(self._band_origin, event.pos()).normalized()
                self._band.hide()
                self._band_origin = None
                additive = bool(event.modifiers()
                                & (Qt.ControlModifier | Qt.ShiftModifier))
                if area.width() > 3 or area.height() > 3:
                    self.add_nodes(self._nodes_in_view_rect(area),
                                   replace=not additive)
                elif not additive:
                    # A plain click on empty space collapses the selection.
                    self.set_selected_nodes([])
                event.accept()
                return
            if self._pan_origin is not None:
                self._pan_origin = None
                self.unsetCursor()
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):  # noqa: N802 - Qt naming
        node = self._node_at(event.pos())
        if node >= 0:
            self.node_activated.emit(node)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    # --------------------------------------------------------------- helpers
    def _pan_by(self, dx: int, dy: int) -> None:
        """Scroll the view by a pixel delta.

        This deliberately drives the scroll bars instead of ``translate()``:
        QGraphicsView folds any matrix translation back into the bar values, so
        translating only appears to work when a range happens to exist.  The bars
        are the authoritative state, and :meth:`rebuild` pads the scene rect so
        they always have room to move, even when the tree fits the viewport.
        """
        self._user_framed = True
        hbar = self.horizontalScrollBar()
        vbar = self.verticalScrollBar()
        hbar.setValue(hbar.value() + int(dx))
        vbar.setValue(vbar.value() + int(dy))

    def _node_at(self, view_pos: QPoint) -> int:
        item = self.itemAt(view_pos)
        while item is not None:
            data = item.data(ROLE_NODE)
            if data is not None:
                value = _as_int(data, _EDGE_NODE)
                if value >= 0:
                    return value
            item = item.parentItem()
        return -1

    def _nodes_in_view_rect(self, view_rect: QRect) -> List[int]:
        if view_rect.width() <= 3 and view_rect.height() <= 3:
            node = self._node_at(view_rect.topLeft())
            return [node] if node >= 0 else []
        scene_rect = self.mapToScene(view_rect).boundingRect()
        return [node for node, rect in self._items.items()
                if scene_rect.intersects(rect.sceneBoundingRect())]

    # --------------------------------------------------------------- reports
    def scene_stats(self) -> Dict[str, Any]:
        rect = self._scene.sceneRect()
        origin = self.mapToScene(QPoint(0, 0))
        return {
            "nodes": len(self._items),
            "edges": len(self._edges),
            "labels": sum(len(v) for v in self._labels.values()),
            "selected": len(self._selected),
            "selected_nodes": self.selected_nodes(),
            "zoom": round(self._zoom, 6),
            "builds": self._build_count,
            "depth": max((g[2] for g in self._geometry.values()), default=-1),
            "scene_rect": [rect.x(), rect.y(), rect.width(), rect.height()],
            "offset": [origin.x(), origin.y()],
            "labels_visible": self._labels_shown,
            # ``labels_visible`` is the width criterion's own answer; ``labels_drawn`` is what
            # is actually on screen once the selected and hover exemptions are applied, so a
            # report can tell "nothing is wide enough" from "only the nodes in play are".
            "label_box_px": self.label_box_width_px(),
            "labels_drawn": sum(1 for items in self._labels.values()
                                for item in items if item.isVisible()),
            "label_exempt": list(self._label_exemptions()),
            "hover_node": int(self._hover_node),
            "left_drag_mode": self._left_drag_mode,
        }

    def node_count(self) -> int:
        return len(self._items)

    def edge_count(self) -> int:
        return len(self._edges)

    def has_node(self, node: int) -> bool:
        return node in self._items


class HierarchyGraphTab(QWidget):
    """Graph plus the representation side panel in one dockable tab.

    CONTRACT.md section 5 restricts ``add_tab`` kinds to hierarchy, viewport and
    material, so the representation picker is hosted here rather than as a fourth
    tab kind.  It sits to the right of the graph in a splitter: the graph is where
    nodes get selected, so the dropdown that resolves "which representation of
    this node" belongs next to it.
    """

    selection_changed = Signal(list)
    node_activated = Signal(int)

    def __init__(self, controller: Any = None,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.splitter = QSplitter(Qt.Horizontal, self)
        self.graph = HierarchyGraph(self.splitter, controller=controller)
        # Keep the tree usable even when the picker and three docks share a row.
        self.graph.setMinimumWidth(200)
        self.graph.selection_changed.connect(self._on_selection)
        self.graph.node_activated.connect(self.node_activated.emit)
        self.splitter.addWidget(self.graph)
        self._picker_widget: Optional[QWidget] = None
        self._splitter_tuned = False
        layout.addWidget(self.splitter)

    def _on_selection(self, nodes: List[int]) -> None:
        self.selection_changed.emit(nodes)

    def set_picker(self, widget: QWidget) -> None:
        """Dock the representation picker next to the graph."""
        if widget is self._picker_widget:
            return
        if self._picker_widget is not None:
            self.splitter.removeWidget(self._picker_widget)
        self._picker_widget = widget
        widget.setParent(self.splitter)
        self.splitter.addWidget(widget)
        # A widget built without a parent is a top-level window: reparenting it
        # does not make it visible, and QSplitter hands zero width to a hidden
        # pane, which silently collapses the panel.
        widget.setVisible(True)
        widget.show()
        # The graph is the primary surface, but the picker needs its own column
        # or the dropdown and checklist become unusable.
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setCollapsible(1, False)
        self.splitter.setSizes([900, 360])
        self._apply_splitter_sizes()

    def _apply_splitter_sizes(self) -> None:
        """Give the picker its column once the tab has a real width.

        ``setSizes`` before the widget is laid out is scaled against a zero width
        and collapses, so the proportions are re-applied on the first resize.
        """
        if self._picker_widget is None or self._splitter_tuned:
            return
        width = self.splitter.width()
        if width <= 0:
            return
        self._splitter_tuned = True
        picker = min(max(240, width // 4), max(240, width - 200))
        self.splitter.setSizes([max(120, width - picker), picker])

    def resizeEvent(self, event):  # noqa: N802 - Qt naming
        super().resizeEvent(event)
        self._apply_splitter_sizes()

    def picker_widget(self) -> Optional[QWidget]:
        return self._picker_widget

    def set_controller(self, controller: Any) -> None:
        self.graph.set_controller(controller)

    def rebuild(self) -> None:
        self.graph.rebuild()

    def selected_nodes(self) -> List[int]:
        return self.graph.selected_nodes()

    def set_selected_nodes(self, nodes: Iterable[int]) -> List[int]:
        return self.graph.set_selected_nodes(nodes)

    def scene_stats(self) -> Dict[str, Any]:
        return self.graph.scene_stats()

    # ------------------------------------------------------------- state bridge
    def selection_state(self) -> Dict[str, Any]:
        """Graph view state plus the representation panel, as one structure.

        The two halves are owned by different widgets and both are lost on a
        reload, so they are captured together.  Nothing here invents a rule: the
        graph reports its own zoom, scroll and checked nodes, the picker reports
        the per node representation and pair visibility.
        """
        picker = self._picker_widget
        reader = getattr(picker, "selector_state", None)
        return {
            "graph": self.graph.view_state(),
            "picker": reader() if callable(reader) else {},
        }

    def set_selection_state(self, state: Any, *, emit: bool = True) -> List[int]:
        """Restore :meth:`selection_state` and announce it once.

        The checked set is applied to the graph first because the panel follows the
        graph, then the panel choices are restored, and only then does a single
        ``selection_changed`` go out.  Restoring node by node would emit once per
        node and re-frame the view each time, which is the behaviour the reload
        path must not have.
        """
        if not isinstance(state, dict):
            return self.selected_nodes()
        picker = self._picker_widget
        restore = getattr(picker, "set_selector_state", None)
        self.graph.set_view_state(state.get("graph"), emit=False)
        if callable(restore):
            restore(state.get("picker"))
        if emit:
            self.selection_changed.emit(self.selected_nodes())
        return self.selected_nodes()


def _elbow(start: Tuple[float, float], end: Tuple[float, float]) -> QPainterPath:
    """Orthogonal connector: out of the parent, across, down, into the child."""
    mid = start[0] + (end[0] - start[0]) * 0.5
    path = QPainterPath()
    path.moveTo(start[0], start[1])
    path.lineTo(mid, start[1])
    path.lineTo(mid, end[1])
    path.lineTo(end[0], end[1])
    return path


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _int_list(value: Any) -> List[int]:
    """Decoded node list: bad entries are dropped, never raised.

    A restored view state comes back from JSON and may have been written by an
    older build, so anything that is not an int is simply ignored.
    """
    out: List[int] = []
    for item in (value or []):
        try:
            out.append(int(item))
        except (TypeError, ValueError):
            continue
    return out
