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
"""

from __future__ import annotations

from typing import Dict, Optional, Sequence

from PySide6.QtCore import QObject, QEvent, QRect, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QAbstractButton, QComboBox, QStyle, QStyleOptionComboBox, QWidget,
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


def paint_arrow(target, box: QRect, color: str = ACCENT,
                rows: Optional[int] = None) -> None:
    """Fill a down arrow inside ``box`` of ``target`` with exact ``color`` pixels.

    ``target`` is anything Qt can open a painter on, because the same taper has to land in
    a pixmap (:func:`arrow_pixmap`), directly on a widget
    (:meth:`ThemedComboBox.paintEvent`) and on the painter a delegate was handed
    (:meth:`atreeviewer.ui.hierarchy_outline.HierarchyOutlineDelegate.paint`).  Rows of
    decreasing width rather than a polygon: the row loop says exactly which pixels the
    acceptance gate then counts, and it cannot anti-alias.

    ``rows`` defaults from the box height, so a 22px combo and a 34px one both get an arrow
    that fills its strip instead of a fixed 4px sliver.  The width tapers to a point over
    those rows, which is what separates this from the filled rectangle the old
    transparent-border rule painted.
    """
    painter, owns = _painter_for(target)
    ink = QColor(color)
    usable_rows = int(rows) if rows else max(3, min(7, box.height() // 3))
    usable_rows = max(1, min(usable_rows, box.height()))
    widest = max(3, box.width() - 4)
    if widest % 2 == 0:
        widest -= 1
    widest = min(widest, usable_rows * 2 + 1)
    center = box.center().x()
    top = box.center().y() - (usable_rows // 2)
    max_half = (widest - 1) // 2
    step = max(1, max_half // max(1, usable_rows - 1))
    for row in range(usable_rows):
        half = max_half - row * step
        if half < 0:
            break
        painter.fillRect(QRect(center - half, top + row, half * 2 + 1, 1), ink)
    if owns:
        painter.end()


def arrow_pixmap(size: int = 12, color: str = ACCENT) -> QPixmap:
    """A down pointing triangle as a standalone pixmap."""
    side = _square(size)
    canvas = _transparent(side)
    paint_arrow(canvas, QRect(0, 0, side, side), color)
    return canvas


def paint_right_arrow(target, box: QRect, color: str = BLACK,
                     cols: Optional[int] = None) -> None:
    """Fill a right pointing triangle inside ``box``: a collapsed branch marker.

    The same taper as :func:`paint_arrow`, turned a quarter turn by running the loop
    over columns instead of rows.  CONTRACT.md 10.32 rules out ``image:`` for this, the
    style's own ``::branch`` indicator is one of the transparent-border subcontrols that
    measurably paint as a filled box, and a `QTreeView` delegate has to know the glyph's
    rectangle anyway to hit-test it, so the outline draws its own fold marker here.
    """
    painter, owns = _painter_for(target)
    ink = QColor(color)
    usable = int(cols) if cols else max(3, min(7, box.width() // 3))
    usable = max(1, min(usable, box.width()))
    tallest = max(3, box.height() - 4)
    if tallest % 2 == 0:
        tallest -= 1
    tallest = min(tallest, usable * 2 + 1)
    center = box.center().y()
    left = box.center().x() - (usable // 2)
    max_half = (tallest - 1) // 2
    step = max(1, max_half // max(1, usable - 1))
    for column in range(usable):
        half = max_half - column * step
        if half < 0:
            break
        painter.fillRect(QRect(left + column, center - half, 1, half * 2 + 1), ink)
    if owns:
        painter.end()


def paint_eye(target, box: QRect, color: str = BLACK, open: bool = True) -> None:
    """Fill an eye glyph inside ``box``: the outline's node visibility toggle.

    A rectangular lid with a square pupil, and a closed lid as one flat band with no
    pupil.  Only rectangles and the three theme colors, which is what 10.32 allows and
    what keeps the acceptance gate's exact-byte counts meaningful: a curved lid would
    need anti-aliasing, and an anti-aliased edge produces colors that are not in
    :data:`atreeviewer.ui.theme.PALETTE`.
    """
    painter, owns = _painter_for(target)
    ink = QColor(color)
    width = max(6, box.width() - 2)
    height = max(4, min(box.height() - 2, (width * 3) // 4))
    left = box.center().x() - width // 2
    top = box.center().y() - height // 2
    thickness = max(1, height // 6)
    painter.fillRect(QRect(left, top, width, thickness), ink)
    painter.fillRect(QRect(left, top + height - thickness, width, thickness), ink)
    painter.fillRect(QRect(left, top, thickness, height), ink)
    painter.fillRect(QRect(left + width - thickness, top, thickness, height), ink)
    if open:
        side = max(2, height // 2)
        painter.fillRect(QRect(left + (width - side) // 2, top + (height - side) // 2,
                               side, side), ink)
    else:
        band = max(1, thickness)
        painter.fillRect(QRect(left + thickness, top + (height - band) // 2,
                               max(0, width - 2 * thickness), band), ink)
    if owns:
        painter.end()


def eye_pixmap(size: int = 14, color: str = BLACK, open: bool = True) -> QPixmap:
    """The eye glyph on its own transparent square, for a button that needs an icon."""
    side = _square(size)
    canvas = _transparent(side)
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

    def paintEvent(self, event):  # noqa: N802 - Qt naming
        super().paintEvent(event)
        rect = combo_arrow_rect(self)
        if rect.width() < 5 or rect.height() < 3:
            return
        paint_arrow(self, rect, self.arrow_color)


def make_combo(parent: Optional[QWidget] = None) -> ThemedComboBox:
    """Build the app's combo box: a :class:`ThemedComboBox`, with the theme's own arrow."""
    return ThemedComboBox(parent)
