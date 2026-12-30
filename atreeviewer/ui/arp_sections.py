"""Collapsible headings for the Advanced Render panel (owner: dev5).

The panel is a long scroll list of parameter rows and, until now, its headings were ordinary
labels: "Shadow Map" and the "Enable Shadow" row under it arrived in the same ink at the same
size in the same column, so nothing on the line said which one opened the block.  This module
is the heading that says it, and it is built to the three product rules the restyle is held to:

* **no circular geometry.** The mark is :func:`atreeviewer.ui.icons.paint_chevron`, the
  outline's fold triangle turned a quarter -- three straight edges, no arc, no rounded corner,
  and the two states of a heading are one path in two orientations rather than two shapes that
  can drift apart.
* **no colour outside the palette.** Every color drawn here is read out of
  ``theme.PALETTE``: the title's ink, the accent bar, the mark, the hover wash.  Nothing is a
  literal hex and nothing is a platform default, and the module builds no stylesheet string, so
  there is no rule here for a future sheet to contradict.
* **one row pitch, always.** :attr:`SectionHeader.SECTION_H` is the panel's row height and a
  heading keeps it whether it is open or shut.  Folding a section hides the rows below it and
  moves them by whole rows; the heading itself never resizes, which is the difference between a
  panel that collapses and a panel that jumps.

The two levels have to be unmistakable side by side, so they differ on three axes at once and
not on one that a glance can miss: a **section** is bold ``fg`` under ``SPACING * 2`` of air
with a 2 px accent bar down its left edge, and a **subsection** is regular ``fg_dim``, with no
bar, indented one ``SPACING * 3`` step -- a line inside the block above it, which is what it is.

Layering (CONTRACT.md section 7): this is a ``ui`` module, so it imports Qt and its ``ui``
siblings and nothing from ``atreeviewer.render``.  The parameter table it heads is reached by
the panel, not from here -- a heading takes a title, a level and a count, and knows nothing
about what it is heading.

Nothing in this file calls ``setEnabled``, ``setDisabled`` or ``setReadOnly``, and an ast walk
of it in ``tests/test_arp_sections.py`` says so.  That is a hard constraint rather than a style
preference: a greyed row is unreadable, and the panel already owns a note line for saying a
parameter has no effect.  Collapsing hides rows; it does not dim them, and a hidden row keeps
whatever it will have on being shown again.
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter
from PySide6.QtWidgets import QSizePolicy, QWidget

from . import icons
from . import theme
from .dock_manager import ascii_slug

#: The two levels a heading can be built at, in the order they nest.
SECTION_LEVEL = "section"
SUBSECTION_LEVEL = "subsection"
LEVELS = (SECTION_LEVEL, SUBSECTION_LEVEL)

#: Width of the accent bar down a section's left edge.  Two pixels of the theme's one saturated
#: color is the only thing a section has that a subsection lacks, so it goes at the widget's own
#: edge rather than being indented: the bar is where the block's left margin is.
BAR_W = 2

#: The fold mark's box, square and ``SPACING * 2`` on a side -- room for the widest triangle
#: ``icons`` puts in a box that size, and small enough that the title keeps the line.
MARK_W = theme.SPACING * 2

#: Air from the widget's edge to the mark, and from the mark to the title.  The same number is
#: kept off the right edge, so a heading's ink never touches a neighbouring row's.
MARK_EDGE = theme.SPACING
MARK_GAP = theme.SPACING

#: How far one level of nesting moves a heading to the right.  ``SPACING * 3`` is the step the
#: panel's own indentation already uses, and it is wide enough that a subsection cannot be read
#: as the section two rows down: the two are on different columns before they are on different
#: terms.
LEVEL_STEP = theme.SPACING * 3

#: The ink and the weight of each level's title.  A section is bold ``fg``; a subsection is
#: regular ``fg_dim``, so the difference survives even a panel drawn without its accent.
TITLE_INK = {SECTION_LEVEL: "fg", SUBSECTION_LEVEL: "fg_dim"}
TITLE_BOLD = {SECTION_LEVEL: True, SUBSECTION_LEVEL: False}


class SectionHeader(QWidget):
    """One collapsible heading: a chevron, the title, and the count of rows it hides.

    The whole strip is the control -- press anywhere in it, or take focus and press space or
    enter -- and :attr:`toggled` carries the state it moved into.  The widget paints its own
    mark and text instead of holding child labels, because a heading in a list of rows has to
    keep its pitch exactly, and a layout of nested labels is how a row ends up two pixels
    taller than its neighbours and a fold ends up moving the list.
    """

    #: Emitted once per *user* toggle, with the state the heading moved into.
    toggled = Signal(bool)

    #: One heading, one row pitch: ``theme.CONTROL_H`` of ink and ``theme.SPACING`` of air on
    #: either side of it.  Fixed for both levels and both states, which is the whole reason a
    #: folded panel does not shove the rows under it around.
    SECTION_H = theme.CONTROL_H + 2 * theme.SPACING

    #: The air a section keeps above its own ink -- ``SPACING * 2`` at the shipped pitch.  It
    #: comes *out of* :attr:`SECTION_H` instead of being added to it, because a heading that
    #: grows the list when it opens is the jump this constant exists to prevent.
    SECTION_ABOVE = theme.SPACING * 2

    def __init__(self, title: str, level: str = SECTION_LEVEL,
                 parent: Optional[QWidget] = None) -> None:
        if level not in LEVELS:
            raise ValueError("unknown heading level %r, expected one of %s"
                             % (level, ", ".join(repr(name) for name in LEVELS)))
        super().__init__(parent)
        self._title = str(title)
        self._level = level
        self._expanded = True
        self._count = 0
        self._hovered = False
        self._focused = False

        # Named the way the panel's retired heading labels were, so a caller can find one
        # again with ``findChild`` instead of remembering the widget it built.
        self.setObjectName("arpHeading_" + ascii_slug(title, "section"))
        # The sheet's ``QWidget`` rule is what gives this strip the panel's own field, and a
        # subclass that owns its ``paintEvent`` is skipped by that rule unless it asks for it.
        # Without the attribute the heading arrives transparent on whatever the scroll area put
        # behind it and the hover wash below lands on an unknown color.
        self.setAttribute(Qt.WA_StyledBackground, True)
        # ``StrongFocus`` and not ``WheelFocus``, for the reason
        # ``icons.ThemedComboBox.__init__`` spells out: the extra bit is Qt's instruction to
        # move the caret onto the widget when the wheel rolls over it, and ``dock_manager``
        # reads the focus to decide which panel ``Ctrl+W`` closes.  A heading is reachable by
        # Tab and by the click, and by no scroll notch.
        self.setFocusPolicy(Qt.StrongFocus)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(self.SECTION_H)
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName(self._name_for())

    # ------------------------------------------------------------------ state
    def title(self) -> str:
        """The words the heading prints, exactly as it was given them."""
        return self._title

    def level(self) -> str:
        """``"section"`` or ``"subsection"`` -- which of the two looks this one has."""
        return self._level

    def is_expanded(self) -> bool:
        """Whether the rows under this heading are on screen."""
        return self._expanded

    def count(self) -> int:
        """The row count last handed to :meth:`set_count`."""
        return self._count

    def set_expanded(self, on: bool) -> None:
        """Put the heading in state ``on`` without emitting :attr:`toggled`.

        The signal is for the panel that owns the rows, and a caller that sets the whole list's
        state at once -- on load, or on an expand-all -- must not be heard back as ``N`` user
        toggles.  This is the quiet door; :meth:`toggle` is the loud one.
        """
        state = bool(on)
        if state == self._expanded:
            return
        self._expanded = state
        self.setAccessibleName(self._name_for())
        self.update()

    def set_count(self, count: int) -> None:
        """How many rows this heading is responsible for: printed on the right, and named."""
        value = max(0, int(count))
        if value == self._count:
            return
        self._count = value
        self.setAccessibleName(self._name_for())
        self.update()

    def title_font(self):
        """The font this heading prints its title in: the panel's, bold at section level only.

        Read out rather than inlined into :meth:`paintEvent` because the weight *is* the level
        distinction, and a caller that has to match a heading's typography -- a test, or a panel
        that sizes a column to its widest heading -- should ask the widget instead of copying the
        table and drifting from it.
        """
        font = self.font()
        font.setBold(TITLE_BOLD[self._level])
        return font

    def _name_for(self) -> str:
        """The accessible name: what the heading is called, and what state it is in.

        Read out in place of the pixels, so it carries the three facts the drawing carries --
        the level, because a section and a subsection of the same name are different buttons,
        the state, and the count, because closing a heading that hides eleven rows is a
        different thing to press from closing one that hides two.
        """
        name = "%s %s, %s" % (self._title, self._level,
                              "expanded" if self._expanded else "collapsed")
        if self._count:
            name += ", %d rows" % self._count
        return name

    def toggle(self) -> bool:
        """Flip the state, emit :attr:`toggled`, and return the new state.

        The one door the mouse and the keyboard both go through, so a pointer click and a space
        bar cannot end up meaning different numbers of things.
        """
        self.set_expanded(not self._expanded)
        self.toggled.emit(self._expanded)
        return self._expanded

    # -------------------------------------------------------------- geometry
    def _step(self) -> int:
        """How far this level is pushed right of a section."""
        return 0 if self._level == SECTION_LEVEL else LEVEL_STEP

    def _ink_box(self) -> QRect:
        """The full-width band inside the fixed pitch where this level's ink goes.

        ``theme.CONTROL_H`` tall at the shipped height -- one row of the panel's list.  A
        section's ink sits at the bottom of the strip so that :attr:`SECTION_ABOVE` of air lands
        *above* the heading, which is where a block break belongs; a subsection's is centered,
        which is where every ordinary row's ink is, because a subsection is one more line
        inside a block rather than the start of a new one.  Both come out of the same fixed
        height, so neither level can move the rows under it.
        """
        height = self.height()
        band = min(theme.CONTROL_H, height)
        top = (max(0, min(height - band, self.SECTION_ABOVE))
               if self._level == SECTION_LEVEL else max(0, (height - band) // 2))
        return QRect(0, top, self.width(), band)

    def _mark_box(self, box: QRect) -> QRect:
        """The square the fold mark fills: indented for the level, centered on the ink band."""
        left = BAR_W + MARK_EDGE + self._step()
        top = box.top() + max(0, (box.height() - MARK_W) // 2)
        return QRect(left, top, MARK_W, MARK_W)

    # --------------------------------------------------------------- painting
    def paintEvent(self, event):  # noqa: N802 - Qt naming
        box = self._ink_box()
        painter = QPainter(self)
        painter.save()
        if self._lit():
            # The wash covers the whole strip, including the air above a section, because the
            # target the pointer is inside is what lights up -- not the glyph inside the target.
            painter.fillRect(self.rect(), QColor(theme.PALETTE["hover"]))
        if self._level == SECTION_LEVEL:
            painter.fillRect(QRect(0, box.top(), BAR_W, box.height()),
                             QColor(theme.PALETTE["accent"]))
        # The mark is the accent at both levels while neither title ever is, which is the rule
        # CONTRACT.md 10.47 leaves after its selected-row fix: a mark has to be a different
        # color from the ink of the surface it sits on, and one heading has two title inks to
        # stay clear of rather than one.
        icons.paint_chevron(painter, self._mark_box(box),
                            theme.PALETTE["accent"], not self._expanded)
        font = self.title_font()
        painter.setFont(font)
        metrics = QFontMetrics(font)
        left = BAR_W + MARK_EDGE + self._step() + MARK_W + MARK_GAP
        right = self.width() - MARK_EDGE
        if self._count:
            # The quietest thing on the line: ``fg_dim`` at both levels, so it answers "how much
            # is behind this" without competing with the title for being read first.
            digits = max(1, metrics.horizontalAdvance(str(self._count)))
            painter.setPen(QColor(theme.PALETTE["fg_dim"]))
            painter.drawText(QRect(right - digits, box.top(), digits, box.height()),
                             Qt.AlignVCenter | Qt.AlignRight, str(self._count))
            right -= digits + MARK_GAP
        title = QRect(left, box.top(), max(0, right - left), box.height())
        painter.setPen(QColor(theme.PALETTE[TITLE_INK[self._level]]))
        # Elided rather than clipped: a long group title in a narrow dock has to stop with a
        # mark that says it stopped, and not run out of the widget mid-glyph.
        painter.drawText(title, Qt.AlignVCenter | Qt.AlignLeft,
                         metrics.elidedText(self._title, Qt.ElideRight, title.width()))
        painter.restore()

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt naming
        return QSize(200, self.SECTION_H)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt naming
        return QSize(80, self.SECTION_H)

    # ------------------------------------------------------------ interaction
    def mousePressEvent(self, event):  # noqa: N802 - Qt naming
        if event.button() == Qt.LeftButton:
            self.toggle()
            event.accept()
            return
        super().mousePressEvent(event)

    def keyPressEvent(self, event):  # noqa: N802 - Qt naming
        if event.key() in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter):
            self.toggle()
            event.accept()
            return
        super().keyPressEvent(event)

    def enterEvent(self, event):  # noqa: N802 - Qt naming
        self._set_flag("_hovered", True)
        super().enterEvent(event)

    def leaveEvent(self, event):  # noqa: N802 - Qt naming
        self._set_flag("_hovered", False)
        super().leaveEvent(event)

    def focusInEvent(self, event):  # noqa: N802 - Qt naming
        self._set_flag("_focused", True)
        super().focusInEvent(event)

    def focusOutEvent(self, event):  # noqa: N802 - Qt naming
        self._set_flag("_focused", False)
        super().focusOutEvent(event)

    def _lit(self) -> bool:
        """Whether the strip carries its wash: the pointer is on it, or the caret is."""
        return self._hovered or self._focused

    def _set_flag(self, name: str, on: bool) -> None:
        """Move one of the two reasons for the wash, repainting only on a real change.

        Kept apart rather than as one flag because either one can end on its own: the pointer
        can leave a heading that still holds focus after a click, and the caret can leave a
        heading the pointer is still resting on.  Two booleans and an ``or`` is what keeps the
        wash honest in both cases.
        """
        if getattr(self, name) == bool(on):
            return
        setattr(self, name, bool(on))
        self.update()


#: :attr:`SectionHeader.SECTION_H` at module scope, the way the other ``ui`` modules publish
#: their row metric (``material_editor.ROW_H``).
SECTION_H = SectionHeader.SECTION_H
