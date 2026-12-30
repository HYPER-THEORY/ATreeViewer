"""Icons the Qt stylesheet engine cannot produce, painted by the theme itself.

CONTRACT.md 10.32 rules that the program draws its own icons: three colors (black,
white, the accent), rectangles and straight polygons, no rounded corners, no font glyph
and no image file, which is also what keeps requirement 7.1's ASCII rule intact.
Three measurements on this machine are why the drawing happens here instead of in QSS.

* A ``::down-arrow`` built from the CSS transparent-border triangle does not become a
  triangle.  Qt lays the rule out as a box model: zero content with a 5px top border and
  4px transparent sides paints as a filled 8x5 black rectangle -- 40 pure ``#000000``
  pixels inside the arrow rectangle, in ``cache/p16_probe1.log``.  That is the black
  square the user reported.
* Deleting that rule is not a fix either: a sheet that styles ``QComboBox::drop-down``
  stops ``QStyleSheetStyle`` from delegating the arrow to the base style, so the same
  strip comes back as one single color and no arrow at all (``qss=none`` in the same log:
  360 pixels, all of them the panel color).  The arrow has to be painted by the widget.
* ``QDockWidget { titlebar-close-icon: none }`` is answered by ``QStyleSheetStyle``
  itself: it returns the null icon that property names and never asks the style below it.
  The two internal buttons (``qt_dockwidget_closebutton``, ``qt_dockwidget_floatbutton``)
  then hold a null icon, their size hint collapses to 18x4, and the whole rectangle paints
  the title-bar background -- invisible, and a 4 pixel tall hit area (``cache/p16_probe3.log``).
  Dropping the two ``none`` properties restores an 18x14 button but hands the glyph to the
  platform style, whose grays are not in the palette, and an icon set on the button once is
  overwritten by the next style pass, which is what :func:`arm_titlebar` exists to undo.
  Doing that per dock is also what keeps the rest of the ui out of Python: an
  application-wide style proxy was measured at +52 ms on 1.3 s of widget-heavy cases
  (``cache/p16_paired.log``) and is not what a corner glyph is worth.
* Arming once is not enough either: ``setFloating`` puts the platform pixmap back *after* every
  dock-level event has been handled, so a dock-level hook loses the corner in the floating state
  (``cache/p16_arm4.log``).  :func:`arm_titlebar` therefore also leaves an event filter on each of
  the two buttons that re-puts the glyph before the button paints.  What that filter tests is
  ``QIcon.cacheKey()``, not ``!=``: PySide6 compares a ``QIcon`` by Python wrapper identity, so
  ``button.icon() != icon`` is true on every single paint, and because ``setIcon`` posts an
  ``update`` that would be a repaint that never settles.  With the cache key the filter is inert
  once the glyph is in place -- 0 extra paints over 400 idle event drains (``cache/p16_arm8.log``).

Colors are chosen per surface, and both are theme colors: a dock title bar is the light
``bg_alt`` panel, so its glyphs are ink; a combo arrow has to read on that panel and on
the overlay's black one, so it uses the single saturated color of the theme.

The fold triangle and the eye are vector paths (CONTRACT.md 10.46, the user's item 3).  They
used to be a per-row ``fillRect`` staircase, which is what 10.44 measured to the pixel and
which reads as a low resolution bitmap on the 1.75x panel the app ships against: every step
of the taper is a whole logical pixel, so the diagonal is a diagonal of squares.  Both marks
are now a ``QPainterPath`` rasterized with antialiasing, and a standalone pixmap is rendered
three times its logical size and tagged with that device pixel ratio, so nothing has to be
resampled on the way to the screen.  What survived the change is the part of 10.32 that was
never about pixels: no image file, no font glyph, one color per mark, and the rectangle-only
rule for the two dock title buttons, which are still drawn block for block above.

The spin box is the third control the sheet cannot finish.  ``QDoubleSpinBox::up-button`` is
sized and filled by the committed rule -- 14 px wide, ``bg_alt``, one black border -- and the
native arrow inside it is drawn by ``QStyleSheetStyle``'s delegate at a size this theme's
metrics do not reach, so what arrives on screen is an empty box with a border.  Same two
answers as the combo, same two reasons: a ``::up-arrow`` built from borders is the black
square measured above, an ``image:`` is 10.32's forbidden asset, and dropping the rule only
takes the box away.  So :class:`ThemedDoubleSpinBox` draws its own pair, and
:func:`paint_chevron` is the heading mark the panel restyle asks for -- the outline's one
fold triangle, turned, with a name that says what it opens.
"""

from __future__ import annotations

import math
from typing import Dict, Optional, Sequence, Tuple

from PySide6.QtCore import QObject, QEvent, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractButton, QComboBox, QDoubleSpinBox, QStyle, QStyleOptionComboBox,
    QStyleOptionSpinBox, QWidget,
)

from . import theme

#: The three colors this module may paint with (CONTRACT.md 7.1 and 10.32).
BLACK = theme.PALETTE["fg"]
WHITE = theme.PALETTE["bg"]
ACCENT = theme.ACCENT
#: The dock title bar is the light panel, so its glyphs are ink, not the accent.
TITLE_INK = theme.PALETTE["fg"]

#: Sizes every icon is drawn at.  ``QIcon`` scales a lone pixmap smoothly, and a smoothed
#: glyph keeps no exact theme color, which is what the acceptance gates count.  Shipping
#: the sizes Qt asks for means nothing is scaled.
ICON_SIZES = (12, 14, 16, 20, 24)

#: Marker recording that :func:`arm_titlebar` left its guard filter on one title button, so
#: repeated arming (the dock calls it on every polish) does not stack filters on the same widget.
ARMED_ATTRIBUTE = "_atreeviewer_titlebar_armed"

#: Events a dock title button can come back from Qt holding the platform pixmap instead of the
#: theme's: a re-polish, a style change, being shown again, and the paint that decides what the
#: corner actually looks like.
_ARM_EVENTS = (QEvent.Polish, QEvent.StyleChange, QEvent.ShowToParent, QEvent.Paint)


def _square(size: int) -> int:
    """A side length worth drawing at; below this the glyph is noise."""
    return max(8, int(size))


def _brush_painter(target):
    painter = QPainter(target)
    # Antialiasing would blend the edges into colors that are not in the palette, and the
    # theme rule is that a pixel is either a theme color or the surface behind it.
    painter.setRenderHint(QPainter.Antialiasing, False)
    painter.setPen(Qt.NoPen)
    return painter


def _transparent(size: int) -> QPixmap:
    canvas = QPixmap(size, size)
    canvas.fill(Qt.transparent)
    return canvas


def _painter_for(target):
    """``(painter, owns_it)``: reuse an open painter, else open one on the device.

    An item delegate already holds a ``QPainter`` on the widget, and Qt refuses a second
    one for the same device -- ``QPainter(QPainter)`` raises ``TypeError: called with wrong
    argument types`` on this PySide6, which is what the outline's delegate hit the first
    time it called :func:`paint_arrow`.  So every ``paint_*`` entry point takes either kind
    of target and ends only the painter it opened.  A caller that hands in a painter keeps
    the pen and render hints this function sets, so it should ``save()``/``restore()`` around
    the call, which is what the delegate does.
    """
    if isinstance(target, QPainter):
        target.setRenderHint(QPainter.Antialiasing, False)
        target.setPen(Qt.NoPen)
        return target, False
    return _brush_painter(target), True


def close_pixmap(size: int = 14, color: str = TITLE_INK) -> QPixmap:
    """A cross of unit squares: the dock close glyph, with no diagonal blending."""
    side = _square(size)
    canvas = _transparent(side)
    painter = _brush_painter(canvas)
    ink = QColor(color)
    margin = max(2, side // 5)
    thickness = max(1, side // 7)
    span = side - 2 * margin
    for step in range(0, span, max(1, thickness)):
        painter.fillRect(QRect(margin + step, margin + step, thickness, thickness), ink)
        painter.fillRect(QRect(side - margin - step - thickness, margin + step,
                               thickness, thickness), ink)
    painter.end()
    return canvas


def float_pixmap(size: int = 14, color: str = TITLE_INK) -> QPixmap:
    """A window with a filled title band: the dock float/restore glyph."""
    side = _square(size)
    canvas = _transparent(side)
    painter = _brush_painter(canvas)
    ink = QColor(color)
    left, top = max(1, side // 6), max(1, side // 5)
    width, height = side - 2 * left, side - top - max(1, side // 6)
    band = max(2, side // 6)
    border = max(1, side // 14)
    painter.fillRect(QRect(left, top, width, band), ink)
    painter.fillRect(QRect(left, top + band, border, height - band), ink)
    painter.fillRect(QRect(left + width - border, top + band, border, height - band), ink)
    painter.fillRect(QRect(left, top + height - border, width, border), ink)
    painter.end()
    return canvas


#: Rows (or columns) one step of the old fold triangle's taper cost.  Kept as the record of the
#: raster glyph, and as the bound the acceptance case still uses for how many rows may share a
#: width: the mark is a path now, so the taper is continuous and only the rasterizer decides.
FOLD_STEP = 2

#: Largest fold triangle this module draws: half of its base.  Five gives an 11 px wide mark,
#: which is as much arrow as a combo strip or a dock corner has room for; the outline's 16px box
#: asks for less on its own.
FOLD_SPAN = 5

#: The rise of an equilateral triangle over its own base, ``sqrt(3) / 2``.  The fold mark is
#: square on its three sides (CONTRACT.md 10.47) rather than the ``2 * span + 1`` box on both axes
#: 10.44 measured, so the height is this times the width and a quarter turn keeps the shape.
FOLD_RISE = 0.8660254037844386

#: Pen weight of the eye's lids, in logical pixels.  One is a hairline a 1.75x panel turns into a
#: shimmer, two fills the 18 px zone and reads as a block (10.44's shape, at vector weight).
EYE_PEN = 1.3
EYE_MIN_PEN = 1.1

#: How far below the eye box's centre line the closed lid starts, in logical pixels, so the pen's
#: weight stays out of the row above and "undrawn inks nothing above the seam" is measurable.
SEAM_OFFSET = 0.5

#: The closed lid's rise, as a fraction of the almond's half height.  The closed state is one arc
#: drawn with the open state's pen, which is what makes the two lines the same weight: it used to
#: carry a second arc 0.9 pixels under the first, fusing into a band of double weight, and holding
#: the pair apart read as two lids instead of one (CONTRACT.md 10.48).
SEAM_RISE = 0.45

#: How much bigger than its logical size a standalone pixmap is rendered, so one canvas serves a
#: 1x, 1.75x or 2x screen without ``QIcon`` resampling it.  ``setDevicePixelRatio`` is what keeps
#: the widget side asking for ``size`` and getting it.
PIXEL_SUPERSAMPLE = 3


def _fold_span(box: QRect) -> int:
    """Half the fold triangle's base, in pixels, for the ``box`` it has to sit inside.

    One number feeds both orientations, which is the whole point of the shape: the triangle is
    ``2 * span + 1`` wide and :data:`FOLD_RISE` of that tall, so turning it through a quarter does
    not resize it and a branch that folds keeps the mark it had.
    """
    return max(2, min((box.width() - 3) // 2, (box.height() - 3) // 2, FOLD_SPAN))


def _fold_path(half: float) -> QPainterPath:
    """The fold triangle: a flat base across the top, the point one edge below it.

    Three equal sides (CONTRACT.md 10.47).  The base is ``2 * half`` and the point sits
    ``2 * half * FOLD_RISE`` under it, which makes each slant ``sqrt(half ** 2 + (half * sqrt(3))
    ** 2)`` -- the same ``2 * half`` -- and the box is centred on the origin on both axes so the
    quarter turn lands it back on the same grid it started on.

    :func:`paint_right_arrow` reaches its shape by turning this one through a quarter about the
    same origin, so the two states of a branch are congruent by construction rather than by two
    hand written vertex lists that can drift.
    """
    rise = half * FOLD_RISE
    path = QPainterPath()
    path.moveTo(-half, -rise)
    path.lineTo(half, -rise)
    path.lineTo(0.0, rise)
    path.closeSubpath()
    return path


def _vector_painter_for(target):
    """``(painter, owns_it)`` for a path draw, reusing an open painter when there is one.

    The same argument as :func:`_painter_for`, minus the render hint: antialiasing is switched on
    inside a ``save``/``restore`` block by the caller that sets it, so a delegate that hands this
    module the painter it is drawing the rest of the row with never passes the hint on to its text
    or its guide lines.
    """
    if isinstance(target, QPainter):
        return target, False
    painter = QPainter(target)
    painter.setPen(Qt.NoPen)
    return painter, True


def _paint_fold(target, box: QRect, color: str, turn: float) -> None:
    """Fill the fold triangle inside ``box``, turned ``turn`` degrees about its centre.

    ``target`` is anything Qt can open a painter on, because one routine has to land in a pixmap
    (:func:`arrow_pixmap`), on a widget (:meth:`ThemedComboBox.paintEvent`,
    :meth:`atreeviewer.ui.status_overlay._HudMenuButton.paintEvent`) and on the painter a delegate
    was handed (:meth:`atreeviewer.ui.hierarchy_outline.HierarchyOutlineDelegate.paint`).

    The origin goes on the centre of the centre pixel rather than on the pixel's corner, which is
    what makes a quarter turn land the shape on the same grid it started on: the down form's
    covered rows are the right form's covered columns, pixel for pixel, and folding a branch
    turns one mark instead of swapping two.
    """
    painter, owns = _vector_painter_for(target)
    half = float(_fold_span(box)) + 0.5
    center = box.center()
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(color))
    painter.translate(float(center.x()) + 0.5, float(center.y()) + 0.5)
    if turn:
        painter.rotate(turn)
    painter.drawPath(_fold_path(half))
    painter.restore()
    if owns:
        painter.end()


def paint_arrow(target, box: QRect, color: str = ACCENT) -> None:
    """Fill a down arrow inside ``box`` of ``target``: an open branch, a combo's affordance."""
    _paint_fold(target, box, color, 0.0)


def _high_res_canvas(size: int, scale: float) -> QPixmap:
    """A transparent pixmap of ``size`` logical pixels on a side, at ``scale`` x resolution."""
    side = _square(size)
    factor = max(1.0, float(scale))
    canvas = QPixmap(int(round(side * factor)), int(round(side * factor)))
    canvas.setDevicePixelRatio(factor)
    canvas.fill(Qt.transparent)
    return canvas


def arrow_pixmap(size: int = 12, color: str = ACCENT,
                 scale: float = PIXEL_SUPERSAMPLE) -> QPixmap:
    """A down pointing triangle as a standalone pixmap, drawn at ``scale`` x its logical size."""
    side = _square(size)
    canvas = _high_res_canvas(side, scale)
    paint_arrow(canvas, QRect(0, 0, side, side), color)
    return canvas


def paint_right_arrow(target, box: QRect, color: str = BLACK) -> None:
    """Fill a right pointing triangle inside ``box``: a collapsed branch marker.

    :func:`paint_arrow` turned a quarter turn -- the identical path, the identical span, so the
    two states of a branch are one glyph in two orientations rather than two shapes that happen
    to point differently.  CONTRACT.md 10.32 rules out ``image:`` for this, the style's own
    ``::branch`` indicator is one of the transparent-border subcontrols that measurably paint as
    a filled box, and a `QTreeView` delegate has to know the glyph's rectangle anyway to hit-test
    it, so the outline draws its own fold marker here.
    """
    _paint_fold(target, box, color, -90.0)


def _eye_geometry(box: QRect) -> Tuple[float, float, float, float, float]:
    """``(cx, cy, half_w, half_h, pen)`` for the eye ``box`` asks for.

    The width is the box's minus the corner padding the hit test already leaves, clamped to the
    9..15 range 10.44 measured, and the height is two thirds of the half width -- the flattest
    almond that still closes at both corners and leaves the pupil room between the lids.

    ``pen`` is the one stroke weight both states draw with (CONTRACT.md 10.48): the almond, its two
    lids and the closed lid are all the same line, and only the shape differs.
    """
    center = box.center()
    cx = float(center.x()) + 0.5
    cy = float(center.y()) + 0.5
    half_w = max(9.0, min(float(box.width() - 4), 15.0)) / 2.0
    half_h = float(max(2, min(max(3.0, (half_w * 2.0) / 3.0),
                             float((box.height() - 3) // 2))))
    pen = max(EYE_MIN_PEN, min(EYE_PEN, half_w / 9.0 + 0.6))
    return cx, cy, half_w, half_h, pen


def _lid(half_w: float, half_h: float, lower: bool,
         offset: float = 0.0) -> QPainterPath:
    """One lid, corner to corner at ``offset`` below the seam, bulging ``half_h`` further down.

    A quadratic curve reaches half of its control offset, so the control point sits at twice the
    wanted rise: that is where the lid's apex actually lands.
    """
    path = QPainterPath()
    path.moveTo(-half_w, offset)
    path.quadTo(0.0, offset + (2.0 if lower else -2.0) * half_h, half_w, offset)
    return path


def paint_eye(target, box: QRect, color: str = BLACK, open: bool = True) -> None:
    """Draw the outliner's draw toggle inside ``box``: an open eye, or a closed lid.

    The two states are two shapes a person can tell apart at the end of a long row, which is what
    ruling 10.42 asks of the one control that says what the frame holds: an open eye is the almond
    with a pupil inside it, and a closed one is one lid across the lower half of the box and nothing
    above it.  Undrawn is the ordinary state of a freshly loaded asset, so it is the lighter mark;
    the mark that means "this one is on the frame" carries the most.  "Lighter" is the shape and not
    the stroke (10.48): the closed lid is one line of the open eye's own pen, and the two states
    differ in what they draw, never in how thickly.

    The arcs are stroked rather than filled, so the eye stays an outline at every font size and the
    row's name keeps the width it needs.  Round caps and joins are what keep the two corners from
    breaking into blobs once the path is anti-aliased.
    """
    painter, owns = _vector_painter_for(target)
    cx, cy, half_w, half_h, pen = _eye_geometry(box)
    ink = QColor(color)
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.translate(cx, cy)
    painter.setBrush(Qt.NoBrush)
    painter.setPen(QPen(ink, pen, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    if open:
        path = _lid(half_w, half_h, lower=False)
        path.quadTo(0.0, 2.0 * half_h, -half_w, 0.0)
        path.closeSubpath()
        painter.drawPath(path)
        painter.setPen(Qt.NoPen)
        painter.setBrush(ink)
        radius = max(1.2, min(2.0, half_h * 0.62))
        painter.drawEllipse(QPointF(0.0, 0.0), radius, radius)
    else:
        # One arc, one pen, nothing above it.  The curve starts half a pixel under the centre line
        # and bows down, so the closed form inks no upper lid -- the half pixel is not decoration, a
        # lid drawn exactly on the line puts its pen weight, and nothing else, into the row above.
        # There used to be a second arc here, and both ways of drawing that pair were wrong: at
        # 0.55 and 0.8 of the half height their apexes lay 1.17 pixels apart inside a 1.3 pixel
        # stroke, so they fused into one band twice as thick as the open eye's outline, and moving
        # one of them clear of the other drew a crease where an eyelid should be (CONTRACT.md 10.48).
        painter.drawPath(_lid(half_w, half_h * SEAM_RISE, True, SEAM_OFFSET))
    painter.restore()
    if owns:
        painter.end()


def eye_pixmap(size: int = 14, color: str = BLACK, open: bool = True,
               scale: float = PIXEL_SUPERSAMPLE) -> QPixmap:
    """The eye glyph on its own transparent square, for a button that needs an icon."""
    side = _square(size)
    canvas = _high_res_canvas(side, scale)
    paint_eye(canvas, QRect(0, 0, side, side), color, open=open)
    return canvas


def eye_icon(color: str = BLACK, open: bool = True,
             sizes: Sequence[int] = ICON_SIZES) -> QIcon:
    return _icon_for(lambda size, ink: eye_pixmap(size, ink, open), color, sizes)


def _icon_for(draw, color: str, sizes: Sequence[int]) -> QIcon:
    """One QIcon carrying an unscaled pixmap for every size Qt may ask for."""
    icon = QIcon()
    for size in sizes:
        icon.addPixmap(draw(int(size), color), QIcon.Normal, QIcon.On)
    return icon


def close_icon(color: str = TITLE_INK, sizes: Sequence[int] = ICON_SIZES) -> QIcon:
    return _icon_for(close_pixmap, color, sizes)


def float_icon(color: str = TITLE_INK, sizes: Sequence[int] = ICON_SIZES) -> QIcon:
    return _icon_for(float_pixmap, color, sizes)


def arrow_icon(color: str = ACCENT, sizes: Sequence[int] = ICON_SIZES) -> QIcon:
    return _icon_for(arrow_pixmap, color, sizes)


#: Stroke weight of the reset glyph's ring, in logical pixels. Lighter than the eye's,
#: because the mark sits at the end of a row of controls and has to read as the least
#: important thing on the line until it is hovered.
RESET_PEN = 1.25

#: Where the reset ring starts and how far it travels, in degrees. Qt measures angles in
#: sixteenths of a degree, counter clockwise, zero at three o'clock. Sweeping 270 degrees
#: from 120 leaves a 90 degree gap across the top right, and the head lands in that gap
#: pointing along the travel: one open circle with an arrow on it, the shape everyone
#: already reads as "put this back".
RESET_START = 120.0
RESET_SPAN = 270.0


def _reset_geometry(box: QRect) -> Tuple[float, float, float, float]:
    """``(cx, cy, radius, pen)`` for the reset ring ``box`` has room for.

    The radius keeps one pen width of air inside the box on every side, so the glyph never
    touches a neighbouring control's pixels, and it is clamped to what a 12 px mark can carry
    without turning into a disc.
    """
    center = box.center()
    cx = float(center.x()) + 0.5
    cy = float(center.y()) + 0.5
    pen = max(1.0, min(RESET_PEN, float(min(box.width(), box.height())) / 11.0))
    radius = max(3.0, min((float(box.width()) - 2.0 * pen - 2.0) / 2.0,
                          (float(box.height()) - 2.0 * pen - 2.0) / 2.0))
    return cx, cy, radius, pen


def paint_reset(target, box: QRect, color: str = BLACK) -> None:
    """Draw the reset glyph inside ``box``: an open ring with a head on its end.

    Stroked rather than filled for the same reason the eye is (CONTRACT.md 10.44): a ring
    stays a ring at 12 px, and the row's label keeps the width it needs. The head is a
    filled triangle on the ring's own radius, so the mark is one line with a point on it
    and not two shapes that happen to overlap.
    """
    painter, owns = _vector_painter_for(target)
    cx, cy, radius, pen = _reset_geometry(box)
    ink = QColor(color)
    start = RESET_START
    end = RESET_START + RESET_SPAN
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.translate(cx, cy)
    painter.setBrush(Qt.NoBrush)
    painter.setPen(QPen(ink, pen, Qt.SolidLine, Qt.FlatCap, Qt.RoundJoin))
    rect = QRectF(-radius, -radius, 2.0 * radius, 2.0 * radius)
    painter.drawArc(rect, int(round(start * 16.0)), int(round(RESET_SPAN * 16.0)))
    # Qt's y axis points down, so a point at angle ``a`` sits at (cos a, -sin a) and the
    # counter clockwise tangent there is (-sin a, -cos a). The head is drawn at the sweep's
    # end, one pen width of base either side of the ring, reaching forward into the gap.
    reach = max(2.4, radius * 0.62)
    half = max(1.6, radius * 0.42)
    ax = math.cos(math.radians(end))
    ay = -math.sin(math.radians(end))
    tx = -math.sin(math.radians(end))
    ty = -math.cos(math.radians(end))
    head = QPainterPath()
    head.moveTo(ax * radius + tx * reach, ay * radius + ty * reach)
    head.lineTo(ax * (radius + half), ay * (radius + half))
    head.lineTo(ax * (radius - half), ay * (radius - half))
    head.closeSubpath()
    painter.setPen(Qt.NoPen)
    painter.setBrush(ink)
    painter.drawPath(head)
    painter.restore()
    if owns:
        painter.end()


def reset_pixmap(size: int = 14, color: str = BLACK,
                 scale: float = PIXEL_SUPERSAMPLE) -> QPixmap:
    """The reset glyph on its own transparent square, at ``scale`` x its logical size."""
    side = _square(size)
    canvas = _high_res_canvas(side, scale)
    paint_reset(canvas, QRect(0, 0, side, side), color)
    return canvas


def reset_icon(color: str = BLACK, sizes: Sequence[int] = ICON_SIZES) -> QIcon:
    return _icon_for(lambda size, ink: reset_pixmap(size, ink), color, sizes)


#: Stroke weight of the two file doors, in logical pixels.  The same air the reset ring
#: keeps, because a door also sits at the end of a row of controls and has to read as
#: quieter than the name it belongs to.
DOOR_PEN = 1.25


def _door_geometry(box: QRect) -> Tuple[float, float, float, float, float]:
    """``(left, top, right, bottom, pen)`` of the square a door glyph may fill.

    One place decides how much room a mark keeps inside its box, so the two doors are the
    same size on the line and neither of them can grow into its neighbour's pixels.
    """
    side = float(min(box.width(), box.height()))
    pen = max(1.0, min(DOOR_PEN, side / 11.0))
    cx = float(box.center().x()) + 0.5
    cy = float(box.center().y()) + 0.5
    half = side * 0.32
    return cx - half, cy - half, cx + half, cy + half, pen


def paint_browse(target, box: QRect, color: str = BLACK) -> None:
    """A page with a turned corner: the door that goes and picks a file.

    The outline is one closed path and the fold is one short path inside it, so the mark is
    a sheet rather than two rectangles that happen to overlap.  Vector for the same reason
    the eye and the reset ring are (CONTRACT.md 10.46): a ``fillRect`` staircase at 14 px
    reads as a low resolution bitmap on the 1.75x panel the app ships against.
    """
    left, top, right, bottom, pen = _door_geometry(box)
    cut = (right - left) * 0.38
    painter, owns = _vector_painter_for(target)
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setPen(QPen(QColor(color), pen, Qt.SolidLine, Qt.FlatCap, Qt.MiterJoin))
    painter.setBrush(Qt.NoBrush)
    page = QPainterPath()
    page.moveTo(left, top)
    page.lineTo(right - cut, top)
    page.lineTo(right, top + cut)
    page.lineTo(right, bottom)
    page.lineTo(left, bottom)
    page.closeSubpath()
    painter.drawPath(page)
    fold = QPainterPath()
    fold.moveTo(right - cut, top)
    fold.lineTo(right - cut, top + cut)
    fold.lineTo(right, top + cut)
    painter.drawPath(fold)
    painter.restore()
    if owns:
        painter.end()


def paint_clear(target, box: QRect, color: str = BLACK) -> None:
    """A crossed-out box: the door that takes the texture off the slot and leaves it empty.

    The bare cross is :func:`close_pixmap` and belongs to a dock title bar, so this door
    draws the cross inside the outline of the thing it empties: the mark says "nothing
    here", which is what the slot ends up shading with, and not "go away".
    """
    left, top, right, bottom, pen = _door_geometry(box)
    inner = (right - left) * 0.26
    painter, owns = _vector_painter_for(target)
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setPen(QPen(QColor(color), pen, Qt.SolidLine, Qt.FlatCap, Qt.MiterJoin))
    painter.setBrush(Qt.NoBrush)
    painter.drawRect(QRectF(left, top, right - left, bottom - top))
    painter.drawLine(QPointF(left + inner, top + inner), QPointF(right - inner, bottom - inner))
    painter.drawLine(QPointF(right - inner, top + inner), QPointF(left + inner, bottom - inner))
    painter.restore()
    if owns:
        painter.end()


def browse_pixmap(size: int = 14, color: str = BLACK,
                  scale: float = PIXEL_SUPERSAMPLE) -> QPixmap:
    """The file door on its own transparent square, at ``scale`` x its logical size."""
    side = _square(size)
    canvas = _high_res_canvas(side, scale)
    paint_browse(canvas, QRect(0, 0, side, side), color)
    return canvas


def clear_pixmap(size: int = 14, color: str = BLACK,
                 scale: float = PIXEL_SUPERSAMPLE) -> QPixmap:
    """The emptying door on its own transparent square, at ``scale`` x its logical size."""
    side = _square(size)
    canvas = _high_res_canvas(side, scale)
    paint_clear(canvas, QRect(0, 0, side, side), color)
    return canvas


def browse_icon(color: str = BLACK, sizes: Sequence[int] = ICON_SIZES) -> QIcon:
    return _icon_for(lambda size, ink: browse_pixmap(size, ink), color, sizes)


def clear_icon(color: str = BLACK, sizes: Sequence[int] = ICON_SIZES) -> QIcon:
    return _icon_for(lambda size, ink: clear_pixmap(size, ink), color, sizes)


#: Dock button object names Qt gives the two title bar buttons, with the glyph each one gets.
CLOSE_BUTTON_NAME = "qt_dockwidget_closebutton"
FLOAT_BUTTON_NAME = "qt_dockwidget_floatbutton"
TITLEBAR_BUTTONS = (
    (CLOSE_BUTTON_NAME, close_icon),
    (FLOAT_BUTTON_NAME, float_icon),
)

#: One ``QIcon`` per title button, built on first use.  The glyph color is the palette's ink,
#: which does not follow the accent, so a cached icon cannot go stale on a theme change.
#: Identity is what makes the arming cheap: ``QAbstractButton::setIcon`` returns immediately
#: when handed the icon the button already holds, so re-arming after every polish costs a
#: dictionary lookup rather than a repaint.
_titlebar_icons: Dict[str, QIcon] = {}


def titlebar_icon(name: str) -> Optional[QIcon]:
    """The theme's glyph for one dock title button, by Qt's own object name."""
    icon = _titlebar_icons.get(name)
    if icon is not None:
        return icon
    for button_name, factory in TITLEBAR_BUTTONS:
        if button_name == name:
            icon = factory()
            _titlebar_icons[name] = icon
            return icon
    return None


def titlebar_buttons(dock) -> list:
    """The two title bar buttons ``dock`` has, in Qt's own order, as living widgets.

    Looked up by the object names Qt gives them, so nothing here depends on where in the dock's
    child list they sit or on a private class being reachable.
    """
    found = []
    for name, _factory in TITLEBAR_BUTTONS:
        for button in dock.findChildren(QAbstractButton, name):
            found.append(button)
            break
    return found


def is_armed(button) -> bool:
    """Whether ``button`` holds the theme's glyph for its own object name.

    Compared by ``QIcon.cacheKey()``, which is a value: ``QIcon.__eq__`` in PySide6 falls back to
    Python wrapper identity and every ``button.icon()`` call returns a new wrapper, so ``==`` says
    no about an icon that is sitting in place.
    """
    icon = titlebar_icon(str(button.objectName()))
    return icon is not None and button.icon().cacheKey() == icon.cacheKey()


class _TitlebarArm(QObject):
    """One dock title button's guard against Qt taking the theme glyph back.

    ``QDockWidget`` refreshes its two title buttons from ``style()->standardIcon()`` when it is
    floated, un-floated or re-polished, and it does that after the dock's own event has been
    handled, so the arming in :func:`arm_titlebar` alone leaves the platform's grey pixmap in the
    floating state (``cache/p16_arm4.log``).  A filter runs before the button's handler, so the
    icon installed here is the icon the following paint draws.

    ``eventFilter`` has to be a no-op while the glyph is in place: ``setIcon`` posts an ``update``,
    so an unconditional arm on ``QEvent.Paint`` is a repaint loop.  That is what the cache-key
    comparison buys, and it is why the comparison is not ``button.icon() != self.icon`` -- PySide6
    says that is true on every call, which is the loop.
    """

    def __init__(self, icon: QIcon, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.icon = icon
        self.key = icon.cacheKey()

    def eventFilter(self, obj, event):  # noqa: N802 - Qt naming
        if event.type() in _ARM_EVENTS and obj.icon().cacheKey() != self.key:
            obj.setIcon(self.icon)
        return False


def arm_titlebar(dock) -> int:
    """Put the theme's glyphs on a dock's own title buttons and say how many were armed.

    ``QDockWidget`` builds the two buttons itself and refreshes their icons from
    ``style()->standardIcon()`` on every style change, which is why an icon handed to a button
    once disappears the next time the sheet moves.  Re-arming after the event has been handled is
    what keeps the corner drawn, and it is cheap: two ``findChildren`` lookups, a cache-key
    comparison that skips the ``setIcon`` when the glyph is already in place, and one guard filter
    per button that is installed once.

    An application-wide ``QProxyStyle`` was measured as the alternative and rejected: it puts a
    Python override under *every* style query the whole ui makes, which cost +52 ms on 1.3 s of
    widget-heavy cases (a paired run, ``cache/p16_paired.log``) inside a suite whose budget has
    no 0.3 s of slack in it.  Arming the dock that needs it costs nothing elsewhere.
    """
    armed = 0
    for button in titlebar_buttons(dock):
        icon = titlebar_icon(str(button.objectName()))
        if icon is None:
            continue
        if not is_armed(button):
            button.setIcon(icon)
        if not button.property(ARMED_ATTRIBUTE):
            button.setProperty(ARMED_ATTRIBUTE, True)
            button.installEventFilter(_TitlebarArm(icon, button))
        armed += 1
    return armed


def combo_arrow_rect(combo: QComboBox) -> QRect:
    """The rectangle ``combo``'s arrow belongs in, as its own style reports it.

    Read from ``SC_ComboBoxArrow`` so the painted arrow and the hit area the style
    computes cannot drift apart.  The option is filled by the widget, which means a sheet
    change moves this rectangle together with the drop-down it describes.
    """
    option = QStyleOptionComboBox()
    combo.initStyleOption(option)
    rect = combo.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, option,
                                        QStyle.SubControl.SC_ComboBoxArrow, combo)
    if not rect.isValid():
        return QRect()
    return rect


class ThemedComboBox(QComboBox):
    """A combo box that paints the theme's own arrow into its drop-down.

    The arrow cannot come from QSS: ``QStyleSheetStyle`` does not delegate the combo arrow
    to the base style, so a sheet that styles ``QComboBox::drop-down`` leaves the area
    empty unless it names an image file -- and 10.32 forbids a new asset directory.
    Painting after ``super()`` also covers whatever a future sheet draws, so the widget is
    the last word on what the affordance looks like.
    """

    #: The arrow color, the one theme color that reads on both the light panel and the
    #: overlay's black one.  Overridable per instance for a surface that wants ink.
    arrow_color = ACCENT

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        QComboBox.__init__(self, parent)
        # ``QComboBox`` is born ``Qt.WheelFocus``, which is ``Qt.StrongFocus`` and one more bit:
        # Qt's instruction to put the cursor in the box when the wheel rolls over it.  The notch
        # itself is handed on by :meth:`wheelEvent` below, but a hover still focused the box --
        # and ``dock_manager`` reads the focused widget to decide which panel ``Ctrl+W`` closes.
        # StrongFocus keeps the tab order and the click and drops the wheel's bit (10.53).
        self.setFocusPolicy(Qt.StrongFocus)

    def paintEvent(self, event):  # noqa: N802 - Qt naming
        super().paintEvent(event)
        rect = combo_arrow_rect(self)
        if rect.width() < 5 or rect.height() < 3:
            return
        paint_arrow(self, rect, self.arrow_color)

    def wheelEvent(self, event):  # noqa: N802 - Qt naming
        """Hand the wheel past the box instead of turning it (CONTRACT.md 10.53).

        ``QComboBox`` moves one entry per notch that lands on it, so scrolling a long property
        list with the pointer over the Shading Model row swapped the shading model and rebuilt
        every parameter under it -- a hover rewrote the asset.  The arrow, the popup and the
        keyboard stay the ways in.
        """
        event.ignore()


def make_combo(parent: Optional[QWidget] = None) -> ThemedComboBox:
    """Build the app's combo box: a :class:`ThemedComboBox`, with the theme's own arrow."""
    return ThemedComboBox(parent)


# -------------------------------------------------------------------- spin arrows
#
# Two marks the panel restyle asks for: the pair a number field is missing, and the one fold
# glyph a collapsible heading turns.  Both are drawn here for the combo's reason, which the
# module docstring records, and both are the file's own triangle rather than a new shape.

#: The smallest button cell this module will paint into.  ``QAbstractSpinBox`` answers
#: 14x8 for these two subcontrols in a 22 px field, and ``QStyleSheetStyle`` answers 16x16 in
#: the 36 px field the committed sheet's ``padding: 6px`` grows that same field to; both are
#: well above these floors.  Anything under them is a style that is not reserving the strip,
#: and a triangle painted on a rectangle the widget does not have is worse than the empty box.
SPIN_MIN_W = 5
SPIN_MIN_H = 4

#: Half the base and the rise of one spin arrow, in logical pixels, so the drawn mark is
#: ``2 * SPIN_HALF`` across by ``2 * SPIN_RISE`` tall -- the roughly 7 x 5 of ink the panel's
#: 14 px button strip asks for.  :func:`_spin_mark` only ever shrinks them, never grows them, so
#: a narrow cell loses air rather than losing its border.
#:
#: Squat on purpose, unlike the outline's equilateral fold triangle (10.47): the two cells are
#: stacked inside one field, so a mark as tall as it is wide would land the up arrow's point on
#: the down arrow's base and read as one hourglass.  Hairlines are out for the reason the fold
#: triangle is a filled path (10.44): the defect being replaced is an empty box, and the outline
#: of an arrow is barely more legible than no arrow at all.
SPIN_HALF = 3.6
SPIN_RISE = 2.4


def spin_arrow_rects(spin) -> Tuple[QRect, QRect]:
    """``(up, down)``: the two button rectangles ``spin``'s own style reserves for its arrows.

    Read from ``SC_SpinBoxUp`` and ``SC_SpinBoxDown`` -- the two subcontrols
    ``CC_SpinBox`` answers for, and what ``QAbstractSpinBox`` hit-tests its buttons against --
    for the reason :func:`combo_arrow_rect` reads ``SC_ComboBoxArrow``: the painted glyph and
    the area Qt tests have to come out of one query, or a sheet change moves the button and
    leaves the triangle where the old one was.  An unusable answer comes back as a null
    rectangle rather than a guessed one, which is what :func:`paint_spin_arrows` skips on.
    """
    option = QStyleOptionSpinBox()
    spin.initStyleOption(option)
    style = spin.style()
    complex_control = QStyle.ComplexControl.CC_SpinBox
    out = []
    for sub in (QStyle.SubControl.SC_SpinBoxUp, QStyle.SubControl.SC_SpinBoxDown):
        rect = style.subControlRect(complex_control, option, sub, spin)
        out.append(rect if rect.isValid() else QRect())
    return out[0], out[1]


def _spin_cell(rect: QRect) -> bool:
    """Whether ``rect`` is a button cell big enough to hold a mark worth drawing."""
    return (rect.isValid() and rect.width() >= SPIN_MIN_W
            and rect.height() >= SPIN_MIN_H)


def _spin_path(half: float, rise: float) -> QPainterPath:
    """One triangle: a flat base across the top edge, the point ``rise`` below it.

    Three straight edges, no curve and no rounded corner (10.32), built about the same
    centred origin as :func:`_fold_path` so a half turn is the other arrow rather than a
    second hand written vertex list that can drift from the first.
    """
    path = QPainterPath()
    path.moveTo(-half, -rise)
    path.lineTo(half, -rise)
    path.lineTo(0.0, rise)
    path.closeSubpath()
    return path


def _spin_mark(rect: QRect) -> Tuple[float, float]:
    """``(half_base, rise)`` a spin arrow gets inside ``rect``, capped by :data:`SPIN_HALF`.

    Clamped to the cell instead of fixed to it: a spin box the user made taller gets an arrow
    that grows with the cell up to the size this module stands behind, and a cell narrower
    than that gets a smaller mark rather than one clipped by its own button's border.
    """
    half = max(2.0, min((float(rect.width()) - 2.0) / 2.0, SPIN_HALF))
    rise = max(1.4, min((float(rect.height()) - 2.0) / 2.0, SPIN_RISE))
    return half, rise


def paint_spin_arrows(target, up: QRect, down: QRect, color: str = BLACK) -> None:
    """Fill the up triangle into ``up`` and the down triangle into ``down``.

    ``target`` is a widget or an already open ``QPainter``, which is what lets one routine
    land in a ``paintEvent``, in a delegate and on a pixmap (see :func:`_painter_for`).  A
    cell that is missing, null or smaller than :data:`SPIN_MIN_W` by :data:`SPIN_MIN_H` is
    skipped rather than guessed at, so a style that stops reserving the strip costs an empty
    button and never a triangle painted over the digits.
    """
    painter, owns = _vector_painter_for(target)
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(color))
    for rect, turn in ((up, 180.0), (down, 0.0)):
        if not _spin_cell(rect):
            continue
        half, rise = _spin_mark(rect)
        center = rect.center()
        painter.save()
        # The origin goes on the centre of the centre pixel, as in ``_paint_fold``, so the
        # half turn that produces the up arrow lands the mark on the same rows the down arrow
        # covers and the pair stays symmetric inside the cell.
        painter.translate(float(center.x()) + 0.5, float(center.y()) + 0.5)
        if turn:
            painter.rotate(turn)
        painter.drawPath(_spin_path(half, rise))
        painter.restore()
    painter.restore()
    if owns:
        painter.end()


class ThemedDoubleSpinBox(QDoubleSpinBox):
    """A spin box that paints the theme's own square arrows and hands the wheel past itself.

    The arrows are the defect: the sheet gives each button 14 px of ``bg_alt`` and a black
    border, and the glyph ``QStyleSheetStyle`` delegates into that box is invisible at this
    theme's metrics, so a row of number fields reads as a column of empty white boxes.  They
    are painted after ``super()`` for the combo's reason -- the widget is the last word on
    what its own affordance looks like -- and at the rectangles the style itself reports, so
    the mark and the hit area move together (CONTRACT.md 10.32, 10.46).

    The wheel is the other half, and it is 10.53's, not a style choice: these fields sit in a
    scroll list, and a notch meant for the list arrived at whatever row the pointer happened
    to cross.  A plain ``QDoubleSpinBox`` answers that notch by stepping -- one notch moved a
    shipped field from 1.000 to 1.010 and wrote it through to the asset.  ``ignore`` rather
    than ``accept`` is what keeps the notch useful, because Qt's rule for this event is that an
    ignored wheel goes on to the parent widget, and the parent here is the list being scrolled.

    ``Qt.StrongFocus`` is the same bit-for-bit argument :meth:`ThemedComboBox.__init__` makes:
    a spin box is born ``Qt.WheelFocus`` -- ``StrongFocus`` plus the bit that tells Qt to put
    the caret in the field when the wheel rolls over it -- so the value was safe while the
    cursor still arrived in a number nobody meant to edit, and ``dock_manager`` reads that
    focus to decide which panel ``Ctrl+W`` closes.
    """

    #: Ink of the arrows, the theme's own foreground.  Overridable per instance for a field
    #: that sits on a surface the accent belongs to.
    arrow_color = theme.PALETTE["fg"]

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        QDoubleSpinBox.__init__(self, parent)
        self.setFocusPolicy(Qt.StrongFocus)

    def paintEvent(self, event):  # noqa: N802 - Qt naming
        super().paintEvent(event)
        up, down = spin_arrow_rects(self)
        paint_spin_arrows(self, up, down, self.arrow_color)

    def wheelEvent(self, event):  # noqa: N802 - Qt naming
        """Hand the wheel to the list instead of turning the number (CONTRACT.md 10.53)."""
        event.ignore()


# ----------------------------------------------------------------------- chevron
#
# The heading mark is the outline's fold triangle with a different job, so it inherits the
# fold's geometry rather than getting its own: ``_fold_span`` decides the size from the box,
# the mark is square cornered on three straight edges, and the two states are one path turned
# through a quarter rather than two shapes that happen to point differently.


def paint_chevron(target, box: QRect, color: str = BLACK,
                  collapsed: bool = True) -> None:
    """Fill a heading's fold mark inside ``box``: right when collapsed, down when open.

    One call to :func:`_paint_fold`, with the quarter turn :func:`paint_right_arrow` uses for a
    collapsed branch and the plain down form :func:`paint_arrow` uses for an open one, so the
    two states of a section heading are congruent by construction -- one triangle, two
    orientations, no second vertex list to keep in step.  That is also what keeps the mark free
    of circular geometry: three straight edges, no arc and no rounded corner, in whatever
    single theme color the caller names.

    ``target`` takes a widget, an open painter or a canvas, exactly as :func:`paint_arrow`
    does, because a heading has to draw itself inside a ``paintEvent`` that already holds one
    painter on the widget.
    """
    _paint_fold(target, box, color, -90.0 if collapsed else 0.0)


def chevron_pixmap(size: int = 12, color: str = BLACK, collapsed: bool = True,
                   scale: float = PIXEL_SUPERSAMPLE) -> QPixmap:
    """The heading mark on its own transparent square, at ``scale`` x its logical size."""
    side = _square(size)
    canvas = _high_res_canvas(side, scale)
    paint_chevron(canvas, QRect(0, 0, side, side), color, collapsed)
    return canvas


def chevron_icon(color: str = BLACK, collapsed: bool = True,
                 sizes: Sequence[int] = ICON_SIZES) -> QIcon:
    """One ``QIcon`` carrying the heading mark at every size Qt may ask for."""
    return _icon_for(lambda size, ink: chevron_pixmap(size, ink, collapsed), color, sizes)
