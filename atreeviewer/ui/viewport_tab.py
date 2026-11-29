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
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from PySide6.QtCore import QEvent, QObject, QPointF, Qt, QTimer, Signal
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import (
    QComboBox, QLabel, QSizePolicy, QVBoxLayout, QWidget,
)

from . import theme
from .facade import (
    FallbackOrbitCamera, default_available_channels, facade_call,
)
from .status_overlay import StatusOverlay, MARGIN

#: Milliseconds without a needed frame before the pump stops.
DEFAULT_IDLE_MS = 400.0
#: Pump interval in milliseconds (~60 fps ceiling).
DEFAULT_PUMP_MS = 16.0
#: Wheel delta for one notch, in the units ``OrbitCamera.zoom`` expects.
WHEEL_UNIT = 120.0


class ViewportTab(QWidget):
    """Tab hosting the 3D canvas with orbit controls and a corner overlay."""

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
        self._items: List[Tuple[int, int, str]] = []
        self._channels: List[str] = ["shade"]
        self._channel = "shade"
        self._frame_count = 0
        self._last_ms = 0.0
        self._needs_render = True
        self._items_dirty = True
        self._idle_ms = DEFAULT_IDLE_MS
        self._last_activity = time.monotonic()
        self._drag_button: Optional[Qt.MouseButton] = None
        self._drag_last: Optional[QPointF] = None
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
        # CONTRACT.md section 5 puts the voxel backend switch, the debug layer
        # toggles and the raw/semantic sub mode in this corner panel.
        self.controls = self.overlay.enable_controls()
        self.controls.backend_combo.currentIndexChanged.connect(self._on_backend_choice)
        self.controls.mode_combo.currentIndexChanged.connect(self._on_mode_choice)
        self.controls.idle_check.toggled.connect(self.set_idle_stop_enabled)
        self.controls.on_layer(self._on_layer_toggle)
        self._idle_stop = True
        # "drive" when the controller's own camera command works, "local" when
        # this tab has to move the camera object itself, None until probed.
        self._camera_path: Optional[str] = None
        self._switch_error = ""

        self.channel_combo = QComboBox(self.host)
        self.channel_combo.setObjectName("channelCombo")
        self.channel_combo.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.channel_combo.setToolTip("Visualization channel")
        self.channel_combo.currentIndexChanged.connect(self._on_combo_channel)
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
        """Reflect the pump in the overlay: stopped means the view is still."""
        if not active:
            self.overlay.set_idle(True)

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
        section 9.6), so the dropdown, the backend list, the layer list and the
        color sub mode are all read from it and never derived here.
        """
        self._facade = controller
        self._camera_path = None
        camera = facade_call(controller, ("camera",)) if controller is not None else None
        if camera is not None:
            self._camera = camera
        self.refresh_from_controller()
        self.fit_to_bounds()

    def refresh_from_controller(self) -> List[str]:
        """Re-read channels and render switches from the controller."""
        names: List[str] = []
        if self._facade is not None:
            names = [str(n) for n in (facade_call(self._facade, ("available_channels",)) or [])]
            current = facade_call(self._facade, ("channel",))
            if current:
                self._channel = str(current)
        self.set_available_channels(names)
        self._refresh_switches()
        return self._channels

    def _refresh_switches(self) -> None:
        facade = self._facade
        if facade is None:
            self.controls.set_backends([], "")
            self.controls.set_color_modes([], "")
            self.controls.set_layers([], {})
            return
        self.controls.set_backends(
            facade_call(facade, ("voxel_backends",)) or [],
            facade_call(facade, ("voxel_backend",)) or "")
        self.controls.set_color_modes(
            facade_call(facade, ("color_modes", "vertex_color_modes")) or [],
            facade_call(facade, ("color_mode", "vertex_color_mode")) or "")
        layers = facade_call(facade, ("debug_layers",)) or []
        state = facade_call(facade, ("debug_state", "debug_layers_state")) or {}
        self.controls.set_layers(layers, state)

    def _on_backend_choice(self, index: int) -> None:
        self.select_backend(self.controls.backend())

    def select_backend(self, name: str) -> str:
        """Ask the controller for a voxel backend; returns '' or the rejection."""
        name = str(name or "")
        if not name or self._facade is None:
            return self._switch_error
        self._switch_error = _error_text(
            facade_call(self._facade, ("set_voxel_backend",), name))
        if not self._switch_error:
            self.controls.set_backends(
                [item for item in self.controls.values().get("backends") or []
                 if item != "-"], name)
        return self._switch_error

    def _on_mode_choice(self, index: int) -> None:
        self.select_color_mode(self.controls.color_mode())

    def select_color_mode(self, name: str) -> str:
        """raw / semantic sub mode; the controller owns the accepted names."""
        name = str(name or "")
        if not name or self._facade is None:
            return self._switch_error
        self._switch_error = _error_text(
            facade_call(self._facade, ("set_color_mode", "set_vertex_color_mode"), name))
        if not self._switch_error:
            self.controls.set_color_modes(
                [item for item in self.controls.values().get("color_modes") or []
                 if item != "-"], name)
            self.mark_dirty()
        return self._switch_error

    def _on_layer_toggle(self, layer: str, enabled: bool) -> None:
        self.toggle_layer(layer, enabled)

    def toggle_layer(self, layer: str, enabled: bool) -> str:
        """Debug layer switch; keeps the menu checkbox in sync on rejection."""
        if self._facade is None:
            return self._switch_error
        self._switch_error = _error_text(
            facade_call(self._facade, ("set_debug_layer",), str(layer), bool(enabled)))
        if not self._switch_error:
            self.mark_dirty()
        else:
            state = self.controls.layer_state()
            state[str(layer)] = not bool(enabled)
            self.controls.set_layers(self.controls.layer_names(), state)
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
        """Requirement 4.4: the 400 ms stop can be turned off by the user."""
        self._idle_stop = bool(enabled)
        if self._idle_stop:
            self.mark_dirty()
        else:
            self.overlay.set_idle(False)
            if self._renderer is not None or self._facade is not None:
                self._pump.start_pump()

    def idle_stop_enabled(self) -> bool:
        return self._idle_stop

    def set_renderer(self, renderer: Any) -> None:
        self._renderer = renderer
        if renderer is None:
            self._pump.stop_pump()
            return
        width, height = self.physical_size()
        resize = getattr(renderer, "resize", None)
        if callable(resize) and width > 0 and height > 0:
            resize(int(width), int(height))
        if self._canvas is not None:
            self._bind_canvas()
        self.mark_dirty()

    def renderer(self) -> Any:
        return self._renderer

    def canvas(self) -> Optional[QWidget]:
        return self._canvas

    def canvas_error(self) -> str:
        return self._canvas_error

    # ----------------------------------------------------------------- canvas
    def attach_canvas(self, widget: QWidget) -> QWidget:
        """Insert ``widget`` (a rendercanvas QRenderWidget or any QWidget)."""
        if widget is self._canvas:
            return widget
        if self._canvas is not None:
            outgoing = self._canvas
            owned = self._canvas_owned
            self._canvas = None
            outgoing.removeEventFilter(self)
            self.host_layout.removeWidget(outgoing)
            outgoing.close()
            outgoing.setParent(None)
            if owned:
                outgoing.deleteLater()
        if self.placeholder is not None:
            self.host_layout.removeWidget(self.placeholder)
            self.placeholder.setParent(None)
            self.placeholder = None
        self._canvas = widget
        # An injected canvas stays the caller's responsibility; only
        # ensure_render_canvas() marks a canvas as owned.
        self._canvas_owned = False
        widget.setParent(self.host)
        self.host_layout.addWidget(widget)
        widget.installEventFilter(self)
        self._bind_canvas()
        self.overlay.attach_to(self.host)
        self._layout_corner()
        width, height = self.physical_size()
        resize = getattr(self._renderer, "resize", None)
        if callable(resize) and width > 0 and height > 0:
            resize(int(width), int(height))
        self.mark_dirty()
        return widget

    def _bind_canvas(self) -> None:
        """Hand the canvas to a renderer that knows how to present to it.

        dev2's ``ViewerRenderer`` in CONTRACT.md section 4 takes its target at
        construction time, so a real integration either builds the renderer with
        this canvas or exposes a setter.  Both are probed here; whichever exists
        is used, and nothing breaks if neither does.
        """
        renderer = self._renderer
        if renderer is None or self._canvas is None:
            return
        for name in ("set_canvas", "attach_canvas", "set_target"):
            binder = getattr(renderer, name, None)
            if callable(binder):
                try:
                    binder(self._canvas)
                except TypeError:
                    continue
                return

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
        """Accept the picker's ``(node, cluster, kind)`` triples."""
        self._items = [tuple(item) for item in items]
        self.overlay.set_item_count(len(self._items))
        self._items_dirty = True
        self.mark_dirty()
        return self._items

    def render_items(self) -> List[Any]:
        return list(self._items)

    def mark_dirty(self) -> None:
        """Request frames again (interaction, selection or channel change)."""
        if self._disposed:
            return
        self._needs_render = True
        self._last_activity = time.monotonic()
        if self._has_frame_source():
            self.overlay.set_idle(False)
            self._pump.start_pump()

    def _has_frame_source(self) -> bool:
        """A renderer, or a controller that can be asked for frames."""
        return self._renderer is not None or self._facade is not None

    def _on_tick(self) -> None:
        if not self._has_frame_source() or self._disposed:
            self._pump.stop_pump()
            return
        if self._needs_render or self._items_dirty or self._camera_dirty():
            self._draw()
        if self._idle_elapsed():
            self._pump.stop_pump()

    def _draw(self) -> None:
        if self._disposed or not self._has_frame_source():
            return
        width, height = self.physical_size()
        ms, error = self._draw_once(int(width), int(height))
        if error is not None:
            self._canvas_error = "render failed: {0}: {1}".format(
                type(error).__name__, error)
            self._pump.stop_pump()
            return
        self._frame_count += 1
        self._last_ms = ms
        self._items_dirty = False
        self._needs_render = False
        self._consume_camera_dirty()
        self.overlay.set_frame_ms(self.last_frame_ms())
        self.overlay.set_idle(False)
        self._last_activity = time.monotonic()

    def _draw_once(self, width: int, height: int) -> Tuple[float, Optional[Exception]]:
        """Produce exactly one frame, preferring the real presentation target.

        Order matters.  ``ViewerRenderer.render()`` draws into the renderer's own
        offscreen texture, so using it while a live canvas is on screen would
        show nothing.  The canvas aware entry points come first:
        ``render_to_canvas`` (dev2's documented draw handler, which presents
        through the canvas and is what keeps the last image visible when the
        pump stops), then ``render_to_view``, then a plain ``render()`` for an
        injected headless renderer or the test double, and finally the
        controller's own frame path when no renderer was injected at all.
        """
        renderer = self._renderer
        canvas = self._canvas
        if renderer is not None and canvas is not None:
            to_canvas = getattr(renderer, "render_to_canvas", None)
            if callable(to_canvas):
                try:
                    return float(to_canvas(canvas)), None
                except Exception as exc:
                    return 0.0, exc
            to_view = getattr(renderer, "render_to_view", None)
            if callable(to_view):
                try:
                    return float(to_view(canvas, width, height)), None
                except Exception as exc:
                    return 0.0, exc
        if renderer is not None:
            render = getattr(renderer, "render", None)
            if not callable(render):
                return 0.0, RuntimeError("renderer exposes no render()")
            try:
                return float(render()), None
            except Exception as exc:
                return 0.0, exc
        if self._facade is not None:
            try:
                value = float(self._facade.render(width, height))
            except Exception as exc:
                return 0.0, exc
            # A negative ms means the controller offered no frame path at all;
            # report that instead of counting a frame that never happened.
            if value < 0.0:
                return 0.0, RuntimeError("controller offers no render path")
            return value, None
        return 0.0, RuntimeError("no renderer and no controller")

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
        return self._last_ms

    def frame_count(self) -> int:
        return self._frame_count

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
        """Drive the pump manually; used by tests that avoid wall clock waits."""
        for _ in range(int(count)):
            self._on_tick()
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
        getter = getattr(self._canvas, "get_physical_size", None)
        if callable(getter):
            try:
                width, height = getter()
                return int(width), int(height)
            except Exception:  # pragma: no cover - defensive
                pass
        return max(1, self.host.width()), max(1, self.host.height())

    # --------------------------------------------------------------- channels
    def set_available_channels(self, names: Sequence[str]) -> None:
        self._channels = list(names) or ["shade"]
        if self._channel not in self._channels:
            self._channel = self._channels[0]
        self._sync_combo()
        self.overlay.set_channel(self._channel)

    def available_channels(self) -> List[str]:
        return list(self._channels)

    def set_channel(self, name: str) -> bool:
        if name not in self._channels:
            return False
        changed = name != self._channel
        self._channel = name
        self._sync_combo()
        self.overlay.set_channel(name)
        setter = getattr(self._renderer, "set_channel", None)
        if callable(setter):
            setter(name)
        if changed:
            self.mark_dirty()
        return True

    def channel(self) -> str:
        return self._channel

    def _sync_combo(self) -> None:
        self.channel_combo.blockSignals(True)
        self.channel_combo.clear()
        self.channel_combo.addItems(self._channels)
        if self._channel in self._channels:
            self.channel_combo.setCurrentIndex(self._channels.index(self._channel))
        self.channel_combo.blockSignals(False)
        self._layout_corner()

    def _on_combo_channel(self, index: int) -> None:
        if 0 <= index < len(self._channels):
            self.set_channel(self._channels[index])

    def apply_capabilities(self, flags: Dict[str, Any]) -> List[str]:
        """Derive the channel list from an asset capability dict."""
        names = default_available_channels(flags)
        self.set_available_channels(names)
        return names

    # ------------------------------------------------------------------ camera
    def _resolve_camera_path(self) -> str:
        """Pick once how camera motion reaches the scene, then keep it.

        The controller command path is preferred because it is the same code the
        CLI runs (CONTRACT.md section 9.6), so GUI and CLI cannot drift apart.
        Probing costs one zero delta orbit, which cannot change the view, and the
        answer is cached: a controller whose camera command raises must not be
        retried on every mouse move.
        """
        if self._camera_path is not None:
            return self._camera_path
        if self._facade is not None and callable(
                getattr(self._facade, "drive_camera", None)):
            try:
                result = self._facade.drive_camera("orbit", [0.0, 0.0])
            except Exception:
                self._camera_path = "local"
            else:
                # "drive" means the controller command itself moved the camera;
                # a bridge that had to fall back onto the camera object reports
                # via=camera, and that difference belongs in the status line.
                self._camera_path = ("drive" if isinstance(result, dict)
                                     and result.get("via") != "camera" else "camera")
            return self._camera_path
        self._camera_path = "local"
        return self._camera_path

    def camera_path(self) -> str:
        return self._resolve_camera_path()

    def _drive(self, action: str, values: Sequence[float]) -> None:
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

    def pan(self, dx: float, dy: float) -> None:
        self._drive("pan", (dx, dy))

    def zoom(self, delta: float) -> None:
        self._drive("zoom", (delta,))

    # ----------------------------------------------------------------- layout
    def _layout_corner(self) -> None:
        self.overlay.reposition()
        rect = self.overlay.geometry()
        self.channel_combo.adjustSize()
        width = max(self.channel_combo.sizeHint().width(), 120)
        height = max(self.channel_combo.sizeHint().height(), 20)
        x = max(0, rect.x() + rect.width() - width)
        self.channel_combo.setGeometry(x, rect.y() + rect.height() + 4, width, height)
        self.channel_combo.raise_()

    def resizeEvent(self, event):  # noqa: N802 - Qt naming
        super().resizeEvent(event)
        self._layout_corner()
        width, height = self.physical_size()
        resize = getattr(self._renderer, "resize", None)
        if callable(resize) and width > 0 and height > 0:
            resize(int(width), int(height))
        self.mark_dirty()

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
        if kind in (QEvent.MouseButtonRelease, QEvent.MouseButtonDblClick):
            if kind == QEvent.MouseButtonRelease:
                self._drag_button = None
                self._drag_last = None
                if self._camera is not None:
                    self.unsetCursor()
            return False
        if kind in (QEvent.Resize, QEvent.Show):
            self._layout_corner()
            return False
        return False

    def _filter_wheel(self, event: QWheelEvent) -> bool:
        steps = event.angleDelta().y() / WHEEL_UNIT
        if steps == 0:
            return False
        self.zoom(steps * WHEEL_UNIT)
        return True

    def _filter_press(self, event) -> bool:
        button = event.button()
        if button == Qt.LeftButton:
            self._drag_button = Qt.LeftButton
            self._drag_last = QPointF(event.position())
            self.setCursor(Qt.OpenHandCursor)
            self.mark_dirty()
            return True
        if button == Qt.MiddleButton:
            self._drag_button = Qt.MiddleButton
            self._drag_last = QPointF(event.position())
            self.setCursor(Qt.ClosedHandCursor)
            self.mark_dirty()
            # Swallow it: wgpu's own canvas must not start Qt's autoscroll.
            return True
        return False

    def _filter_move(self, event) -> bool:
        if self._drag_button is None or self._drag_last is None:
            return False
        position = QPointF(event.position())
        delta = position - self._drag_last
        self._drag_last = position
        if self._drag_button == Qt.LeftButton:
            self.orbit(delta.x(), delta.y())
        elif self._drag_button == Qt.MiddleButton:
            self.pan(delta.x(), delta.y())
        return True

    # ---------------------------------------------------------------- teardown
    def dispose(self) -> None:
        if self._disposed:
            return
        self._disposed = True
        self._pump.stop_pump()
        if self.host is not None:
            self.host.removeEventFilter(self)
        if self._canvas is not None:
            canvas = self._canvas
            self._canvas = None
            canvas.removeEventFilter(self)
            self.host_layout.removeWidget(canvas)
            # A rendercanvas QRenderWidget that is merely hidden (or left as a
            # child of a closing window) segfaults the process at interpreter
            # exit: its wgpu/GPU resources outlive the Qt teardown order.  It has
            # to be detached from both the layout and the parent before we drop
            # the last reference.
            try:
                canvas.close()
            except Exception:  # pragma: no cover - defensive
                pass
            canvas.setParent(None)
            if self._canvas_owned:
                canvas.deleteLater()
            self._canvas_owned = False
        dispose = getattr(self._renderer, "dispose", None)
        if callable(dispose):
            try:
                dispose()
            except Exception:  # pragma: no cover - driver dependent
                pass
        self._renderer = None

    def closeEvent(self, event):  # noqa: N802 - Qt naming
        self.dispose()
        super().closeEvent(event)

    def snapshot(self) -> Dict[str, Any]:
        return {
            "frames": self._frame_count,
            "last_ms": round(self.last_frame_ms(), 3),
            "idle": self.is_idle(),
            "pump": self.pump_active(),
            "channel": self._channel,
            "channels": list(self._channels),
            "items": len(self._items),
            "canvas": type(self._canvas).__name__ if self._canvas else "",
            "canvas_error": self._canvas_error,
            "size": list(self.physical_size()),
            "overlay": self.overlay.values(),
            "switches": self.switch_state(),
            "idle_stop": self._idle_stop,
        }


def _error_text(result: Any) -> str:
    """One ASCII line describing a controller rejection, or "" for success.

    The controller answers with a dict on success and raises for a refusal, so a
    dict result clears the message and an exception becomes the status text.
    """
    if result is None or isinstance(result, dict):
        return ""
    return "{0}: {1}".format(type(result).__name__, result)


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
