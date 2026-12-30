"""One line of three numeric components with a single shared stepper (owner: dev11).

The Advanced Render panel's colour and direction rows each carry three numeric fields, and on
main each of them is a buttoned ``QDoubleSpinBox``.  Measured on the committed sheet, one of
those boxes cannot be pushed under ~119 px however hard its stylesheet is squeezed, because
the floor is ``QAbstractSpinBox``'s "seven m's" content assumption and not the digits: a colour
row therefore asks for 606..614 logical px and the panel's viewport is 332 wide (the 332 is the
framed measuring window's own client area; 10.114 replaced it with 324 on the unmapped window and
ruling 10.116's floor has since taken the panel to 432).  Three boxes
with their buttons switched off land at 237, which is still not enough once the 150 px label
column and the row's two marks are paid for.  This module is the shape that does fit, and it
fits because of one observation: **a row of three fields needs one stepper, not three.**  The
three button columns of the shipped row are 45 px of chrome that step whichever field the
caret is in anyway.

Three rulings bound the design and none of them is negotiable:

* **one line, always.**  No second row, no wrapped composite, no "label above, fields below".
  :meth:`VectorTriple.sizeHint` and :meth:`VectorTriple.minimumSizeHint` are the same width and
  :data:`FIELD_H` tall, the widget's height policy is ``Fixed``, and nothing in this file can
  add a line to anything.
* **150 px of label, unchanged.**  The triple never draws a label and never reserves a column
  for one, so the panel's :data:`atreeviewer.ui.material_editor.ROW_LABEL_W` stays the only
  label measure in the row.
* **no per-field identity, and none of it hidden in a tooltip.**  The ``X `/``Y `/``Z `` prefixes
  are deleted outright.  What is left is the order (see :data:`ORDINALS` and the note under
  "which is which" below), and the focus ring the committed sheet already paints.

Layering (CONTRACT.md section 7): this is a ``ui`` module, so it imports Qt and its ``ui``
siblings.  It imports :mod:`atreeviewer.render` nowhere at all -- not even at call time.  A
triple takes a range, a decimal count, a step and three numbers, and a parameter table can be
turned into those five things by whoever owns the table, which keeps this file buildable against
a tree with no render package in it.

Nothing in this file calls ``setEnabled``, ``setDisabled`` or ``setReadOnly``, and an ast walk
in ``tests/test_arp_vector.py`` says so, following the same rule ``tests/test_arp_sections.py``
holds ``arp_sections.py`` to.
"""

from __future__ import annotations

from typing import Any, List, Optional, Sequence, Tuple

from PySide6.QtCore import QEvent, QObject, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QSizePolicy,
    QSpacerItem,
    QWidget,
)

from . import icons
from . import theme

#: The three components, in the order they are laid out left to right.  These strings are the
#: widget's own vocabulary and appear in exactly one place: the ordinal used to name a field to
#: an assistive technology (``component 1``, never ``X``).  They are *not* drawn, titled,
#: prefixed or tooltiped anywhere, which is the ruling.
ORDINALS = ("1", "2", "3")

#: One component field's height: :data:`theme.CONTROL_H`, the same figure the row's swatch and
#: reset marks are already built at (``advanced_render.SWATCH_PX + 6`` by ``theme.CONTROL_H``), so
#: the triple is the height the rest of its own row already is.
FIELD_H = theme.CONTROL_H

#: Air a component field is allowed to keep.  It is a *sizing* allowance and not painted air: the
#: triple places its three fields side by side, so the only blank it spends is the remainder the
#: third field's width cannot absorb, and that remainder sits between the last field and the
#: strip.  Three is the figure the panel's certified row demand is built from -- an axis floor of
#: 52 plus two of these makes the direction row's 178 px triple and therefore its 425 px line --
#: and it is kept in the arithmetic unchanged so the direction row stays narrower than the colour
#: row's 432.  What used to make it a drawn seam is now made by the two borders a neighbour pair
#: brings with it, which is also what a colour row's hand-placed cells do.
FIELD_GAP = 3

#: Air the composite keeps inside itself, per side, so a field's border is not the row's edge.
#: This is :data:`advanced_render._FRAME_W` seen from this side: the colour row's cells are inset
#: by one pixel of frame, and a triple whose fields start at column 0 would paint its first box
#: one pixel to the left of the box above it.
#:
#: One of these plus :data:`STRIP_W` is the same 17 px ``advanced_render.SPIN_STRIP_W +
#: 2 * advanced_render._FRAME_W`` charges for the direction rows' arrow column -- the other side
#: of the composite invariant the two UI files share, held together by
#: ``tests/test_arp_ui_rules.py``.
FIELD_INSET = 1

#: Height of one component field.  ``FIELD_H`` minus the inset above top and bottom, which is the
#: height :class:`atreeviewer.ui.advanced_render._ARPCell` paints at
#: (``ROW_BAND_H - 2 * _FRAME_W``): 20 inside a 22 row.  A field left at 22 while its neighbour
#: column is 20 is the second half of the same visible split as an x offset.
CELL_H = FIELD_H - 2 * FIELD_INSET

#: Width of the shared stepper.  The committed sheet already spends exactly this much on a
#: combo box's drop-down (``QComboBox::drop-down { width: 16px }``) and 14 px on a spin box's own
#: buttons, so one column of 16 is a width the theme has already decided a stepper gets.
#:
#: One pixel wider than :data:`advanced_render.SPIN_STRIP_W`, on purpose: the direction row's
#: strip sits inside a frame that costs a pixel on each side while this one is charged with the
#: single :data:`FIELD_INSET` instead, and only while ``advanced_render.SPIN_STRIP_W +
#: 2 * advanced_render._FRAME_W`` keeps equalling :data:`FIELD_INSET` + :data:`STRIP_W` (17) do
#: the two composites split one row width into the same thirds.  The pixel between the two
#: strips' own widths is the ruled seam
#: ``test_every_number_box_of_a_role_is_one_size_across_the_panel`` in
#: ``tests/test_advrender_panel.py`` reports rather than spends.
STRIP_W = 16

#: Ink of the strip's two cells, and of the line between them.  Both are palette roles: the cell
#: takes the same fill the sheet gives ``QSpinBox::up-button``, and the divider takes the same
#: ``border_soft`` the sheet gives that button's own ``border-bottom``.
STRIP_FILL = "bg_alt"
STRIP_EDGE = "border"
STRIP_SPLIT = "border_soft"

#: The strip's two states that are not its rest state, again by role rather than by literal:
#: ``hover`` is what the sheet washes an interactive control in, and ``accent_dim`` is the
#: palette's declared pressed sibling of the accent.
STRIP_HOVER = "hover"
STRIP_PRESS = "accent_dim"

#: Hold-to-repeat timing, in milliseconds: the pause before a held cell starts stepping, and the
#: interval after that.  ``QAbstractSpinBox`` uses 400/60 for its own buttons; the strip keeps
#: those two numbers so a held stepper moves at the speed the rest of the app moves at.
STRIP_HOLD_MS = 400
STRIP_REPEAT_MS = 60

#: Horizontal padding one component field gets, in place of the sheet's uniform
#: ``padding: {SPACING}px``.  This is the hack the ruling sanctions, and it is an honest one: a
#: field that shows five digits and a sign does not need six pixels of air on each side, and the
#: pixels saved per field are what the row is short of.  See :data:`FIELD_SHEET`.
FIELD_PAD_X = 3

#: Border allowance per side, taken as the *focused* width.  The sheet frames a field with
#: ``1px solid border`` and ``2px solid accent`` once it holds focus, and a field sized for the
#: 1 px case loses one pixel of text on every one of them the moment the caret arrives.
FIELD_FRAME_W = 2

#: Air the digits keep beyond an exact fit, and the reason it is not zero.  ``le = width -
#: 2 * (border + padding)``, and a field sized as ``digits + 2 * (padding + border)`` therefore
#: hands its text area back at exactly the width of its text in the *focused* state -- measured
#: on a 40 px colour field: 28 px of line edit for 28 px of digits.  That is a fit with nothing to
#: spare, and the caret is drawn on the first glyph's own column, so the last digit of a number
#: being typed is the pixel that goes.  Two pixels is the smallest amount that measured clean.
FIELD_SLACK = 2

#: What one field costs in chrome beyond its digits: padding, border and the slack above.
FIELD_CHROME = 2 * (FIELD_PAD_X + FIELD_FRAME_W) + FIELD_SLACK

#: The one stylesheet this module sets on a field.  Two rules, both of which the module then
#: measures against, and no color at all -- the committed sheet's fills, inks, borders and focus
#: ring are left exactly as they are so a triple cannot look like it came from another
#: application.  ``image:`` and ``url(`` appear in no sheet set here (CONTRACT.md 10.32),
#: ``border-radius`` is only ever 0 (the theme's :data:`theme.UNIVERSAL` rule already flattens
#: the app), and there is no circle anywhere: the strip's cells are rectangles and its marks are
#: :func:`atreeviewer.ui.icons.paint_spin_arrows`, three straight edges each.
#:
#: ``min-height: 0px`` rather than :data:`FIELD_H`, because a QSS ``min-height`` is a *content*
#: height and the box grows by its own padding and border on top of it: asked for 22, the field
#: came back 24 and hung two pixels below the row it was built to sit in.  The height is
#: ``setFixedHeight(CELL_H)``'s to give, which is the band the row leaves inside its own inset.
#:
#: ``QLineEdit`` is deliberately absent from this rule even though the field contains one.  A
#: ``QAbstractSpinBox`` holds a child ``QLineEdit``, and the committed sheet's
#: ``QLineEdit, QSpinBox, ... { padding: {SPACING}px; }`` list matches that child by its own class
#: name -- so a field whose outer padding was cut to three pixels still lost six more on each
#: side *inside* it.  Measured on a 44 px field with the rule written here and the same rule
#: nested in the field's own sheet: the digits start at column 6 either way.  A parent's sheet
#: does not outrank the application's for a child widget; only the child's own does.  That is
#: what :data:`FIELD_EDIT_SHEET` is for.
FIELD_SHEET = "QAbstractSpinBox { padding: 0px %dpx; min-height: 0px; }" % FIELD_PAD_X

#: Set on the field's own line edit, for the reason :data:`FIELD_SHEET` records.  This is the
#: difference between a colour field that reads ``0.63`` and one that reads ``0.634``.
FIELD_EDIT_SHEET = "QLineEdit { padding: 0px; min-height: 0px; border: none; }"


def component_text(value: float, places: int) -> str:
    """The digits a field shows for ``value`` at ``places`` decimals.

    This is ``QDoubleSpinBox``'s own spelling, which is ``%.<places>f`` unless a group separator
    is shown, and this module never shows one.  It exists so the field can ask how wide its own
    widest possible number is *before* it is on screen: ``valueToText`` is protected in the
    binding, so there is no way to ask a live spin box what it would print without setting its
    value and reading it back -- which is a side effect a sizing function should not have.
    """
    return "%.*f" % (max(0, int(places)), float(value))


class VectorField(icons.ThemedDoubleSpinBox):
    """One component of a triple: a spin box with its own buttons switched off.

    ``NoButtons`` is the whole width argument.  A buttoned ``QAbstractSpinBox`` answers
    ``minimumSizeHint`` of 123 px on this theme no matter what its sheet says, because the style
    reserves a button column and the widget reserves seven ``m``'s of content behind it; with the
    symbols off, the same field can be sized to its digits.  The arrows are not lost -- they move
    to :class:`StepperStrip`, which is the file's point.

    Two things the base class does are deliberately *not* kept here.

    :meth:`paintEvent` skips the base's arrow pass.  ``icons.paint_spin_arrows`` paints at the
    rectangles ``SC_SpinBoxUp``/``SC_SpinBoxDown`` report, and those two subcontrols stay
    reserved even when ``buttonSymbols`` says there are none: measured on a 30 px field, the
    style still answers ``QRect(14, 1, 15, 11)`` and ``QRect(14, 12, 15, 11)``.  Left alone, the
    base would therefore draw a pair of arrows in the middle of the digits.  This field's arrows
    live on the strip, and only there.

    :meth:`minimumSizeHint` is the field's own number rather than the style's, for the same
    reason in the other direction: the "seven m's" floor is what made 123 px, and the digits a
    range can actually produce are the honest requirement.
    """

    #: Both numbers :meth:`remeasure` reads have to exist before it runs, and they cannot be bought
    #: in the constructor: ``setStyleSheet`` on a field or on its line edit raises a style change
    #: while the object is still being built, and that arrives as :meth:`changeEvent` -- which asks
    #: for the measurement it is about to take.  Class attributes are the answer that is there first.
    _content_w = 0
    _pin_w = 0

    def __init__(self, parent: Optional[QWidget] = None, low: float = 0.0,
                 high: float = 1.0, places: int = 3, step: float = 0.1,
                 value: float = 0.0) -> None:
        icons.ThemedDoubleSpinBox.__init__(self, parent)
        self.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.setRange(float(low), float(high))
        self.setDecimals(max(0, int(places)))
        self.setSingleStep(float(step))
        self.setValue(float(value))
        # ``Expanding`` is kept for the band, not for the width: the triple pins every field to
        # one number (see :meth:`VectorTriple._pin_components`), so the equality of the three is a
        # construction of the parent and not a race the children win with a stretch factor.
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(CELL_H)
        self.setStyleSheet(FIELD_SHEET)
        # ``lineEdit()`` exists from the constructor on (``QAbstractSpinBox`` builds it before
        # ``initStyleOption`` can be asked anything), and the sheet goes on it rather than on a
        # descendant selector in the field's own sheet, which does not reach it.
        self.lineEdit().setStyleSheet(FIELD_EDIT_SHEET)
        self._content_w = 0
        self._pin_w = 0
        self.remeasure()

    def content_width(self) -> int:
        """Pixels the widest number this field's own range can show takes, digits only."""
        metrics = self.fontMetrics()
        widest = 0
        for candidate in (self.minimum(), self.maximum(), 0.0, self.value()):
            text = component_text(candidate, self.decimals())
            width = metrics.horizontalAdvance(text)
            if width > widest:
                widest = width
        return widest

    def floor_width(self) -> int:
        """The least this one field can be given without cutting a digit off its range."""
        return int(self._content_w) + FIELD_CHROME

    def set_pinned(self, width: int) -> None:
        """Fix the field to ``width`` -- or to its own floor, whichever is wider.

        This is how a triple makes its three boxes the same size at every panel width instead of
        leaving it to the remainder a :class:`QHBoxLayout` hands out, and it is the reason the
        field's ``minimumWidth()`` now reads as the painted width: a box that is pinned has one
        answer for both questions.  A ``width`` under the floor is raised to it rather than
        obeyed, because a clipped digit is worse than a row that overruns by a pixel, and the
        three fields share the triple's widest floor, so the raise keeps them equal too.
        """
        size = max(int(width), self.floor_width())
        self._pin_w = size
        self.setFixedWidth(size)

    def remeasure(self) -> int:
        """Recompute and re-assert the field's own minimum width; returns it."""
        self._content_w = self.content_width()
        if self._pin_w > 0:
            self.setFixedWidth(self._pin_w)
        else:
            self.setMinimumWidth(self._content_w + FIELD_CHROME)
        return self._content_w

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        """Re-measure when the font moves, so a DPI or theme change cannot clip a digit."""
        if event.type() in (QEvent.FontChange, QEvent.StyleChange):
            self.remeasure()
        super().changeEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt naming
        """Paint the frame and the digits, and no arrows (see the class note).

        The skip is one level of the hierarchy and not the whole base: ``QDoubleSpinBox``'s own
        paint route is untouched, so the sheet's frame, the selection and the caret all still
        arrive.  Two-argument ``super`` is how it is reached, because Shiboken qualifies the
        call it makes and so this cannot re-enter the override below it.
        """
        super(icons.ThemedDoubleSpinBox, self).paintEvent(event)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt naming
        return QSize(self._content_w + FIELD_CHROME, CELL_H)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt naming
        return QSize(self._content_w + FIELD_CHROME, CELL_H)


class StepperStrip(QWidget):
    """The row's single up/down pair, shared by all three component fields.

    It is a real control and not a decoration: two rectangles that take a press, hold-to-repeat
    at the same 400/60 ms the style uses for its own spin buttons, a wash on the cell under the
    pointer and a darker one on the cell being held.  The marks inside the cells are
    :func:`atreeviewer.ui.icons.paint_spin_arrows`, the same call and the same two rectangles
    :class:`atreeviewer.ui.icons.ThemedDoubleSpinBox` uses, so a stepper in a triple and a
    stepper in a one-number row are the same two triangles rather than two drawings that can
    drift apart.

    :meth:`cells` is the single source for both the painted rectangles and the hit test, for the
    reason ``icons.spin_arrow_rects`` gives: a glyph and the area that answers a click have to
    come out of one query or the mark moves off its button.

    ``Qt.NoFocus`` is on purpose.  The strip steps a field that already exists in the tab order,
    so as a focusable widget it would be a fourth tab stop with no value of its own -- and
    because it does not take focus itself, a click on it leaves the caret where it was, which is
    what makes "the field the strip steps" the field the person is looking at.
    """

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._held = 0          # 0 nothing, 1 the upper cell, -1 the lower one
        self._hover = 0
        self._repeat = QTimer(self)
        self._repeat.setTimerType(Qt.PreciseTimer)
        self._repeat.timeout.connect(self._on_repeat)
        # ``CELL_H`` and not ``FIELD_H``: the strip is the fourth column of the same band, and the
        # colour row's arrow column is inset by its frame exactly this much.  A 22 px strip beside
        # 20 px cells hangs one pixel above and below the box it belongs to.
        self.setFixedSize(STRIP_W, CELL_H)
        self.setFocusPolicy(Qt.NoFocus)
        self.setCursor(Qt.ArrowCursor)
        self.setAccessibleName("Step the focused component")

    # ------------------------------------------------------------- geometry
    def cells(self) -> Tuple[QRect, QRect]:
        """``(up, down)``: the two cells, split at the strip's own mid-line.

        The two halves tile the widget exactly -- no row of the strip is left outside both cells --
        because :meth:`cell_at` is written against the same split and these two rectangles are the
        one source for both the wash and the hit test.  A cell inset by one pixel on its top edge
        would leave the first row of the strip answering a press with a wash that cannot reach it,
        which is the disagreement this method exists to prevent.

        The inset the mark does need is :func:`atreeviewer.ui.icons.paint_spin_arrows`'s own: it
        centres the triangle on the rect and clamps its size to it, so a full-height cell still
        gets a mark that never touches a border pixel, and the three edges drawn after the washes
        stay visible over them.
        """
        width = self.width()
        height = self.height()
        split = max(1, height // 2)
        up = QRect(0, 0, width, split)
        down = QRect(0, split, width, max(0, height - split))
        return up, down

    def cell_at(self, y: int) -> int:
        """``1`` for the upper cell, ``-1`` for the lower, ``0`` for neither.

        The mid-line itself belongs to the lower cell, which is the half the split measure puts
        it in, so a press and the pixel it landed on can never disagree about the direction.

        The sign is the same convention :meth:`paintEvent` lays its cells out in -- ``up`` first,
        ``1``, then ``down``, ``-1`` -- and it is the direction :meth:`VectorTriple.step` hands to
        ``stepBy``.  Getting it the other way round is invisible to a screenshot and fatal to the
        control: the top arrow would subtract.  ``test_the_cells_are_the_hit_test_and_the_paint_at_once``
        is the case that holds the two together.
        """
        if y < 0 or y >= self.height():
            return 0
        return 1 if y < max(1, self.height() // 2) else -1

    # ------------------------------------------------------------ behaviour
    def pressed_cell(self) -> int:
        """Which cell is being held: ``1``, ``-1``, or ``0`` for none."""
        return self._held

    def start(self, direction: int) -> None:
        """Begin holding ``direction`` (``1`` up, ``-1`` down) and repeat after the pause."""
        self._held = 1 if direction > 0 else (-1 if direction < 0 else 0)
        self.update()
        if self._held:
            self._repeat.start(STRIP_HOLD_MS)

    def stop(self) -> None:
        """Release the strip: no cell is held and nothing is pending."""
        self._repeat.stop()
        if self._held:
            self._held = 0
            self.update()

    def _on_repeat(self) -> None:
        """Second half of hold-to-repeat: the first tick starts the fast interval, and the
        fast ticks are the ones that step."""
        owner = self.parentWidget()
        if not self._held:
            self._repeat.stop()
            return
        if self._repeat.interval() == STRIP_HOLD_MS:
            self._repeat.start(STRIP_REPEAT_MS)
            return
        if owner is not None:
            owner.step(self._held)

    # ------------------------------------------------------------ painting
    def paintEvent(self, event) -> None:  # noqa: N802 - Qt naming
        painter = QPainter(self)
        painter.save()
        width = self.width()
        height = self.height()
        painter.fillRect(0, 0, width, height, QColor(theme.PALETTE[STRIP_FILL]))
        up, down = self.cells()
        for cell, direction in ((up, 1), (down, -1)):
            if self._held == direction:
                painter.fillRect(cell, QColor(theme.PALETTE[STRIP_PRESS]))
            elif self._hover == direction:
                painter.fillRect(cell, QColor(theme.PALETTE[STRIP_HOVER]))
        # Three edges, not four: the strip's left side is the last field's own border, and
        # drawing a second line on top of it would make the join read as a gap.
        painter.setPen(QColor(theme.PALETTE[STRIP_EDGE]))
        painter.drawLine(0, 0, width - 1, 0)
        painter.drawLine(0, height - 1, width - 1, height - 1)
        painter.drawLine(width - 1, 0, width - 1, height - 1)
        painter.setPen(QColor(theme.PALETTE[STRIP_SPLIT]))
        painter.drawLine(1, max(1, height // 2), width - 1, max(1, height // 2))
        # The marks, last, so nothing above can wash over them.  Painted at the same two
        # rectangles the hit test uses and skipped by ``icons`` if either is too small, which is
        # the failure mode this file is named for: an empty box.
        icons.paint_spin_arrows(painter, up, down, theme.PALETTE["fg"])
        painter.restore()

    # ---------------------------------------------------------- interaction
    def enterEvent(self, event) -> None:  # noqa: N802 - Qt naming
        self._set_hover(self.cell_at(int(event.position().y())))
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt naming
        self._set_hover(0)
        super().leaveEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt naming
        self._set_hover(self.cell_at(int(event.position().y())))
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt naming
        if event.button() == Qt.LeftButton:
            direction = self.cell_at(int(event.position().y()))
            owner = self.parentWidget()
            if direction and owner is not None:
                owner.step(direction)
                self.start(direction)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt naming
        if event.button() == Qt.LeftButton:
            self.stop()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt naming
        """A notch over the stepper scrolls the panel, exactly as over a field (10.53).

        The strip is not editable, but it is in the way of the list, and 10.53's rule is about
        what a notch is *for*: it belongs to the scroll area, and ``ignore`` is what lets Qt walk
        it on up rather than ending here.
        """
        event.ignore()

    def _set_hover(self, direction: int) -> None:
        if self._hover == direction:
            return
        self._hover = direction
        self.update()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt naming
        """A strip that disappears while held stops repeating.

        The panel destroys its rows on release (10.42) and hides them on collapse, both of which
        can land between a press and its release.  Without this the timer keeps ticking against a
        hidden widget for the rest of the panel's life.
        """
        self.stop()
        self._set_hover(0)
        super().hideEvent(event)


class VectorTriple(QWidget):
    """Three equal numeric fields and the one stepper that serves them, on one line.

    Build it, hand it to the row's layout, and read :meth:`values`.  The widget owns its three
    fields and its strip as children, holds them as attributes only for as long as
    :meth:`dispose` has not run, and emits :attr:`values_changed` whenever any component moves.

    **Which is which.**  Nothing, and that is the decision rather than the omission.  The three
    fields are laid out in the order the shipped pipeline already uses for the triple: ``params``
    stores a colour as ``(r, g, b)`` and a direction as ``(x, y, z)``, ``abi._vector_lane`` writes
    component 0, then 1, then 2 into the packed lane, and ``params.format_value`` prints the same
    order in the CLI's and the README's triple.  A left-to-right triple whose first box is the
    first element of the stored value is therefore already documented by the asset format, and
    the letters ``X``/``Y``/``Z`` would have said nothing the storage does not.  The other two
    candidate cues were rejected on their merits: an ordinal mark in each box is per-field
    identity text under a different name, and tinting the three boxes differently would use the
    theme's one saturated color to mean something no other part of the app says.  Tab order,
    arrow-key order and :meth:`values` order are the same left-to-right order, so there is exactly
    one order to learn and it is not this widget's invention.

    **What the stepper steps.**  :meth:`target_index` -- the field that holds focus, else the
    last field that held it, else the first one -- and a press on the strip moves the caret there
    first, so the field being changed is always the one the sheet is already painting in the
    accent.  That is the positional cue, and it is free: it is the focus ring the app has always
    had.
    """

    #: Emitted with the whole triple whenever any one component changes, including while a
    #: field is being typed in.  Same shape as ``QDoubleSpinBox.valueChanged``: the panel writes
    #: the row back on this and does not have to ask which field moved.
    values_changed = Signal(tuple)

    #: A triple is three components; a fourth would be a different parameter kind.
    FIELDS = 3

    def __init__(self, parent: Optional[QWidget] = None, low: float = 0.0,
                 high: float = 1.0, places: int = 3, step: float = 0.1,
                 values: Optional[Sequence[float]] = None,
                 label: str = "") -> None:
        super().__init__(parent)
        self._disposed = False
        self._syncing = False
        self._last_index = 0
        self._label = str(label or "")

        layout = QHBoxLayout(self)
        # One pixel of the composite's own air on the left and on both bands, none on the right.
        # This is the colour composite's inset seen from this side: its cells are placed one pixel
        # inside its frame and its strip stops one pixel inside, so a field that started at column
        # 0 here would sit a pixel left of the box above it however wide the row was made.  The
        # band that is left is :data:`CELL_H`, which is what the fields and the strip are fixed to.
        layout.setContentsMargins(FIELD_INSET, FIELD_INSET, 0, FIELD_INSET)
        # No layout spacing and no per-field spacer: three boxes that have to open on the same
        # three columns as a colour row's cells are placed side by side, and the air the row keeps
        # is collected in the one expanding item before the strip, where a leftover pixel cannot
        # move a column.  The neighbours still read apart, because each box carries its own border.
        layout.setSpacing(0)
        self._fields: List[VectorField] = []
        self._cell_w = 0
        for index in range(self.FIELDS):
            value = 0.0
            if values is not None and index < len(values):
                value = float(values[index])
            field = VectorField(self, low, high, places, step, value)
            field.valueChanged.connect(self._on_field_value)
            # Focus is watched with a filter rather than by subclassing the event: the strip has
            # to know which field the caret is in, and a ``QWidget`` has no signal for it.
            field.installEventFilter(self)
            self._name_field(field, index)
            layout.addWidget(field, 1)
            self._fields.append(field)

        # Minimum zero, so at the triple's own width this item simply is not there.  Giving it
        # ``FIELD_GAP`` as a *minimum* would make the layout's total demand larger than the
        # composite it is handed, and the strip would answer by hanging off the right edge.
        layout.addItem(QSpacerItem(0, 0, QSizePolicy.Expanding, QSizePolicy.Minimum))
        self._strip = StepperStrip(self)
        layout.addWidget(self._strip, 0)

        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(FIELD_H)
        if self._label:
            self.setAccessibleName("%s, three components" % self._label)
        self.remeasure()

    # ------------------------------------------------------------------ parts
    def fields(self) -> List[VectorField]:
        """The three component fields, left to right.  Empty once disposed."""
        return list(self._fields)

    def field(self, index: int) -> VectorField:
        """One component field by position."""
        return self._fields[int(index)]

    def strip(self) -> StepperStrip:
        """The shared stepper."""
        return self._strip

    def label(self) -> str:
        """The parameter name the triple was labelled with, for assistive technology only."""
        return self._label

    def _name_field(self, field: VectorField, index: int) -> None:
        """Give one field the ordinal name it is allowed to have.

        An accessible name is read out and never drawn, so it can carry position without being
        the ``X `` prefix the ruling deletes -- and three unnamed boxes are indistinguishable to
        a screen reader, which is a worse version of the problem the prefix was solving.  The
        word is the ordinal from :data:`ORDINALS`, never an axis letter, so nothing here claims a
        meaning the caller's own parameter kind has to supply.
        """
        head = "%s " % self._label if self._label else ""
        field.setAccessibleName("%scomponent %s" % (head, ORDINALS[index]))

    # ------------------------------------------------------------------ values
    def values(self) -> Tuple[float, ...]:
        """The three components, left to right."""
        return tuple(field.value() for field in self._fields)

    def set_values(self, values: Sequence[float]) -> None:
        """Load a triple without answering as an edit.

        Three ``valueChanged`` signals out of one load is three writes back to the session for a
        value the session just handed over, so the fields are blocked for the assignment and one
        :attr:`values_changed` is emitted at the end only if something actually moved.
        """
        if self._disposed or not self._fields:
            return
        wanted = [float(v) for v in values][:self.FIELDS]
        if not wanted:
            return
        before = self.values()
        self._syncing = True
        for field, value in zip(self._fields, wanted):
            field.blockSignals(True)
            try:
                field.setValue(value)
            finally:
                field.blockSignals(False)
        self._syncing = False
        if self.values() != before:
            self.values_changed.emit(self.values())

    def set_range(self, low: float, high: float, places: Optional[int] = None,
                  step: Optional[float] = None) -> None:
        """Put every field in the same range, which is the only range a triple has."""
        if self._disposed:
            return
        for field in self._fields:
            field.setRange(float(low), float(high))
            if places is not None:
                field.setDecimals(max(0, int(places)))
            if step is not None:
                field.setSingleStep(float(step))
        self.remeasure()

    def set_step(self, step: float) -> None:
        """The amount one press on the strip moves one component."""
        if self._disposed:
            return
        for field in self._fields:
            field.setSingleStep(float(step))

    def decimals(self) -> int:
        """Decimal places every field is showing."""
        return int(self._fields[0].decimals()) if self._fields else 0

    def remeasure(self) -> int:
        """Re-read each field's own minimum; returns the triple's total width."""
        total = 0
        for field in self._fields:
            total += field.remeasure() + FIELD_CHROME
        total += FIELD_GAP * max(0, len(self._fields) - 1) + STRIP_W
        self._width = total
        self.setMinimumWidth(total)
        self._pin_components(self.width())
        return total

    def cell_width(self) -> int:
        """The width every component field was last pinned to; 0 before the first placement."""
        return int(getattr(self, "_cell_w", 0))

    def _pin_components(self, width: int) -> int:
        """Split ``width`` into three equal boxes and the strip, and pin every field to one size.

        The arithmetic is the colour composite's, to the pixel: it places its cells at
        ``(w - 15 - 2) // 3`` starting one pixel in, and this leaves ``(w - 1 - 16) // 3`` starting
        one pixel in -- the same thirds of the same 168 columns, because the strip costs one pixel
        more here and the frame costs one there.  Whatever the row's total width, the two composites
        are handed the same one (both rows pay 247 px of fixed parts, and the panel's widest row is
        the colour row), so one shared floor answers both and the Z box of a direction sits in the Z
        column of a colour.

        The leftover of the division is deliberately *not* spread over the fields: it is the price of
        dividing by three, and spending it on the air before the strip is what keeps every column
        where the colour row puts it.  A field is never pinned below its own floor either; the
        widest of the three floors wins, so an unusual range cannot clip one box while its
        neighbours stay wide.
        """
        cell = (int(width) - FIELD_INSET - STRIP_W) // 3
        fields = getattr(self, "_fields", None) or []
        for field in fields:
            cell = max(cell, field.floor_width())
        cell = max(0, cell)
        self._cell_w = cell
        for field in fields:
            field.set_pinned(cell)
        return cell

    # ------------------------------------------------------------------ sizing
    def setGeometry(self, rect) -> None:  # noqa: N802 - Qt naming
        """Pin the boxes for this width, then let the placement go through.

        ``resize`` arrives here -- Qt implements it as a ``setGeometry`` call -- which is the door
        the geometry cases in ``tests/test_arp_vector.py`` open on a widget that is not shown.
        """
        self._pin_components(int(rect.width()))
        super().setGeometry(rect)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        """Pin the boxes for the width the row's layout just handed this widget.

        The pair :meth:`setGeometry` cannot be without: ``QLayout`` places a child through Qt's own
        internal route, which is not the virtual call, so a panel that is showing and never mapped
        (CONTRACT.md 10.114) can widen its triple from 178 to 185 pixels without that override ever
        running.  A resize event is the notification that *did* arrive, and the width it reports is
        the width the cells are about to be seen at.
        """
        self._pin_components(self.width())
        super().resizeEvent(event)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt naming
        """One line, at the width the three fields' own digits need -- and never more."""
        return QSize(int(getattr(self, "_width", STRIP_W)), FIELD_H)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt naming
        return self.minimumSizeHint()

    # ------------------------------------------------------------------ stepper
    def target_index(self) -> int:
        """Which component the strip answers to.

        The focused field wins; then the last field that held focus inside this triple; then the
        first one.  The last rule is the defined default the design was asked for, and it is the
        one a person sees: before anything has been clicked, the strip belongs to the left field,
        and pressing it moves the caret there, so the default announces itself the first time it
        is used.
        """
        for index, field in enumerate(self._fields):
            if field.hasFocus():
                return index
        return self._last_index if 0 <= self._last_index < len(self._fields) else 0

    def set_target(self, index: int) -> None:
        """Move the caret to component ``index``, which is how the target is chosen by keyboard."""
        if self._disposed:
            return
        position = max(0, min(self.FIELDS - 1, int(index)))
        self._fields[position].setFocus()
        self._last_index = position

    def step(self, direction: int = 1) -> float:
        """Step the target component by one :attr:`single_step` and return its new value.

        ``QAbstractSpinBox.stepBy`` is what does the moving, so the clamp to the range, the
        rounding to the field's decimals and the wrap-free behaviour at both ends are Qt's and
        not this file's.  The target is focused first, which is what makes the accent border
        agree with the number that just changed.
        """
        if self._disposed or not self._fields:
            return 0.0
        index = self.target_index()
        field = self._fields[index]
        self._last_index = index
        if not field.hasFocus():
            field.setFocus()
        field.stepBy(int(direction) or 1)
        return float(field.value())

    def single_step(self) -> float:
        """The step the target field moves by."""
        return float(self._fields[self.target_index()].singleStep()) if self._fields else 0.0

    # -------------------------------------------------------------- teardown
    def eventFilter(self, watched: QObject, event) -> bool:
        """Remember which component the caret went into."""
        if event.type() == QEvent.FocusIn and watched in self._fields:
            self._last_index = self._fields.index(watched)
        return super().eventFilter(watched, event)

    def _on_field_value(self, _value: float) -> None:
        if not self._syncing:
            self.values_changed.emit(self.values())

    def dispose(self) -> None:
        """Release everything this widget holds, once, and survive being called again.

        The panel destroys its rows on hide and on release (CONTRACT.md 10.42), so the two things
        that outlive a ``deleteLater`` have to be dropped by hand: the strip's repeat timer, which
        is a live Python reference into a widget that is about to be gone, and the field list,
        which is what the signals are connected to.  Both go before the widget is unparented, the
        signals are cut next so a teardown write cannot arrive as a user edit, and the Python
        bookkeeping is emptied last so a second call, or a stray callback, is a no-op.  After this
        the object is a shell: :meth:`values` answers empty and nothing is connected to anything.
        """
        if self._disposed:
            return
        self._disposed = True
        strip = self._strip
        if strip is not None:
            strip.stop()
        for field in self._fields:
            try:
                field.valueChanged.disconnect()
                field.removeEventFilter(self)
                field.blockSignals(True)
            except (RuntimeError, TypeError):  # pragma: no cover - nothing was connected
                continue
        try:
            self.values_changed.disconnect()
        except (RuntimeError, TypeError):  # pragma: no cover - nothing was connected
            pass
        for widget in list(self._fields) + [strip]:
            try:
                widget.hide()
            except RuntimeError:  # pragma: no cover - wrapper already delivered
                continue
        self._fields = []
        self._strip = None
        self._last_index = 0
        self.hide()
        self.setParent(None)
        self.deleteLater()

    @property
    def disposed(self) -> bool:
        """Whether :meth:`dispose` has run."""
        return self._disposed
