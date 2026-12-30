"""The Advanced Render panel's section headings and its themed spin box (owner: dev5).

Run directly, no pytest:

    set QT_QPA_PLATFORM=offscreen
    py -3.11 tests/test_arp_sections.py

Two defects, both about a panel that tells you nothing.  A spin box's up and down buttons are
sized and filled by the committed sheet and the arrow inside them is delegated by
``QStyleSheetStyle`` at metrics this theme does not reach, so the field arrives as an empty box.
The fix is a painted triangle, and the only proof that a painted thing landed is a pixel
measurement of it -- the same bar ``tests/test_ui_docks.py`` holds the combo arrow to, for the
same reason (CONTRACT.md 10.32): a stylesheet can say the right thing while Qt paints nothing.

The panel's headings arrive with no hierarchy at all, so two :class:`SectionHeader` widgets
carrying the same title are grabbed and compared column by column: the bar, the indent, the
weight, the direction of the mark.  Everything else here is the panel's set of rules -- one row
pitch in both states so a fold cannot move the list, no widget ever disabled (an ast walk,
because the ban is about what a file *calls* and this module's own docstring names the three
methods to explain it), and a wheel notch that lands on a number field belonging to the list
behind it (CONTRACT.md 10.53), tested against a plain ``QDoubleSpinBox`` in the same case so a
passing assertion cannot mean "the event never arrived".
"""

from __future__ import annotations

import ast
import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_PKG_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt  # noqa: E402
from PySide6.QtGui import QImage, QPixmap, QWheelEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QDoubleSpinBox, QVBoxLayout, QWidget,
)

from atreeviewer.ui import arp_sections  # noqa: E402
from atreeviewer.ui import icons  # noqa: E402
from atreeviewer.ui import theme as theme_module  # noqa: E402

#: The two product files this suite owns, for the source walks at the end.
PRODUCT_FILES = (arp_sections.__file__, icons.__file__)

#: What a widget of this panel may never call, on itself or on a row it heads.
BANNED_CALLS = ("setEnabled", "setDisabled", "setReadOnly")


def _app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    theme_module.apply_theme(app)
    theme_module.apply_palette(app)
    return app


def _pump(times: int = 4) -> None:
    for _ in range(times):
        QApplication.processEvents()


def _destroy(*widgets) -> None:
    """Release the C++ side of every widget a test built.

    ``deleteLater`` is only honoured by a running event loop and these cases never start one, so
    the posted ``DeferredDelete`` is flushed by hand -- the same reason ``test_ui_docks`` gives.
    A fixture left alive is a window every later ``processEvents`` pays for.
    """
    app = QApplication.instance()
    for widget in widgets:
        if widget is None:
            continue
        try:
            widget.setParent(None)
            widget.deleteLater()
        except RuntimeError:  # pragma: no cover - wrapper already gone
            pass
    app.sendPostedEvents(None, QEvent.DeferredDelete)


def _wheel(widget: QWidget, pos: QPoint, steps: int = 1) -> QWheelEvent:
    """Send one wheel notch to ``widget`` and hand back the event, accepted state included.

    An angle delta of ``120 * steps`` is one physical notch.  ``isAccepted()`` off the result is
    what tells a notch the widget took from one it handed on: Qt sends an ignored notch to the
    parent, and ``sendEvent`` is the one path that does not walk it (CONTRACT.md 10.53).
    """
    event = QWheelEvent(QPointF(pos), QPointF(widget.mapToGlobal(pos)), QPoint(0, 0),
                        QPoint(0, 120 * steps), Qt.NoButton, Qt.NoModifier,
                        Qt.NoScrollPhase, False)
    QApplication.sendEvent(widget, event)
    return event


def _logical(source) -> QImage:
    """One image on the logical grid, whatever ratio the platform painted it at.

    ``widget.grab()`` on a 1.75x desktop answers in device pixels and every measurement here is
    stated in the logical pixels the rulings speak of.  Nearest neighbour, because a smooth one
    blends the theme colors into edge colors no palette constant names.
    """
    image = source if isinstance(source, QImage) else source.toImage()
    ratio = float(image.devicePixelRatio() or 1.0)
    if ratio <= 1.0 + 1e-9:
        return image
    width = max(1, int(round(image.width() / ratio)))
    height = max(1, int(round(image.height() / ratio)))
    scaled = image.scaled(width, height, Qt.IgnoreAspectRatio, Qt.FastTransformation)
    scaled.setDevicePixelRatio(1.0)
    return scaled


def _taper(widths, max_repeat: int = 3) -> bool:
    """True when the series shrinks from base to point and never grows back.

    That is a drawn triangle and not a filled square: widest on one edge, one pixel on the other.
    The run is bounded rather than fixed at one row -- :data:`icons.FOLD_STEP` documents two rows
    per step at the largest span the fold is drawn at, and a nine row mark one size down quantizes
    its own base across three -- and a box repeats one width for the whole height, which no
    triangle does at any size.  Callers hand the series in base-first order.
    """
    rows = [value for value in widths if value]
    if len(rows) < 3 or rows[0] <= rows[-1]:
        return False
    if rows != sorted(rows, reverse=True):
        return False
    run = 1
    for first, second in zip(rows, rows[1:]):
        run = run + 1 if second == first else 1
        if run > max_repeat:
            return False
    return True


class _Probe(object):
    """Row and column ink for one widget, or for one rectangle of it.

    A miniature of ``test_ui_docks._GrabProbe``, which is the shape the rulings ask of a painted
    mark: a color count alone cannot tell a triangle from a box.  ``coverage`` mode is what an
    anti-aliased path needs (CONTRACT.md 10.46) -- most of its edge is a blend that is nobody's
    theme constant -- and the field it measures against is read off the surface rather than
    typed, so a mark on the white panel and a mark on the mint wash are judged the same way.
    """

    def __init__(self, widget, rect: QRect = None, field: str = None) -> None:
        pixmap = widget.grab() if rect is None else widget.grab(rect)
        self._set(pixmap, field)

    @classmethod
    def from_pixmap(cls, pixmap, field: str = None) -> "_Probe":
        probe = cls.__new__(cls)
        probe._set(pixmap, field)
        return probe

    def _set(self, pixmap, field: str = None) -> None:
        self.image = _logical(pixmap)
        self.width = self.image.width()
        self.height = self.image.height()
        self._field = field

    def value(self, x: int, y: int) -> str:
        color = self.image.pixelColor(int(x), int(y))
        if color.alpha() < 8:
            return "clear"
        return "#%06x" % (color.rgb() & 0xFFFFFF)

    def field(self) -> str:
        """The most common color on the surface, which is what "no ink" has to mean.

        Overridable because a mark inside a styled button sits on that button's own fill, not on
        whatever dominates the widget: passing the sampled fill is what lets a coverage count see
        an anti-aliased triangle without also seeing the button's one pixel frame.
        """
        if self._field is None:
            seen = {}
            for y in range(self.height):
                for x in range(self.width):
                    value = self.value(x, y)
                    seen[value] = seen.get(value, 0) + 1
            self._field = max(seen.items(), key=lambda item: item[1])[0] if seen else "clear"
        return self._field

    def with_field(self, field: str) -> "_Probe":
        """The same pixels, judged against ``field`` instead of the dominant color."""
        clone = self.__class__.__new__(self.__class__)
        clone.image = self.image
        clone.width = self.width
        clone.height = self.height
        clone._field = str(field).lower()
        return clone

    def on(self, x: int, y: int, hexcolor: str, coverage: bool = False) -> bool:
        value = self.value(x, y)
        if value == str(hexcolor).lower():
            return True
        if not coverage:
            return False
        return value != "clear" and value != self.field()

    def _axes(self, box):
        """Clip a ``QRect`` or a ``bbox`` tuple to the surface, and hand back both ranges."""
        if box is not None and not isinstance(box, QRect):
            x0, y0, x1, y1 = box
            box = QRect(x0, y0, x1 - x0 + 1, y1 - y0 + 1)
        if box is None:
            return range(self.width), range(self.height)
        return (range(max(0, box.left()), min(self.width, box.right() + 1)),
                range(max(0, box.top()), min(self.height, box.bottom() + 1)))

    def darkest(self, box=None):
        """The lowest per-channel sum in ``box`` -- the color of a glyph's fully covered core.

        Text cannot be darker than the pen it was drawn with, so this is the pen: a title asked
        for in ``fg`` bottoms out at black and one asked for in ``fg_dim`` bottoms out at grey,
        and no anti-aliasing or missing bold face moves that.
        """
        columns, rows = self._axes(box)
        best = None
        for y in rows:
            for x in columns:
                value = self.value(x, y)
                if value == "clear":
                    continue
                rgb = int(value[1:], 16)
                score = ((rgb >> 16) & 255) + ((rgb >> 8) & 255) + (rgb & 255)
                if best is None or score < best[0]:
                    best = (score, value)
        return best[1] if best else None

    def count(self, hexcolor: str, box: QRect = None, coverage: bool = False) -> int:
        columns, rows = self._axes(box)
        return sum(1 for y in rows for x in columns if self.on(x, y, hexcolor, coverage))

    def row_widths(self, hexcolor: str, box: QRect = None, coverage: bool = False) -> list:
        columns, rows = self._axes(box)
        return [sum(1 for x in columns if self.on(x, y, hexcolor, coverage)) for y in rows]

    def col_widths(self, hexcolor: str, box: QRect = None, coverage: bool = False) -> list:
        columns, rows = self._axes(box)
        return [sum(1 for y in rows if self.on(x, y, hexcolor, coverage)) for x in columns]

    def bbox(self, hexcolor: str, box: QRect = None, coverage: bool = False):
        """Tight ``(x0, y0, x1, y1)`` around the color, or ``None`` when there is none."""
        columns, rows = self._axes(box)
        found = None
        for y in rows:
            for x in columns:
                if not self.on(x, y, hexcolor, coverage):
                    continue
                if found is None:
                    found = [x, y, x, y]
                else:
                    found[0] = min(found[0], x)
                    found[1] = min(found[1], y)
                    found[2] = max(found[2], x)
                    found[3] = max(found[3], y)
        return tuple(found) if found else None


def _direction(probe: _Probe, box, color: str, coverage: bool = True) -> str:
    """``"down"`` or ``"right"`` for the triangle in ``box``, from the shape of its ink.

    One triangle in two orientations (CONTRACT.md 10.47) puts its base on one axis and its point
    on the other, and the base is the long edge: a down mark's widest row is its *first* row,
    while a right mark's rows are widest in the middle, because its base turned into a column.
    Comparing the first row against the widest row separates the two by the whole difference
    between a base and a corner, which survives a rasterizer; comparing the two axes' maxima
    would not, since the mark is only one pixel taller than it is wide.
    """
    rows = [value for value in probe.row_widths(color, box, coverage) if value]
    if not rows:
        return "none"
    return "down" if rows[0] == max(rows) else "right"


class _Fixture(unittest.TestCase):
    """A shown 320 px window with a zero-spaced column, so every case gets its own row."""

    WIDTH = 320
    #: Height of the blank strip that keeps the platform cursor off the widgets under test.
    SHIELD = 4

    def setUp(self):
        self.app = _app()
        self.window = QWidget()
        self.window.resize(self.WIDTH, 260)
        self.column = QVBoxLayout(self.window)
        self.column.setContentsMargins(0, 0, 0, 0)
        self.column.setSpacing(0)
        shield = QWidget(self.window)
        shield.setFixedHeight(self.SHIELD)
        self.column.addWidget(shield)
        self.window.show()
        _pump(3)
        self.addCleanup(_destroy, self.window)

    def _add(self, widget: QWidget) -> QWidget:
        """Put ``widget`` in the column below the shield and let the layout size it.

        Laid out rather than left at the origin, for two reasons a fixture that grabs pixels
        cannot ignore.  Two widgets stacked at ``(0, 0)`` still grab -- ``grab`` renders the widget
        itself, occlusion and all -- but a real mouse click goes to whichever one Qt finds on top,
        which is not the one a case asked about.  And a shown window lands under a platform cursor
        parked at ``(0, 0)``, so the first row of the column takes an ``enterEvent`` nobody asked
        for and paints its hover wash over every measurement.  The blank strip eats that cursor.
        """
        self.column.addWidget(widget)
        _pump(2)
        return widget

    def _heading(self, title: str, level: str, expanded: bool = True,
                 count: int = 0) -> arp_sections.SectionHeader:
        head = arp_sections.SectionHeader(title, level, self.window)
        head.set_expanded(expanded)
        head.set_count(count)
        return self._add(head)

    def _mark_box(self, head: arp_sections.SectionHeader) -> QRect:
        """The widest strip the heading's chevron can occupy, and nothing else.

        A coverage count asks "is this pixel not the background", which cannot tell an accent mark
        from a grey title -- both are ink against white -- so the mark is scoped by geometry instead
        of by colour matching.  The box runs from the level's own indent to the end of the
        ``MARK_W`` square the heading is built to draw into, which stops :data:`MARK_GAP` short of
        where the title starts.
        """
        step = (arp_sections.LEVEL_STEP
                if head.level() == arp_sections.SUBSECTION_LEVEL else 0)
        return QRect(step + arp_sections.BAR_W, 0,
                     arp_sections.MARK_EDGE + arp_sections.MARK_W, head.height())

    def _spin(self, color: str = None) -> QDoubleSpinBox:
        """A themed number field in the column, at the panel's own value shape.

        Three decimals and a tenth step is what an ARP parameter row is: the sheet gives the field
        its minimum height, so the widgets are as tall as the panel makes them and no taller.
        """
        spin = icons.ThemedDoubleSpinBox(self.window)
        spin.setRange(0.0, 10.0)
        spin.setSingleStep(0.1)
        spin.setDecimals(3)
        spin.setValue(3.0)
        if color is not None:
            spin.arrow_color = color
        return self._add(spin)

    def _cells(self, spin):
        """The two arrow rects, each with a probe judged against that button's own fill.

        The sheet fills a spin button with ``bg_alt`` and frames it with one pixel of ``fg`` -- the
        frame is the style's, not the glyph's, and a coverage count against the widget's dominant
        color (white) would hand the frame back as ink.  Sampling the fill two pixels inside the
        cell gets the surface the arrow is actually drawn onto, so the inset rect measures a
        triangle and nothing else.
        """
        up, down = icons.spin_arrow_rects(spin)
        probe = _Probe(spin)
        mark = str(spin.arrow_color).lower()
        out = []
        for name, rect in (("up", up), ("down", down)):
            fill = probe.value(rect.left() + 2, rect.top() + 2)
            if fill in ("clear", mark):
                fill = theme_module.PALETTE["bg_alt"]
            out.append((name, rect, probe.with_field(fill), rect.adjusted(1, 1, -1, -1)))
        return out


# --------------------------------------------------------------------- headings
class TestHeadingLevels(_Fixture):
    """The two levels differ, the mark follows the state, and the strip stays one row tall."""

    def test_the_levels_take_their_numbers_from_the_theme(self):
        """The three axis values are the panel's, not three numbers the widget invented.

        Pinned here rather than only used: every other case in this class reads the constant back
        off the module, so a mutation that changed :data:`LEVEL_STEP` to zero would move the test's
        expectation with it and stay green.  The bar is two pixels, the indent is one
        ``SPACING * 3``, the air above a section is ``SPACING * 2``, the mark's box is square and
        one ``SPACING * 2`` wide, and the whole strip is ``CONTROL_H + 2 * SPACING`` -- which is
        also why a subsection cannot be confused with a section at any font size.
        """
        spacing = theme_module.SPACING
        self.assertEqual(arp_sections.BAR_W, 2)
        self.assertEqual(arp_sections.LEVEL_STEP, spacing * 3)
        self.assertEqual(arp_sections.SectionHeader.SECTION_ABOVE, spacing * 2)
        self.assertEqual(arp_sections.MARK_W, spacing * 2)
        self.assertEqual(arp_sections.MARK_EDGE, spacing)
        self.assertEqual(arp_sections.MARK_GAP, spacing)
        self.assertLess(arp_sections.MARK_W, theme_module.CONTROL_H,
                        "the mark is bigger than the row it belongs to")
        accent = theme_module.PALETTE["accent"]
        head = self._heading("Froxel", "subsection")
        box = _Probe(head).bbox(accent, self._mark_box(head), True)
        self.assertEqual(box[2] - box[0], box[3] - box[1],
                         "the mark's envelope is not square: %r" % (box,))

    def test_the_section_holds_its_accent_bar_and_the_subsection_has_none(self):
        """The bar is the one thing a section has that a subsection does not.

        Measured in the two pixels at the widget's own edge, where nothing else of the heading
        is drawn: a section puts accent ink there down the whole height of its band and a
        subsection puts none anywhere near the edge.  A sheet that lost the bar, or a subsection
        that grew one, fails on the first assertion or the second.
        """
        accent = theme_module.PALETTE["accent"]
        section = self._heading("Shadow Map", "section")
        sub = self._heading("Shadow Map", "subsection")
        edge = QRect(0, 0, arp_sections.BAR_W, section.height())
        painted = _Probe(section).count(accent, edge)
        self.assertGreaterEqual(painted, theme_module.CONTROL_H - 2,
                                "the section's left edge holds no bar: %r rows"
                                % _Probe(section).row_widths(accent, edge))
        quiet = _Probe(sub).count(accent, QRect(0, 0, arp_sections.LEVEL_STEP - 2, sub.height()))
        self.assertEqual(quiet, 0,
                         "the subsection drew ink in the section's margin: %r"
                         % _Probe(sub).col_widths(accent))

    def test_the_subsection_is_indented_exactly_one_level_step(self):
        """The mark's column is the level, and the step is the panel's own indentation number.

        Both headings carry the accent mark and nothing else in accent, so the leftmost accent
        column past the bar is the mark's own left edge for each.  The distance between the two
        answers is :data:`arp_sections.LEVEL_STEP`, which is what makes a subsection read as
        being inside the block above it rather than beside it.
        """
        accent = theme_module.PALETTE["accent"]
        section = self._heading("Lighting", "section")
        sub = self._heading("Lighting", "subsection")
        section_box = _Probe(section).bbox(accent, self._mark_box(section), True)
        sub_box = _Probe(sub).bbox(accent, self._mark_box(sub), True)
        self.assertIsNotNone(section_box, "the section painted no accent mark")
        self.assertIsNotNone(sub_box, "the subsection painted no accent mark")
        self.assertEqual(sub_box[0] - section_box[0], arp_sections.LEVEL_STEP,
                         "mark columns %r vs %r" % (section_box, sub_box))
        self.assertGreaterEqual(section_box[1], 2 * theme_module.SPACING,
                                "no air above the section's ink: %r" % (section_box,))
        self.assertLess(sub_box[1], section_box[1],
                        "the subsection floats as high as a section: %r %r"
                        % (sub_box, section_box))

    def test_the_two_levels_paint_their_titles_at_different_weights(self):
        """Bold against regular as the widget asks for it, and the two pens as pixels.

        The weight is asserted on the font the heading hands the painter -- :meth:`title_font` is
        the model and a case that grabbed pixels for it would be a case about the font database.
        The offscreen platform used here loads no families at all, so a requested bold resolves
        back to the one regular face Qt has and the two titles rasterize identically; the real
        desktop does have the face, which is what the panel screenshot under ``cache`` shows.

        What the grab *can* settle is that each level paints in its own ink, because a glyph is
        never darker than the pen that drew it: the darkest pixel of a section title is the
        theme's black and of a subsection title is its dimmed grey.  Colour and indent are the
        two halves of the hierarchy that no font database can refuse.
        """
        section = self._heading("Temporal", "section")
        sub = self._heading("Temporal", "subsection")
        self.assertTrue(section.title_font().bold(), "a section title is not bold")
        self.assertFalse(sub.title_font().bold(), "a subsection title went bold")
        self.assertNotEqual(section.title_font().weight(), sub.title_font().weight())
        left = arp_sections.BAR_W + arp_sections.MARK_EDGE + arp_sections.MARK_W
        box = QRect(left, 0, section.width() - left, section.height())
        section_probe = _Probe(section)
        sub_probe = _Probe(sub)
        self.assertEqual(section_probe.darkest(box), theme_module.PALETTE["fg"],
                         "the section title is not painted in the theme's own ink")
        self.assertEqual(sub_probe.darkest(box), theme_module.PALETTE["fg_dim"],
                         "the subsection title is not painted in the dimmed ink")
        heavy = section_probe.count(theme_module.PALETTE["fg"], box)
        light = sub_probe.count(theme_module.PALETTE["fg_dim"], box)
        self.assertGreater(heavy, 20, "no title was painted at all: %r" % heavy)
        self.assertGreater(light, 20, "no subsection title was painted at all: %r" % light)

    def test_the_chevron_points_at_its_state(self):
        """Right when collapsed, down when expanded, and the two are one triangle turned.

        Measured from the grab rather than from the flag, because the flag is exactly what the
        defect would get wrong: a heading can be expanded and still draw the collapsed mark.  The
        congruence is then measured as the down form's rows against the right form's columns, which
        is what turning one path through a quarter guarantees -- the two envelopes are the same
        9x9 square at anti-aliasing resolution and say nothing either way.
        """
        accent = theme_module.PALETTE["accent"]
        open_head = self._heading("Shadow Map", "subsection", expanded=True)
        shut_head = self._heading("Shadow Map", "subsection", expanded=False)
        open_probe = _Probe(open_head)
        shut_probe = _Probe(shut_head)
        open_box = open_probe.bbox(accent, self._mark_box(open_head), True)
        shut_box = shut_probe.bbox(accent, self._mark_box(shut_head), True)
        self.assertIsNotNone(open_box, "the open heading painted no mark")
        self.assertIsNotNone(shut_box, "the closed heading painted no mark")
        self.assertEqual(_direction(open_probe, open_box, accent), "down",
                         "open mark rows=%r"
                         % open_probe.row_widths(accent, self._mark_box(open_head), True))
        self.assertEqual(_direction(shut_probe, shut_box, accent), "right",
                         "closed mark cols=%r"
                         % shut_probe.col_widths(accent, self._mark_box(shut_head), True))
        open_rows = open_probe.row_widths(accent, open_box, True)
        shut_columns = shut_probe.col_widths(accent, shut_box, True)
        self.assertEqual(open_rows, shut_columns,
                         "the two states are not one triangle turned: open rows %r, "
                         "closed columns %r" % (open_rows, shut_columns))
        self.assertGreater(max(open_rows), 4, "the mark is a dot: %r" % open_rows)
        self.assertTrue(_taper(open_rows), "the open mark does not taper: %r" % open_rows)
        self.assertTrue(_taper(shut_columns), "the closed mark does not taper: %r"
                        % shut_columns)

    def test_the_mark_is_never_the_title_color(self):
        """A mark has to differ from the ink of the surface it sits on (CONTRACT.md 10.47).

        The outline lost its fold triangle to exactly this: a selected row is filled with the
        accent and the mark was drawn in the accent, so 319 accent pixels inside the box and one
        pixel of difference from the field -- the glyph was invisible.  A heading has two title
        inks to stay clear of, so the rule is checked at both levels, on the mark's own box.
        """
        accent = theme_module.PALETTE["accent"]
        for level in arp_sections.LEVELS:
            head = self._heading("Post", level)
            ink = theme_module.PALETTE[arp_sections.TITLE_INK[level]]
            self.assertNotEqual(ink, accent, level)
            box = _Probe(head).bbox(accent, self._mark_box(head), True)
            self.assertIsNotNone(box, level)
            self.assertEqual(_Probe(head).count(ink, box), 0,
                             "%s: the mark carries the title's own ink" % level)
            self.assertGreaterEqual(_Probe(head).count(accent, box), 8, level)

    def test_the_heading_is_one_row_pitch_in_both_states(self):
        """``CONTROL_H + 2 * SPACING``, fixed, open or shut, at either level.

        This is the difference between a panel that collapses and a panel that jumps: the rows
        under a heading move by whole rows when it closes, and they cannot if the heading changed
        height while doing it.
        """
        wanted = theme_module.CONTROL_H + 2 * theme_module.SPACING
        self.assertEqual(arp_sections.SectionHeader.SECTION_H, wanted)
        self.assertEqual(arp_sections.SECTION_H, wanted)
        for level in arp_sections.LEVELS:
            head = self._heading("Ambient Occlusion", level)
            self.assertEqual(head.height(), wanted, level)
            head.set_expanded(False)
            _pump(2)
            self.assertEqual(head.height(), wanted, "%s changed height when it closed" % level)
            head.set_count(4)
            _pump(2)
            self.assertEqual(head.height(), wanted, level)

    def test_the_heading_paints_nothing_but_its_title_and_its_count(self):
        """No prose in the widget: the only ink on the right of the line is the number.

        Checked the way a stray sentence would show up -- a heading with no count is empty past
        its midpoint, and adding a count puts ink there and nowhere else.  A note line belongs to
        the panel, which already owns them.
        """
        plain = self._heading("Voxel", "section", count=0)
        half = QRect(plain.width() // 2, 0, plain.width() - plain.width() // 2, plain.height())
        self.assertEqual(_Probe(plain).count(theme_module.PALETTE["accent"], half), 0,
                         "ink at the right edge of a heading with no count")
        counted = self._heading("Voxel", "section", count=7)
        digits = _Probe(counted).count(theme_module.PALETTE["fg_dim"], half)
        self.assertGreater(digits, 3, "set_count painted no number at the right edge: %r"
                           % _Probe(counted).col_widths(theme_module.PALETTE["fg_dim"], half))

    def test_a_title_too_long_for_the_strip_is_elided_and_not_clipped(self):
        """A long group name stops with a mark that says it stopped.

        The heading is drawn in a dock the user can resize, and a title cut off mid-glyph at the
        widget's edge reads as a rendering fault rather than as a long name.
        """
        head = self._heading("Screen Space Temporal Anti-Reflection", "section")
        self.window.resize(140, 260)
        _pump(3)
        self.assertEqual(head.width(), 140, head.size())
        probe = _Probe(head)
        box = probe.bbox(theme_module.PALETTE["fg"])
        self.assertIsNotNone(box, "the elided heading painted no title at all")
        self.assertLess(box[2], head.width() - arp_sections.MARK_EDGE,
                        "the title ran to the widget's edge: %r of %d"
                        % (box, head.width()))


class TestHeadingInteraction(_Fixture):
    """Click, key, signal, name -- and the door that must stay quiet."""

    def test_one_click_emits_one_toggle_with_the_new_state(self):
        """A press anywhere in the strip is the whole gesture, and it is not two.

        ``QTest.mouseClick`` sends the press and the release, so counting two would be the bug:
        the toggle lives on the press and the release has to stay quiet.  The payload is the
        state the heading moved *into*, read back off the widget as well as out of the signal.
        """
        head = self._heading("Shadow Map", "section")
        seen = []
        head.toggled.connect(seen.append)
        before = head.is_expanded()
        QTest.mouseClick(head, Qt.LeftButton, Qt.NoModifier,
                         QPoint(head.width() - 4, head.height() // 2))
        _pump(2)
        self.assertEqual(len(seen), 1, "one click emitted %r" % seen)
        self.assertEqual(seen[0], not before)
        self.assertEqual(head.is_expanded(), seen[0])
        QTest.mouseClick(head, Qt.LeftButton, Qt.NoModifier, QPoint(4, head.height() // 2))
        _pump(2)
        self.assertEqual(len(seen), 2, "the second click emitted %r" % seen[2:])
        self.assertEqual(head.is_expanded(), before)

    def test_space_and_enter_toggle_from_the_keyboard(self):
        """The heading is a button to a keyboard too, and each key is exactly one toggle.

        ``StrongFocus`` is what lets it take the caret at all, and it is the same policy 10.53
        asks for: the bit ``WheelFocus`` adds to it is the one that moves the caret onto the
        widget when the wheel rolls over it.
        """
        head = self._heading("Lighting", "subsection")
        self.assertEqual(int(head.focusPolicy()), int(Qt.StrongFocus))
        seen = []
        head.toggled.connect(seen.append)
        for key in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter):
            before = head.is_expanded()
            QTest.keyClick(head, key)
            _pump(1)
            self.assertEqual(head.is_expanded(), not before, key)
        self.assertEqual(len(seen), 3, "three keys emitted %r" % seen)

    def test_set_expanded_is_quiet_and_toggle_is_loud(self):
        """A panel setting the whole list's state must not be heard back as user toggles.

        :meth:`set_expanded` moves the state and emits nothing; :meth:`toggle` does both.  That
        is the difference between the panel's expand-all on load and a person pressing the
        heading, and without it a load writes the layout back through every row it opens.
        """
        head = self._heading("Post", "section")
        seen = []
        head.toggled.connect(seen.append)
        head.set_expanded(False)
        head.set_expanded(False)
        self.assertEqual(seen, [], "set_expanded emitted %r" % seen)
        self.assertFalse(head.is_expanded())
        self.assertTrue(head.toggle())
        self.assertEqual(seen, [True], "toggle emitted %r" % seen)

    def test_the_count_and_the_state_both_reach_the_accessible_name(self):
        """The name says what the pixels say, because a screen reader gets only the name.

        ``set_count`` and ``set_expanded`` both have to move it: a heading that still reads
        "expanded" while showing a closed triangle over eleven hidden rows is worse than no
        name at all.
        """
        head = self._heading("Shadow Map", "subsection")
        self.assertEqual(head.title(), "Shadow Map")
        self.assertEqual(head.level(), "subsection")
        self.assertEqual(head.count(), 0)
        name = head.accessibleName()
        self.assertIn("Shadow Map", name)
        self.assertIn("subsection", name)
        self.assertIn("expanded", name)
        head.set_count(7)
        self.assertIn("7", head.accessibleName(), head.accessibleName())
        self.assertEqual(head.count(), 7)
        head.set_expanded(False)
        self.assertIn("collapsed", head.accessibleName(), head.accessibleName())
        self.assertIn("7", head.accessibleName(), "closing dropped the count")

    def test_a_heading_rejects_a_level_it_does_not_have(self):
        """A typo in the level is a crash at construction, not a heading with no look.

        The alternative is a ``KeyError`` out of the ink table on the first paint, which arrives
        far from the line that caused it and inside a paint event at that.
        """
        with self.assertRaises(ValueError):
            arp_sections.SectionHeader("Shadow Map", "sectionn", self.window)


# ------------------------------------------------------------------- spin arrows
class TestThemedSpinArrow(_Fixture):
    """The number field's two arrows are painted, solid, and in a theme color."""

    def test_the_spin_rects_are_the_styles_own_and_usable(self):
        """Both cells come back valid and big enough to paint into, from the live style.

        The rectangles are what the widget paints into *and* what ``QAbstractSpinBox`` hit-tests
        its buttons against, so reading them from ``SC_SpinBoxUp``/``SC_SpinBoxDown`` is the
        whole guarantee that a triangle lands on its button.  A style that hands back nothing
        hands back a null rect, which is what :func:`icons.paint_spin_arrows` skips on.
        """
        spin = self._spin()
        up, down = icons.spin_arrow_rects(spin)
        for name, rect in (("up", up), ("down", down)):
            self.assertTrue(rect.isValid(), name)
            self.assertGreaterEqual(rect.width(), icons.SPIN_MIN_W, "%s %r" % (name, rect))
            self.assertGreaterEqual(rect.height(), icons.SPIN_MIN_H, "%s %r" % (name, rect))
        self.assertNotEqual((up.x(), up.y()), (down.x(), down.y()))

    def test_the_spin_paints_two_solid_triangles_and_not_two_boxes(self):
        """The defect was an empty box; this measures that an arrow is in it now.

        Judged in the accent, which nothing else in a styled spin box is -- the default ink is the
        theme's black and so is the button's own frame, and that frame is not the glyph.  Three
        things have to hold for each cell: there is ink, it is not a block, and the wide edge is
        on the correct end -- the top row for the down arrow, the bottom row for the up one, which
        is the only thing separating a working pair of buttons from two identical triangles.
        """
        accent = theme_module.PALETTE["accent"]
        spin = self._spin(accent)
        for name, rect, probe, cell in self._cells(spin):
            widths = [value for value in probe.row_widths(accent, cell, True) if value]
            self.assertGreaterEqual(sum(widths), 10,
                                    "%s cell holds no arrow: %r" % (name, widths))
            # Base first, whichever way the arrow points: the up button's triangle rests on its
            # bottom row, and a pair that came back the same shape is the defect this file is
            # named for, so the reversal is the assertion and not a convenience.
            series = widths if name == "down" else list(reversed(widths))
            self.assertTrue(_taper(series), "%s rows=%r" % (name, widths))
            self.assertLess(max(widths), rect.width(),
                            "%s spans the cell: %r" % (name, widths))

    def test_the_default_arrow_is_the_themes_own_ink(self):
        """``PALETTE["fg"]``, and it really is what lands on the field.

        Measured inside the cell with the border excluded, because the sheet frames the button in
        the same black: the inset is what makes the count the glyph's and not the frame's.
        """
        self.assertEqual(icons.ThemedDoubleSpinBox.arrow_color, theme_module.PALETTE["fg"])
        ink = theme_module.PALETTE["fg"]
        spin = self._spin()
        up, down = icons.spin_arrow_rects(spin)
        probe = _Probe(spin)
        for name, rect in (("up", up), ("down", down)):
            cell = rect.adjusted(2, 2, -2, -2)
            self.assertTrue(cell.isValid() and not cell.isEmpty(), name)
            self.assertGreaterEqual(probe.count(ink, cell), 6,
                                    "%s: %r" % (name, probe.row_widths(ink, cell)))

    def test_a_cell_too_small_to_hold_a_mark_is_left_alone(self):
        """The skip is the safety, not a fallback: a guessed rectangle paints over the digits.

        :func:`icons.paint_spin_arrows` is handed a null rect and a 3x3 one, both under what it
        will draw into, onto a canvas that must then still be empty -- and then handed real cells
        on the same canvas, which must not stay empty.  Without the second half the case would
        pass on a function that never painted anything.
        """
        accent = theme_module.PALETTE["accent"]
        canvas = QPixmap(48, 48)
        canvas.setDevicePixelRatio(1.0)
        canvas.fill(Qt.transparent)
        icons.paint_spin_arrows(canvas, QRect(), QRect(0, 0, 3, 3), accent)
        self.assertEqual(_Probe.from_pixmap(canvas).count(accent, coverage=True), 0,
                         "a null or tiny cell was painted into anyway")
        icons.paint_spin_arrows(canvas, QRect(4, 4, 14, 8), QRect(4, 14, 14, 8), accent)
        self.assertGreaterEqual(_Probe.from_pixmap(canvas).count(accent, coverage=True), 12,
                                "the same call with real cells painted nothing")

    def test_the_spin_box_hands_the_wheel_to_the_list(self):
        """One notch over the field changes nothing and is not accepted (CONTRACT.md 10.53).

        A plain ``QDoubleSpinBox`` is sent the same notch in the same case, which is what makes
        the first assertion mean "the widget refused" rather than "the event never arrived" --
        without the control the case would pass on a fixture that quietly sent nothing.  The
        focus policy is the ruling's other half: ``WheelFocus`` is ``StrongFocus`` plus the bit
        that moves the caret onto the field on a hover, and ``dock_manager`` reads that focus to
        decide which panel ``Ctrl+W`` closes.
        """
        themed = self._spin()
        control = QDoubleSpinBox(self.window)
        control.setRange(0.0, 10.0)
        control.setSingleStep(0.1)
        control.setValue(3.0)
        self._add(control)
        self.assertAlmostEqual(control.value(), 3.0, 6)
        self.assertEqual(int(control.focusPolicy()), int(Qt.WheelFocus),
                         "the control is no longer the thing being compared against")

        event = _wheel(themed, QPoint(10, 10), 1)
        self.assertAlmostEqual(themed.value(), 3.0, 6, "a wheel notch stepped the themed field")
        self.assertFalse(event.isAccepted(), "the themed field swallowed the notch")
        self.assertEqual(int(themed.focusPolicy()), int(Qt.StrongFocus))

        plain = _wheel(control, QPoint(10, 10), 1)
        self.assertTrue(plain.isAccepted(), "the control did not take the notch either")
        self.assertNotAlmostEqual(control.value(), 3.0, 6,
                                  "the control did not step, so the notch never arrived")

    def test_the_spin_box_still_steps_and_still_edits(self):
        """Everything a spin box does besides the wheel is untouched.

        The override is one method with one statement, and that is the point: the buttons, the
        arrows, the keyboard and the value all still work, so a fix for the notch did not take
        the field out of the panel.
        """
        spin = self._spin()
        spin.setValue(2.0)
        spin.stepUp()
        self.assertAlmostEqual(spin.value(), 2.1, 6)
        spin.stepDown()
        spin.stepDown()
        self.assertAlmostEqual(spin.value(), 1.9, 6)
        self.assertTrue(spin.isEnabled())
        self.assertEqual(spin.valueFromText("4.500"), 4.5)
        self.assertIsInstance(spin, QDoubleSpinBox)


# ------------------------------------------------------------------ chevron API
class TestChevronFactories(_Fixture):
    """``chevron_pixmap`` and ``chevron_icon`` carry the same mark the heading paints."""

    def test_the_chevron_pixmap_is_one_mark_on_a_clear_field_at_every_size(self):
        """A standalone mark, at every size Qt asks for, with transparent corners.

        The multi-size rule the factory icons already carry: ``QIcon`` resamples a lone pixmap
        smoothly and a resampled edge keeps no exact theme color, which is what every ink count
        downstream is pinned to.  The corners are what says it is a mark and not a filled square.
        """
        ink = theme_module.PALETTE["fg"]
        for collapsed in (True, False):
            for size in icons.ICON_SIZES:
                pixmap = icons.chevron_pixmap(size, ink, collapsed)
                self.assertEqual(pixmap.width() / pixmap.devicePixelRatio(), size, str(size))
                self.assertEqual(pixmap.height() / pixmap.devicePixelRatio(), size, str(size))
                probe = _Probe.from_pixmap(pixmap)
                self.assertGreaterEqual(probe.count(ink, coverage=True), 8,
                                        "%r %d: %r" % (collapsed, size, probe.field()))
                corner = (probe.value(0, 0), probe.value(probe.width - 1, probe.height - 1))
                self.assertIn("clear", corner, "%r %d has no transparent corner: %r"
                              % (collapsed, size, corner))

    def test_the_chevron_icon_and_the_pixmap_agree_on_the_direction(self):
        """The icon, the pixmap and the painted heading are one mark, not three guesses."""
        accent = theme_module.PALETTE["accent"]
        for collapsed, wanted in ((True, "right"), (False, "down")):
            probe = _Probe.from_pixmap(icons.chevron_pixmap(20, accent, collapsed))
            box = probe.bbox(accent, coverage=True)
            self.assertIsNotNone(box, collapsed)
            self.assertEqual(_direction(probe, box, accent), wanted, collapsed)
            icon = icons.chevron_icon(accent, collapsed)
            self.assertFalse(icon.isNull())
            painted = _Probe.from_pixmap(icon.pixmap(20, 20))
            self.assertGreaterEqual(painted.count(accent, coverage=True), 8, collapsed)
            self.assertEqual(_direction(painted, painted.bbox(accent, coverage=True), accent),
                             wanted, collapsed)

    def test_a_heading_and_a_direct_chevron_painting_share_one_raster(self):
        """The heading's mark is :func:`icons.paint_chevron` at the heading's own box, exactly.

        Compared against a plain 1x canvas and not against ``chevron_pixmap``: the pixmap is
        composed at three times the linear size and shrunk, which is the whole point of it (10.44
        refuses to let Qt resample an icon at display time) but which moves a pixel of threshold
        here and there.  A heading draws its mark straight into a ``MARK_W`` square at the widget's
        own ratio, so a same-size canvas at ratio 1 is the identical call from the identical
        fractional origin -- and the row series is the shape, not merely its extent.
        """
        accent = theme_module.PALETTE["accent"]
        head = self._heading("Voxel", "subsection")
        probe = _Probe(head)
        box = probe.bbox(accent, self._mark_box(head), True)
        self.assertIsNotNone(box, "the heading painted no mark at all")
        side = arp_sections.MARK_W
        canvas = QPixmap(side, side)
        canvas.setDevicePixelRatio(1.0)
        canvas.fill(Qt.white)
        icons.paint_chevron(canvas, QRect(0, 0, side, side), accent, False)
        mark = _Probe.from_pixmap(canvas)
        cell = mark.bbox(accent, coverage=True)
        self.assertIsNotNone(cell, "the standalone painting drew nothing at all")
        self.assertEqual(probe.row_widths(accent, box, True),
                         mark.row_widths(accent, cell, True),
                         "heading mark %r, standalone %r" % (box, cell))

    def test_the_spin_arrows_are_triangles_and_not_the_fold_mark(self):
        """The two marks are deliberately different, and both are solid.

        A spin cell is half a field tall and stacked with its twin, so its arrow is squat; a
        heading has a whole square to itself and turns the outline's equilateral triangle.  The
        sizes are what tell them apart at a glance, so a change that made them one shape would
        read as a bug on the panel and pass every direction test above.
        """
        spin = self._spin(theme_module.PALETTE["accent"])
        name, rect, probe, cell = self._cells(spin)[0]
        mark = probe.bbox(theme_module.PALETTE["accent"], cell, True)
        self.assertIsNotNone(mark, "%s: no arrow in the cell" % name)
        head = self._heading("Post", "subsection")
        accent = theme_module.PALETTE["accent"]
        head_probe = _Probe(head)
        fold = head_probe.bbox(accent, self._mark_box(head), True)
        self.assertIsNotNone(fold, "the heading painted no mark at all")
        spin_wide = (mark[2] - mark[0]) > (mark[3] - mark[1])
        self.assertTrue(spin_wide, "the spin arrow is not the squat mark: %r" % (mark,))
        self.assertGreater(fold[3] - fold[1], mark[3] - mark[1],
                           "the heading mark shrank to the spin's: %r %r" % (fold, mark))


# ----------------------------------------------------------------- source walks
class TestPanelSourceRules(unittest.TestCase):
    """The rules that are about what the files call, and so are read off the syntax tree."""

    def _trees(self):
        for path in PRODUCT_FILES:
            with open(path, "r", encoding="utf-8") as handle:
                source = handle.read()
            yield path, source, ast.parse(source, filename=path)

    def _tree_for(self, needle: str):
        for path, source, tree in self._trees():
            if needle in path.replace("\\", "/"):
                return path, source, tree
        self.fail("no product file matching %r in %r" % (needle, PRODUCT_FILES))

    def test_no_widget_is_ever_disabled(self):
        """``setEnabled``, ``setDisabled`` and ``setReadOnly`` are called nowhere in either file.

        An ast walk and not a grep, because the ban is about calls: this module's own docstring
        names the three methods to explain the rule, and a text search reports that as the
        violation.  A collapsed section hides its rows; it never greys them, and a greyed row is
        unreadable the moment it is opened again.
        """
        for path, _source, tree in self._trees():
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and node.attr in BANNED_CALLS:
                    self.fail("%s:%d calls %s"
                              % (path.replace("\\", "/"), node.lineno, node.attr))

    def test_the_ui_layer_does_not_reach_the_render_layer(self):
        """A ``ui`` module may not import ``atreeviewer.render`` at module scope (section 7).

        Read off the tree rather than by importing: the heading widget is a leaf today, and the
        day it grows a preview swatch the wrong import will look perfectly reasonable in a diff.
        """
        for path, _source, tree in self._trees():
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    names = [node.module]
                else:
                    continue
                for name in names:
                    parts = name.split(".")
                    self.assertFalse(parts[:2] == ["atreeviewer", "render"] or parts == ["render"],
                                     "%s imports %s at module scope"
                                     % (path.replace("\\", "/"), name))

    def test_both_files_are_pure_ascii(self):
        """Requirement 7.1: every delivered line is ASCII, docstrings included.

        The marks are drawn rather than taken from a font glyph, and one reason is this rule --
        a down-pointing ``U+25BC`` in a label is exactly the asset-free shortcut the icons module
        exists to avoid, and it would not survive the file's own encoding.
        """
        for path, source, _tree in self._trees():
            bad = [number for number, line in enumerate(source.splitlines(), 1)
                   if any(ord(char) > 127 for char in line)]
            self.assertFalse(bad, "%s has non-ASCII lines: %r"
                             % (path.replace("\\", "/"), bad))

    def test_the_heading_module_is_a_leaf_of_the_ui_layer(self):
        """What the heading file may import, enumerated, so the layering stays a fact.

        Qt, the standard library and its own ``ui`` siblings: that is the whole list, and it is
        what keeps a heading buildable with no controller, no session and no device.  The
        ``annotations`` import counts as a dependency of nothing -- it is the file's first line and
        it is what lets a signature name ``QRect`` without an import to bind the name to.
        """
        path, _source, tree = self._tree_for("arp_sections.py")
        absolute = set()
        siblings = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                absolute.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0:
                    absolute.add((node.module or "").split(".")[0])
                elif node.module:
                    siblings.add(node.module)
                else:
                    # ``from . import icons`` names no module, so the siblings are the aliases.
                    siblings.update(alias.name for alias in node.names)
        self.assertEqual(absolute, {"__future__", "typing", "PySide6"},
                         "%s imports %s" % (path, sorted(absolute)))
        self.assertTrue(siblings, "%s imports no ui sibling at all" % path)
        self.assertLessEqual(siblings, {"icons", "theme", "dock_manager"},
                             "%s reaches outside the ui package: %s"
                             % (path, sorted(siblings)))

    def test_the_spin_box_override_is_the_two_statements_it_claims_to_be(self):
        """``wheelEvent`` is one call and the constructor sets one policy.

        The ruling is small and the fix has to stay small: 10.53's whole argument is that the
        notch is handed on rather than eaten, so a ``wheelEvent`` that accepted, filtered or
        re-posted the event would satisfy the value test above and break the scroll list.  Read
        off the tree so the shape is checked on every run and not merely demonstrated once.
        """
        path, _source, tree = self._tree_for("icons.py")
        klass = next((node for node in tree.body
                      if isinstance(node, ast.ClassDef) and node.name == "ThemedDoubleSpinBox"),
                     None)
        self.assertIsNotNone(klass, "%s lost ThemedDoubleSpinBox" % path)
        wheel = next((fn for fn in klass.body
                      if isinstance(fn, ast.FunctionDef) and fn.name == "wheelEvent"), None)
        self.assertIsNotNone(wheel, "the spin box has no wheelEvent")
        calls = [node.func.attr for node in ast.walk(wheel)
                 if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)]
        self.assertEqual(calls, ["ignore"], "wheelEvent does more than ignore: %r" % calls)
        init = next(fn for fn in klass.body
                    if isinstance(fn, ast.FunctionDef) and fn.name == "__init__")
        policies = [node for node in ast.walk(init)
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "setFocusPolicy"]
        self.assertEqual(len(policies), 1, "the constructor sets the focus policy more than once")
        self.assertEqual(policies[0].args[0].attr, "StrongFocus")
        paints = [node for node in ast.walk(klass)
                  if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                  and node.func.attr in BANNED_CALLS]
        self.assertEqual(paints, [], "the spin box disables something: %r" % paints)


if __name__ == "__main__":
    unittest.main(verbosity=2)
