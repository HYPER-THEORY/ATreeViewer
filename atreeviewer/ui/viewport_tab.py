"""Viewport tab: canvas host, orbit mouse mapping, corner UI, idle rendering.

Ownership split (flagged for the integration step): this module owns the *Qt*
side of the viewport -- the widget that hosts a rendercanvas canvas, the mouse to
camera mapping, the top-right overlay and the idle render pump.  The renderer
itself belongs to dev2 and is injected with :meth:`ViewportTab.set_renderer`, so
this file never imports ``atreeviewer.render`` at module scope and the tab is
constructible with no GPU present.

Mouse semantics, per CONTRACT.md section 5:
    left drag    orbit   -> camera.orbit(dx, dy)
    middle drag  pan     -> camera.pan(dx, dy)
    wheel        dolly   -> camera.zoom(delta)

Idle rule: frames are produced by a ``QTimer`` pump.  Any interaction or
selection change restarts it; when nothing has needed a frame for
:data:`DEFAULT_IDLE_MS` the pump stops and the overlay reports ``IDLE``.  A
stopped pump never clears the framebuffer, so the last presented image stays
visible, which is what the brief asks for ("stop rendering while the view is
still").

First frame rule: CONTRACT.md section 10.20 makes the background gradient a
startup requirement, so a target has to be shown a frame the moment it exists.
:meth:`ViewportTab.request_base_frame` opens that obligation whenever a canvas is
mounted, a frame source arrives, the tab becomes visible or a tab closes, and the
idle halt waits for it -- bounded by :data:`FIRST_FRAME_ATTEMPTS` and
:data:`FIRST_FRAME_BUDGET_MS` so a canvas nothing can feed ends up reported and
idle instead of pumping forever.  The tab never invents pixels: an unanswered
request is reported by :meth:`ViewportTab.base_frame_state`, not counted.

Visibility rule: the pump only runs while this widget can actually be seen.  A
hidden tab (another tab is current, the window is closed or iconified) has no
surface to show a frame, so it must not spend GPU time producing one; the dirty
flags stay set and :meth:`ViewportTab.showEvent` restarts the pump.
:meth:`ViewportTab.step` deliberately bypasses this gate: it is the forced-draw
door a caller uses when it wants a frame now, visible or not.

Export rule: :meth:`ViewportTab.capture_png` writes the image the frame source
produces, never a picture of the widget.  ``QWidget.grab()`` does not touch the
wgpu surface -- the same reason :mod:`tools.visual_acceptance` composes popup
windows instead of trusting a screen grab -- so a grab here would export the
overlay with no model in it and look like a success.  The bytes come from the
frame source's own doors, and a refusal is reported as a reason line instead of
as an empty file.  A door that failed on the way to a file that did get written
is reported too, as ``note`` in :meth:`ViewportTab.last_capture`: keeping the
picture and hiding which door gave it are both half a report.
"""

from __future__ import annotations

import inspect
import os
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from PySide6.QtCore import QEvent, QObject, QPointF, Qt, QTimer, Signal
from PySide6.QtGui import QImage, QWheelEvent
from PySide6.QtWidgets import (
    QLabel, QMenu, QSizePolicy, QVBoxLayout, QWidget,
)

from . import icons, status_text, theme
from .facade import (
    FallbackOrbitCamera, async_load_pending, box_numbers, camera_frame_box,
    default_available_channels, default_channel_name, facade_attempt, facade_call,
    facade_probe, facade_value, focus_camera, frame_gpu_wait_ms, frame_ms, frame_pixels,
    warmup_is_running, warmup_state_reader,
)
from .status_overlay import StatusOverlay, MARGIN

#: Milliseconds without a needed frame before the pump stops.
DEFAULT_IDLE_MS = 400.0
#: Pump interval in milliseconds (~60 fps ceiling).
#:
#: This is the ceiling a 60 Hz owner expects, and it is also what an ARP-off frame is measured
#: against: with ARP off the tick does about 10 ms of work inside this 16 ms wait, so the presented
#: rate is the timer's (62 a second) and not the frame's.  ARP on, one tick needs roughly 24 ms at
#: this box's device extent, so the interval stops being the limiter and the frame is.  Both of
#: those readings came from ``tools/window_frame_time.py --pump-ms``, which is the door that tells a
#: paced cadence from a cost-bound one; halving this constant would move the first number and none
#: of the second.
DEFAULT_PUMP_MS = 16.0
#: Frame requests the ui makes for the frame it owes a target (CONTRACT.md 10.20).
#: Eight asks is one pump burst at 16 ms: enough for a source that needs a tick to
#: build its renderer, small enough that an unfeedable canvas costs nothing.
FIRST_FRAME_ATTEMPTS = 8
#: Wall clock milliseconds that obligation may hold the pump open.  It stays under
#: :data:`DEFAULT_IDLE_MS` on purpose, so an empty viewport is reported and idle
#: rather than rendering forever.
FIRST_FRAME_BUDGET_MS = 250.0
#: Extra frames the pump may keep alive for an accumulating side pipeline (SPEC.md 7.2).
#: ARP wants one frame per history step, up to 32 of them, and the pump now buys exactly one per
#: tick -- the presentation read declines the renderer's inline catch-up, see
#: :meth:`ViewportTab._blit_bitmap` -- so the bound is that target with room for a resized or
#: interrupted run.  It counts asks since the last request that came from something other than the
#: pump (:meth:`ViewportTab.mark_dirty`), so a long drag cannot spend the allowance of the frame
#: that ends it.  It is a *cap*, not a wait: when it is spent the ordinary idle halt stands exactly
#: as it does today and the tab reports the shortfall.  That the cap is not what stops a live
#: window filling its history was checked in a real window, not in a harness: with
#: ``tools/window_frame_time.py --arp on --arm mesh --seconds 6 --settle 4``, which frames the
#: acceptance node set (the 146 leaves of the tier D cherry tree, and on the mesh arm only their
#: mesh rows), a camera held still after the orbit filled all 32 history frames in 32 pump ticks
#: (0.82 to 1.02 s on the mesh arm, 0.79 to 0.91 s on the voxel0 one), the renderer's
#: countdown reached 0, and two grabs of the viewport widget 250 ms later were byte identical with
#: no frame drawn between them -- the picture stops moving rather than creeping forever.
ARP_CONVERGENCE_ASKS = 48
#: Wheel delta for one notch, in the units ``OrbitCamera.zoom`` expects.
WHEEL_UNIT = 120.0
#: Pump ticks one outline camera flight is cut into (CONTRACT.md 10.36).  The pump runs at
#: :data:`DEFAULT_PUMP_MS`, so twelve steps are ~192 ms: long enough to read as a move rather
#: than a jump, short enough that the flight costs fewer frames than the drag that usually
#: follows it.  Each step is one camera ask and one drawn frame, counted in ``flight_state()``.
FLY_STEPS = 12
#: Keyword CONTRACT.md 10.32 gives a frame door to say "draw this for the screen, do not
#: measure it".  The interactive pump sends ``False``; :meth:`ViewportTab.last_pixels` is the
#: only sender of ``True``, so an on-screen frame never enters the pixel statistics.
EVIDENCE_KWARG = "pixel_evidence"
#: Keyword :meth:`atreeviewer.render.renderer.ViewerRenderer.read_pixels` takes to say "give me
#: the target as it stands, do not draw the rest of the accumulation first".  The pump owns that
#: catch-up (:meth:`_pump_arp_convergence`), so a presentation that also caught up inline paid for
#: the same frames twice -- measured at 31 extra ARP frames per presented frame.  A frame source
#: whose readback does not declare the keyword is called the old way and the fact is counted in
#: :meth:`arp_convergence_state`, never assumed away.
CONVERGE_KWARG = "converge"
#: Seconds a refused camera probe is held before the route is worked out again. A
#: refusal is a state of the session, not a fact about the controller: an async load
#: that has not finished says no, and the session that answers yes a moment later has to
#: be asked again. One second costs no measurable exception traffic and no drag longer
#: than that can end up on the wrong camera.
CAMERA_PROBE_RETRY_SECONDS = 1.0
#: The two sentences that say only "this session has nothing to show": the file offer and the
#: wait.  They are the idle note's empty-session pair, and the pair a re-read may replace --
#: :meth:`ViewportTab.refresh_idle_note`.  A note carrying a refusal's reason, a warm-up wait or
#: anything a frame attempt wrote is that attempt's report, not a session state, so it is left
#: alone.
EMPTY_SESSION_NOTES = (status_text.NO_ASSET_HINT, status_text.ASSET_LOADING)


class ViewportTab(QWidget):
    """Tab hosting the 3D canvas with orbit controls and a corner overlay."""

    #: One ASCII line whenever a frame could not be produced, emitted once per
    #: failure (the pump stops), so the window can put it in the status bar.
    render_failed = Signal(str)
    #: Emitted when the controller's switch surface changed, which is how a menu
    #: learns that a capability only appeared after the first real frame.
    capabilities_changed = Signal(dict)
    #: The canvas context menu asked for an image the window has to name a path for.
    #: Section 5's right click is a *menu*, and the one entry that needs a file dialog
    #: belongs to the window that already owns ``File > Save image``; going through a
    #: signal keeps one dialog and one writer instead of a second copy here.
    capture_requested = Signal()
    #: Emitted when the set of fidelity notes the last frame was drawn from changed.
    #: A substitution is not a failure, so it can never arrive through
    #: :attr:`render_failed`; without this the window would only learn about it the next
    #: time something else refreshed the status bar.
    fidelity_notes_changed = Signal(list)

    def __init__(self, parent: Optional[QWidget] = None, controller: Any = None,
                 camera: Any = None, renderer: Any = None) -> None:
        super().__init__(parent)
        self._facade: Any = controller
        self._camera: Any = camera or FallbackOrbitCamera()
        self._renderer: Any = renderer
        self._canvas: Optional[QWidget] = None
        # True only for a canvas this tab created itself.  An injected canvas
        # belongs to the caller, so teardown releases it instead of destroying it.
        self._canvas_owned = False
        self._canvas_error = ""
        # True once this tab installed its draw handler on the canvas, so frames
        # are produced through the canvas and presented by it.
        self._canvas_hooked = False
        # Which object (renderer or controller) took the canvas widget, "" when
        # nothing did: that is the reason a canvas can stay black on screen.
        self._canvas_bound = ""
        # How frames reach the widget: "" while undecided, then "attach" (a frame
        # source took the widget), "wgpu" (``render_to_canvas`` through a canvas
        # context this tab configured), "bitmap" (the frame source's own pixel
        # readback handed to the canvas) or "none" (nothing can present).  Only
        # one context can ever be taken from a rendercanvas widget, so the route
        # is decided once per canvas instead of being retried every frame.
        self._canvas_present = ""
        self._bitmap_context: Any = None
        # A route this canvas already refused.  Retrying it would raise once per tick
        # (an exception storm at pump rate) and, for the bitmap route, push the same
        # stale image forever, so a refusal ends that route for the canvas.  A new
        # canvas or a new frame source clears them.
        self._canvas_wgpu_dead = False
        self._canvas_bitmap_dead = False
        # Frames pushed to the widget through the bitmap route.
        self._presented = 0
        # Frames that reached the widget over a route which presents as it draws
        # ("attach" or "wgpu"): there is no bitmap push to count, and a canvas that
        # accepted the frame is the evidence rendercanvas documents.
        self._presented_canvas = 0
        # Shape of the last image pushed to the widget, so a test can tell a real
        # frame apart from a 1x1 stub.
        self._presented_shape: List[int] = []
        #: The array the bitmap route last handed the widget, held by reference (the readback
        #: owns the bytes; no copy is made).  It is the export door of last resort: a source
        #: that cannot read a frame back now still drew the picture the person is looking at,
        #: and losing that to a refusal is what "capture_png costs the frame instead of a note"
        #: recorded.  Only a bitmap push sets it and only a widget going away drops it
        #: (:meth:`attach_canvas`, :meth:`dispose`) -- a frame source being swapped leaves the
        #: picture on screen -- and a
        #: capture that uses it says so in :meth:`last_capture` -- the frame counter in the note
        #: is how a reader tells "the widget's frame" from "a frame drawn for the export".
        self._presented_array: Any = None
        self._presented_frame: int = -1
        # Draw attempts this tab made of its frame source, accepted or refused, so
        # "the viewport requested a frame" (CONTRACT.md 10.20) is a number and not an
        # inference.
        self._request_count = 0
        # The frame this tab owes the target it holds: 1 from the moment a canvas is
        # mounted, a frame source arrives, the tab is shown or a tab closes, until a
        # frame lands or :func:`FIRST_FRAME_ATTEMPTS` asks went unanswered.
        self._frame_debt = 0
        self._debt_attempts = 0
        self._debt_started = 0.0
        self._debt_reason = ""
        self._debt_gate = ""
        self._debt_settled = ""
        self._debt_note = ""
        self._debts_presented = 0
        self._debts_unmet = 0
        #: Physical size seen by the last resize event, so "the surface changed" is a
        #: measurement and not a guess.  (0, 0) means "not laid out yet", which the first
        #: real size correctly reports as a change.
        self._last_physical_size = (0, 0)
        # One frame is never pushed to the widget twice, so the pump and a canvas
        # draw handler cannot double the readback cost.
        self._blit_frame = -1
        # ``(frame_count, array)`` for the readback this tab already holds: one frame is
        # downloaded once, however many readers ask for it in that tick.
        self._readback_memo: Optional[Tuple[int, Any]] = None
        # ``(facade, reader)`` for the renderer warm-up report, so the optional door is
        # resolved once per controller instead of on every tick of the pump.
        self._warm_probe: Tuple[Any, Optional[Callable[[], Any]]] = (None, None)
        # True while the pump is parked because the frame source is still building its
        # renderer.  The tick that finds it there closes the hold and re-opens the
        # CONTRACT.md 10.20 window, so the wait is never charged to the frame budget.
        self._warm_holding = False
        # ``(facade, supported)`` for the ``pixel_evidence`` keyword, so the signature is
        # inspected once per controller and not once per frame.
        self._evidence_capability: Tuple[Any, bool] = (None, False)
        # SPEC.md section 7.2: an accumulating pipeline needs frames the idle halt would
        # never ask for.  The tab reads the frame source's own remaining-frames door after
        # every frame and re-arms while it says more than zero, within
        # :data:`ARP_CONVERGENCE_ASKS`.  None of this changes when the *ordinary* path stops:
        # a source without the door answers nothing and the counters stay at zero.
        self._arp_convergence_pending = False
        self._arp_convergence_frames = 0
        self._arp_convergence_stops = 0
        self._arp_convergence_note = ""
        #: ``frame_count`` of the frame whose pump tick found the history full, ``0`` before one.
        self._arp_convergence_settled_at = 0
        #: Largest countdown seen in the current run, so "needed per tick" is readable.
        self._arp_convergence_last_wanted = 0
        #: Frames this tab presented while its readback declined the renderer's inline
        #: catch-up.  The count that says the pump, not the blit, owns the accumulation.
        self._arp_readbacks_declined = 0
        #: Presentations where the frame source had no way to decline, so the blit paid for
        #: the whole history inline anyway.  Reported, never retried.
        self._arp_readbacks_inline = 0
        #: Whether THIS frame's presentation read declined the catch-up, cleared before the blit.
        #: The pump needs the fact, not the lifetime count, to know that the picture it is
        #: looking at was taken short by this tab and not by a source without the door.
        self._arp_blit_declined = False
        #: The sentence published while the picture on screen was read short, pinned at the
        #: first declined read of a run so a drag costs the status bar one line and not thirty,
        #: and cleared by the tick that fills the history so it never outlives the claim.
        self._arp_read_note = ""
        #: The countdown that sentence was pinned at, ``0`` when nothing is owed.
        self._arp_run_short_wanted = 0
        #: Set when a note line appeared or disappeared outside a frame reply, so
        #: :meth:`_apply_frame` republishes the lane at the tail of the very tick that moved it.
        self._arp_notes_stale = False
        #: True only while :meth:`_pump_arp_convergence` asks for its own next tick, which is
        #: what lets :meth:`mark_dirty` tell a person's interaction from the pump's bookkeeping.
        self._arming_own_ask = False
        #: Wall clock milliseconds of the tick that produced the frame now on screen, measured
        #: by this tab around everything it does for that frame.  See :meth:`presented_frame_ms`.
        self._presented_ms = 0.0
        # ``(holder, honored)`` for the ``converge`` keyword of the pixel readback, so the
        # signature is inspected once per frame source and not once per presented frame.
        self._converge_capability: Tuple[Any, bool] = (None, False)
        # ``(probed_holders, door)`` for the non-blocking presentation read, so the signature is
        # inspected once per frame-source list and not once per presented frame.  The door needs
        # BOTH halves of the pipelined contract -- ``read_pixels_pipelined`` and ``drain_readback``
        # -- because a pipelined read with no drain strands the newest frame of a stopping pump in
        # a staging buffer; a source missing either half keeps the synchronous path unchanged.
        self._pipe_capability: Tuple[Tuple[Any, ...], Any] = ((), None)
        self._pipe_drain: Any = None
        #: Latched when a door that passed the signature probe still rejected the keyword at
        #: call time: the pipelined route is abandoned for the session's remaining presentation
        #: reads instead of holding a bitmap every tick on a door that cannot be called.
        self._pipe_refused = False
        #: The renderer frame number of the last frame the pipelined door delivered to the widget.
        #: The drain compares against this: the copy issued on the final tick names a frame newer
        #: than anything pushed, and "never push one frame twice" is enforced on the frame the
        #: bytes belong to, which is one tick behind :attr:`_blit_frame` on this route.
        self._shown_src_frame: int = -1
        # True once the controller itself handed over a channel list, so the asset
        # capability fallback below stops overriding it.
        self._channels_from_controller = False
        # Raised by :meth:`request_material_sync` and cleared by the frame that carries the
        # answer, so a drag across a slider costs one table hand-off however many values it
        # wrote.  See :meth:`_push_materials_once` for why a frame needs it at all.
        self._materials_stale = False
        self._material_syncs = 0
        # Why a frame source declined the canvas.  Reported, never fatal: the draw
        # handler path installed below still produces real frames.
        self._canvas_note = ""
        # Teardown bookkeeping for the CONTRACT 9.2 detach ordering test.
        self._released: List[str] = []
        self._items: List[Tuple[int, int, str]] = []
        self._channels: List[str] = [default_channel_name()]
        self._channel = default_channel_name()
        self._frame_count = 0
        self._last_ms = 0.0
        # Normalized view of the last frame reply: milliseconds plus whatever
        # pixel readback evidence the renderer handed back with it.
        self._last_frame: Dict[str, Any] = {}
        #: Note lines already announced through :attr:`fidelity_notes_changed`.
        self._reported_notes: List[str] = []
        #: The vertex color sub-mode the person picked in the Render menu, "" when nobody did.
        self._user_color_mode = ""
        #: What the attach-time semantic pin did to this session's reported sub-mode.
        self.color_mode_note = ""
        self._last_pixels: Dict[str, Any] = {}
        # What the last capture_png call did: the file, its size and which door wrote
        # it, so a report can say the image came from the GPU rather than from a widget.
        self._captured: Dict[str, Any] = {}
        #: What each door of the last :meth:`_capture_array` call answered; see :meth:`capture_probe`.
        self._capture_probe: List[Dict[str, Any]] = []
        self._frame_source = ""
        self._frame_error = ""
        # Neutral "nothing to draw yet" line, kept out of ``_frame_error`` so an empty
        # session can never be reported as a renderer that failed.
        self._idle_note = ""
        # Last frame error already pushed through render_failed.  A pump that keeps
        # failing must report one line, not one line per tick, so the comparison is
        # against what was emitted rather than against what is stored.
        self._reported_error = ""
        self._needs_render = True
        self._items_dirty = True
        self._idle_ms = DEFAULT_IDLE_MS
        self._last_activity = time.monotonic()
        self._drag_button: Optional[Qt.MouseButton] = None
        self._drag_last: Optional[QPointF] = None
        # Alt + left drag is section 5's pan fallback, so a left drag has two meanings and the
        # modifier has to be remembered for the moves that follow the press.
        self._drag_pan = False
        # Wall clock the tab spent hidden while a first frame was still owed.  The budget in
        # :meth:`_debt_open` is time the *user waited for a picture*, and a tab nobody could see
        # was never allowed to spend it, so the hidden span is parked here instead of counted.
        self._debt_hidden = 0.0
        self._debt_hidden_at = None
        self._disposed = False
        self._resize_timer_running = False

        # Canvas container: the actual render widget is injected or created
        # lazily so this tab works with no GPU and no rendercanvas install.
        self.host = QWidget(self)
        self.host.setObjectName("viewportHost")
        self.host.setStyleSheet("QWidget#viewportHost { background: "
                                + theme.PALETTE["canvas_bg"] + "; border-radius: 0; }")
        self.host_layout = QVBoxLayout(self.host)
        self.host_layout.setContentsMargins(0, 0, 0, 0)
        self.host_layout.setSpacing(0)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self.host)

        self.overlay = StatusOverlay(host=self.host)
        self.overlay.set_channel(self._channel)
        self.overlay.set_idle(True)
        # CONTRACT.md section 5 puts the voxel backend switch, the channel picker,
        # the voxel granularity switch (10.67) and the debug-layer toggles in this
        # corner panel.  The old raw/semantic
        # sub-mode dropdown and the ``stop when still`` checkbox are gone: the
        # viewer always draws ``vertex_color`` with its alpha lane split from
        # RGB (:meth:`_force_semantic_color_mode`), and the pump's idle halt is
        # an internal policy the user does not toggle.
        self.controls = self.overlay.enable_controls()
        self.controls.backend_combo.currentIndexChanged.connect(self._on_backend_choice)
        self.controls.granularity_combo.currentIndexChanged.connect(
            self._on_granularity_choice)
        self.controls.channel_combo.currentIndexChanged.connect(self._on_combo_channel)
        self.controls.on_layer(self._on_layer_toggle)
        self._idle_stop = True
        # Render menu > Render Settings > "Highlight the Selected Representation".  The tab owns
        # the wanted state and the frame source owns the drawn one, so the value is kept here
        # first: a flag set before a renderer is mounted (or on a session that has no such door)
        # stays the user's answer and is replayed by :meth:`_sync_selection_highlight`.  Off by
        # default and never persisted: a highlight is a way of looking at a frame, not a layout.
        self._selection_highlight = False
        #: Selected ids the window last handed this tab, ``None`` until it has said any.  The
        #: distinction is the point: "nothing is selected" is a value to replay, "the UI never
        #: told me" is not, and clearing the renderer on a mount would fight the controller,
        #: which feeds the same door for the selection aware debug layers.
        self._highlight_selection: Optional[List[int]] = None
        #: One ASCII line saying which frame source took the flag, or that none could.
        self._highlight_note = ""
        # "drive" when the controller's own camera command works, "local" when
        # this tab has to move the camera object itself, None until probed.
        self._camera_path: Optional[str] = None
        self._camera_probe_retry = 0.0
        self._switch_error = ""
        # Camera flight (CONTRACT.md 10.36): ``{"from", "to", "step"}`` while one is running.
        # The steps ride the pump instead of owning a timer, so the frame count this tab
        # reports stays the single answer to "how many frames did the UI ask for".
        self._flight: Optional[Dict[str, Any]] = None
        self._flights = 0
        self._flight_moves = 0
        self._flight_stops = 0
        self._flight_reason = ""
        self._flight_note = ""

        # ``channel_combo`` used to be a sibling widget of the card; it is now
        # the row inside :class:`OverlayControls` so backend, channel and debug
        # layers share a width, a height and a stylesheet.  ``_sync_combo``
        # seeds the dropdown from ``self._channels``; the ``channel_combo``
        # name is kept as a read-only alias below so existing callers and
        # tests can still reach the widget through the tab.
        self._sync_combo()

        self.placeholder = QLabel("no canvas attached", self.host)
        self.placeholder.setObjectName("viewportPlaceholder")
        self.placeholder.setStyleSheet(
            "color: {0}; background: transparent; border-radius: 0;".format(
                theme.PALETTE["fg_dim"]))
        self.placeholder.setAlignment(Qt.AlignCenter)
        self.placeholder.setWordWrap(True)
        # Informational text must not dictate the window geometry: without this
        # the label's size hint became the tab's minimum width and three side by
        # side tabs forced the 1280 wide window out to 1842.
        self.placeholder.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.placeholder.setMinimumWidth(0)
        self.placeholder.setToolTip(
            "call attach_canvas(widget) or ensure_render_canvas()")
        self.host_layout.addWidget(self.placeholder)

        self.host.installEventFilter(self)

        self._pump = _Pump(self, DEFAULT_PUMP_MS)
        self._pump.timeout.connect(self._on_tick)
        # Any path that stops the pump (idle, error, dispose, no renderer) must
        # also flip the overlay to IDLE, so the reaction is bound to the state
        # change itself rather than repeated at every stop site.
        self._pump.state_changed.connect(self._on_pump_state)
        if self._renderer is not None:
            self.mark_dirty()

    def _on_pump_state(self, active: bool) -> None:
        """Reflect the pump in the overlay: stopped means the view is still.

        The stop is also the pipelined readback's settlement point. One frame of latency is
        only honest while ticks keep coming to harvest the copy; the tick that stops the pump
        has no successor, so this is where the single blocking wait is paid
        (:meth:`ViewerRenderer.drain_readback`) and the newest frame reaches the widget. An
        idle window that "settled" one accumulation frame short is the failure this half of
        the door exists to prevent, and the harvest counters say when it fired.
        """
        if not active:
            self.overlay.set_idle(True)
            self._drain_pipelined_readback()

    # ------------------------------------------------------------------ state
    @property
    def camera(self) -> Any:
        return self._camera

    def set_camera(self, camera: Any) -> None:
        if camera is None:
            return
        self._camera = camera
        self.mark_dirty()

    def set_controller(self, controller: Any) -> None:
        """Adopt a controller and take the channel and switch state from it.

        The controller is the only source for what can be rendered (CONTRACT.md
        section 9.6), so the dropdown, the backend list and the layer list are
        all read from it and never derived here.  The vertex-color sub-mode is
        forced to ``semantic`` after the switch surface is copied in, because
        the corner panel no longer offers the raw/semantic toggle.
        """
        self._facade = controller
        self._camera_path = None
        self._camera_probe_retry = 0.0
        self.cancel_flight("new session")
        # A new session brings its own frame source, so how frames reach the widget
        # has to be worked out again (and the old bitmap context dropped).
        if self._canvas is not None:
            self._reset_present_route()
            self._presented = 0
            self._presented_canvas = 0
            self._presented_shape = []
            self._bind_canvas()
        # A new session replaces the frame source the overlay flag was last stated to, so the
        # held value goes over again here rather than at the next interaction: the same reason
        # the canvas route is worked out afresh two lines up.
        self._sync_selection_highlight()
        # A new session owns the channel truth again: the flag derived fallback is
        # only allowed until refresh_from_controller reads the new controller list.
        self._channels_from_controller = False
        camera = facade_call(controller, ("camera",)) if controller is not None else None
        if camera is not None:
            self._camera = camera
        self.refresh_from_controller()
        self._force_semantic_color_mode()
        self.fit_to_bounds()
        if self._canvas is not None:
            # A new session is a new frame source for a canvas that is already on
            # screen, so that canvas is owed the frame CONTRACT.md 10.20 asks for.
            self.request_base_frame("session attached")

    def refresh_from_controller(self) -> List[str]:
        """Re-read channels and render switches from the controller."""
        names: List[str] = []
        if self._facade is not None:
            names = [str(n) for n in (
                facade_value(self._facade, ("available_channels",)) or [])]
            current = facade_value(self._facade, ("channel",))
            if current:
                self._channel = str(current)
        self._channels_from_controller = bool(names)
        self.set_available_channels(names)
        self._refresh_switches()
        return self._channels

    def _refresh_switches(self) -> None:
        """Copy the controller's switch surface into the corner panel.

        CONTRACT.md section 10.2 lets the controller answer these either as a
        method or as a plain attribute, so every read goes through
        :func:`facade_value`, which accepts both.  An empty list is kept empty on
        purpose: the menu then says ``(not offered by controller)`` instead of
        hiding the fact that the accessor does not exist.

        The raw/semantic vertex-color sub-mode is not part of this refresh any
        more: :meth:`_force_semantic_color_mode` pins it to ``semantic`` when
        the tab is attached and the corner has no dropdown for it.
        """
        facade = self._facade
        if facade is None:
            self.controls.set_backends([], "")
            self.controls.set_granularities([], "")
            self.controls.set_layers([], {})
            return
        # A row is only corrected when the controller says what it holds.  ``OverlayControls._fill``
        # has no way to express "unknown current" -- it parks an unmatched value on the first item
        # -- so asking a session with no readback used to rewrite the row to whichever backend the
        # list happened to start with, which reads as a report and is a guess.  Keeping the shown
        # value keeps the correction where it is available and absent where it is not.
        shown = self.controls.values()
        self.controls.set_backends(
            facade_value(facade, ("voxel_backends",)) or [],
            facade_value(facade, ("voxel_backend",)) or shown.get("backend") or "")
        self.controls.set_granularities(
            facade_value(facade, ("voxel_granularities",)) or [],
            facade_value(facade, ("voxel_granularity",)) or shown.get("granularity") or "")
        layers = facade_value(facade, ("debug_layers_offered", "debug_layers")) or []
        state = facade_value(facade, ("debug_state", "debug_layers_state",
                                     "debug_layers")) or {}
        if not isinstance(state, dict):
            # A sequence answer is the set of *enabled* layers rather than a state
            # table, so the check marks are built against the offered names.
            enabled = set(str(name) for name in state)
            names = [str(name) for name in (layers or enabled)]
            state = dict((name, name in enabled) for name in names)
            layers = layers or names
        self.controls.set_layers(layers, state)

    def _sync_switches(self) -> None:
        """Re-read the controller's switch surface after the tab asked for a change.

        The menu and the corner panel have to show what the controller *has*, not
        what was asked for: a debug layer that switched on comes back checked, one it
        refused comes back unchecked, and a dropdown the person already moved is moved
        back by the same read.  Skipping the re-read is how a checkbox ends up
        contradicting the renderer, which is the symptom CONTRACT.md section 10.2 was
        written about; running it only on success is how a refused dropdown kept the
        refused value (section 10.73).
        """
        if self._facade is None:
            return
        before = self.controls.values()
        self._refresh_switches()
        if self.controls.values() != before:
            self.capabilities_changed.emit(self.switch_state())

    def _on_backend_choice(self, index: int) -> None:
        self.select_backend(self.controls.backend())

    def select_backend(self, name: str) -> str:
        """Ask the controller for a voxel backend; returns '' or the rejection."""
        name = str(name or "")
        if not name or self._facade is None:
            return self._switch_error
        self._switch_error = _send_command(
            self._facade, ("set_voxel_backend",), name)
        if not self._switch_error:
            # The backend decides how the voxels are rasterised, so the picture on screen is
            # stale once the controller accepts the switch.  Every other door on this tab asks
            # for the redraw it just caused (``select_color_mode``, ``toggle_layer``,
            # ``set_channel``); this one only re-synced the widgets, so a hardware->compute
            # change left the old frame up and the pump already idled -- the panel said compute,
            # the canvas showed hardware until the next unrelated change.  The request is what
            # is conditional here, never the re-read below.
            self.mark_dirty()
        # Outside the ``if`` on purpose, and the same for every switch door: the dropdown was
        # moved by the click before the controller was asked, so a refusal has to be undone by
        # reading back the state the controller publishes.  Leaving the sync inside the success
        # branch is what made a refused choice stay on screen as if it had been taken.
        self._sync_switches()
        return self._switch_error

    def _on_granularity_choice(self, index: int) -> None:
        self.select_granularity(self.controls.granularity())

    def select_granularity(self, name: str) -> str:
        """Ask the controller what a voxel box stands for; '' or the rejection.

        Unlike :meth:`select_backend`, an accepted change has to be *redrawn*: the
        granularity is baked into the buffers the geometry cache builds (contract
        10.67), so the tab marks itself dirty and the pump uploads the other shape.
        The re-read runs whether or not the controller took it, so a refusal puts the
        row back to the unit the next frame is actually drawn with.
        """
        name = str(name or "")
        if not name or self._facade is None:
            return self._switch_error
        self._switch_error = _send_command(
            self._facade, ("set_voxel_granularity",), name)
        if not self._switch_error:
            self.mark_dirty()
        self._sync_switches()
        return self._switch_error

    def _on_mode_choice(self, index: int) -> None:
        # Kept as a no-op so any external wiring that connects to the old
        # ``mode_combo`` signal (a leftover handle from a session) does not
        # crash.  The corner panel no longer builds that widget.
        return

    def select_color_mode(self, name: str, chosen_by_user: bool = False) -> str:
        """raw / semantic sub mode; the controller owns the accepted names.

        The UI does not offer this switch any more (see
        :meth:`_force_semantic_color_mode`), but the door stays open so the CLI
        ``set_color_mode`` verb and any script that still names a mode keeps
        working, and so this tab can push its own ``semantic`` default through
        the same path a user click used to use.

        ``chosen_by_user`` is what the Render menu passes.  It marks the mode as the
        person's own, so the attach-time pin does not undo it on the next session swap.
        The re-read is not part of that condition: a mode the controller refused has to
        leave the tab reporting the state the controller publishes, not the one that was
        asked for, which is what ``switch_state`` and the corner rows are read from.
        """
        name = str(name or "")
        if not name or self._facade is None:
            return self._switch_error
        self._switch_error = _send_command(
            self._facade, ("set_color_mode", "set_vertex_color_mode"), name)
        if not self._switch_error:
            if chosen_by_user:
                self._user_color_mode = name
            else:
                self.color_mode_note = ""
            self.mark_dirty()
        self._sync_switches()
        return self._switch_error

    def _force_semantic_color_mode(self) -> None:
        """Pin ``vertex_color`` to the semantic encoding (A separate from RGB).

        CONTRACT.md section 4 lists ``raw`` and ``semantic`` as the two vertex
        color sub-modes; the design ruling that removed the corner dropdown for
        them says the viewer always draws alpha in its own lane, so the tab
        asks the controller for ``semantic`` once it is attached and once a
        frame source arrives.  A controller that reports ``semantic`` already
        is left untouched, and one that refuses (a stub without the setter)
        keeps the tab usable: :attr:`_switch_error` records the reason but no
        exception escapes into :meth:`set_controller`.

        Two things the pin must not do.  It must not overrule a mode the person chose in
        the Render menu -- a re-attach of the same session is not a new decision -- and it
        must not happen silently, because ``raw`` is the controller's documented default
        (CONTRACT.md section 4), so the viewer is replacing the session's answer with its
        own reading of the alpha lane.  Both are recorded in :attr:`color_mode_note`, which
        :meth:`frame_notes` folds into the note list the status bar counts.
        """
        if self._facade is None:
            return
        current = facade_value(self._facade,
                               ("color_mode", "vertex_color_mode")) or ""
        current = str(current).strip().lower()
        if current == "semantic":
            return
        if self._user_color_mode and current == str(self._user_color_mode).strip().lower():
            # The person named this mode; a re-attach is not a reason to undo it.
            return
        self.select_color_mode("semantic")
        if not self._switch_error and current:
            self.color_mode_note = (
                "vertex color: the session reported '%s', the viewer draws 'semantic' "
                "(alpha read as the builder's anisotropy) - Render menu > vertex color "
                "changes it" % current)
        elif not self._switch_error:
            self.color_mode_note = (
                "vertex color: drawn 'semantic' (alpha read as the builder's anisotropy) "
                "- Render menu > vertex color changes it")

    def _on_layer_toggle(self, layer: str, enabled: bool) -> None:
        self.toggle_layer(layer, enabled)

    def toggle_layer(self, layer: str, enabled: bool) -> str:
        """Debug layer switch, then the menu is told what actually happened.

        dev2's renderer only accepts layer names once it exists, so an early toggle
        can be refused; either way the reported state is re-read from the controller
        instead of assumed, so the checkbox cannot drift away from the renderer.
        """
        if self._facade is None:
            return self._switch_error
        self._switch_error = _send_command(
            self._facade, ("set_debug_layer", "set_debug_layers"),
            str(layer), bool(enabled))
        if not self._switch_error:
            self.mark_dirty()
        else:
            state = self.controls.layer_state()
            state[str(layer)] = not bool(enabled)
            self.controls.set_layers(self.controls.layer_names(), state)
        self._sync_switches()
        return self._switch_error

    def switch_error(self) -> str:
        """Last controller rejection message, for the status bar."""
        return self._switch_error

    def switch_state(self) -> Dict[str, Any]:
        state = self.controls.values()
        state["error"] = self._switch_error
        state["camera_path"] = self._camera_path or ""
        return state

    def set_idle_stop_enabled(self, enabled: bool) -> None:
        """Requirement 4.4: the 400 ms stop can be turned off programmatically.

        The corner checkbox used to expose this to the user; it never asked
        anything the pump could not decide on its own, so the door stays here
        for the CLI/tests and the visual-acceptance script and the widget is
        gone.
        """
        self._idle_stop = bool(enabled)
        if self._idle_stop:
            self.mark_dirty()
            return
        # Continuous drawing is still drawing, so the visibility gate applies here too:
        # a hidden viewport with the halt switched off would otherwise spin at the pump
        # interval into a widget nobody can see.  The request is not lost, because
        # showEvent runs mark_dirty when the tab comes back.
        if self._has_frame_source() and self.isVisible():
            self.overlay.set_idle(False)
            self._pump.start_pump()

    def idle_stop_enabled(self) -> bool:
        return self._idle_stop

    # ------------------------------------------------- selected-representation overlay
    def set_selection_highlight_enabled(self, enabled: bool) -> bool:
        """Ask every frame source to wash the selected representation, and report the answer.

        Render menu > Render Settings holds the one checkbox that reaches this door.  The value is
        recorded whether or not a renderer is mounted, because the menu is built before a session
        exists and a tick that vanished at the next load would read as a broken control; the
        replay happens in :meth:`_sync_selection_highlight` on the mount paths instead.

        Returns the state this tab now holds, which is what :meth:`MainWindow.render_menu_state`
        and the menu checkbox are kept in step with.  A source that has no such door is not an
        exception and not a silent refusal either: the tab still holds the flag, the frame stays
        exactly as drawn, and :meth:`selection_highlight_note` says who did not take it.
        """
        self._selection_highlight = bool(enabled)
        self._sync_selection_highlight()
        # The switch moves pixels when it works and moves none when it does not, and this tab
        # cannot tell the two apart from here -- so the frame is always asked for.  A tab with a
        # renderer that never heard of the door draws the same frame it drew before, which costs
        # one tick and keeps the report honest about which one it is.
        self.mark_dirty()
        return self._selection_highlight

    def selection_highlight_enabled(self) -> bool:
        """What this tab holds for the overlay, mounted source or not."""
        return self._selection_highlight

    def selection_highlight_note(self) -> str:
        """Which frame source took the overlay flag, or that nothing could; "" before an ask."""
        return self._highlight_note

    def selection_highlight_state(self) -> Dict[str, Any]:
        """The overlay's own report, or this tab's answer when no source publishes one.

        The renderer's ``selection_highlight_state`` is the only place that knows how many records
        the flag wrapped and how many matched a drawn row, so its four contract keys are handed
        over when it answers.  They are filtered to the scalars :meth:`MainWindow.snapshot` can
        serialise, because a report is worth nothing if it takes the JSON door down with it, and
        the keys the tab cannot see are never guessed at: an absent source reports zeros, which is
        the same "unstated is not stated" rule the status line follows (contract 10.71).
        """
        for holder in self._target_holders():
            reader = getattr(holder, "selection_highlight_state", None)
            if not callable(reader):
                continue
            try:
                report = reader()
            except Exception:  # pragma: no cover - a report that raised is no report
                continue
            if not isinstance(report, dict):
                continue
            out: Dict[str, Any] = {
                key: value for key, value in report.items()
                if isinstance(value, (bool, int, float, str)) or value is None}
            out.setdefault("enabled", self._selection_highlight)
            for key in ("records", "matched", "skipped"):
                out.setdefault(key, 0)
            return out
        return {"enabled": self._selection_highlight, "records": 0, "matched": 0,
                "skipped": 0, "note": self._highlight_note}

    def push_selection_highlight(self, nodes: Sequence[int]) -> None:
        """Hand the selected ids to the frame source, and ask for the frame that shows them.

        ``ViewerRenderer.set_debug_selection`` is the renderer's only carrier for the selected
        node ids -- the selection hull layer and this overlay both read it -- so the UI forwards
        through that one door instead of opening a second list that could disagree with it.  The
        ids are kept even while the overlay is off so the tick that switches it on mid-selection
        still has something to replay.

        Nothing here moves the draw set: an overlay is a second pass over rows the session
        already said to draw (ruling 10.42, see :meth:`MainWindow._on_outline_selection`).
        """
        self._highlight_selection = self._coerce_node_ids(nodes)
        if not self._selection_highlight:
            return
        self._push_selection_ids()
        self.mark_dirty()

    @staticmethod
    def _coerce_node_ids(nodes: Sequence[int]) -> List[int]:
        """The integer ids in ``nodes``, anything that is not one dropped.

        The renderer's own door drops them the same way, so filtering here keeps the two lists
        from disagreeing about a selection a caller spelled wrong.
        """
        kept: List[int] = []
        for value in nodes or ():
            try:
                kept.append(int(value))
            except (TypeError, ValueError):
                continue
        return kept

    def _push_selection_ids(self) -> None:
        """Hand the held ids to every source that carries a selection at all.

        ``set_debug_selection`` is the renderer's single carrier for the selected node ids, which
        the selection hull layer and this overlay both read, so the ids travel on their own door:
        an id change costs one call per source and no restatement of a flag nobody moved.  A
        source without the door is skipped, and one that raises is passed over -- the ids are a
        redraw request, not a switch this tab can lose a frame over, and the flag that made them
        worth sending is reported by :meth:`_sync_selection_highlight`.
        """
        if self._highlight_selection is None:
            return
        for holder in self._target_holders():
            feeder = getattr(holder, "set_debug_selection", None)
            if not callable(feeder):
                continue
            try:
                feeder(list(self._highlight_selection))
            except Exception:  # pragma: no cover - device dependent
                continue

    def _sync_selection_highlight(self) -> str:
        """Send the held flag, plus the held ids, to every source that has the door.

        :meth:`_target_holders` is the list this tab already uses for "who can be handed the
        frame": the injected renderer, the renderer the live session publishes, then the facade
        itself.  Every holder with the door is asked, because an injected source and the
        controller's own are not the same object in the integration path, and the one that draws
        is whichever the canvas route settled on.  A holder without the door is skipped.

        Returns the note the call left, which is the same string
        :meth:`selection_highlight_note` reports.
        """
        took: List[str] = []
        refused: List[str] = []
        for holder in self._target_holders():
            setter = getattr(holder, "set_selection_highlight", None)
            if not callable(setter):
                continue
            label = type(holder).__name__
            try:
                setter(bool(self._selection_highlight))
            except Exception as exc:  # pragma: no cover - device dependent
                refused.append("{0}: {1}: {2}".format(
                    label, type(exc).__name__, exc))
                continue
            took.append(label)
        if self._selection_highlight:
            # The flag only means something with ids under it, and a source that mounted while
            # the overlay was off has never been told either one.
            self._push_selection_ids()
        if refused:
            self._highlight_note = "; ".join(refused)
        elif took:
            self._highlight_note = ""
        elif self._selection_highlight:
            # The door is in the UI and nothing behind it answered: worth saying out loud,
            # because the alternative reading of a tick that changes no pixels is a broken
            # renderer.  This is the report, not an exception.
            self._highlight_note = ("no frame source offers set_selection_highlight; the "
                                    "overlay is held for the next one")
        else:
            self._highlight_note = ""
        return self._highlight_note

    def set_renderer(self, renderer: Any) -> None:
        self._renderer = renderer
        # The pipelined door belongs to the source, not to the canvas: a replacement renderer
        # restarts the frame counter the drain's freshness comparison reads, so the probe, the
        # held drain and the high-water mark are all dropped here (the route itself stands -- the
        # widget and its bitmap context did not change).
        self._pipe_capability = ((), None)
        self._pipe_drain = None
        self._pipe_refused = False
        self._shown_src_frame = -1
        # A source arriving is the moment the held flag gets the home it was waiting for, and a
        # source leaving is the moment it loses one: either way the tab re-states what it holds
        # instead of waiting for the next menu interaction.  The tick that came before an
        # integration layer handed a renderer over has to be visible in the first frame that
        # renderer draws, and :meth:`_sync_selection_highlight` is the only door that can say
        # which of the two happened.
        self._sync_selection_highlight()
        if renderer is None:
            self._pump.stop_pump()
            return
        width, height = self.physical_size()
        resize = getattr(renderer, "resize", None)
        if callable(resize) and width > 0 and height > 0:
            resize(int(width), int(height))
        if self._canvas is not None:
            self._bind_canvas()
        # A frame source arriving is the other half of a target being attached: the
        # canvas it draws into is owed the frame CONTRACT.md 10.20 asks for.
        self.request_base_frame("frame source set")

    def renderer(self) -> Any:
        return self._renderer

    def canvas(self) -> Optional[QWidget]:
        return self._canvas

    def canvas_error(self) -> str:
        return self._canvas_error

    def canvas_route(self) -> str:
        """How frames reach the widget, decided once per canvas.

        "" while undecided, then "attach" (a frame source took the widget), "wgpu"
        (``render_to_canvas`` through a context this tab configured), "bitmap" (the
        source's own pixel readback handed to the canvas) or "none" (nothing can
        present).  A test must fail on "" and on "none": both mean a black viewport.
        """
        return self._canvas_present

    def canvas_note(self) -> str:
        """Why a presentation route was refused, "" while nothing was refused."""
        return self._canvas_note

    def presented_frames(self) -> int:
        """Frames that reached the widget, over whichever route was chosen.

        The bitmap route counts its own ``set_bitmap`` pushes (:data:`_presented`).
        The "attach" and "wgpu" routes present as they draw -- ``render_to_canvas``
        hands rendercanvas a texture it presents once the draw handler returns -- so a
        frame the canvas accepted counts there (:data:`_presented_canvas`).  A tab whose
        route is "" or "none" has never shown a frame, whatever its frame counter says,
        which is exactly the black viewport defect this number exists to catch.
        """
        return self._presented + self._presented_canvas

    def presented_shape(self) -> List[int]:
        """Rows and columns of the last image pushed to the widget, [] before one."""
        return list(self._presented_shape)

    def frame_requests(self) -> int:
        """How many draws this tab asked of its frame source, accepted or refused."""
        return self._request_count

    def request_base_frame(self, reason: str = "",
                           rearm: bool = False) -> Dict[str, Any]:
        """Owe the current target one presented frame, and start going to get it.

        CONTRACT.md section 10.20 names two moments a viewport may not stay black: a
        target being attached and the last tab being closed.  Both are "the surface
        changed, show it" events, so each opens an obligation of exactly one presented
        frame.  :meth:`_idle_elapsed` honours that obligation, which is what the ruling
        asks for ("the idle detector may still stop *after* that one frame").

        An ask that is already open keeps its reason: the string reports the event that
        created the obligation, and Show/Resize/close events all land here, so restarting on
        every one of them would let a busy shell hold the pump open indefinitely.  Two cases
        do change it.  ``rearm`` is set when a *new* target is mounted, because the frame is
        owed to that widget rather than the surface it replaced.  And an ask that is sitting
        on a gate -- no frame source yet, or nothing on screen -- keeps its reason but gets a
        fresh window, since the budget it never spent belongs to the event that unblocked it.

        Nothing is invented here.  The frame can only come from the doors
        :meth:`_draw_once` already uses, so a session with an asset gets the gradient
        and the tree, and a session whose frame source refuses an empty scene ends up
        with :meth:`base_frame_state` naming the refusal -- a reported empty viewport,
        not a counted frame.
        """
        if self._disposed:
            return self.base_frame_state()
        if self._frame_debt and not self._debt_settled and not rearm:
            if not self._debt_gate:
                # Same obligation, same budget: the ask is already running.
                self.mark_dirty()
                return self.base_frame_state()
            # The gate that made this ask unspendable is gone (a renderer arrived, or the
            # tab is on screen now).  Keep the reason that created it, drop the stale gate
            # and start the window again: budgeting attempts the tab was never allowed to
            # make would retire an obligation the moment it became payable.
            self._debt_gate = ""
            self._debt_started = time.monotonic()
            self._debt_attempts = 0
            self._debt_hidden = 0.0
            self._debt_hidden_at = None if self.isVisible() else time.monotonic()
            self.mark_dirty()
            return self.base_frame_state()
        self._frame_debt = 1
        self._debt_attempts = 0
        self._debt_started = time.monotonic()
        self._debt_hidden = 0.0
        self._debt_hidden_at = None if self.isVisible() else time.monotonic()
        self._debt_reason = str(reason or "target attached")
        self._debt_settled = ""
        self._debt_note = ""
        if not self._has_frame_source():
            self._debt_gate = "no frame source is set yet"
        elif not self.isVisible():
            # CONTRACT.md 10.8: an off screen tab gets no GPU time.  The debt stays
            # open, and showEvent asks again once the surface exists.
            self._debt_gate = "the tab is not on screen"
        else:
            self._debt_gate = ""
        self.mark_dirty()
        return self.base_frame_state()

    def base_frame_state(self) -> Dict[str, Any]:
        """The CONTRACT.md 10.20 obligation this tab owes its target, as data.

        ``owed`` is 1 while a frame is still missing; ``settled`` says how the last one
        ended ("" while open, then "presented", "refused" or "unasked"); ``note`` carries
        the frame source's own reason when it never answered.  The counts on the right
        are lifetime totals, so a report can tell a viewport that always presented from
        one that quietly gave up at zero frames.
        """
        return {
            "owed": int(self._frame_debt),
            "reason": self._debt_reason,
            "attempts": int(self._debt_attempts),
            "gate": self._debt_gate,
            "settled": self._debt_settled,
            "note": self._debt_note,
            "requests": int(self._request_count),
            "presented": self.presented_frames(),
            "route": self._canvas_present,
            "settled_count": int(self._debts_presented),
            "unmet_count": int(self._debts_unmet),
        }

    def _settle_debt(self, outcome: str, note: str = "") -> None:
        """Close the one-frame obligation for the target this tab holds."""
        if not self._frame_debt:
            return
        self._frame_debt = 0
        self._debt_settled = str(outcome)
        self._debt_note = str(note or "")
        if outcome == "presented":
            self._debts_presented += 1
        else:
            self._debts_unmet += 1

    def _debt_open(self) -> bool:
        """True while the owed frame is still worth asking for.

        Bounded twice: :data:`FIRST_FRAME_ATTEMPTS` unanswered asks, or
        :data:`FIRST_FRAME_BUDGET_MS` of wall clock.  A tab nobody can feed must stop
        owing a frame instead of pumping forever, and the reason it stopped is recorded
        where a test and the acceptance report can read it.

        The clock is *visible* time.  :meth:`_on_tick` stops asking for a tab that is off screen
        (CONTRACT.md 10.8), so an obligation opened just before the user switched tabs spent its
        250 ms in a stack nobody looked at and settled as ``refused`` the moment it came back --
        the one moment the frame was actually owed.  :meth:`hideEvent` parks the span here and
        :meth:`showEvent` hands it back, so hiding the tab pauses the budget rather than burning
        it.
        """
        if not self._frame_debt:
            return False
        if self._debt_attempts >= FIRST_FRAME_ATTEMPTS:
            self._settle_debt("refused", "%d frame requests went unanswered: %s" % (
                self._debt_attempts, self._debt_refusal()))
            return False
        hidden = self._debt_hidden
        if self._debt_hidden_at is not None:
            hidden += (time.monotonic() - self._debt_hidden_at) * 1000.0
        elapsed = (time.monotonic() - self._debt_started) * 1000.0 - hidden
        if elapsed >= FIRST_FRAME_BUDGET_MS:
            self._settle_debt("refused", "the first frame was not produced within "
                                          "%.0f ms: %s" % (elapsed, self._debt_refusal()))
            return False
        return True

    def _debt_refusal(self) -> str:
        """The frame source's own reason the surface is still empty, "" if it gave none."""
        return (self._canvas_note or self._frame_error or self._idle_note
                or self._canvas_error or "the frame source produced no reply")

    def _note_presented(self, shape: Sequence[int]) -> None:
        """Record that a frame reached the widget, and settle the target's debt."""
        self._presented_canvas += 1
        self._presented_shape = [int(dim) for dim in tuple(shape or ())]
        self._settle_debt("presented", "")

    # ----------------------------------------------------------------- canvas
    def attach_canvas(self, widget: QWidget) -> QWidget:
        """Insert ``widget`` (a rendercanvas QRenderWidget or any QWidget)."""
        if widget is self._canvas:
            # Re-mounting the widget that is already there is still a "target is
            # attached" event for a canvas that has never been shown a frame, so the
            # CONTRACT.md 10.20 obligation is (re)opened instead of being swallowed.
            if not self.presented_frames():
                self.request_base_frame("canvas attached")
            return widget
        if self._canvas is not None:
            outgoing = self._canvas
            owned = self._canvas_owned
            self._canvas = None
            self._canvas_hooked = False
            self._canvas_bound = ""
            outgoing.removeEventFilter(self)
            self.host_layout.removeWidget(outgoing)
            # Replacing a canvas means the frame source still points at a texture
            # this widget is about to destroy, so release it first (section 9.2).
            self._release_targets()
            outgoing.close()
            outgoing.setParent(None)
            if owned:
                outgoing.deleteLater()
        if self.placeholder is not None:
            self.host_layout.removeWidget(self.placeholder)
            self.placeholder.setParent(None)
            self.placeholder = None
        self._canvas = widget
        # A new widget has no context taken from it yet, so the presentation
        # route has to be decided again (and the old bitmap context dropped).
        self._reset_present_route()
        # Whatever the retired widget was showing dies with it, so the export door of last
        # resort has nothing honest to write from this frame on; :meth:`_blit_bitmap` refills
        # it on the next bitmap push.
        self._drop_held_picture()
        self._presented = 0
        self._presented_canvas = 0
        self._presented_shape = []
        # An injected canvas stays the caller's responsibility; only
        # ensure_render_canvas() marks a canvas as owned.
        self._canvas_owned = False
        widget.setParent(self.host)
        self.host_layout.addWidget(widget)
        widget.installEventFilter(self)
        self._bind_canvas()
        # A canvas being mounted is the other half of a frame source being present: the bind
        # above may have just handed this widget to the controller's renderer, which has never
        # heard the overlay flag.  Stating it here is what makes a tick survive a canvas swap.
        self._sync_selection_highlight()
        self.overlay.attach_to(self.host)
        self._layout_corner()
        width, height = self.physical_size()
        resize = getattr(self._renderer, "resize", None)
        if callable(resize) and width > 0 and height > 0:
            resize(int(width), int(height))
        # The canvas is mounted and routed, so it is now owed its one frame.  This is the
        # one event that restarts an outstanding ask: the obligation belongs to the widget
        # that is on screen now, not to the surface that was replaced.
        self.request_base_frame("canvas attached", rearm=True)
        return widget

    def _reset_present_route(self) -> None:
        """Forget how frames reached this canvas so far, and why that stopped.

        :data:`_canvas_note` is the answer to "how do frames get presented *now*", so a
        route that is about to be worked out again has to drop the explanation it collected
        for the old one.  Without this a retired attempt (a blit asked for before the frame
        source had pixels to hand back) keeps reporting "bitmap presentation stopped" while
        the bitmap route is in fact drawing frames, which makes the snapshot contradict
        itself.
        """
        self._canvas_present = ""
        self._canvas_note = ""
        self._bitmap_context = None
        self._canvas_wgpu_dead = False
        self._canvas_bitmap_dead = False
        self._blit_frame = -1
        self._readback_memo = None
        # The pipelined door's records go with the route that produced them: a replacement frame
        # source restarts the renderer frame counter, and a held high-water mark from the old one
        # would make the new door's frames look stale to the drain comparison.
        self._pipe_capability = ((), None)
        self._pipe_drain = None
        self._pipe_refused = False
        self._shown_src_frame = -1
        # The image the widget is showing is deliberately *not* dropped here.  Swapping a frame
        # source (``set_renderer``, ``set_controller``, a re-bind) retires the route that made
        # these bytes, but the canvas goes on painting them until a newer frame replaces them, so
        # an export asked in that window still has the picture on screen to hand back.  Clearing
        # it here is what made ``capture_png`` cost the frame over a source change -- against the
        # delivery rule -- so it happens only where the widget itself goes away
        # (:meth:`attach_canvas`, :meth:`dispose`).

    def _drop_held_picture(self) -> None:
        """Forget the image this tab last pushed, because the widget holding it is going away."""
        self._presented_array = None
        self._presented_frame = -1

    def _bind_canvas(self) -> None:
        """Hand the canvas to whichever frame source can present to it.

        The injected renderer wins over the controller, and both are probed for the
        two widget taking names.  Only ``attach_canvas``/``set_canvas`` are tried:
        dev2's ``attach_target`` takes a *texture view*, so handing it a widget would
        be a bug, and the UI never builds a view of its own.  When nothing takes the
        widget, :meth:`_ensure_canvas_route` decides how the frames get there instead;
        a canvas nobody bound and nothing routes to is the black viewport bug, which
        is why the choice is recorded in :meth:`snapshot`.
        """
        canvas = self._canvas
        if canvas is None:
            return
        self._canvas_bound = ""
        self._reset_present_route()
        width, height = self.physical_size()
        # ``_target_holders`` also yields the renderer the controller publishes, which
        # is the only object here that knows how to take a canvas widget.
        for holder in self._target_holders():
            for name in ("attach_canvas", "set_canvas"):
                binder = getattr(holder, name, None)
                if not callable(binder):
                    continue
                # dev2's canvas entry point takes the widget plus the size it is
                # drawing at; an older or simpler one takes the widget alone.  Both
                # spellings are tried before the name is given up on.
                for args in ((canvas,), (canvas, int(width), int(height))):
                    try:
                        binder(*args)
                    except TypeError:
                        continue
                    except Exception as exc:  # pragma: no cover - renderer specific
                        # A refused attachment is reported, not fatal: the draw
                        # handler installed below still produces real frames.
                        self._canvas_note = "{0}.{1} refused the canvas: {2}: {3}".format(
                            type(holder).__name__, name, type(exc).__name__, exc)
                        break
                    self._canvas_bound = "{0}.{1}".format(type(holder).__name__, name)
                    break
                if self._canvas_bound:
                    break
            if self._canvas_bound:
                break
        if self._canvas_bound:
            # The frame source took the widget, so it owns presentation.
            self._canvas_present = "attach"
            self._hook_draw_handler()
            return
        self._ensure_canvas_route()

    def _canvas_device(self) -> Any:
        """The wgpu device a frame source draws with, if it publishes one.

        Configuring a canvas context needs exactly that object, and CONTRACT.md
        section 10.2 keeps GPU ownership inside the renderer, so this only asks the
        published objects for a ``device``/``get_device`` accessor.  The UI never
        reaches into a private attribute and never asks wgpu for a device of its
        own: when nothing publishes one, the canvas cannot take a wgpu context and
        :meth:`_ensure_canvas_route` records that as the reason.
        """
        for holder in self._target_holders():
            device = facade_value(holder, ("device", "get_device"))
            if device is not None and callable(getattr(device, "create_texture", None)):
                return device
        return None

    def _configure_canvas_context(self, holder: Any) -> bool:
        """Configure the canvas wgpu context with the frame source's device.

        ``ViewerRenderer.render_to_canvas`` requires an already configured context,
        and the context belongs to the widget this tab owns, so configuring it here
        is the missing wiring.  Any refusal is recorded and returns False: a canvas
        that will not take a context is a presentation limitation, not a render
        failure, and must never stop the pump.
        """
        canvas = self._canvas
        getter = getattr(canvas, "get_wgpu_context", None)
        device = self._canvas_device()
        if not callable(getter) or device is None:
            if device is None:
                self._canvas_note = (
                    "canvas wgpu presentation needs a device and no frame source "
                    "publishes one (renderer exposes no device accessor)")
            return False
        try:
            context = getter()
        except Exception as exc:
            self._canvas_note = "canvas offers no wgpu context: {0}: {1}".format(
                type(exc).__name__, exc)
            return False
        if context is None:
            self._canvas_note = "canvas returned no wgpu context"
            return False
        try:
            if context.get_configuration() is not None:
                return True
        except Exception:  # pragma: no cover - context implementation detail
            pass
        formats: List[str] = []
        sample = getattr(holder, "sample_format", None)
        if isinstance(sample, str) and sample:
            formats.append(sample)
        try:
            adapter = getattr(device, "adapter", None)
            preferred = context.get_preferred_format(adapter) if adapter else None
            if isinstance(preferred, str) and preferred:
                formats.append(preferred)
        except Exception:  # pragma: no cover - canvas capability detail
            pass
        formats.append("rgba8unorm")
        tried: List[str] = []
        for fmt in formats:
            if fmt in tried:
                continue
            tried.append(fmt)
            try:
                # No sample count is configured here on purpose.  The canvas target
                # stays single sampled and the renderer resolves its 4x pass into it,
                # which is the only shape wgpu accepts for a resolve target; measured
                # on this machine, a bitmap-present canvas hands out its "present"
                # texture (sample_count 1, usage RENDER_ATTACHMENT|COPY_SRC) and that
                # view works as a resolve target with exactly the usage asked for
                # below.  rendercanvas' ``configure`` takes no sampleCount argument.
                context.configure(device=device, format=fmt,
                                  usage="RENDER_ATTACHMENT", alpha_mode="opaque")
            except Exception as exc:
                self._canvas_note = "canvas context refused {0}: {1}: {2}".format(
                    fmt, type(exc).__name__, exc)
                continue
            try:
                if context.get_configuration() is not None:
                    return True
            except Exception:  # pragma: no cover - context implementation detail
                continue
        return False

    def _ensure_canvas_route(self) -> str:
        """Decide once how frames reach the mounted widget, and say why not.

        Routes, best first: a frame source that took the widget (handled by
        :meth:`_bind_canvas`), ``render_to_canvas`` through a canvas context
        configured with a published device (``wgpu``), and the canvas' bitmap context
        fed by :meth:`_readback_array` (``bitmap``).  The decision is made once per
        canvas because rendercanvas accepts exactly one context per widget: asking a
        canvas for its wgpu context when nothing publishes a device would lock out the
        bitmap route and leave a black widget for the rest of the session.  A route a
        canvas refused earlier (:data:`_canvas_wgpu_dead`,
        :data:`_canvas_bitmap_dead`) is skipped rather than retried every frame.

        On Windows the third route is the only reachable one, and it is worth recording
        why so the first two are not re-probed from scratch: :meth:`ensure_render_canvas`
        builds the widget with ``present_method="bitmap"``, so a ``BitmapContext`` exists
        before this method ever runs, and ``get_wgpu_context`` then refuses with
        ``Cannot get context for 'WgpuContext': a context of type 'BitmapContext' is
        already set``.  Publishing a device on the frame source does not change the
        outcome -- measured 2026-12-29 by adding a read-only ``device`` accessor to
        ``ViewerRenderer``: ``_canvas_device`` answered with the device, the wgpu branch
        ran, the context request raised, ``_canvas_wgpu_dead`` latched, and the route
        stayed ``bitmap``.  The accessor was reverted for not earning its place.  So the
        synchronous ``read_pixels`` on the bitmap route is the price of the platform
        ruling in :meth:`ensure_render_canvas`, not of a missing seam, and any attempt to
        buy it back has to start by changing that ruling.
        """
        if self._canvas is None or self._canvas_present:
            return self._canvas_present
        holder = self._draw_target()
        if (holder is not None and not self._canvas_wgpu_dead
                and self._canvas_device() is not None):
            if self._configure_canvas_context(holder) and self._hook_draw_handler():
                self._canvas_note = ""
                self._canvas_present = "wgpu"
                return self._canvas_present
            # A surface that will not configure, or a canvas that will not take the
            # draw handler, is out for this widget: fall through to the bitmap route
            # instead of declaring the canvas unfeedable.
            self._canvas_wgpu_dead = True
        if not self._canvas_bitmap_dead:
            canvas = self._canvas
            getter = getattr(canvas, "get_bitmap_context", None)
            if callable(getter):
                try:
                    context = getter()
                except Exception as exc:
                    if not self._canvas_note:
                        self._canvas_note = "canvas bitmap context refused: {0}: {1}".format(
                            type(exc).__name__, exc)
                    self._canvas_bitmap_dead = True
                    self._canvas_present = "none"
                    return self._canvas_present
                if context is not None and callable(getattr(context, "set_bitmap", None)):
                    self._bitmap_context = context
                    self._canvas_present = "bitmap"
                    return self._canvas_present
                if not self._canvas_note:
                    self._canvas_note = "canvas bitmap context offers no set_bitmap"
                self._canvas_bitmap_dead = True
        if not self._canvas_note:
            self._canvas_note = ("no frame source can present to this canvas: it takes "
                                 "no widget, publishes no device for a wgpu context "
                                 "and offers no bitmap context")
        self._canvas_present = "none"
        return self._canvas_present

    def _readback_array(self, reuse: bool = True, converge: bool = True) -> Any:
        """Pixels the frame source read back from the frame it just drew.

        Readback belongs to the frame source, never to this tab: the documented
        renderer name for it is ``read_pixels`` (``atreeviewer/render/offscreen.py``
        builds its images with the same call), and an injected test renderer may
        spell it ``readback`` or ``get_pixels``.  The reply has to be a 2D uint8
        image, which is what ``BitmapContext.set_bitmap`` takes; anything else means
        there is nothing to present.  The controller is probed last so a controller
        that ever publishes pixels directly is used without touching the renderer.

        One frame is downloaded once: the answer is memoized against the frame counter, so a
        second reader inside the same tick (the blit and a capture, say) reuses the array
        instead of asking the source for a second texture download of the same frame.  A new
        frame number is the only thing that invalidates it, and :meth:`_reset_present_route`
        drops it because the route that produced the held array is gone.  ``reuse=False`` is
        for a caller that has just drawn a frame this tab does not count (an export): reusing
        the held array there could hand back the frame before that one.

        ``converge`` is handed to the frame source as :data:`CONVERGE_KWARG` when its readback
        declares that keyword.  ``True`` -- the default, and the whole behaviour of a source that
        does not know the word -- lets the source draw the frames an accumulating picture still
        wants before it copies, which is what a screenshot or a test needs and what a presentation
        must not pay for.  A declined read is deliberately not memoized here: the array describes a
        history that is still filling, and the next tick's read has to come from the device.  The
        source memoizes its own read against the frame, so a declined read that lands twice in one
        frame costs nothing extra anyway.
        """
        memo = self._readback_memo
        if reuse and converge and memo is not None and memo[0] == self._frame_count:
            return memo[1]
        for holder in self._target_holders():
            array = self._readback_of(holder, converge)
            shape = getattr(array, "shape", None)
            if array is None or shape is None or len(shape) < 2:
                continue
            if str(getattr(array, "dtype", "")) not in ("uint8", "ubyte"):
                continue
            if reuse and converge:
                self._readback_memo = (self._frame_count, array)
            return array
        return None

    def _readback_of(self, holder: Any, converge: bool) -> Any:
        """Ask one holder for its pixels, declining the inline catch-up when it can.

        ``(holder, honored)`` memoizes the signature test: a source that takes the keyword is
        called with it, and one that does not -- a stand-in with ``readback()``, a controller that
        has not grown the door -- is called exactly as it always was and the miss is counted so the
        shortfall reaches :meth:`arp_convergence_state` instead of hiding in a silently slow window.
        A call that raises with the keyword is retried without it, because a source that rejects
        the word at runtime must not cost the window its picture.  A declined read also marks the
        frame in :attr:`_arp_blit_declined`, which is how :meth:`_pump_arp_convergence` learns
        that the countdown it is about to read was left standing by this tab's own paint.
        """
        if converge:
            return facade_value(holder, ("read_pixels", "readback", "get_pixels"))
        door = getattr(holder, "read_pixels", None)
        if callable(door) and self._converge_honored(holder, door):
            try:
                array = door(**{CONVERGE_KWARG: False})
                self._arp_readbacks_declined += 1
                self._arp_blit_declined = True
                return array
            except TypeError:
                pass
            except Exception:
                return None
        self._arp_readbacks_inline += 1
        return facade_value(holder, ("read_pixels", "readback", "get_pixels"))

    def _converge_honored(self, holder: Any, door: Any) -> bool:
        """Whether ``holder``'s ``read_pixels`` takes :data:`CONVERGE_KWARG`. Same rule as
        :meth:`_evidence_kwargs`: asked once per holder, by signature, never sent blind.
        """
        cached_holder, cached_value = self._converge_capability
        if cached_holder is holder:
            return bool(cached_value)
        supported = False
        try:
            supported = CONVERGE_KWARG in inspect.signature(door).parameters
        except (TypeError, ValueError):
            supported = False
        self._converge_capability = (holder, supported)
        return supported

    def _pipeline_door(self) -> Any:
        """The frame source's non-blocking presentation read, or ``None`` if it has no such door.

        Asked once per frame-source list, by the same signature rule as
        :meth:`_converge_honored`: a source must offer *both* ``read_pixels_pipelined`` (taking
        the ``converge`` keyword) and its settlement half ``drain_readback``, because taking the
        one-frame latency without the drain would strand the newest frame of a stopping pump in a
        staging buffer.  A stand-in renderer, an offscreen facade and a controller that forwards
        neither name all fall through to ``None``, which is the claim that this tab presents
        synchronously exactly as it always did.
        """
        holders = tuple(self._target_holders())
        if self._pipe_refused:
            return None
        cached_holders, cached_door = self._pipe_capability
        if cached_holders == holders and all(a is b for a, b in zip(cached_holders, holders)):
            return cached_door
        door: Any = None
        for holder in holders:
            candidate = getattr(holder, "read_pixels_pipelined", None)
            drain = getattr(holder, "drain_readback", None)
            if not callable(candidate) or not callable(drain):
                continue
            try:
                supported = CONVERGE_KWARG in inspect.signature(candidate).parameters
            except (TypeError, ValueError):
                continue
            if supported:
                door = candidate
                self._pipe_drain = drain
                break
        self._pipe_capability = (holders, door)
        return door

    def _presentation_array(self) -> Any:
        """Bytes to hand the widget this tick, preferring the pipelined door.

        The pipelined route is the live presentation's only read: it harvests the copy the last
        tick issued (one frame behind the draw, the price the platform ruling accepts in place of
        a swapchain), discloses the declined catch-up exactly as the synchronous decline did, and
        immediately re-issues the copy for this tick's frame.  ``None`` from this method means
        "nothing to deliver yet, keep the bitmap the widget is holding" on that route -- which is
        normal on the first ticks and must not be mistaken for a refused readback; the synchronous
        route's ``None`` still means the source publishes no pixels at all, and :meth:`_blit_bitmap`
        retires the route on that one, the ruling ``ee7a730`` put back.
        """
        if self._pipeline_door() is not None:
            try:
                pair = self._pipe_capability[1](**{CONVERGE_KWARG: False})
            except TypeError:
                self._pipe_refused = True
                self._pipe_capability = ((), None)
                self._pipe_drain = None
            except Exception:
                return None
            else:
                array = self._checked_pair(pair)
                if array is not None:
                    self._arp_readbacks_declined += 1
                    self._arp_blit_declined = True
                return array
            return None
        return self._readback_array(converge=False)

    def _checked_pair(self, pair: Any) -> Any:
        """The array of a ``read_pixels_pipelined`` reply, or ``None`` if it is not one to push.

        A pair is ``(uint8 array of at least two dims, renderer frame number)``; the frame travels
        with the bytes because "which frame is this" stops being answerable from the tab's own
        counter once the presentation runs one encode behind the draw.  Anything else (``None``,
        a wrong dtype, a non-integer frame) is treated as nothing-to-deliver, never as a dead
        route: the door is allowed to be empty, and the widget keeps its held bitmap.

        A frame number not newer than the last pushed one also answers ``None``: the door hands
        back its newest delivered pair on every call, including the ticks that harvested nothing,
        and pushing the identical picture twice is the one presentation rule this route must keep
        with the *source's* counter, since the tab's own moves on every drawn frame.
        """
        if not isinstance(pair, (tuple, list)) or len(pair) != 2:
            return None
        array, src_frame = pair
        shape = getattr(array, "shape", None)
        if array is None or shape is None or len(shape) < 2:
            return None
        if str(getattr(array, "dtype", "")) not in ("uint8", "ubyte"):
            return None
        try:
            frame = int(src_frame)
        except (TypeError, ValueError):
            return None
        if frame <= self._shown_src_frame:
            return None
        self._shown_src_frame = frame
        return array

    def _drain_pipelined_readback(self) -> None:
        """Pay the one blocking wait on the tick that has no successor, and push what it lands.

        Called from :meth:`_on_pump_state` when the pump stops, by whichever route stopped it
        (idle halt, error, renderer swap, a hidden tab).  If the last harvest the door delivered
        is already the newest completed copy the drain returns nothing newer and no second push
        happens; if the final tick's copy was still in flight, the drain waits for it once and
        the settled frame -- the one an idle camera or an export needs -- reaches the widget
        instead of staying in a staging buffer.  A raise here is swallowed by design: a failed
        wait leaves the previous picture on screen, which is what the renderer's own contract for
        the door says a drain failure is for.
        """
        if self._disposed or self._canvas is None:
            return
        if self._canvas_present != "bitmap" or self._bitmap_context is None:
            return
        if self._pipeline_door() is None or self._frame_count == 0:
            return
        try:
            pair = self._pipe_drain()
        except Exception:
            return
        array = self._checked_pair(pair)
        if array is None:
            # Nothing newer completed -- the last blit had already harvested the newest copy,
            # or the source never got one out.  The held picture stands.
            return
        self._push_bitmap(array)

    def _push_bitmap(self, array: Any) -> bool:
        """Hand ``array`` to the bitmap context and book the presentation.  True if it landed.

        The bookkeeping tail of :meth:`_blit_bitmap`, lifted out so the pump-stop drain makes the
        same records as a live blit: the held picture for :meth:`capture_png`, the shape a test
        reads apart from a stub, the CONTRACT.md 10.20 settlement.  A refused push kills the
        bitmap route exactly as during a live blit would -- if ``set_bitmap`` cannot take the
        bytes now it cannot take them next frame either.
        """
        canvas = self._canvas
        context = self._bitmap_context
        try:
            context.set_bitmap(array)
        except Exception as exc:
            if not self._canvas_note:
                self._canvas_note = ("canvas bitmap presentation refused: {0}: {1}"
                                     .format(type(exc).__name__, exc))
            self._bitmap_context = None
            self._canvas_bitmap_dead = True
            self._canvas_present = "none"
            return False
        self._blit_frame = self._frame_count
        self._presented += 1
        self._presented_shape = [int(dim) for dim in tuple(getattr(array, "shape", ()))]
        # The bytes the widget is showing, remembered by reference for :meth:`capture_png`.
        # No copy: the readback owns them, and the frame number the pipelined door carried is
        # what names them -- on that route the tab's counter is one frame ahead of the picture.
        self._presented_array = array
        self._presented_frame = self._frame_count
        # A bitmap push is a frame that reached the widget, so it discharges the
        # CONTRACT.md 10.20 obligation just as a canvas presented frame does.
        self._settle_debt("presented", "")
        repaint = getattr(canvas, "update", None)
        if callable(repaint):
            try:
                repaint()
            except Exception:  # pragma: no cover - Qt detail
                pass
        return True

    def _blit_bitmap(self) -> None:
        """Feed the last drawn frame to the canvas' bitmap context.

        Cheap by construction: a route that turns out to be unusable is retired with
        a recorded reason instead of being retried, and one frame is never pushed
        twice, so the pump and a canvas draw handler cannot double the readback cost.

        The read declines the renderer's inline convergence catch-up
        (:meth:`_readback_array` with ``converge=False``).  This presentation is the one caller
        that has a pump and is using it: :meth:`_pump_arp_convergence` asks for the frames the
        accumulation still wants at the pump's own rate, so catching up here as well drew the same
        frames a second time inside the paint -- 31 of them inside the one readback, 32 accumulation
        frames per frame on screen.  Measured on the shipped window with
        ``tools/window_frame_time.py --arp on --arm mesh --seconds 6``, on the acceptance framing
        (the 146 leaf nodes of the tier D cherry tree, mesh rows only) at 1280x720 logical, which is
        2240x1124 device pixels on this box's 1.75 ratio (and 1280x642 at ratio 1.0 -- see
        :meth:`physical_size` for why the window is bigger than the target the GPU ceiling is
        certified on): that is the whole of "the window is laggy and the HUD says otherwise", 307 ms
        between presented frames with the inline catch-up against 26 to 28 ms with the pump, on a
        card other lanes were sharing at the time.  A picture read short
        of its history is not silently half-accumulated either:
        the renderer counts the decline in ``stats()["arp"]["readback_unconverged"]`` and writes a
        line to the ``arp`` note lane, and this tab reports its own side in
        :meth:`arp_convergence_state`.

        On a frame source that offers it, the read is the *pipelined* door
        (:meth:`~atreeviewer.render.renderer.ViewerRenderer.read_pixels_pipelined`): the copy is
        issued on this tick and harvested on the next, so ``map_sync``'s wait (2.109 ms median,
        4.095 ms worst at the window's own 1280x642 extent, inside the 19.58 ms tick the same run
        measured) moves into the gap between ticks instead of sitting on the presentation path, and
        what lands on the widget is one frame behind the draw -- the latency a swapchain would have
        bought for free and the platform ruling closed.  The pair carries the renderer frame number
        it was copied from, the route's emptiness is a hold rather than a death (:meth:`_presentation_array`),
        and :meth:`_drain_pipelined_readback` pays the one blocking wait when the pump stops so an
        idle camera never settles one accumulation short.  Sources without both doors keep the
        synchronous path above untouched.
        """
        canvas = self._canvas
        if canvas is None or self._disposed:
            return
        if self._canvas_present != "bitmap":
            return
        if self._frame_count == 0:
            # Nothing has been drawn, so whatever the source can read back is not a
            # frame this tab produced.  Pushing it would show an image the frame counter
            # denies and -- worse -- discharge the CONTRACT.md 10.20 obligation with a
            # frame that was never made.
            return
        context = self._bitmap_context
        if self._blit_frame == self._frame_count:
            return
        pipelined = self._pipeline_door() is not None
        array = self._presentation_array() if context is not None else None
        if pipelined and array is None:
            # The pipelined door had nothing harvested this tick -- the first ticks before any
            # copy completes, a copy still walking the queue, or the newest pair already on
            # screen.  That is the route working as designed, not a refused readback: the widget
            # keeps the bitmap it holds, the copy for this frame is now issued, and the stop
            # drain covers the last one.  The tick counts as asked either way -- the guard moves
            # so the tail of :meth:`_draw` cannot issue a second copy of this frame -- and only
            # the *synchronous* route's ``None`` means "this source publishes no pixels", which
            # is the one that retires the route.
            self._blit_frame = self._frame_count
            return
        if context is None or array is None:
            if not self._canvas_note:
                self._canvas_note = ("bitmap presentation stopped: the frame source "
                                     "publishes no uint8 pixel readback")
            self._bitmap_context = None
            self._canvas_bitmap_dead = True
            self._canvas_present = "none"
            return
        self._push_bitmap(array)

    def _draw_target(self) -> Any:
        """The object that can draw into this canvas, renderer before controller.

        The controller-owned renderer counts as a renderer here: CONTRACT.md section
        10.2 keeps the ``ViewerRenderer`` behind its documented ``renderer`` accessor,
        and only that object offers ``render_to_canvas``.  Skipping it drops the tab to
        the controller's ``render(width, height)``, which draws into an internal target
        and presents nothing, so the widget stayed black while the frame counter rose.
        """
        for holder in self._target_holders():
            if callable(getattr(holder, "render_to_canvas", None)):
                return holder
        return None

    def _hook_draw_handler(self) -> bool:
        """Install :meth:`_present_frame` as the canvas draw handler."""
        canvas = self._canvas
        request_draw = getattr(canvas, "request_draw", None)
        holder = self._draw_target()
        if canvas is None or holder is None or not callable(request_draw):
            self._canvas_hooked = False
            return False
        try:
            request_draw(self._present_frame)
        except Exception as exc:  # pragma: no cover - canvas implementation detail
            self._canvas_hooked = False
            self._canvas_error = "canvas draw handler refused: {0}: {1}".format(
                type(exc).__name__, exc)
            return False
        self._canvas_hooked = True
        return True

    def ensure_render_canvas(self, present_method: str = "bitmap") -> Optional[QWidget]:
        """Create a rendercanvas Qt canvas lazily.

        ``present_method`` defaults to ``bitmap`` because direct-to-surface wgpu
        presentation does not composite on Windows.  Returns ``None`` and records
        :meth:`canvas_error` when rendercanvas is unavailable, so the tab still
        works headless.
        """
        if self._canvas is not None:
            return self._canvas
        try:
            import PySide6.QtWidgets  # noqa: F401 - forces toolkit selection
            from rendercanvas.qt import QRenderWidget
        except Exception as exc:  # pragma: no cover - depends on install
            self._canvas_error = "{0}: {1}".format(type(exc).__name__, exc)
            return None
        try:
            widget = QRenderWidget(self.host, present_method=present_method,
                                   update_mode="ondemand", max_fps=60.0)
        except Exception as exc:  # pragma: no cover - GPU/driver dependent
            self._canvas_error = "{0}: {1}".format(type(exc).__name__, exc)
            return None
        self.attach_canvas(widget)
        # We created this one, so we are responsible for tearing it down.
        self._canvas_owned = True
        return widget

    # ------------------------------------------------------------- rendering
    def set_render_items(self, items: Sequence[Tuple[int, int, str]]) -> List[Any]:
        """Accept the outliner's ``(node, representation, kind)`` triples."""
        self._items = [tuple(item) for item in items]
        self.overlay.set_item_count(len(self._items))
        self._items_dirty = True
        self.mark_dirty()
        return self._items

    def render_items(self) -> List[Any]:
        return list(self._items)

    def mark_dirty(self, arp_ask: bool = False) -> None:
        """Request frames again (interaction, selection or channel change).

        ``arp_ask`` separates the pump's own re-arm from a request that came from a person or from
        an edit.  The two have to be told apart because the accumulation service is capped at
        :data:`ARP_CONVERGENCE_ASKS` *asks per run*: counting the pump's re-arms against a run that
        never ends (a long drag) used to spend the whole budget mid-drag and leave a camera that
        stopped moving with a permanently unfilled history.  A non-pump request is the start of a
        new run, so it resets the counter.
        """
        if self._disposed:
            return
        self._needs_render = True
        self._last_activity = time.monotonic()
        if not arp_ask:
            self._arp_convergence_frames = 0
        if self._has_frame_source() and self.isVisible():
            # The request stands either way, only the pump is gated: a hidden tab has
            # no surface to show a frame, so it must not spend GPU time making one.
            # The dirty flags survive, and :meth:`showEvent` (or a host Resize/Show in
            # eventFilter) calls this method again when the tab is on screen.
            self.overlay.set_idle(False)
            self._pump.start_pump()

    def request_material_sync(self) -> None:
        """Ask for the material table to be re-read before the next frame.

        The canvas aware route draws through ``render_to_canvas`` on the controller's own
        renderer, which never passes the controller's per-frame material push, and the
        library that binds the parameters caches its answer by content.  So an edited
        material needs one explicit hand-off, and only one: the flag is raised here and
        cleared by :meth:`_push_materials_once` in the frame that honours it, which is what
        makes ten drags between two frames cost one push at the pump's own rate rather than
        one per value or none until the next interaction.
        """
        if self._disposed:
            return
        self._materials_stale = True
        self.mark_dirty()

    def material_sync_count(self) -> int:
        """How many table hand-offs a frame actually carried, so the merge is measurable."""
        return int(self._material_syncs)

    def _push_materials_once(self) -> None:
        """Spend the standing material request, if there is one and the door exists."""
        if not self._materials_stale:
            return
        self._materials_stale = False
        if self._facade is None:
            return
        reply = facade_call(self._facade, ("sync_materials",))
        # An injected renderer has no table to hand over and a controller that draws the
        # frames itself already pushes them; only a reply saying the rows landed counts.
        if isinstance(reply, dict) and reply.get("pushed"):
            self._material_syncs += 1

    def _has_frame_source(self) -> bool:
        """A renderer, or a controller that can be asked for frames."""
        return self._renderer is not None or self._facade is not None

    # ------------------------------------------------------- renderer warm-up
    def _renderer_warming(self) -> bool:
        """True while the controller is still building the renderer it draws with.

        The answer is the frame source's own report, read through an optional facade
        door (:data:`atreeviewer.ui.facade.WARMUP_STATE_METHODS`).  A tab with an
        injected renderer never asks, because nothing is being built; a controller
        without the door is hunted once and then costs a tick a plain ``False``, so a
        session that cannot delegate stays on the path it has always used.
        """
        if self._renderer is not None or self._facade is None:
            return False
        cached, reader = self._warm_probe
        if cached is not self._facade:
            reader = warmup_state_reader(self._facade)
            self._warm_probe = (self._facade, reader)
        if reader is None:
            return False
        try:
            return warmup_is_running(reader())
        except Exception:  # pragma: no cover - a report that raised is no report
            return False

    def _hold_for_renderer(self) -> bool:
        """Park one tick while asking for a frame would block this thread; True if parked.

        Building a renderer is the one part of producing a frame that cannot be paid in
        milliseconds: ``wgpu`` parses its native header lazily and then asks the driver
        for an adapter and a device, which measures a couple of seconds of unbroken
        Python CPU on this machine and lives entirely inside a third-party library.  A
        window that pays it inline appears and then answers nothing for the length of the
        parse -- the freeze this gate exists to remove.  ``atreeviewer.app`` starts the
        work on the controller's worker thread; this is the other half of that deal, and
        without it the pump would simply be the thread that waits on the lock instead.

        Parking keeps the CONTRACT.md 10.20 obligation open but unspent, which is what the
        gate field already records: the asks were never made, so the bounded budget of
        :data:`FIRST_FRAME_ATTEMPTS` and :data:`FIRST_FRAME_BUDGET_MS` must not run down on
        them.  Nothing spends the window during a park -- a parked tick returns before the
        budget is looked at -- and the tick that finds the renderer there opens it again
        from zero.  A slow driver therefore delays the first frame instead of settling the
        obligation as "refused" while the UI thread was doing nothing but waiting.
        """
        if not self._renderer_warming():
            if not self._warm_holding:
                return False
            self._warm_holding = False
            self._idle_note = self._empty_session_note()
            if self._frame_debt:
                self._debt_gate = ""
                self._debt_started = time.monotonic()
                self._debt_attempts = 0
            return False
        self._warm_holding = True
        # The wait is work and not an idle pump, so it is announced through the same door
        # every other "ask me again" uses: the dirty flag, the idle clock and the overlay's
        # ACTIVE line all move with the reason the tab is not drawing.
        self.mark_dirty()
        self._idle_note = status_text.RENDERER_WARMING
        if self._frame_debt:
            # Only the gate is written here.  The budget window belongs to the tick that
            # is allowed to spend it -- the one below that finds the renderer there.
            self._debt_gate = status_text.RENDERER_WARM_GATE
        return True

    def _on_tick(self) -> None:
        if self._disposed:
            # A queued tick that lands during teardown has no pump to stop: dispose has
            # already released it and its QTimer may be a deleted C++ object by now.
            return
        if not self._has_frame_source():
            self._pump.stop_pump()
            return
        if not self.isVisible():
            # The pump can also outlive the widget becoming hidden (tab switch, window
            # minimized): stop it here rather than keep drawing into nothing.
            self._pump.stop_pump()
            return
        self._tick_body()

    def _tick_body(self) -> None:
        """One pump tick, with the visibility gate already passed or bypassed."""
        if self._hold_for_renderer():
            # Nothing is drawn while the frame source is still building its renderer, so
            # the flight waits with the pump instead of burning keyframes into a blank
            # target.
            return
        if self._flight is not None:
            # Ask the camera to move first: the frame drawn below is the keyframe, and
            # drawing the pose the flight left behind would show one step late.
            self._advance_flight()
        if (self._needs_render or self._items_dirty or self._camera_dirty()
                or not self._idle_stop or self._frame_debt):
            # Requirement 4.4: turning the idle stop off means keep rendering, not
            # "render the one frame that is pending and then sit on a live pump".
            # An unmet CONTRACT.md 10.20 obligation is a reason to draw by itself: a
            # target that has never been shown a frame is asked again even when nothing
            # else is dirty.
            self._draw()
        # The ask is reaped on the tick that runs out of budget, not lazily the next time
        # the idle window closes: the outcome of the request is what a test and the
        # acceptance report read, so it has to be recorded by the pump that made the ask.
        waiting = self._debt_open()
        if self._idle_elapsed() and not waiting:
            # The idle detector is allowed to stop -- just not while the frame the target
            # is owed is still inside its bounded budget of asks.  _debt_open settles an
            # expired ask with a recorded reason, so this halts either way.
            self._pump.stop_pump()

    def _draw(self) -> None:
        if self._disposed or not self._has_frame_source():
            return
        if self._canvas is not None and not self._canvas_present:
            # Retrying is the point: the controller builds its ViewerRenderer on the
            # first frame, so when the canvas was mounted there was nothing yet that
            # could present to it.  Without this second look the tab keeps drawing into
            # an internal target and a real window shows a black widget while its frame
            # counter climbs.
            self._ensure_canvas_route()
        if self._canvas_hooked and self._present_now():
            return
        width, height = self.physical_size()
        ms, error = self._draw_once(int(width), int(height))
        self._apply_frame(ms, error)
        if self._canvas is not None and not self._canvas_present:
            # A frame has just been drawn, which is the moment the controller builds
            # its ViewerRenderer.  Deciding the route here rather than only at mount
            # time is what lets an untouched window show the tree instead of staying
            # black while the frame counter climbs.
            self._ensure_canvas_route()
        if self._canvas_present == "bitmap" and self._blit_frame != self._frame_count:
            # :meth:`_apply_frame` already fed this frame to the context on the way out of the
            # draw, so this call only re-entered a method whose own guard returned it: nothing was
            # ever pushed twice, and the live drag's 252 entries across 126 frames were 126 pushes
            # and 126 early returns.  What this branch *is* for is the frame whose route was only
            # decided just above -- there ``_apply_frame`` declined to blit because no route was
            # settled yet, and this is the one ask that presents that frame.  The test is
            # :meth:`_blit_bitmap`'s own, lifted to the call site so the pump stops asking twice per
            # frame and the counters say what they mean (CONTRACT.md 10.32; gated in
            # tests/test_ui_docks.py by TestInteractiveFrameEvidence, which counts one door
            # call and one GPU readback per frame -- the presented-counter twin retired with
            # the process suite in round 9).
            self._blit_bitmap()

    def _present_now(self) -> bool:
        """Have the canvas draw and present right now; True if a frame landed.

        ``request_draw()`` only schedules, so it cannot be used to prove a frame
        here; ``force_draw()`` is rendercanvas' documented synchronous path and
        runs the handler this tab installed.  When it is unavailable (a plain
        widget was injected, or the platform refuses a sync present) the caller
        falls back to drawing through the renderer directly.
        """
        canvas = self._canvas
        force = getattr(canvas, "force_draw", None)
        if not callable(force):
            return False
        before = self._frame_count
        try:
            force()
        except Exception as exc:  # pragma: no cover - platform dependent
            self._canvas_hooked = False
            self._canvas_error = "canvas present failed: {0}: {1}".format(
                type(exc).__name__, exc)
            return False
        return self._frame_count > before

    def _present_frame(self) -> float:
        """Draw handler registered on the canvas: one frame, timing recorded.

        The disposal guard is not decoration.  ``dispose`` drops the handler, but a callback the
        canvas already scheduled still lands here, and asking a released device to draw into a
        released texture is the abort CONTRACT.md section 9.2 says cannot be caught from Python --
        an uncaught C++ abort takes the whole process, not just the tab.
        """
        if self._disposed:
            return 0.0
        width, height = self.physical_size()
        ms, error = self._draw_once(int(width), int(height))
        return self._apply_frame(ms, error)

    def _apply_frame(self, ms: float,
                     error: Optional[Exception]) -> float:
        """Bookkeeping shared by every way a frame can be produced.

        The tail of this method is where a frame stops being a render call and becomes a picture
        on screen: the note emit, the HUD, the presentation, the ask for the next accumulation
        frame.  All of it is inside the clock this method keeps (:meth:`presented_frame_ms`),
        because the whole of the complaint this answers is that a person watching a laggy window
        was being shown the milliseconds of one encode.
        """
        tail_started = time.perf_counter()
        if error is not None:
            if status_text.is_not_loaded(error):
                # "There is nothing to draw yet" is a state, not a failure: it belongs in the
                # neutral note, and neither ``frame_error`` nor ``render_failed`` may carry it,
                # because every reader of those -- the window, the overlay, the tests, the
                # acceptance report -- means "the renderer broke" when it sees them.  The pump
                # keeps running: an asset can arrive at any moment and the first frame after it
                # has to be drawn without anybody re-arming the tab.
                self._idle_note = self._not_loaded_note(error)
                self._frame_error = ""
                self._canvas_error = ""
                self._reported_error = ""
                return 0.0
            self._idle_note = ""
            self._frame_error = status_text.render_failure(error)
            self._canvas_error = self._frame_error
            self._pump.stop_pump()
            if self._frame_error != self._reported_error:
                self._reported_error = self._frame_error
                self.render_failed.emit(self._frame_error)
            return 0.0
        self._frame_error = ""
        # Requirement 1's discoverability outlives CONTRACT.md 10.22: an empty session now
        # *renders* (the 4.3 gradient), so the refusal that used to carry the "no asset loaded"
        # sentence no longer arrives, and the viewport would go silent about how to get content
        # into it.  The sentence is therefore read from the session state below, never from an
        # error path, and a frame drawn from real content clears it.
        self._idle_note = self._empty_session_note()
        # A frame that drew is proof the canvas path works, so whatever made an earlier
        # attempt fail is history.  ``MainWindow.last_error`` reads this field, so
        # keeping it set would report a failure the user can see is not happening.
        self._canvas_error = ""
        self._frame_count += 1
        self._last_ms = ms
        # The note set is what a frame was substituted from, and it changes when a
        # material loads, a range moves past the near plane or the overlay fills up --
        # none of which the window otherwise refreshes for.  One emit per change, so a
        # steady scene does not reprint the same line every tick.
        self._publish_frame_notes()
        self._items_dirty = False
        self._needs_render = False
        self._consume_camera_dirty()
        # The two clocks the card carries are written after the frame has been *delivered*, not
        # before: ``RENDER`` used to be fed here from :meth:`last_frame_ms` -- the wall clock of
        # one encode -- and the download and the bitmap push that made the frame cost what it cost
        # happened underneath that line, so an ARP window could spend 325 ms producing a frame
        # while that row printed 9 ms.  Both figures are window measurements from
        # ``tools/window_frame_time.py --arp on --arm mesh --inline-converge`` on the acceptance
        # framing -- the 146 leaf nodes of the tier D cherry tree, mesh rows only -- the first being
        # this clock and the second the encode bracket of the same run.
        # ``FRAME_TEXT_FORMAT`` fixes the row's width, so the number may change and
        # the card may not; the pixel baseline masks this row and compares the controls under it.
        self.overlay.set_channel(self._channel)
        self.overlay.set_idle(False)
        self._last_activity = time.monotonic()
        # dev4's capability lists come out of the renderer, which the controller
        # only builds when it draws its first frame.  Reading the switch surface
        # again after that first frame is what lets the Render menu show the
        # backends and debug layers that exist instead of claiming none do.
        if self._frame_count == 1:
            before = self.controls.values()
            self._refresh_switches()
            if self.controls.values() != before:
                self.capabilities_changed.emit(self.switch_state())
        if self._canvas is not None and self._canvas_present in ("attach", "wgpu"):
            # The canvas accepted the frame, and rendercanvas presents the texture a
            # draw handler filled, so this draw is the presentation evidence: counting
            # it is what lets a test tell "frames were drawn" from "the widget was fed".
            width, height = self.physical_size()
            self._note_presented((int(height), int(width)))
        self._arp_blit_declined = False
        self._blit_bitmap()
        self._pump_arp_convergence()
        # The pump's own disclosure (this paint read the picture short; the history is now
        # full) is written by the read and the countdown below it, both of which happen after
        # the frame reply was snapshotted, so the lane this tab publishes can only be re-read
        # here.  Done on the ticks that moved a line, never per frame.
        if self._arp_notes_stale:
            self._arp_notes_stale = False
            self._publish_frame_notes()
        # What the frame cost this tab to put it on the screen: the source's own encode plus
        # everything below did with it.  Measured, not summed from guesses -- ``ms`` is the reply the
        # frame door gave, and the tail is this method from the note emit onwards.
        self._presented_ms = float(ms) + (time.perf_counter() - tail_started) * 1000.0
        # The second clock goes to the card too, but not to its painted line: the row is what
        # fixes the card's width, and the pixel baseline compares the controls under it.  So
        # the wait reaches the tooltip, ``status_text`` and ``snapshot`` and leaves the pixels
        # where the archive has them.
        self.overlay.set_gpu_wait_ms(self.last_gpu_wait_ms())
        self.overlay.set_frame_ms(self.presented_frame_ms())
        return ms

    def _publish_frame_notes(self) -> None:
        """Emit :meth:`frame_notes` if, and only if, the lane actually changed.

        Two callers per frame, for two different moments in it: :meth:`_apply_frame` asks once
        before the presentation, so a frame that never reaches the widget still announces what
        it was substituted from, and once more at the tail on the ticks where the accumulation
        disclosure moved the lane.  The comparison is a list identity check against what was
        last announced, so a steady scene costs nothing and a status bar never sees the same
        set of lines twice.
        """
        lines = self.frame_notes()
        if lines == self._reported_notes:
            return
        self._reported_notes = lines
        self.fidelity_notes_changed.emit(list(lines))

    def _arp_frames_wanted(self) -> int:
        """Frames the side pipeline still owes, from the first holder that answers.

        SPEC.md section 7.2 makes ``convergence_frames_needed`` an *optional* door, so it is
        read with ``getattr`` and a holder that has no such name is not asked -- an ordinary
        renderer, a controller that does not forward, and a stand-in double all end up here
        returning nothing rather than erroring.  The same holder list the canvas release path
        uses is walked so the controller-owned renderer (CONTRACT.md 10.2, the normal case) is
        reached even when this tab was handed no renderer of its own.  A reply that is not a
        positive whole number means "nothing owed": the pump is never held open on a value the
        tab cannot trust.
        """
        for holder in self._target_holders():
            door = getattr(holder, "convergence_frames_needed", None)
            if not callable(door):
                continue
            try:
                wanted = int(door())
            except Exception:  # pragma: no cover - defensive
                continue
            if wanted > 0:
                return wanted
        return 0

    def _pump_arp_convergence(self) -> None:
        """Keep asking for frames while an accumulation is still filling, within a cap.

        Called at the end of :meth:`_apply_frame` -- that is, only for a frame that actually
        drew -- and it only ever *re-arms* the existing request path through
        :meth:`mark_dirty`, so :meth:`_idle_elapsed`, the 10.20 first-frame debt and the
        ordinary stop condition are read and decided exactly as before.  With ARP off the
        renderer's own door answers 0 and this returns without touching a single flag.

        This is now the only route by which an ARP history fills in a live window: the
        presentation read (see :meth:`_blit_bitmap`) declines the renderer's inline catch-up, so
        one accumulation frame is bought per pump tick.  That is what the counter below has to be
        readable against, and it exposed a bookkeeping bug worth naming: :data:`ARP_CONVERGENCE_ASKS`
        used to be a *lifetime* budget for all but the run that ended in history-full, because
        ``_arp_convergence_frames`` was cleared only when ``wanted`` reached zero while pending.  A
        drag longer than the cap therefore saturated the counter, and every later stop was silent --
        after the cap, a settled camera was never filled, because the ordinary idle halt arrived
        first and the tab no longer asked.  The counter is now the asks spent *since the last
        person-caused frame request* (:meth:`mark_dirty`, which the pump's own re-arm does not
        reset), so a drag costs the cap once, a release starts a fresh allowance, and a pipeline
        that never converges still cannot keep a window spinning.

        This is also where the tab's own disclosure lives.  A paint that declined the catch-up
        left a short picture on screen, and the renderer's sentence for that fact is written into
        the frame lane after the controller copied it, so no window would ever show it: the tick
        that reads a nonzero countdown after a declined read pins :attr:`_arp_read_note` instead,
        and the tick that finds the history full clears it, both of them marking the lane stale so
        :meth:`_apply_frame` announces the change in the same tick that made it true.
        """
        wanted = self._arp_frames_wanted()
        if wanted > 0:
            if self._arp_blit_declined and not self._arp_read_note:
                # Pinned once per run, at the worst shortfall it sees: the countdown only ever
                # comes down from here, and a line that changed every tick would be a status bar
                # counting down rather than a statement about the picture.
                self._arp_read_note = (
                    "arp paint read this picture short: up to %d frame(s) still to accumulate"
                    % int(wanted))
                self._arp_run_short_wanted = int(wanted)
                self._arp_notes_stale = True
        elif self._arp_read_note:
            self._arp_read_note = ""
            self._arp_run_short_wanted = 0
            self._arp_notes_stale = True
        if wanted <= 0:
            if self._arp_convergence_frames:
                self._arp_convergence_note = (
                    "arp history filled after %d kept-alive frames"
                    % self._arp_convergence_frames)
                self._arp_convergence_settled_at = int(self._frame_count)
            self._arp_convergence_frames = 0
            self._arp_convergence_pending = False
            return
        if self._arp_convergence_frames >= ARP_CONVERGENCE_ASKS:
            if self._arp_convergence_pending:
                self._arp_convergence_stops += 1
                self._arp_convergence_note = (
                    "arp still wanted %d frames after %d asks, so the idle halt stands"
                    % (wanted, self._arp_convergence_frames))
                self._arp_convergence_pending = False
            return
        self._arp_convergence_frames += 1
        self._arp_convergence_pending = True
        self._arp_convergence_last_wanted = int(wanted)
        self.mark_dirty(arp_ask=True)

    def arp_convergence_state(self) -> Dict[str, Any]:
        """What the accumulation pump did, so a panel and a test can read it.

        ``pending`` is the live answer to "is the tab still asking for frames for ARP";
        ``frames`` counts the re-arms of the current run, ``stops`` how many runs hit the cap,
        and ``note`` is the single ASCII line that says which of the two happened last.

        The five keys and their json-safety are pinned by ``tests/test_ui_warmup.py``, so the
        numbers the readback decline added are reported by :meth:`arp_pump_state`, next to these
        and never inside them.
        """
        return {
            "pending": bool(self._arp_convergence_pending),
            "frames": int(self._arp_convergence_frames),
            "stops": int(self._arp_convergence_stops),
            "limit": int(ARP_CONVERGENCE_ASKS),
            "note": str(self._arp_convergence_note),
        }

    def arp_pump_state(self) -> Dict[str, Any]:
        """The readback decline's own counters, beside :meth:`arp_convergence_state`.

        ``needed`` is the accumulation countdown as it stands (``0`` once the history is full) and
        ``settled_at`` the :meth:`frame_count` of the frame that filled it, so "how many ticks did a
        still camera take" is a number a reader takes off the tab instead of reconstructing from a
        log.  ``declined`` and ``inline`` are the two halves of the presentation read: blits that
        told the renderer not to catch up, and blits whose frame source has no such door and so
        still pays for the whole history inside the paint.  ``short_wanted`` and ``read_note`` are
        the disclosure of the shortfall: the countdown the run was pinned at, and the one ASCII
        line the window is showing (or stopped showing) for it -- non-empty exactly while a picture
        this tab presented is waiting on the accumulation.  Kept out of
        :meth:`arp_convergence_state` because that shape is pinned elsewhere and is what the ARP
        panel reads.
        """
        return {
            "needed": int(self._arp_frames_wanted()),
            "settled_at": int(self._arp_convergence_settled_at),
            "declined": int(self._arp_readbacks_declined),
            "inline": int(self._arp_readbacks_inline),
            "asked": int(self._arp_convergence_frames),
            "last_wanted": int(self._arp_convergence_last_wanted),
            "short_wanted": int(self._arp_run_short_wanted),
            "read_note": str(self._arp_read_note),
        }

    def _evidence_kwargs(self, holder: Any, wanted: bool) -> Dict[str, bool]:
        """``{EVIDENCE_KWARG: wanted}`` if ``holder``'s door declares it, else ``{}``.

        The keyword is asked for by signature, never sent blind.
        :func:`atreeviewer.ui.facade.facade_attempt` exists to try several documented names,
        so it swallows a ``TypeError``: a controller that does not know ``pixel_evidence``
        yet would answer the blind call by *skipping* ``render_to_target`` and falling to
        ``render`` -- a different frame path, chosen because of a keyword nobody honored
        (CONTRACT.md 10.23 forbids exactly that kind of quiet route change).  An unprobed
        door therefore gets today's call, and the pump gets the evidence-off call as soon as
        the controller declares the name.

        The answer is memoized per holder because ``inspect.signature`` costs microseconds
        and this is on the frame path.  The holder itself is part of the memo so a replaced
        controller cannot inherit the previous one's capability.
        """
        cached_facade, cached_value = self._evidence_capability
        if cached_facade is holder:
            return {EVIDENCE_KWARG: bool(wanted)} if cached_value else {}
        supported = False
        door = getattr(holder, "render_to_target", None)
        if callable(door):
            try:
                parameters = inspect.signature(door).parameters
            except (TypeError, ValueError):
                # A callable Python cannot describe: treat it as not knowing the keyword,
                # which is the choice that keeps the frame path on the documented door.
                parameters = {}
            supported = any(
                key.name == EVIDENCE_KWARG or key.kind is inspect.Parameter.VAR_KEYWORD
                for key in parameters.values())
        self._evidence_capability = (holder, supported)
        return {EVIDENCE_KWARG: bool(wanted)} if supported else {}

    def _draw_once(self, width: int, height: int) -> Tuple[float, Optional[Exception]]:
        """Produce exactly one frame and read its timing, and its evidence if it has any.

        One ask per call, and one entry into the controller's frame door per frame: the
        CONTRACT.md 10.20 obligation is discharged by a presented frame, so a refusal has to
        be counted as an attempt and not as a frame, and a second ask would buy a second GPU
        submit for a frame the widget never showed.  The controller ask carries
        ``pixel_evidence=False`` when the door declares that keyword (10.32: an interactive
        frame is presented, not measured), so the pump never pays for a pixel report it does
        not use; :meth:`last_pixels` is the one place evidence is asked for.

        Order matters.  A canvas routed to ``wgpu`` (this tab configured its context)
        or to ``attach`` (a frame source took the widget) is drawn through
        ``render_to_canvas``: dev2's documented draw handler presents through the
        canvas, which is what keeps the last image visible when the pump stops.  Any
        other route draws through the frame source's own target (``render()`` for an
        injected renderer, ``render_to_target``/``render`` for the controller) and the
        result reaches the widget by the route :meth:`_ensure_canvas_route` picked.
        ``render_to_view`` is deliberately not tried: it takes a texture view, and the
        UI never builds a GPU resource of its own.

        Every reply is read through :func:`frame_ms` and :func:`frame_pixels`:
        CONTRACT.md sections 4 and 10.2 make the frame reply a dict carrying ``ms``
        and ``pixels``, while a test double returns the number alone.  A reply
        without a usable ``ms`` is a missing frame path, not a zero millisecond
        frame, so it is reported instead of being counted.
        """
        canvas = self._canvas
        # A material edit is a change to what the next frame is made of, so it is spent
        # here, at the one place every route produces a frame, and not per value written.
        self._push_materials_once()
        # One entry, one ask: the CONTRACT.md 10.20 obligation is discharged by a
        # presented frame, so a refusal has to be counted as an attempt and not as a
        # frame.
        self._request_count += 1
        if self._frame_debt:
            self._debt_attempts += 1
        if canvas is not None and self._canvas_present in ("wgpu", "attach"):
            holder = self._draw_target()
            if holder is not None:
                try:
                    return self._record_frame(holder.render_to_canvas(canvas),
                                              "render_to_canvas", holder)
                except Exception as exc:
                    # A canvas that stops taking frames is a presentation problem, not
                    # a failed render: drop the route for good, draw through the frame
                    # source below and let :meth:`_ensure_canvas_route` fall back to the
                    # bitmap context, so a real render failure stays the only reported
                    # failure and the refusal is not repeated every tick.
                    self._canvas_note = "render_to_canvas refused: {0}: {1}".format(
                        type(exc).__name__, exc)
                    self._canvas_present = ""
                    self._canvas_wgpu_dead = True
                    self._canvas_hooked = False
        renderer = self._renderer
        if renderer is not None:
            render = getattr(renderer, "render", None)
            if not callable(render):
                return 0.0, RuntimeError("renderer exposes no render()")
            try:
                return self._record_frame(render(), "render", renderer)
            except Exception as exc:
                return 0.0, exc
        if self._facade is not None:
            # ``facade_value`` cannot tell these two apart -- both come back ``None`` -- and
            # only one of them is a failure: a controller with no asset loaded refuses the
            # draw command, a controller with no draw command at all is broken.  Asking the
            # same names through :func:`facade_attempt` keeps the refusal, which is what the
            # neutral status line is built from.
            reply, refusal = facade_attempt(
                self._facade, ("render_to_target",), int(width), int(height),
                **self._evidence_kwargs(self._facade, False))
            if reply is not None:
                return self._record_frame(reply, "render_to_target", self._facade)
            nothing_loaded = status_text.is_not_loaded(refusal)
            if not nothing_loaded:
                reply, second = facade_attempt(self._facade, ("render",),
                                               int(width), int(height))
                if reply is not None:
                    return self._record_frame(reply, "render", self._facade)
                refusal = refusal or second
                nothing_loaded = status_text.is_not_loaded(refusal)
            if nothing_loaded or self._asset_state() is False:
                # Nothing to draw yet -- no asset in hand, or a decode still running -- which
                # is a state, not a failure (CONTRACT.md section 5's loading state).  The
                # structural check is what keeps the wording honest when dev4 rephrases a
                # refusal; a refusal cannot be the only evidence, because the frame path can
                # also fail for a session that has everything loaded.
                return 0.0, status_text.NothingLoaded(refusal)
            if refusal:
                # The asset is loaded and a frame door exists, so whatever that door said is
                # the failure.  Dropping it and reporting "no render path" instead would
                # describe a missing feature where the driver named a real one.
                return 0.0, status_text.FrameRefused(refusal)
            # The controller answered neither name with an asset in hand: that is a missing
            # frame path, which must be reported instead of counting a frame.
            return 0.0, RuntimeError(status_text.NO_RENDER_PATH)
        return 0.0, RuntimeError("no renderer and no controller")

    def _load_in_flight(self) -> bool:
        """True while the frame source reports a background load that has not landed.

        The answer is the session's own readiness report, read through the documented optional
        door :data:`atreeviewer.ui.facade.ASYNC_PENDING_MEMBERS` -- the same door
        :meth:`MainWindow._poll_load` collects on, so the tab asks the question the window is
        already asking rather than keeping a second copy of the answer.  An injected renderer, a
        facade without the door and a report that raised all answer ``False``, which leaves the
        empty-viewport sentence exactly what it was before a worker could be running: the offer to
        load a file.
        """
        if self._facade is None:
            return False
        try:
            return bool(async_load_pending(self._facade).get("running"))
        except Exception:  # pragma: no cover - a report that raised is no report
            return False

    def _not_loaded_note(self, error: Exception) -> str:
        """The neutral line for a draw that found nothing to show, with the wait asked first.

        :func:`status_text.not_loaded_note` reads the refusal sentence, which is the frame
        source's wording: it spells the wait as a wait when the caller names the running decode
        and as an empty session when it only says nothing is loaded.  Both are honest claims about
        that sentence and neither is a claim about the session, so the session is asked directly:
        a load the controller still reports running is a wait whatever its refusal text says,
        because telling a user to open the file they are already waiting for is exactly what
        :data:`status_text.ASSET_LOADING` exists to avoid.
        """
        if self._load_in_flight():
            return status_text.ASSET_LOADING
        return status_text.not_loaded_note(error)

    def _empty_session_note(self) -> str:
        """:data:`status_text.NO_ASSET_HINT` while the session holds nothing, else ``""``.

        CONTRACT.md 10.22 made an empty session a rendered state, which removed the only thing
        that used to write requirement 1's hint: the not-loaded refusal in :meth:`_apply_frame`.
        The hint therefore comes from the session, and it is asked in the order the two answers
        are most specific:

        * the ``asset`` field of the frame reply that produced this frame -- dev4's half of
          10.22 -- which is ``None`` with no resource in hand, the loaded path once there is
          one, and ``""`` for a session holding generated content that has no file behind it.
          Only ``None`` means "nothing to show", so an unnamed asset does not re-raise the hint;
        * :meth:`_asset_state`, the documented facade query, for a frame source that does not
          answer with ``asset`` at all (an injected renderer, a canvas draw handler returning a
          bare number).  ``None`` there means the facade does not say, which is deliberately not
          folded into "empty": a viewport must not tell a user to load a file when the answer is
          simply unknown.

        Nothing to show is two different states, and the offer differs between them, so a third
        question is asked once the session is known to be empty: :meth:`_load_in_flight`.  A
        session with a worker running is empty *temporarily*, and
        :data:`status_text.ASSET_LOADING` is the sentence written for that state; a session with
        no load running is the one the file offer is for.  The order matters for honesty in both
        directions: the in-flight check runs only after emptiness is established, so a load that
        lands content cannot be reported as a wait, and a wait is not read from the reply's
        ``asset`` field alone because a frame drawn from nothing is exactly what 10.22 asks for.

        No error text is read here, and nothing is suppressed to make the line appear: the
        failure fields stay exactly as :meth:`_apply_frame` left them.
        """
        reply = self._last_frame if isinstance(self._last_frame, dict) else {}
        if "asset" in reply:
            empty = reply.get("asset") is None
        else:
            empty = self._asset_state() is False
        if not empty:
            return ""
        return (status_text.ASSET_LOADING if self._load_in_flight()
                else status_text.NO_ASSET_HINT)

    def _asset_state(self) -> Optional[bool]:
        """``True`` loaded, ``False`` nothing to draw, ``None`` the facade does not say.

        :attr:`ViewerFacade.loaded_path` is the documented accessor for this, and the node
        count is the fallback for a facade that publishes content but no path.  ``None`` is
        deliberately not folded into ``False``: an unknown state must keep reporting a real
        frame failure rather than hiding one.  The reads go through :func:`facade_probe`
        rather than :func:`facade_value` because this is a question about emptiness: a value
        helper that drops ``""`` and ``[]`` as "no answer" cannot tell an empty session from
        a facade that never reports, and the difference is the whole status line.
        """
        facade = self._facade
        if facade is None:
            return None
        for name in ("loaded_path", "resource_path", "asset_path"):
            answered, value = facade_probe(facade, name)
            if not answered:
                continue
            if value is None:
                return False
            if isinstance(value, str):
                return bool(value.strip())
            return bool(value)
        for name in ("node_ids", "nodes", "node_count"):
            answered, value = facade_probe(facade, name)
            if not answered:
                continue
            if value is None:
                return False
            if isinstance(value, (list, tuple)):
                return bool(value)
            if isinstance(value, int):
                return value > 0
            return None
        return None

    def _record_frame(self, result: Any, source: str = "",
                      holder: Any = None) -> Tuple[float, Optional[Exception]]:
        """Normalize one frame reply into ``(ms, error)``, keeping its evidence.

        The reply is whatever the entry point returned: CONTRACT.md section 4 gives a
        dict carrying ``ms`` and ``pixels``, and a canvas draw returns the CPU
        milliseconds alone.  With a bare number there is no pixel block to keep, so
        the drawer's own documented ``stats`` report is asked for it instead: that is
        the renderer's readback evidence, and the UI never samples a texture itself.
        """
        if result is None:
            return 0.0, RuntimeError("no frame reply")
        ms = frame_ms(result)
        self._last_frame = result if isinstance(result, dict) else {"ms": ms}
        pixels = frame_pixels(result)
        if not pixels and holder is not None and not isinstance(result, dict):
            # A bare number is a canvas draw, which carries no block by contract, so the
            # drawer's own stats report is asked for it.  A dict without one is the opposite
            # case: that is the frame door answering CONTRACT.md 10.32's evidence-off request,
            # and chasing it through ``stats()`` would put a whole controller status report --
            # backends, camera, metrics, counters -- on every tick of the pump.
            stats = facade_value(holder, ("stats", "render_stats"))
            pixels = frame_pixels(stats)
        self._last_pixels = pixels
        if ms < 0.0:
            return 0.0, RuntimeError("frame reply carries no ms")
        self._frame_source = source
        return ms, None

    def frame_source(self) -> str:
        """Which documented entry point produced the last frame, "" before one."""
        return self._frame_source

    def _camera_dirty(self) -> bool:
        value = getattr(self._camera, "dirty", None)
        return bool(value) if value is not None else False

    def _consume_camera_dirty(self) -> None:
        consume = getattr(self._camera, "consume_dirty", None)
        if callable(consume):
            consume()
            return
        if getattr(self._camera, "dirty", None) is not None:
            try:
                self._camera.dirty = False
            except Exception:  # pragma: no cover - read only property
                pass

    def _idle_elapsed(self) -> bool:
        # With the stop switched off (requirement 4.4, and whenever a menu forces
        # continuous rendering) the pump simply never gives up the frame budget.
        if not self._idle_stop:
            return False
        return (time.monotonic() - self._last_activity) * 1000.0 >= self._idle_ms

    # ------------------------------------------------------------- reporting
    def last_frame_ms(self) -> float:
        # Nothing has been drawn yet: report zero rather than whatever the
        # renderer's internal counter is seeded with.
        if self._frame_count == 0:
            return 0.0
        reader = getattr(self._renderer, "last_frame_ms", None)
        if self._renderer is not None and callable(reader):
            try:
                return float(reader())
            except Exception:  # pragma: no cover - defensive
                return self._last_ms
        # CONTRACT.md section 10.2 lets the controller report the CPU milliseconds
        # of the last frame it produced; when it does, that number is the source.
        reported = facade_value(self._facade, ("last_frame_ms",))
        if isinstance(reported, (int, float)):
            return float(reported)
        return self._last_ms

    def presented_frame_ms(self) -> float:
        """Wall clock milliseconds this tab spent producing the frame that is on screen.

        :meth:`last_frame_ms` answers a different and narrower question: what the frame door said
        the encode cost.  For an ARP-off frame the two are nearly the same number and nobody has
        ever complained.  For an ARP frame they are not, and the gap is the complaint -- the
        download of a picture that is still accumulating, the bitmap push, the note emit and the
        re-arm of the next accumulation frame all happen *after* the render call returns, and until
        the readback learned to decline the catch-up they cost more than the render did.

        So the HUD prints this one.  It is measured by :meth:`_apply_frame` (the source's own reply
        plus everything the tab did with it), not added up from per-stage figures, and it carries no
        GPU completion time: a frame nobody blocked on is not waited for here either.
        ``snapshot()`` keeps both numbers, and :meth:`last_frame_ms` keeps its meaning, because
        ``tools/visual_acceptance.py`` samples that one as the cost of a render call.
        """
        if self._frame_count == 0:
            return 0.0
        return float(self._presented_ms)

    def last_gpu_wait_ms(self) -> Optional[float]:
        """Device milliseconds for the last frame, or ``None`` when nothing waited.

        The sibling of :meth:`last_frame_ms` and deliberately not the same question: that one
        is the wall clock of the render call, this one is how long the submitted work took the
        device, read from the completion sentinel the frame's own encoder ends with.  The
        sources are the same three, in the same order -- the renderer, the reply of the last
        frame, the facade -- and the first of them that answers wins.

        ``None`` is a real answer and the common one: the pump paints with ``pixel_evidence``
        off, and a frame nobody blocked on has no device number (contract 9.5 keeps that apart
        from "the GPU was instant", which is what a ``0.0`` here would claim).
        """
        if self._frame_count == 0:
            return None
        waiter = getattr(self._renderer, "last_gpu_wait_ms", None)
        if self._renderer is not None and callable(waiter):
            try:
                value = waiter()
            except Exception:  # pragma: no cover - defensive
                value = None
            if isinstance(value, (int, float)):
                return float(value)
        value = frame_gpu_wait_ms(self._last_frame)
        if value is not None:
            return value
        reported = facade_value(self._facade, ("last_gpu_wait_ms",))
        return None if not isinstance(reported, (int, float)) else float(reported)

    def last_frame(self) -> Dict[str, Any]:
        """The normalized reply of the last frame (``{}`` before the first)."""
        return dict(self._last_frame)

    def frame_notes(self) -> List[str]:
        """The renderer's fidelity notes for the last frame, one line each.

        A note is how the render layer says "this frame is a substitution": a draw given
        row 0 of a table, a voxel range the compute pass declined to clip, a texture bound
        at a fraction of its stored size, an overlay list cut at its ceiling.  Each of them
        still leaves a picture, so none of them is an error and none of them reaches
        :meth:`frame_error` -- which is exactly why they need their own way to the user.
        Prefixed with the lane that wrote it, because "3 materials" from the table and "3
        ranges" from the raster mean different things.
        Last comes the tab's own line, when this picture was presented by a paint that declined
        the renderer's catch-up: the renderer writes that disclosure into the lane of the frame
        it is read from, which is a lane the controller snapshotted before the read happened, so
        the sentence a window can show is the tab's (the renderer's own line stays in
        ``fidelity_notes()["arp"]`` for a caller that polls it after the read).
        """
        reply = self._last_frame if isinstance(self._last_frame, dict) else {}
        grouped = reply.get("renderer_notes")
        lines: List[str] = []
        if isinstance(grouped, dict):
            for source in sorted(grouped):
                notes = grouped.get(source)
                if not isinstance(notes, (list, tuple)):
                    continue
                for note in notes:
                    lines.append("%s: %s" % (source, status_text.one_line(note)))
        elif isinstance(grouped, (list, tuple)):
            lines.extend(status_text.one_line(note) for note in grouped)
        for note in reply.get("geometry_notes") or ():
            text = status_text.one_line(note)
            if text and text not in lines:
                lines.append("geometry: %s" % text)
        pinned = status_text.one_line(self.color_mode_note)
        if pinned and pinned not in lines:
            lines.append(pinned)
        read = status_text.one_line(self._arp_read_note)
        if read and read not in lines:
            lines.append(read)
        return lines

    def last_pixels(self) -> Dict[str, Any]:
        """Pixel evidence for the last frame, ``{}`` when nothing can report any.

        Two shapes exist.  A controller frame reply carries the measured ``pixels``
        block CONTRACT.md section 10.2 documents, and that is what :meth:`_record_frame`
        keeps.  A canvas draw returns the CPU milliseconds alone, so when the stored
        reply has no block the tab asks the controller's documented frame path once,
        lazily, and keeps what it measures.  Reading back on every tick would stall the
        pump for a full texture download, and the UI never samples a texture itself:
        the numbers come from the controller, which owns the measurement.

        This is the tab's only forced-evidence entry, so it is also the only caller that
        asks for it: the frame door gets ``pixel_evidence=True`` when it declares the
        keyword (CONTRACT.md 10.32 splits the pump, which presents, from the reporter, which
        measures).  A report that wants the pixels of an interactive frame asks here.
        """
        if self._last_pixels:
            return dict(self._last_pixels)
        if self._facade is None or self._frame_count == 0 or self._disposed:
            return {}
        width, height = self.physical_size()
        reply, _ = facade_attempt(
            self._facade, ("render_to_target",), int(width), int(height),
            **self._evidence_kwargs(self._facade, True))
        if reply is None:
            reply, _ = facade_attempt(self._facade, ("render",), int(width), int(height))
        pixels = frame_pixels(reply)
        if pixels:
            self._last_pixels = pixels
        return dict(pixels)

    def frame_error(self) -> str:
        """Why the last frame failed, "" while frames are being produced."""
        return self._frame_error

    def refresh_idle_note(self) -> str:
        """Re-read the empty-session sentence, without asking for a frame; the note now shown.

        The idle note is written by the frame paths, and a decode in flight gives the pump no
        reason to draw: the surface already holds the background the CONTRACT.md 10.20 obligation
        was closed with, so a load started afterwards leaves whatever sentence was set *before* it
        -- the file offer -- standing through the whole wait.  That sentence is not a lie about the
        renderer and not a lie about the frame, but it is a lie about what the user should do next,
        which is the one thing requirement 1 exists to get right.

        The window's load state machine is the moment the answer changes, so this is the door it
        knocks on: the tab re-asks :meth:`_empty_session_note`, which reads the session (asset in
        hand? load running?) instead of a refusal's wording, and the frame paths stay untouched.
        Only :data:`EMPTY_SESSION_NOTES` is eligible; anything else the field carries was written
        by an attempt and belongs to that attempt.
        """
        if self._disposed or self._idle_note not in EMPTY_SESSION_NOTES:
            return self._idle_note
        self._idle_note = self._empty_session_note()
        return self._idle_note

    def idle_note(self) -> str:
        """The neutral state line: what the session holds, not what the renderer did.

        Empty sessions keep :data:`status_text.NO_ASSET_HINT` even while they render the 4.3
        background (CONTRACT.md 10.22 made the frame and the hint independent), an empty session
        with a load running keeps :data:`status_text.ASSET_LOADING` instead of offering a file the
        user is already opening, and the line goes back to ``""`` as soon as the session has
        content in it.  Kept apart from
        :meth:`frame_error` on purpose: an empty session has to be readable as an empty session,
        and every consumer of ``frame_error`` treats a line there as a renderer that failed.
        """
        return self._idle_note

    def frame_count(self) -> int:
        return self._frame_count

    def is_disposed(self) -> bool:
        """True once :meth:`dispose` has run; the tab is then inert."""
        return self._disposed

    def is_idle(self) -> bool:
        return self._pump.isStopped()

    def pump_active(self) -> bool:
        return self._pump.isActive()

    def set_idle_ms(self, value: float) -> None:
        self._idle_ms = float(value)

    def idle_ms(self) -> float:
        return self._idle_ms

    def set_pump_interval_ms(self, value: float) -> None:
        self._pump.set_interval(float(value))
        self.mark_dirty()

    def pump_interval_ms(self) -> float:
        return self._pump.interval()

    def step(self, count: int = 1) -> int:
        """Drive the pump manually; used by tests that avoid wall clock waits.

        This is the forced-draw door: it runs the tick body even while the widget is
        hidden, which is what makes a headless check of the draw path possible without
        pretending a window is on screen.  The ``QTimer`` pump itself honors the
        visibility rule described in the module docstring.
        """
        for _ in range(int(count)):
            if self._disposed or not self._has_frame_source():
                break
            self._tick_body()
        return self._frame_count

    def wait_idle(self, timeout_ms: float = 2000.0) -> bool:
        """Spin the event loop until the pump stops or ``timeout_ms`` elapses."""
        deadline = time.monotonic() + timeout_ms / 1000.0
        while time.monotonic() < deadline:
            app = _app_instance()
            if app is not None:
                app.processEvents()
            if self.is_idle():
                return True
            time.sleep(0.005)
        return self.is_idle()

    def physical_size(self) -> Tuple[int, int]:
        """Frame size in device pixels: the canvas surface, else the widget box.

        rendercanvas reports the surface it composites to, which is the right target
        for a frame.  Where no surface exists yet (Qt's offscreen plugin answers
        ``1x1`` for a widget that is 320x240 on screen) that number is useless: the
        tab would draw a single pixel, the reported milliseconds would measure
        nothing, and the bitmap route would stretch one dot over the viewport.  The
        widget's own box is used instead, and a canvas fed through
        :meth:`_blit_bitmap` stretches whatever it is given to fit.

        The ratio in the fallback is the reason the window and the GPU ceiling are not speaking the
        same size.  ``tools/gpu_frame_time.py`` certifies its 2.5 ms ceiling on a 1280x720 or
        1920x1080 DEVICE extent, while this method returns the logical box times
        ``devicePixelRatioF`` -- 2240x1124 on a 1.75x display, which is 2.73 the texels of the
        smaller target.  The renderer itself is ratio-blind, so this is the one door that decides
        how many pixels an ARP frame paints.  Keeping the crisp DPR-scaled surface is a deliberate
        presentation choice and is stated here rather than quietly traded away: rendering at
        logical size and letting Qt upscale is a visible quality change the owner has to approve.
        ``tools/window_frame_time.py --target 1280x720`` measures that alternative without choosing
        it (about a quarter less per-tick work at that extent, and it prices the readback lane the
        wait lands in), and every record it writes names the extent it drew.
        """
        canvas = self._canvas
        width = height = 0
        getter = getattr(canvas, "get_physical_size", None)
        if callable(getter):
            try:
                reported = getter()
                width, height = int(reported[0]), int(reported[1])
            except Exception:  # pragma: no cover - defensive
                width = height = 0
        if width >= 2 and height >= 2:
            return width, height
        widget = canvas if canvas is not None else self.host
        ratio = 1.0
        dpr = getattr(widget, "devicePixelRatioF", None)
        if callable(dpr):
            try:
                ratio = max(1.0, float(dpr()))
            except Exception:  # pragma: no cover - Qt detail
                ratio = 1.0
        logical_w, logical_h = widget.width(), widget.height()
        if logical_w < 2 or logical_h < 2:
            logical_w, logical_h = self.host.width(), self.host.height()
        return max(1, int(logical_w * ratio)), max(1, int(logical_h * ratio))

    # ----------------------------------------------------------------- export
    def capture_png(self, path: str) -> Tuple[str, str]:
        """Write the frame this tab draws to ``path`` as a PNG.

        Returns ``(path, "")`` when a file was written and ``("", line)`` when nothing
        could be exported, where ``line`` is already spelled by :mod:`status_text` and is
        meant for the status bar as it is.  Nothing raises: the only caller is a menu
        handler whose whole job is to show one readable line, and a half written file is
        worse than a refusal.

        The doors, most direct first:

        * ``capture_png`` / ``capture_bytes`` on a frame source.  No such door exists
          today -- ``ViewerRenderer`` publishes ``read_pixels`` and nothing else, which
          is what :mod:`atreeviewer.render.offscreen` builds its images from -- but
          probing means an export switches to the renderer's own writer the day dev2
          adds one, with no change here.
        * a frame drawn now (:meth:`_capture_array`) through the source's
          ``render`` + ``read_pixels`` pair.  This is the correct source for a live
          canvas: the presentation route calls ``render_to_canvas``, which writes the
          swapchain texture and leaves the readable internal target describing an
          older frame.
        * the readback the tab already holds (:meth:`_readback_array`), which is
          literally the last image the bitmap route pushed to the widget.
        * that pushed image itself (:attr:`_presented_array`), when every door above answered
          nothing.  The bytes came from the frame source; what is older is the frame, and the
          note says so along with the frame number it was.

        A frame source that has never drawn is asked once, and the refusal reason it gave is
        what comes back, so ``capture_png`` never writes a black rectangle while reporting
        success.  A frame source that drew but cannot answer *now* is not a reason to lose the
        picture: the export keeps the image the widget is showing and reports the degradation in
        :meth:`last_capture` under ``note``, which is the delivery rule -- a failing pass costs a
        note, never the frame.
        """
        target = str(path or "").strip()
        if not target:
            return "", status_text.image_refused("no output path given")
        if self._disposed:
            return "", status_text.image_refused("this viewport is closed")
        refused = ""
        for holder in self._target_holders():
            written, refusal = self._capture_through_writer(holder, target)
            if written:
                return written, ""
            if refusal and not refused:
                # A writer door that exists and fails is worth reporting, but not before the
                # routes below it have been tried: their absence is what the second and third
                # bullets of this docstring are for.  The first refusal wins because it names the
                # door this session actually publishes.
                refused = refusal
        array, note = self._capture_array()
        if array is None:
            reason = refused or note
            self._captured = {"path": "", "error": reason, "note": "",
                              "doors": len(self._capture_probe)}
            return "", status_text.image_refused(reason)
        if refused and not note:
            # A writer door that exists, was asked and failed is a fact about the picture this
            # call ends up writing from a route below it.  It used to be dropped with the local,
            # which is the "costs the frame instead of a note" half of the export report: the
            # file was fine and nobody said the direct door was not.
            note = refused
        image = _image_from_pixels(array)
        if image is None or image.isNull():
            reason = "pixel readback is not an 8 bit RGB(A) image"
            self._captured = {"path": "", "error": reason, "note": status_text.one_line(note),
                              "doors": len(self._capture_probe)}
            return "", status_text.image_refused(reason)
        width, height = image.width(), image.height()
        writer_error = ""
        try:
            directory = os.path.dirname(os.path.abspath(target))
            if directory and not os.path.isdir(directory):
                os.makedirs(directory, exist_ok=True)
            saved = bool(image.save(target, "PNG"))
        except Exception as exc:
            saved = False
            writer_error = "{0}: {1}".format(type(exc).__name__, exc)
        if not saved or not os.path.isfile(target) or not os.path.getsize(target):
            reason = writer_error or "the PNG writer produced nothing"
            self._captured = {"path": "", "error": reason, "note": status_text.one_line(note),
                              "doors": len(self._capture_probe)}
            return "", status_text.image_refused(reason)
        self._captured = {"path": os.path.abspath(target), "width": int(width),
                          "height": int(height), "bytes": int(os.path.getsize(target)),
                          "frames": int(self._frame_count), "error": "",
                          # The picture was kept, and the way it was kept is said out loud:
                          # "" when a frame source drew it on demand, otherwise the door that
                          # was refused or the frame the widget was already showing.
                          "note": status_text.one_line(note), "degraded": bool(note),
                          "door": self._capture_door()}
        return target, ""

    def _capture_door(self) -> str:
        """Which route the last :meth:`_capture_array` actually served the pixels from."""
        for row in reversed(self._capture_probe):
            if str(row.get("pixels", "")).count("x") >= 2:
                return str(row.get("holder", ""))
        return ""

    def last_capture(self) -> Dict[str, Any]:
        """What the last :meth:`capture_png` call produced (``{}`` before one)."""
        return dict(self._captured)

    def _capture_through_writer(self, holder: Any,
                                target: str) -> Tuple[Optional[str], str]:
        """``(path, "")`` when a frame source exported itself, ``(None, reason)`` when it tried.

        ``(None, "")`` means the holder has no writer door at all, which is the signal for
        :meth:`capture_png` to fall through to the readback routes rather than report a failure.

        Two shapes exist: a writer that takes the path and a door that hands back the
        encoded bytes.  Bytes are only accepted when they carry the PNG signature, so a
        source that returns raw RGBA under a ``capture_bytes`` name is refused rather
        than saved under a .png suffix that would not open.
        """
        writer = getattr(holder, "capture_png", None)
        if callable(writer):
            try:
                writer(target)
            except Exception as exc:
                return None, status_text.image_refused(
                    "{0}: {1}".format(type(exc).__name__, exc))
            if os.path.isfile(target) and os.path.getsize(target):
                self._captured = {"path": os.path.abspath(target),
                                  "bytes": int(os.path.getsize(target)),
                                  "door": "capture_png", "error": ""}
                return target, ""
            return None, status_text.image_refused(
                "capture_png wrote nothing to the requested path")
        encoder = getattr(holder, "capture_bytes", None)
        if callable(encoder):
            try:
                payload = encoder()
            except Exception as exc:
                return None, status_text.image_refused(
                    "capture_bytes: {0}: {1}".format(type(exc).__name__, exc))
            raw = bytes(payload) if payload is not None else b""
            if not raw.startswith(b"\x89PNG"):
                return None, "capture_bytes answered with something that is not a PNG"
            try:
                with open(target, "wb") as handle:
                    handle.write(raw)
            except Exception as exc:
                return None, status_text.image_refused(
                    "{0}: {1}".format(type(exc).__name__, exc))
            self._captured = {"path": os.path.abspath(target), "bytes": len(raw),
                              "door": "capture_bytes", "error": ""}
            return target, ""
        return None, ""

    def _capture_array(self) -> Tuple[Any, str]:
        """``(pixels, note)``: a fresh offscreen frame, else the one the widget is showing.

        Only a source that publishes a pixel door is asked to draw: calling ``render()`` on a
        source that can hand nothing back would spend a frame to produce a refusal the user
        cannot use.  :func:`facade_attempt` is what runs the draw so an arity mismatch (the
        controller's ``render(width, height)``) is skipped silently while a real refusal --
        "no asset loaded", a driver error -- comes back as the one line this method reports.
        :meth:`_record_frame` is deliberately not called: an export is not a frame the view
        needed, so it must not move the counters or the idle rule.

        Two things the first version got wrong, both read off the same export session.  A route
        that produced pixels *after* one holder's draw refused returned them with an empty note,
        so a degraded picture was reported as a clean one -- and the delivery rule is that a
        failing pass costs a note, which means the note has to survive into
        :meth:`last_capture`.  Second, when no holder answered at all the export refused and the
        person lost the image they were looking at over a frame drawn on demand.  The last-resort
        door is the array the bitmap route pushed to the widget: still the frame source's own
        bytes, one frame older, and not a ``QWidget.grab()``, which cannot see the wgpu surface
        (the export rule at the top of this file stands).  Every door asked here is left in
        :attr:`_capture_probe` so a refusal says what was tried instead of what was missing.
        """
        notes: List[str] = []
        probe: List[Dict[str, Any]] = []
        self._capture_probe = probe
        for holder in self._target_holders():
            doors = [name for name in ("read_pixels", "readback", "get_pixels")
                     if callable(getattr(holder, name, None))]
            row = {"holder": type(holder).__name__, "pixel_doors": doors,
                   "render": "not asked", "pixels": "not asked"}
            probe.append(row)
            if not doors:
                continue
            _, refusal = facade_attempt(holder, ("render",))
            row["render"] = status_text.one_line(refusal) if refusal else "ok"
            if refusal:
                notes.append(refusal)
            array = facade_value(holder, ("read_pixels", "readback", "get_pixels"))
            shape = tuple(getattr(array, "shape", ()) or ())
            row["pixels"] = "x".join(str(int(dim)) for dim in shape) if len(shape) >= 2 else "nothing"
            if len(shape) >= 2:
                return array, (status_text.one_line(notes[0]) if notes else "")
        held = self._readback_array(reuse=False)
        if held is not None:
            probe.append({"holder": "tab readback door", "pixel_doors": ["read_pixels"],
                          "render": "not asked",
                          "pixels": "x".join(str(int(dim)) for dim in tuple(getattr(held, "shape", ())))})
            return held, (status_text.one_line(notes[0]) if notes else "")
        shown = self._presented_array
        if shown is not None and len(getattr(shown, "shape", ()) or ()) >= 2:
            shape = tuple(getattr(shown, "shape", ()))
            probe.append({"holder": "presented bitmap", "pixel_doors": [], "render": "not asked",
                          "pixels": "x".join(str(int(dim)) for dim in shape)})
            note = ("the frame source published no pixels for this export; the file holds frame "
                    "%d, the image this tab last pushed to the widget" % int(self._presented_frame))
            if notes:
                note = "%s; %s" % (status_text.one_line(notes[0]), note)
            return shown, note
        if notes:
            return None, status_text.one_line(notes[0])
        tried = ", ".join("%s:%s" % (row["holder"], row["pixels"]) for row in probe)[:160]
        reason = "no frame source publishes a pixel readback"
        if tried:
            reason = "%s (doors asked: %s)" % (reason, tried)
        return None, reason

    def capture_probe(self) -> List[Dict[str, Any]]:
        """Which doors the last :meth:`capture_png` asked, and what each one answered.

        Empty before the first export.  This exists because the reported failure was a bare
        ``no frame source publishes a pixel readback`` over a window that plainly had a renderer:
        a refusal a caller cannot check against the doors is a refusal it has to go and
        re-produce with a debugger.
        """
        return [dict(row) for row in self._capture_probe]

    # ------------------------------------------------------------- channels
    def set_available_channels(self, names: Sequence[str]) -> None:
        self._channels = list(names) or [default_channel_name()]
        if self._channel not in self._channels:
            self._channel = self._channels[0]
        self._sync_combo()
        self.overlay.set_channel(self._channel)

    def available_channels(self) -> List[str]:
        return list(self._channels)

    def set_channel(self, name: str) -> bool:
        """Switch the visualization channel, controller first.

        CONTRACT.md section 10.2 puts both the accepted names and the resulting state
        in the controller, so a menu choice has to reach it: updating only the local
        label renamed the overlay while the renderer kept drawing the old channel, and
        a test reading the controller back saw no change at all.  The controller
        answers a success with a dict and refuses a name it will not take by raising
        ``CommandError``, which becomes :meth:`switch_error` for the status bar.  With
        no controller mounted (an injected renderer, or a unit test) the tab's own list
        stays the source of truth.
        """
        if name not in self._channels:
            return False
        facade = self._facade
        if facade is not None:
            self._switch_error = _send_command(facade, ("set_channel",), str(name))
            if self._switch_error:
                return False
            accepted = facade_value(facade, ("channel",))
            if accepted and str(accepted) != str(name):
                # The call was taken and a different channel reported: the menu
                # follows the state the controller publishes, not the click.
                self._switch_error = "controller kept channel '%s'" % str(accepted)
                name = str(accepted)
                if name not in self._channels:
                    # Section 10.2 makes the controller the source of the accepted names, so a
                    # channel it settled on is available whether or not this list was told about
                    # it.  Refusing here reported "refused by controller" for a switch that had
                    # already happened, and skipped the sync, so the overlay, the menu and the
                    # frame each kept a different channel.
                    self._channels.append(name)
        changed = name != self._channel
        self._channel = name
        self._sync_switches()
        self._sync_combo()
        self.overlay.set_channel(name)
        setter = getattr(self._renderer, "set_channel", None)
        if callable(setter):
            try:
                setter(name)
            except Exception as exc:  # pragma: no cover - device dependent
                # dev2's renderer may reject a channel for a target it cannot build;
                # that is a reportable switch failure, never a reason to lose the tab.
                self._switch_error = "{0}: {1}".format(type(exc).__name__, exc)
        if changed:
            self.mark_dirty()
        return True

    def channel(self) -> str:
        return self._channel

    def _sync_combo(self) -> None:
        # ``OverlayControls.set_channels`` owns the blockSignals dance so a
        # refresh from ``_refresh_switches`` and a refresh after a channel
        # change cannot both count as a user click.
        self.controls.set_channels(self._channels, self._channel)
        self._layout_corner()

    def _on_combo_channel(self, index: int) -> None:
        if 0 <= index < len(self._channels):
            self.set_channel(self._channels[index])

    def apply_capabilities(self, flags: Dict[str, Any]) -> List[str]:
        """Derive the channel list from an asset capability dict.

        This is the fallback for a session that does not answer
        ``available_channels()``.  Once the controller has published its own list it
        wins: CONTRACT.md section 10.2 makes the controller the facade, and a channel
        the menu offers has to be one the renderer accepts.  Overriding it with the
        flag table is what turned five controller channels into the three the asset
        summary could infer, so the menu silently lost ``base_color`` and
        ``world_normal``.
        """
        if self._channels_from_controller:
            return self.available_channels()
        names = default_available_channels(flags)
        self.set_available_channels(names)
        return names

    # ------------------------------------------------------------------ camera
    def _resolve_camera_path(self) -> str:
        """Pick how camera motion reaches the scene, and keep picking it if refused.

        The controller command path is preferred because it is the same code the
        CLI runs (CONTRACT.md section 9.6), so GUI and CLI cannot drift apart.
        Probing costs one zero delta orbit, which cannot change the view, and a
        working answer is cached: the route is a property of the controller, so a
        controller that moved the camera once is not asked again on every mouse move.

        A refusal is cached only for :data:`CAMERA_PROBE_RETRY_SECONDS`. Latching it
        forever is what made an empty viewport undraggable: the tab fell back to its own
        camera object, nothing renders with that object, and every later drag still moved
        a camera no frame would ever read.
        """
        if self._camera_path is not None:
            return self._camera_path
        if self._facade is None or not callable(
                getattr(self._facade, "drive_camera", None)):
            self._camera_path = "local"
            return self._camera_path
        now = time.monotonic()
        if now < self._camera_probe_retry:
            return "local"
        try:
            result = self._facade.drive_camera("orbit", [0.0, 0.0])
        except Exception as exc:
            self._camera_probe_retry = now + CAMERA_PROBE_RETRY_SECONDS
            self._switch_error = _error_text(exc)
            return "local"
        # "drive" means the controller command itself moved the camera;
        # a bridge that had to fall back onto the camera object reports
        # via=camera, and that difference belongs in the status line. A route that works
        # also retires the reason the last probe fell back, which was only ever transient.
        self._switch_error = ""
        self._camera_path = ("drive" if isinstance(result, dict)
                             and result.get("via") != "camera" else "camera")
        return self._camera_path

    def camera_path(self) -> str:
        return self._resolve_camera_path()

    def _drive(self, action: str, values: Sequence[float]) -> None:
        # Manual camera input wins over a flight: twelve automated keyframes that fight one
        # drag read as the viewport ignoring the mouse.
        self.cancel_flight("camera input")
        path = self._resolve_camera_path()
        if path == "drive":
            try:
                self._facade.drive_camera(action, [float(v) for v in values])
            except Exception as exc:
                self._switch_error = _error_text(exc)
            self.mark_dirty()
            return
        mover = getattr(self._camera, action, None)
        if action == "orbit" and not callable(mover):
            # dev1's OrbitCamera spells this rotate(); both names are contract.
            mover = getattr(self._camera, "rotate", None)
        if callable(mover):
            mover(*[float(v) for v in values])
            self.mark_dirty()

    def fit_to_bounds(self) -> bool:
        bounds = None
        getter = getattr(self._facade, "bounds", None)
        if callable(getter):
            try:
                bounds = getter()
            except Exception as exc:
                self._switch_error = _error_text(exc)
                bounds = None
        if not bounds:
            return False
        if self._resolve_camera_path() == "drive":
            try:
                self._facade.drive_camera("fit", [])
                self.mark_dirty()
                return True
            except Exception as exc:
                self._switch_error = _error_text(exc)
        fitter = getattr(self._camera, "fit", None)
        if not callable(fitter):
            return False
        try:
            # dev1's camera fits from one bounds pair argument, dev4's fallback
            # takes the two corners; the bridge adapter forwards whichever the
            # underlying camera actually accepts.
            try:
                fitter(list(bounds[0]), list(bounds[1]))
            except TypeError:
                fitter(bounds)
        except Exception as exc:
            self._switch_error = _error_text(exc)
            return False
        self.mark_dirty()
        return True

    def orbit(self, dx: float, dy: float) -> None:
        self._drive("orbit", (dx, dy))

    # ---------------------------------------------------------- camera flight
    def fly_to_bounds(self, bounds: Any, reason: str = "") -> bool:
        """Glide the camera until it frames ``bounds``, instead of teleporting it.

        The flight is a list of *boxes*, not a list of camera writes: every keyframe goes
        back through the session's ``camera focus`` door, so the framing rule and the depth
        range stay with the controller and a flight into a twig does not arrive with the twig
        clipped away (CONTRACT.md 9.1.2, 10.36).  The first box is the one the camera
        currently frames, which is why an in flight retarget starts from the picture on
        screen rather than from the box the previous step asked for.

        ``True`` means a flight was scheduled, or the box was already framed and one step was
        applied at once.  A session with no camera door at all is refused, and the caller
        keeps its status line.
        """
        if self._disposed:
            return False
        flat = box_numbers(bounds)
        if len(flat) != 6:
            self._flight_note = "fly refused: the node has no bounds box"
            return False
        goal = [flat[:3], flat[3:]]
        self._flights += 1
        self._flight_reason = str(reason or "")
        start = camera_frame_box(self._facade)
        if start is None or start == goal:
            # No way to say where the view is: there is nothing to interpolate between.
            self._flight = None
            return self._apply_flight_box(goal)
        self._flight = {"from": start, "to": goal, "step": 0}
        self.mark_dirty()
        return True

    def cancel_flight(self, reason: str = "") -> bool:
        """Drop a running flight.  True when there was one to drop."""
        if self._flight is None:
            return False
        self._flight = None
        self._flight_stops += 1
        if reason:
            self._flight_note = "flight stopped: {0}".format(reason)
        return True

    def _apply_flight_box(self, box: Sequence[Sequence[float]]) -> bool:
        """Frame one keyframe box.  The session first, this tab's own camera second."""
        moved, note = focus_camera(self._facade, box)
        if not moved:
            # A session with no camera to drive (a fake, or a bridge that refuses the verb)
            # still has the camera this tab draws with, and moving that one is what the tab
            # already does for ``fit_to_bounds``.
            fitter = getattr(self._camera, "fit", None)
            if not callable(fitter):
                self._flight_note = note or "no camera could frame the box"
                return False
            try:
                try:
                    fitter(list(box[0]), list(box[1]))
                except TypeError:
                    fitter(box)
            except Exception as exc:
                self._flight_note = "{0}; fit refused ({1})".format(note, type(exc).__name__)
                return False
        self._flight_moves += 1
        self.mark_dirty()
        return True

    def _advance_flight(self) -> bool:
        """Take one keyframe of the running flight.  True while steps remain."""
        flight = self._flight
        if flight is None:
            return False
        step = int(flight.get("step", 0)) + 1
        self._apply_flight_box(_flight_box(flight["from"], flight["to"], step))
        if step >= FLY_STEPS:
            self._flight = None
            return False
        flight["step"] = step
        return True

    def flight_state(self) -> Dict[str, Any]:
        """Flight counters, so "the outline moved the camera" is a number (10.20 counting)."""
        return {
            "flights": self._flights,
            "running": self._flight is not None,
            "steps": FLY_STEPS,
            "moves": self._flight_moves,
            "stopped": self._flight_stops,
            "reason": self._flight_reason,
            "note": self._flight_note,
        }

    def pan(self, dx: float, dy: float) -> None:
        self._drive("pan", (dx, dy))

    def zoom(self, delta: float) -> None:
        self._drive("zoom", (delta,))

    # ------------------------------------------------------------ context menu
    def build_context_menu(self) -> QMenu:
        """The canvas menu, built without being shown (CONTRACT.md section 5).

        Section 5 asks for "right click opens a context menu", and until now the viewport had no
        menu to open: the switch surface existed only in the corner card and the shell's Render
        menu, so a person working in the picture had to leave it to change what the picture shows.

        Same shape as the outliner's row menu, for the same reason: every entry calls a door this
        tab already has, so the card, the Render menu and this menu cannot grow three behaviours
        for one switch, and a builder that does not pop a modal loop is a builder a test or the
        acceptance run can read.  Labels are display, ``setData`` carries the id.
        """
        menu = QMenu(self)
        menu.setObjectName("viewportMenu")
        menu.addAction(theme.title_case("fit the asset"), self.fit_to_bounds)
        if self._flight is not None:
            menu.addAction(theme.title_case("stop the flight"),
                           lambda: self.cancel_flight("context menu"))
        menu.addSeparator()
        channel_menu = menu.addMenu(theme.title_case("channel"))
        for name in self._channels:
            action = channel_menu.addAction(theme.option_label(name))
            action.setData(name)
            action.setCheckable(True)
            action.setChecked(str(name) == str(self._channel))
            action.triggered.connect(
                lambda _checked=False, target=name: self.set_channel(target))
        backends = [str(item) for item in (self.controls.values().get("backends") or ())
                    if str(item) != "-"]
        if backends:
            backend_menu = menu.addMenu(theme.title_case("voxel backend"))
            current = self.controls.backend()
            for name in backends:
                action = backend_menu.addAction(theme.option_label(name))
                action.setData(name)
                action.setCheckable(True)
                action.setChecked(name == current)
                action.triggered.connect(
                    lambda _checked=False, target=name: self.select_backend(target))
        menu.addSeparator()
        # The export needs a path, and the path belongs to the window's File menu: emitting the
        # ask instead of opening a second dialog keeps one dialog, one writer and one report.
        menu.addAction(theme.title_case("save the image..."),
                       lambda: self.capture_requested.emit())
        return menu

    def context_menu(self, at: Any) -> QMenu:
        """Build and show the canvas menu at a global point, then let it go.

        The menu is parented to the tab -- :meth:`build_context_menu` has to hand back something a
        caller can still read -- so a popup that is shown and never released stays a child of the
        tab for the rest of the session, and every right click added another one with its own
        actions and submenu.  ``exec`` returns when the popup is gone, so that is the moment to
        schedule the deletion; the returned menu is still whole for a caller that only wants to
        read what was offered.
        """
        menu = self.build_context_menu()
        try:
            if not menu.isEmpty():
                menu.exec(at)
        finally:
            menu.deleteLater()
        return menu

    # ----------------------------------------------------------------- layout
    def _layout_corner(self) -> None:
        # The channel dropdown lives inside :class:`OverlayControls`, so the
        # card owns its geometry end to end.  One reposition call is enough;
        # the old code also sized a detached combo against the card's right
        # edge, which is what made the corner look uneven.
        self.overlay.reposition()

    @property
    def channel_combo(self):
        """Alias for :attr:`OverlayControls.channel_combo` (widget moved in).

        The dropdown used to sit on the tab as a sibling of the card.  Tests
        and callers still reach it through ``tab.channel_combo``, so the name
        is kept as a read-only view of the widget that lives inside
        :class:`OverlayControls` now.
        """
        return self.controls.channel_combo

    def resizeEvent(self, event):  # noqa: N802 - Qt naming
        super().resizeEvent(event)
        self._layout_corner()
        width, height = self.physical_size()
        resized = (int(width), int(height))
        changed = resized != self._last_physical_size
        self._last_physical_size = resized
        resize = getattr(self._renderer, "resize", None)
        if callable(resize) and width > 0 and height > 0:
            resize(int(width), int(height))
        self.mark_dirty()
        if changed and width > 0 and height > 0:
            # A size change invalidates the surface the same way attaching a target does:
            # the pixels the widget held are gone, and with the pump already halted -- the
            # empty or idle viewport the user is resizing -- nothing would put any back.
            # CONTRACT.md 10.20's rule is "the surface changed, show it", so this opens the
            # same one-frame obligation a mount or a close opens.  An ask that is still open
            # keeps its reason and its budget, so a resize drag cannot hold the pump open or
            # turn one obligation into fifty.
            self.request_base_frame("viewport resized")

    def showEvent(self, event):  # noqa: N802 - Qt naming
        """Becoming visible is the second half of the pump gate.

        :meth:`mark_dirty` will not start the pump for a hidden widget, so whatever
        was requested while the tab was off screen has to be picked up here.  Asking
        for a frame on every show is also correct on its own: a resize, a camera
        change or a selection made in another tab landed while nothing was drawing.
        """
        super().showEvent(event)
        if self._debt_hidden_at is not None:
            # End the parked hidden span: the budget starts running again from this moment.
            self._debt_hidden += (time.monotonic() - self._debt_hidden_at) * 1000.0
            self._debt_hidden_at = None
        if self._frame_debt and self._debt_gate.startswith("the tab is not"):
            # The reason the ask was gated is gone now that there is a surface.
            self._debt_gate = ""
        if self._canvas is not None and not self.presented_frames():
            # Coming on screen with a canvas that has never shown a frame is a
            # CONTRACT.md 10.20 moment in its own right, not just a dirty redraw.
            self.request_base_frame("tab shown")
            return
        self.mark_dirty()

    def hideEvent(self, event):  # noqa: N802 - Qt naming
        """Start billing the first-frame budget in invisible time, i.e. not at all.

        The pump gate is deliberately one-directional: becoming visible picks the asking back up,
        and nothing ever said the clock should stop while it could not.  A tab hidden with an open
        obligation therefore aged :data:`FIRST_FRAME_BUDGET_MS` on the wall clock without being
        allowed a single attempt, so switching back reported "the first frame was not produced
        within 250 ms" for time the user spent looking at another tab.
        """
        super().hideEvent(event)
        if self._frame_debt and self._debt_hidden_at is None:
            self._debt_hidden_at = time.monotonic()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Translate canvas/host mouse input into orbit camera motion."""
        if watched not in (self.host, self._canvas):
            return False
        kind = event.type()
        if kind == QEvent.Wheel:
            return self._filter_wheel(event) or False
        if kind == QEvent.MouseButtonPress:
            return self._filter_press(event) or False
        if kind == QEvent.MouseMove:
            return self._filter_move(event) or False
        if kind == QEvent.ContextMenu:
            # Section 5's "right click opens a context menu".  Qt sends this for the key/menu
            # request as well as for the button, and it has to be answered here rather than by
            # ``contextMenuEvent``: the canvas is a child widget, and the event that arrives on
            # it never reaches this tab's own handler.
            self.context_menu(event.globalPos())
            return True
        if kind in (QEvent.MouseButtonRelease, QEvent.MouseButtonDblClick):
            if kind == QEvent.MouseButtonRelease:
                self._end_drag()
            return False
        if kind in (QEvent.Resize, QEvent.Show):
            self._layout_corner()
            return False
        return False

    def _filter_wheel(self, event: QWheelEvent) -> bool:
        steps = event.angleDelta().y() / WHEEL_UNIT
        if steps == 0:
            # A trackpad, and a high resolution wheel, report only a pixel delta.  Reading just
            # ``angleDelta`` left those devices with no dolly at all: the gesture moved nothing
            # while the pointer was over the one widget it is supposed to move.
            pixels = event.pixelDelta()
            steps = float(pixels.y() or pixels.x()) / WHEEL_UNIT
        if steps == 0:
            return False
        self.zoom(steps * WHEEL_UNIT)
        return True

    def _end_drag(self) -> None:
        """Forget an in progress camera drag and put the pointer back."""
        self._drag_button = None
        self._drag_last = None
        self._drag_pan = False
        if self._camera is not None:
            self.unsetCursor()

    @staticmethod
    def _global_point(event):
        """The global position of a mouse or context menu event, whichever API it carries."""
        getter = getattr(event, "globalPosition", None)
        if callable(getter):
            try:
                return getter().toPoint()
            except (AttributeError, TypeError):
                pass
        return event.globalPos()

    def _filter_press(self, event) -> bool:
        button = event.button()
        if button == Qt.LeftButton:
            self._drag_button = Qt.LeftButton
            self._drag_last = QPointF(event.position())
            # Section 5: "``Alt`` + left drag is a pan fallback".  Middle drag stays the primary
            # gesture; this is the one for a device or a window manager that never hands the
            # application a middle button, and it was simply missing.
            self._drag_pan = bool(event.modifiers() & Qt.AltModifier)
            self.setCursor(Qt.ClosedHandCursor if self._drag_pan else Qt.OpenHandCursor)
            self.mark_dirty()
            return True
        if button == Qt.MiddleButton:
            self._drag_button = Qt.MiddleButton
            self._drag_last = QPointF(event.position())
            self._drag_pan = False
            self.setCursor(Qt.ClosedHandCursor)
            self.mark_dirty()
            # Swallow it: wgpu's own canvas must not start Qt's autoscroll.
            return True
        if button == Qt.RightButton:
            # The right button is the menu, not a camera gesture: forwarding it would let the
            # canvas open a drag that its release (spent on the menu) can never close.
            self.context_menu(self._global_point(event))
            return True
        return False

    def _filter_move(self, event) -> bool:
        if self._drag_button is None or self._drag_last is None:
            return False
        if not (event.buttons() & self._drag_button):
            # The button that opened this drag is no longer held: its release went somewhere else
            # -- a context menu, a second window, an alt+tab.  Without this check the stale state
            # made every later move orbit the camera with no button down at all, and the hand
            # cursor stayed on the viewport until the tab was rebuilt.
            self._end_drag()
            return False
        position = QPointF(event.position())
        delta = position - self._drag_last
        self._drag_last = position
        if self._drag_button == Qt.MiddleButton:
            self.pan(delta.x(), delta.y())
        elif self._drag_pan:
            self.pan(delta.x(), delta.y())
        else:
            self.orbit(delta.x(), delta.y())
        return True

    # ---------------------------------------------------------------- teardown
    def dispose(self) -> None:
        if self._disposed:
            return
        self._disposed = True
        self._pump.stop_pump()
        self.cancel_flight("the viewport closed")
        if self._frame_debt:
            # A tab that is going away is no longer owed a frame: settling the debt here
            # keeps a late tick from asking a released canvas for one (CONTRACT.md 10.20).
            self._settle_debt("disposed", "the viewport closed before its first frame")
        if self.host is not None:
            self.host.removeEventFilter(self)
        if self._canvas is not None:
            canvas = self._canvas
            self._canvas = None
            # The widget that was painting the held image is coming down, so the export door of
            # last resort loses its subject with it (:meth:`attach_canvas` does the same swap).
            self._drop_held_picture()
            canvas.removeEventFilter(self)
            self.host_layout.removeWidget(canvas)
            # CONTRACT.md section 9.2, as dev2 restated it after the phase 2 merge:
            # wgpu-native aborts the process (uncatchable from Python) when a submit
            # references a texture the canvas already destroyed.  Both release calls
            # therefore have to happen *before* the widget goes away: detach drops the
            # attachment, mark_target_destroyed records that the texture is about to be
            # gone, and only then may Qt take the widget down.  Disposal is last, and
            # only for a renderer this tab was handed.  The ordering gate is in-process
            # in tests/test_ui_docks.py (TestTabDisposal), which pins exactly these three
            # calls in this order; the child-process twin that used to pin it retired with
            # the process suite in round 9.
            self._release_targets()
            self._mark_targets_destroyed()
            try:
                canvas.close()
            except Exception:  # pragma: no cover - defensive
                pass
            canvas.setParent(None)
            if self._canvas_owned:
                canvas.deleteLater()
            self._canvas_owned = False
            self._dispose_renderer()
        else:
            self._release_targets()
            self._mark_targets_destroyed()
            self._dispose_renderer()
        self._renderer = None
        # The held frame belonged to the source that is now gone; keeping the array would
        # keep a whole texture alive after the widget is closed.
        self._readback_memo = None

    def _for_each_target(self, name: str) -> None:
        """Call one documented release step on every frame source, once each."""
        seen: List[int] = []
        for holder in self._target_holders():
            if holder is None or id(holder) in seen:
                continue
            seen.append(id(holder))
            release = getattr(holder, name, None)
            if not callable(release):
                continue
            try:
                release()
            except Exception:  # pragma: no cover - driver dependent
                continue
            self._released.append("{0}.{1}".format(type(holder).__name__, name))

    def _release_targets(self) -> None:
        """Detach every frame source that may still hold the canvas texture.

        Three sources are asked, in this order: the renderer injected into this tab,
        the renderer the controller publishes through its documented ``renderer``
        accessor (CONTRACT.md section 10.2 keeps the renderer controller-owned, so a
        frame produced through the controller can have this canvas attached there),
        and finally the controller itself in case it forwards.  Only
        ``detach_target`` belongs before the widget goes away; the matching
        ``mark_target_destroyed`` report is made afterwards by
        :meth:`_mark_targets_destroyed`, which is the sequence dev2 documents.  No
        source is disposed here: dev2's rule is that a renderer whose canvas is still
        alive must not be disposed, and disposal belongs to whoever built it.
        """
        self._for_each_target("detach_target")

    def _mark_targets_destroyed(self) -> None:
        """Tell every frame source that the canvas texture is now gone."""
        self._for_each_target("mark_target_destroyed")

    def _target_holders(self) -> List[Any]:
        """Objects that could hold a canvas attachment, most direct first."""
        holders: List[Any] = [self._renderer]
        owned = facade_value(self._facade, ("renderer",))
        if owned is not None and not isinstance(owned, str):
            holders.append(owned)
        holders.append(self._facade)
        return [holder for holder in holders if holder is not None]

    def released_targets(self) -> List[str]:
        """Names of the ``detach_target`` style calls this tab actually made."""
        return list(self._released)

    def _dispose_renderer(self) -> None:
        """Dispose only the renderer this tab was handed, and only once detached.

        dev2's rule is that a renderer whose canvas is still alive must not be
        disposed, so this runs after the canvas is gone.  The controller's own
        renderer is never disposed from here: the controller owns its lifecycle, and
        ``MainWindow.dispose`` hands the controller to ``atreeviewer.app``, which
        disposes it last.
        """
        renderer = self._renderer
        if renderer is None:
            return
        dispose = getattr(renderer, "dispose", None)
        if callable(dispose):
            try:
                dispose()
            except Exception:  # pragma: no cover - driver dependent
                pass

    def closeEvent(self, event):  # noqa: N802 - Qt naming
        self.dispose()
        super().closeEvent(event)

    def snapshot(self) -> Dict[str, Any]:
        wait_ms = self.last_gpu_wait_ms()
        return {
            "frames": self._frame_count,
            "last_ms": round(self.last_frame_ms(), 3),
            # ``last_ms`` is the render call's wall clock; ``presented_ms`` is what the same frame
            # cost this tab to draw *and* deliver, which is the number the HUD prints and the number
            # a slow window is slow by.  For an ARP-off frame they are within a millisecond of each
            # other; for an ARP frame they used to differ by a hundredfold.
            "presented_ms": round(self.presented_frame_ms(), 3),
            "arp_convergence": self.arp_convergence_state(),
            "arp_pump": self.arp_pump_state(),
            # ``last_ms`` is the render call's wall clock.  The device number is a separate
            # field and ``null`` when the frame was never waited on, so a reader of this
            # snapshot cannot mistake one for the other.
            "gpu_wait_ms": None if wait_ms is None else round(wait_ms, 3),
            "idle": self.is_idle(),
            "pump": self.pump_active(),
            "channel": self._channel,
            "channels": list(self._channels),
            "items": len(self._items),
            "canvas": type(self._canvas).__name__ if self._canvas else "",
            "canvas_error": self._canvas_error,
            "idle_note": self._idle_note,
            "canvas_bound": self._canvas_bound,
            "canvas_note": self._canvas_note,
            "canvas_hooked": self._canvas_hooked,
            # Presentation route evidence: how frames reach the widget, and how many
            # frames actually went that way.  "" means never decided, "none" means a
            # canvas nobody could feed, both of which a test must fail on.
            "canvas_present": self._canvas_present,
            # Route-aware presentation total: bitmap pushes plus frames the canvas
            # accepted on a route that presents as it draws.
            "presented": self.presented_frames(),
            "presented_blits": self._presented,
            "presented_shape": list(self._presented_shape),
            # CONTRACT.md 10.20 evidence: how many draws were asked for, and whether the
            # frame this target was owed ever landed.
            "frame_requests": self._request_count,
            "base_frame": self.base_frame_state(),
            "size": list(self.physical_size()),
            "overlay": self.overlay.values(),
            "switches": self.switch_state(),
            "idle_stop": self._idle_stop,
            # The selected-representation overlay: what this tab holds, and what the frame source
            # said back.  A bug report has to be able to tell "nobody ticked it" from "ticked and
            # nothing behind the door answered", which the flag alone cannot do.
            "selection_highlight": self._selection_highlight,
            "selection_highlight_state": self.selection_highlight_state(),
            # Camera flight evidence (CONTRACT.md 10.36): how many flights this tab started,
            # how many keyframes it moved through and whether one is running right now.
            "flight": self.flight_state(),
            # Frame evidence, so a test can assert a real frame instead of reading
            # an error string: which entry point drew it and what came back.
            "frame_source": self._frame_source,
            "frame_error": self._frame_error,
            "frame": dict(self._last_frame),
            # The readback block of the last frame that *reported* one.  An interactive frame is
            # presented rather than measured (CONTRACT.md 10.32), so on a pump-driven session this
            # tail is {} while ``frames``, ``presented`` and ``frame`` all say a frame landed: an
            # empty block here is the evidence switch, not a dropped frame and not a black canvas.
            # :meth:`last_pixels` is the one door that fills it on demand, and the field shape is
            # whatever the frame source published -- nothing is reshaped here, because the CLI
            # reply format and tools/visual_acceptance.py read this block as delivered.
            "pixels": dict(self._last_pixels),
            "captured": dict(self._captured),
            "released": list(self._released),
            "disposed": self._disposed,
        }


def _ease(fraction: float) -> float:
    """Smoothstep of ``fraction``: the flight neither starts nor lands at full speed."""
    point = min(max(float(fraction), 0.0), 1.0)
    return point * point * (3.0 - 2.0 * point)


def _flight_box(start: Sequence[Sequence[float]], goal: Sequence[Sequence[float]],
                step: int, steps: int = FLY_STEPS) -> List[List[float]]:
    """The box of keyframe ``step`` between two boxes, corners interpolated per axis.

    Interpolating the *box* is what keeps the move readable: both corners travel together, so
    the camera dollies in rather than sliding the target away from the frame.  The last step
    returns ``goal`` untouched, so a flight always ends on the box that was asked for and not
    on a rounding of it.
    """
    span = float(max(1, int(steps)))
    ease = _ease(float(step) / span)
    if ease >= 1.0:
        return [[float(goal[corner][axis]) for axis in range(3)] for corner in range(2)]
    out: List[List[float]] = []
    for corner in range(2):
        row = []
        for axis in range(3):
            here = float(start[corner][axis])
            there = float(goal[corner][axis])
            row.append(here + (there - here) * ease)
        out.append(row)
    return out


def _error_text(result: Any) -> str:
    """One ASCII line describing a controller rejection, or "" for success.

    The controller answers with a dict on success and raises for a refusal, so a
    dict result clears the message and an exception becomes the status text.
    """
    if result is None or isinstance(result, dict):
        return ""
    return "{0}: {1}".format(type(result).__name__, result)


def _image_from_pixels(array: Any) -> Optional[QImage]:
    """A ``QImage`` owning ``array``'s bytes, or ``None`` if it is not a pixel image.

    Accepts the two shapes the frame sources publish, ``(H, W, 4)`` and ``(H, W, 3)``
    uint8 -- the same pair :func:`atreeviewer.render.offscreen.save_png` writes, and
    ``read_pixels`` row order is already top down, so no flip is applied here or there.
    Grey rows are expanded to RGBA with slice assignments instead of a per pixel loop,
    because a viewport is a million pixels and this runs on the GUI thread.

    ``QImage`` borrows the buffer it is handed, so the copy returned by
    :meth:`QImage.copy` is what leaves this function: the numpy array can be released
    immediately and the saved file cannot depend on a buffer that went away.
    """
    shape = getattr(array, "shape", None)
    if shape is None or len(shape) < 2:
        return None
    if str(getattr(array, "dtype", "")) not in ("uint8", "ubyte"):
        return None
    height, width = int(shape[0]), int(shape[1])
    channels = int(shape[2]) if len(shape) > 2 else 1
    if width < 1 or height < 1 or channels not in (3, 4):
        return None
    tobytes = getattr(array, "tobytes", None)
    if not callable(tobytes):
        return None
    try:
        raw = bytes(tobytes())
    except Exception:  # pragma: no cover - defensive
        return None
    stride = width * 4
    rows = stride * height
    if channels == 4:
        if len(raw) < rows:
            return None
        data = raw[:rows]
    else:
        row_in = width * 3
        if len(raw) < row_in * height:
            return None
        # An RGB row has to be *de-interleaved* into the RGBA stride, not copied into it.  Three
        # contiguous bytes per pixel against four in the destination means the naive
        # ``buffer[start:start+row_in] = row`` lands pixel 1 one byte early, pixel 2 two bytes
        # early, and the alpha stamp then overwrites bytes that belonged to those pixels -- so an
        # ``(H, W, 3)`` readback exported a sheared, half-black image and the 4 channel route,
        # which needs no expansion, looked fine.  One strided write per channel keeps the copy in
        # C and puts every byte where the format says it goes; the buffer starts fully opaque, so
        # the alpha lane needs no pass at all.
        buffer = bytearray(b"\xff" * rows)
        for row in range(height):
            line = raw[row * row_in:(row + 1) * row_in]
            start = row * stride
            for channel in range(3):
                buffer[start + channel:start + stride:4] = line[channel::3]
        data = bytes(buffer)
    image = QImage(data, width, height, stride, QImage.Format_RGBA8888)
    if image.isNull():
        return None
    return image.copy()


def _send_command(facade: Any, names: Sequence[str],
                  *args: Any) -> str:
    """Send one controller command and describe a refusal in one ASCII line.

    ``HeadlessController.set_channel`` and friends raise ``CommandError`` for a name
    they will not take (CONTRACT.md section 10.2 keeps the decision in the
    controller), and an exception escaping a menu slot is what turns a refused switch
    into a dead process.  The answer therefore comes back as a message the caller can
    show; "" means the controller accepted it.
    """
    try:
        reply = facade_call(facade, names, *args)
    except Exception as exc:
        return "{0}: {1}".format(type(exc).__name__, exc)
    return _error_text(reply)


class _Pump(QObject):
    """QTimer with the start/stop vocabulary the viewport pump logic reads."""

    def __init__(self, parent: Optional[QObject], interval_ms: float) -> None:
        super().__init__(parent)
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.setInterval(max(1, int(round(interval_ms))))
        self._interval = float(interval_ms)

    #: Emitted with the new running state.  QTimer only exposes timeout(), so the
    #: start/stop transitions get their own signal the tab can react to.
    state_changed = Signal(bool)

    # Passthrough so callers can connect to the real signal.
    @property
    def timeout(self):
        return self._timer.timeout

    def start_pump(self) -> None:
        if not self._timer.isActive():
            self._timer.start()
            self.state_changed.emit(True)

    def stop_pump(self) -> None:
        if self._timer.isActive():
            self._timer.stop()
            self.state_changed.emit(False)

    def isActive(self) -> bool:  # noqa: N802 - mirrors QTimer naming
        return self._timer.isActive()

    def isStopped(self) -> bool:  # noqa: N802
        return not self._timer.isActive()

    def interval(self) -> float:
        return self._interval

    def set_interval(self, value: float) -> None:
        self._interval = max(1.0, float(value))
        self._timer.setInterval(int(round(self._interval)))


def _app_instance():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance()
