"""Hierarchy outliner: the replacement for the node graph tab (CONTRACT.md 10.32, 10.35).

Ruling 4 of 10.32 removes the graph view outright rather than hiding it behind a switch:
the tab is an outliner now, a ``QTreeView`` whose rows Qt virtualizes for us.  Everything
in this file exists to satisfy that ruling with numbers instead of intentions, so the
constants are documented with the measurement they came from and the degraded paths
report themselves instead of quietly getting slower.

Why the graph lost (phase 15, ``cache/phase15_merged_selftest.json``)
    One ``QGraphicsRectItem`` plus two ``QGraphicsSimpleTextItem`` per node, i.e. 2361
    nodes became 7083 scene items and 95 ``node_info`` round trips, and the layout pass
    that placed them was the expensive part of every rebuild.  A tree view asks the model
    for the ~35 rows it can actually see and nothing else, so the same tree costs one
    ``HierarchyProjection`` read (0.8 ms measured, ``cache/p11_bundle.log``) plus a paint
    of the visible slice.

The data path, in one paragraph
    :func:`atreeviewer.ui.facade.hierarchy_bundle` returns the whole tree as row indexed
    plain lists (:data:`~atreeviewer.ui.facade.HIERARCHY_BUNDLE_KEYS`), taken from dev1's
    ``HierarchyProjection`` when the session exposes it and from a per node sweep when it
    does not.  Row order is pre-order, so a parent always precedes its children, which is
    what makes the subtree walks below single pass loops.  Nothing in this module imports
    numpy (section 7 forbids it in ``atreeviewer/ui`` and the bundle is converted at the
    boundary instead), and nothing here owns visibility: the controller does, through the
    doors in :mod:`atreeviewer.ui.facade`, because a hidden node has to be missing from the
    draw list *and* unpickable *and* grey in the outline from one answer.

What the rows carry (ruling 4, and why the swatch is a tag)
    Fold triangle, visibility toggle, name, representation badge and detail counts, with
    the material on the same line.  The ruling calls the material slot a "swatch"; 10.32
    allows three colors -- black, white and ``#00E5A0`` -- so a per material hue cannot
    exist anywhere in this app.  The slot therefore names the material instead of tinting
    for it: ``M2 Bark_C`` reads the same information without inventing a fourth color.

Interaction, as the user answered it in 10.35
    Click / Ctrl / Shift select rows the way every Qt view does.  Alt+click and double click
    select a *subtree at one level*, because "select this tree" over a 2361 node asset must
    not put 2361 nodes in the draw list; the default level is the deepest one that still
    fits under :data:`MAX_SELECT_DEFAULT`, and the context menu lists every level with its
    count.  The camera flies to the selection only when the user asks for it (Enter, the
    Locate button, or the context menu), which is a deliberate narrowing of ruling 4's
    "selecting flies the camera" -- see 10.35 -- because a click on a row that also moves
    the viewport makes the row you are looking for harder to find.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

from PySide6.QtCore import (
    QModelIndex, QAbstractItemModel, QItemSelectionModel, QRect, QSize, Qt, Signal,
)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QHBoxLayout, QLabel, QLineEdit, QMenu,
    QPushButton, QSizePolicy, QSpinBox, QStyle, QStyledItemDelegate, QTreeView,
    QVBoxLayout, QWidget,
)

from . import icons, theme
from .facade import (
    can_control_visibility, choose_representation, controller_target,
    effective_hidden_ids, hierarchy_bundle, hide_nodes,
    release_hidden_nodes, render_triples, show_nodes, visibility_report,
    representation_items,
)

# ---------------------------------------------------------------------------
# layout constants
# ---------------------------------------------------------------------------

#: Pixels one depth level costs.  Twelve is the narrowest indent that still leaves the
#: fold triangle its own :data:`BRANCH_W` wide box without colliding with the level above.
INDENT_W = 12
#: Width of the fold triangle box (and of its hit area).
BRANCH_W = 16
#: Width of the visibility toggle box.
EYE_W = 18
#: Smallest room the name column may be squeezed to before a right hand zone is dropped.
NAME_MIN_W = 72
#: Nominal widths of the three right aligned zones.  They are fixed, not content sized, so
#: the badges of a column of rows line up: a ragged right edge is most of what made the
#: graph read as "messy".
MATERIAL_W = 86
BADGE_W = 62
DETAIL_W = 96
#: Characters kept of a material slot name by :func:`_material_tail`.  Sized to the longest
#: discriminator in the shipped asset (``Foliage_CA``, ``Bark_C``) rather than to the zone,
#: because the delegate elides for width anyway and a name cut short here loses meaning.
MATERIAL_LABEL_W = 18
#: Gap between two adjacent zones, and between a zone and the row edge.
ZONE_GAP = 6
EDGE_PAD = 4
#: Vertical padding inside a row, on top of the font height.
ROW_PAD = 3
#: Deepest level :meth:`HierarchyOutlineModel.subtree_levels` will walk.  A BVH of the
#: shipped assets is 12 levels deep; the cap only exists to bound a malformed tree.
MAX_LEVELS = 32

# ---------------------------------------------------------------------------
# behaviour constants
# ---------------------------------------------------------------------------

#: How many rows a subtree selection may hold by default (ruling 10.35).  The user asked
#: for an explicit ceiling with a default of 256 rather than an invisible one.
MAX_SELECT_DEFAULT = 256
#: Levels the tree is opened to on a fresh asset: the ruling's "default expansion two
#: levels deep", i.e. rows at depth 0 and 1 are expanded so depth 2 is visible.
EXPAND_DEPTH = 2
#: Font size bounds for Ctrl+wheel.  The theme's size is the middle of the range, and the
#: bounds keep a scrolled-off value from making :data:`DETAIL_W` too narrow for its text.
FONT_MIN_PX = 9
FONT_MAX_PX = 22
#: The two search modes.  ``FILTER`` hides what does not match; ``LOCATE`` keeps the tree
#: and walks the matches, which is what a user wants while still orienting themselves.
MODE_FILTER = "filter"
MODE_LOCATE = "locate"

#: Roles the delegate reads.  DisplayRole and ToolTipRole stay real so a test, an
#: accessibility client and a screen reader all get the row's text without painting.
NODE_ROLE = Qt.UserRole + 1
ROW_ROLE = Qt.UserRole + 2
DEPTH_ROLE = Qt.UserRole + 3
HIDDEN_ROLE = Qt.UserRole + 4
BADGE_ROLE = Qt.UserRole + 5
DETAIL_ROLE = Qt.UserRole + 6
MATERIAL_ROLE = Qt.UserRole + 7

_EMPTY_INDEX = QModelIndex()


def row_zones(rect, depth: int) -> Dict[str, Any]:
    """The named rectangles of one row, as painted and as hit tested (one source).

    Returns ``{"branch", "eye", "name", "badge", "material", "details"}`` of
    :class:`QRect`.  The delegate paints from this and the view hit tests against it, so
    the triangle cannot move away from where its click lands.  The three right hand zones
    are anchored to the right edge and given up when the row gets too narrow for the name to
    keep :data:`NAME_MIN_W` pixels, in the order that costs least: the material tag first (it
    is the widest of the three labels and the tooltip carries its full name), then the detail
    counts, never the badge, because the badge is the representation control.
    """
    top = rect.top()
    height = rect.height()
    left = rect.left() + EDGE_PAD + max(0, int(depth)) * INDENT_W
    right = rect.right() - EDGE_PAD
    branch = _zone(left, top, BRANCH_W, height)
    eye = _zone(left + BRANCH_W, top, EYE_W, height)
    name_left = left + BRANCH_W + EYE_W + 2
    details = _zone(right - DETAIL_W + 1, top, DETAIL_W, height)
    badge = _zone(details.left() - ZONE_GAP - BADGE_W, top, BADGE_W, height)
    material = _zone(badge.left() - ZONE_GAP - MATERIAL_W, top, MATERIAL_W, height)
    if name_left + NAME_MIN_W > material.left():
        material = _zone(0, 0, 0, 0)
        if name_left + NAME_MIN_W > badge.left():
            details = _zone(0, 0, 0, 0)
            badge = _zone(right - BADGE_W + 1, top, BADGE_W, height)
            material = _zone(0, 0, 0, 0)
    # The name stops at the first right hand zone that survived, not at the badge.  Sizing it
    # to the badge let it run 86 px through the material tag (measured on a 696 px row: name
    # 64..521 against material 436..521, cache/p17_outline_width.log), which is precisely the
    # overlapping, "messy" row this ruling exists to remove.
    limit = material.left() if material.width() else badge.left()
    name = _zone(name_left, top, max(0, limit - ZONE_GAP - name_left), height)
    return {"branch": branch, "eye": eye, "name": name, "material": material,
            "badge": badge, "details": details}


def _zone(x: int, y: int, width: int, height: int) -> QRect:
    """A rectangle that never reports a negative width (Qt would draw it inside out)."""
    return QRect(int(x), int(y), max(0, int(width)), max(0, int(height)))


def row_height(font_px: int) -> int:
    """One row's height for a given font size, in device independent pixels."""
    return int(font_px) + 2 * ROW_PAD + 2


# ---------------------------------------------------------------------------
# model
# ---------------------------------------------------------------------------

class HierarchyOutlineModel(QAbstractItemModel):
    """The tree as row indexed lists, exposed to Qt one visible row at a time.

    Every structure is a plain ``list`` the length of the tree, indexed by row: the bundle
    arrives that way, pre-order means a parent's row is smaller than its children's, and a
    flat list is what keeps a 2361 node tree out of per node Python objects.  Index
    identity is the row number, carried in ``internalId``; :meth:`row_of_index` reads it
    back in one step, so a paint costs one decode and not a walk to the root.

    ``createIndex(row, column, None)`` must not be used with this scheme: PySide6 hands
    ``internalId`` back as whatever pointer value the slot held, so an index built without
    an id decodes to garbage rather than to zero.  Every index this model creates carries
    its row.
    """

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._bundle: Dict[str, Any] = {}
        self.rows = 0
        self._node: List[int] = []
        self._row_of: List[int] = []
        self._parent: List[int] = []
        self._depth: List[int] = []
        self._leaf: List[bool] = []
        self._size: List[int] = []
        self._name: List[str] = []
        self._badge: List[str] = []
        self._material: List[str] = []
        self._detail: List[str] = []
        self._tooltip: List[str] = []
        self._hay: List[str] = []
        self._all_children: List[List[int]] = []
        self._children: List[List[int]] = []
        self._root_rows: List[int] = []
        self._roots: List[int] = []
        self._pos: List[int] = []
        self._hidden: set = set()
        self._dim: set = set()
        self._filter = ""
        self._mode = MODE_FILTER
        self._matches: List[int] = []

    # ------------------------------------------------------------------ bundle
    def set_bundle(self, bundle: Optional[Dict[str, Any]],
                   hidden: Optional[Sequence[int]] = None,
                   effective: Optional[Sequence[int]] = None) -> int:
        """Adopt a bundle and its visibility answer.  Returns the row count.

        A full reset is correct here and not laziness: a new asset is a different set of
        rows, so Qt has to forget its indexes, and the caller has just reloaded the tree
        from the controller anyway.
        """
        bundle = bundle or {}
        self.beginResetModel()
        self._bundle = dict(bundle)
        rows = int(bundle.get("rows") or 0)
        self.rows = max(0, rows)
        self._node = [int(v) for v in (bundle.get("node") or [])][:self.rows]
        self._node += [0] * (self.rows - len(self._node))
        self._row_of = [int(v) for v in (bundle.get("row_of") or [])]
        self._parent = [int(v) for v in (bundle.get("parent") or [])][:self.rows]
        self._parent += [-1] * (self.rows - len(self._parent))
        self._depth = [int(v) for v in (bundle.get("depth") or [])][:self.rows]
        self._depth += [0] * (self.rows - len(self._depth))
        self._leaf = [bool(v) for v in (bundle.get("leaf") or [])][:self.rows]
        self._leaf += [True] * (self.rows - len(self._leaf))
        self._size = [int(v) for v in (bundle.get("subtree_size") or [])][:self.rows]
        self._size += [1] * (self.rows - len(self._size))
        children = list(bundle.get("children") or [])
        self._all_children = [
            [int(c) for c in (children[r] if r < len(children) else ())
             if 0 <= int(c) < self.rows]
            for r in range(self.rows)
        ]
        self._root_rows = [r for r in range(self.rows)
                           if self._parent[r] < 0 or self._parent[r] >= self.rows]
        self._pos = [0] * self.rows
        self._compose_text(bundle)
        self.set_visibility(hidden, effective, rescan=False)
        self._apply_filter()
        self.endResetModel()
        return self.rows

    def _compose_text(self, bundle: Dict[str, Any]) -> None:
        """Name, badge, material tag, detail column, tooltip and haystack per row.

        ``PackedNode`` carries no name column (docs/FORMAT.md section 2), so a row's name
        is its identity -- ``#<node>`` plus what it is -- and the only real names in the
        asset are the material names, which is why they land in the material slot instead
        of pretending to be node names.

        The ``t`` figure is the subtree rollup, not the row's own mesh: a branch node carries
        its geometry in its children, so its own count is 0 and a column of roots reading
        ``n3 v4.2k`` hides the 12.8k triangles the branch actually costs.  The tooltip gives
        both halves, since the point of a column this narrow is comparison, not accounting.
        """
        rows = self.rows
        kinds = list(bundle.get("rep_kind") or [])
        clusters = [int(v) for v in (bundle.get("rep_cluster") or [])]
        counts = [int(v) for v in (bundle.get("clusters_own") or [])]
        tris = [int(v) for v in (bundle.get("triangles_own") or [])]
        deep_tris = [int(v) for v in (bundle.get("triangles_subtree") or [])]
        vox = [int(v) for v in (bundle.get("voxels_own") or [])]
        mats = [int(v) for v in (bundle.get("material") or [])]
        mat_counts = [int(v) for v in (bundle.get("material_count") or [])]
        names = [str(v) for v in (bundle.get("material_names") or [])]
        lows = list(bundle.get("bounds_min") or [])
        highs = list(bundle.get("bounds_max") or [])
        self._name = []
        self._badge = []
        self._material = []
        self._detail = []
        self._tooltip = []
        self._hay = []
        for row in range(rows):
            node = self._node[row]
            kind = kinds[row] if row < len(kinds) and kinds[row] else None
            cluster = clusters[row] if row < len(clusters) else -1
            own = counts[row] if row < len(counts) else 0
            parent = self._parent[row]
            if parent < 0 or parent >= rows:
                role = "root"
            elif self._leaf[row]:
                role = "leaf"
            else:
                role = "branch"
            name = "#{0} {1}".format(node, role)
            if kind == "voxel":
                badge = "vox {0}".format(cluster)
            elif kind == "mesh":
                badge = "mesh {0}".format(cluster)
            elif own:
                badge = "{0} rep".format(own)
            else:
                badge = "none"
            material = -1 if row >= len(mats) else int(mats[row])
            if material < 0:
                tag = "-" if not own else "no mat"
            else:
                label = _material_tail(names[material]) if material < len(names) else ""
                extra = ""
                if row < len(mat_counts) and int(mat_counts[row]) > 1:
                    extra = "+{0}".format(int(mat_counts[row]) - 1)
                tag = "M{0}{1} {2}".format(material, extra, label).strip()
            tri = tris[row] if row < len(tris) else 0
            deep = deep_tris[row] if row < len(deep_tris) else 0
            brick = vox[row] if row < len(vox) else 0
            detail = "n{0}".format(self._size[row])
            if deep or tri:
                detail += " t{0}".format(_compact(deep or tri))
            if brick:
                detail += " v{0}".format(_compact(brick))
            lo = lows[row] if row < len(lows) else []
            hi = highs[row] if row < len(highs) else []
            tip = [
                "node {0}  {1}  depth {2}".format(node, role, self._depth[row]),
                "parent {0}  children {1}  subtree {2} nodes".format(
                    self._node[self._parent[row]] if 0 <= self._parent[row] < rows else "-",
                    len(self._all_children[row]), self._size[row]),
                "representation {0}  cluster {1}  {2} owned".format(
                    kind or "unknown", cluster, own),
                "material {0}{1}".format(
                    names[material] if 0 <= material < len(names) else str(material),
                    "  ({0} ranges)".format(mat_counts[row])
                    if row < len(mat_counts) and mat_counts[row] > 1 else ""),
                "triangles {0} own, {1} in subtree  voxels {2} own".format(
                    tri, deep or tri, brick),
                "bounds {0} .. {1}".format(_vector(lo), _vector(hi)),
            ]
            self._name.append(name)
            self._badge.append(badge)
            self._material.append(tag)
            self._detail.append(detail)
            self._tooltip.append("\n".join(tip))
            self._hay.append("{0} {1} {2} {3} {4}".format(
                name, badge, tag, node, kind or "").lower())

    def bundle(self) -> Dict[str, Any]:
        return self._bundle

    def bundle_source(self) -> str:
        return str(self._bundle.get("source") or "none")

    def bundle_note(self) -> str:
        return str(self._bundle.get("note") or "")

    # ------------------------------------------------------------- visibility
    def set_visibility(self, hidden: Optional[Sequence[int]],
                       effective: Optional[Sequence[int]] = None,
                       rescan: bool = True) -> int:
        """Store the explicit and the cascaded hidden sets.  Returns rows repainted.

        The cascaded set is what the delegate greys.  When the session cannot give a
        derived answer, the explicit one is used and the cascade is computed here from
        parent links, which is the same rule the controller applies -- stated in the view
        only as a paint fallback, never as a second owner of the state.
        """
        self._hidden = set(int(v) for v in (hidden or ()))
        given = None if effective is None else set(int(v) for v in effective)
        previous = set(self._dim)
        if given is None:
            given = set(self._hidden)
            for row in range(self.rows):
                walk = self._parent[row]
                guard = 0
                while walk >= 0 and guard <= self.rows:
                    if self._node[walk] in self._hidden:
                        given.add(row)
                        break
                    walk = self._parent[walk]
                    guard += 1
        self._dim = set(r for r in range(self.rows) if self._node[r] in given)
        if not rescan:
            return 0
        return self._notify_visibility(previous)

    def _notify_visibility(self, previous: set) -> int:
        """Tell the view which rows changed flags, so it drops stale paints.

        Only rows whose answer actually moved are emitted: after a single toggle that is
        the affected subtree, not the tree, and a full reset here would throw the user's
        selection and scroll position away on every click.
        """
        touched = 0
        for row in sorted(self._dim ^ previous):
            if not 0 <= row < self.rows:
                continue
            index = self.index_for_row(row)
            if not index.isValid():
                continue
            self.dataChanged.emit(index, index)
            touched += 1
        return touched

    def is_dim(self, row: int) -> bool:
        """Whether the row is effectively hidden (by its own choice or by an ancestor's)."""
        return 0 <= row < self.rows and row in self._dim

    def is_hidden_here(self, row: int) -> bool:
        """Whether the *user* hid this exact row, which is what the toggle undoes."""
        return 0 <= row < self.rows and self._node[row] in self._hidden

    def hidden_rows(self) -> List[int]:
        return sorted(self._dim)

    def selectable_rows(self, rows: Sequence[int]) -> List[int]:
        """The rows a pick may land on, i.e. the visible ones (ruling 10.32)."""
        return [int(r) for r in rows if 0 <= int(r) < self.rows and r not in self._dim]

    def subtree_size_of(self, row: int) -> int:
        """How many nodes hang under ``row``, from the bundle's own rollup."""
        if not 0 <= row < self.rows:
            return 0
        return int(self._size[row])

    def set_row_representation(self, row: int, kind: Any, cluster: Any) -> bool:
        """Re-badge one row after the controller accepted a representation.

        The bundle is a snapshot, so the chosen cluster has to be written back into it or
        the row keeps claiming the old answer until the next full reload.  Rewriting the
        two list entries and emitting :attr:`dataChanged` is the whole update: no reset,
        because a reset would drop the user's expansion and scroll position for one badge.
        """
        if not 0 <= row < self.rows:
            return False
        kinds = self._bundle.get("rep_kind")
        clusters = self._bundle.get("rep_cluster")
        if isinstance(kinds, list) and row < len(kinds):
            kinds[row] = str(kind) if kind else kinds[row]
        if isinstance(clusters, list) and row < len(clusters):
            try:
                clusters[row] = int(cluster)
            except (TypeError, ValueError):
                return False
            self._compose_text(self._bundle)
            index = self.index_for_row(row)
            if index.isValid():
                self.dataChanged.emit(index, index)
            return True
        return False

    # ------------------------------------------------------------------ filter
    def set_filter(self, text: str, mode: Optional[str] = None) -> List[int]:
        """Apply the search text.  Returns the matched rows (also the locate order)."""
        self._filter = str(text or "")
        if mode:
            self._mode = MODE_LOCATE if str(mode) == MODE_LOCATE else MODE_FILTER
        self.beginResetModel()
        self._apply_filter()
        self.endResetModel()
        return list(self._matches)

    def filter_text(self) -> str:
        return self._filter

    def filter_mode(self) -> str:
        return self._mode

    def matches(self) -> List[int]:
        return list(self._matches)

    def _apply_filter(self) -> None:
        text = self._filter.strip().lower()
        self._matches = [r for r in range(self.rows) if text and text in self._hay[r]] \
            if text else []
        if not text or self._mode == MODE_LOCATE:
            keep = [True] * self.rows
        else:
            # A row stays when it matches or when anything under it does: an outliner that
            # hid the branch you did not type is an outliner you cannot read.
            keep = [self._hay[r].find(text) >= 0 for r in range(self.rows)]
            for row in range(self.rows - 1, -1, -1):
                if keep[row]:
                    continue
                for child in self._all_children[row]:
                    if keep[child]:
                        keep[row] = True
                        break
        self._children = []
        self._pos = [0] * self.rows
        for row in range(self.rows):
            kids = [c for c in self._all_children[row] if keep[c]] if keep[row] else []
            self._children.append(kids)
            for position, child in enumerate(kids):
                self._pos[child] = position
        self._roots = [r for r in self._root_rows if keep[r]]
        # Roots need a position too: Qt asks for a child index by its position among its
        # siblings, and a second root of a forest sits at bundle row 7, not at position 1.
        for position, root in enumerate(self._roots):
            self._pos[root] = position

    # ------------------------------------------------------------- navigation
    def index_for_row(self, row: int) -> QModelIndex:
        """The model index of a bundle row, or an invalid index when there is none."""
        if not 0 <= row < self.rows:
            return _EMPTY_INDEX
        parent = self._parent[row]
        if parent < 0 or parent >= self.rows:
            kids = self._roots
        else:
            kids = self._children[parent] if parent < len(self._children) else []
        position = self._pos[row]
        if position >= len(kids) or kids[position] != row:
            if row not in kids:
                # Filtered out of its parent's visible children: there is no index for it
                # until the filter changes, and inventing one would give Qt a row number
                # that ``parent()`` cannot reproduce.
                return _EMPTY_INDEX
            position = kids.index(row)
        return self.createIndex(position, 0, row)

    def row_of_index(self, index: Optional[QModelIndex]) -> int:
        """The bundle row an index stands for, -1 for an invalid one.

        ``QModelIndex.isValid()`` is not used here on purpose: it calls back into
        ``hasIndex()``, whose default implementation builds the index again through the
        virtual ``index()`` hook, so a model that asks ``isValid()`` inside ``index()``
        recurses until the interpreter stops it (measured on this PySide6).  The position
        carries the same answer for free: an invalid index has ``row() == -1``, and every
        index this model creates carries its bundle row in ``internalId``.
        """
        if index is None:
            return -1
        try:
            position = index.row()
            row = int(index.internalId())
        except (RuntimeError, TypeError, ValueError):
            return -1
        if position < 0 or not 0 <= row < self.rows:
            return -1
        return row

    def node_of_index(self, index: Optional[QModelIndex]) -> int:
        row = self.row_of_index(index)
        return -1 if row < 0 else self._node[row]

    def node_at(self, row: int) -> int:
        return self._node[row] if 0 <= row < self.rows else -1

    def row_of_node(self, node: int) -> int:
        node = int(node)
        if 0 <= node < len(self._row_of):
            return int(self._row_of[node])
        return -1

    def rows_of_nodes(self, nodes: Sequence[int]) -> List[int]:
        out = []
        for node in nodes:
            row = self.row_of_node(node)
            if row >= 0:
                out.append(row)
        return out

    def depth_at(self, row: int) -> int:
        return self._depth[row] if 0 <= row < self.rows else 0

    def parent_of(self, row: int) -> int:
        if not 0 <= row < self.rows:
            return -1
        parent = self._parent[row]
        return parent if 0 <= parent < self.rows else -1

    def children_of(self, row: int) -> List[int]:
        """Visible children (filter aware).  ``row`` -1 means the invisible root."""
        if row < 0:
            return list(self._roots)
        if 0 <= row < len(self._children):
            return list(self._children[row])
        return []

    def all_children_of(self, row: int) -> List[int]:
        if row < 0:
            return list(self._root_rows)
        if 0 <= row < len(self._all_children):
            return list(self._all_children[row])
        return []

    def roots(self) -> List[int]:
        return list(self._roots)

    def ancestors(self, row: int) -> List[int]:
        """Parent chain outermost first, which is what expanding to a row needs."""
        out: List[int] = []
        walk = self.parent_of(row)
        guard = 0
        while walk >= 0 and guard <= self.rows:
            out.append(walk)
            walk = self.parent_of(walk)
            guard += 1
        return list(reversed(out))

    def visible_rows(self) -> List[int]:
        """Every row the current filter allows, in tree order.

        Expansion is the view's state and the model never sees it, so a row under a closed
        branch is still in this list: the filter decides which rows exist, the fold triangles
        decide which of them are painted.  :meth:`HierarchyOutline.shown_rows` is the answer
        that takes the folds into account.
        """
        out: List[int] = []
        stack = [(-1, list(reversed(self._roots)))]
        while stack:
            parent, kids = stack[-1]
            if not kids:
                stack.pop()
                continue
            row = kids.pop()
            out.append(row)
            stack.append((row, list(reversed(self.children_of(row)))))
        return out

    def rows_to_expand(self, expanded: set) -> List[int]:
        """Rows to open, given the set of node ids the user left open.

        Kept as one call so the view can restore expansion after a model reset without
        walking the tree itself, and so a node that no longer exists is simply absent
        instead of raising inside a restore.
        """
        out = []
        for row in range(self.rows):
            if self._node[row] in expanded and self.children_of(row):
                out.append(row)
        return out

    def rows_to_depth(self, depth: int) -> List[int]:
        """Rows whose children are visible when the tree is opened ``depth`` levels."""
        return [r for r in range(self.rows)
                if r not in self._dim and self._depth[r] < int(depth)
                and self.children_of(r)]

    def max_depth(self) -> int:
        return max(self._depth) if self._depth else 0

    # ------------------------------------------------------- subtree selection
    def frontier(self, row: int, level: int) -> List[int]:
        """The rows ``level`` steps below ``row`` (level 0 is the row itself)."""
        if not 0 <= row < self.rows:
            return []
        current = [row]
        steps = max(0, int(level))
        guard = 0
        while steps and current and guard <= MAX_LEVELS:
            nxt: List[int] = []
            for item in current:
                nxt.extend(self.all_children_of(item))
            current = nxt
            steps -= 1
            guard += 1
        return [r for r in current if r not in self._dim]

    def subtree_levels(self, row: int,
                      limit: int = MAX_SELECT_DEFAULT) -> List[Tuple[int, int]]:
        """``[(level, count)]`` down to the first level that overshoots ``limit``.

        The context menu lists these, so "select the subtree" is a choice with a number
        next to it rather than a guess at how many rows a branch holds.  The walk stops one
        level past the first overshoot: the user still gets to see that the next level is
        too big, and stopping there bounds the work at one level of the subtree.
        """
        out: List[Tuple[int, int]] = []
        current = [row] if 0 <= row < self.rows else []
        level = 0
        while current and level <= MAX_LEVELS:
            count = len([r for r in current if r not in self._dim])
            out.append((level, count))
            if count > limit:
                break
            nxt: List[int] = []
            for item in current:
                nxt.extend(self.all_children_of(item))
            current = nxt
            level += 1
        return out

    def best_subtree_level(self, row: int,
                          limit: int = MAX_SELECT_DEFAULT) -> Tuple[int, List[int]]:
        """The deepest level at or under ``limit`` rows, and its rows.

        This is ruling 10.35's "default to the deepest level below the ceiling": a branch
        with 12 children and 1900 grandchildren selects the 12, and a leaf selects itself.
        """
        profile = self.subtree_levels(row, limit)
        best = 0
        for level, count in profile:
            if count <= limit:
                best = level
            else:
                break
        return best, self.frontier(row, best)

    def subtree_nodes(self, row: int, limit: int = MAX_SELECT_DEFAULT) -> Tuple[List[int], int]:
        """Frontier node ids for a subtree pick, plus the level it came from."""
        level, rows = self.best_subtree_level(row, limit)
        return [self._node[r] for r in rows], level

    # ------------------------------------------------- camera and pick support
    def bounds_of(self, rows: Sequence[int]) -> Optional[Tuple[List[float], List[float]]]:
        """Union of the rows' boxes, the argument ruling 4's smooth fly needs.

        ``None`` when no row carries a box: the caller then reports that the camera cannot
        fly instead of flying to the origin and looking like it did.
        """
        lows = self._bundle.get("bounds_min") or []
        highs = self._bundle.get("bounds_max") or []
        lo_all: List[Optional[float]] = [None, None, None]
        hi_all: List[Optional[float]] = [None, None, None]
        for row in rows:
            row = int(row)
            if not 0 <= row < self.rows:
                continue
            low = lows[row] if row < len(lows) else None
            high = highs[row] if row < len(highs) else None
            if not low or not high or len(low) < 3 or len(high) < 3:
                continue
            for axis in range(3):
                a, b = float(low[axis]), float(high[axis])
                if lo_all[axis] is None or a < lo_all[axis]:
                    lo_all[axis] = a
                if hi_all[axis] is None or b > hi_all[axis]:
                    hi_all[axis] = b
        if any(v is None for v in lo_all) or any(v is None for v in hi_all):
            return None
        return ([float(v) for v in lo_all], [float(v) for v in hi_all])

    def representation_ref(self, row: int) -> Optional[int]:
        """The cluster the session currently shows for this row, for the badge menu tick."""
        if not 0 <= row < self.rows:
            return None
        clusters = self._bundle.get("rep_cluster") or []
        if row >= len(clusters):
            return None
        value = int(clusters[row])
        return value if value >= 0 else None

    # ------------------------------------------------------------------ Qt API
    def index(self, row: int, column: int,
              parent: QModelIndex = _EMPTY_INDEX) -> QModelIndex:
        # Bounds are checked against the child list instead of through ``hasIndex``: that
        # helper builds the index again via this virtual, so calling it here is the
        # recursion described on :meth:`row_of_index`.
        if row < 0 or column < 0:
            return _EMPTY_INDEX
        parent_row = self.row_of_index(parent)
        kids = self.children_of(parent_row)
        if not 0 <= row < len(kids):
            return _EMPTY_INDEX
        return self.createIndex(row, 0, kids[row])

    def parent(self, index: QModelIndex = _EMPTY_INDEX) -> QModelIndex:  # noqa: N802
        row = self.row_of_index(index)
        if row < 0:
            return _EMPTY_INDEX
        parent = self.parent_of(row)
        if parent < 0:
            return _EMPTY_INDEX
        return self.index_for_row(parent)

    def rowCount(self, parent: QModelIndex = _EMPTY_INDEX) -> int:  # noqa: N802
        return len(self.children_of(self.row_of_index(parent)))

    def columnCount(self, parent: QModelIndex = _EMPTY_INDEX) -> int:  # noqa: N802
        return 1

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole) -> Any:  # noqa: A003
        row = self.row_of_index(index)
        if row < 0:
            return None
        if role == Qt.DisplayRole:
            return self._name[row]
        if role == Qt.ToolTipRole or role == Qt.StatusTipRole:
            return self._tooltip[row]
        if role == Qt.TextAlignmentRole:
            return int(Qt.AlignLeft | Qt.AlignVCenter)
        if role == NODE_ROLE:
            return self._node[row]
        if role == ROW_ROLE:
            return row
        if role == DEPTH_ROLE:
            return self._depth[row]
        if role == HIDDEN_ROLE:
            return row in self._dim
        if role == BADGE_ROLE:
            return self._badge[row]
        if role == DETAIL_ROLE:
            return self._detail[row]
        if role == MATERIAL_ROLE:
            return self._material[row]
        return None

    def text(self, row: int, role: int) -> str:
        """Direct row read for the delegate, which already knows the row number."""
        table = {BADGE_ROLE: self._badge, DETAIL_ROLE: self._detail,
                 MATERIAL_ROLE: self._material}
        column = table.get(role)
        if column is None:
            return ""
        return column[row] if 0 <= row < len(column) else ""

    def name(self, row: int) -> str:
        return self._name[row] if 0 <= row < self.rows else ""

    def tooltip(self, row: int) -> str:
        return self._tooltip[row] if 0 <= row < self.rows else ""

    def flags(self, index: QModelIndex) -> Qt.ItemFlags:  # noqa: N802
        base = super().flags(index)
        row = self.row_of_index(index)
        if row < 0:
            return base
        if row in self._dim:
            # Not pickable, and that is the ruling's own words for a hidden node (10.32).
            # The row stays enabled so its fold triangle and toggle still take the click.
            return base & ~Qt.ItemIsSelectable
        return base | Qt.ItemIsSelectable | Qt.ItemIsEnabled

    def stats(self) -> Dict[str, Any]:
        """What the model can be asked about, for the status line and the tests."""
        return {
            "rows": self.rows,
            "roots": len(self._roots),
            "hidden_roots": len(self._root_rows),
            "visible": len(self.visible_rows()),
            "dim": len(self._dim),
            "hidden": len(self._hidden),
            "max_depth": self.max_depth(),
            "source": self.bundle_source(),
            "note": self.bundle_note(),
            "filter": self._filter,
            "mode": self._mode,
            "matches": len(self._matches),
        }


def _compact(value: int) -> str:
    """A count short enough to fit the detail column: 12800 reads as 12.8k."""
    value = int(value)
    if abs(value) < 1000:
        return str(value)
    if abs(value) < 1000000:
        return "{0:.1f}k".format(value / 1000.0)
    return "{0:.1f}M".format(value / 1000000.0)


def _vector(value: Any) -> str:
    """A 3 tuple as one ASCII triple, or ``-`` when the bundle carried nothing."""
    try:
        parts = [float(v) for v in (value or [])][:3]
    except (TypeError, ValueError):
        return "-"
    if len(parts) < 3:
        return "-"
    return "({0:.3f}, {1:.3f}, {2:.3f})".format(parts[0], parts[1], parts[2])


def _material_tail(name: str) -> str:
    """The part of a material slot name that tells two slots apart, within the budget."""
    text = str(name or "")
    for separator in ("/", "\\"):
        if separator in text:
            text = text.rsplit(separator, 1)[-1]
    if text.lower().startswith("tree_"):
        text = text[5:]
    if len(text) <= MATERIAL_LABEL_W:
        return text
    # Cut at the end, not at the budget: ``Tree_Yoshino_Cherry_01_Foliage_CA`` and
    # ``Tree_Yoshino_Cherry_01_Bark_C`` differ only in their last two segments, so a
    # left-hand cut labelled both rows ``Yoshino_Cherry_01_`` -- two identical tags on the
    # rows the user is trying to tell apart, which is the mess 10.32 is about.
    parts = text.split("_")
    for take in (2, 1):
        if len(parts) > take:
            tail = "_".join(parts[-take:])
            if len(tail) <= MATERIAL_LABEL_W:
                return tail
    return parts[-1][-MATERIAL_LABEL_W:]


# ---------------------------------------------------------------------------
# delegate
# ---------------------------------------------------------------------------

class HierarchyOutlineDelegate(QStyledItemDelegate):
    """Paints one outliner row: guides, fold triangle, toggle, name, tag, badge, counts.

    The whole row is painted here and :meth:`sizeHint` is the only row height the view
    uses, because two things in this design cannot come from the style: the fold indicator
    (10.32 measured the QSS ``::branch`` route as a filled box, and the delegate needs the
    glyph's rectangle to hit test it anyway) and the text size (the app sheet sets
    ``font-size`` on every widget, so :meth:`QWidget.setFont` is ignored -- the size has to
    be applied to the :class:`QFont` handed to ``drawText`` for Ctrl+wheel to do anything).

    Every color is read from :data:`atreeviewer.ui.theme.PALETTE` and every shape is a
    rectangle or a stepped polygon, which is what keeps 10.32's three color rule and the
    acceptance gate's exact byte counts intact.
    """

    def __init__(self, model: HierarchyOutlineModel,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._model = model
        self._px = int(theme.FONT_SIZE)
        self._hover_badge = False

    # ---- text size --------------------------------------------------------
    def pixel_size(self) -> int:
        return self._px

    def set_pixel_size(self, value: int) -> int:
        """Set the row font size in pixels, clamped.  Returns what was applied."""
        self._px = max(FONT_MIN_PX, min(FONT_MAX_PX, int(value)))
        return self._px

    def _font(self, option, mono: bool = False) -> QFont:
        font = QFont(option.font) if option.font else QFont()
        font.setPixelSize(self._px)
        if mono:
            family = str(theme.MONO_FAMILY).split(",")[0].strip().strip('"')
            font.setFamily(family)
        font.setBold(False)
        return font

    # ---- Qt ---------------------------------------------------------------
    def sizeHint(self, option, index: QModelIndex = _EMPTY_INDEX):  # noqa: N802
        row = self._model.row_of_index(index)
        depth = self._model.depth_at(row) if row >= 0 else 0
        width = (EDGE_PAD * 2 + (depth + 1) * (BRANCH_W + EYE_W + NAME_MIN_W)
                 + ZONE_GAP + MATERIAL_W + ZONE_GAP + BADGE_W + ZONE_GAP + DETAIL_W)
        return QSize(width, row_height(self._px))

    def paint(self, painter: QPainter, option, index: QModelIndex) -> None:  # noqa: A003
        model = self._model
        row = model.row_of_index(index)
        if row < 0:
            return
        rect = option.rect
        if rect.width() <= 0 or rect.height() <= 0:
            return
        palette = theme.PALETTE
        depth = model.depth_at(row)
        zones = row_zones(rect, depth)
        selected = bool(option.state & QStyle.State_Selected)
        hovered = bool(option.state & QStyle.State_MouseOver)
        opened = bool(option.state & QStyle.State_Open)
        dim = model.is_dim(row)
        ink = QColor(palette["fg_on_accent"] if selected else palette["fg"])
        soft = QColor(palette["fg_dim"] if not selected else palette["fg_on_accent"])
        muted = QColor(palette["disable"])

        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, False)
        # Row background: selection first, then hover, then a zebra band that keeps a long
        # list scannable.  The view's own alternating colors are off, because Qt fills the
        # viewport column only and this fill has to cover the whole painted row.
        if selected:
            painter.fillRect(rect, QColor(palette["selection"]))
        elif hovered:
            painter.fillRect(rect, QColor(palette["hover"]))
        else:
            painter.fillRect(rect, QColor(palette["bg_alt"] if depth % 2 else palette["bg"]))
        # Depth guides, one thin column per level above this row.
        guide = QColor(palette["fg_on_accent"] if selected else palette["border_soft"])
        for level in range(depth):
            x = rect.left() + EDGE_PAD + level * INDENT_W + BRANCH_W // 2
            painter.fillRect(QRect(x, rect.top(), 1, rect.height()), guide)

        body = self._font(option)
        mono = self._font(option, mono=True)
        metrics = QFontMetrics(body)
        mono_metrics = QFontMetrics(mono)

        # Fold triangle: down when open, right when closed, nothing on a leaf.  The glyph is
        # drawn by icons.py so the combo arrow and this marker cannot drift apart.
        if model.children_of(row) or model.all_children_of(row):
            box = zones["branch"].adjusted(3, 3, -3, -3)
            if box.width() >= 5 and box.height() >= 3:
                if opened:
                    icons.paint_arrow(painter, box, palette["accent"] if selected
                                      else palette["fg_dim"])
                else:
                    icons.paint_right_arrow(painter, box, palette["accent"] if selected
                                            else palette["fg_dim"])
        # Visibility toggle.
        eye = zones["eye"]
        if hovered:
            painter.setPen(QColor(palette["border_soft"]))
            painter.drawRect(eye.adjusted(0, 1, -1, -1))
            painter.setPen(Qt.NoPen)
        icons.paint_eye(painter, eye, muted if dim else ink, open=not dim)

        # Name, elided to whatever the right hand zones left behind.
        name = zones["name"]
        if name.width() > 4:
            painter.setFont(body)
            painter.setPen(muted if dim else ink)
            text = metrics.elidedText(model.name(row), Qt.ElideRight, name.width())
            painter.drawText(name, Qt.AlignVCenter | Qt.AlignLeft, text)

        # Material tag: names the material, never tints for it (see the module docstring).
        material = zones["material"]
        if material.width() > 4:
            painter.setFont(mono)
            painter.setPen(muted if dim else soft)
            text = mono_metrics.elidedText(model.text(row, MATERIAL_ROLE),
                                           Qt.ElideRight, material.width())
            painter.drawText(material, Qt.AlignVCenter | Qt.AlignLeft, text)

        # Representation badge: the stat chip look, and the click target that replaces the
        # retired picker.  A border on hover says "this is a control", which a filled box
        # alone does not.
        badge = zones["badge"]
        if badge.width() > 8:
            painter.setPen(Qt.NoPen)
            painter.fillRect(badge, QColor(palette["bg_dark"]) if not dim
                             else QColor(palette["bg_alt"]))
            painter.setFont(mono)
            painter.setPen(QColor(palette["accent"]) if not dim else muted)
            inner = badge.adjusted(4, 0, -4, 0)
            if inner.width() > 3:
                text = mono_metrics.elidedText(model.text(row, BADGE_ROLE),
                                               Qt.ElideRight, inner.width())
                painter.drawText(inner, Qt.AlignVCenter | Qt.AlignHCenter, text)
            if hovered:
                painter.setPen(QColor(palette["border"]))
                painter.drawRect(badge)
                painter.setPen(Qt.NoPen)

        # Detail counts, right aligned so columns of numbers line up for scanning.
        details = zones["details"]
        if details.width() > 8:
            painter.setFont(mono)
            painter.setPen(muted if dim else soft)
            text = mono_metrics.elidedText(model.text(row, DETAIL_ROLE),
                                           Qt.ElideRight, details.width())
            painter.drawText(details, Qt.AlignVCenter | Qt.AlignRight, text)
        painter.restore()


# ---------------------------------------------------------------------------
# view
# ---------------------------------------------------------------------------

class HierarchyOutline(QTreeView):
    """The tree itself: selection, expansion, visibility and representation choices.

    Expansion is owned here as a set of *node ids* rather than left to Qt: a model reset
    (which a filter change is) invalidates Qt's saved state, and node ids survive an asset
    reload as well, so the user's open branches are still open after a search or a hide.
    """

    #: Node ids the outline now holds selected, in row order.
    selection_changed = Signal(list)
    #: One explicit "put the camera here" ask: ``{"nodes", "bounds", "reason"}``.
    focus_requested = Signal(dict)
    #: The controller's reply after a visibility action.
    visibility_changed = Signal(dict)
    #: What the session should draw changed for a reason other than visibility, which today
    #: means a representation was chosen from the row badge.  The window reads the draw list
    #: back from the controller on either signal, because it never keeps its own copy.
    draw_list_changed = Signal(dict)
    #: One ASCII line for the status bar.
    status_message = Signal(str)
    #: The user asked for the search field.
    search_requested = Signal()
    #: Row font size changed, so the toolbar can say so.
    font_size_changed = Signal(int)

    def __init__(self, controller: Any = None,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._controller = controller
        self._model = HierarchyOutlineModel(self)
        self._delegate = HierarchyOutlineDelegate(self._model, self)
        self.setModel(self._model)
        self.setItemDelegate(self._delegate)
        self.setObjectName("hierarchyOutline")
        # One column, no header: the row is a single rich line, and a header over an
        # outliner costs 22 px of width and says nothing a delegate cannot show.
        self.setHeaderHidden(True)
        # No ``setColumnCount`` call: it is protected in Qt 6, and the column count is the
        # model's answer (:meth:`HierarchyOutlineModel.columnCount` returns 1), which is the
        # single source the delegate and the hit tester already read.
        self.setIndentation(0)
        self.setRootIsDecorated(False)
        self.setUniformRowHeights(True)
        self.setAlternatingRowColors(False)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setMouseTracking(True)
        self.setExpandsOnDoubleClick(False)
        self.setAnimated(False)
        self.setWordWrap(False)
        self.setTextElideMode(Qt.ElideNone)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setFrameShape(QTreeView.NoFrame)
        self.setFocusPolicy(Qt.StrongFocus)
        self._open_nodes: set = set()
        self._max_select = MAX_SELECT_DEFAULT
        self._visible_nodes: List[int] = []
        self._match_cursor = -1
        self._visibility_note = ""
        # True while the outline is writing the session's selection, so a controller that
        # reports back through the same path cannot turn one push into two.
        self._syncing = False
        self.selectionModel().selectionChanged.connect(self._on_selection_changed)

    # ------------------------------------------------------------------ wiring
    @property
    def model(self) -> HierarchyOutlineModel:  # noqa: A003
        return self._model

    def set_controller(self, controller: Any) -> None:
        self._controller = controller
        self.refresh()

    def set_max_select(self, value: int) -> int:
        self._max_select = max(1, int(value))
        return self._max_select

    def max_select(self) -> int:
        return self._max_select

    # ---------------------------------------------------------------- refresh
    def refresh(self) -> Dict[str, Any]:
        """Re-read the bundle and the visibility answer, and keep the user's selection.

        A model reset takes Qt's selection set with it, and this runs on every rebuild (a
        load, a search, a hide).  Dropping the selection there would clear the session's draw
        list and blank the viewport, so the node ids are captured first and put back with
        restore semantics: one signal at the end instead of one per row, and no camera move.
        """
        keep = self.selected_nodes()
        self._syncing = True
        try:
            bundle = hierarchy_bundle(self._controller)
            hidden = []
            effective = []
            report: Dict[str, Any] = {}
            can, refusal = can_control_visibility(self._controller)
            self._visibility_note = "" if can else refusal
            if can:
                report = dict(visibility_report(self._controller) or {})
                hidden = [int(v) for v in (report.get("hidden") or [])]
                effective = effective_hidden_ids(self._controller)
                if not effective and hidden:
                    effective = hidden
            self._model.set_bundle(bundle, hidden, effective)
            self._visible_nodes = []
            self._apply_expansion()
            self._match_cursor = -1
            if keep:
                self.set_selected_rows(self._model.rows_of_nodes(keep), emit=False)
        finally:
            self._syncing = False
        if keep:
            self._push_to_session()
            self.selection_changed.emit(self.selected_nodes())
        return self._model.stats()

    def refresh_visibility(self) -> Dict[str, Any]:
        """Re-read only the visibility answer, after someone else changed it."""
        can, refusal = can_control_visibility(self._controller)
        if not can:
            self._visibility_note = refusal
            return {}
        report = dict(visibility_report(self._controller) or {})
        hidden = [int(v) for v in (report.get("hidden") or [])]
        effective = effective_hidden_ids(self._controller) or hidden
        touched = self._model.set_visibility(hidden, effective)
        self._visibility_note = ""
        return {"report": report, "touched": touched}

    def visibility_note(self) -> str:
        return self._visibility_note

    # -------------------------------------------------------------- expansion
    def _apply_expansion(self) -> None:
        opened = self._model.rows_to_expand(self._open_nodes)
        for row in opened:
            index = self._model.index_for_row(row)
            if index.isValid():
                self.setExpanded(index, True)

    def expand_all(self) -> int:
        """Open every branch.  Bounded by the tree, so it is honest about a big one.

        The three expansion commands answer the same question -- how many branches are open
        when the call finishes -- because that number is what the toolbar prints, and a count
        that meant "rows this call touched" reported "3 branches open" over a tree holding ten
        (measured in cache/tmp/_why.log after the depth button).
        """
        rows = [r for r in range(self._model.rows) if self._model.all_children_of(r)]
        for row in rows:
            index = self._model.index_for_row(row)
            if index.isValid():
                self.setExpanded(index, True)
            self._open_nodes.add(self._model.node_at(row))
        return len(self._open_nodes)

    def collapse_all(self) -> int:
        self._open_nodes = set()
        self.collapseAll()
        return 0

    def expand_depth(self, depth: int) -> int:
        """Open the tree to ``depth`` levels and close everything below, the ruling's view.

        Only opening would leave a tree the user had expanded untouched while the button said
        "2 deep", which is the "the control does not do what its label claims" complaint the
        graph drew; the collapse half has to happen here because Qt keeps no record of a
        depth-based expansion to undo.
        """
        rows = self._model.rows_to_depth(depth)
        keep = set(rows)
        for row in range(self._model.rows):
            if row in keep or not self._model.all_children_of(row):
                continue
            index = self._model.index_for_row(row)
            if index.isValid() and self.isExpanded(index):
                self.setExpanded(index, False)
            self._open_nodes.discard(self._model.node_at(row))
        for row in rows:
            index = self._model.index_for_row(row)
            if index.isValid():
                self.setExpanded(index, True)
            self._open_nodes.add(self._model.node_at(row))
        return len(self._open_nodes)

    def default_expansion(self) -> int:
        """Apply ruling 10.35's opening view and report how many branches stand open.

        The return follows :meth:`expand_all`: a count of open branches, which is what the
        toolbar prints, not the depth it expanded to.  Callers that want the depth read
        :data:`EXPAND_DEPTH`.
        """
        return self.expand_depth(EXPAND_DEPTH)

    def toggle_row(self, row: int) -> bool:
        index = self._model.index_for_row(row)
        if not index.isValid() or not self._model.children_of(row):
            return False
        open_now = not self.isExpanded(index)
        self.setExpanded(index, open_now)
        node = self._model.node_at(row)
        if open_now:
            self._open_nodes.add(node)
        else:
            self._open_nodes.discard(node)
        return open_now

    def is_row_open(self, row: int) -> bool:
        index = self._model.index_for_row(row)
        return bool(index.isValid() and self.isExpanded(index))

    def open_nodes(self) -> List[int]:
        return sorted(self._open_nodes)

    def shown_rows(self) -> List[int]:
        """The rows the fold state actually paints, in screen order.

        :meth:`HierarchyOutlineModel.visible_rows` is the filter's answer and stops there,
        because the model never learns what is folded.  This is the view's half: a row is on
        screen when every ancestor left of it is open.  The default expansion ruling 10.35
        asks for -- two levels -- is only observable here, and an acceptance run that counted
        model rows instead would report the whole tree as shown.
        """
        out: List[int] = []
        for row in self._model.visible_rows():
            if all(self.is_row_open(ancestor) for ancestor in self._model.ancestors(row)):
                out.append(row)
        return out

    # -------------------------------------------------------------- selection
    def _on_selection_changed(self, _selected: Any, _deselected: Any) -> None:
        if self._syncing:
            # A rebuild is putting the rows back; the caller announces the settled selection.
            return
        self._push_to_session()
        self.selection_changed.emit(self.selected_nodes())

    def _push_to_session(self) -> List[int]:
        """Mirror the row selection onto the session, which owns the draw list.

        Not optional: :meth:`render_items` answers for the *selected* nodes on the real
        controller and on the stand-in alike, so an outline that never told the session what
        is selected leaves the viewport drawing nothing at all.  This is the contract the
        retired graph fed the CLI (ruling 10.32's "name what the graph gives the CLI and keep
        it"), and a refusal is reported rather than swallowed -- an empty draw list otherwise
        looks exactly like a renderer bug.
        """
        if self._syncing:
            return self.selected_nodes()
        setter = getattr(self._controller, "set_selection", None)
        if not callable(setter):
            return self.selected_nodes()
        nodes = self.selected_nodes()
        self._syncing = True
        try:
            setter(nodes)
        except Exception as exc:
            self.status_message.emit(
                "session refused the selection: {0}: {1}".format(type(exc).__name__, exc))
        finally:
            self._syncing = False
        return nodes

    def held_rows(self) -> List[int]:
        """Every bundle row the selection model still carries, hidden ones included.

        Neither read Qt offers answers this question: ``selectedRows()`` and
        ``QItemSelectionRange.indexes()`` both skip the indexes whose flags stopped saying
        ``ItemIsSelectable``, while ``selection()`` goes on holding the rectangle.  So a row
        that was selected when it got hidden disappears from both reports and comes straight
        back the moment the flags flip -- cache/tmp/_why6.log, where hiding node 8 from a
        ``[8, 9]`` pick and then pressing show all leaves ``[8, 9]`` selected again.  Walking
        the rectangle through ``model.index()`` is the only path that still sees it.
        """
        rows = set()
        for range_ in self.selectionModel().selection():
            parent = range_.parent()
            for position in range(range_.top(), range_.bottom() + 1):
                index = self._model.index(position, range_.left(), parent)
                row = self._model.row_of_index(index)
                if row >= 0:
                    rows.add(row)
        return sorted(rows)

    def selected_rows(self) -> List[int]:
        # ``selectedRows`` rather than walking the selection: a ``QItemSelectionRange`` is a
        # rectangle, not a sequence, so ``for proxy in range_`` raises on PySide6; the raw
        # walk that also sees a greyed row is :meth:`held_rows`.  The model has exactly one
        # column, so every selected row is already one index.
        rows = set()
        for proxy in self.selectionModel().selectedRows():
            row = self._model.row_of_index(proxy)
            if row >= 0:
                rows.add(row)
        return sorted(rows)

    def selected_nodes(self) -> List[int]:
        """Selected node ids, hidden rows dropped (a hidden node is not pickable)."""
        return [self._model.node_at(r) for r in self._model.selectable_rows(
            self.selected_rows())]

    def set_selected_rows(self, rows: Sequence[int], emit: bool = True) -> List[int]:
        """Select bundle rows, skipping the ones the current answer says are hidden."""
        target = self._model
        selection = self.selectionModel()
        selection.clearSelection()
        accepted = []
        for row in rows:
            if row not in range(target.rows):
                continue
            if target.is_dim(row):
                continue
            index = target.index_for_row(row)
            if not index.isValid():
                continue
            selection.select(index, QItemSelectionModel.Select)
            accepted.append(row)
        if not emit:
            return accepted
        self.selection_changed.emit([target.node_at(r) for r in self._model.selectable_rows(accepted)])
        return accepted

    def set_selected_nodes(self, nodes: Sequence[int], emit: bool = True) -> List[int]:
        rows = self._model.rows_of_nodes([int(n) for n in nodes])
        for row in rows:
            for ancestor in self._model.ancestors(row):
                self._open_nodes.add(self._model.node_at(ancestor))
        self._apply_expansion()
        return self.set_selected_rows(rows, emit=emit)

    def current_row(self) -> int:
        return self._model.row_of_index(self.currentIndex())

    # ----------------------------------------------------------------- search
    def set_filter(self, text: str, mode: Optional[str] = None) -> Dict[str, Any]:
        before = set(self._open_nodes)
        matches = self._model.set_filter(text, mode)
        self._open_nodes = before
        if text.strip():
            # A search that leaves its own results folded is a search you cannot read.
            for row in matches:
                self._open_nodes.add(self._model.node_at(row))
            for row in matches[:200]:
                for ancestor in self._model.ancestors(row):
                    self._open_nodes.add(self._model.node_at(ancestor))
        self._apply_expansion()
        self._match_cursor = -1
        stats = self._model.stats()
        stats["matches"] = len(matches)
        return stats

    def locate_next(self, backward: bool = False, fly: bool = True) -> int:
        """Walk the matches without moving the selection out of the tree.

        ``fly`` is split out because typing and pressing are different asks: ruling 10.35
        limits the camera move to an explicit action, so the search field scrolls to the
        hit it found (:meth:`_on_search` passes False) and only the button, Enter and the
        Locate action take the viewport with them.
        """
        matches = self._model.matches()
        if not matches:
            return -1
        self._match_cursor = (self._match_cursor + (-1 if backward else 1)) % len(matches)
        row = matches[self._match_cursor]
        self.focus_row(row, fly=fly, reason="locate")
        return row

    def focus_row(self, row: int, fly: bool = False, reason: str = "") -> bool:
        """Scroll to a row, make it current, and optionally ask for the camera."""
        if not 0 <= row < self._model.rows:
            return False
        for ancestor in self._model.ancestors(row):
            self._open_nodes.add(self._model.node_at(ancestor))
        self._apply_expansion()
        index = self._model.index_for_row(row)
        if not index.isValid():
            return False
        self.scrollTo(index, QTreeView.PositionAtCenter)
        self.setCurrentIndex(index)
        if fly:
            self.request_focus([row], reason=reason)
        return True

    def request_focus(self, rows: Sequence[int], reason: str = "") -> Dict[str, Any]:
        """Emit the one explicit camera ask the ruling allows (see 10.35)."""
        bounds = self._model.bounds_of(rows)
        payload = {
            "nodes": [self._model.node_at(r) for r in rows if 0 <= r < self._model.rows],
            "bounds": [list(bounds[0]), list(bounds[1])] if bounds else None,
            "reason": reason or "outline",
            "count": len(rows),
        }
        if bounds is None:
            payload["note"] = ("this session reports no per node bounds, so the camera "
                               "cannot fly to the selection")
        self.focus_requested.emit(payload)
        return payload

    def fly_selection(self, reason: str = "enter") -> Dict[str, Any]:
        rows = self.selected_rows() or ([self.current_row()] if self.current_row() >= 0 else [])
        if not rows:
            self.status_message.emit("locate: nothing is selected")
            return {"nodes": [], "bounds": None, "reason": reason}
        return self.request_focus(rows, reason=reason)

    def select_all(self) -> int:
        """Ctrl+A: every row the filter allows, capped by the ceiling.

        A cap has to be visible or it reads as a broken shortcut, so when the tree is bigger
        than the ceiling the pick degrades to one frontier level per root -- the same answer
        Alt+click gives -- and the status line names all three numbers: what was asked for,
        what was taken, and the ceiling that decided the difference.
        """
        wanted = [r for r in self._model.visible_rows() if not self._model.is_dim(r)]
        ceiling = self._max_select
        degraded = len(wanted) > ceiling
        rows = wanted
        if degraded:
            picked: List[int] = []
            seen: set = set()
            for root in self._model.roots():
                level, _rows = self._model.best_subtree_level(root, ceiling)
                for row in self._model.frontier(root, level):
                    if row not in seen:
                        seen.add(row)
                        picked.append(row)
                if len(picked) >= ceiling:
                    picked = picked[:ceiling]
                    break
            rows = picked
        applied = self.set_selected_rows(rows[:ceiling])
        if degraded or len(rows) > len(applied):
            self.status_message.emit(
                "select all: {0} of {1} rows picked, ceiling {2}".format(
                    len(applied), len(wanted), ceiling))
        return len(applied)

    def select_subtree(self, row: int, level: Optional[int] = None) -> Dict[str, Any]:
        """Alt+click / double click / menu: pick one level of a subtree.

        Returns the level it used and how many rows landed in the selection, because the
        whole point of the guard is that the user can see which level they got.
        """
        if not 0 <= row < self._model.rows:
            return {"level": 0, "rows": 0, "nodes": []}
        if level is None:
            level, rows = self._model.best_subtree_level(row, self._max_select)
        else:
            rows = self._model.frontier(row, int(level))
        capped = rows[:self._max_select]
        applied = self.set_selected_rows(capped)
        total = self._model.subtree_size_of(row)
        self.status_message.emit(
            "subtree of node {0}: level {1}, {2} of {3} rows selected"
            " (ceiling {4})".format(self._model.node_at(row), level, len(applied),
                                    len(rows), self._max_select))
        return {"level": level, "rows": len(applied), "total": total,
                "nodes": [self._model.node_at(r) for r in applied]}

    # ------------------------------------------------------------- visibility
    def toggle_visibility(self, rows: Sequence[int], subtree: Optional[bool] = None,
                          show: bool = False) -> Dict[str, Any]:
        """Hide or show rows, through the controller's door only.

        ``subtree`` None means "decide from the modifier the user actually used": the row
        toggle click hides one row, and the same click with Alt held hides the branch under
        it, which is the distinction the ruling asked for between a node and a subtree.
        """
        target_rows = [r for r in rows if 0 <= r < self._model.rows]
        nodes = [self._model.node_at(r) for r in target_rows]
        if not nodes:
            self.status_message.emit("nothing selected: nothing to hide or show")
            return {"changed": 0, "refusal": "nothing selected"}
        deep = bool(subtree)
        if show:
            value, refusal = release_hidden_nodes(self._controller, nodes, subtree=deep)
        else:
            value, refusal = hide_nodes(self._controller, nodes, subtree=deep)
        reply = self.refresh_visibility()
        report = reply.get("report") if isinstance(reply, dict) else {}
        payload = {
            "nodes": nodes,
            "subtree": deep,
            "show": show,
            "refusal": refusal,
            "report": report or {},
            "reply": value if isinstance(value, dict) else {},
        }
        self._sync_selection()
        self.visibility_changed.emit(payload)
        if refusal:
            self.status_message.emit(refusal)
        else:
            hidden = (report or {}).get("hidden_count", "?")
            effective = (report or {}).get("effective_count", "?")
            self.status_message.emit("{0} node(s) {1}: {2} explicit, {3} hidden "
                                     "with the cascade".format(
                                         len(nodes), "shown" if show else "hidden",
                                         hidden, effective))
        return payload

    def show_everything(self) -> Dict[str, Any]:
        value, refusal = release_hidden_nodes(self._controller)
        reply = self.refresh_visibility()
        self._sync_selection()
        payload = {"report": reply.get("report") if reply else {},
                   "reply": value if isinstance(value, dict) else {},
                   "refusal": refusal}
        self.visibility_changed.emit(payload)
        self.status_message.emit(refusal or "all nodes shown")
        return payload

    def _sync_selection(self) -> None:
        """Drop rows the controller stopped allowing, so the two views cannot disagree.

        Hiding a selected node removes it from the selection on the controller's side
        (ruling 10.32: hidden means not pickable), and a Qt selection set still holding that
        row would push it back on the next change -- hence the read of :meth:`held_rows`
        rather than of :meth:`selected_rows`, which has already lost the row to the flag
        filter and would make this comparison always come out even.
        """
        held = self.held_rows()
        kept = [r for r in held if not self._model.is_dim(r)]
        if kept != held:
            self.set_selected_rows(kept)

    # ------------------------------------------------------- representation
    def choose_representation(self, row: int, ref: Any) -> Dict[str, Any]:
        node = self._model.node_at(row)
        value, refusal = choose_representation(self._controller, node, ref)
        if not refusal:
            row_kind = None
            row_cluster = ref
            if isinstance(value, dict):
                row_kind = value.get("kind") or value.get("label")
                row_cluster = value.get("cluster", ref)
            elif isinstance(ref, dict):
                row_kind = ref.get("kind") or ref.get("label")
                row_cluster = ref.get("cluster", ref)
            self._model.set_row_representation(row, row_kind, row_cluster)
            self.draw_list_changed.emit({"node": node, "ref": ref,
                                         "kind": row_kind, "cluster": row_cluster})
        self.status_message.emit(
            refusal or "node {0}: representation {1}".format(node, ref))
        return {"reply": value, "refusal": refusal, "node": node}

    def representations_of(self, row: int) -> List[Dict[str, Any]]:
        """The focused row's representation list, one call, never a sweep."""
        return list(representation_items(self._controller, self._model.node_at(row)))

    # ------------------------------------------------------------- text size
    def set_pixel_size(self, value: int) -> int:
        applied = self._delegate.set_pixel_size(value)
        # Row heights come from the delegate, so the view has to be told to ask again.
        # ``layoutChanged`` is the signal that means exactly this: geometry moved, state
        # (selection, scroll, expansion) stays.
        self._model.layoutAboutToBeChanged.emit()
        self._model.layoutChanged.emit()
        self.font_size_changed.emit(applied)
        return applied

    def pixel_size(self) -> int:
        return self._delegate.pixel_size()

    # ---------------------------------------------------------------- events
    def _event_point(self, event):
        try:
            return event.position().toPoint()
        except AttributeError:
            return event.pos()

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt naming
        if event.button() == Qt.LeftButton:
            row = self._model.row_of_index(self.indexAt(self._event_point(event)))
            if row >= 0 and self._press_zones(row, event):
                return
            if row >= 0 and event.modifiers() & Qt.AltModifier:
                # Alt is not a selection modifier to Qt, so the base class would quietly
                # treat this as a plain click.  Ruling 10.35 gives it the subtree pick.
                self.select_subtree(row)
                event.accept()
                return
        super().mousePressEvent(event)

    def zone_at(self, row: int, point) -> str:
        """Which click target a point fell into, or ``""`` for the plain row body.

        Split out of :meth:`_press_zones` because the router's other half has side effects
        a test cannot survive: the badge answer opens a modal menu.  Keeping the geometry
        question pure means the hit map -- the part that made the graph feel random -- is
        the part that gets pinned, and a leaf reports no triangle to hit.
        """
        rect = self.visualRect(self._model.index_for_row(row))
        if not rect.isValid():
            return ""
        zones = row_zones(rect, self._model.depth_at(row))
        if zones["branch"].contains(point) and self._model.all_children_of(row):
            return "branch"
        if zones["eye"].contains(point):
            return "eye"
        if zones["badge"].contains(point):
            return "badge"
        return ""

    def _press_zones(self, row: int, event) -> bool:
        """Handle a click that landed on the triangle or the toggle.  True if consumed."""
        hit = self.zone_at(row, self._event_point(event))
        if hit == "branch":
            self.toggle_row(row)
            return True
        if hit == "eye":
            subtree = bool(event.modifiers() & Qt.AltModifier)
            if self._model.is_dim(row):
                self.toggle_visibility([row], subtree=subtree, show=True)
            else:
                self.toggle_visibility([row], subtree=subtree)
            return True
        if hit == "badge":
            self.badge_menu(row, self.viewport().mapToGlobal(self._event_point(event)))
            return True
        return False

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt naming
        row = self._model.row_of_index(self.indexAt(self._event_point(event)))
        if row >= 0 and event.button() == Qt.LeftButton and not self._press_zones(row, event):
            self.select_subtree(row)
            return
        super().mouseDoubleClickEvent(event)

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt naming
        if event.modifiers() & Qt.ControlModifier:
            steps = event.angleDelta().y()
            if steps:
                self.set_pixel_size(self.pixel_size() + (1 if steps > 0 else -1))
                self.status_message.emit("outline text {0} px".format(self.pixel_size()))
            event.accept()
            return
        super().wheelEvent(event)

    def focused_row(self) -> int:
        """The row a keyboard action should act on: the cursor, else the selection.

        ``setCurrentIndex`` is deliberately not used to give a programmatic selection a cursor:
        on this QTreeView it *shrinks* the selection to the row it is given (selecting rows 9
        and 14 then setting the current index to 9 leaves one selected node, cache/tmp/_why3.log),
        which would break the ceiling rule the moment the shell selected a subtree.  Falling
        back to the selection here gets the same usability without touching Qt's state.
        """
        row = self.current_row()
        if row >= 0:
            return row
        picked = self.selected_rows()
        return picked[0] if picked else -1

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt naming
        key = event.key()
        modifiers = event.modifiers()
        row = self.focused_row()
        if key in (Qt.Key_Return, Qt.Key_Enter):
            if row >= 0:
                self.fly_selection(reason="enter")
                return
        if key == Qt.Key_A and modifiers & Qt.ControlModifier:
            self.select_all()
            return
        if key == Qt.Key_F and modifiers & Qt.ControlModifier:
            self.search_requested.emit()
            return
        if key == Qt.Key_Right and modifiers & Qt.AltModifier and row >= 0:
            if not self.is_row_open(row) and self._model.all_children_of(row):
                self.toggle_row(row)
            return
        if key == Qt.Key_Left and modifiers & Qt.AltModifier and row >= 0:
            if self.is_row_open(row):
                self.toggle_row(row)
                return
            parent = self._model.parent_of(row)
            if parent >= 0:
                self.focus_row(parent, reason="parent")
            return
        if key == Qt.Key_Up and modifiers & Qt.AltModifier and row >= 0:
            parent = self._model.parent_of(row)
            if parent >= 0:
                self.focus_row(parent, reason="parent")
            return
        if key == Qt.Key_Insert and modifiers & Qt.ControlModifier and row >= 0:
            # The one shortcut for the guard rail: Alt+click is the mouse form of this.
            self.select_subtree(row)
            return
        super().keyPressEvent(event)

    # ----------------------------------------------------------------- menus
    def build_badge_menu(self, row: int) -> QMenu:
        """The inline representation chooser that replaces the picker panel.

        Built without being shown, on purpose: ``QMenu.exec`` opens a modal loop, so a
        builder that also pops the menu cannot be exercised by a test or by the acceptance
        run at all.  :meth:`badge_menu` is the interactive wrapper that pops it.
        """
        node = self._model.node_at(row)
        rows = self.representations_of(row)
        menu = QMenu(self)
        menu.setObjectName("outlineRepMenu")
        if not rows:
            action = menu.addAction("node {0}: no representation reported".format(node))
            action.setEnabled(False)
        current = self._model.representation_ref(row)
        for rep in rows:
            cluster = int(rep.get("cluster", -1)) if isinstance(rep, dict) else -1
            label = str(rep.get("label") or "%s %s" % (rep.get("kind", "?"), cluster)) \
                if isinstance(rep, dict) else str(rep)
            action = menu.addAction(label)
            action.setData(cluster)
            action.setCheckable(True)
            action.setChecked(cluster == current)
            action.triggered.connect(
                lambda _checked=False, ref=cluster, target=row:
                self._on_choice(target, ref))
        if len(rows) > 1:
            default = menu.addAction("controller default")
            default.triggered.connect(
                lambda _checked=False, target=row: self._on_choice(target, None))
        return menu

    def badge_menu(self, row: int, at) -> QMenu:
        """Build and show the badge menu at ``at`` (the interactive half)."""
        menu = self.build_badge_menu(row)
        menu.exec(at)
        return menu

    def _on_choice(self, row: int, ref: Any) -> Dict[str, Any]:
        result = self.choose_representation(row, ref)
        if not result.get("refusal"):
            self.visibility_changed.emit({"choice": result, "nodes": [row]})
        return result

    def build_context_menu(self, row: int) -> QMenu:
        """The row's context menu, built and returned without being shown.

        The level list is the point of this menu: ruling 10.35 asked for a way to choose how
        deep a subtree selection goes, and a menu is the only place the per level counts can
        live without a permanent second panel.
        """
        menu = QMenu(self)
        menu.setObjectName("outlineMenu")
        node = self._model.node_at(row) if 0 <= row < self._model.rows else -1
        if node < 0:
            action = menu.addAction("no node under the cursor")
            action.setEnabled(False)
            return menu
        if self._model.is_dim(row):
            menu.addAction("show this node", lambda: self.toggle_visibility([row], show=True))
            if self._model.all_children_of(row):
                menu.addAction("show this subtree",
                               lambda: self.toggle_visibility([row], subtree=True, show=True))
            menu.addAction("show everything", self.show_everything)
        else:
            menu.addAction("hide this node", lambda: self.toggle_visibility([row]))
            if self._model.all_children_of(row):
                menu.addAction("hide this subtree",
                               lambda: self.toggle_visibility([row], subtree=True))
        menu.addSeparator()
        menu.addAction("fly to this node",
                       lambda: self.request_focus([row], reason="menu"))
        if self.selected_rows():
            menu.addAction("fly to the selection", lambda: self.fly_selection("menu"))
        menu.addAction("locate this row", lambda: self.focus_row(row, reason="menu"))
        menu.addSeparator()
        # The guard rail as a list of numbers, which is what makes "select the subtree"
        # something a user can decide instead of discover.
        profile = self._model.subtree_levels(row, self._max_select)
        for level, count in profile[1:]:
            label = "select level {0} ({1} node{2})".format(
                level, count, "" if count == 1 else "s")
            if count > self._max_select:
                label += " - over the ceiling of {0}".format(self._max_select)
            action = menu.addAction(label)
            action.setEnabled(count > 0)
            action.triggered.connect(
                lambda _checked=False, target=row, at_level=level:
                self.select_subtree(target, at_level))
        if profile:
            menu.addAction("select subtree (best level)",
                           lambda: self.select_subtree(row))
        menu.addSeparator()
        menu.addAction("copy node id", lambda: self._copy_node(node))
        return menu

    def context_menu(self, row: int, at) -> QMenu:
        """Build and show the row menu at ``at`` (the interactive half)."""
        menu = self.build_context_menu(row)
        menu.exec(at)
        return menu

    def contextMenuEvent(self, event) -> None:  # noqa: N802 - Qt naming
        row = self._model.row_of_index(self.indexAt(self._event_point(event)))
        if row >= 0 and not self.selectionModel().isSelected(
                self._model.index_for_row(row)):
            self.set_selected_rows([row])
        self.context_menu(row, event.globalPos())

    def _copy_node(self, node: int) -> None:
        app = QApplication.instance()
        if app is not None:
            app.clipboard().setText(str(node))
            self.status_message.emit("copied node id {0}".format(node))

    def stats(self) -> Dict[str, Any]:
        """Model plus view state, for the status line, the tests and the acceptance run."""
        out = dict(self._model.stats())
        out.update({
            "selected": self.selected_nodes(),
            "selected_count": len(self.selected_rows()),
            "open_nodes": len(self._open_nodes),
            "max_select": self._max_select,
            "font_px": self.pixel_size(),
            "visibility_note": self._visibility_note,
        })
        return out


# ---------------------------------------------------------------------------
# tab
# ---------------------------------------------------------------------------

class HierarchyOutlineTab(QWidget):
    """The dock content: a toolbar, the tree, and nothing else.

    Ruling 10.35 retires the representation picker side panel along with the graph, so this
    tab no longer splits itself against a second widget: the row carries the representation
    badge and the badge opens the menu, which is the same information one click deep and
    does not need a panel that follows the selection around.
    """

    selection_changed = Signal(list)
    focus_requested = Signal(dict)
    visibility_changed = Signal(dict)
    draw_list_changed = Signal(dict)
    node_activated = Signal(int)
    #: Why a button, a refusal or a degraded bundle needs a line in the status bar: the view
    #: already has this signal, and the window only ever listens to the tab.
    status_message = Signal(str)

    def __init__(self, controller: Any = None,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("hierarchyOutlineTab")
        self._controller = controller
        self._first_refresh = True
        self._last_note = ""
        self._last_bounds: Optional[Tuple[List[float], List[float]]] = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        bar = QWidget(self)
        bar.setObjectName("hierarchyToolbar")
        bar_layout = QVBoxLayout(bar)
        bar_layout.setContentsMargins(theme.SPACING, theme.SPACING,
                                     theme.SPACING, theme.SPACING)
        bar_layout.setSpacing(theme.SPACING)

        search_row = QHBoxLayout()
        search_row.setSpacing(theme.SPACING)
        self.search = QLineEdit(bar)
        self.search.setObjectName("hierarchySearch")
        self.search.setPlaceholderText("search: node, kind or material")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._on_search)
        self.search.returnPressed.connect(self._on_search_enter)
        search_row.addWidget(self.search, 1)
        self.mode_button = QPushButton("filter", bar)
        self.mode_button.setObjectName("hierarchyMode")
        self.mode_button.setCheckable(True)
        self.mode_button.setToolTip(
            "filter: hide what does not match.  locate: keep the tree and walk matches")
        self.mode_button.toggled.connect(self._on_mode)
        search_row.addWidget(self.mode_button)
        self.next_button = QPushButton("next", bar)
        self.next_button.setObjectName("hierarchyNext")
        self.next_button.setToolTip("jump to the next match (locate mode walks them)")
        self.next_button.clicked.connect(lambda: self.view.locate_next(False))
        search_row.addWidget(self.next_button)
        bar_layout.addLayout(search_row)

        action_row = QHBoxLayout()
        action_row.setSpacing(theme.SPACING)
        # Short words on the buttons, full sentences in the tooltips.  A themed QPushButton
        # cannot shrink below its text plus the sheet's padding, so the labels are the dock's
        # minimum width: this row (74+86+98+98+115 plus spacing and margins) is what sets the
        # tab's 507 px floor, against the 200 px the retired graph tab demanded from a hard
        # setMinimumWidth with no toolbar at all.  Measured on this PySide6 with the sheet
        # already applied, which is the order atreeviewer/app.py uses (a tab built before
        # apply_theme keeps 452 px and never recomputes it); breakdown in
        # cache/p17_outline_width.log.  The window-level check is the 1280 assertion in
        # tests/test_ui_docks.py.
        self.expand_button = self._button("open", "open every branch", bar)
        self.expand_button.clicked.connect(lambda: self._count(self.view.expand_all()))
        self.collapse_button = self._button("close", "close every branch", bar)
        self.collapse_button.clicked.connect(lambda: self._count(self.view.collapse_all()))
        self.depth_button = self._button(
            "%d deep" % EXPAND_DEPTH,
            "open the tree to %d levels, the default view" % EXPAND_DEPTH, bar)
        self.depth_button.clicked.connect(lambda: self._count(self.view.expand_depth(EXPAND_DEPTH)))
        self.locate_button = self._button("locate",
                                         "scroll to the selection and fly there", bar)
        self.locate_button.clicked.connect(self._on_locate)
        self.hide_button = self._button("hide", "hide the selected nodes", bar)
        self.hide_button.clicked.connect(lambda: self._toggle(False, False))
        self.hide_sub_button = self._button("sub hide", "hide the selected nodes and their "
                                            "branches", bar)
        self.hide_sub_button.clicked.connect(lambda: self._toggle(False, True))
        self.show_button = self._button("show", "show the selected nodes", bar)
        self.show_button.clicked.connect(lambda: self._toggle(True, False))
        self.show_all_button = self._button("show all", "show every node again", bar)
        self.show_all_button.clicked.connect(lambda: self._publish(self.view.show_everything()))
        self.ceiling = QSpinBox(bar)
        self.ceiling.setObjectName("hierarchyCeiling")
        self.ceiling.setRange(1, 4096)
        self.ceiling.setValue(MAX_SELECT_DEFAULT)
        self.ceiling.setToolTip(
            "cap: how many rows one subtree selection may hold (ruling 10.35)")
        self.ceiling.valueChanged.connect(self._on_ceiling)
        # Two rows of buttons instead of one: the widest row sets the dock's minimum
        # width, and a single row of nine would put it past what a 1280 window can hand
        # out, so the layout pass would fight the viewport for it.
        action_row.addWidget(self.expand_button)
        action_row.addWidget(self.collapse_button)
        action_row.addWidget(self.depth_button)
        action_row.addWidget(self.locate_button)
        action_row.addWidget(self.ceiling)
        action_row.addStretch(1)
        bar_layout.addLayout(action_row)

        vis_row = QHBoxLayout()
        vis_row.setSpacing(theme.SPACING)
        vis_row.addWidget(self.hide_button)
        vis_row.addWidget(self.hide_sub_button)
        vis_row.addWidget(self.show_button)
        vis_row.addWidget(self.show_all_button)
        self.counts = QLabel("no asset", bar)
        self.counts.setObjectName("hierarchyCounts")
        self.counts.setProperty("role", "stat")
        # ``Ignored`` so the readout is the one thing that gives way in a narrow dock: the
        # buttons keep their width, the line clips, and the full text stays in the tooltip.
        self.counts.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.counts.setMinimumWidth(0)
        vis_row.addWidget(self.counts, 1)
        bar_layout.addLayout(vis_row)

        root.addWidget(bar)
        self.view = HierarchyOutline(controller, self)
        root.addWidget(self.view, 1)

        self.view.selection_changed.connect(self._forward_selection)
        self.view.focus_requested.connect(self._forward_focus)
        self.view.visibility_changed.connect(self._forward_visibility)
        self.view.draw_list_changed.connect(self.draw_list_changed)
        self.view.status_message.connect(self.status_message)
        self.view.search_requested.connect(self.search.setFocus)
        self.refresh()

    # ------------------------------------------------------------------ build
    def _button(self, text: str, tip: str, parent: QWidget) -> QPushButton:
        button = QPushButton(text, parent)
        button.setToolTip(tip)
        button.setProperty("role", "outline")
        return button

    # ------------------------------------------------------------------ wiring
    def set_controller(self, controller: Any) -> None:
        self._controller = controller
        self.view.set_controller(controller)

    def refresh(self) -> Dict[str, Any]:
        """Rebuild rows from the session, then say what the tree actually is."""
        stats = self.view.refresh()
        if self._first_refresh:
            self._first_refresh = False
            if stats.get("rows"):
                self.view.default_expansion()
                stats = dict(self.view.stats())
        self._update_counts(stats)
        self._set_visibility_enabled(not self.view.visibility_note())
        return stats

    # ``rebuild`` is the name the window already calls on a loaded asset.
    def rebuild(self) -> Dict[str, Any]:
        return self.refresh()

    def reannounce(self) -> str:
        """Put the bundle note on the status line again, for a shell that connected late.

        :meth:`refresh` runs inside :meth:`__init__`, before :class:`MainWindow` has had a
        chance to connect :attr:`status_message`, so the one note the outliner owes the user
        for a degraded bundle read would be reported to nobody.  This costs a stats call and
        says the sentence once more, now where somebody listens.
        """
        stats = self.view.stats()
        note = str(stats.get("note") or "")
        if note:
            self._last_note = ""
            self._update_counts(stats)
        return note

    def _set_visibility_enabled(self, enabled: bool) -> None:
        for button in (self.hide_button, self.hide_sub_button, self.show_button,
                       self.show_all_button):
            button.setEnabled(enabled)
            button.setToolTip(("hide or show nodes, the controller owns the answer"
                               if enabled else self.view.visibility_note()))
        if not enabled:
            self.status_message.emit(self.view.visibility_note())

    def _on_search(self, text: str) -> None:
        stats = self.view.set_filter(text, self._mode())
        self._update_counts(stats)
        if text.strip() and stats.get("matches"):
            self.view.locate_next(False, fly=False)

    def _on_search_enter(self) -> None:
        if self.mode_button.isChecked():
            self.view.locate_next(False)
            return
        matches = self.view.model.matches()
        if len(matches) == 1:
            self.view.set_selected_rows([matches[0]])
            self.view.request_focus(matches, reason="search")

    def _mode(self) -> str:
        return MODE_LOCATE if self.mode_button.isChecked() else MODE_FILTER

    def _on_mode(self, checked: bool) -> None:
        self.mode_button.setText(MODE_LOCATE if checked else MODE_FILTER)
        self.next_button.setText("next" if checked else "find")
        stats = self.view.set_filter(self.search.text(), self._mode())
        self._update_counts(stats)

    def _on_locate(self) -> None:
        rows = self.view.selected_rows()
        if not rows:
            self.status_message.emit("locate: nothing is selected")
            return
        self.view.focus_row(rows[0], fly=True, reason="locate")

    def _on_ceiling(self, value: int) -> None:
        self.view.set_max_select(value)
        self._update_counts(self.view.stats())

    def _toggle(self, show: bool, subtree: bool) -> None:
        rows = self.view.selected_rows()
        if not rows and self.view.current_row() >= 0:
            rows = [self.view.current_row()]
        payload = self.view.toggle_visibility(rows, subtree=subtree, show=show)
        self._publish(payload)

    def _count(self, opened: int) -> None:
        self._update_counts(self.view.stats())
        self.status_message.emit("outline: {0} branches open".format(opened))

    def _publish(self, payload: Any) -> None:
        if isinstance(payload, dict) and payload.get("refusal"):
            self.status_message.emit(str(payload["refusal"]))
        self._update_counts(self.view.stats())

    def _update_counts(self, stats: Dict[str, Any]) -> None:
        stats = stats if isinstance(stats, dict) else {}
        get = stats.get
        # One short line, because the label sits in a dock that can be half this width and a
        # wrapped stat line reads as a bug.  The full picture is the tooltip.
        self.counts.setText("{rows} rows | {visible} shown | sel {sel} | hid {dim} "
                            "| max {max_}".format(
                                rows=get("rows", 0), visible=get("visible", 0),
                                sel=get("selected_count", 0), dim=get("dim", 0),
                                max_=get("max_select", MAX_SELECT_DEFAULT)))
        detail = [
            "rows {rows}, {visible} reachable under the filter, {dim} hidden".format(**{
                k: get(k, 0) for k in ("rows", "visible", "dim")}),
            "source: {0}".format(get("source", "none")),
            "depth {0}, {1} roots, {2} branches open".format(
                get("max_depth", 0), get("roots", 0), get("open_nodes", 0)),
            "selection {0} node(s), ceiling {1} rows".format(
                get("selected_count", 0), get("max_select", MAX_SELECT_DEFAULT)),
            "text {0} px".format(get("font_px", theme.FONT_SIZE)),
        ]
        note = str(get("note") or "")
        if note:
            detail.append(note)
        self.counts.setToolTip("\n".join(detail))
        if note and note != self._last_note:
            # A degraded bundle is worth one line, not one line per click: this method runs
            # on every selection change as well, and the same sentence repeated in the status
            # log reads like a fault that keeps happening.
            self._last_note = note
            self.status_message.emit("hierarchy: {0}".format(note))

    # -------------------------------------------------------------- forwarding
    def _forward_selection(self, nodes: List[int]) -> None:
        # The readout carries the selection count, and a programmatic selection (the window
        # selecting a root after a load) reaches the user through this path only.
        self._update_counts(self.view.stats())
        self.selection_changed.emit(list(nodes))

    def _forward_focus(self, payload: Dict[str, Any]) -> None:
        bounds = payload.get("bounds") if isinstance(payload, dict) else None
        if bounds:
            self._last_bounds = ([float(v) for v in bounds[0]],
                                 [float(v) for v in bounds[1]])
            node = (payload.get("nodes") or [None])[0]
            if node is not None:
                self.node_activated.emit(int(node))
        else:
            self.status_message.emit(str(payload.get("note") or "no bounds to fly to"))
        self.focus_requested.emit(payload if isinstance(payload, dict) else {})

    def _forward_visibility(self, payload: Dict[str, Any]) -> None:
        self._update_counts(self.view.stats())
        self.visibility_changed.emit(payload if isinstance(payload, dict) else {})

    # ------------------------------------------------------------------- doors
    def selected_nodes(self) -> List[int]:
        return self.view.selected_nodes()

    def set_selected_nodes(self, nodes: Sequence[int]) -> List[int]:
        return self.view.set_selected_nodes(nodes)

    def last_bounds(self) -> Optional[Tuple[List[float], List[float]]]:
        return self._last_bounds

    def render_items(self) -> List[Tuple[int, int, str]]:
        """The draw list, straight from the session (the retired picker's old job)."""
        items, note = render_triples(self._controller)
        if note:
            self.status_message.emit("render items: {0}".format(note))
        return items

    def scene_stats(self) -> Dict[str, Any]:
        return self.view.stats()

    def dispose(self) -> None:
        """Drop the model's rows; the controller keeps the session's own state."""
        self._model_clear()

    def _model_clear(self) -> None:
        self.view.model.set_bundle(None, [], [])
