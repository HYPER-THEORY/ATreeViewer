"""Corner overlay widget for the viewport.

The brief requires the render time and the active visualization channel to sit in
the top right corner.  Drawing them with Qt widgets instead of GPU text keeps the
rectangular minimalist look, avoids a font atlas in the renderer, and makes the
text assertable from tests.

:class:`StatusOverlay` parents itself into a host widget and floats above it,
following every resize.

:func:`readout_device_rect` is the geometry door the pixel baseline borrows.  The render time is
a measurement of the machine, so two runs of one build cannot be asked to print the same digits;
the door turns the rectangle that line occupies into the device pixels of a photograph of the
host, which lets a comparison leave that row out while every field next to it stays compared.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence

from PySide6.QtCore import QEvent, QObject, QPoint, QTimer, Qt
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QLabel, QMenu, QSizePolicy, QToolButton,
    QVBoxLayout, QWidget,
)

from . import theme

#: Overlay margin from the host's top right corner, in pixels.
MARGIN = 6

#: Characters the channel line is allowed to print.  The longest id in the channel
#: universe is ``detailed_normal`` (15), so this width shows every channel the renderer
#: can actually offer in full.  The old limit of 14 turned it into ``detailed_norm~``,
#: which made the top right HUD impossible to read back from a screenshot (state 06 of
#: ``tools/visual_acceptance.py``); the card is already as wide as the render-time line,
#: so one extra character costs no layout.
CHANNEL_TEXT_WIDTH = 16

#: Pixels of border and slack a text row needs on top of its own width, used when the
#: box measures what it must be to print every line in full.
_BOX_INSET = 4

#: Width of the strip reserved on the right of a control for its drop-down indicator.
ARROW_RESERVE = 16

#: How far left of the card the frame-time row's exclusion band reaches, in
#: :meth:`StatusOverlay.readout_geometry`.  The card hangs off the host's right edge at
#: :data:`MARGIN`, so its right edge never moves while its left edge travels with the width of
#: the widest line: a readout that grows one character widens the card and every row in it
#: shifts left.  A pixel comparison that masks the row has to cover where the *previous* run
#: printed the same digits, and that distance is bounded by the anchor the card is allowed to
#: sit at, which is :data:`MARGIN`.  Clamped to the host, so a narrow host simply masks less.
READOUT_SLACK = MARGIN


class StatusOverlay(QWidget):
    """Stack of rectangular labels pinned to the top right of a host widget."""

    def __init__(self, host: Optional[QWidget] = None,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent if parent is not None else host)
        self._host: Optional[QWidget] = host if host is not None else parent
        self._frame_ms = 0.0
        self._channel = "shade"
        self._idle = True
        self._items = 0
        self._pinned = True
        self._refit_pending = False

        self.setAttribute(Qt.WA_TransparentForMouseEvents, False)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(2)

        mono = QFont("Consolas")
        mono.setStyleHint(QFont.Monospace)
        mono.setPointSize(9)

        self.time_label = _make_label("RENDER   0.00 ms", mono, self)
        self.channel_label = _make_label("CHANNEL  shade", mono, self)
        self.state_label = _make_label("IDLE", mono, self)

        layout.addWidget(self.time_label)
        layout.addWidget(self.channel_label)
        layout.addWidget(self.state_label)

        self.setStyleSheet(
            "StatusOverlay {{ background: {dark}; border: 1px solid {accent};"
            " border-radius: 0; }}"
            "StatusOverlay QLabel {{ background: transparent; color: {accent};"
            " border: none; border-radius: 0; }}".format(
                dark=theme.PALETTE["bg_dark"], accent=theme.ACCENT))

        if self._host is not None:
            self._host.installEventFilter(self)
            self.reposition()

    # ------------------------------------------------------------------ attach
    def attach_to(self, host: QWidget) -> None:
        """Re-parent onto ``host`` and start tracking its size."""
        if self._host is host:
            return
        if self._host is not None:
            self._host.removeEventFilter(self)
        self._host = host
        self.setParent(host)
        host.installEventFilter(self)
        self.reposition()
        self.show()

    def host(self) -> Optional[QWidget]:
        return self._host

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        # Qt can deliver a host Resize while this object is still being built (the
        # reparent inside super().__init__ activates the host) or after teardown,
        # so the state lookup must not assume __init__ completed.
        host = getattr(self, "_host", None)
        if host is not None and watched is host:
            if event.type() in (QEvent.Resize, QEvent.Show):
                self.reposition()
        return False

    # ------------------------------------------------------------------- state
    def set_frame_ms(self, value: float) -> None:
        self._frame_ms = float(value)
        self.time_label.setText("RENDER {0:7.2f} ms".format(self._frame_ms))
        self._refit()

    def frame_ms(self) -> float:
        return self._frame_ms

    def set_channel(self, name: str) -> None:
        self._channel = str(name)
        self.channel_label.setText(
            "CHANNEL {0}".format(_clip(self._channel, CHANNEL_TEXT_WIDTH)))
        self._refit()

    def channel(self) -> str:
        return self._channel

    def set_idle(self, idle: bool) -> None:
        self._idle = bool(idle)
        self.state_label.setText("IDLE" if self._idle else "ACTIVE")
        color = theme.PALETTE["fg_dim"] if self._idle else theme.ACCENT
        self.state_label.setStyleSheet("color: {0}; background: transparent;"
                                       "border: none;".format(color))
        self._refit()

    def is_idle(self) -> bool:
        return self._idle

    def set_item_count(self, count: int) -> None:
        self._items = int(count)
        self.state_label.setText(("IDLE" if self._idle else "ACTIVE")
                                 + " {0}".format(self._items))
        self._refit()

    def status_text(self) -> str:
        """Single line, ASCII, used by tests and the CLI stats output."""
        return "{0}|{1}|{2}".format(
            self.time_label.text().strip(),
            self.channel_label.text().strip(),
            self.state_label.text().strip())

    def values(self) -> Dict[str, Any]:
        return {
            "frame_ms": self._frame_ms,
            "channel": self._channel,
            "idle": self._idle,
            "items": self._items,
            "text": self.status_text(),
        }

    # ------------------------------------------------------------- geometry
    def _refit(self) -> None:
        """Re-measure the box after its text changed.

        ``reposition`` is otherwise driven by the host's resize events, so a new channel
        name or a slower frame time left the old geometry in place and the label was cut
        off until the next resize.  State 06 of the visual acceptance capture caught
        exactly that: the box stayed 98 px wide while the channel line needed 131 px.  A
        box that is only correct after a window resize is not correct.

        ``setText`` posts a LayoutRequest rather than resizing anything, so the hint read
        inside this call can still be the previous line.  The immediate pass handles the
        common case and the queued one, which runs after the layout has settled, is the
        authority.  Either pass only touches the geometry when the box is narrower than
        its text, because ``set_frame_ms`` runs on every frame and a per-frame ``raise_``
        and repaint is not what a HUD is for.
        """
        if getattr(self, "time_label", None) is None:
            return
        if self._host is None or not self.isVisible():
            return
        if self._needs_width():
            self.reposition()
        if not self._refit_pending:
            self._refit_pending = True
            QTimer.singleShot(0, self, self._refit_now)

    def _refit_now(self) -> None:
        """Second pass after the layout settled; survives the widget being torn down."""
        self._refit_pending = False
        try:
            if self._host is None or not self.isVisible():
                return
            if self._needs_width():
                self.reposition()
        except RuntimeError:  # the C++ side went away between the queue and the call
            pass

    def _needs_width(self) -> bool:
        """True when the box is narrower than the text it has to print.

        Only growing here keeps the card still while the numbers tick: a HUD that
        resized itself every frame would repaint the corner it sits in all frame long.
        """
        return self._content_width() > int(self.width())

    def _content_width(self) -> int:
        """Pixels the widest line in the box needs, plus the box's own margins.

        Only the labels know their own current text, and asking them sidesteps the layout
        hint that has not caught up inside a ``setText`` call.
        """
        layout = self.layout()
        inset = _BOX_INSET
        if layout is not None:
            margins = layout.contentsMargins()
            inset += margins.left() + margins.right()
        rows = [getattr(self, name, None) for name in
                ("time_label", "channel_label", "state_label")]
        wanted = max([int(row.sizeHint().width()) for row in rows
                      if row is not None] + [0])
        layout_width = int(layout.sizeHint().width()) if layout is not None else 0
        return max(wanted + inset, layout_width)

    def reposition(self) -> None:
        """Pin the overlay to the host's top right corner."""
        host = getattr(self, "_host", None)
        if host is None:
            return
        layout = self.layout()
        if layout is not None:
            layout.activate()
        self.adjustSize()
        width = max(self.sizeHint().width(), self._content_width(),
                    self.minimumWidth())
        height = max(self.sizeHint().height(), 1)
        x = max(MARGIN, host.width() - width - MARGIN)
        self.setGeometry(x, MARGIN, width, height)
        self.raise_()

    def set_pinned(self, pinned: bool) -> None:
        self._pinned = bool(pinned)

    def overlay_geometry(self) -> Dict[str, int]:
        rect = self.geometry()
        return {"x": rect.x(), "y": rect.y(),
                "width": rect.width(), "height": rect.height()}

    def is_top_right(self) -> bool:
        """True when the box hugs the host's top right, tolerance 2px."""
        host = self._host
        if host is None:
            return False
        rect = self.geometry()
        near_right = abs(host.width() - (rect.x() + rect.width())) <= MARGIN + 2
        return bool(near_right and rect.y() <= MARGIN + 2)

    def readout_geometry(self,
                         relative_to: Optional[QWidget] = None) -> Dict[str, Any]:
        """Where the frame-time readout is, measured in another widget's pixels.

        :meth:`overlay_geometry` reports the whole card, and the card is exactly the wrong
        answer for a pixel comparison: four of its rows are fields a run has to keep honest
        about -- the channel name, the idle line, the two drop-downs, the debug layer button and
        the stop-when-still box -- and only the top row prints a measurement of the machine,
        which is the one line two runs of one build cannot be expected to agree on.  So this
        reports the band that one row occupies.

        The band is derived from the live layout rather than remembered: it is the readout
        label's own rectangle, grown vertically by half the layout spacing (that half is the
        whole gap to the next line, so the neighbours stay outside it by construction) and
        widened horizontally to the card plus :data:`READOUT_SLACK` for the reason given there.

        ``relative_to`` selects the coordinate system -- the widget that will be photographed,
        so the caller converts once.  Returns ``{}`` when there is no readout to place, which an
        overlay under construction genuinely is.
        """
        label = getattr(self, "time_label", None)
        host = getattr(self, "_host", None)
        if label is None or host is None:
            return {}
        ref = host if relative_to is None else relative_to
        layout = self.layout()
        spacing = int(layout.spacing()) if layout is not None else 0
        margins = layout.contentsMargins() if layout is not None else None
        left = int(margins.left()) if margins is not None else 0
        right = int(margins.right()) if margins is not None else 0
        card = self.geometry()
        pad = max(0, spacing // 2)
        try:
            origin = label.mapTo(ref, QPoint(0, 0))
            # ``mapTo`` takes a point in this widget's own coordinates, whose origin is the
            # card's top left; ``card.x()`` is already the card's position in the parent, so
            # feeding it in would count the offset twice and land the band off the panel.
            corner = self.mapTo(ref, QPoint(0, 0))
            card_left = int(corner.x())
            card_right = int(corner.x()) + int(card.width())
        except RuntimeError:  # a half-disposed widget, which is not a placement
            return {}
        width = max(1, int(ref.width()))
        label_box = {"x": int(origin.x()), "y": int(origin.y()),
                     "width": int(label.width()), "height": int(label.height())}
        row = {"x": max(0, card_left - READOUT_SLACK),
               "y": max(0, int(label_box["y"]) - pad),
               "width": min(width, card_right + READOUT_SLACK)
               - max(0, card_left - READOUT_SLACK),
               "height": int(label_box["height"]) + 2 * pad}
        return {
            "row": row,
            "label": label_box,
            "card": {"x": card_left, "y": int(corner.y()),
                     "width": int(card.width()), "height": int(card.height())},
            "text": str(label.text() or ""),
            "widget": [int(ref.width()), int(ref.height())],
            "dpr": float(ref.devicePixelRatioF()),
            "spacing": spacing,
            "pad": pad,
            "slack": READOUT_SLACK,
            "inset": [left, right],
        }

    # --------------------------------------------------------------- controls
    def enable_controls(self) -> "OverlayControls":
        """Add the render switch row to the panel (CONTRACT.md section 5).

        Built once and kept: the viewport refreshes the entries whenever a new
        asset or controller arrives, and an entry the controller cannot serve is
        left disabled rather than silently doing nothing.
        """
        controls = getattr(self, "_controls", None)
        if controls is not None:
            return controls
        controls = OverlayControls(self)
        self._controls = controls
        self.layout().addWidget(controls)
        self.reposition()
        return controls

    def controls(self) -> Optional["OverlayControls"]:
        return getattr(self, "_controls", None)


class OverlayControls(QWidget):
    """Voxel backend, vertex color sub mode, debug layers and the idle switch.

    The panel holds no policy: it only lists what the controller reported and
    forwards the user's choice.  Every setter is idempotent and blocks its own
    signal while refreshing, so a programmatic refresh never looks like a user
    change and never re-enters the controller.
    """

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._refreshing = False
        self._layers: List[str] = []

        row = QVBoxLayout(self)
        row.setContentsMargins(0, 2, 0, 0)
        row.setSpacing(2)

        mono = QFont("Consolas")
        mono.setStyleHint(QFont.Monospace)
        mono.setPointSize(9)

        self.backend_combo = _make_combo("backend", self)
        self.mode_combo = _make_combo("color mode", self)
        self._on_layer = None
        self.layers_button = QToolButton(self)
        self.layers_button.setText("debug layers")
        self.layers_button.setFont(mono)
        self.layers_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.layers_menu = QMenu(self.layers_button)
        self.layers_button.setMenu(self.layers_menu)
        self.idle_check = QCheckBox("stop when still", self)
        self.idle_check.setChecked(True)
        self.idle_check.setFont(mono)
        self.idle_check.setStyleSheet(
            "QCheckBox { color: %s; background: transparent; border: none;"
            " border-radius: 0; }" % theme.ACCENT)

        for widget in (self.backend_combo, self.mode_combo,
                       self.layers_button, self.idle_check):
            row.addWidget(widget)

        # The arrow sub controls are styled on purpose.  With only the outer rules Qt
        # paints its native indicator: a light grey box with a black blob for the combo
        # arrow, and on the tool button an arrow sitting on top of the last character of
        # the label.  Both showed up in the state 05 screenshot.  A triangle built from
        # borders keeps the black/white/accent rectangles and needs no image asset, and
        # the text gets a strip of its own so nothing overlaps.
        palette = theme.PALETTE
        self.setStyleSheet(
            "OverlayControls {{ background: transparent; border: none; }}"
            "OverlayControls QComboBox {{ background: {dark}; color: {accent};"
            " border: 1px solid {accent}; border-radius: 0;"
            " padding: 0 {arrow}px 0 2px; }}"
            "OverlayControls QComboBox:disabled {{ color: {disable};"
            " border-color: {disable}; }}"
            "OverlayControls QComboBox::drop-down {{ subcontrol-origin: padding;"
            " subcontrol-position: top right; width: {arrow}px; border-radius: 0;"
            " border-left: 1px solid {accent}; background: {dark}; }}"
            "OverlayControls QComboBox::down-arrow {{ image: none; width: 0;"
            " height: 0; border-left: 4px solid transparent;"
            " border-right: 4px solid transparent;"
            " border-top: 5px solid {accent}; }}"
            "OverlayControls QToolButton {{ background: {dark}; color: {accent};"
            " border: 1px solid {accent}; border-radius: 0;"
            " padding: 0 {arrow}px 0 2px; text-align: left; }}"
            "OverlayControls QToolButton::menu-indicator {{ subcontrol-origin:"
            " padding; subcontrol-position: center right; width: {arrow}px; }}"
            "OverlayControls QToolButton:disabled {{ color: {disable}; }}"
            "QMenu {{ background: {dark}; color: {accent};"
            " border: 1px solid {accent}; border-radius: 0; }}".format(
                dark=palette["bg_dark"], accent=theme.ACCENT,
                disable=palette["disable"], arrow=ARROW_RESERVE))

    # ------------------------------------------------------------------ fills
    def set_backends(self, names: Sequence[str], current: str = "") -> None:
        self._fill(self.backend_combo, names, current,
                   "voxel backend (controller has none)")

    def set_color_modes(self, names: Sequence[str], current: str = "") -> None:
        self._fill(self.mode_combo, names, current,
                   "vertex color mode (controller has none)")

    def _fill(self, combo: QComboBox, names: Sequence[str], current: str,
              empty_tip: str) -> None:
        self._refreshing = True
        try:
            combo.blockSignals(True)
            combo.clear()
            items = [str(name) for name in names or ()]
            if not items:
                combo.addItem("-")
                combo.setEnabled(False)
                combo.setToolTip(empty_tip)
            else:
                combo.addItems(items)
                combo.setEnabled(True)
                index = combo.findText(str(current))
                combo.setCurrentIndex(index if index >= 0 else 0)
                combo.setToolTip(combo.currentText())
            combo.blockSignals(False)
        finally:
            self._refreshing = False

    def set_layers(self, names: Sequence[str], state: Optional[Dict[str, bool]] = None) -> None:
        """Rebuild the layer menu; ``names`` comes from the controller."""
        state = state or {}
        self._refreshing = True
        try:
            self.layers_menu.clear()
            self._layers = [str(name) for name in names or ()]
            for name in self._layers:
                action = self.layers_menu.addAction(name)
                action.setCheckable(True)
                action.setChecked(bool(state.get(name, False)))
                action.toggled.connect(
                    lambda checked, name=name: self._layer_toggled(name, checked))
            if not self._layers:
                self.layers_button.setEnabled(False)
                self.layers_button.setToolTip("debug layers (controller has none)")
            else:
                self.layers_button.setEnabled(True)
                self.layers_button.setToolTip(", ".join(self._layers))
        finally:
            self._refreshing = False

    def _layer_toggled(self, name: str, checked: bool) -> None:
        if self._refreshing:
            return
        callback = getattr(self, "_on_layer", None)
        if callable(callback):
            callback(name, checked)

    def on_layer(self, callback) -> None:
        """Register the single ``(layer, enabled) -> None`` forwarder."""
        self._on_layer = callback

    # ----------------------------------------------------------------- getters
    def backend(self) -> str:
        return self.backend_combo.currentText() if self.backend_combo.isEnabled() else ""

    def color_mode(self) -> str:
        return self.mode_combo.currentText() if self.mode_combo.isEnabled() else ""

    def layer_names(self) -> List[str]:
        return list(self._layers)

    def layer_state(self) -> Dict[str, bool]:
        out: Dict[str, bool] = {}
        for action in self.layers_menu.actions():
            out[str(action.text())] = bool(action.isChecked())
        return out

    def idle_stop_enabled(self) -> bool:
        return self.idle_check.isChecked()

    def set_idle_stop_enabled(self, enabled: bool) -> None:
        self.idle_check.blockSignals(True)
        self.idle_check.setChecked(bool(enabled))
        self.idle_check.blockSignals(False)

    def values(self) -> Dict[str, Any]:
        return {
            "backend": self.backend(),
            "backends": [self.backend_combo.itemText(i)
                         for i in range(self.backend_combo.count())],
            "color_mode": self.color_mode(),
            "color_modes": [self.mode_combo.itemText(i)
                            for i in range(self.mode_combo.count())],
            "layers": self.layer_state(),
            "layer_names": self.layer_names(),
            "idle_stop": self.idle_stop_enabled(),
        }


def _make_combo(tip: str, parent: QWidget) -> QComboBox:
    combo = QComboBox(parent)
    combo.setObjectName("overlayCombo")
    combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
    combo.setToolTip(tip)
    mono = QFont("Consolas")
    mono.setStyleHint(QFont.Monospace)
    mono.setPointSize(9)
    combo.setFont(mono)
    return combo


def _make_label(text: str, font: QFont, parent: QWidget) -> QLabel:
    label = QLabel(text, parent)
    label.setFont(font)
    label.setTextFormat(Qt.PlainText)
    label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
    return label


def _clip(text: str, width: int) -> str:
    return text if len(text) <= width else text[: max(0, width - 1)] + "~"


def readout_device_rect(geometry: Optional[Dict[str, Any]], image_width: int,
                        image_height: int) -> Dict[str, Any]:
    """``readout_geometry``'s row, expressed in the pixels of a photograph of the host.

    A grab is not in the coordinates widgets are laid out in: ``QWidget.grab()`` on this desktop
    renders a 1280 logical pixel wide host into a 2240 pixel PNG, because the screen's device
    pixel ratio is 1.75.  The scale is therefore *derived*, never typed -- the two authorities
    are the widget's own logical size, which :meth:`StatusOverlay.readout_geometry` reports, and
    the size of the image the caller is about to compare -- so the same call is correct at 760,
    1040 or 1280, at ratio 1.0 or 1.75, and at a ratio the widget itself did not expect.  The
    reported ``dpr`` travels along so a disagreement between what the widget thought and what the
    picture measures stays visible instead of being silently averaged away.

    Edges go outward (``floor`` for the first, ``ceil`` for the one past the last) because the
    question being asked is whether any printed pixel of the readout escapes the band; a band
    that is one pixel short would let a changed digit slip into a comparison, and one pixel of
    gradient on the edge of a text row is not evidence anyone loses.  ``{}`` means there is
    nothing to exclude: no overlay, no row, or a row that lands outside the picture.
    """
    if not isinstance(geometry, dict) or not isinstance(geometry.get("row"), dict):
        return {}
    row = geometry["row"]
    widget = geometry.get("widget") or [0, 0]
    try:
        logical_width = float(widget[0])
        logical_height = float(widget[1])
        box = [float(row["x"]), float(row["y"]),
               float(row["width"]), float(row["height"])]
        width = int(image_width)
        height = int(image_height)
    except (TypeError, ValueError, IndexError, KeyError):
        return {}
    if width <= 0 or height <= 0 or logical_width <= 0.0 or logical_height <= 0.0:
        return {}
    if box[2] <= 0.0 or box[3] <= 0.0:
        return {}
    scale_x = width / logical_width
    scale_y = height / logical_height
    x0 = max(0, int(math.floor(box[0] * scale_x)))
    y0 = max(0, int(math.floor(box[1] * scale_y)))
    x1 = min(width, int(math.ceil((box[0] + box[2]) * scale_x)))
    y1 = min(height, int(math.ceil((box[1] + box[3]) * scale_y)))
    if x1 <= x0 or y1 <= y0:
        return {}
    return {
        "x0": x0, "y0": y0, "x1": x1, "y1": y1,
        "pixels": (x1 - x0) * (y1 - y0),
        "ratio": [round(scale_x, 4), round(scale_y, 4)],
        "dpr": geometry.get("dpr"),
        "text": _clip(str(geometry.get("text") or ""), 40),
    }

