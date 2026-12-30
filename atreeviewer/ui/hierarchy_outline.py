"""Hierarchy outliner: the replacement for the node graph tab (CONTRACT.md 10.32, 10.36).

Ruling 4 of 10.32 removes the graph view outright rather than hiding it behind a switch:
the tab is an outliner now, a ``QTreeView`` whose rows Qt virtualizes for us.  Everything
in this file exists to satisfy that ruling with numbers instead of intentions, so the
constants are documented with the measurement they came from and the degraded paths
report themselves instead of quietly getting slower.

Why the graph lost (phase 15, ``cache/phase15_merged_selftest.json``)
    One ``QGraphicsRectItem`` plus two ``QGraphicsSimpleTextItem`` per node -- three scene
    items and a ``node_info`` round trip per tree row -- and the layout pass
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
    numpy (no module under ``atreeviewer/ui`` does at module scope, so the bundle is
    converted at the boundary instead) and nothing here owns the draw set: the
    controller does, through the doors in :mod:`atreeviewer.ui.facade`, because a
    row's toggle glyph has to agree with
    the frame from one answer and not from a copy the view keeps of the last one it saw.

What the rows carry (ruling 10.42)
    Fold triangle, draw toggle, ``#<node> <role>`` and the subtree node count.  That is the
    whole row.  Everything else the old row showed -- the material tag, the representation
    badge, the triangle and voxel counts -- moved to the tooltip and the context menu, which
    is where a person looks for it when they have already found the row.  The ruling is
    "reduce information rather than add it": a row that needs six columns to be readable is
    a table, and a tree you are scanning for one branch is not.

    ``PackedNode`` has no name column (docs/FORMAT.md section 2), so no readable node name
    can be added here; the audit's suggestion to label rows with material names was
    withdrawn by the same ruling, which forbids adding text rather than removing it.
    MATERIAL_W and BADGE_W are gone as columns for that reason, not because the data is
    missing -- it is all still in the bundle and still in the tooltip.

Interaction, as the user answered it in 10.42
    Click / Ctrl / Shift select rows the way every Qt view does, and selecting changes
    nothing on the frame.  Drawing is the row's toggle glyph: one click draws that node,
    Alt plus the click draws its whole branch.  Double click expands and collapses the row,
    which is what every other tree in this application does.  None of these gestures starts a
    drag: a press the view answers for itself is held until the button comes up, or Qt's rubber
    band would anchor on the previous click *it* handled and pick up the rows in between.
    Alt+click and Ctrl+Insert on the body still select one *mip band* of the subtree under
    :data:`MAX_SELECT_DEFAULT` -- equal distance to the leaves, not equal distance below the
    clicked row, so the answer is a property of the branch rather than of where the cursor
    landed (ruling 10.43).  A subtree pick over a 2367 node asset must not be an act of faith,
    so the context menu lists every band with its count.  The camera flies only when asked
    (Enter, the Locate action, or the context menu).
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

from PySide6.QtCore import (
    QModelIndex, QAbstractItemModel, QItemSelection, QItemSelectionModel, QRect, QSize,
    Qt, Signal,
)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QHBoxLayout, QLabel, QLineEdit, QMenu,
    QPushButton, QSizePolicy, QStyle, QToolButton, QStyledItemDelegate, QTreeView,
    QVBoxLayout, QWidget,
)

from . import icons, theme
from .facade import (
    can_control_draw, choose_representation, clear_drawn_nodes, controller_target,
    draw_all_nodes, draw_nodes, drawn_node_ids, draw_state, hierarchy_bundle,
    lod_index_of, mips_agree, derived_mips, render_triples, representation_items,
    toggle_drawn_nodes, undraw_nodes,
)

# ---------------------------------------------------------------------------
# layout constants
# ---------------------------------------------------------------------------

#: Pixels one depth level costs.  Twelve is the narrowest indent that still leaves the
#: fold triangle its own :data:`BRANCH_W` wide box without colliding with the level above.
INDENT_W = 12
#: Width of the fold triangle box (and of its hit area).
BRANCH_W = 16
#: Room between the two left hand controls.  They were the same width and touched, which is
#: why a click on one read as a click on the other; a gap makes them two targets, not one
#: wide one.
GLYPH_GAP = 6
#: Width of the draw toggle box.
EYE_W = 18
#: Smallest room the name column may be squeezed to before the count is dropped.
NAME_MIN_W = 72
#: Width of the subtree count, the only right hand zone ruling 10.42 leaves.  ``n2367`` is
#: the widest string the shipped assets produce, and a zone sized to it never elides, which
#: is the difference between a column and a truncation artifact.
COUNT_W = 46
#: Characters kept of a material slot name by :func:`_material_tail`, for the tooltip.
MATERIAL_LABEL_W = 18
#: Gap between two adjacent zones, and between a zone and the row edge.
ZONE_GAP = 6
EDGE_PAD = 4
#: Vertical padding inside a row, on top of the font height.
ROW_PAD = 3
#: Deepest mip a selection walk will name (ruling 10.43).  Measured with
#: ``py tools/_mip_scan.py`` on the shipped assets: ``PackedNode.mip_level`` equals the
#: height derived from the child links on every node of all four files (2367/2367,
#: 1579/1579, 1240/1240, 296/296), and the deepest tree is tier A at mip 11, so the
#: four trees span 9 to 12 bands.  32 clears the real maximum by about twice and still bounds
#: a malformed tree, which is all this constant is for.  The count is a band ceiling, not
#: a ladder ceiling: the most voxel levels any single node owns is 7 (8 rows in the
#: representation chooser once its mesh is appended), which is a different axis.
MAX_MIPS = 32

# ---------------------------------------------------------------------------
# behaviour constants
# ---------------------------------------------------------------------------

#: How many rows a subtree selection may hold by default (ruling 10.36).  The user asked
#: for an explicit ceiling with a default of 256 rather than an invisible one.
MAX_SELECT_DEFAULT = 256
#: Levels the tree is opened to on a fresh asset: the ruling's "default expansion two
#: levels deep", i.e. rows at depth 0 and 1 are expanded so depth 2 is visible.
EXPAND_DEPTH = 2
#: How many hits a search unfolds the ancestors of. Opening every ancestor of a broad filter
#: can open the whole tree in one keystroke, so the unfold is bounded the way the selection
#: is -- and the bound is reported in :meth:`OutlineView.set_filter` instead of leaving the
#: later hits folded with nothing saying why.
FILTER_UNFOLD_LIMIT = 200
#: Font size bounds for Ctrl+wheel.  The theme's size is the middle of the range, and the
#: bounds keep a scrolled-off value from making :data:`COUNT_W` too narrow for its text.
FONT_MIN_PX = 9
FONT_MAX_PX = 22
#: The two search modes.  ``FILTER`` hides what does not match; ``LOCATE`` keeps the tree
#: and walks the matches, which is what a user wants while still orienting themselves.
MODE_FILTER = "filter"
MODE_LOCATE = "locate"
#: Cap presets for the overflow menu.  :data:`MAX_SELECT_DEFAULT` is the ruling's number;
#: the rest are there so the control is a choice rather than a spin box that costs a row.
CAP_PRESETS = (64, MAX_SELECT_DEFAULT, 1024, 4096)
#: The entry the representation chooser takes in the row's menu.  A submenu added without a
#: title is an empty row in the parent, which reads as a broken menu rather than as a choice.
#: Title Cased like every other label the user reads (item 2 of the label ruling); the value
#: the shell and the tests route on is the representation id, carried in ``QAction.setData``.
REPRESENTATION_MENU_TITLE = "Representation"


def label(text: str) -> str:
    """The Title Case form of a label this module shows a person.

    One call site per string and one rule in :func:`atreeviewer.ui.theme.title_case`, so the
    capitalization can change in a sentence rather than in forty menu entries.  Nothing here
    renames a value: mip numbers, representation ids, cap numbers and mode names are handed to the
    wiring separately, which is why ``filter``/``locate`` stay lower case in the model.
    """
    return theme.title_case(text)


def _representation_route(rep: Any, representation_index: int) -> Any:
    """The reference one menu entry is routed on: its label, which no number can be confused with.

    A representation can be addressed two numeric ways and they are not the same thing: the
    *slot* is its place in the list the session returned, the *id* is its place in the representation
    table.  ``pick`` reads a bare integer as a slot, because that is what
    :mod:`atreeviewer.cli.protocol` documents and what a person typing ``pick 2 3`` means, while this
    panel, :meth:`OutlineModel.representation_ref` and the projection's ``rep_index`` all speak ids --
    and on a v5 ladder the voxel span starts at the table's low rows while the mesh row is appended
    last and shared across the part's leaves, so slot and id part ways on every entry.  Measured on
    the shipped trees, tier C leaf 20 answers a different row for all 6 of its entries
    (voxel rows 7, 8, 9, 10, 11 then the shared mesh row 6).

    The label is the one reference both shipped sessions resolve before they read a number -- the
    controller matches it first and so does :meth:`atreeviewer.ui.facade.FakeController.choose`, the
    stand-in the UI suite drives -- and it is already a documented pick argument
    (``docs/CONTRACT.md`` 528), frozen unique and ASCII by :class:`atreeviewer.core.model.RepresentationId`
    and checked for uniqueness by the format suite.  A row that states no usable label keeps the old
    bare id rather than turning a working click into a refusal; the explicit channels are still there
    for a caller that wants them (:func:`atreeviewer.cli.controller._explicit_reference`).
    """
    if isinstance(rep, dict):
        stated_label = str(rep.get("label") or "").strip()
        if stated_label and not stated_label.lstrip("-").isdigit():
            return stated_label
    return int(representation_index)


def _is_mesh(rep: Any) -> bool:
    """Whether one representation row is the exact mesh rather than a voxel level."""
    return isinstance(rep, dict) and str(rep.get("kind") or "") == "mesh"


def _ladder_sort_key(pair):
    """Menu order for one ``(position, representation)`` pair: the mesh first, then LOD 0.

    The mesh is the exact geometry rather than a level of the ladder, so it leads the list
    instead of being read as its coarsest rung.  The slot comes from
    :func:`~atreeviewer.ui.facade.lod_index_of`, i.e. from the row's ``lod_error``, and never
    from the position the session happened to list it at.  Under the v5 stored order the two
    answers coincide -- rulings C and D make ``representations`` come back LOD 0 (finest) first
    with the mesh appended last -- so this key moves the mesh to the front of a list the reader
    built the other way round.  Rows with no slot and no mesh kind, which means anything the
    session refused to number, sort after every LOD and keep their relative order, because
    ``sorted`` is stable and the position is in the key.
    """
    position, rep = pair
    slot = lod_index_of(rep)
    if slot is not None:
        return (1, slot, position)
    return (0, 0, position) if _is_mesh(rep) else (2, 0, position)


#: Roles the delegate reads.  DisplayRole and ToolTipRole stay real so a test, an
#: accessibility client and a screen reader all get the row's text without painting.
NODE_ROLE = Qt.UserRole + 1
ROW_ROLE = Qt.UserRole + 2
DEPTH_ROLE = Qt.UserRole + 3
DRAWN_ROLE = Qt.UserRole + 4
COUNT_ROLE = Qt.UserRole + 6

_EMPTY_INDEX = QModelIndex()


def row_zones(rect, depth: int) -> Dict[str, Any]:
    """The named rectangles of one row, as painted and as hit tested (one source).

    Returns ``{"branch", "eye", "name", "count"}`` of :class:`QRect`.  The delegate paints
    from this and the view hit tests against it, so the triangle cannot move away from where
    its click lands.

    Ruling 10.42 leaves one right hand zone.  The three the old row carried could not all
    survive a 696 px dock (``cache/p17_outline_width.log``: at a 150 px row the name
    collapsed to 14 px even with :data:`NAME_MIN_W` declared, because three fixed zones are
    not negotiable), so the row now gives up the count before it gives up the name -- which
    is the order a person scanning for a branch would pick too.  The exact form of that
    sentence: the count is on the row if and only if the rect is at least
    :func:`row_minimum` for its depth.
    """
    top = rect.top()
    height = rect.height()
    left = rect.left() + EDGE_PAD + max(0, int(depth)) * INDENT_W
    right = rect.right() - EDGE_PAD
    branch = _zone(left, top, BRANCH_W, height)
    eye = _zone(left + BRANCH_W + GLYPH_GAP, top, EYE_W, height)
    name_left = eye.right() + 1 + ZONE_GAP
    count = _zone(right - COUNT_W + 1, top, COUNT_W, height)
    # The gap belongs to the name as much as the count does, so it is paid for before the
    # comparison.  Without it a row between ``row_minimum(depth) - 6`` and
    # ``row_minimum(depth)`` kept a whole count while the name was already elided inside its
    # own floor, which is the opposite of the promise this function exists to make.
    if name_left + NAME_MIN_W + ZONE_GAP > count.left():
        count = _zone(0, 0, 0, 0)
    name = _zone(name_left, top,
                 max(0, (count.left() if count.width() else right) - ZONE_GAP - name_left),
                 height)
    return {"branch": branch, "eye": eye, "name": name, "count": count}


def row_minimum(depth: int) -> int:
    """The narrowest row that still keeps both glyphs and :data:`NAME_MIN_W` of name.

    The dock's minimum width used to be the toolbar's, and the toolbar was three rows of
    buttons; this is the number the tree itself asks for, so the two can be compared instead
    of assumed.
    """
    left = EDGE_PAD + max(0, int(depth)) * INDENT_W
    return left + BRANCH_W + GLYPH_GAP + EYE_W + ZONE_GAP + NAME_MIN_W + ZONE_GAP + COUNT_W + EDGE_PAD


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
    flat list is what keeps a 2367 node tree out of per node Python objects.  Index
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
        self._mip: List[int] = []
        self._mip_from_column = False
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
        self._stripe: List[int] = []
        self._drawn: set = set()
        self._filter = ""
        self._mode = MODE_FILTER
        self._matches: List[int] = []

    # ------------------------------------------------------------------ bundle
    def set_bundle(self, bundle: Optional[Dict[str, Any]],
                   drawn: Optional[Sequence[int]] = None) -> int:
        """Adopt a bundle and the session's draw set.  Returns the row count.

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
        # The bundle's mip column when it describes this tree, the same heights the facade
        # would have derived when it does not.  A short or out-of-range column is the failure
        # ruling 10.43 is about: it would fold the whole tree onto one band and every count
        # in the menu would be a lie, so the tree wins.
        given = [int(v) for v in (bundle.get("mip") or [])]
        if (len(given) == self.rows and max(given, default=0) <= MAX_MIPS
                and mips_agree(given, self.rows, self._all_children)):
            self._mip = given
            self._mip_from_column = str(bundle.get("mip_source") or "column") == "column"
        else:
            self._mip = derived_mips(self.rows, self._all_children)
            self._mip_from_column = False
        self._pos = [0] * self.rows
        self._compose_text(bundle)
        self.set_drawn(drawn, rescan=False)
        self._apply_filter()
        self.endResetModel()
        return self.rows

    def _compose_text(self, bundle: Dict[str, Any]) -> None:
        """Name, subtree count, tooltip and haystack per row.

        ``PackedNode`` carries no name column (docs/FORMAT.md section 2), so a row's name
        is its identity -- ``#<node>`` plus what it is -- and ruling 10.42 stops there: no
        readable text is invented for a node the format cannot name.

        The row keeps the subtree count and nothing else of the old detail column.  It is the
        one number that changes what a click should cost, because it says how much hangs under
        the row before the user asks the tree for it.  The triangle and voxel counts stay in the
        tooltip, where ``t`` for this node's own mesh and ``t`` for its subtree can be written
        out instead of sharing one letter in a 96 px box.
        """
        rows = self.rows
        kinds = list(bundle.get("rep_kind") or [])
        representations = [int(v) for v in (bundle.get("rep_index") or [])]
        counts = [int(v) for v in (bundle.get("reps_own") or [])]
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
            representation_index = representations[row] if row < len(representations) else -1
            own = counts[row] if row < len(counts) else None
            parent = self._parent[row]
            if parent < 0 or parent >= rows:
                role = "root"
            elif self._leaf[row]:
                role = "leaf"
            else:
                role = "branch"
            name = "#{0} {1}".format(node, role)
            if kind == "voxel":
                badge = "vox {0}".format(representation_index)
            elif kind == "mesh":
                badge = "mesh {0}".format(representation_index)
            elif own:
                badge = "{0} rep".format(own)
            elif own is None:
                # A reader that answers no representation column at all is not a node with
                # no representations: "none" would be the asset's answer, and this is only
                # the viewer's silence.
                badge = "rep ?"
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
            tri = tris[row] if row < len(tris) else None
            deep = deep_tris[row] if row < len(deep_tris) else None
            brick = vox[row] if row < len(vox) else None
            detail = "n{0}".format(self._size[row])
            lo = lows[row] if row < len(lows) else []
            hi = highs[row] if row < len(highs) else []
            tip = [
                "node {0}  {1}  depth {2}  mip {3}".format(
                    node, role, self._depth[row], self._mip[row]),
                "parent {0}  children {1}  subtree {2} nodes".format(
                    self._node[self._parent[row]] if 0 <= self._parent[row] < rows else "-",
                    len(self._all_children[row]), self._size[row]),
                "representation {0}  representation {1}  {2} owned".format(
                    kind or "unknown", representation_index, _count_or_missing(own)),
                "material {0}{1}".format(
                    names[material] if 0 <= material < len(names) else "not reported",
                    "  ({0} ranges)".format(mat_counts[row])
                    if row < len(mat_counts) and mat_counts[row] > 1 else ""),
                # ``triangles_subtree`` is an optional column of the projection, so a plain
                # reader prints this line for every row.  A zero there would say the node
                # covers no geometry, which is a claim about the asset the viewer has no
                # right to make.  The old ``deep or tri`` also hid it, and turned a real
                # subtree count into the own count whenever the two happened to differ.
                "triangles {0} own, {1} in subtree  voxels {2} own".format(
                    _count_or_missing(tri), _count_or_missing(deep),
                    _count_or_missing(brick)),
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

    # --------------------------------------------------------------- draw set
    def set_drawn(self, drawn: Optional[Sequence[int]], rescan: bool = True) -> int:
        """Store which nodes the session is drawing.  Returns rows repainted.

        There is no cascade to compute and no derived set to reconcile: what the controller
        lists is what the rows show.  The old view kept a second copy of the hide rule so it
        could grey a child of a hidden parent, and the two answers drifted apart on reload;
        ruling 10.42 removes the rule rather than the drift.
        """
        wanted = set(int(v) for v in (drawn or ()))
        previous = set(self._drawn)
        self._drawn = set(r for r in range(self.rows) if self._node[r] in wanted)
        if not rescan:
            return 0
        return self._notify_drawn(previous)

    def _notify_drawn(self, previous: set) -> int:
        """Tell the view which rows changed flags, so it drops stale paints.

        Only rows whose answer actually moved are emitted: after a single toggle that is one
        row, not the tree, and a full reset here would throw the user's selection and scroll
        position away on every click.
        """
        touched = 0
        for row in sorted(self._drawn ^ previous):
            if not 0 <= row < self.rows:
                continue
            index = self.index_for_row(row)
            if not index.isValid():
                continue
            self.dataChanged.emit(index, index)
            touched += 1
        return touched

    def is_drawn(self, row: int) -> bool:
        """Whether the frame holds this row's node, which is all the toggle glyph shows."""
        return 0 <= row < self.rows and row in self._drawn

    def drawn_rows(self) -> List[int]:
        return sorted(self._drawn)

    def stripe(self, row: int) -> int:
        """0 or 1: the band this row paints, counted down the visible list.

        The old paint keyed the band on *depth*, so a whole column of siblings at level 3
        shared one shade and the stripe said nothing about where you had read to.  Counting
        visible rows restores what a zebra band is for, and it costs one walk at filter time
        instead of one comparison per paint.
        """
        return self._stripe[row] if 0 <= row < len(self._stripe) else 0

    def subtree_size_of(self, row: int) -> int:
        """How many nodes hang under ``row``, from the bundle's own rollup."""
        if not 0 <= row < self.rows:
            return 0
        return int(self._size[row])

    def set_row_representation(self, row: int, kind: Any, representation_index: Any) -> bool:
        """Re-badge one row after the controller accepted a representation.

        The bundle is a snapshot, so the chosen representation has to be written back into it or
        the row keeps claiming the old answer until the next full reload.  Rewriting the
        two list entries and emitting :attr:`dataChanged` is the whole update: no reset,
        because a reset would drop the user's expansion and scroll position for one badge.

        Nothing is written until the answer is known to be usable.  The kind used to land in the
        bundle before the representation was parsed, so a reply that carried a kind but no parsable
        representation returned ``False`` -- "the session did not take this" -- while leaving the row
        claiming the new kind with the old representation, which is a badge that describes no
        representation the controller has.  A missing representation now means "keep the one on the row",
        and the return value only reports what was actually applied.
        """
        if not 0 <= row < self.rows:
            return False
        kinds = self._bundle.get("rep_kind")
        representations = self._bundle.get("rep_index")
        kinds = kinds if isinstance(kinds, list) and row < len(kinds) else None
        representations = representations if isinstance(representations, list) and row < len(representations) else None
        if kinds is None and representations is None:
            return False
        value: Optional[int] = None
        if representations is not None:
            try:
                value = int(representation_index)
            except (TypeError, ValueError):
                value = None
        if kind is None and value is None:
            return False
        if kinds is not None and kind:
            kinds[row] = str(kind)
        if representations is not None and value is not None:
            representations[row] = value
        self._compose_text(self._bundle)
        index = self.index_for_row(row)
        if index.isValid():
            self.dataChanged.emit(index, index)
        return True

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
        self._compose_stripes()

    def _compose_stripes(self) -> None:
        """Number the rows in screen order so the band alternates down the list.

        Walks the same tree :meth:`visible_rows` walks, one step earlier, because the
        children lists were just rebuilt.  Folded rows still get a number; the band is about
        scanning the column, not about which rows happen to be open right now.
        """
        self._stripe = [0] * self.rows
        order = 0
        stack = [list(reversed(self._roots))]
        while stack:
            kids = stack[-1]
            if not kids:
                stack.pop()
                continue
            row = kids.pop()
            self._stripe[row] = order % 2
            order += 1
            stack.append(list(reversed(self._children[row])))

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
                if self._depth[r] < int(depth) and self.children_of(r)]

    def max_depth(self) -> int:
        return max(self._depth) if self._depth else 0

    # ------------------------------------------------------- subtree selection
    def mip_at(self, row: int) -> int:
        """The row's mip: 0 at a leaf, one more than its deepest child above it.

        Ruling 10.43 selects on this instead of on the distance below a clicked row.  A mip is
        a property of the node, so "the same layer" names the same nodes whoever asked, and it
        is the layer the viewport's debug overlay labels ``m<n>``.

        Do not read it as an LOD number.  A mip counts up the *tree* (0 = the deepest, most
        detailed nodes); a representation's ``lod_index`` counts up one node's *ladder*
        (0 = that node's finest voxel level).  Both now agree that zero is the fine end,
        which is the whole of proposed ruling 10.79's UI consequence, and both are measured:
        ``PackedNode.mip_level`` matches the child-link height on all 2367 nodes of tier A,
        while the ladder of the same node peaks at 7 voxel levels.  Two different axes, so
        :data:`MAX_MIPS` bounds only this one.
        """
        return int(self._mip[row]) if 0 <= row < len(self._mip) else 0

    def mip_band(self, row: int, mip: int) -> List[int]:
        """The rows of ``row``'s subtree that share one mip.

        Pre-order makes a subtree the contiguous range ``[row, row + size)``, so a band is one
        filtered scan instead of a level-by-level walk, and it stays correct however lopsided
        the tree is -- which is the whole reason for switching.
        """
        if not 0 <= row < self.rows:
            return []
        want = int(mip)
        stop = min(self.rows, row + int(self._size[row]))
        return [r for r in range(row, stop) if self._mip[r] == want]

    def subtree_mips(self, row: int) -> List[Tuple[int, int]]:
        """``[(mip, count)]`` for every band in ``row``'s subtree, finest first.

        Every band and not just the ones that fit: the menu's purpose is to show that the leaf
        band of a tier A root is 1181 rows against a ceiling of 256, which only reads next to
        the 148 of mip 3 that do.  The bands come from the values that are present, so a deep
        tree costs one scan of the subtree rather than one scan per level.
        """
        if not 0 <= row < self.rows:
            return []
        counts: Dict[int, int] = {}
        stop = min(self.rows, row + int(self._size[row]))
        for r in range(row, stop):
            mip = int(self._mip[r])
            if mip <= MAX_MIPS:
                counts[mip] = counts.get(mip, 0) + 1
        return [(mip, counts[mip]) for mip in sorted(counts)]

    def best_subtree_mip(self, row: int,
                        limit: int = MAX_SELECT_DEFAULT) -> Tuple[int, List[int]]:
        """The finest band of the subtree at or under ``limit`` rows, and its rows.

        The old default reached down from the clicked row until it overshot, so the answer
        depended on where the click landed.  The finest band that fits is a property of the
        branch: the 146 leaves of a tier D root, mip 3 of a tier A root, where its 1181 leaves
        will not fit.
        """
        bands = self.subtree_mips(row)
        if not bands:
            return 0, []
        for mip, count in bands:
            if count <= int(limit):
                return mip, self.mip_band(row, mip)
        return bands[-1][0], self.mip_band(row, bands[-1][0])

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
        """The representation the session currently shows for this row, for the badge menu tick."""
        if not 0 <= row < self.rows:
            return None
        representations = self._bundle.get("rep_index") or []
        if row >= len(representations):
            return None
        value = int(representations[row])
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
        if role == DRAWN_ROLE:
            return row in self._drawn
        if role == COUNT_ROLE:
            return self._detail[row]
        return None

    def count(self, row: int) -> str:
        """The subtree count the row paints, e.g. ``n291``."""
        return self._detail[row] if 0 <= row < len(self._detail) else ""

    def badge(self, row: int) -> str:
        """The chosen representation, for the tooltip and the context menu heading."""
        return self._badge[row] if 0 <= row < len(self._badge) else ""

    def material_tag(self, row: int) -> str:
        """The material slot, for the tooltip.  Not a column since ruling 10.42."""
        return self._material[row] if 0 <= row < len(self._material) else ""

    def name(self, row: int) -> str:
        return self._name[row] if 0 <= row < self.rows else ""

    def tooltip(self, row: int) -> str:
        return self._tooltip[row] if 0 <= row < self.rows else ""

    def flags(self, index: QModelIndex) -> Qt.ItemFlags:  # noqa: N802
        # Ruling 10.42 draws nothing by default, so an undrawn row is the normal case rather
        # than the exception.  Greying one and refusing the pick would make a freshly loaded
        # asset a tree nobody can read; the toggle glyph alone carries draw state.
        base = super().flags(index)
        row = self.row_of_index(index)
        if row < 0:
            return base
        return base | Qt.ItemIsSelectable | Qt.ItemIsEnabled

    def stats(self) -> Dict[str, Any]:
        """What the model can be asked about, for the status line and the tests."""
        return {
            "rows": self.rows,
            "roots": len(self._roots),
            "root_rows": len(self._root_rows),
            "visible": len(self.visible_rows()),
            "drawn": len(self._drawn),
            "max_depth": self.max_depth(),
            "mip_source": "column" if self._mip_from_column else "tree",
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
        coords = [float(v) for v in (value or [])][:3]
    except (TypeError, ValueError):
        return "-"
    if len(coords) < 3:
        return "-"
    return "({0:.3f}, {1:.3f}, {2:.3f})".format(coords[0], coords[1], coords[2])


def _count_or_missing(value: Optional[int]) -> str:
    """A count the bundle does not carry prints as such, never as a zero.

    Several columns of the hierarchy bundle are optional: an older reader answers with the
    attribute missing, the facade gives back an empty list, and every row would then fall
    through to the padding.  ``0`` is a real measurement that says "this node covers nothing",
    which is a different statement from "nobody measured it".
    """
    return "not reported" if value is None else str(int(value))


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
    segments = text.split("_")
    for take in (2, 1):
        if len(segments) > take:
            tail = "_".join(segments[-take:])
            if len(tail) <= MATERIAL_LABEL_W:
                return tail
    return segments[-1][-MATERIAL_LABEL_W:]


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
        return QSize(row_minimum(depth), row_height(self._px))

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
        drawn = model.is_drawn(row)
        ink = QColor(palette["fg_on_accent"] if selected else palette["fg"])
        soft = QColor(palette["fg_dim"] if not selected else palette["fg_on_accent"])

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
            painter.fillRect(rect, QColor(palette["bg_alt"] if model.stripe(row)
                                          else palette["bg"]))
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
        # drawn by icons.py so the combo arrow and this marker cannot drift apart, and the two
        # orientations are the same triangle turned a quarter: same span, same weight.
        #
        # The predicate is the *filter aware* child list, which is also what :meth:`zone_at`
        # hit tests and what :meth:`HierarchyOutline.toggle_row` acts on.  It used to be
        # ``children_of or all_children_of``, so a search that hid a branch's children painted a
        # triangle over a row that had nothing left to open, the click was consumed by the
        # gesture, and neither the fold nor the selection moved (contract 10.42's "a control has
        # to do what it looks like it does").
        if model.children_of(row):
            box = zones["branch"].adjusted(2, 3, -2, -3)
            if box.width() >= 5 and box.height() >= 3:
                # The row's secondary ink, and never the accent: a selected row is *filled* with
                # the accent (10.42), so an accent triangle was invisible on exactly the row the
                # user had just picked -- the control that folds the branch vanished on selection
                # (CONTRACT.md 10.47).
                mark = palette["fg_on_accent"] if selected else palette["fg_dim"]
                if opened:
                    icons.paint_arrow(painter, box, mark)
                else:
                    icons.paint_right_arrow(painter, box, mark)
        # The draw toggle.  Bright or dim is *not* what it encodes -- an undrawn row is the
        # normal case now and reads at full strength -- only the glyph changes.
        eye = zones["eye"]
        if hovered:
            painter.setPen(QColor(palette["border_soft"]))
            painter.drawRect(eye.adjusted(0, 1, -1, -1))
            painter.setPen(Qt.NoPen)
        icons.paint_eye(painter, eye, ink, open=drawn)

        # Name, elided to whatever the count left behind.
        name = zones["name"]
        if name.width() > 4:
            painter.setFont(body)
            painter.setPen(ink)
            text = metrics.elidedText(model.name(row), Qt.ElideRight, name.width())
            painter.drawText(name, Qt.AlignVCenter | Qt.AlignLeft, text)

        # Subtree count, right aligned so columns of numbers line up for scanning.
        count = zones["count"]
        if count.width() > 8:
            painter.setFont(mono)
            painter.setPen(soft)
            text = mono_metrics.elidedText(model.count(row), Qt.ElideRight, count.width())
            painter.drawText(count, Qt.AlignVCenter | Qt.AlignRight, text)
        painter.restore()


# ---------------------------------------------------------------------------
# view
# ---------------------------------------------------------------------------

class HierarchyOutline(QTreeView):
    """The tree itself: selection, expansion, the draw set and representation choices.

    Expansion is owned here as a set of *node ids* rather than left to Qt: a model reset
    (which a filter change is) invalidates Qt's saved state, and node ids survive an asset
    reload as well, so the user's open branches are still open after a search or a draw.

    The two glyph targets are not selection handles either, and a press this view answers for
    itself owns its whole gesture until the button comes up: Qt anchors a rubber band on the last
    press the *view* handled, and a gesture the view took back is deliberately not one of those,
    so a couple of pixels of tremor below a selected row would otherwise select every visible row
    between it and the row above (see :meth:`mouseMoveEvent`).
    """

    #: Node ids the outline now holds selected, in row order.
    selection_changed = Signal(list)
    #: One explicit "put the camera here" ask: ``{"nodes", "bounds", "reason"}``.
    focus_requested = Signal(dict)
    #: The controller's reply after a draw-set action.  The window reads the draw list back
    #: from the controller on this signal, because it never keeps its own copy.
    draw_changed = Signal(dict)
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
        self._match_cursor = -1
        self._draw_note = ""
        #: True from the moment this view answers a press itself until the button comes up
        #: again: the fold triangle, the draw toggle, Alt+click and a body double click.  The
        #: reason it exists is :meth:`mouseMoveEvent`.
        self._gesture_hold = False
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
        """Re-read the bundle and the draw set, and keep the user's selection.

        A model reset takes Qt's selection set with it, and this runs on every rebuild (a
        load, a search, a cap change).  Selection no longer decides what the viewport holds,
        so losing it here costs the user their place in the tree and nothing more -- which is
        still worth the capture-and-restore below.
        """
        keep = self.selected_nodes()
        self._syncing = True
        try:
            bundle = hierarchy_bundle(self._controller)
            can, refusal = can_control_draw(self._controller)
            self._draw_note = "" if can else refusal
            drawn = drawn_node_ids(self._controller) if can else []
            self._model.set_bundle(bundle, drawn)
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

    def refresh_drawn(self) -> Dict[str, Any]:
        """Re-read only the draw set, after someone else changed it.

        No bundle reload: the rows are the same rows, so this emits :attr:`dataChanged` for
        the toggles that moved and leaves expansion, scroll and selection exactly where the
        user left them.
        """
        can, refusal = can_control_draw(self._controller)
        if not can:
            self._draw_note = refusal
            return {}
        state = draw_state(self._controller)
        touched = self._model.set_drawn(state.get("drawn") or [])
        self._draw_note = ""
        return {"state": state, "touched": touched}

    def draw_note(self) -> str:
        return self._draw_note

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
        """Apply ruling 10.36's opening view and report how many branches stand open.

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
        because the model never learns what is folded.  This is the view's half, and the
        readout is required to use it: a panel that printed the filter count while showing
        seven rows told the user a number they could not see, which is the complaint
        ruling 10.42 is answering.

        Walks down from the roots through open branches, so the cost is one expansion query
        per row on screen.  Testing every ancestor of every row instead -- the shape this
        method had when nothing called it -- is rows times depth per status update.
        """
        out: List[int] = []
        stack = list(reversed(self._model.roots()))
        while stack:
            row = stack.pop()
            out.append(row)
            if self.is_row_open(row):
                stack.extend(reversed(self._model.children_of(row)))
        return out

    # -------------------------------------------------------------- selection
    def _on_selection_changed(self, _selected: Any, _deselected: Any) -> None:
        if self._syncing:
            # A rebuild is putting the rows back; the caller announces the settled selection.
            return
        nodes = self.selected_nodes()
        self._push_to_session(nodes)
        self.selection_changed.emit(nodes)

    def _push_to_session(self, nodes: Optional[Sequence[int]] = None) -> List[int]:
        """Mirror the row selection onto the session.

        Ruling 10.42 broke the link that made this the most consequential line in the file:
        the selection used to *be* the draw list, so one stray click on empty space cleared
        the viewport.  The selection still matters -- it is what ``describe``, the material
        editor and the CLI read -- but it no longer decides what is on screen, and a refusal
        is still reported rather than swallowed, because a stale selection otherwise looks
        exactly like a view that stopped listening.

        ``nodes`` is the settled selection a caller already read.  The signal handler has it,
        and re-deriving it here would cost a second sweep of the tree for one change.
        """
        if self._syncing:
            return list(nodes) if nodes is not None else self.selected_nodes()
        setter = getattr(self._controller, "set_selection", None)
        if not callable(setter):
            return list(nodes) if nodes is not None else self.selected_nodes()
        if nodes is None:
            nodes = self.selected_nodes()
        else:
            nodes = list(nodes)
        self._syncing = True
        try:
            setter(nodes)
        except Exception as exc:
            self.status_message.emit(
                "session refused the selection: {0}: {1}".format(type(exc).__name__, exc))
        finally:
            self._syncing = False
        return nodes

    def session_selection(self) -> Optional[List[int]]:
        """The selection the session publishes, or None when it says nothing.

        A read and not a verb, which is ruling 10.69's rule for anything that reports state:
        ``selected_nodes`` is the facade door that states the settled order and it cannot
        refuse a question it has already answered.  ``None`` is the unstated answer, so a caller
        distinguishes "the session keeps no order" from "the session holds an empty one".
        """
        getter = getattr(self._controller, "selected_nodes", None)
        if not callable(getter):
            return None
        try:
            return [int(node) for node in getter()]
        except Exception:
            return None

    def publish_settled_selection(self) -> List[int]:
        """Announce the band the panel actually holds, an empty one included.

        The shape is :meth:`refresh`'s -- restore quietly, then state the settled answer --
        aimed at the case a rebuild cannot reach: a filter that hides rows the user had chosen.
        Two guards used to stand in front of that announcement and both of them failed open.  A
        bundle row keeps its number when the filter hides it, so comparing the candidate rows
        with the chosen nodes said "nothing moved" on every search even where the model refused
        every index; and a gate on a non-empty candidate list meant that the one case which
        always needs the announcement, the search that hides the whole band, was the one case
        that never made it.  So the answer is compared with what the session holds now, and an
        empty set is published like any other.  ``describe``, the material editor, the viewport
        highlight and the CLI all read that selection, and a hidden row is a row the user cannot
        see: leaving it published has every one of them answering for a node nobody is looking at.
        """
        nodes = self.selected_nodes()
        if self.session_selection() == nodes:
            return nodes
        self._push_to_session(nodes)
        self.selection_changed.emit(nodes)
        return nodes

    def selected_rows(self) -> List[int]:
        # ``selectedRows`` rather than walking the selection: a ``QItemSelectionRange`` is a
        # rectangle, not a sequence, so ``for proxy in range_`` raises on PySide6.  The model
        # has exactly one column, so every selected row is already one index.
        rows = set()
        for proxy in self.selectionModel().selectedRows():
            row = self._model.row_of_index(proxy)
            if row >= 0:
                rows.add(row)
        return sorted(rows)

    def selected_nodes(self) -> List[int]:
        """Selected node ids, in row order."""
        return [self._model.node_at(r) for r in self.selected_rows()]

    def set_selected_rows(self, rows: Sequence[int], emit: bool = True) -> List[int]:
        """Select bundle rows, skipping the ones the current filter has removed.

        The band reaches Qt as one :class:`QItemSelection` in one ``select`` call rather than
        one call per row.  Every ``select`` emits ``selectionChanged``, and this view answers
        that signal by reading the *settled* selection back through the model, so a per row
        loop cost a full sweep of the tree per row: the 296 row ``Draw Mip 2`` band of tier A
        was 296 sweeps over 2367 rows, which is most of the 23 s the menu took.  Folded
        into one command the sweep happens once, and the sync flag held over it keeps the
        announcement to one per intention -- a 200 row Ctrl+A used to freeze the panel for
        seconds re-reading a selection that was still half built.  The flag is saved rather
        than cleared because :meth:`refresh` restores its rows through here with it already
        up.  The settled band then reaches the session and the signal in the order a real
        click takes it: the session is told, then the signal goes out.
        """
        target = self._model
        selection = self.selectionModel()
        wanted = QItemSelection()
        accepted = []
        for row in rows:
            if row not in range(target.rows):
                continue
            index = target.index_for_row(row)
            if not index.isValid():
                continue
            wanted.select(index, index)
            accepted.append(row)
        held = self._syncing
        self._syncing = True
        try:
            selection.select(wanted, QItemSelectionModel.ClearAndSelect)
        finally:
            self._syncing = held
        if not emit:
            return accepted
        nodes = [target.node_at(r) for r in sorted(set(accepted))]
        self._push_to_session(nodes)
        self.selection_changed.emit(nodes)
        return accepted

    def set_selected_nodes(self, nodes: Sequence[int], emit: bool = True) -> List[int]:
        """Select by node id.  The answer is the *rows* it could reach, not the nodes it was given.

        Callers that route through the window (``MainWindow.set_selected_nodes``, the acceptance
        run) read the returned list as rows, so the name says nodes and the return says rows; a
        caller that wants node ids back reads :meth:`selected_nodes` after the call.
        """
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
        """Apply the search text and keep the rows the new filter still shows.

        The model answer is a reset -- child lists change shape, and :class:`QAbstractItemModel`
        has no honest way to announce that as a layout change -- but a reset takes the selection,
        the cursor and the scroll position with it.  Typing one character used to empty a band the
        user had just picked, on rows that were still on screen, and the session inherited the
        empty set.  :meth:`refresh` already captures and restores around its own reset; this is
        the same contract, aimed at the rows the filter kept.

        Keeping is one half though, and the announcement is the other: whatever survives is what
        the user can now see, so :meth:`publish_settled_selection` states that band to the session
        whether or not any of it survived (ruling 10.77).
        """
        before = set(self._open_nodes)
        kept_nodes = self.selected_nodes()
        cursor = self.current_row()
        cursor_node = self._model.node_at(cursor) if cursor >= 0 else -1
        matches = self._model.set_filter(text, mode)
        self._open_nodes = before
        if text.strip():
            # A search that leaves its own results folded is a search you cannot read.
            for row in matches:
                self._open_nodes.add(self._model.node_at(row))
            for row in matches[:FILTER_UNFOLD_LIMIT]:
                for ancestor in self._model.ancestors(row):
                    self._open_nodes.add(self._model.node_at(ancestor))
        self._apply_expansion()
        self._match_cursor = -1
        rows = self._model.rows_of_nodes(kept_nodes)
        if rows or kept_nodes:
            # ``rows`` is the *candidate* list: a bundle row keeps its number when the filter
            # hides it, so the answer only narrows once :meth:`set_selected_rows` asks the model
            # for a valid index.  Comparing candidates with the chosen nodes therefore says
            # "nothing moved" on every search, which is how a filtered away row used to leave the
            # session holding it; the settled band is read back and published instead.
            self.set_selected_rows(rows, emit=False)
        self.publish_settled_selection()
        if rows:
            stay = self._model.row_of_node(cursor_node)
            if stay < 0:
                stay = rows[0]
            index = self._model.index_for_row(stay)
            if index.isValid():
                self.scrollTo(index, QTreeView.PositionAtCenter)
        stats = self._model.stats()
        stats["matches"] = len(matches)
        if len(matches) > FILTER_UNFOLD_LIMIT:
            # The hits past the bound are matched and reachable with Locate, they are just
            # still folded -- which a reader has to be told, or the panel looks like it lost
            # part of the search.
            stats["unfold_limit"] = FILTER_UNFOLD_LIMIT
            stats["unfolded"] = FILTER_UNFOLD_LIMIT
            stats["folded_matches"] = len(matches) - FILTER_UNFOLD_LIMIT
            before = str(stats.get("note") or "").strip()
            shortfall = ("ancestors unfolded for the first %d of %d matches, %d stay folded"
                         % (FILTER_UNFOLD_LIMIT, len(matches),
                            len(matches) - FILTER_UNFOLD_LIMIT))
            stats["note"] = "%s; %s" % (before, shortfall) if before else shortfall
        return stats

    def locate_next(self, backward: bool = False, fly: bool = True) -> int:
        """Walk the matches without moving the selection out of the tree.

        ``fly`` is split out because typing and pressing are different asks: ruling 10.36
        limits the camera move to an explicit action, so the search field scrolls to the
        hit it found (:meth:`_on_search` passes False) and only the button, Enter and the
        Locate action take the viewport with them.

        The cold cursor (``-1``, set by every filter change) is *before* the first match, so the
        first step in either direction lands on an end of the list.  Advancing it arithmetically
        in both directions put the backward step at ``len - 2`` instead: the newest hit was never
        reachable without walking all the way round.
        """
        matches = self._model.matches()
        if not matches:
            return -1
        if self._match_cursor < 0:
            # ``-1`` is Python's own name for the far end, so the cold backward step
            # reads the last match without computing its index.  It is normalised back
            # to a stored position before it leaves, because ``-1`` in the cursor means
            # "cold" and the next step would restart from the same end.
            cursor = -1 if backward else 0
        else:
            cursor = self._match_cursor + (-1 if backward else 1)
        self._match_cursor = cursor % len(matches)
        row = matches[self._match_cursor]
        self.focus_row(row, fly=fly, reason="locate")
        return row

    def focus_row(self, row: int, fly: bool = False, reason: str = "") -> bool:
        """Scroll to a row, make it current, and optionally ask for the camera.

        The cursor moves without touching the band: ``setCurrentIndex`` runs the selection
        commands that come with it, so locating a row used to collapse a 200 row mip pick to the
        one row under the cursor and push that shrunken set to the session, the material editor
        and ``describe`` -- the same trap :meth:`focused_row` documents.  ``NoUpdate`` is Qt's own
        answer for "move the cursor only".
        """
        if not 0 <= row < self._model.rows:
            return False
        for ancestor in self._model.ancestors(row):
            self._open_nodes.add(self._model.node_at(ancestor))
        self._apply_expansion()
        index = self._model.index_for_row(row)
        if not index.isValid():
            return False
        self.scrollTo(index, QTreeView.PositionAtCenter)
        held = self._syncing
        self._syncing = True
        try:
            self.selectionModel().setCurrentIndex(index, QItemSelectionModel.NoUpdate)
        finally:
            self._syncing = held
        if fly:
            self.request_focus([row], reason=reason)
        return True

    def request_focus(self, rows: Sequence[int], reason: str = "") -> Dict[str, Any]:
        """Emit the one explicit camera ask the ruling allows (see 10.36)."""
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
        than the ceiling the pick degrades to one mip band per root -- the same answer
        Alt+click gives -- and the status line names all three numbers: what was asked for,
        what was taken, and the ceiling that decided the difference.
        """
        wanted = self._model.visible_rows()
        ceiling = self._max_select
        degraded = len(wanted) > ceiling
        rows = wanted
        if degraded:
            picked: List[int] = []
            seen: set = set()
            for root in self._model.roots():
                mip, band = self._model.best_subtree_mip(root, ceiling)
                for row in band:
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

    def band_rows(self, row: int, mip: Optional[int] = None) -> Tuple[int, List[int]]:
        """The mip band a subtree pick takes, as ``(mip, rows)``.

        Split out of :meth:`select_subtree` because the menu now asks for two things with it --
        the selection and the frame -- and both have to land on the same band rather than on two
        answers that happen to agree.
        """
        if not 0 <= row < self._model.rows:
            return (-1, [])
        if mip is None:
            return self._model.best_subtree_mip(row, self._max_select)
        used = int(mip)
        return (used, list(self._model.mip_band(row, used)))

    def select_subtree(self, row: int, mip: Optional[int] = None) -> Dict[str, Any]:
        """Alt+click / Ctrl+Insert / menu: pick one mip band of a subtree.

        Returns the band it used and how many rows landed in the selection, because the whole
        point of the guard is that the user can see which band they got.  ``mip`` is the
        distance to the leaves, so band 0 is the leaves of this branch and the default is the
        finest band the ceiling allows.
        """
        if not 0 <= row < self._model.rows:
            return {"mip": -1, "rows": 0, "total": 0, "nodes": []}
        mip, band = self.band_rows(row, mip)
        capped = band[:self._max_select]
        applied = self.set_selected_rows(capped)
        self.status_message.emit(
            "mip {0}: {1} of {2} rows (ceiling {3})".format(
                mip, len(applied), len(band), self._max_select))
        return {"mip": mip, "rows": len(applied),
                "total": self._model.subtree_size_of(row),
                "nodes": [self._model.node_at(r) for r in applied]}

    def draw_subtree(self, row: int, mip: Optional[int] = None) -> Dict[str, Any]:
        """``Draw Mip N`` / ``Draw Subtree``: select one band of a subtree and put it on the frame.

        The entry used to be called ``select``, and that was the truth of it -- it moved the
        selection and nothing else, so a menu whose six rows all said "select" looked like it had
        done nothing at all to the picture.  It is the draw verb now, which is what the band list
        in this menu is for: choose the level, get it on the frame.  The selection still moves
        with it, because the count in the status line, ``Fly to the Selection`` and the draw
        buttons all read the selection, and a band nobody can see they have is a worse answer than
        one they can.
        """
        used, band = self.band_rows(row, mip)
        picked = self.select_subtree(row, used if used >= 0 else None)
        if not band:
            return picked
        # The whole band goes on the frame, not the capped prefix ``select_subtree`` kept for the
        # selection.  Section 5 is explicit that the ceiling gates the selection only, and a
        # sliced draw set put half of a mip band on screen while the status line counted the whole
        # one -- a band you cannot read is worse than the ceiling that hid it.
        picked["draw"] = self._draw_action("draw", band, False)
        return picked

    # ---------------------------------------------------------------- draw set
    def toggle_draw(self, rows: Sequence[int], subtree: bool = False) -> Dict[str, Any]:
        """Flip the frame state of rows, through the controller's door only.

        The view asks for a flip rather than setting an absolute state because it does not
        own one: after a reload, a shell command, or a second tab, the last value the view
        painted is not evidence of what the session holds.  The row toggle is one click, and
        the same click with Alt held takes the whole branch with it.
        """
        return self._draw_action("toggle", rows, subtree)

    def set_draw(self, rows: Sequence[int], on: bool,
                 subtree: bool = False) -> Dict[str, Any]:
        """Put rows on the frame, or take them off, without asking what was there."""
        return self._draw_action("draw" if on else "undraw", rows, subtree)

    def draw_selection(self, on: bool, subtree: bool = False) -> Dict[str, Any]:
        """The toolbar's action: the same ask, aimed at the current selection."""
        rows = self.selected_rows() or ([self.current_row()] if self.current_row() >= 0 else [])
        return self.set_draw(rows, on, subtree=subtree)

    def _draw_action(self, action: str, rows: Sequence[int],
                     subtree: bool) -> Dict[str, Any]:
        target_rows = [r for r in rows if 0 <= r < self._model.rows]
        nodes = [self._model.node_at(r) for r in target_rows]
        if not nodes:
            refusal = "no row to {0}".format(action)
            self.status_message.emit(refusal)
            return {"changed": 0, "refusal": refusal}
        if action == "draw":
            value, refusal = draw_nodes(self._controller, nodes, subtree=subtree)
        elif action == "undraw":
            value, refusal = undraw_nodes(self._controller, nodes, subtree=subtree)
        else:
            value, refusal = toggle_drawn_nodes(self._controller, nodes, subtree=subtree)
        return self._after_draw(action, nodes, subtree, value, refusal)

    def draw_everything(self) -> Dict[str, Any]:
        """Every node that stores geometry on the frame, each at the level it carries."""
        value, refusal = draw_all_nodes(self._controller)
        return self._after_draw("draw all", [], False, value, refusal)

    def clear_frame(self) -> Dict[str, Any]:
        """Nothing on the frame.  The selection stays where it is (ruling 10.42)."""
        value, refusal = clear_drawn_nodes(self._controller)
        return self._after_draw("clear", [], False, value, refusal)

    def _after_draw(self, action: str, nodes: Sequence[int], subtree: bool,
                    value: Any, refusal: str) -> Dict[str, Any]:
        """Repaint the toggles, announce the change, and say what the frame now holds.

        The window re-reads the draw list from the controller when it hears this; nothing
        here carries a copy of it forward, which is the only way the row and the frame can
        disagree.
        """
        reply = self.refresh_drawn()
        state = reply.get("state") if isinstance(reply, dict) else {}
        state = state if isinstance(state, dict) else {}
        payload = {
            "action": action,
            "nodes": list(nodes),
            "subtree": bool(subtree),
            "refusal": refusal,
            "state": state,
            "reply": value if isinstance(value, dict) else {},
        }
        self.draw_changed.emit(payload)
        if refusal:
            self.status_message.emit(refusal)
            return payload
        changed = (value or {}).get("changed_count", "?") if isinstance(value, dict) else "?"
        on_frame = state.get("drawn_count", "?")
        self.status_message.emit("{0}: {1} node(s) changed, {2} on the frame".format(
            action, changed, on_frame))
        return payload

    # ------------------------------------------------------- representation
    def choose_representation(self, row: int, ref: Any) -> Dict[str, Any]:
        """Pick the row's representation and re-badge it.

        ``ref`` reaches the session exactly as the caller wrote it: ``None`` for the controller
        default, a label or kind for the identity channels, a mapping or ``rep:<id>`` /
        ``slot:<n>`` for the two numeric channels the session resolves without guessing
        (:func:`atreeviewer.cli.controller._explicit_reference`), and a bare integer, which this
        panel reads as a representation id and ``pick`` reads as a ladder slot.  That last
        disagreement is why the menu no longer sends a bare integer; see
        :func:`_representation_route`.
        """
        node = self._model.node_at(row)
        value, refusal = choose_representation(self._controller, node, ref)
        if not refusal:
            row_kind = None
            row_representation = ref
            if isinstance(value, dict):
                row_kind = value.get("kind") or value.get("label")
                row_representation = value.get("representation_index", ref)
            elif isinstance(ref, dict):
                row_kind = ref.get("kind") or ref.get("label")
                row_representation = ref.get("representation_index", ref)
            self._model.set_row_representation(row, row_kind, row_representation)
            self.draw_changed.emit({"action": "representation", "node": node, "ref": ref,
                                    "kind": row_kind, "representation_index": row_representation})
        self.status_message.emit(
            # The representation the session answered with, not the argument: a bare default pick
            # arrives as ``None`` and prints the level it restored.
            refusal or "node {0}: representation {1}".format(
                node, row_representation if row_representation is not None else "the default"))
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
                self._gesture_hold = True
                event.accept()
                return
            if row >= 0 and event.modifiers() & Qt.AltModifier:
                # Alt is not a selection modifier to Qt, so the base class would quietly
                # treat this as a plain click.  Ruling 10.36 gives it the subtree pick.
                # It is still not a gesture Qt may drag from, hence the same hold.
                self._gesture_hold = True
                self.select_subtree(row)
                event.accept()
                return
            self._gesture_hold = False
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt naming
        """Keep a gesture this view answered for itself out of Qt's rubber band.

        ``QAbstractItemView::mouseMoveEvent`` ends with an unconditional "the left button is
        down, so this is a drag selection": it asks for ``selectionCommand`` and selects the
        rectangle from ``pressedPosition`` to the cursor.  ``pressedPosition`` is only written
        by the base class's own press handling, which the gestures this view takes back never
        reach, so it still holds the position of the last row *body* the user pressed.  A real
        click travels a couple of pixels between press and release, which is why the report reads
        "sometimes": holding the triangle or the toggle of a lower row with that much tremor
        selected every visible row between it and the row above -- visible, because the rubber
        band works on screen rectangles, so the folded branches in between contributed nothing.

        A press handed straight back to Qt clears the hold, so Qt's own drag selection over the
        row body is untouched, and a move with no button held clears it too: the release of a
        gesture can be lost to a popup or an alt-tab, and a stuck hold would eat the next drag
        as well.
        """
        if not (event.buttons() & Qt.LeftButton):
            self._gesture_hold = False
        elif self._gesture_hold:
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt naming
        if event.button() not in (Qt.NoButton, Qt.LeftButton):
            # A right or middle release is not the end of this gesture, so it goes to Qt and
            # leaves the hold alone; dropping it here would strand a left gesture's release.
            super().mouseReleaseEvent(event)
            return
        hold, self._gesture_hold = self._gesture_hold, False
        if hold:
            # The press was the view's own, so the release is too: Qt's release path reads
            # ``pressedIndex``, and that is the row of an older gesture it never forgot.
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def zone_at(self, row: int, point) -> str:
        """Which click target a point fell into, or ``""`` for the plain row body.

        Two targets per row now, and they no longer touch: the old row put a 16 px triangle
        and an 18 px toggle side by side with no gap and near identical boxes, so half the
        clicks that meant the fold landed on the draw set and the row you were reading
        changed instead.  :data:`GLYPH_GAP` is the fix, and the empty answer is the case
        where the click belongs to Qt's own selection handling.
        """
        rect = self.visualRect(self._model.index_for_row(row))
        if not rect.isValid():
            return ""
        zones = row_zones(rect, self._model.depth_at(row))
        # Same predicate the delegate paints the glyph with and ``toggle_row`` acts on: a zone
        # that answers here but cannot fold swallows the click and moves nothing.
        if zones["branch"].contains(point) and self._model.children_of(row):
            return "branch"
        if zones["eye"].contains(point):
            return "eye"
        return ""

    def _press_zones(self, row: int, event) -> bool:
        """Handle a click that landed on the triangle or the toggle.  True if consumed."""
        hit = self.zone_at(row, self._event_point(event))
        if hit == "branch":
            self.toggle_row(row)
            return True
        if hit == "eye":
            self.toggle_draw([row], subtree=bool(event.modifiers() & Qt.AltModifier))
            return True
        return False

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt naming
        """Double click opens and closes the row, as it does in every other tree here.

        It used to select a subtree, which is the one gesture a user cannot undo by clicking
        again and cannot discover without a manual.  Ruling 10.42 gives the gesture back to
        expansion; the subtree pick lives on Alt+click, Ctrl+Insert and the context menu.

        The Qt double click sequence is press, release, double click, release, so the second
        gesture has to hold the rubber band the same way the first one does.

        A glyph is not re-answered here.  The press that opened this gesture already toggled it,
        and :meth:`QAbstractItemView.mouseDoubleClickEvent` emulates a fresh press whenever the
        gesture does not match its own ``pressedIndex`` -- which a glyph gesture never does,
        because the view took that press back before the base class saw it.  Falling through
        there undid the click: one double click on the toggle drew the node, then drew it again,
        and the frame ended where it started (measured as two ``toggle_draw`` calls per gesture).
        Holding and accepting keeps the rubber band out, which is the only thing the base class
        was still contributing.
        """
        point = self._event_point(event)
        row = self._model.row_of_index(self.indexAt(point))
        if row >= 0 and event.button() == Qt.LeftButton:
            if self.zone_at(row, point):
                self._gesture_hold = True
                event.accept()
                return
            if self._model.children_of(row):
                # The row body's own double click is folded here rather than by Qt, so this
                # gesture never reaches the base press either and holds the same way.
                self._gesture_hold = True
                self.toggle_row(row)
                event.accept()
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
            if not self.is_row_open(row) and self._model.children_of(row):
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
        if key == Qt.Key_Space and row >= 0:
            # The draw set has a keyboard path now, which is the only way the command is
            # reachable without hunting an 18 px glyph with the mouse.
            self.toggle_draw([row], subtree=bool(modifiers & Qt.ShiftModifier))
            return
        super().keyPressEvent(event)

    # ----------------------------------------------------------------- menus
    def build_representation_menu(self, row: int) -> QMenu:
        """The representation chooser, as a submenu of the row's context menu.

        It used to hang off the row's badge, which meant a click that missed the badge by a
        pixel opened a modal loop on top of the tree -- and a modal loop swallows the press
        that would have moved the cursor, so the row you meant to read refused to select.  The
        badge is gone; the choice is where a person looks for it when they want it.

        Built without being shown, on purpose: ``QMenu.exec`` opens a modal loop, so a
        builder that also pops the menu cannot be exercised by a test or by the acceptance
        run at all.
        """
        node = self._model.node_at(row)
        rows = self.representations_of(row)
        # The title is what the parent menu shows as the entry.  Built with ``QMenu(self)`` the
        # submenu arrived unnamed, so the row's menu held a blank line between the draw verbs and
        # "clear the frame" -- an entry a person can see and cannot read.
        menu = QMenu(REPRESENTATION_MENU_TITLE, self)
        menu.setObjectName("outlineRepMenu")
        if not rows:
            # A report, not a command: ruling 10.46 title-cases the words a person can pick, and
            # this disabled line quotes what the session answered instead.
            action = menu.addAction(
                "node {0}: no representation reported".format(node))
            action.setEnabled(False)
        current = self._model.representation_ref(row)
        # Listed by ladder slot, not by arrival order: the exact mesh at the top because a
        # mesh is not a level of the ladder, then LOD 0 (the finest level) with the coarser
        # levels below it.  The number itself is the session's label, byte for byte --
        # NAMING.md Q9 asked whether the string moves; the wave 2 ruling is that it stays
        # byte for byte and only what its integer means changes, so the menu reorders
        # without relabelling and never counts positions itself.
        ordered = sorted(enumerate(rows), key=_ladder_sort_key)
        for _position, rep in ordered:
            representation_index = int(rep.get("representation_index", -1)) if isinstance(rep, dict) else -1
            label_text = str(rep.get("label") or "%s %s" % (rep.get("kind", "?"), representation_index)) \
                if isinstance(rep, dict) else str(rep)
            # The label is display text and ``setData`` is what the checked state compares, so both
            # keep the table id the session reports.  What the entry is *routed* on is a third
            # thing, the label, because neither numeric channel survives being guessed at: see
            # :func:`_representation_route`.
            action = menu.addAction(theme.option_label(label_text))
            action.setData(representation_index)
            action.setCheckable(True)
            action.setChecked(representation_index == current)
            action.triggered.connect(
                lambda _checked=False, ref=_representation_route(rep, representation_index),
                target=row: self._on_choice(target, ref))
        if len(rows) > 1:
            default = menu.addAction(label("controller default"))
            default.triggered.connect(
                lambda _checked=False, target=row: self._on_choice(target, None))
        return menu

    def _on_choice(self, row: int, ref: Any) -> Dict[str, Any]:
        return self.choose_representation(row, ref)

    def build_context_menu(self, row: int) -> QMenu:
        """The row's context menu, built and returned without being shown.

        The band list is the point of the lower half: ruling 10.36 asked for a way to choose
        how much of a subtree a selection takes, ruling 10.43 made the answer a mip band, and a
        menu is the only place the per band counts can live without a permanent second panel.
        The upper half is the draw set, which is the row's one real action.
        """
        menu = QMenu(self)
        menu.setObjectName("outlineMenu")
        node = self._model.node_at(row) if 0 <= row < self._model.rows else -1
        if node < 0:
            action = menu.addAction(label("no node under the cursor"))
            action.setEnabled(False)
            return menu
        if self._model.is_drawn(row):
            menu.addAction(label("undraw this node"), lambda: self.set_draw([row], False))
        else:
            menu.addAction(label("draw this node"), lambda: self.set_draw([row], True))
        if self._model.all_children_of(row):
            if self._model.is_drawn(row):
                menu.addAction(label("undraw this branch"),
                               lambda: self.set_draw([row], False, subtree=True))
            else:
                menu.addAction(label("draw this branch"),
                               lambda: self.set_draw([row], True, subtree=True))
        menu.addSeparator()
        menu.addMenu(self.build_representation_menu(row))
        menu.addAction(label("clear the frame"), self.clear_frame)
        menu.addSeparator()
        menu.addAction(label("fly to this node"),
                       lambda: self.request_focus([row], reason="menu"))
        if self.selected_rows():
            menu.addAction(label("fly to the selection"), lambda: self.fly_selection("menu"))
        menu.addSeparator()
        # Every band of this subtree that the cap allows, with its count, which is what makes
        # "draw the subtree" something a user can decide instead of discover.  Mip 0 is listed
        # when it fits: the leaves are the band a user usually means.  A band that cannot fit is
        # not offered at all -- taking its first rows in row order would be a truncation nobody
        # asked for, and a greyed line that explains the cap is a second way to say the same
        # thing the cap menu already says.
        profile = self._model.subtree_mips(row)
        for mip, count in profile:
            if count > self._max_select:
                continue
            action = menu.addAction(label("draw mip {0} ({1} node{2})".format(
                mip, count, "" if count == 1 else "s")))
            action.setData(mip)
            action.triggered.connect(
                lambda _checked=False, target=row, at_mip=mip:
                self.draw_subtree(target, at_mip))
        if profile:
            menu.addAction(label("draw subtree (best mip)"),
                           lambda: self.draw_subtree(row))
        menu.addSeparator()
        menu.addAction(label("copy node id"), lambda: self._copy_node(node))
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
        # One read of the selection for both of its entries: each ``selected_rows`` asks Qt
        # to resolve every selected index back through the model, so answering the count from
        # the list the nodes were already built from keeps a status update to one sweep.
        rows = self.selected_rows()
        out.update({
            "shown": len(self.shown_rows()),
            "selected": [self._model.node_at(r) for r in rows],
            "selected_count": len(rows),
            "open_nodes": len(self._open_nodes),
            "max_select": self._max_select,
            "font_px": self.pixel_size(),
            "draw_note": self._draw_note,
        })
        return out


# ---------------------------------------------------------------------------
# tab
# ---------------------------------------------------------------------------

class HierarchyOutlineTab(QWidget):
    """The dock content: two rows of controls, the tree, and nothing else.

    Ruling 10.36 retired the representation picker panel; ruling 10.42 retired the third
    toolbar row with it.  The row of hide/show buttons existed because hiding was the only way
    to change the frame, and four verbs plus a readout on one line is what set the dock's
    507 px floor -- wider than the tree it was above could use.  The commands that stay are
    the ones with no keyboard equivalent; the rest live in the overflow menu and the window's
    Outline menu, both of which reach the same methods.
    """

    selection_changed = Signal(list)
    focus_requested = Signal(dict)
    #: The draw set changed: a toggle, a clear, or a chosen representation.  The window
    #: re-reads the frame from the controller when this fires.
    draw_changed = Signal(dict)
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
        self._cap = MAX_SELECT_DEFAULT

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
        # 10.53 asks for every editable control to hand the wheel on.  A line edit already does
        # it in Qt 6 with no help from us -- measured on this tree, one notch delivered straight
        # to this box left the text alone and came back unaccepted, and the same notch on a
        # ``QComboBox`` or a ``QDoubleSpinBox`` moved a value -- because ``QLineEdit`` implements
        # no ``wheelEvent`` at all and ``QWidget``'s ignores the event.  Its focus policy is
        # ``Qt.StrongFocus`` (11) rather than the ``Qt.WheelFocus`` (15) the two classes above are
        # born with, so the cursor half of the ruling needs nothing here either.  A plain
        # ``QLineEdit`` is therefore kept, and the behaviour is pinned by
        # ``TestWheelHandsOnAcrossPanels`` in ``tests/test_ui_docks.py`` instead of by a subclass:
        # a wrapper would guard a default this panel does not own and cannot see.
        # Three of the four things the old row text showed are searchable; saying "node"
        # alone made a person type a material name into a box that claimed not to take one.
        self.search.setPlaceholderText("node, kind, material")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._on_search)
        self.search.returnPressed.connect(self._on_search_enter)
        search_row.addWidget(self.search, 1)
        self.mode_button = QPushButton(label(MODE_FILTER), bar)
        self.mode_button.setObjectName("hierarchyMode")
        self.mode_button.setCheckable(True)
        self.mode_button.setToolTip(
            "filter: hide what does not match.  locate: keep the tree and walk matches")
        self.mode_button.toggled.connect(self._on_mode)
        search_row.addWidget(self.mode_button)
        self.next_button = QPushButton(label("next"), bar)
        self.next_button.setObjectName("hierarchyNext")
        self.next_button.setToolTip("jump to the next match")
        self.next_button.clicked.connect(lambda: self.view.locate_next(False))
        search_row.addWidget(self.next_button)
        bar_layout.addLayout(search_row)

        action_row = QHBoxLayout()
        action_row.setSpacing(theme.SPACING)
        # Four verbs that describe the frame, one menu for everything else, and the readout.
        # Short words on the buttons, full sentences in the tooltips; the labels are the
        # dock's minimum width, so "draw"/"undraw"/"all"/"clear" are what a 1280 px window
        # can afford alongside a readable tree.
        self.draw_button = self._button("draw", "put the selected nodes on the frame", bar)
        self.undraw_button = self._button("undraw",
                                         "take the selected nodes off the frame", bar)
        self.all_button = self._button("all", "draw the whole asset: every node that stores "
                                              "geometry, each at its own level", bar)
        self.clear_button = self._button("clear", "draw nothing", bar)
        # ``clicked`` carries the button's checked state, and the first parameter of
        # ``draw_selection``/``undraw_selection`` is ``subtree``.  Connected straight, a
        # press would feed that flag: a checkable draw button would quietly start drawing
        # every descendant.  The lambdas drop the argument instead of relying on it being
        # false because these four buttons are not checkable today.
        self.draw_button.clicked.connect(lambda _checked=False: self.draw_selection())
        self.undraw_button.clicked.connect(lambda _checked=False: self.undraw_selection())
        self.all_button.clicked.connect(self.draw_everything)
        self.clear_button.clicked.connect(self.clear_frame)
        self.more_button = QToolButton(bar)
        self.more_button.setObjectName("hierarchyMore")
        self.more_button.setText("...")
        self.more_button.setPopupMode(QToolButton.InstantPopup)
        self.more_button.setToolTip("open the tree, choose the cap, locate the selection")
        self.more_button.setMenu(self._build_more_menu(bar))
        action_row.addWidget(self.draw_button)
        action_row.addWidget(self.undraw_button)
        action_row.addWidget(self.all_button)
        action_row.addWidget(self.clear_button)
        action_row.addWidget(self.more_button)
        self.counts = QLabel("no asset", bar)
        self.counts.setObjectName("hierarchyCounts")
        self.counts.setProperty("role", "stat")
        # ``Ignored`` so the readout is the one thing that gives way in a narrow dock: the
        # buttons keep their width, the line clips, and the full text stays in the tooltip.
        self.counts.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.counts.setMinimumWidth(0)
        action_row.addWidget(self.counts, 1)
        bar_layout.addLayout(action_row)

        root.addWidget(bar)
        self.view = HierarchyOutline(controller, self)
        root.addWidget(self.view, 1)

        self.view.selection_changed.connect(self._forward_selection)
        self.view.focus_requested.connect(self._forward_focus)
        self.view.draw_changed.connect(self._forward_draw)
        self.view.status_message.connect(self.status_message)
        self.view.search_requested.connect(self.focus_search)
        self.refresh()

    # ------------------------------------------------------------------ build
    def _button(self, text: str, tip: str, parent: QWidget) -> QPushButton:
        """One toolbar verb: the label is Title Case, ``text`` is the command's own name."""
        button = QPushButton(label(text), parent)
        button.setToolTip(tip)
        button.setProperty("role", "outline")
        return button

    def _build_more_menu(self, parent: QWidget) -> QMenu:
        """The overflow menu: the commands that do not need to be visible to be findable.

        Every entry calls the same method a keyboard shortcut calls, so there is one answer
        to "what does open all do" wherever the user reaches for it.
        """
        menu = QMenu(parent)
        menu.setObjectName("hierarchyMoreMenu")
        menu.addAction(label("open every branch"), self.open_every_branch)
        menu.addAction(label("close every branch"), self.close_every_branch)
        menu.addSeparator()
        menu.addAction(label("locate the selection"), self.locate_selection)
        menu.addSeparator()
        for value in CAP_PRESETS:
            action = menu.addAction(label("cap: %d rows" % value))
            # The number travels on the action, so the tick below survives a rename of the text
            # and a label rule that puts a comma in ``4096 rows``.
            action.setData(value)
            action.setCheckable(True)
            action.setChecked(value == self._cap)
            action.triggered.connect(
                lambda _checked=False, at=value: self.set_cap(at))
        return menu

    def set_cap(self, value: int) -> int:
        """The subtree ceiling, in rows.  Ruling 10.42 keeps it on the selection only.

        The menu ticks follow the number here rather than in the menu handler, because the cap
        is also reachable from a shortcut and from the shell; a tick that only moved when the
        menu itself was used is a second copy of the state, which is what this ruling is about.
        """
        self._cap = self.view.set_max_select(value)
        for action in self.more_button.menu().actions():
            if action.isCheckable():
                action.setChecked(action.data() == self._cap)
        self._update_counts(self.view.stats())
        return self._cap

    def cap(self) -> int:
        return self._cap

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
        stats = self.view.stats()
        self._update_counts(stats)
        self._set_draw_enabled(not self.view.draw_note())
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

    # --------------------------------------------------------------- commands
    # The toolbar buttons, the menu items and the keyboard shortcuts all land on these five
    # names, so "what does draw do" has one answer and one status line wherever it is asked
    # from.  A command that only existed on a button could not be reached without the mouse,
    # which is half of what ruling 10.42 is fixing.

    def draw_selection(self, subtree: bool = False) -> Dict[str, Any]:
        return self._publish(self.view.draw_selection(True, subtree=subtree))

    def undraw_selection(self, subtree: bool = False) -> Dict[str, Any]:
        return self._publish(self.view.draw_selection(False, subtree=subtree))

    def draw_everything(self) -> Dict[str, Any]:
        return self._publish(self.view.draw_everything())

    def clear_frame(self) -> Dict[str, Any]:
        return self._publish(self.view.clear_frame())

    def locate_selection(self) -> Dict[str, Any]:
        return self._publish(self.view.fly_selection(reason="locate"))

    def draw_subtree(self, row: Optional[int] = None,
                     mip: Optional[int] = None) -> Dict[str, Any]:
        """The band command by its ruling 10.46 name, on the panel the ruling names.

        The row menu calls :meth:`HierarchyOutline.draw_subtree` directly, so this proxy looked
        optional until something outside the view asked for it by the documented name and got an
        empty dict back: :meth:`MainWindow._outline_command` reads its method off the *tab*, and a
        panel that answers ``{}`` for a command is indistinguishable from a command that did
        nothing.  With no row it acts on the focused one, which is what a menu-less caller means.
        """
        target = self.view.focused_row() if row is None else int(row)
        if target < 0:
            self.status_message.emit("draw subtree: no row is under the cursor")
            return {"mip": -1, "rows": 0, "total": 0, "nodes": [],
                    "refusal": "draw subtree: no row is under the cursor"}
        return self._publish(self.view.draw_subtree(target, mip))

    def open_every_branch(self) -> Dict[str, Any]:
        self._count(self.view.expand_all())
        return {"open_nodes": len(self.view.open_nodes())}

    def close_every_branch(self) -> Dict[str, Any]:
        self._count(self.view.collapse_all())
        return {"open_nodes": len(self.view.open_nodes())}

    def expand_default(self) -> Dict[str, Any]:
        self._count(self.view.expand_depth(EXPAND_DEPTH))
        return {"open_nodes": len(self.view.open_nodes())}

    def focus_tree(self) -> bool:
        """Give the keyboard to the tree, so the next key press is a row command."""
        self.view.setFocus(Qt.OtherFocusReason)
        return self.view.hasFocus()

    def focus_search(self) -> bool:
        """Give the keyboard to the search field and select what is already there."""
        self.search.setFocus(Qt.OtherFocusReason)
        self.search.selectAll()
        return self.search.hasFocus()

    def _set_draw_enabled(self, enabled: bool) -> None:
        for button in (self.draw_button, self.undraw_button, self.all_button,
                       self.clear_button):
            button.setEnabled(enabled)
            button.setToolTip(("draw or undraw nodes, the controller owns the answer"
                               if enabled else self.view.draw_note()))
        if not enabled:
            self.status_message.emit(self.view.draw_note())

    def _on_search(self, text: str) -> None:
        self.view.set_filter(text, self._mode())
        stats = self.view.stats()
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
        # Only the mode button changes its own label.  The old handler retitled its
        # neighbour from "find" to "next" on the same click, so the button you had just
        # pressed renamed the button you had not, and neither word described what pressing
        # the second one would do.
        self.mode_button.setText(label(MODE_LOCATE if checked else MODE_FILTER))
        self.view.set_filter(self.search.text(), self._mode())
        self._update_counts(self.view.stats())

    def _count(self, opened: int) -> None:
        self._update_counts(self.view.stats())
        self.status_message.emit("outline: {0} branches open".format(opened))

    def _publish(self, payload: Any) -> Dict[str, Any]:
        if isinstance(payload, dict) and payload.get("refusal"):
            self.status_message.emit(str(payload["refusal"]))
        self._update_counts(self.view.stats())
        return payload if isinstance(payload, dict) else {}

    def _update_counts(self, stats: Dict[str, Any]) -> None:
        stats = stats if isinstance(stats, dict) else {}
        get = stats.get
        # One short line, because the label sits in a dock that can be half this width and a
        # wrapped stat line reads as a bug.  The full picture is the tooltip.
        #
        # "shown" is the fold-aware count, not the filter's: the old line printed the number
        # of rows the search allowed while the tree showed the seven that were unfolded, and
        # a readout that cannot be checked by looking is worse than no readout.
        self.counts.setText("{rows} rows | {shown} shown | draw {drawn} | sel {sel} "
                            "| cap {max_}".format(
                                rows=get("rows", 0), shown=get("shown", 0),
                                drawn=get("drawn", 0), sel=get("selected_count", 0),
                                max_=get("max_select", MAX_SELECT_DEFAULT)))
        detail = [
            "rows {rows}, {shown} on screen, {visible} reachable under the filter, "
            "{drawn} drawn".format(**{
                k: get(k, 0) for k in ("rows", "shown", "visible", "drawn")}),
            "source: {0}".format(get("source", "none")),
            "depth {0}, {1} roots, {2} branches open".format(
                get("max_depth", 0), get("roots", 0), get("open_nodes", 0)),
            "selection {0} node(s), cap {1} rows".format(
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

    def _forward_draw(self, payload: Dict[str, Any]) -> None:
        self._update_counts(self.view.stats())
        self.draw_changed.emit(payload if isinstance(payload, dict) else {})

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
        self.view.model.set_bundle(None)
