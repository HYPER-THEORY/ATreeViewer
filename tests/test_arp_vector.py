"""One line of three numeric components and the single stepper that serves them (owner: dev11).

Run directly, no pytest:

    set QT_QPA_PLATFORM=offscreen
    py -3.11 tests/test_arp_vector.py

The case this widget exists for is arithmetic, so most of what follows is measurement.  A
buttoned ``QDoubleSpinBox`` on the committed sheet cannot be pushed under ~119 px -- the floor is
``QAbstractSpinBox``'s "seven m's" content assumption rather than the digits -- so three of them
ask a 437 px viewport (the panel refuses anything narrower than its own 432 px row floor), and three fields with their buttons switched off still ask
237 once the 150 px label column is paid for.  The shape that fits is one stepper for all three
fields instead of three, and the only proof that a shape that small is also a shape that works is
a live widget: the widths below are read off laid-out widgets, the arrows are counted as pixels,
and the wheel is delivered as an event.

Two rulings make the suite unusual and both are the user's, verbatim: **one line, always** (so
several cases here exist only to prove a second line cannot appear, including an ast walk that
forbids the file from owning a layout with rows in it), and **the ``X ``/``Y ``/``Z `` prefixes are
deleted, with no part of that identity allowed to move into a tooltip** (so the identity cases
check the drawn text, the tooltip, the whatsThis and the widget tree, and accept only the
accessible name, which is read out and never painted).

One honest limit, stated rather than hidden.  The ``offscreen`` platform the self test runs under
loads an *empty* font database -- ``QFontDatabase.families()`` answers 0 there and 214 on the
native platform -- so ``horizontalAdvance`` is a stand-in and every absolute pixel figure below
would be a number about the wrong font.  Cases that assert a width *budget* report that as a
blocked case naming this slot and CONTRACT.md 10.116 when there are no families, and the rest --
equality, identity, pixels, events, semantics, teardown, source -- hold on either platform.  The
platform a tier runs on is ``tests/selftest.py's`` decision and not this file's, so the native
reading is taken by the capture instrument, ``tools/arp_ui_shot.py``, which sets it inside its own
process and writes the pictures the budget was argued from.
"""

from __future__ import annotations

import ast
import os
import re
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_PKG_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt  # noqa: E402
from PySide6.QtGui import QFontDatabase, QWheelEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QAbstractSpinBox, QApplication, QDoubleSpinBox, QHBoxLayout, QLabel, QScrollArea,
    QSizePolicy, QVBoxLayout, QWidget,
)

from atreeviewer.ui import arp_vector, icons, theme as theme_module  # noqa: E402

#: The one product file this suite owns, for the source walks at the end.
PRODUCT_FILE = arp_vector.__file__

#: What a widget of this panel may never call, on itself or on a field it heads.
BANNED_CALLS = ("setEnabled", "setDisabled", "setReadOnly")

#: The panel's viewport, and the label column that is taken out of it.  Neither is a bare number:
#: the label width is :data:`atreeviewer.ui.material_editor.ROW_LABEL_W` (150 on this tree), and the
#: viewport is what a panel handed ``W`` px paints into -- ``W - VIEWPORT_CHROME_W``, where the 36 px
#: of chrome is the panel's own 24 px of layout margins plus the theme's 12 px vertical scrollbar
#: (measured unmapped on the secondary screen at DPR 1.0: 473 -> 437, 500 -> 464, 650 -> 614).  The
#: old triple 332/392/445 came from a *mapped* window whose frame leaked 8 px into the client area;
#: CONTRACT.md 10.114 voided it, and once the panel states its own row floor (10.116) a ask below
#: 468 is refused outright, so the delivered viewport never drops under 432 however narrow the dock.
VIEWPORT_CHROME_W = 36
VIEWPORT_W = 437
ROW_LABEL_W = 150

#: The ceiling the triple was commissioned against.  Three ``NoButtons`` boxes were measured at
#: 237 px and the ask was to land "comfortably under 237 + 15", so 252 is the budget and 260 the
#: number a run must never exceed.  The colour triple answers 142 natively; the margin is the
#: point, because a wider range or a bigger font eats it and the case is what notices.
BUDGET_W = 260

#: Declarations the two sheets this widget sets are allowed to contain.  Anything else -- a color,
#: a radius, an image -- is the file leaving the theme's own rendering behind (CONTRACT.md 10.32).
SHEET_PROPERTIES = {"padding", "min-height", "border"}

#: Painting calls that would make the stepper round, soft or textured instead of rectangular.
BANNED_PAINT_CALLS = ("drawEllipse", "drawRoundedRect", "drawPath", "fillPath", "drawPoint",
                      "setClipPath", "drawPixmap", "drawImage", "drawText")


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


def _has_font_metrics() -> bool:
    """Whether this platform can measure text at all."""
    try:
        return len(QFontDatabase.families()) > 0
    except (AttributeError, TypeError):  # pragma: no cover - older binding shape
        return len(QFontDatabase().families()) > 0


def _require_metrics(case: unittest.TestCase) -> None:
    """Report a width-budget case as owed when this platform has no font to budget against.

    The reason names its owner and its ruling because an ownerless skip is how a gate goes quiet:
    CONTRACT.md 10.23 counts a finding nobody is asked about as a failure of the ledger, not a pass.
    """
    if _has_font_metrics():
        return
    case.skipTest(
        "BLOCKED(owner dev8 / arp-ui-vector, contract 10.116): the offscreen platform loads an "
        "empty font database (0 families), so horizontalAdvance answers from a stand-in face and an "
        "absolute pixel budget read here is a number about a typeface the product never ships.  The "
        "logical half of the same claim -- the group's right edge and the row's demand against the "
        "panel's own floor -- is asserted on either platform, so what is owed here is the pixel "
        "figure, which tools/arp_ui_shot.py takes natively; tests/selftest.py chooses the platform "
        "and this file does not second-guess it")


def _destroy(*widgets) -> None:
    """Release the C++ side of every widget a test built.

    ``deleteLater`` is only honoured by a running event loop and these cases never start one, so
    the posted ``DeferredDelete`` is flushed by hand -- the reason ``test_arp_sections`` gives.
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


def _park_secondary(window: QWidget) -> bool:
    """Move a window onto the second monitor before it is mapped, if the platform maps windows.

    The standing rule for this machine is that a test window never covers the main screen.  Under
    ``offscreen`` nothing is mapped anywhere so there is nothing to protect; under the native
    platform a shown window would land on the primary display at its own DPR, so the suite parks
    it the way ``tools/arp_ui_shot.py`` does and refuses to run at all rather than cover the
    user's editor when there is nowhere else to put it.
    """
    app = QApplication.instance()
    if app.platformName() not in ("windows", "cocoa", "xcb"):
        return False
    others = [s for s in app.screens() if s is not app.primaryScreen()]
    if not others:
        raise unittest.SkipTest("native Qt with one screen: showing a window would cover it")
    geo = others[0].geometry()
    window.move(int(geo.x()) + 24, int(geo.y()) + 24)
    return True


def _logical(pixmap):
    """One image on the logical grid, whatever ratio the platform painted it at.

    ``widget.grab()`` on a 1.75x desktop answers in device pixels while every ruling here is
    stated in logical ones.  Nearest neighbour, because a smooth scale blends the theme's fills
    into edge colours no palette constant names.
    """
    image = pixmap.toImage()
    ratio = float(image.devicePixelRatio() or 1.0)
    if ratio <= 1.0 + 1e-9:
        return image
    width = max(1, int(round(image.width() / ratio)))
    height = max(1, int(round(image.height() / ratio)))
    scaled = image.scaled(width, height, Qt.IgnoreAspectRatio, Qt.FastTransformation)
    scaled.setDevicePixelRatio(1.0)
    return scaled


def _wheel(widget: QWidget, pos: QPoint, steps: int) -> QWheelEvent:
    """Send one wheel notch to ``widget`` and hand back the event, accepted state included.

    An angle delta of ``120 * steps`` is one physical notch.  ``sendEvent`` reaches the widget it
    is handed and does not walk an ignored notch to the parent -- that walk is what Qt does for
    an event off a real device -- so ``isAccepted()`` is the half that can be tested here and the
    control below is what makes it evidence (CONTRACT.md 10.53).
    """
    event = QWheelEvent(QPointF(pos), QPointF(widget.mapToGlobal(pos)), QPoint(0, 0),
                        QPoint(0, 120 * steps), Qt.NoButton, Qt.NoModifier,
                        Qt.NoScrollPhase, False)
    QApplication.sendEvent(widget, event)
    return event


def _centre(widget: QWidget) -> QPoint:
    return QPoint(max(1, widget.width() // 2), max(1, widget.height() // 2))


def _triple(parent=None, **kwargs) -> arp_vector.VectorTriple:
    """A colour-shaped triple: 0..1, three decimals, a hundredth step.  The panel's commonest row."""
    spec = dict(low=0.0, high=1.0, places=3, step=0.01, values=(0.634, 0.72, 0.85),
                label="Base Color")
    spec.update(kwargs)
    return arp_vector.VectorTriple(parent, spec["low"], spec["high"], spec["places"],
                                   spec["step"], spec["values"], spec["label"])


def _allocate(triple: arp_vector.VectorTriple, width: int) -> None:
    """Give a triple exactly ``width`` and let its layout answer now rather than at the next loop.

    ``resize`` alone is not enough: the allocation a widget carries is the one its last layout pass
    produced, so a case that resized and measured in the same breath would read the previous width.
    ``setGeometry`` on the layout is the call the show path makes, and it is the one that is
    synchronous.
    """
    triple.resize(width, arp_vector.FIELD_H)
    triple.layout().setGeometry(QRect(0, 0, width, arp_vector.FIELD_H))
    _pump(2)


def _field_widths(triple: arp_vector.VectorTriple, width: int):
    _allocate(triple, width)
    return [f.width() for f in triple.fields()]


def _commit(triple, field, text: str) -> None:
    """Type ``text`` into ``field`` and finish the edit the way a person leaves a field.

    The commit is a focus-out rather than a Return key because that is the route the panel actually
    sees -- a row is left by tab or by a click on the next row -- and it is the route that runs
    ``QAbstractSpinBox``'s validate/fixup.  ``QTest.keyClicks`` is not used: under this binding a
    digit sequence sent to a spin box does not reach its line edit at all (measured -- ``"9.5"``
    arrives as ``".5"`` on the shipped ``ThemedDoubleSpinBox`` too), so it cannot carry a case.
    """
    field.setFocus()
    _pump(2)
    field.lineEdit().setText(text)
    _pump(2)
    others = [other for other in triple.fields() if other is not field]
    others[-1].setFocus()
    _pump(3)


class _Fixture(unittest.TestCase):
    """A mapped host window, parked off the main screen, so focus and grabs mean what they say.

    Shown rather than left hidden for one reason: a child of an unmapped widget cannot take focus,
    so ``hasFocus()`` would answer False for a field the case had just stepped and the ruling that
    the stepper follows the caret could not be tested at all.  Under ``offscreen`` a shown window is
    a virtual one; under the native platform :func:`_park_secondary` moves it to the second monitor
    first, because a test window never covers the user's main screen.
    """

    def setUp(self):
        self.app = _app()
        self.host = QWidget()
        self.host.resize(400, 200)
        _park_secondary(self.host)
        self.host.show()
        _pump(6)

    def tearDown(self):
        _destroy(self.host)

    def _triple(self, **kwargs) -> arp_vector.VectorTriple:
        return _triple(self.host, **kwargs)


# ------------------------------------------------------------------------ sizing
class TestTripleFits(_Fixture):
    """One line, three equal fields, and a width the 437 px viewport can actually pay for."""

    def test_the_triple_fits_the_viewport_it_is_built_for(self):
        """The commission: ``minimumSizeHint`` under 260 at a 150 px label column.

        Reported rather than merely compared, because the number is the deliverable: a colour
        triple measures 142 px natively against a 252 px budget, and the direction triple --
        whose range can print ``-16.000`` -- 178 px.  Both are the *minimum*, so the row keeps the
        difference as slack instead of as a second line.
        """
        _require_metrics(self)
        for tag, spec in (("color", dict()),
                          ("direction", dict(low=-16.0, high=16.0, step=0.1, places=3,
                                             values=(0.466, 0.744, 0.478), label="Light Direction"))):
            triple = self._triple(**spec)
            width = triple.minimumSizeHint().width()
            self.assertLessEqual(
                width, BUDGET_W,
                "%s triple needs %d px, over the %d px ceiling (three NoButtons boxes measured "
                "237, the budget was 237+15)" % (tag, width, BUDGET_W))
            self.assertLess(width, 200, "%s triple regressed above 200 px: %d" % (tag, width))

    def test_the_minimum_is_the_sum_of_the_parts_the_file_names(self):
        """Three fields, two gaps, one strip -- and nothing else in the number.

        Read off the laid-out widget rather than off the constant, so a fourth spacer, a margin or
        a frame that crept into the layout shows up as an inequality here instead of as a row that
        stops fitting the panel.
        """
        triple = self._triple()
        hint = triple.minimumSizeHint()
        widths = [f.minimumSizeHint().width() for f in triple.fields()]
        self.assertEqual(
            hint.width(),
            sum(widths) + arp_vector.FIELD_GAP * 2 + arp_vector.STRIP_W,
            "minimumSizeHint %d is not 3 fields %r + 2 gaps + strip %d"
            % (hint.width(), widths, arp_vector.STRIP_W))
        self.assertEqual(hint.height(), arp_vector.FIELD_H)

    def test_the_three_fields_come_out_exactly_equal_at_the_minimum(self):
        """Equal by construction, not equal by luck of the rounding.

        Every field gets the same stretch factor and the same size policy, and at the triple's own
        minimum the layout has nothing left to distribute, so the three widths have to be the same
        integer.  A one-pixel difference here would mean the fields were sized independently, which
        is how a row ends up with the third number clipped.
        """
        triple = self._triple()
        widths = _field_widths(triple, triple.minimumSizeHint().width())
        self.assertEqual(len(widths), triple.FIELDS)
        self.assertEqual(len(set(widths)), 1, "fields are not equal at the minimum: %r" % widths)
        self.assertEqual(triple.strip().width(), arp_vector.STRIP_W)

    def test_surplus_width_is_shared_and_never_lands_on_one_field(self):
        """A row wider than the triple is not a row with one wide box.

        At the panel's 437 px viewport the triple is given more than it needs.  The surplus goes to
        all three fields, so the only rounding the layout can do is the pixel that ``437`` cannot
        divide by three -- never a field left at its minimum while its neighbour stretches.
        """
        triple = self._triple()
        widths = _field_widths(triple, VIEWPORT_W)
        self.assertLessEqual(max(widths) - min(widths), 1,
                             "surplus landed unevenly: %r" % widths)
        for width in widths:
            self.assertGreaterEqual(width, min(f.minimumSizeHint().width() for f in triple.fields()))

    def test_the_triple_is_one_line_tall_and_says_so_twice(self):
        """``sizeHint`` and ``minimumSizeHint`` are the same width, and the height is fixed.

        The ruling is "one line, always", and the way a widget breaks it is by answering a taller
        hint than its minimum so a squeezed layout wraps it.  Equal hints plus a ``Fixed`` vertical
        policy is the pair that makes wrapping impossible rather than merely unlikely.
        """
        triple = self._triple()
        self.assertEqual(triple.sizeHint(), triple.minimumSizeHint(),
                         "a sizeHint above the minimum is what lets a layout fold the row")
        self.assertEqual(triple.sizeHint().height(), theme_module.CONTROL_H)
        self.assertEqual(triple.sizePolicy().verticalPolicy(), QSizePolicy.Policy.Fixed)
        self.assertEqual(triple.height(), arp_vector.FIELD_H)

    def test_a_field_fits_its_own_widest_number(self):
        """The sizing is data-driven, so a bigger range buys its pixels back instead of clipping.

        A colour triple prints ``0.634`` and a direction triple prints ``-16.000``; the second is
        wider because its digits are wider, and both are measured from the field's own range rather
        than from one constant shared by every row in the panel.
        """
        color = self._triple()
        direction = self._triple(low=-16.0, high=16.0, step=0.1, values=(0.466, 0.744, 0.478),
                                 label="Light Direction")
        wide = _field_widths(direction, direction.minimumSizeHint().width())[0]
        narrow = _field_widths(color, color.minimumSizeHint().width())[0]
        self.assertGreater(wide, narrow,
                           "a range that prints a sign and seven characters got the colour's width")
        for triple in (color, direction):
            for field in triple.fields():
                metrics = field.fontMetrics()
                widest = max(metrics.horizontalAdvance(
                    arp_vector.component_text(candidate, field.decimals()))
                    for candidate in (field.minimum(), field.maximum(), field.value()))
                area = field.width() - 2 * (arp_vector.FIELD_PAD_X + arp_vector.FIELD_FRAME_W)
                self.assertGreaterEqual(area, widest,
                                        "a field cannot show the widest number its range allows")


# ------------------------------------------------------------------- identity
class TestNoIdentityText(_Fixture):
    """Nothing says which component is which, and no half of that ban is moved elsewhere."""

    def test_no_field_carries_a_prefix_a_suffix_or_a_letter(self):
        """``X ``, ``Y `` and ``Z `` are deleted, not relocated.

        The drawn text is checked as a pattern rather than against a list of three strings, because
        the ruling is about what a field can show and not about the three prefixes that happened to
        ship: a field's whole display is digits, a sign and a point.
        """
        triple = self._triple()
        for index, field in enumerate(triple.fields()):
            self.assertEqual(field.prefix(), "", "field %d still has a prefix %r"
                             % (index, field.prefix()))
            self.assertEqual(field.suffix(), "", "field %d still has a suffix %r"
                             % (index, field.suffix()))
            shown = field.cleanText()
            self.assertTrue(re.fullmatch(r"-?\d+(\.\d+)?", shown),
                            "field %d shows %r, which is not digits alone" % (index, shown))
            self.assertEqual(field.buttonSymbols(),
                             QAbstractSpinBox.ButtonSymbols.NoButtons)

    def test_the_identity_was_not_moved_into_a_tooltip(self):
        """The second half of the ruling: abusing a tooltip is banned outright.

        A tooltip is invisible to the eye and visible to a mouse, which is the worst possible place
        for the information that decides whether a person edited green or blue.  Empty tooltip,
        empty whatsThis, on the triple and on all three fields.
        """
        triple = self._triple()
        for widget in [triple] + triple.fields() + [triple.strip()]:
            self.assertEqual(widget.toolTip(), "",
                             "%s carries a tooltip" % widget.metaObject().className())
            self.assertEqual(widget.whatsThis(), "",
                             "%s carries whatsThis" % widget.metaObject().className())

    def test_the_widget_draws_no_text_of_its_own_at_all(self):
        """No label child, no title, and the parameter name only as an accessible name.

        The triple is three boxes and a stepper.  A :class:`QLabel` anywhere under it -- visible or
        not -- would be the composite row the ruling refuses, and the ordinal names a screen reader
        says are the one place position may be written down, because they are never painted.
        """
        triple = self._triple()
        self.assertEqual(triple.findChildren(QLabel), [], "the triple grew a label")
        self.assertEqual(triple.accessibleName(), "Base Color, three components")
        for index, field in enumerate(triple.fields()):
            name = field.accessibleName()
            self.assertEqual(name, "Base Color component %s" % arp_vector.ORDINALS[index])
            for letter in ("X", "Y", "Z"):
                self.assertNotIn(letter, name, "an axis letter reached %r" % name)

    def test_an_unlabelled_triple_names_its_components_anyway(self):
        """Three unnamed boxes are indistinguishable to a screen reader.

        The panel can build a triple with no parameter name, and the ordinal still has to arrive --
        otherwise the accessible fallback becomes the very axis letter the ruling deleted.
        """
        triple = self._triple(label="")
        self.assertEqual(triple.label(), "")
        self.assertEqual(triple.accessibleName(), "")
        for index, field in enumerate(triple.fields()):
            self.assertEqual(field.accessibleName(),
                             "component %s" % arp_vector.ORDINALS[index])


# ------------------------------------------------------------------- the strip
class TestStepperStripPaints(_Fixture):
    """The strip is a control with marks in it, and the marks are counted as pixels."""

    def test_the_strip_paints_two_triangles_and_not_an_empty_box(self):
        """An empty box is the failure this file is named for, so it is measured and not assumed.

        ``QStyleSheetStyle`` delegates a spin arrow to the base style at metrics this theme does not
        reach, which is how a correctly configured button ends up with nothing in it
        (CONTRACT.md 10.32).  The only answer is a grab: each cell is asked for pixels that are not
        the cell's own fill, and a cell with none is a box.
        """
        triple = self._triple()
        strip = triple.strip()
        strip.resize(arp_vector.STRIP_W, arp_vector.FIELD_H)
        _allocate(triple, triple.minimumSizeHint().width())
        image = _logical(strip.grab())
        up, down = strip.cells()
        fill = theme_module.PALETTE[arp_vector.STRIP_FILL]
        fill_rgb = int(fill[1:3], 16) << 16 | int(fill[3:5], 16) << 8 | int(fill[5:7], 16)
        for name, rect in (("up", up), ("down", down)):
            self.assertGreater(rect.width(), 4, "%s cell is too narrow to hold a mark" % name)
            self.assertGreater(rect.height(), 4, "%s cell is too short to hold a mark" % name)
            ink = 0
            for y in range(rect.top(), rect.bottom() + 1):
                for x in range(rect.left(), rect.right() + 1):
                    if x >= image.width() or y >= image.height():
                        continue
                    if (image.pixel(x, y) & 0xFFFFFF) != fill_rgb:
                        ink += 1
            self.assertGreater(ink, 6,
                               "the %s cell of the strip is its own fill everywhere: empty box" % name)

    def test_the_strip_and_the_base_spin_box_paint_the_same_mark(self):
        """One arrow function, so a stepper in a triple and one in a one-number row cannot drift.

        :func:`atreeviewer.ui.icons.paint_spin_arrows` is the call the themed spin box already makes;
        the strip calls it with its own two rectangles.  Checked by name rather than by pixels
        because the pixels of the base class are already held by ``test_arp_sections``.
        """
        source = open(PRODUCT_FILE, "r", encoding="utf-8").read()
        tree = ast.parse(source, filename=PRODUCT_FILE)
        klass = next(node for node in tree.body
                     if isinstance(node, ast.ClassDef) and node.name == "StepperStrip")
        paint = next(fn for fn in klass.body
                     if isinstance(fn, ast.FunctionDef) and fn.name == "paintEvent")
        called = [node.func.attr for node in ast.walk(paint)
                  if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)]
        self.assertIn("paint_spin_arrows", called, "the strip stopped using the shared mark")

    def test_the_cells_are_the_hit_test_and_the_paint_at_once(self):
        """A glyph and the area that answers a click have to come out of one query.

        Every row of the strip is asked twice: once as ``cell_at`` and once as the rectangle the
        painter fills.  They must agree, and no row may belong to neither, or a press between two
        cells would step nothing while looking like it stepped something.
        """
        triple = self._triple()
        strip = triple.strip()
        strip.resize(arp_vector.STRIP_W, arp_vector.FIELD_H)
        up, down = strip.cells()
        self.assertEqual(up.bottom() + 1, down.top(), "the two cells leave a row nobody owns")
        for y in range(strip.height()):
            found = strip.cell_at(y)
            self.assertNotEqual(found, 0, "row %d belongs to neither cell" % y)
            rect = up if found > 0 else down
            self.assertTrue(rect.contains(QPoint(1, y)),
                            "row %d is answered by %d but sits outside its rect" % (y, found))
        self.assertEqual(strip.cell_at(-1), 0)
        self.assertEqual(strip.cell_at(strip.height()), 0)

    def test_the_strip_is_not_a_fourth_tab_stop(self):
        """It steps a field that is already in the tab order.

        ``Qt.NoFocus`` is also what makes the rest of the design work: a click on the strip leaves
        the caret where it was, so the field the strip answers is the field the person was looking
        at, and the accent border they already see is the answer to "which number moved".
        """
        triple = self._triple()
        self.assertEqual(int(triple.strip().focusPolicy()), int(Qt.NoFocus))
        for field in triple.fields():
            self.assertEqual(int(field.focusPolicy()), int(Qt.StrongFocus))


# ---------------------------------------------------------------- behaviour
class TestStepperBehaviour(_Fixture):
    """Which field the strip moves, and what one press costs."""

    def test_the_strip_steps_the_field_that_holds_focus(self):
        """The defined target: focused field, else the last one focused, else the first.

        Checked on all three positions, because "the focused field" is only a rule if the middle
        one is not secretly the first.  The two neighbours are asserted unchanged in the same
        breath -- a triple that stepped all three would look alive in a screenshot and be useless.
        """
        triple = self._triple()
        for index in range(triple.FIELDS):
            triple.set_values((0.634, 0.72, 0.85))
            triple.set_target(index)
            before = triple.values()
            self.assertEqual(triple.target_index(), index)
            triple.step(1)
            after = triple.values()
            self.assertAlmostEqual(after[index], before[index] + triple.single_step(), 6)
            for other in range(triple.FIELDS):
                if other != index:
                    self.assertAlmostEqual(after[other], before[other], 6,
                                           "stepping component %d moved %d" % (index, other))

    def test_an_untouched_triple_gives_the_strip_to_the_first_component(self):
        """The default has to be defined, and it has to announce itself.

        Before anything is clicked the strip belongs to the left field, and the first press moves
        the caret there -- so the accent ring names the number that changed on the very press that
        establishes the rule, rather than the person having to discover it by trial.
        """
        triple = self._triple()
        self.assertEqual(triple.target_index(), 0)
        before = triple.values()
        triple.step(1)
        self.assertAlmostEqual(triple.values()[0], before[0] + triple.single_step(), 6)
        self.assertTrue(triple.fields()[0].hasFocus(),
                        "the default press changed a number without moving the ring to it")

    def test_a_press_on_the_lower_cell_moves_the_target_down_once(self):
        """A real click through the widget's own mouse route, not a call to ``step``.

        ``QTest`` delivers the press at a point inside the lower cell, which is the only way to
        check that the cell geometry, the hit test and the owner lookup are wired to each other;
        calling :meth:`VectorTriple.step` directly would pass on a strip that answered nothing.
        """
        triple = self._triple()
        strip = triple.strip()
        _allocate(triple, triple.minimumSizeHint().width())
        triple.set_target(2)
        before = triple.values()[2]
        down = strip.cells()[1]
        QTest.mouseClick(strip, Qt.LeftButton, Qt.NoModifier,
                         QPoint(down.center().x(), down.center().y()))
        _pump(3)
        self.assertAlmostEqual(triple.values()[2], before - triple.single_step(), 6,
                               "a click in the lower cell did not step down")
        QTest.mouseClick(strip, Qt.LeftButton, Qt.NoModifier,
                         QPoint(strip.cells()[0].center().x(), strip.cells()[0].center().y()))
        _pump(3)
        self.assertAlmostEqual(triple.values()[2], before, 6, "the upper cell did not come back")
        strip.stop()

    def test_a_held_cell_keeps_stepping_and_a_released_one_stops(self):
        """Hold-to-repeat, at the 400/60 ms the style itself uses for its spin buttons.

        The first tick of the timer only shortens the interval, which is Qt's own shape for this;
        the ticks after that step.  ``stop`` has to leave nothing pending, because the panel
        destroys rows on collapse and a timer outliving its field is a callback into a dead widget.
        """
        triple = self._triple()
        strip = triple.strip()
        triple.set_target(1)
        self.assertEqual(strip.pressed_cell(), 0)
        strip.start(1)
        self.assertEqual(strip.pressed_cell(), 1)
        self.assertTrue(strip._repeat.isActive())
        self.assertEqual(strip._repeat.interval(), arp_vector.STRIP_HOLD_MS)
        middle = triple.values()[1]
        strip._on_repeat()
        self.assertEqual(strip._repeat.interval(), arp_vector.STRIP_REPEAT_MS)
        self.assertAlmostEqual(triple.values()[1], middle, 6, "the first tick already stepped")
        strip._on_repeat()
        self.assertAlmostEqual(triple.values()[1], middle + triple.single_step(), 6)
        strip.stop()
        self.assertEqual(strip.pressed_cell(), 0)
        self.assertFalse(strip._repeat.isActive())

    def test_one_change_to_the_triple_is_one_signal(self):
        """The panel writes the row back on ``values_changed``, so a load must not write thrice.

        :meth:`VectorTriple.set_values` blocks the three fields and emits once at the end, and a
        load that lands on the same numbers emits not at all -- otherwise opening a session would
        mark every parameter row dirty.
        """
        triple = self._triple()
        seen = []
        triple.values_changed.connect(lambda value: seen.append(value))
        triple.set_values((0.634, 0.72, 0.85))
        self.assertEqual(seen, [], "a load that changed nothing emitted")
        triple.set_values((0.1, 0.2, 0.3))
        self.assertEqual(len(seen), 1, "one load emitted %d times" % len(seen))
        self.assertEqual(seen[0], triple.values())
        triple.fields()[0].setValue(0.5)
        self.assertEqual(len(seen), 2, "a user edit did not emit")


# --------------------------------------------------------------------- wheel
class TestWheelHandoff(_Fixture):
    """A notch anywhere on the row belongs to the list behind it (CONTRACT.md 10.53)."""

    def _area(self):
        """A scroll area with enough rows to scroll, holding the triple under test."""
        area = QScrollArea()
        area.setWidgetResizable(True)
        body = QWidget()
        column = QVBoxLayout(body)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(2)
        triple = None
        for index in range(24):
            row = _triple(body, label="row %d" % index)
            if index == 12:
                triple = row
            column.addWidget(row)
        area.setWidget(body)
        area.resize(300, 160)
        _park_secondary(area)
        area.show()
        _pump(8)
        self.addCleanup(_destroy, area)
        return area, triple

    def test_a_notch_over_a_field_or_the_strip_is_handed_on(self):
        """All four editable-looking parts refuse the notch, and none of them steps.

        The strip is not editable but it is in the way of the list, so it is in the same case as
        the fields.  Values are compared before and after, so a widget that accepted the notch by
        stepping would fail here rather than in the panel.
        """
        area, triple = self._area()
        triple.set_values((0.634, 0.72, 0.85))
        area.verticalScrollBar().setValue(0)
        targets = list(triple.fields()) + [triple.strip()]
        for widget in targets:
            before = triple.values()
            event = _wheel(widget, _centre(widget), 1)
            _pump(3)
            name = widget.metaObject().className()
            self.assertFalse(event.isAccepted(), "%s swallowed the notch" % name)
            self.assertEqual(triple.values(), before, "%s stepped on a wheel notch" % name)

    def test_the_same_notch_still_reaches_a_plain_spin_box(self):
        """The control that turns the case above into evidence.

        ``sendEvent`` reaches the widget it is handed, so a value that stayed put could in
        principle mean the notch never arrived.  It arrives: the identical delivery steps a plain
        ``QDoubleSpinBox``, which is exactly what the triple's fields refused to do.
        """
        control = QDoubleSpinBox(self.host)
        control.setRange(0.0, 1.0)
        control.setSingleStep(0.01)
        control.setValue(0.5)
        control.resize(60, theme_module.CONTROL_H)
        control.show()
        _pump(4)
        event = _wheel(control, _centre(control), 1)
        self.assertTrue(event.isAccepted(), "the delivery itself is broken")
        self.assertNotAlmostEqual(control.value(), 0.5, 6,
                                  "a plain field took no step from this delivery: %.3f"
                                  % control.value())

    def test_the_row_sits_in_a_viewport_that_does_scroll(self):
        """The other half of the proof: the notch has somewhere to go.

        Ignoring an event is only useful if the walk-up lands on a scrolling viewport.  Two things
        are checked -- that every part of the triple is inside the scroll area's viewport by the
        parent chain, which is the route Qt walks, and that the same notch delivered to that
        viewport moves its bar, which is the destination the route reaches.
        """
        area, triple = self._area()
        bar = area.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0,
                           "the fixture does not scroll, so the destination half proves nothing")
        for widget in list(triple.fields()) + [triple.strip()]:
            walk = widget.parentWidget()
            found = False
            while walk is not None:
                if walk is area.viewport():
                    found = True
                    break
                walk = walk.parentWidget()
            self.assertTrue(found, "%s is not inside the scroll area's viewport"
                            % widget.metaObject().className())
        bar.setValue(0)
        _wheel(area.viewport(), QPoint(10, 10), -3)
        _pump(4)
        self.assertGreater(bar.value(), 0, "the viewport the notch walks to does not scroll")


# ---------------------------------------------------------------- semantics
class TestSpinSemanticsSurvive(_Fixture):
    """Squeezing the chrome did not take the fields out of ``QDoubleSpinBox``."""

    def test_a_typed_value_cannot_escape_the_range(self):
        """A number the range does not allow never arrives, which is what keeps the width honest.

        ``QDoubleSpinBox`` answers an out-of-range edit by *rejecting* it -- the field keeps its
        previous value -- rather than by clamping the text in place, and either way the property the
        sizing depends on holds: after a typed commit the field shows a number inside its range, so
        it can never end up printing more characters than the pixels it reserved.  Measured on the
        shipped box as well, so this is Qt's rule and not something this widget added.
        """
        triple = self._triple()
        field = triple.fields()[1]
        for text in ("9.5", "-4", "12.000"):
            _commit(triple, field, text)
            self.assertLessEqual(field.value(), field.maximum(),
                                 "typing %r put the field above its range" % text)
            self.assertGreaterEqual(field.value(), field.minimum(),
                                    "typing %r put the field below its range" % text)
            shown = field.cleanText()
            self.assertTrue(re.fullmatch(r"-?\d+(\.\d+)?", shown),
                            "after %r the field shows %r" % (text, shown))
            self.assertLessEqual(field.fontMetrics().horizontalAdvance(shown),
                                 field.width() - 2 * (arp_vector.FIELD_PAD_X
                                                       + arp_vector.FIELD_FRAME_W),
                                 "typing %r left the field showing more than it fits" % text)

    def test_a_typed_value_keeps_its_decimals(self):
        """An accepted edit is re-printed at the field's own decimal count, not at the typed one.

        ``0.42`` becomes ``0.420``: the string a field displays is the string the width was measured
        from, which is the whole reason :func:`arp_vector.component_text` exists instead of a
        constant.  A long input is rejected rather than rounded -- ``0.123456`` at three decimals
        does not commit -- so the field's printed form is always its own.
        """
        triple = self._triple()
        field = triple.fields()[0]
        _commit(triple, field, "0.42")
        self.assertAlmostEqual(field.value(), 0.42, 6, "a valid typed value did not commit")
        self.assertEqual(field.cleanText(), "0.420", "the decimals of the field were not applied")
        _commit(triple, field, "0.123456")
        self.assertAlmostEqual(field.value(), 0.42, 6,
                               "an over-precise input committed instead of being rejected")
        self.assertEqual(field.decimals(), 3)
        self.assertEqual(arp_vector.component_text(0.1234, 3), "0.123")
        self.assertEqual(arp_vector.component_text(-16.0, 3), "-16.000")
        self.assertEqual(arp_vector.component_text(1024.0, 0), "1024")

    def test_the_range_clamps_and_the_ends_stop(self):
        """``setValue`` past either end lands on the end, and stepping at an end stays there.

        The other half of the same guarantee, through the API the panel loads a session with: three
        decimals survive a long number, the ends clamp, and no press at the top wraps to the bottom.
        A colour that wrapped from 1.0 to 0.0 on the ninth click would be a bug the screenshots show
        and the arithmetic hides.
        """
        triple = self._triple()
        field = triple.fields()[0]
        field.setValue(0.123456)
        self.assertAlmostEqual(field.value(), 0.123, 6, "the decimals were not rounded")
        self.assertEqual(field.cleanText(), "0.123")
        field.setValue(9.0)
        self.assertAlmostEqual(field.value(), 1.0, 6)
        field.setValue(-9.0)
        self.assertAlmostEqual(field.value(), 0.0, 6)
        field.setValue(field.maximum())
        triple.set_target(0)
        triple.step(1)
        self.assertAlmostEqual(field.value(), field.maximum(), 6, "the top of the range wrapped")
        field.setValue(field.minimum())
        triple.step(-1)
        self.assertAlmostEqual(field.value(), field.minimum(), 6, "the bottom of the range wrapped")

    def test_the_fields_are_still_double_spin_boxes(self):
        """Everything a spin box does besides the wheel and the buttons is untouched.

        ``valueFromText``, the step, the range and the inheritance are all checked because the whole
        design rests on the fields being ordinary ``QDoubleSpinBox`` objects with their buttons
        switched off: a subclass that stopped being one would pass every pixel case above and break
        the panel that reads ``value()`` back.
        """
        triple = self._triple()
        for field in triple.fields():
            self.assertIsInstance(field, QDoubleSpinBox)
            self.assertIsInstance(field, icons.ThemedDoubleSpinBox)
            self.assertAlmostEqual(field.valueFromText("0.250"), 0.25, 6)
            self.assertAlmostEqual(field.singleStep(), 0.01, 9)
            self.assertAlmostEqual(field.minimum(), 0.0, 9)
            self.assertAlmostEqual(field.maximum(), 1.0, 9)
        triple.set_step(0.5)
        self.assertAlmostEqual(triple.single_step(), 0.5, 9)
        triple.set_range(-2.0, 2.0, 2, 0.25)
        self.assertEqual(triple.decimals(), 2)
        for field in triple.fields():
            self.assertAlmostEqual(field.minimum(), -2.0, 9)
            self.assertAlmostEqual(field.maximum(), 2.0, 9)
            self.assertAlmostEqual(field.singleStep(), 0.25, 9)

    def test_a_range_change_re_measures_instead_of_clipping(self):
        """Widening the range has to widen the fields, or the new digits arrive cut off.

        ``set_range`` is the door a parameter table's min/max walk through, and the row that fits at
        construction is only still a row that fits if the minimum follows the text.
        """
        triple = self._triple()
        before = triple.minimumSizeHint().width()
        triple.set_range(-99999.0, 99999.0, 3, 1.0)
        after = triple.minimumSizeHint().width()
        self.assertGreater(after, before,
                           "a range that prints eleven characters kept the %d px it needed for "
                           "five" % before)
        widths = _field_widths(triple, triple.minimumSizeHint().width())
        self.assertEqual(len(set(widths)), 1, "the re-measured fields stopped being equal: %r"
                         % widths)


# ------------------------------------------------------------------ teardown
class TestDispose(_Fixture):
    """The panel destroys its rows on release (CONTRACT.md 10.42), so this has to be safe to call."""

    def test_dispose_drops_every_reference_the_widget_holds(self):
        """Fields, strip, timer and connections all go, in that order.

        The two things that outlive a ``deleteLater`` are the strip's live timer and the field list
        the signals are bound to.  Both are dropped before the widget is unparented, and the object
        is a shell afterwards: :meth:`values` answers empty and nothing is connected to anything.
        """
        triple = self._triple()
        strip = triple.strip()
        strip.start(1)
        seen = []
        triple.values_changed.connect(lambda value: seen.append(value))
        triple.dispose()
        self.assertTrue(triple.disposed)
        self.assertEqual(triple.fields(), [])
        self.assertIsNone(triple.strip())
        self.assertEqual(triple.values(), ())
        self.assertFalse(strip._repeat.isActive(), "the repeat timer outlived the row")
        triple.values_changed.emit((1.0, 2.0, 3.0))
        self.assertEqual(seen, [], "a disposed triple still has a listener attached")

    def test_dispose_is_idempotent_and_leaves_no_child_behind(self):
        """Collapse and release can both reach the same row.

        A second call is a no-op rather than an ``AttributeError`` on a cleared list, and the host
        ends up with no triple in it, which is what lets the panel forget the row entirely.
        """
        triple = self._triple()
        triple.dispose()
        triple.dispose()
        _pump(4)
        self.assertEqual([c for c in self.host.children()
                          if isinstance(c, arp_vector.VectorTriple)], [])

    def test_a_disposed_widget_answers_without_raising(self):
        """Every public door checks the flag, because the panel does not know when it lost the row.

        ``set_values``, ``set_range``, ``set_step``, ``step`` and ``target_index`` are the calls a
        stale reference could still make from a queued signal, and each one has to be quiet.
        """
        triple = self._triple()
        triple.dispose()
        triple.set_values((0.5, 0.5, 0.5))
        triple.set_range(0.0, 1.0, 3, 0.1)
        triple.set_step(0.1)
        self.assertEqual(triple.step(1), 0.0)
        self.assertEqual(triple.single_step(), 0.0)
        self.assertEqual(triple.decimals(), 0)
        triple.set_target(2)
        self.assertEqual(triple.target_index(), 0)


# -------------------------------------------------------------------- source
class TestVectorSourceRules(unittest.TestCase):
    """Rules about what the file *calls*, which are only readable off the syntax tree."""

    def _tree(self):
        with open(PRODUCT_FILE, "r", encoding="utf-8") as handle:
            source = handle.read()
        return source, ast.parse(source, filename=PRODUCT_FILE)

    def _sheets(self):
        """Every stylesheet the module sets, resolved from the names it passes to the call."""
        source, tree = self._tree()
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr == "setStyleSheet":
                self.assertEqual(len(node.args), 1, "a setStyleSheet call with odd arguments")
                arg = node.args[0]
                self.assertIsInstance(arg, ast.Name,
                                      "a sheet is written inline instead of as a named constant")
                names.add(arg.id)
        self.assertEqual(names, {"FIELD_SHEET", "FIELD_EDIT_SHEET"},
                         "the module sets sheets through %r" % sorted(names))
        return [(name, str(getattr(arp_vector, name))) for name in sorted(names)]

    def test_no_widget_is_ever_disabled(self):
        """``setEnabled``, ``setDisabled`` and ``setReadOnly`` are called nowhere in the file.

        An ast walk and not a grep, because the ban is about calls and this module's own docstring
        names the three methods to explain the rule -- a text search reports that as the violation.
        A greyed field is also the wrong answer twice over: it is unreadable at the moment the row
        is opened again, and a triple that cannot be typed into is not a parameter editor.
        """
        _source, tree = self._tree()
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in BANNED_CALLS:
                self.fail("%s:%d calls %s"
                          % (PRODUCT_FILE.replace("\\", "/"), node.lineno, node.attr))

    def test_the_file_never_grows_a_second_line(self):
        """One layout, horizontal, and no widget in the file that could stack a row.

        The ruling forbids the two-line composite outright, so the ban is written as the shape that
        causes it: a ``QVBoxLayout``/``QGridLayout``/``QFormLayout`` anywhere in the module, or a
        second layout in the triple's constructor, is the row splitting in half.
        """
        _source, tree = self._tree()
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id.endswith("Layout"):
                names.add(node.id)
            if isinstance(node, ast.ClassDef) and node.name == "VectorTriple":
                init = next(fn for fn in node.body
                            if isinstance(fn, ast.FunctionDef) and fn.name == "__init__")
                built = [call.func.id for call in ast.walk(init)
                         if isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                         and call.func.id.endswith("Layout")]
                self.assertEqual(built, ["QHBoxLayout"],
                                 "the triple builds %r" % built)
        self.assertEqual(names, {"QHBoxLayout"}, "%s builds more than a horizontal row" % names)

    def test_every_sheet_the_widget_sets_is_size_only(self):
        """No asset, no colour, no radius: the sheets change padding and nothing else (10.32).

        Collected through the ``setStyleSheet`` calls rather than from the two constants by name, so
        a third sheet added later is measured by this case instead of escaping it.  The committed
        theme owns every fill, ink, border and focus ring in the row; this file's argument is about
        width, and a sheet that also restyled would be a second opinion on the theme.
        """
        sheets = self._sheets()
        self.assertEqual(len(sheets), 2)
        for name, sheet in sheets:
            self.assertNotIn("image", sheet, "%s mentions an image" % name)
            self.assertNotIn("url(", sheet, "%s loads a resource" % name)
            self.assertNotIn("border-radius", sheet, "%s rounds a corner" % name)
            self.assertNotIn("#", sheet, "%s names a color literal" % name)
            self.assertNotIn("rgb(", sheet, "%s names a color function" % name)
            body = sheet[sheet.index("{") + 1:sheet.rindex("}")]
            for declaration in body.split(";"):
                if not declaration.strip():
                    continue
                property_name = declaration.split(":")[0].strip()
                self.assertIn(property_name, SHEET_PROPERTIES,
                              "%s declares %r, which is not a size" % (name, property_name))

    def test_the_strip_paints_only_palette_roles_and_only_rectangles(self):
        """No circle and no off-palette ink (CONTRACT.md 10.44/10.46/10.47).

        Every colour the strip fills with is read out of :data:`theme.PALETTE` by a key that exists
        there, and the drawing calls are the rectangular set: three lines, a fill, and the shared
        arrow function.  A ``drawEllipse`` or a ``drawPath`` in here would be the round mark and the
        soft edge the rulings already refused.
        """
        _source, tree = self._tree()
        klass = next(node for node in tree.body
                     if isinstance(node, ast.ClassDef) and node.name == "StepperStrip")
        paint = next(fn for fn in klass.body
                     if isinstance(fn, ast.FunctionDef) and fn.name == "paintEvent")
        roles = []
        calls = []
        for node in ast.walk(paint):
            if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute) \
                    and node.value.attr == "PALETTE":
                key = node.slice
                if isinstance(key, ast.Constant):
                    roles.append(str(key.value))
                elif isinstance(key, ast.Name):
                    value = getattr(arp_vector, key.id, None)
                    self.assertIsInstance(
                        value, str,
                        "the strip paints with %s, which is not a named palette role" % key.id)
                    roles.append(value)
                else:
                    self.fail("the strip paints with a computed palette key")
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                calls.append(node.func.attr)
        for role in roles:
            self.assertIn(role, theme_module.PALETTE,
                          "the strip paints %r, which the palette does not define" % role)
        self.assertTrue(roles, "the strip paints no palette role at all")
        for name in ("bg_alt", "border", "border_soft", "hover", "accent_dim", "fg"):
            self.assertIn(name, roles, "the strip no longer paints with the %s role" % name)
        banned = [call for call in calls if call in BANNED_PAINT_CALLS]
        self.assertEqual(banned, [], "the strip draws %r" % banned)

    def test_the_ui_layer_does_not_reach_the_render_layer(self):
        """A ``ui`` module may not import ``atreeviewer.render`` at module scope (section 7).

        Read off the tree rather than by importing: the triple is a leaf today, and the day it grows
        a live preview the wrong import will look perfectly reasonable in a diff.  This file goes
        further than its siblings and imports the render package nowhere at all -- a triple takes a
        range, a decimal count, a step and three numbers, and whoever owns the parameter table can
        produce those five.
        """
        _source, tree = self._tree()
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
                                 % (PRODUCT_FILE.replace("\\", "/"), name))

    def test_the_module_is_a_leaf_of_the_ui_layer(self):
        """Qt, the standard library and its own ``ui`` siblings: that is the whole list.

        It is what keeps a triple buildable with no controller, no session and no device, and it is
        the same enumeration ``test_arp_sections`` holds its heading file to.
        """
        _source, tree = self._tree()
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
                    siblings.update(alias.name for alias in node.names)
        self.assertEqual(absolute, {"__future__", "typing", "PySide6"},
                         "%s imports %s" % (PRODUCT_FILE, sorted(absolute)))
        self.assertLessEqual(siblings, {"icons", "theme"},
                             "%s reaches outside the ui package: %s"
                             % (PRODUCT_FILE, sorted(siblings)))

    def test_the_file_is_pure_ascii(self):
        """Requirement 7.1: every delivered line is ASCII, docstrings included.

        The arrows are painted rather than taken from a font glyph, and one reason is this rule -- a
        ``U+25B2`` in a label is exactly the shortcut the icons module exists to avoid.
        """
        source, _tree = self._tree()
        bad = [number for number, line in enumerate(source.splitlines(), 1)
               if any(ord(char) > 127 for char in line)]
        self.assertFalse(bad, "%s has non-ASCII lines: %r"
                         % (PRODUCT_FILE.replace("\\", "/"), bad))

    def test_the_field_paint_route_is_the_one_statement_it_claims_to_be(self):
        """``paintEvent`` skips the base arrow pass and does nothing else.

        The style keeps answering real rectangles for ``SC_SpinBoxUp``/``SC_SpinBoxDown`` even with
        ``buttonSymbols`` set to ``NoButtons`` -- measured as ``QRect(14, 1, 15, 11)`` on a 30 px
        field -- so the base class would paint a pair of arrows in the middle of the digits.  The
        fix is one ``super`` call; anything more in here would be a second opinion on how a spin
        box draws itself, and the sheet's frame, selection and caret all have to keep arriving.
        """
        _source, tree = self._tree()
        klass = next(node for node in tree.body
                     if isinstance(node, ast.ClassDef) and node.name == "VectorField")
        paint = next(fn for fn in klass.body
                     if isinstance(fn, ast.FunctionDef) and fn.name == "paintEvent")
        body = [stmt for stmt in paint.body if not isinstance(stmt, ast.Expr)
                or not isinstance(stmt.value, ast.Constant)]
        self.assertEqual(len(body), 1, "the override is %d statements" % len(body))
        call = body[0].value
        self.assertIsInstance(call, ast.Call)
        self.assertEqual(call.func.attr, "paintEvent")
        over = call.func.value
        self.assertIsInstance(over, ast.Call, "the override does not use two-argument super")
        self.assertIsInstance(over.func, ast.Name)
        self.assertEqual(over.func.id, "super")
        self.assertEqual(len(over.args), 2, "super() needs both arguments to skip one level")
        base = over.args[0]
        self.assertIsInstance(base, ast.Attribute,
                              "the override skips the wrong level of the hierarchy")
        self.assertEqual((base.value.id, base.attr), ("icons", "ThemedDoubleSpinBox"),
                         "the override skips to %r" % ast.dump(base))
        self.assertEqual(over.args[1].id, "self")
        self.assertEqual([arg.id for arg in call.args if isinstance(arg, ast.Name)], ["event"])

    def test_the_label_column_stays_the_panels_own_measure(self):
        """150 px, verbatim, and owned by ``material_editor`` rather than by this file.

        The triple reserves no column for a label, so the only label width in the row is the one the
        panel already uses.  Two halves: the constant is checked against the file it came from, and
        the module is walked for an integer literal of 150 -- a copy of the number here would be a
        second label measure that the next ruling forgets to move.
        """
        from atreeviewer.ui import material_editor
        self.assertEqual(material_editor.ROW_LABEL_W, ROW_LABEL_W)
        _source, tree = self._tree()
        literals = [node.lineno for node in ast.walk(tree)
                    if isinstance(node, ast.Constant) and node.value == ROW_LABEL_W]
        self.assertEqual(literals, [],
                         "%s hardcodes a label width at line(s) %r"
                         % (PRODUCT_FILE.replace("\\", "/"), literals))
        triple = _triple(None)
        self.assertEqual(triple.findChildren(QLabel), [])
        _destroy(triple)


# ----------------------------------------------------------- the panel's row
class TestPanelDirectionRow(unittest.TestCase):
    """``light.dir`` in the panel it ships in, rather than the triple on its own.

    The commission was a number about a row: on the shipped panel before this fit the direction
    line demanded 614 px -- the widest line on the panel, ahead of the three colour rows at 606 --
    against a viewport the dock hands it (measured unmapped at DPR 1.0 on this tree: 437 px when the
    panel is stood at 473, and never below 432 because the panel states its own row floor and the
    dock refuses a narrower ask; CONTRACT.md 10.114 voided the old mapped 332/392/445 triple, and
    10.116 is the floor).  So these cases read the row the panel builds, not a widget built here.
    Nothing is shown: a row's ``minimumSizeHint`` is a layout answer and does not need a window, and
    a test that never maps one cannot cover the user's screen (CONTRACT.md 10.114).

    The relative claim is the one that holds on every platform.  The absolute one -- that the row
    lands under 460 px -- is a native-font figure and skips under ``offscreen`` for the reason
    :func:`_require_metrics` gives.
    """

    #: The row's own budget.  Measured natively on this tree at 425 px, which is the 44 px row
    #: indent, the 150 px label column (``advanced_render.ROW_LABEL_W``, the same measure
    #: ``material_editor.ROW_LABEL_W`` ships -- dev2 / arp-ui-labels widened it from 148 to 150, two
    #: pixels, not the "one-pixel" the earlier note claimed), the shared 3 px layout spacing, a
    #: 178 px triple and the 22 px reset mark, with slack for a font change.  It sits above the
    #: row's real demand so a wider range or a bigger face trips the case rather than the panel.
    ROW_BUDGET_W = 460

    def setUp(self):
        self.app = _app()
        from atreeviewer.ui import advanced_render
        self.advanced_render = advanced_render
        self.tab = advanced_render.AdvancedRenderTab(controller=None)
        self.row = self.tab._rows["light.dir"]

    def tearDown(self):
        self.tab.dispose()
        _destroy(self.tab)

    def test_the_panel_builds_its_direction_row_as_one_triple(self):
        """One control, three fields, one stepper -- and the row still holds the fields."""
        triple = self.row.field
        self.assertIsInstance(triple, arp_vector.VectorTriple)
        self.assertEqual(list(self.row.axes), list(triple.fields()))
        self.assertEqual(3, len(self.row.host.findChildren(QDoubleSpinBox)))
        self.assertEqual(1, len(self.row.host.findChildren(arp_vector.StepperStrip)))
        self.assertIs(triple.parentWidget(), self.row.host)

    def test_the_direction_row_is_no_longer_the_panels_widest_line(self):
        """The fit's whole point, stated against the row it used to beat.

        Compared to a colour row rather than only to a number, because the comparison is what
        dev5's dock floor is derived from: the panel is as wide as its widest row, and a
        direction row that stops being that row is the change.

        Guarded on the merged tree, and the guard is the finding rather than a way around it.
        The claim used to be font-free because both rows were made of the same thing: three
        buttoned boxes apiece, each inflating with the face.  It is no longer.  A colour row's
        component box is ``advanced_render.AXIS_FIELD_W`` -- a pinned 56 px that does not move
        with the font -- while a triple's field measures its own digits, so the two rows trade
        places depending on which typeface is loaded.  Measured natively the direction row is
        425 px against the colour row's 432, which is the fit working; under ``offscreen``'s
        empty font database each field inflates to 96 px, the triple to 310 and the row to 557,
        and the same assertion reads backwards about a face the product never ships with.
        """
        _require_metrics(self)
        demand = int(self.row.host.minimumSizeHint().width())
        colour = int(self.tab._rows["light.color"].host.minimumSizeHint().width())
        self.assertLess(demand, colour,
                        "the direction row still decides the panel's width (%s vs %s)"
                        % (demand, colour))
        self.assertLessEqual(demand, self.ROW_BUDGET_W,
                             "the direction row asks %d px, over the %d px it was fitted to"
                             % (demand, self.ROW_BUDGET_W))

    def test_the_widest_line_gap_is_the_composites_own_gap(self):
        """The un-gated half of the ruling above, stated as the decomposition that always holds.

        The case above needs a real typeface because on this tree the triple's ask is its
        fields' own figure -- 52 px a field beside the shipped face, 96 px under the
        ``offscreen`` plugin's empty font database -- so ``demand < colour`` reads backwards
        offscreen about a face the product never ships.  What holds on either platform is the
        decomposition: the direction row pays the colour row's own fixed parts (defect 7 spent
        its spacer on the chip's column for exactly this), so the whole difference between the
        two rows' asks is the difference between the two composites' asks, and the row itself
        adds nothing.  Measured 557 - 432 == 310 - 185 offscreen and 425 - 432 == 178 - 185
        beside a real typeface.  The colour row's 432 is pinned outright because it is the
        panel's own row floor -- the figure 10.116's dock floor was argued from and the one
        number here that cannot move with the font, its cells being pinned to
        :data:`atreeviewer.ui.advanced_render.AXIS_FIELD_W`.
        """
        demand = int(self.row.host.minimumSizeHint().width())
        colour_row = self.tab._rows["light.color"]
        colour = int(colour_row.host.minimumSizeHint().width())
        self.assertEqual(432, colour,
                         "the colour row stopped asking the 432 px the dock floor was argued "
                         "from (%d)" % colour)
        composite = int(colour_row.field.minimumSizeHint().width())
        triple = int(self.row.field.minimumSizeHint().width())
        self.assertEqual(demand - colour, triple - composite,
                         "the direction row's ask over the colour row's (%d) is not what its "
                         "composite asks over theirs (%d): the row grew chrome of its own"
                         % (demand - colour, triple - composite))

    def test_the_shipped_direction_ask_is_the_sum_of_its_declared_parts(self):
        """What makes the comparison above a one-number question: the ask is the fields' own sum.

        On this tree the panel caps nothing, so the ask is not a declared constant -- it is the
        digits' own figure, which is exactly why the case above is gated.  What the ask must
        still be is the sum of the parts the file names: the three fields' own minimums, the two
        seams and the strip, and nothing else, so a fourth spacer, a margin or a hidden
        allowance shows up here as an inequality instead of as a row that quietly stopped
        fitting.  Each field's ask is also its own :meth:`arp_vector.VectorField.floor_width` --
        the ask is the field's own figure and not something the panel handed it -- and the three
        agree, so the pin's widest-floor rule has nothing to reconcile.  The sum reads 310
        offscreen and 178 beside a real typeface; only the digits' width moves, and the
        decomposition is what stays.
        """
        triple = self.row.field
        asks = [f.minimumSizeHint().width() for f in triple.fields()]
        self.assertEqual(asks, [f.floor_width() for f in triple.fields()],
                         "a field's ask is not its own floor: %r" % asks)
        self.assertEqual(1, len(set(asks)),
                         "the three axis fields do not ask the same width: %r" % asks)
        self.assertEqual(
            arp_vector.VectorTriple.FIELDS * asks[0] + arp_vector.FIELD_GAP * 2
            + arp_vector.STRIP_W, triple.minimumSizeHint().width(),
            "the shipped direction row asks %d px, not the sum of its declared parts"
            % triple.minimumSizeHint().width())

    def test_the_direction_row_beats_the_three_prefixed_boxes_it_replaced(self):
        """The relative half of the fit, held where the font cannot be trusted.

        The old shape is rebuilt here rather than read off the panel: three buttoned boxes of
        the committed route, prefixes and all -- the row they made demanded 614 px before the
        fit (the class note above), and the boxes alone answer 444 px beside the shipped face
        and 534 under the ``offscreen`` plugin's empty font database.  The seven-m content
        floor moves with whatever face the process found, so the figures are not the point; the
        inequality is.  The triple answers 178 and 310 under the same two fonts, and the
        composite-level comparison is the one that can run here: the row-level pair is the
        gated case above, because offscreen the triple's own floors inflate past the colour
        row's fixed cells.
        """
        old = QWidget()
        lay = QHBoxLayout(old)
        lay.setContentsMargins(0, 0, 0, 0)
        for axis in ("X", "Y", "Z"):
            spin = QDoubleSpinBox(old)
            spin.setRange(-self.advanced_render.AXIS_LIMIT, self.advanced_render.AXIS_LIMIT)
            spin.setDecimals(3)
            spin.setPrefix(axis + " ")
            lay.addWidget(spin)
        before = int(old.minimumSizeHint().width())
        after = int(self.row.field.minimumSizeHint().width())
        self.assertLess(after, before,
                        "the triple (%d px) does not beat the three boxes it replaced (%d px)"
                        % (after, before))
        _destroy(old)

    def test_the_fit_moved_the_control_and_not_the_row_it_sits_in(self):
        """Same line height, same name column, same way back: only the middle changed."""
        triple = self.row.field
        self.assertEqual(arp_vector.FIELD_H, triple.minimumSizeHint().height())
        self.assertEqual(self.advanced_render.ROW_H, self.row.host.minimumHeight())
        self.assertEqual(self.advanced_render.ROW_LABEL_W, self.row.name_label.minimumWidth())
        self.assertIsNotNone(self.row.reset)
        # The old shape was a plain buttoned box of this file's own class; the merged panel
        # builds its float fields as ``_ARPField`` and its direction cells as the triple's own
        # ``VectorField``, so the marker is that no child of the row still shows buttons.
        for box in self.row.host.findChildren(QDoubleSpinBox):
            self.assertEqual(QAbstractSpinBox.ButtonSymbols.NoButtons,
                             box.buttonSymbols(), box.objectName())

    def test_the_direction_row_says_no_axis_letter_anywhere(self):
        """The prefixes are deleted, and the ruling refuses them back in a tooltip.

        Checked as text rather than as a call list: what a person can read is the widget's
        painted text, its tooltip and its whatsThis, and an identity that survives in any one of
        the three is the identity the ruling removed.  A word boundary is the whole test -- the
        gate sentence a row carries has these letters inside ordinary words.
        """
        for field in self.row.axes:
            self.assertEqual("", field.prefix(), field.accessibleName())
            self.assertEqual("", field.suffix(), field.accessibleName())
            for text in (field.cleanText(), field.toolTip(), field.whatsThis()):
                found = re.search(r"(?<![A-Za-z])[XYZ](?![A-Za-z])", text or "")
                self.assertIsNone(found,
                                  "a direction field still reads %r in %r"
                                  % (found and found.group(0), text))

    def test_the_direction_row_keeps_the_bound_and_the_places_it_shipped_with(self):
        """The fit is geometry: the range, the decimals and the step are the row's own."""
        limit = self.advanced_render.AXIS_LIMIT
        for field in self.row.axes:
            self.assertAlmostEqual(-limit, field.minimum(), places=6, msg=field.objectName())
            self.assertAlmostEqual(limit, field.maximum(), places=6, msg=field.objectName())
            self.assertEqual(3, field.decimals())
            self.assertEqual(1.0, field.singleStep(),
                             "one press of the shared strip means something other than what it "
                             "meant on the row it replaced")

    def test_the_direction_row_still_reads_and_writes_as_a_vector(self):
        """``_Row.axes`` is still the row's value: the panel's own routes were not rewired."""
        self.assertTrue(self.tab._write("light.dir", (1.5, -2.25, 3.0)))
        self.assertEqual((1.5, -2.25, 3.0), tuple(self.row.field.values()))
        self.assertEqual((1.5, -2.25, 3.0), self.tab.raw_value("light.dir"))
        self.assertEqual("1.5, -2.25, 3", self.tab.displayed()["light.dir"])

    def test_an_edit_in_one_field_reaches_the_panels_own_write_route(self):
        """The caret is still how a direction gets to the session, one field at a time.

        With no controller the panel refuses and rolls back, which is the shipped behaviour and
        the proof wanted here: the refusal is only reachable through :meth:`apply`, so hearing it
        means the field's ``valueChanged`` is wired to the row and not to a copy of it.
        """
        heard = []
        self.tab.error.connect(lambda text: heard.append(text))
        self.row.axes[1].setValue(2.5)
        _pump(3)
        self.assertTrue(heard, "the panel never saw the edit")
        default = self.advanced_render.arp_params().default("light.dir")
        self.assertAlmostEqual(default[1], self.row.axes[1].value(), places=4,
                               msg="a refused edit left a number the session never took")

    def test_the_direction_row_hands_a_notch_to_the_list(self):
        """10.53 on the shipped row: a field under the pointer is not a stepper under it."""
        for widget in list(self.row.axes) + [self.row.field.strip()]:
            event = _wheel(widget, _centre(widget), 1)
            self.assertFalse(event.isAccepted(),
                             "%s took the notch" % widget.metaObject().className())


if __name__ == "__main__":
    unittest.main(verbosity=2)
