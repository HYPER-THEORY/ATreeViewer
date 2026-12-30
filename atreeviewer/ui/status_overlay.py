"""Corner overlay widget for the viewport.

The brief requires the render time to sit in the top right corner; the channel
dropdown, the voxel backend switch and the debug-layers popup share the card so
the user picks everything from one place.  Drawing the labels with Qt widgets
instead of GPU text keeps the rectangular minimalist look, avoids a font atlas
in the renderer, and makes the text assertable from tests.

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

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QTimer, Qt
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import (
    QComboBox, QLabel, QMenu, QSizePolicy, QToolButton,
    QVBoxLayout, QWidget,
)

from . import icons, theme

#: Overlay margin from the host's top right corner, in pixels.
MARGIN = 6

#: Characters the channel line is allowed to print.  The longest id in the channel
#: universe is ``subsurface_color`` (16), so this width shows every channel the renderer
#: can actually offer in full.  The old limit of 14 turned the then longest id into
#: ``detailed_norm~``, which made the top right HUD impossible to read back from a
#: screenshot (state 06 of ``tools/visual_acceptance.py``); the card is already as wide as
#: the render-time line, so one extra character costs no layout.
CHANNEL_TEXT_WIDTH = 16

#: Pixels of border and slack a text row needs on top of its own width, used when the
#: box measures what it must be to print every line in full.
_BOX_INSET = 4

#: Width of the strip reserved on the right of a control for its drop-down indicator.
ARROW_RESERVE = 16

#: Pixel height every row of the control stack shares, as a *fixed* height.
#: 24 px is what a Consolas-9 combo measures here once the sheet's border and padding are
#: counted (measured on this tree: both combos come out 24 px tall while the self-painted
#: tool button, which only had this number as a *minimum*, settled at 22).  A minimum lets
#: each widget class answer the question for itself, which is how the stack grew two rows of
#: one height and one of another; pinning the number removes the question.
CONTROL_HEIGHT = 24

#: Widget-relative column where every row of the control stack starts its
#: label.  ``QStyleSheetStyle`` does not delegate ``QToolButton`` icon spacing, so a native
#: tool button parks its text near column 32 while the combo's ``CE_ComboBoxLabel`` puts the
#: dropdown's text near column 5.  Every row of the stack now goes through
#: :func:`_paint_hud_row`, which places the label at this column and nothing else places it,
#: so the three rows agree by construction instead of by a measured correction factor.
CONTROL_TEXT_COLUMN = 5

#: The one line the frame-time row is allowed to spell, and the reason it is a constant.
#: ``RENDER`` names the wall clock of the call that produced the picture: encode plus
#: ``queue.submit``, no wait for the device.  It is *not* a GPU number, and the row keeps that
#: width on purpose -- the card is exactly as wide as this line (measured on this tree: a
#: 1280x720 host gives the readout 196 px of a 208 px card at Consolas 9, about 12 px per
#: character, while the widest control combo needs less), so a longer string here widens the
#: card and slides every row below it left.  The pixel baseline masks this row's pixels and
#: compares the controls, so the row may say more but may not grow.
#: The honest device-side number therefore goes to the tooltip and to
#: :meth:`status_text`, and a person who wants it on screen gets it from
#: ``ViewportTab.snapshot()["gpu_wait_ms"]``.
FRAME_TEXT_FORMAT = "RENDER {0:7.2f} ms"

#: The tooltip the frame-time row carries.  ``{0}`` is the row's own text, ``{1}`` the GPU
#: completion wait spelled out, or :data:`GPU_NOTE_UNMEASURED` for a frame nobody blocked on.
GPU_NOTE_FORMAT = ("{0}  -  the wall clock of the render call (encode and submit), not device "
                   "time.  GPU completion wait {1}.")
GPU_NOTE_UNMEASURED = "not measured for this frame"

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
        #: The last frame's GPU completion wait, or ``None`` when no frame waited.  Kept
        #: separate from :attr:`_frame_ms` because the two numbers measure different clocks and
        #: only one of them is the device.
        self._gpu_wait_ms: Optional[float] = None
        # The channel the HUD shows before a controller says otherwise.  Kept in step
        # with dev2's DEFAULT_CHANNEL by tests/test_render_channels.py: the vertex
        # Normal is the one channel every representation carries, so the first frame
        # never depends on what the asset happens to have.
        self._channel = "vertex_normal"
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
        # The old card also printed a ``CHANNEL  shade`` label and an
        # ``IDLE``/``ACTIVE`` state label.  Both rows are gone: the channel
        # dropdown below already names the current channel, and the pump
        # halting is an implementation detail the user does not read.  The
        # internal ``_channel``/``_idle``/``_items`` still update so
        # ``status_text`` and ``values`` keep reporting them to the CLI
        # stats output and the existing HUD assertions.

        layout.addWidget(self.time_label)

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
        """Print the frame call's own wall clock -- the CPU side, not the device.

        The number is what :meth:`atreeviewer.render.renderer.ViewerRenderer.render`
        measures: building the encoder and handing it to the queue.  The queue is never
        waited on here, so a frame whose device work outlives its submission shows a small
        number and a large :meth:`set_gpu_wait_ms` next to it.
        """
        self._frame_ms = float(value)
        self.time_label.setText(FRAME_TEXT_FORMAT.format(self._frame_ms))
        self._sync_gpu_note()
        self._refit()

    def frame_ms(self) -> float:
        return self._frame_ms

    def set_gpu_wait_ms(self, value: Optional[float]) -> None:
        """Record the frame's GPU completion wait, in milliseconds (``None`` = unmeasured).

        This is the only device-side reading the card carries: the wall clock from the
        instant before ``queue.submit`` until the submitted work was known to be finished,
        which the render layer gets by making the frame's own encoder end in a buffer copy
        it then maps (``atreeviewer/render/gpu_time.py``).  ``None`` stays ``None`` -- an
        unwaited frame is reported as unmeasured, never as a zero (contract 9.5).

        Nothing here touches the painted line: :data:`FRAME_TEXT_FORMAT` fixes the row's
        width, and the wait is written into the tooltip and :meth:`status_text` instead.
        """
        self._gpu_wait_ms = None if value is None else float(value)
        self._sync_gpu_note()

    def gpu_wait_ms(self) -> Optional[float]:
        return self._gpu_wait_ms

    def _sync_gpu_note(self) -> None:
        """Rewrite the readout's tooltip from the two clocks it knows."""
        wait = self._gpu_wait_ms
        text = (GPU_NOTE_UNMEASURED if wait is None
                else "{0:.2f} ms".format(wait))
        self.time_label.setToolTip(GPU_NOTE_FORMAT.format(
            self.time_label.text().strip(), text))

    def set_channel(self, name: str) -> None:
        self._channel = str(name)
        # No visible label any more: the channel dropdown in OverlayControls
        # already reads back the current name, so a duplicate CHANNEL row on
        # the card is redundant.  ``status_text`` still prints it for the CLI
        # and the existing HUD assertions, and the width re-fit stays armed so
        # a card that was measured against a previous name grows or shrinks
        # with the next frame's ms readout.
        self._refit()

    def channel(self) -> str:
        return self._channel

    def set_idle(self, idle: bool) -> None:
        self._idle = bool(idle)
        # The IDLE/ACTIVE row is gone from the card; the state stays on the
        # overlay so ``values()["idle"]`` and the pump tests still see it.

    def is_idle(self) -> bool:
        return self._idle

    def set_item_count(self, count: int) -> None:
        self._items = int(count)

    def status_text(self) -> str:
        """Single line, ASCII, used by tests and the CLI stats output.

        The card only prints the frame-time readout, but the CLI stats and the
        HUD tests still want a single string that names the active channel and
        the pump state, so this synthesises what the old three labels used to
        spell.  Same shape as the pre-cleanup line: ``RENDER ... ms|CHANNEL xxx|IDLE[ n]``.

        One more segment comes after those when a GPU completion wait exists:
        ``GPU 43.21 ms``.  The row on screen cannot carry it -- see
        :data:`FRAME_TEXT_FORMAT` for the width argument and the pixel baseline for the
        layout one -- so this line is where a reader of a log or a screenshot of the CLI
        output sees that the device took far longer than the render call did.  An
        unmeasured frame prints nothing here rather than a zero.
        """
        state = "IDLE" if self._idle else "ACTIVE"
        if self._items:
            state = "%s %d" % (state, self._items)
        line = "%s|CHANNEL %s|%s" % (
            self.time_label.text().strip(),
            _clip(self._channel, CHANNEL_TEXT_WIDTH),
            state,
        )
        if self._gpu_wait_ms is not None:
            line += "|GPU {0:.2f} ms".format(self._gpu_wait_ms)
        return line

    def values(self) -> Dict[str, Any]:
        return {
            "frame_ms": self._frame_ms,
            "gpu_wait_ms": self._gpu_wait_ms,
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

    def _host_room(self, host) -> int:
        """Pixels the host offers a card that stays inside it, ``0`` when nothing limits it.

        A card wider than the viewport is not a wide card, it is a clipped one: Qt cuts a child at
        the parent's edge, so text past that edge was never going to be painted.  Reporting the box
        at the width the text wanted would also place it outside the corner it claims to hug.
        """
        room = int(host.width()) - 2 * MARGIN
        return room if room > 0 else 0

    def _wanted_width(self) -> int:
        """Width the card asks the host for: its content, capped by the room the host has."""
        width = max(self.sizeHint().width(), self._content_width(), self.minimumWidth())
        host = getattr(self, "_host", None)
        room = 0 if host is None else self._host_room(host)
        return min(width, room) if room else width

    def _needs_width(self) -> bool:
        """True when the box is narrower than the text it has to print.

        Only growing here keeps the card still while the numbers tick: a HUD that
        resized itself every frame would repaint the corner it sits in all frame long.
        A card already as wide as its host can hold is not waiting for width either -- the
        clipped tail is the host's limit and not a refit that has not happened yet, so
        counting it as pending would re-run the layout on every frame of a narrow viewport.
        """
        host = getattr(self, "_host", None)
        room = 0 if host is None else self._host_room(host)
        wanted = self._content_width()
        if room:
            wanted = min(wanted, room)
        return wanted > int(self.width())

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
        rows = [getattr(self, name, None) for name in ("time_label",)]
        wanted = max([int(row.sizeHint().width()) for row in rows
                      if row is not None] + [0])
        layout_width = int(layout.sizeHint().width()) if layout is not None else 0
        return max(wanted + inset, layout_width)

    def reposition(self) -> None:
        """Pin the overlay to the host's top right corner.

        The box is placed before the layout is activated, not after.  Activating and ``adjustSize``
        inside a box that is about to change distribute the rows for a height the card does not
        keep, and the first pass on a host that is already visible then measures the readout label
        against that stale geometry -- :meth:`readout_geometry`, the band the pixel baseline is
        allowed to leave out, reported a row taller than the line it masks until some later resize
        happened to call this again.  Setting the final geometry first makes the one activation that
        matters distribute the rows inside the box they are actually painted in.
        """
        host = getattr(self, "_host", None)
        if host is None:
            return
        width = self._wanted_width()
        height = max(self.sizeHint().height(), self.minimumSizeHint().height(), 1)
        x = max(MARGIN, host.width() - width - MARGIN)
        self.setGeometry(x, MARGIN, width, height)
        layout = self.layout()
        if layout is not None:
            layout.activate()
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
        answer for a pixel comparison: the rows below the top one are controls a run has to
        keep honest about -- the backend dropdown, the channel dropdown and the debug-layers
        button -- and only the top row prints a measurement of the machine, which is the one
        line two runs of one build cannot be expected to agree on.  So this reports the band
        that one row occupies.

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
    """Voxel backend, channel, voxel granularity and the debug-layers menu.

    The panel holds no policy: it only lists what the controller reported and
    forwards the user's choice.  Every setter is idempotent and blocks its own
    signal while refreshing, so a programmatic refresh never looks like a user
    change and never re-enters the controller.

    Four rows share the corner: ``hardware``/``compute``, the channel dropdown,
    the voxel granularity dropdown (``Voxel``/``Voxel Brick``, contract 10.67) and the
    debug-layers button.  The raw/semantic vertex-color sub-mode and
    the ``stop when still`` checkbox are gone: the viewer always draws the
    alpha lane of ``vertex_color`` separately from its RGB (see
    :meth:`ViewportTab._force_semantic_color_mode`), and the idle halt is an
    internal pump policy the user never asks about.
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

        # Order matches the visual stack: the backend switch (which the user
        # reads as ``hardware``/``compute``), then the channel picker, then the
        # granularity switch, then the debug-layers popup.  ``channel_combo`` used to
        # live on the viewport tab as a detached widget next to the card; putting it
        # here is what lets the rows share a style, a width and a height.
        self.backend_combo = _make_combo("backend", self)
        self.channel_combo = _make_combo("visualization channel", self)
        #: Voxel vs voxel brick.  Above the layer button because it changes what the
        #: voxel rows *are*, and the layers still describe the file's own lattice.
        self.granularity_combo = _make_combo("voxel granularity", self)
        self._on_layer = None
        self.layers_button = _HudMenuButton(self)
        # Item 2 of the label ruling: what a person reads is capitalized.  The layer *ids*
        # the controller answers with stay exactly as they arrive (``set_layers`` carries them
        # as action data), so this is the row's name, not a renamed switch.
        self.layers_button.setText(theme.title_case("debug layers"))
        self.layers_button.setFont(mono)
        self.layers_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.layers_button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.layers_menu = QMenu(self.layers_button)
        self.layers_button.setMenu(self.layers_menu)

        # One height so the rows line up, and it has to be the *same* call on all of
        # them: with only a minimum, the two combos answered 24 px from the sheet and the
        # self-painted button answered 22 px, which is the uneven corner this pins out.
        for widget in (self.backend_combo, self.channel_combo,
                       self.granularity_combo, self.layers_button):
            widget.setFixedHeight(CONTROL_HEIGHT)
            row.addWidget(widget)

        # The sheet still owns what the shared painter cannot reach: the popups (the combo
        # view, the layer menu) and the width hint the layout gives each row.  It no longer
        # owns the row's chrome.  Both combos and the button now paint their frame, label and
        # drop-down strip through :func:`_paint_hud_row`, because as long as two of the three
        # rows asked ``QStyleSheetStyle`` for a frame and one drew its own, the rows could not
        # agree -- the sheet's ``QComboBox:focus { border: 2px }`` alone made a focused row two
        # pixels wider than its neighbours, and the separator rule landed on column 213 for a
        # combo against 215 for the button.  The arrow inside the strip is drawn by
        # atreeviewer/ui/icons.py:paint_arrow (10.32: no asset, no QSS triangle -- the
        # transparent-border trick painted a filled 8x5 black rectangle, state 05).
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

    def set_granularities(self, names: Sequence[str], current: str = "") -> None:
        self._fill(self.granularity_combo, names, current,
                   "voxel granularity (controller has none)")

    def set_channels(self, names: Sequence[str], current: str = "") -> None:
        """Populate the channel dropdown from the tab's ``available_channels``."""
        self._fill(self.channel_combo, names, current,
                   "visualization channel (controller has none)")

    def _fill(self, combo: QComboBox, names: Sequence[str], current: str,
              empty_tip: str) -> None:
        """Populate one row: the reader sees Title Case, the app routes on the id.

        Item 2 of the label ruling and the reason both halves are kept in the same call.  The
        display string is ``vertex_normal`` written the way a menu should read it
        (``Vertex Normal``, from :func:`atreeviewer.ui.theme.option_label`); the value that
        reaches the controller is the id untouched, carried as the item's data.  Every readback
        below goes through that data, so nothing in the app can pick up the display spelling by
        accident -- ``values()`` and ``backend()`` still answer what the controller answered.
        """
        self._refreshing = True
        # The block is restored from what the widget said before this call, in the ``finally``
        # that owns it.  Clearing it at the bottom of the ``try`` meant one raise inside
        # ``addItem`` -- a delegate, a style, an out of range model -- left the combo permanently
        # deaf: it kept painting a selection and kept answering the old value, and every later
        # ``activated`` from a real click was dropped by Qt instead of by the app.  The user got a
        # dropdown that looked alive and could not be used.
        blocked = combo.signalsBlocked()
        try:
            combo.blockSignals(True)
            combo.clear()
            items = [str(name) for name in names or ()]
            if not items:
                combo.addItem("-")
                combo.setEnabled(False)
                combo.setToolTip(empty_tip)
            else:
                for name in items:
                    combo.addItem(theme.option_label(name), name)
                combo.setEnabled(True)
                index = combo.findData(str(current))
                if index < 0:
                    index = combo.findText(str(current))
                combo.setCurrentIndex(index if index >= 0 else 0)
                combo.setToolTip(combo.currentText())
        finally:
            combo.blockSignals(blocked)
            self._refreshing = False

    def set_layers(self, names: Sequence[str], state: Optional[Dict[str, bool]] = None) -> None:
        """Rebuild the layer menu; ``names`` comes from the controller."""
        state = state or {}
        self._refreshing = True
        try:
            self.layers_menu.clear()
            self._layers = [str(name) for name in names or ()]
            for name in self._layers:
                action = self.layers_menu.addAction(theme.option_label(name))
                action.setData(name)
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
        return _item_value(self.backend_combo)

    def granularity(self) -> str:
        return _item_value(self.granularity_combo)

    def channel(self) -> str:
        return _item_value(self.channel_combo)

    def layer_names(self) -> List[str]:
        return list(self._layers)

    def layer_state(self) -> Dict[str, bool]:
        """On/off per layer id -- the id the controller used, never the display label."""
        out: Dict[str, bool] = {}
        for action in self.layers_menu.actions():
            data = action.data()
            out[str(data if data is not None else action.text())] = bool(action.isChecked())
        return out

    def values(self) -> Dict[str, Any]:
        return {
            "backend": self.backend(),
            "backends": _item_values(self.backend_combo),
            "channel": self.channel(),
            "channels": _item_values(self.channel_combo),
            "granularity": self.granularity(),
            "granularities": _item_values(self.granularity_combo),
            "layers": self.layer_state(),
            "layer_names": self.layer_names(),
        }


def _item_value(combo: QComboBox) -> str:
    """The id ``combo`` currently selects, or ``""`` when the row is disabled.

    ``itemData`` first, ``itemText`` as the fallback: a row that was filled before this
    existed, and the ``-`` placeholder of a controller with nothing to offer, both carry no
    data, and an empty answer is what the callers already treat as "no choice made".
    """
    if not combo.isEnabled():
        return ""
    index = combo.currentIndex()
    data = combo.itemData(index)
    if data is None:
        return str(combo.currentText() or "")
    return str(data)


def _item_values(combo: QComboBox) -> List[str]:
    """Every id ``combo`` offers, in the order it offers them."""
    out: List[str] = []
    for index in range(combo.count()):
        data = combo.itemData(index)
        out.append(str(data if data is not None else combo.itemText(index)))
    return out


def _make_combo(tip: str, parent: QWidget) -> QComboBox:
    combo = HudComboBox(parent)
    combo.setObjectName("overlayCombo")
    combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
    combo.setToolTip(tip)
    mono = QFont("Consolas")
    mono.setStyleHint(QFont.Monospace)
    mono.setPointSize(9)
    combo.setFont(mono)
    return combo


def _row_text(widget: QWidget) -> str:
    """What ``widget`` prints as its own label: a combo's current item, a button's text."""
    if isinstance(widget, QComboBox):
        return str(widget.currentText() or "")
    return str(widget.text() or "")


def _paint_hud_row(widget: QWidget) -> None:
    """Paint one row of the corner control stack: frame, label, separator, arrow.

    The three rows of :class:`OverlayControls` are one widget in appearance or they are not one
    stack, and two sources of chrome cannot be argued into pixel agreement.  Measured on this
    tree while only the button drew itself: the two combos came out 24 px tall against the
    button's 22, their separator rule sat on column 213 against the button's 215, and the
    committed sheet's ``QComboBox:focus { border: 2px }`` widened a focused row by a pixel on
    every side while neither neighbour moved.  All three rows now come through here, so the
    geometry is a property of this function rather than of whichever style a widget class uses.

    The label's origin carries two corrections, which is what the button used to do alone and is
    now what every row does:

    * ``leftBearing(text[0])`` -- where the first glyph's ink starts relative to the pen, so a
      change of wording (``Auto`` for one row, ``Subsurface Color`` for the next) cannot slide
      this row's first pixel one column sideways.
    * ``+2`` -- the residual gap between ``QPainter.drawText`` and the ink this font actually
      lays down.  Measured on the corner: with only the bearing subtracted the first pixel lands
      on column 7 while :data:`CONTROL_TEXT_COLUMN` asks for 5, visible as a broken left edge.
    """
    painter = QPainter(widget)
    palette = theme.PALETTE
    enabled = widget.isEnabled()
    ink = QColor(theme.ACCENT if enabled else palette["disable"])
    # Focus is a color here, never a thicker frame: an extra pixel column is exactly the
    # misalignment this routine exists to remove, while the same rectangle drawn dimmer still
    # says where the keyboard is.  ``accent_dim`` is #00b37d against the accent's #00e5a0.
    frame = QColor(palette["disable"] if not enabled else (
        palette["accent_dim"] if widget.hasFocus() else theme.ACCENT))
    width = widget.width()
    height = widget.height()
    painter.fillRect(widget.rect(), QColor(palette["bg_dark"]))
    painter.setPen(frame)
    painter.drawRect(0, 0, width - 1, height - 1)
    painter.setFont(widget.font())
    metrics = painter.fontMetrics()
    baseline = (height - metrics.height()) // 2 + metrics.ascent()
    text = _row_text(widget)
    # Everything left of the strip belongs to the label; ``-3`` keeps a final glyph off the rule
    # and an elision keeps the row the same width as its neighbours when a controller offers a
    # longer id than the card was measured against.
    available = max(0, width - ARROW_RESERVE - CONTROL_TEXT_COLUMN - 3)
    if text and metrics.horizontalAdvance(text) > available:
        text = metrics.elidedText(text, Qt.ElideRight, available)
    bearing = (metrics.leftBearing(text[0]) if text else 0) + 2
    painter.setPen(ink)
    painter.drawText(CONTROL_TEXT_COLUMN - bearing, baseline, text)
    # Reserve the strip the drop-down lives in and separate it with a 1 px rule, so the arrow
    # has a box to sit in and never touches the label even when the card is narrow.
    strip_left = width - ARROW_RESERVE
    painter.setPen(frame)
    painter.drawLine(strip_left, 1, strip_left, height - 2)
    painter.end()
    # ``icons.paint_arrow`` opens its own painter, so end the one above first.  The strip is the
    # widget-relative box between the vertical rule and the border on the right, and 10.32 is
    # why the arrow is drawn by the widget: QSS cannot reach it (``QStyleSheetStyle`` does not
    # delegate the combo arrow), and an asset directory is forbidden.
    icons.paint_arrow(
        widget, QRect(strip_left + 1, 1, ARROW_RESERVE - 2, height - 2),
        theme.ACCENT if enabled else palette["disable"],
    )


class HudComboBox(icons.ThemedComboBox):
    """A combo box that paints the corner's own row instead of asking the style for one.

    :class:`atreeviewer.ui.icons.ThemedComboBox` leaves the frame to ``QStyleSheetStyle`` and
    draws only the arrow on top.  That is right for the material editor, where the combo sits
    among other style-drawn widgets, and wrong for the HUD, where the same corner holds a button
    that has to draw itself (see :func:`_paint_hud_row` for what the disagreement measured).

    Subclassing the themed combo rather than ``QComboBox`` keeps CONTRACT.md 10.32's gate honest:
    ``tests/test_ui_docks.py`` fails the live tree if a plain ``QComboBox`` survives in it, and a
    combo that paints no arrow shows no affordance at all.  Only the closed row is painted here;
    the popup view still comes from the sheet.

    The wheel rule is restated here rather than left to the base class, for the reason 10.53
    gives for the card's two dropdowns: the card floats over the viewport, so the notch a person
    makes with the pointer on a row is the viewport's own zoom, and a combo that kept it would
    swap the visualization channel or the voxel granularity instead of pulling the camera in.
    ``icons.ThemedComboBox`` hands the notch on today, but that file is shared by every widget in
    the app and one edit made for somebody else's reason would take the rule away from this card
    silently; three rows that rewrite the frame are not worth that dependency.  The focus policy
    is restated with it because it is the same defect's other half -- ``Qt.WheelFocus`` is
    ``Qt.StrongFocus`` plus Qt's instruction to move the cursor into the box on a hover, and
    ``dock_manager`` reads that cursor to decide which panel ``Ctrl+W`` closes.
    """

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        icons.ThemedComboBox.__init__(self, parent)
        self.setFocusPolicy(Qt.StrongFocus)

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt naming
        event.ignore()

    def paintEvent(self, event):  # noqa: N802 - Qt naming
        _paint_hud_row(self)

    def sizeHint(self):  # noqa: N802 - Qt naming
        hint = super().sizeHint()
        hint.setHeight(CONTROL_HEIGHT)
        return hint


class _HudMenuButton(QToolButton):
    """Corner-HUD tool button that paints its own label.

    The default style reserves an icon slot on the left of every ``QToolButton``
    and QSS cannot reach it: measured on this desktop, ``text-align: left``,
    ``padding-left: 0px``, ``qproperty-iconSize: 0px 0px`` and
    ``setToolButtonStyle(Qt.ToolButtonTextOnly)`` all leave the label at column
    ~32 while the neighbouring combos sit at column 5.  Drawing the row is what
    fixes the alignment by construction, and :class:`HudComboBox` draws the same
    row for the two dropdowns, so this button no longer has to guess where its
    neighbours ended up -- frame, label, rule and arrow all come from
    :func:`_paint_hud_row`.

    The rest of ``QToolButton`` -- the popup mode, the menu, ``setText`` /
    ``setMenu`` -- is untouched, so :class:`OverlayControls` still owns the
    layer list and the caller still forwards clicks through
    :meth:`OverlayControls.on_layer`.
    """

    def paintEvent(self, event):  # noqa: N802 - Qt naming
        _paint_hud_row(self)

    def sizeHint(self):  # noqa: N802 - Qt naming
        hint = super().sizeHint()
        hint.setHeight(CONTROL_HEIGHT)
        return hint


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

