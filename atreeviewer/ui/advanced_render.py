"""Advanced Render (ARP) parameter panel (owner dev7).

SPEC.md section 8 asks this file for one thing above all others: the panel is a *view of
the parameter table*, never a second copy of it.  Every row, every label, every range,
every default and every tooltip comes out of ``render/advrender/params.py``, so the panel
cannot ship a control whose default disagrees with the CLI verb that writes the same key,
and a parameter added there appears here without an edit to this file.

Layering, which is what the shape of this module is
    * Contract section 7 keeps ``render`` Qt free and ``params.py`` import-free, so the
      table is reached by :func:`arp_params` at call time rather than at module scope --
      the same route :mod:`.facade` uses for ``render.channels``.
    * ``ui`` may talk to the session, the session may not talk to ``ui``: every value
      leaves this widget through the facade doors SPEC 7.4 names, and nothing here reaches
      for a renderer, a camera or a ``mark_dirty`` of its own.  The panel asks for a frame
      by emitting :attr:`AdvancedRenderTab.frames_requested`; the window decides which
      viewport owes one.
    * **No parameter value is ever written to** :class:`QSettings`.  This repository
      persists exactly one thing about a window -- the dock arrangement -- and a stored
      ARP state would be a second authority that outlives the session it described.  The
      panel keeps its values in Python, on the widget, for the life of the tab.

What the controls own, and what they only display
    A control displays a value and hands back what it was given; it decides nothing.
    Reading is :func:`params.coerce` (the same validator the CLI runs, so a widget cannot
    express a value the verb would refuse), and the textual form of a value is
    :func:`params.format_value`, which is what the reset mark's tooltip, the choice rows
    and :meth:`AdvancedRenderTab.displayed` print.  A change goes to the session and the
    session's answer is what stays on screen:

    * taken (``applied`` or ``pending``) -> the value the session stored is written back
      into the row, and :attr:`frames_requested` asks the window for the next frame;
    * refused (the door raised, or answered that nothing took it) -> the row is put back
      to the last value the session confirmed, and the one line reason is emitted on
      :attr:`error` for the status bar.

    That rollback is the reason the panel keeps :attr:`_confirmed` at all: a slider dragged
    to an illegal value must not stay where the mouse left it, because the picture on
    screen is the session's and the control has to describe that picture.

Sections come from the table, not from a list here
    ``params.ARP_GROUPS`` is walked in declaration order and folded into the four headings
    the product asks for: the master switch, the ground plane, the lighting, and one
    "Render Settings" heading under which every remaining group is one sub-section with
    its own ``Enable`` row and its parameters.  ``params.GROUP_TITLES`` supplies each
    heading verbatim.  A section with a single group is not given a second heading of the
    same words.

Why the tab is lazily created instead of created and hidden
    SPEC 8 and the measured behaviour of :meth:`.dock_manager.DockManager.restore`: the
    manager writes ``dock/visible`` and ``dock/order`` for every panel it knows about, and
    a panel that exists but is hidden is put back on screen by the ``uncovered`` branch of
    ``restore``.  So "created then hidden" does not survive a restart -- it becomes
    "shown".  The only arrangement that cannot be revived is one that was never built, so
    the shell creates this panel on the first Tabs menu click and never at startup.  The
    title bar's button is the other half of the same ruling (10.42): it hides a panel that
    exists, which keeps these rows and their values; the only unmount is
    :meth:`MainWindow.close_tab`, which calls :meth:`AdvancedRenderTab.dispose`.

What is inert under ARP, and said out loud
    Contract 10.3 forbids a switch that does nothing quietly, so the two shipped-viewport
    routes ARP cannot honour are printed on the panel rather than left for the user to
    discover: the visualization channel selection and the debug layers.  The renderer
    reports the same two facts as ``arp`` notes in ``fidelity_notes()`` (SPEC 7.1, owner
    dev8); the text below is the panel side of that sentence.

Material for README.md (owned by dev8, listed here so the integration pass has it)
    * Tabs menu: a fourth item, "New Advanced Render", which opens the panel; the panel is
      not open at startup and its parameters are never saved between runs.
    * Closing the panel's title bar button hides it and keeps its values; closing the tab
      (Ctrl+W, or the CLI's ``tab close``) releases the panel.
    * Channel selection and debug layers do not apply while Advanced Render is on.
    * The analytic ground plane exists only inside Advanced Render.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QComboBox, QDoubleSpinBox, QFrame, QHBoxLayout, QLabel,
    QScrollArea, QSlider, QToolButton, QVBoxLayout, QWidget,
)

from . import icons, theme
from .dock_manager import ascii_slug

#: The tab kind registered by :data:`atreeviewer.ui.main_window.TAB_KINDS`.
TAB_KIND = "advanced_render"

#: The doors SPEC 7.4 gives the panel, and the only session names this file may call.
#: They are probed with ``getattr`` because the bridge grows them in dev8's merge; before
#: that, the panel reports that the session has no such door instead of inventing one.
DOOR_SET = "set_arp_param"
DOOR_STATE = "arp_state"
DOOR_RESET = "reset_arp"

#: Heading for the folded algorithm sections.  The per group headings come from
#: ``params.GROUP_TITLES``; this one is the panel's own, because it names a section of the
#: panel and not a group of the table.
RENDER_SETTINGS_TITLE = "Render Settings"

#: Geometry, in the same units the material editor's rows use: a name column, the shared
#: row pitch and the mark edge.  ``theme.SPACING`` is the only gap written here.
ROW_LABEL_W = 148
ROW_H = theme.CONTROL_H + 2 * theme.SPACING + 2
MARK_PX = 14
#: A colour picker's chip is a value readout, so it takes the mark's box and no more.
SWATCH_PX = 16
#: Direction components are edited as plain numbers.  ``params`` refuses a zero vector and
#: ``abi`` normalises, so the widget needs no bound tighter than "finite and typeable".
AXIS_LIMIT = 16.0
#: The int resolution of a float slider.  A row with a coarse ``step`` gets fewer stops;
#: the ceiling keeps 49 rows' worth of sliders cheap to lay out and cheap to pump.
SLIDER_STOPS = 1000

#: The two shipped-viewport routes that do not survive an ARP frame, in the panel's own
#: words.  Kept here rather than in the table: these are statements about the pipeline, and
#: ``params.py`` is not allowed to know the viewport has a channel menu.
INERT_NOTES = (
    "Channel selection does not apply here: the ARP shading pass resolves the material"
    " table itself, so there is no single channel to display.",
    "Debug layers do not apply here: they are drawn from the shipped pipeline's own"
    " buffers, which an ARP frame never writes.",
)

#: What a reset mark says when the session has no reset door and the table default is sent
#: as a value instead.  One line, because it lands in the status bar.
NO_DOOR_NOTE = "the session has no arp door yet ({0})"

_params: Optional[Any] = None


def arp_params() -> Any:
    """``atreeviewer.render.advrender.params``, imported at call time.

    Contract section 7: no module under ``ui`` may import ``render`` at module scope, and
    ``tests/test_ui_docks.py`` pins that for the package with a source scan.  A call time
    import is the shape :mod:`.facade` already uses for the channel table, and it keeps
    this file importable on a tree whose render layer is mid build.
    """
    global _params
    if _params is None:
        from atreeviewer.render.advrender import params as module
        _params = module
    return _params


def sections() -> List[Tuple[str, Tuple[str, ...]]]:
    """``[(heading, (group, ...))]`` in table order, algorithms folded into one section.

    The first three groups of ``params.ARP_GROUPS`` are the master switch, the ground
    plane and the lighting, and each of them is a section of the panel on its own.  Every
    group after those is an algorithm, and the panel presents the algorithms as the body of
    one "Render Settings" heading.  Group names come from the owner's constants, so a
    renamed group moves the section instead of orphaning it.
    """
    module = arp_params()
    head = tuple(module.ARP_GROUPS[:3])
    tail = tuple(module.ARP_GROUPS[3:])
    out: List[Tuple[str, Tuple[str, ...]]] = []
    for group in head:
        out.append((str(module.GROUP_TITLES.get(group, group)), (group,)))
    if tail:
        out.append((RENDER_SETTINGS_TITLE, tail))
    return out


def row_object_name(name: str) -> str:
    """The object name one parameter's row carries, so a test can find it by key."""
    return "arpRow_" + ascii_slug(name)


def _single_line(value: Any, limit: int = 200) -> str:
    """Fold anything into one ASCII line fit for a status bar.

    A refusal arrives from ``params`` (already a sentence), from the session (a
    ``CommandError`` that may carry a path and newlines) or from Qt.  The window's own
    :func:`atreeviewer.ui.main_window._one_line` is not importable here without a cycle, so
    the panel washes its own lines: whitespace folded, non-ASCII escaped, tail cut.
    """
    text = " ".join(str(value or "").split())
    if not text:
        return ""
    if not text.isascii():
        text = text.encode("ascii", "backslashreplace").decode("ascii")
    if len(text) > limit:
        text = text[:limit].rstrip() + "..."
    return text


def _decimals(step: float, fallback: int = 3) -> int:
    """Decimal places a spin box needs to show ``step`` without rounding it away."""
    if step <= 0.0:
        return fallback
    for places in range(0, 6):
        if abs(step * (10 ** places) - round(step * (10 ** places))) < 1e-9:
            return max(places, 0)
    return 6


def _steps_for(low: float, high: float, step: float) -> int:
    """Slider stops for a float range, clamped so a fine ``step`` cannot cost a window."""
    if high <= low:
        return 1
    if step <= 0.0:
        return SLIDER_STOPS
    return max(1, min(SLIDER_STOPS, int(round((high - low) / step))))


class _Row(object):
    """One parameter's row: the name, the controls that edit it, and the way back.

    The row keeps no value of its own -- :meth:`AdvancedRenderTab.values` reads it from the
    live widgets every time -- so a control cannot be out of date with itself.  ``guard`` is
    the recursion brake: writing a value into a spin box emits ``valueChanged`` on the way,
    and that route must not be read back as a user edit.
    """

    __slots__ = ("name", "spec", "host", "check", "spin", "slider", "combo", "axes",
                 "swatch", "reset", "guard")

    def __init__(self, name: str, spec: Any) -> None:
        self.name = name
        self.spec = spec
        self.host: Optional[QWidget] = None
        self.check: Optional[QCheckBox] = None
        self.spin: Optional[Any] = None
        self.slider: Optional[QSlider] = None
        self.combo: Optional[QComboBox] = None
        self.axes: List[QDoubleSpinBox] = []
        self.swatch: Optional[QToolButton] = None
        self.reset: Optional[QToolButton] = None
        self.guard = False

    def editors(self) -> List[QWidget]:
        """Every widget whose edit counts as a change to this parameter."""
        out: List[QWidget] = []
        for widget in (self.check, self.spin, self.combo, self.slider):
            if widget is not None:
                out.append(widget)
        out.extend(self.axes)
        return out

    def widgets(self) -> List[QWidget]:
        out = [self.host] if self.host is not None else []
        out.extend(self.editors())
        for widget in (self.swatch, self.reset):
            if widget is not None:
                out.append(widget)
        return [w for w in out if w is not None]


class AdvancedRenderTab(QWidget):
    """The Advanced Render parameter panel, driven entirely by ``params.ARP_PARAMS``."""

    #: One refused change, washed to a single ASCII line.  The window shows it in the
    #: status bar, exactly as it does for the material editor's :attr:`error`.
    error = Signal(str)
    #: A change the session took.  The window forwards it to its viewport tab; this panel
    #: never touches a renderer or a canvas (SPEC 8: "the panel itself must not go near the
    #: renderer").
    frames_requested = Signal()

    def __init__(self, controller: Any = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("advancedRenderTab")
        #: The bridge, kept as a plain Python reference.  :meth:`dispose` drops it, which is
        #: the only reference cycle this widget could take part in.
        self._facade: Any = controller
        self._rows: Dict[str, _Row] = {}
        self._order: List[str] = []
        #: name -> the last value the session confirmed, which is what a refusal rolls back
        #: to.  A refused edit is not remembered as a request; it never happened.
        self._confirmed: Dict[str, Any] = {}
        self._frames = 0
        self._sends = 0
        self._refusals = 0
        self._last_refusal = ""
        self._missing_door = ""
        self._disposed = False
        self._syncing = False
        self._note_labels: List[QLabel] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(theme.SPACING * 2, theme.SPACING * 2,
                                theme.SPACING * 2, theme.SPACING * 2)
        root.setSpacing(theme.SPACING)

        self.host = QWidget(self)
        self.host.setObjectName("advancedRenderBody")
        body = QVBoxLayout(self.host)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(theme.SPACING)

        self.scroll = QScrollArea(self)
        self.scroll.setObjectName("advancedRenderScroll")
        self.scroll.setStyleSheet(
            "QScrollArea#advancedRenderScroll { border: none; border-radius: 0; }")
        self.scroll.setWidget(self.host)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setMinimumHeight(theme.SPACING * 6)

        self._build_rows()
        root.addWidget(self.scroll, 1)

        # The table's defaults are the starting display; a session that answers for its own
        # state is followed on the next sync (and on the next show).
        self._write_all(arp_params().defaults())
        self._syncing = False

    # ------------------------------------------------------------------ build
    def _build_rows(self) -> None:
        """Create one heading per section and one row per parameter, in table order.

        Every section of SPEC.md 8's four block headings is printed, including the three that hold
        one group each: the section heading is what tells a person where the ground plane stops and
        the lighting starts.  The algorithms folded under "Render Settings" additionally get one
        sub-heading per group, so each algorithm reads as a block with its ``Enable`` row at the
        top.  A section whose heading already *is* the group's title prints no sub-heading, which is
        why no two rows of this panel ever say the same words.
        """
        module = arp_params()
        for heading, groups in sections():
            self._add_heading(heading, role="section")
            for group in groups:
                title = str(module.GROUP_TITLES.get(group, group))
                if title != heading:
                    self._add_heading(title, role="subsection")
                for name in module.names_in_group(group):
                    self._add_row(module.spec(name), heading=heading, title=title)
        self._add_inert_notes()

    def _add_row(self, spec: Any, heading: str = "", title: str = "") -> _Row:
        """Build one row out of one ``ArpParam``: name, control set, way back.

        Nothing in here is chosen by hand except the control *shape* for a kind.  The
        label, the tooltip, the range, the step, the choices and the default are read from
        the spec, which is what keeps a new parameter from shipping with no sentence next to
        it and no reset to fall back on.
        """
        module = arp_params()
        row = _Row(spec.name, spec)
        host = QWidget(self.host)
        host.setObjectName(row_object_name(spec.name))
        host.setProperty("arpGroup", spec.group)
        host.setProperty("arpSection", heading or title)
        host.setFixedHeight(ROW_H)
        layout = QHBoxLayout(host)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme.SPACING // 2)
        row.host = host

        tip = _single_line(spec.description)
        name_label = QLabel(spec.label, host)
        name_label.setFixedWidth(ROW_LABEL_W)
        name_label.setToolTip(tip or spec.name)
        layout.addWidget(name_label)

        if spec.kind == module.BOOL:
            # The words live in the name column, so the box carries none of its own: a
            # check box that repeats its row's label is the shape the hygiene sweep in
            # ``tests/test_ui_docks.py`` exists to refuse.
            check = QCheckBox(host)
            check.setAccessibleName(spec.label)
            check.setToolTip(tip or spec.label)
            check.toggled.connect(lambda _on=False, n=spec.name: self._on_changed(n))
            row.check = check
            layout.addWidget(check, 0, Qt.AlignVCenter)
        elif spec.kind == module.FLOAT:
            spin = self._make_double_spin(spec.minimum, spec.maximum,
                                          _decimals(spec.step), host)
            slider = QSlider(Qt.Horizontal, host)
            slider.setRange(0, _steps_for(spec.minimum, spec.maximum, spec.step))
            slider.setAccessibleName(spec.label)
            slider.setToolTip(tip or "{0} in {1}..{2}".format(
                spec.label, spec.minimum, spec.maximum))
            row.spin = spin
            row.slider = slider
            layout.addWidget(slider, 1)
            layout.addWidget(spin, 0)
            slider.valueChanged.connect(
                lambda _pos=0, n=spec.name: self._on_slider(n))
            spin.valueChanged.connect(
                lambda _value=0.0, n=spec.name: self._on_changed(n))
        elif spec.kind == module.COUNT:
            combo = icons.make_combo(host)
            combo.setObjectName("arpCount_" + ascii_slug(spec.name))
            for choice in spec.choices:
                combo.addItem(module.format_value(spec.name, choice), int(choice))
            combo.setToolTip(tip or spec.label)
            combo.setAccessibleName(spec.label)
            combo.currentIndexChanged.connect(
                lambda _index=0, n=spec.name: self._on_changed(n))
            row.combo = combo
            layout.addWidget(combo, 1)
        elif spec.kind == module.MODE:
            combo = icons.make_combo(host)
            combo.setObjectName("arpMode_" + ascii_slug(spec.name))
            for choice in spec.choices:
                combo.addItem(str(choice), str(choice))
            combo.setToolTip(tip or spec.label)
            combo.setAccessibleName(spec.label)
            combo.currentIndexChanged.connect(
                lambda _index=0, n=spec.name: self._on_changed(n))
            row.combo = combo
            layout.addWidget(combo, 1)
        else:
            # color / direction: three numeric fields, and for a colour a chip that opens
            # the picker.  A direction is edited as numbers because a picker cannot say
            # "point up and slightly back"; ``params`` refuses a zero vector and ``abi``
            # normalises whatever is left.
            low, high, places = 0.0, 1.0, 3
            if spec.kind == module.DIRECTION:
                low, high, places = -AXIS_LIMIT, AXIS_LIMIT, 3
            axes: List[QDoubleSpinBox] = []
            for axis in ("X", "Y", "Z"):
                spin = self._make_double_spin(low, high, places, host)
                spin.setPrefix(axis + " ")
                spin.setToolTip("{0} of {1}{2}".format(
                    axis, spec.label.lower(), ", " + tip if tip else ""))
                spin.valueChanged.connect(
                    lambda _value=0.0, n=spec.name: self._on_changed(n))
                axes.append(spin)
                layout.addWidget(spin, 1)
            row.axes = axes
            if spec.kind == module.COLOR:
                swatch = QToolButton(host)
                swatch.setObjectName("arpSwatch_" + ascii_slug(spec.name))
                swatch.setAutoRaise(True)
                swatch.setFocusPolicy(Qt.NoFocus)
                swatch.setFixedSize(SWATCH_PX + 6, theme.CONTROL_H)
                swatch.setAccessibleName("Pick {0}".format(spec.label))
                swatch.clicked.connect(
                    lambda _checked=False, n=spec.name: self._on_pick_color(n))
                row.swatch = swatch
                layout.insertWidget(1, swatch)
        row.reset = self._make_reset(spec, host)
        layout.addWidget(row.reset, 0)
        self.host.layout().addWidget(host)
        self._rows[spec.name] = row
        if spec.name not in self._order:
            self._order.append(spec.name)
        return row

    def _make_double_spin(self, low: float, high: float, places: int,
                          parent: QWidget) -> QDoubleSpinBox:
        """A number field the wheel cannot turn (the material editor's ``_SpinBox`` rule).

        The rows live in a scroll area, so a notch meant for the list lands on whatever is
        under the pointer; a plain spin box answers that with a step and writes the result
        to the session.  Ignoring the event instead of swallowing it hands the notch back to
        the scroll area, which is what it was meant for (CONTRACT.md 10.53).
        """
        spin = _ARPSpinBox(parent)
        spin.setRange(float(low), float(high))
        spin.setDecimals(int(places))
        return spin

    def _make_reset(self, spec: Any, parent: QWidget) -> QToolButton:
        """The row's way back, named to a screen reader and showing its target in words.

        The tooltip carries ``params.format_value`` of the table default rather than a
        hand-written number, so the promise the mark makes is the promise the table keeps.
        """
        module = arp_params()
        button = QToolButton(parent)
        button.setObjectName("arpReset_" + ascii_slug(spec.name))
        button.setIcon(icons.reset_icon(icons.BLACK, (MARK_PX,)))
        # An icon size that equals the drawn edge, so nothing is resampled on the way in.
        button.setIconSize(QSize(MARK_PX, MARK_PX))
        button.setAutoRaise(True)
        button.setFocusPolicy(Qt.NoFocus)
        button.setFixedSize(MARK_PX + 8, theme.CONTROL_H)
        button.setAccessibleName("Reset {0}".format(spec.label))
        button.setToolTip("{0} back to {1}, the value the parameter table declares".format(
            spec.label, module.format_value(spec.name, spec.default)))
        button.clicked.connect(lambda _checked=False, n=spec.name: self._on_reset(n))
        return button

    def _add_heading(self, text: str, role: str = "section") -> None:
        """One section or sub-section title, styled from the palette rather than a role box.

        ``QLabel[role="stat"]`` in :mod:`.theme` draws a boxed readout, which is what a status
        line needs and what a heading must not be: a boxed line inside a list of rows reads as
        another value.  So the heading states its own colours from the palette, bold for a
        section and dimmed for the algorithm inside it.
        """
        label = QLabel(text, self.host)
        label.setObjectName("arpHeading_" + ascii_slug(text))
        colour = theme.PALETTE["fg"] if role == "section" else theme.PALETTE["fg_dim"]
        weight = "bold" if role == "section" else "normal"
        label.setStyleSheet(
            "QLabel {{ color: {0}; font-weight: {1}; background: transparent;"
            " border: none; padding: {2}px 0 0 0; }}".format(
                colour, weight, theme.SPACING))
        self.host.layout().addWidget(label)
        if role == "section":
            rule = QFrame(self.host)
            rule.setObjectName("arpRule_" + ascii_slug(text))
            rule.setFixedHeight(1)
            rule.setStyleSheet("QFrame {{ background: {0}; border: none; }}".format(
                theme.PALETTE["border_soft"]))
            self.host.layout().addWidget(rule)

    def _add_inert_notes(self) -> None:
        """Print why two shipped-viewport switches have no effect here (contract 10.3)."""
        for text in INERT_NOTES:
            label = QLabel(text, self.host)
            label.setProperty("role", "dim")
            label.setWordWrap(True)
            label.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self.host.layout().addWidget(label)
            self._note_labels.append(label)

    # ---------------------------------------------------------------- readout
    def parameter_names(self) -> List[str]:
        """Every key this panel shows, in table order."""
        return list(self._order)

    def row_widget(self, name: str) -> Optional[QWidget]:
        row = self._rows.get(str(name))
        return row.host if row is not None else None

    def raw_value(self, name: str) -> Any:
        """What the controls say for ``name``, in the shape the widget holds.

        A count reads back as the ``int`` the combo carried as item data, a mode as its
        token, a vector as a three tuple, a bool as a real ``bool``.  Nothing here is
        clamped or guessed: :meth:`values` is where ``params.coerce`` decides whether the
        widgets are expressing a legal value at all.
        """
        module = arp_params()
        row = self._rows.get(str(name))
        if row is None:
            raise ValueError("no arp row for " + str(name))
        spec = row.spec
        if spec.kind == module.BOOL and row.check is not None:
            return bool(row.check.isChecked())
        if spec.kind == module.FLOAT:
            if row.spin is not None:
                return float(row.spin.value())
            return float(spec.default)
        if spec.kind in (module.COUNT, module.MODE) and row.combo is not None:
            data = row.combo.currentData()
            if data is None:
                index = max(0, min(row.combo.currentIndex(), len(spec.choices) - 1))
                return spec.choices[index] if spec.choices else spec.default
            return data
        if spec.is_vector():
            out: List[float] = []
            for spin in row.axes:
                out.append(float(spin.value()))
            return tuple(out)
        return spec.default

    def values(self) -> Dict[str, Any]:
        """Every row's value, coerced through the table's own validator."""
        module = arp_params()
        out: Dict[str, Any] = {}
        for name in self._order:
            out[name] = module.coerce(name, self.raw_value(name))
        return out

    def value_of(self, name: str) -> Any:
        """One coerced row value, or the table default when the row cannot say a legal one."""
        module = arp_params()
        try:
            return module.coerce(name, self.raw_value(name))
        except (ValueError, KeyError):
            return module.default(name)

    def displayed(self) -> Dict[str, str]:
        """``{key: params.format_value(key, value)}`` -- the panel as one ASCII line per row."""
        module = arp_params()
        out: Dict[str, str] = {}
        for name in self._order:
            out[name] = module.format_value(name, self.value_of(name))
        return out

    # ----------------------------------------------------------------- writer
    def _write(self, name: str, value: Any) -> bool:
        """Put ``value`` on the row for ``name``, through the table's coercion.

        Signals are braked while writing: ``setSliderPosition`` and ``setValue`` both emit,
        and an echo of the panel's own write must not read back as an edit.  A value the
        table refuses is not displayed -- the row keeps what it held and the caller hears
        the reason.
        """
        module = arp_params()
        row = self._rows.get(str(name))
        if row is None:
            return False
        try:
            value = module.coerce(name, value)
        except (ValueError, KeyError) as exc:
            self._report("{0}: {1}".format("arp " + str(name), _single_line(exc)))
            return False
        spec = row.spec
        row.guard = True
        try:
            if spec.kind == module.BOOL and row.check is not None:
                row.check.setChecked(bool(value))
            elif spec.kind == module.FLOAT:
                if row.spin is not None:
                    row.spin.setValue(float(value))
                if row.slider is not None:
                    low, high = spec.minimum, spec.maximum
                    span = (high - low) or 1.0
                    row.slider.setValue(int(round(
                        (float(value) - low) / span * row.slider.maximum())))
            elif spec.kind in (module.COUNT, module.MODE) and row.combo is not None:
                index = self._choice_index(spec, value)
                if index >= 0:
                    row.combo.setCurrentIndex(index)
            elif spec.is_vector():
                for spin, component in zip(row.axes, value):
                    spin.setValue(float(component))
        finally:
            row.guard = False
        self._paint_swatch(name, row)
        return True

    @staticmethod
    def _choice_index(spec: Any, value: Any) -> int:
        for index, choice in enumerate(spec.choices):
            if str(choice) == str(value):
                return index
        return -1

    def _write_all(self, state: Dict[str, Any]) -> None:
        """Write every key ``state`` names; keys the panel does not show are ignored."""
        self._syncing = True
        try:
            for name in self._order:
                if name in state:
                    self._write(name, state[name])
        finally:
            self._syncing = False

    def _paint_swatch(self, name: str, row: Optional[_Row] = None) -> None:
        """Repaint a colour row's chip from the values its fields hold."""
        row = row if row is not None else self._rows.get(name)
        if row is None or row.swatch is None:
            return
        values = [max(0.0, min(1.0, float(spin.value()))) for spin in row.axes[:3]]
        while len(values) < 3:
            values.append(1.0)
        pixmap = QPixmap(SWATCH_PX, SWATCH_PX)
        color = QColor()
        color.setRgbF(*values)
        pixmap.fill(color)
        row.swatch.setIcon(QIcon(pixmap))

    # ------------------------------------------------------------- session io
    def set_controller(self, controller: Any) -> Any:
        """Re-point the panel at a new session, under the name the window's swap loop calls.

        ``HierarchyOutlineTab``, ``ViewportTab`` and ``MaterialEditorTab`` all expose this door
        and :meth:`MainWindow.set_controller` walks it, so the panel answers to the same verb
        rather than making the window know a fourth spelling.  The reference is plain Python:
        nothing here is parented to, or deleted with, the session.
        """
        self._facade = controller
        if controller is not None:
            self.sync_from_session()
        return controller

    def has_door(self, name: str) -> bool:
        """Whether the session answers the named SPEC 7.4 door at all."""
        member = getattr(self._facade, name, None)
        return callable(member)

    def sync_from_session(self) -> bool:
        """Read the session's ARP state onto the rows, and remember it as confirmed.

        ``False`` means the session had nothing to say -- no door, a refusal, or an empty
        answer -- and the rows keep what they hold.  That is deliberate: an unreadable
        session must not be displayed as "every parameter at its default", which is a
        different claim (contract 10.71).
        """
        if self._disposed:
            return False
        state, note = self._read_state()
        self._missing_door = note
        if not isinstance(state, dict) or not state:
            return False
        module = arp_params()
        known = {name: value for name, value in state.items() if module.is_known(str(name))}
        if not known:
            return False
        self._confirmed.update(known)
        self._write_all(known)
        return True

    def _read_state(self) -> Tuple[Optional[Dict[str, Any]], str]:
        """The session's whole ARP state, with the reason it could not be read.

        A missing door is recorded rather than raised: an empty session, a stub controller
        and dev8's merge that has not landed all look the same from here, and the panel's job
        is to say which of the three it is showing.
        """
        member = getattr(self._facade, DOOR_STATE, None)
        if not callable(member):
            note = NO_DOOR_NOTE.format(DOOR_STATE)
            self._missing_door = note
            return None, note
        try:
            value = member()
        except Exception as exc:  # a session that cannot answer is not a refusal to fix
            return None, _single_line("{0}: {1}: {2}".format(
                DOOR_STATE, type(exc).__name__, exc))
        self._missing_door = ""
        if isinstance(value, dict):
            return value, ""
        return None, "arp_state answered " + type(value).__name__

    def _send(self, name: str, value: Any) -> Tuple[Optional[Dict[str, Any]], str]:
        """Hand one change to the session, and report the reason it was not taken.

        Success is the triple SPEC 7.3 defines for a render option: ``applied`` means a
        live renderer took it, ``pending`` means the session stored it for the next hand
        off.  Anything else -- no door, a raise, an answer that names no value -- is a
        refusal and rolls the row back.
        """
        if not self.has_door(DOOR_SET):
            note = NO_DOOR_NOTE.format(DOOR_SET)
            self._missing_door = note
            return None, note
        member = getattr(self._facade, DOOR_SET)
        try:
            reply = member(name, value)
        except Exception as exc:
            return None, _single_line("{0}: {1}: {2}".format(
                "arp " + str(name), type(exc).__name__, exc))
        self._missing_door = ""
        if not isinstance(reply, dict):
            return None, "arp {0}: the session answered {1}".format(
                name, type(reply).__name__)
        if reply.get("error"):
            return None, _single_line("arp {0}: {1}".format(name, reply.get("error")))
        if reply.get("applied") or reply.get("pending"):
            return reply, ""
        return None, "arp {0}: nothing took the value".format(name)

    def _send_reset(self, name: str) -> Tuple[Optional[Dict[str, Any]], str]:
        """Reset through the session's own door when it has one, else send the default."""
        if self.has_door(DOOR_RESET):
            member = getattr(self._facade, DOOR_RESET)
            try:
                reply = member(name)
            except Exception as exc:
                return None, _single_line("arp reset {0}: {1}: {2}".format(
                    name, type(exc).__name__, exc))
            if isinstance(reply, dict) and (reply.get("applied")
                                            or reply.get("pending")):
                return reply, ""
            if isinstance(reply, dict) and reply.get("error"):
                return None, _single_line("arp reset {0}: {1}".format(
                    name, reply.get("error")))
            if isinstance(reply, dict):
                return None, "arp reset {0}: nothing took the value".format(name)
            return None, "arp reset {0}: answered {1}".format(
                name, type(reply).__name__)
        return self._send(name, arp_params().default(name))

    @staticmethod
    def _reply_value(reply: Optional[Dict[str, Any]], name: str, fallback: Any) -> Any:
        """The value the session says the row holds now, or the one it was given.

        ``state`` is the whole table and ``value`` the single key (SPEC 7.3); either is
        followed before the caller's guess, because the answer *is* the authority.
        """
        if isinstance(reply, dict):
            state = reply.get("state")
            if isinstance(state, dict) and name in state:
                return state[name]
            if "value" in reply and reply["value"] is not None:
                return reply["value"]
        return fallback

    # ------------------------------------------------------------------ edits
    def _on_changed(self, name: str) -> None:
        row = self._rows.get(str(name))
        if row is None or row.guard or self._syncing or self._disposed:
            return
        self.apply(name, self.raw_value(name))

    def _on_slider(self, name: str) -> None:
        """Mirror a slider into its spin box; the spin box is what submits the change.

        Writing one value through two widgets means one route that sends and one that
        displays.  A drag therefore costs one command per settled value, not one per pixel.
        """
        row = self._rows.get(str(name))
        if row is None or row.guard or self._syncing or self._disposed:
            return
        spec = row.spec
        low, high = spec.minimum, spec.maximum
        span = (high - low) or 1.0
        maximum = float(row.slider.maximum()) or 1.0
        value = low + (float(row.slider.value()) / maximum) * span
        row.guard = True
        try:
            if row.spin is not None:
                row.spin.setValue(value)
        finally:
            row.guard = False
        self.apply(name, value)

    def _on_pick_color(self, name: str) -> None:
        """Let the picker own the three fields, then treat it as one edit of one value."""
        row = self._rows.get(str(name))
        if row is None or self._disposed:
            return
        current = QColor()
        values = [max(0.0, min(1.0, float(spin.value()))) for spin in row.axes[:3]]
        while len(values) < 3:
            values.append(1.0)
        current.setRgbF(*values)
        picked = QColorDialog.getColor(current, self, str(row.spec.label))
        if not picked.isValid():
            return
        self.apply(name, (picked.redF(), picked.greenF(), picked.blueF()))

    def _on_reset(self, name: str) -> None:
        """Ask the session for the table's default, through the reset door when it exists."""
        row = self._rows.get(str(name))
        if row is None or self._disposed:
            return
        self._sends += 1
        reply, note = self._send_reset(name)
        if reply is not None:
            value = self._reply_value(reply, name, arp_params().default(name))
            self._confirm(name, value, reply)
            self._frames += 1
            self.frames_requested.emit()
            return
        self._refusals += 1
        self._last_refusal = note
        self.rollback(name)
        self._report(note)

    def apply(self, name: str, value: Any) -> bool:
        """Coerce, send, then adopt the session's answer or roll the row back.

        Returns whether the change reached the session.  This is the method the tests, the
        CLI bridge and any future automation call: a change that never went through it is a
        change the picture does not know about.
        """
        module = arp_params()
        row = self._rows.get(str(name))
        if row is None or self._disposed:
            return False
        key = str(name)
        try:
            wanted = module.coerce(key, value)
        except ValueError as exc:
            self._refusals += 1
            self._last_refusal = _single_line(exc)
            self.rollback(key)
            self._report(self._last_refusal)
            return False
        if key in self._confirmed and self._same(key, self._confirmed[key], wanted):
            # The row was written back by a sync, or dragged to where it already was.  A
            # second identical command would ask the viewport for a frame that cannot differ.
            self._write(key, self._confirmed[key])
            return False
        self._sends += 1
        reply, note = self._send(key, wanted)
        if reply is None:
            self._refusals += 1
            self._last_refusal = note
            self.rollback(key)
            self._report(note)
            return False
        self._confirm(key, self._reply_value(reply, key, wanted), reply)
        self._frames += 1
        self.frames_requested.emit()
        return True

    def _confirm(self, key: str, value: Any, reply: Optional[Dict[str, Any]] = None) -> None:
        """Remember what the session took, and put exactly that on the row."""
        module = arp_params()
        try:
            stored = module.coerce(key, value)
        except (ValueError, KeyError):
            stored = self.raw_value(key)
        self._confirmed[key] = stored
        self._write(key, stored)
        state = reply.get("state") if isinstance(reply, dict) else None
        if isinstance(state, dict):
            self._confirmed.update(
                {str(k): v for k, v in state.items() if module.is_known(str(k))})
            self._write_all(state)

    def _same(self, key: str, left: Any, right: Any) -> bool:
        module = arp_params()
        if module.spec(key).is_vector():
            try:
                return all(abs(float(a) - float(b)) <= module.VECTOR_EPSILON
                           for a, b in zip(module.coerce(key, left),
                                           module.coerce(key, right)))
            except (TypeError, ValueError):
                return False
        return left == right

    def rollback(self, name: str) -> None:
        """Put one row back to the value the session last confirmed."""
        key = str(name)
        fallback = arp_params().default(key) if arp_params().is_known(key) else None
        self._write(key, self._confirmed.get(key, fallback))

    def _report(self, message: str) -> None:
        text = _single_line(message)
        if text:
            self.error.emit(text)

    # ---------------------------------------------------------------- lifecycle
    def showEvent(self, event) -> None:  # noqa: N802 - Qt naming
        """Re-read the session whenever the panel comes back on screen.

        A hidden panel emits nothing, so an edit made from the CLI or from another route
        while it was away has to be picked up on the way back in.  The read is one door
        call per show, not a poll, and a session with nothing to say leaves the rows alone.
        """
        super().showEvent(event)
        if self._disposed:
            return
        self.sync_from_session()
        if self._frames:
            self.frames_requested.emit()

    def panel_state(self) -> Dict[str, Any]:
        """What the window's ``snapshot()`` carries for this panel, with no Qt reads.

        Safe to call after :meth:`dispose` and after the C++ side is gone: it reports the
        shell's Python state, which is the only state a released panel still has.
        """
        return {
            "created": True,
            "disposed": bool(self._disposed),
            "dirty": int(self._frames),
            "sends": int(self._sends),
            "refusals": int(self._refusals),
            "session": "" if not self._missing_door else _single_line(self._missing_door),
            "error": _single_line(self._last_refusal),
            "rows": len(self._rows),
            "values": self.displayed() if not self._disposed else {},
        }

    def frames_taken(self) -> int:
        """How many changes this panel handed to the session, refused ones excluded."""
        return int(self._frames)

    def refused(self) -> int:
        return int(self._refusals)

    def last_refusal(self) -> str:
        return _single_line(self._last_refusal)

    def session_note(self) -> str:
        """Why the panel cannot read the session, or ``""`` when it can."""
        return _single_line(self._missing_door)

    def is_disposed(self) -> bool:
        return self._disposed

    def dispose(self) -> None:
        """Release what the panel holds: the session reference, the signals, every row.

        Reached from :meth:`MainWindow.close_tab` through the shell's release hook, which is
        the only unmount path now that the title bar button hides (ruling 10.42), and from the
        window's own teardown.  Three things go, in this order:

        * every editor's signals are blocked and every outgoing signal of the panel is
          disconnected, so a write made while tearing down cannot arrive as a user edit and a
          deleted window cannot be called back through a stale slot;
        * the row widgets are deleted rather than merely unparented -- the rows are children of
          the scroll body, so releasing that one widget releases all forty nine of them, and a
          panel reopened after a close is built from the table again rather than stacked on the
          old set;
        * the session reference is dropped last, because a panel that no longer has a facade
          cannot reach one.

        The Python bookkeeping goes with it, which is what makes a second :meth:`dispose`, a
        second close, or a stray signal after teardown a no-op instead of an error.
        """
        if self._disposed:
            return
        self._disposed = True
        self._syncing = True
        for row in list(self._rows.values()):
            for widget in row.widgets():
                try:
                    widget.blockSignals(True)
                except RuntimeError:  # pragma: no cover - wrapper already delivered
                    continue
        for signal in (self.error, self.frames_requested):
            try:
                signal.disconnect()
            except (RuntimeError, TypeError):  # pragma: no cover - nothing was connected
                pass
        for widget in (self.host, self.scroll):
            try:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
            except RuntimeError:  # pragma: no cover - wrapper already delivered
                pass
        self._rows = {}
        self._order = []
        self._confirmed = {}
        self._note_labels = []
        self._facade = None


class _ARPSpinBox(QDoubleSpinBox):
    """A number field the wheel scrolls past instead of stepping (CONTRACT.md 10.53)."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        QDoubleSpinBox.__init__(self, parent)
        self.setFocusPolicy(Qt.StrongFocus)

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt naming
        event.ignore()
