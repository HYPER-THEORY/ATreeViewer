"""Renderer warm-up self tests (owner: dev6).

Run directly, no pytest:

    set QT_QPA_PLATFORM=offscreen
    python tests/test_ui_warmup.py

The window used to appear and then answer nothing for about two seconds.  The cause is
not in this repository: the first frame of a process owns the ``wgpu`` setup, and that
setup is a couple of seconds of unbroken Python CPU.  Measured on the development
machine with a 5 ms heartbeat and a stack-sampling watchdog, a bare launch stalled the UI
thread for 3.31 s with the main thread inside ``wgpuCreateInstance``, ``cffi``'s
``parse_type`` and ``pycparser``, and a ``--load`` launch for 2.26 s on the same frames.
Nothing here makes that shorter, so the change is about *who waits*: ``atreeviewer.app``
hands the build to the controller's worker thread (CONTRACT.md section 5's rule for the
decode, applied to the GPU backend) and the viewport parks its pump until the controller
says the renderer exists.

Four promises come out of that deal, and none of them needs a GPU:

* The doors are optional in both shapes CONTRACT.md section 10.2 allows, method or plain
  attribute.  A session that cannot report a background build keeps the inline path it
  always had and still draws.
* An armed warm-up holds the build until the window is on screen, so window construction
  keeps the interpreter; and an arm nobody releases times out instead of swallowing the
  first frame.
* A parked pump costs nothing: no frame asked, no attempt charged against the
  CONTRACT.md 10.20 budget, and a state the user can read instead of a silent window.
* Teardown joins the builder it started, because a thread left inside the driver while the
  interpreter unwinds is how a clean exit turns into 139 (CONTRACT.md section 9.2).

A fifth promise lives in ``ViewportTab._pump_arp_convergence`` and is pinned by
``TestArpConvergencePump`` below: an accumulating side pipeline is allowed to keep the
frame pump alive for its history -- up to a cap, after which the ordinary idle halt stands
again -- and a frame source that reports nothing keeps the pump exactly as it was.

The suite runs against the ``stub_renderer`` session and against hand-made reports, so it
stays inside the ui slice of the CONTRACT.md 10.8 budget: no child process, no device, no
asset.
"""

from __future__ import annotations

import ast
import inspect
import json
import os
import sys
import threading
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_PKG_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)

from PySide6.QtCore import QEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from atreeviewer import app as app_module  # noqa: E402
from atreeviewer.ui import status_text  # noqa: E402
from atreeviewer.ui import viewport_tab as viewport_tab_module  # noqa: E402
from atreeviewer.ui.facade import (  # noqa: E402
    FakeController, arm_renderer_warmup, renderer_is_warming, renderer_warmup_state,
    renderer_warmup_supported, release_renderer_warmup, start_renderer_warmup,
    warmup_is_running, warmup_release_supported, warmup_state_reader,
)
from atreeviewer.ui.viewport_tab import (  # noqa: E402
    FIRST_FRAME_ATTEMPTS, ViewportTab,
)

# The controller is dev4's package.  CONTRACT.md section 8 keeps a branch importable
# without its siblings, so the warm-up cases that need a real session say so instead of
# making this file unimportable on a ui-only checkout.
try:
    from atreeviewer.cli import controller as controller_module
    HeadlessController = controller_module.HeadlessController
except ImportError:  # pragma: no cover - a checkout without cli/
    controller_module = None
    HeadlessController = None

#: The thread name every warm-up worker carries, so a leak is countable.
WARMUP_THREAD_NAME = "atreeviewer-warmup"


def _app() -> QApplication:
    application = QApplication.instance()
    if application is None:
        application = QApplication([])
    return application


def _pump(times: int = 4) -> None:
    application = _app()
    for _ in range(int(times)):
        application.processEvents()


def _destroy(*widgets) -> None:
    """Drop the C++ side of a widget this suite built.

    ``deleteLater`` is only honoured by a running event loop, which these cases never
    start, so the deferred deletes are flushed by hand -- the same reason
    ``tests/test_ui_docks.py`` gives for the helper it has.
    """
    application = _app()
    for widget in widgets:
        if widget is None:
            continue
        try:
            widget.setParent(None)
            widget.deleteLater()
        except RuntimeError:  # pragma: no cover - the wrapper is already dead
            continue
    application.sendPostedEvents(None, QEvent.DeferredDelete)


def _warmup_threads() -> list:
    """Live warm-up worker threads across the whole process."""
    return [th for th in threading.enumerate()
            if th.name == WARMUP_THREAD_NAME and th.is_alive()]


def _wait_until(predicate, timeout_s: float = 2.0,
                interval_s: float = 0.005) -> bool:
    """Poll ``predicate`` until it is true or ``timeout_s`` passed; the answer, not a raise.

    Every thread case below has to wait for a state it cannot order, and a fixed sleep
    would be both slower and flakier.  The ceiling is a failure the caller asserts on
    with the last state in hand.
    """
    deadline = time.monotonic() + float(timeout_s)
    while True:
        if predicate():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(interval_s)


class _Report(object):
    """A frame source whose warm-up report is whatever the test last put in it.

    Both shapes CONTRACT.md section 10.2 allows are covered here: ``method=True``
    publishes ``renderer_warmup_state()``, ``method=False`` publishes the same dict as a
    plain attribute.  The counters say what the UI actually asked for, which is how the
    optional-door cases stay assertable.
    """

    def __init__(self, state=None, method: bool = True) -> None:
        self.state = dict(state or _RUNNING)
        self.starts = 0
        self.arms = 0
        self.releases = 0
        self.frames = 0
        self.reads = 0
        if not method:
            # An attribute-only session: the facade has to read the report anyway.
            self.renderer_warmup_state = dict(self.state)

    # -- the documented names -------------------------------------------------
    def renderer_warmup_state(self) -> dict:
        self.reads += 1
        return dict(self.state)

    def start_renderer_warmup(self, *args, **kwargs) -> dict:
        self.starts += 1
        return dict(self.state)

    def arm_renderer_warmup(self, *args, **kwargs) -> dict:
        self.arms += 1
        self.starts += 1
        return dict(self.state)

    def release_renderer_warmup(self) -> dict:
        self.releases += 1
        return dict(self.state)

    def render_to_target(self, *args, **kwargs) -> dict:
        self.frames += 1
        return {}


_RUNNING = {"state": "running", "running": True, "ready": False, "armed": False}
_READY = {"state": "ready", "running": False, "ready": True, "armed": False}


# ---------------------------------------------------------------------------
# 1. the facade doors
# ---------------------------------------------------------------------------

class TestWarmupDoors(unittest.TestCase):
    """The warm-up names are an offer, and the UI has to read the offer honestly."""

    def test_no_target_and_no_names_mean_no_warmup(self):
        for target in (None, object(), FakeController(4)):
            self.assertFalse(renderer_warmup_supported(target), target)
            self.assertFalse(warmup_release_supported(target), target)
            self.assertIsNone(warmup_state_reader(target), target)
            self.assertEqual(renderer_warmup_state(target), {})
            self.assertEqual(start_renderer_warmup(target), {})
            self.assertEqual(arm_renderer_warmup(target), {})
            self.assertEqual(release_renderer_warmup(target), {})
            self.assertFalse(renderer_is_warming(target), target)

    def test_a_build_nobody_can_observe_is_not_a_warmup(self):
        """A start name without a report name is worse than nothing.

        The launch would have delegated work it cannot watch, and the pump -- which parks
        on the same report -- would keep asking a frame source that never arrives.
        """
        class StartOnly(object):
            def start_renderer_warmup(self, *args, **kwargs):
                return {}

        self.assertFalse(renderer_warmup_supported(StartOnly()))
        self.assertFalse(renderer_warmup_state(StartOnly()))

    def test_a_report_as_a_plain_attribute_is_still_a_report(self):
        """CONTRACT.md section 10.2: a facade accessor may be data instead of a method."""
        session = _Report(dict(_RUNNING), method=False)
        self.assertTrue(renderer_warmup_supported(session))
        self.assertTrue(renderer_is_warming(session))
        reader = warmup_state_reader(session)
        self.assertTrue(callable(reader))
        # Re-read, not captured: the pump has to see the state change under it.
        session.state = dict(_READY)
        session.renderer_warmup_state = dict(session.state)
        self.assertEqual(dict(reader()), dict(_READY))
        self.assertFalse(renderer_is_warming(session))

    def test_running_is_read_from_either_key(self):
        for state, expected in (({"running": True}, True),
                                ({"state": "running"}, True),
                                ({"running": False, "state": "running"}, True),
                                ({"state": "ready"}, False),
                                ({"state": ""}, False),
                                ({}, False),
                                (None, False),
                                ("running", False),
                                ({"running": "yes"}, True)):
            self.assertEqual(warmup_is_running(state), expected, state)

    def test_a_session_without_the_release_door_is_started_immediately(self):
        """An arm nobody can release is a first frame waiting on a timeout."""
        class StartAndReport(object):
            """A session with the plain start door and the report, and no armed half."""

            def __init__(self, state: dict) -> None:
                self.state = dict(state)
                self.starts = 0

            def renderer_warmup_state(self) -> dict:
                return dict(self.state)

            def start_renderer_warmup(self, *args, **kwargs) -> dict:
                self.starts += 1
                return dict(self.state)

        session = StartAndReport(_RUNNING)
        self.assertFalse(warmup_release_supported(session))
        reply = arm_renderer_warmup(session)
        self.assertEqual(reply, dict(_RUNNING))
        self.assertEqual(session.starts, 1, "the fall-through never reached the start door")


# ---------------------------------------------------------------------------
# 2. the session side
# ---------------------------------------------------------------------------

@unittest.skipIf(HeadlessController is None, "atreeviewer.cli is not in this checkout")
class TestControllerWarmup(unittest.TestCase):
    """Arms, releases, idempotence, failures and the teardown the report has to survive."""

    def _session(self) -> object:
        session = HeadlessController(stub_renderer=True)
        self.addCleanup(session.dispose)
        return session

    def _arm(self, session) -> dict:
        report = session.arm_renderer_warmup()
        self.assertEqual(report["state"], "running", report)
        self.assertTrue(report["running"], report)
        self.assertTrue(report["armed"], report)
        return report

    def test_a_fresh_session_reports_no_warmup_at_all(self):
        session = self._session()
        state = session.renderer_warmup_state()
        self.assertEqual(state["state"], "", state)
        self.assertFalse(state["running"])
        self.assertFalse(state["armed"])
        self.assertFalse(state["ready"])
        self.assertEqual(state["thread"], "", state)

    def test_an_arm_parks_the_build_until_the_release(self):
        """The worker exists and reports running, and still does not touch the driver.

        This is the half of the fix a reviewer cannot see in the timing: parking has to
        be *parking*, so the assertion is that the renderer stays unbuilt for a window
        comfortably longer than a stub build takes.
        """
        session = self._session()
        self._arm(session)
        time.sleep(0.15)
        self.assertIsNone(session.renderer, "an armed warm-up built the renderer anyway")
        self.assertEqual(session.renderer_warmup_state()["armed"], True,
                         session.renderer_warmup_state())
        self.assertEqual(len(_warmup_threads()), 1, _warmup_threads())

        report = session.release_renderer_warmup()
        self.assertEqual(report["state"], "running", report)
        self.assertFalse(report["armed"], report)
        built = _wait_until(lambda: session.renderer is not None, timeout_s=5.0)
        state = session.renderer_warmup_state()
        self.assertTrue(built, state)
        self.assertEqual(state["state"], "ready", state)
        self.assertTrue(state["ready"], state)
        self.assertFalse(state["running"], state)
        self.assertFalse(state["armed"], state)
        self.assertIsNotNone(state["elapsed_ms"], state)
        self.assertEqual(state["thread"], WARMUP_THREAD_NAME, state)
        self.assertEqual(state["size"], [controller_module.WARMUP_WIDTH,
                                        controller_module.WARMUP_HEIGHT], state)

    def test_an_unreleased_arm_times_out_instead_of_losing_the_frame(self):
        """The arm is a favour to the UI thread, not a promise that can eat a first frame."""
        original = controller_module.WARMUP_ARM_TIMEOUT_S
        controller_module.WARMUP_ARM_TIMEOUT_S = 0.02
        try:
            session = self._session()
            self._arm(session)
            finished = _wait_until(
                lambda: session.renderer_warmup_state()["state"] == "ready",
                timeout_s=5.0)
            state = session.renderer_warmup_state()
            self.assertTrue(finished, state)
            self.assertIsNotNone(session.renderer, state)
        finally:
            controller_module.WARMUP_ARM_TIMEOUT_S = original

    def test_arming_twice_starts_one_thread(self):
        session = self._session()
        first = self._arm(session)
        second = session.arm_renderer_warmup()
        self.assertEqual(second["state"], "running", second)
        self.assertEqual(second["thread"], first["thread"], second)
        self.assertEqual(len(_warmup_threads()), 1, _warmup_threads())
        session.release_renderer_warmup()
        self.assertTrue(_wait_until(
            lambda: session.renderer_warmup_state()["state"] == "ready", timeout_s=5.0),
            session.renderer_warmup_state())
        # One worker did the build; the second call never made another one, and nothing
        # is left running once the report says ready.
        self.assertTrue(_wait_until(lambda: not _warmup_threads(), timeout_s=2.0),
                        _warmup_threads())

    def test_a_renderer_that_exists_needs_no_warmup(self):
        """An injected frame source is already built: report ready, spawn nothing."""
        class Source(object):
            def resize(self, width, height):
                pass

        source = Source()
        session = HeadlessController(renderer=source)
        self.addCleanup(session.dispose)
        report = session.start_renderer_warmup()
        self.assertEqual(report["state"], "ready", report)
        self.assertTrue(report["ready"], report)
        self.assertFalse(report["running"], report)
        self.assertFalse(report["armed"], report)
        self.assertEqual(report["thread"], "", report)
        self.assertIs(session.renderer, source)
        self.assertEqual(_warmup_threads(), [])

    def test_a_broken_driver_is_a_report_not_a_crash(self):
        """A worker whose build raises leaves the frame door standing and says why."""
        session = self._session()

        def explode(width, height):
            raise RuntimeError("no wgpu device for this test")

        session._create_renderer = explode
        self._arm(session)
        session.release_renderer_warmup()
        failed = _wait_until(
            lambda: session.renderer_warmup_state()["state"] == "failed", timeout_s=5.0)
        state = session.renderer_warmup_state()
        self.assertTrue(failed, state)
        self.assertIn("RuntimeError", state["error"], state)
        self.assertFalse(state["ready"], state)
        self.assertFalse(state["running"], state)
        self.assertIsNone(session.renderer, state)
        # And the pump stops parking on it: the inline path is still available.
        self.assertFalse(renderer_is_warming(session), state)

    def test_a_dead_thread_stops_parking_the_pump(self):
        """A worker that vanished without writing its outcome is not "still running".

        Reporting it as running would hold the viewport parked on a build that can never
        finish, which is a worse window than the freeze this feature replaced.
        """
        session = self._session()
        finished = threading.Thread(target=lambda: None, name=WARMUP_THREAD_NAME)
        finished.start()
        finished.join()
        session._warmup = {
            "state": "running",
            "error": "",
            "started": time.perf_counter(),
            "elapsed_ms": None,
            "size": (640, 480),
            "go": None,
            "thread": finished,
        }
        state = session.renderer_warmup_state()
        self.assertEqual(state["state"], "failed", state)
        self.assertIn("without a renderer", state["error"], state)
        self.assertFalse(state["running"], state)
        self.assertIsNotNone(state["elapsed_ms"], state)

    def test_dispose_wakes_a_parked_worker_and_leaves_nothing_behind(self):
        """Teardown has to end the wait, not inherit it.

        ``dispose`` marks the session closed, wakes the parked worker, joins it and only
        then drops the renderer; the case asserts the whole order by outcome -- a bounded
        teardown, no live worker, and no renderer built into a closed session.
        """
        session = HeadlessController(stub_renderer=True)
        self._arm(session)
        self.assertTrue(_warmup_threads(), "the worker never started")
        started = time.perf_counter()
        session.dispose()
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        self.assertLess(elapsed_ms, 1000.0, "dispose waited on something it should wake")
        gone = _wait_until(lambda: not _warmup_threads(), timeout_s=2.0)
        self.assertTrue(gone, _warmup_threads())
        self.assertIsNone(session.renderer)
        self.assertEqual(session.renderer_warmup_state()["state"], "",
                         session.renderer_warmup_state())

    def test_the_report_is_json_safe_ascii(self):
        """``stats`` and the CLI envelope publish this dict, so it has to survive both."""
        session = self._session()
        report = self._arm(session)
        session.release_renderer_warmup()
        _wait_until(lambda: session.renderer_warmup_state()["state"] == "ready",
                    timeout_s=5.0)
        for state in (report, session.renderer_warmup_state()):
            self.assertEqual(json.loads(json.dumps(state)), state, state)
            self.assertTrue(state["thread"] in ("", WARMUP_THREAD_NAME), state)
            text = "%r" % (state,)
            self.assertTrue(all(ord(char) < 128 for char in text), text)


# ---------------------------------------------------------------------------
# 3. the pump side
# ---------------------------------------------------------------------------

class _Injected(object):
    """A frame source the tab holds directly, so nothing can be building behind it."""

    def render(self, *args, **kwargs) -> dict:
        return {"cpu_ms": 0.0}

    def resize(self, *args, **kwargs) -> None:
        pass

    def dispose(self) -> None:
        pass


class TestViewportWarmupGate(unittest.TestCase):
    """The other half of the deal: park the tick, keep the obligation, never hang on it."""

    def setUp(self) -> None:
        _app()
        self.tabs: list = []

    def tearDown(self) -> None:
        for tab in self.tabs:
            try:
                tab.dispose()
            except Exception:  # pragma: no cover - teardown may not fail a case
                pass
        _pump(2)
        for tab in self.tabs:
            _destroy(tab)
        self.tabs = []

    def _tab(self, controller=None, renderer=None) -> ViewportTab:
        """A visible viewport with a mounted target and a timer nobody has to wait for.

        The pump interval is pushed out so that only :meth:`ViewportTab.step` drives ticks:
        every case below counts asks and attempts, and a stray ``QTimer`` tick landing
        between two assertions would be a third actor with an opinion about them.
        """
        tab = ViewportTab()
        self.tabs.append(tab)
        tab.set_pump_interval_ms(60000.0)
        if controller is not None:
            tab.set_controller(controller)
        if renderer is not None:
            tab.set_renderer(renderer)
        tab.resize(320, 240)
        tab.attach_canvas(QWidget())
        tab.show()
        _pump(2)
        tab.set_pump_interval_ms(60000.0)
        tab.request_base_frame("warm-up case", rearm=True)
        return tab

    def test_a_pump_parks_while_the_renderer_is_building(self):
        """A parked burst asks for nothing and says why, with its obligation intact.

        The burst is deliberately longer than :data:`FIRST_FRAME_ATTEMPTS`: eight refused
        asks is what the old inline path produced while it sat inside the driver, and the
        point of the gate is that waiting is not the same as failing.
        """
        session = _Report(dict(_RUNNING))
        tab = self._tab(controller=session)
        before = tab.frame_requests()
        tab._needs_render = False  # the ask must survive the burst on the park's own doing
        for _ in range(FIRST_FRAME_ATTEMPTS * 2):
            tab.step(1)
        state = tab.base_frame_state()
        self.assertEqual(state["owed"], 1, state)
        self.assertEqual(state["settled"], "", state)
        self.assertEqual(state["attempts"], 0, state)
        self.assertEqual(state["gate"], status_text.RENDERER_WARM_GATE, state)
        self.assertEqual(tab.frame_requests(), before,
                         "a parked tick still asked the frame source for a frame")
        self.assertEqual(tab.idle_note(), status_text.RENDERER_WARMING, tab.snapshot())
        self.assertTrue(tab._warm_holding, state)
        self.assertTrue(tab._needs_render,
                        "the park dropped the request instead of holding it")
        self.assertGreater(session.reads, 0, "the gate never read the report")

    def test_the_tick_that_finds_the_renderer_stops_parking(self):
        session = _Report(dict(_RUNNING))
        tab = self._tab(controller=session)
        tab.step(2)
        self.assertEqual(tab.base_frame_state()["gate"],
                         status_text.RENDERER_WARM_GATE, tab.base_frame_state())
        session.state = dict(_READY)
        before = tab.frame_requests()
        tab.step(1)
        state = tab.base_frame_state()
        self.assertFalse(tab._warm_holding, state)
        self.assertEqual(state["gate"], "", state)
        self.assertNotEqual(tab.idle_note(), status_text.RENDERER_WARMING, tab.snapshot())
        self.assertGreater(tab.frame_requests(), before,
                           "the pump stayed parked on a report that said ready")
        self.assertGreaterEqual(state["attempts"], 1, state)

    def test_a_long_park_leaves_the_whole_window_to_the_first_real_ask(self):
        """The wait may not be charged to the CONTRACT.md 10.20 budget.

        :data:`viewport_tab.FIRST_FRAME_BUDGET_MS` is tightened for the case instead of the
        park being made longer -- the wait this feature exists for is seconds, and the suite
        may not pay them.  A parked tick returns before the budget is ever looked at, and the
        tick that finds the renderer there re-opens the window from zero, so that ask still
        has all 20 ms and all eight attempts in front of it.  Without the reset this same
        step settles the obligation as ``refused`` for a frame the tab never got to want.
        """
        original = viewport_tab_module.FIRST_FRAME_BUDGET_MS
        viewport_tab_module.FIRST_FRAME_BUDGET_MS = 20.0
        try:
            session = _Report(dict(_RUNNING))
            tab = self._tab(controller=session)
            for _ in range(4):
                tab.step(1)
                time.sleep(0.02)
            self.assertEqual(tab.base_frame_state()["owed"], 1, tab.base_frame_state())
            session.state = dict(_READY)
            tab.step(1)
            state = tab.base_frame_state()
            self.assertGreater(tab.frame_requests(), 0, state)
            self.assertLess(state["attempts"], FIRST_FRAME_ATTEMPTS, state)
            self.assertEqual(state["settled"], "", state)
        finally:
            viewport_tab_module.FIRST_FRAME_BUDGET_MS = original

    def test_a_park_is_not_reported_as_idle(self):
        """Waiting for a renderer is work, so the HUD may not say IDLE behind it.

        The idle line and the pump's own stay-awake flag both hang off
        :attr:`ViewportTab._last_activity`, which is why the parked tick goes through
        :meth:`ViewportTab.mark_dirty` instead of setting its two fields by hand.
        """
        session = _Report(dict(_RUNNING))
        tab = self._tab(controller=session)
        tab.set_idle_ms(5.0)
        tab.overlay.set_idle(True)
        time.sleep(0.02)
        tab.step(1)
        self.assertFalse(tab._idle_elapsed(), tab.snapshot())
        self.assertFalse(tab.overlay.is_idle(), tab.snapshot())

    def test_a_session_without_the_door_keeps_the_inline_path(self):
        """No report, no gate: an older session has to draw exactly the way it did."""
        session = FakeController(4)
        tab = self._tab(controller=session)
        self.assertFalse(tab._renderer_warming())
        self.assertIsNone(tab._warm_probe[1], tab._warm_probe)
        self.assertFalse(tab._hold_for_renderer())
        before = tab.frame_requests()
        tab.step(1)
        self.assertGreater(tab.frame_requests(), before,
                           "a session without the warm-up doors was gated anyway")
        self.assertEqual(tab.base_frame_state()["gate"], "", tab.base_frame_state())
        self.assertNotEqual(tab.idle_note(), status_text.RENDERER_WARMING, tab.snapshot())

    def test_an_injected_renderer_is_never_a_build_in_progress(self):
        """The tab holds its own frame source, so a controller report is not its business."""
        session = _Report(dict(_RUNNING))
        tab = self._tab(controller=session, renderer=_Injected())
        self.assertFalse(tab._renderer_warming())
        self.assertFalse(tab._hold_for_renderer())
        self.assertEqual(session.reads, 0,
                         "the pump read a warm-up report it cannot possibly need")

    def test_the_report_door_is_resolved_once_per_controller(self):
        """The pump reads the report every tick, so the name hunt may not be part of it."""
        session = _Report(dict(_RUNNING))
        tab = self._tab(controller=session)
        tab.step(1)
        reader = tab._warm_probe[1]
        self.assertTrue(callable(reader), tab._warm_probe)
        reads = session.reads
        tab.step(1)
        self.assertIs(tab._warm_probe[1], reader, "the door was hunted again on a later tick")
        self.assertEqual(session.reads, reads + 1,
                         "one tick cost more than one read of the report")
        other = _Report(dict(_READY))
        tab.set_controller(other)
        tab.step(1)
        self.assertIs(tab._warm_probe[0], other, tab._warm_probe)
        self.assertFalse(tab._renderer_warming(), other.state)

    def test_the_wait_reads_as_a_wait(self):
        """Neither a renderer that failed nor an empty session -- a state with a name."""
        warming = status_text.RENDERER_WARMING
        gate = status_text.RENDERER_WARM_GATE
        self.assertTrue(warming and gate)
        self.assertNotEqual(warming, gate)
        self.assertNotIn(status_text.RENDER_FAILED, warming)
        self.assertNotIn(status_text.NO_ASSET, warming)
        strings = status_text.fallback_strings()
        self.assertEqual(strings["renderer_warming"], warming)
        self.assertEqual(strings["renderer_warm_gate"], gate)
        for text in (warming, gate):
            self.assertTrue(all(ord(char) < 128 for char in text), text)

    @unittest.skipIf(HeadlessController is None, "atreeviewer.cli is not in this checkout")
    def test_a_real_session_and_a_real_tab_share_the_report(self):
        """The seam the whole fix rests on, with both sides real.

        An armed ``HeadlessController`` parks a live ``ViewportTab`` through nothing but
        its own report, and the same tab resumes -- and gets its frame -- the moment the
        session says ready.  A facade mismatch anywhere in the chain shows up here as a
        tab that drew while the worker was still inside the driver, or as a pump that
        parked on a finished build.
        """
        session = HeadlessController(stub_renderer=True)
        self.addCleanup(session.dispose)
        report = session.arm_renderer_warmup()
        self.assertTrue(report["armed"], report)
        tab = self._tab(controller=session)
        tab.step(1)
        state = tab.base_frame_state()
        self.assertEqual(state["gate"], status_text.RENDERER_WARM_GATE, state)
        self.assertEqual(tab.frame_requests(), 0, state)
        session.release_renderer_warmup()
        self.assertTrue(_wait_until(lambda: session.renderer is not None, timeout_s=5.0),
                        session.renderer_warmup_state())
        tab.step(1)
        state = tab.base_frame_state()
        self.assertEqual(state["gate"], "", state)
        self.assertGreater(tab.frame_requests(), 0, state)


# ---------------------------------------------------------------------------
# 4. the launch
# ---------------------------------------------------------------------------

class _FramesOwed(object):
    """A frame source that reports an ARP accumulation still filling.

    Only the door the tab asks is modelled here; ``render`` and ``resize`` exist so the
    same object can be mounted as the tab's renderer without a second stand-in.
    """

    def __init__(self, wanted=3, raises=False):
        self.wanted = wanted
        self.raises = raises
        self.reads = 0

    def convergence_frames_needed(self) -> int:
        self.reads += 1
        if self.raises:
            raise RuntimeError("no accumulation to report")
        return self.wanted

    def render(self, *args, **kwargs) -> dict:
        return {"cpu_ms": 0.0}

    def resize(self, *args, **kwargs) -> None:
        pass

    def dispose(self) -> None:
        pass


class TestArpConvergencePump(unittest.TestCase):
    """SPEC 7.2's half of the idle-halt deal: an accumulation gets its frames, then stops.

    ``_pump_arp_convergence`` runs at the end of every frame that drew and decides whether
    to re-arm the tab. Three things are worth pinning, none of which needs a device: the
    counters a run leaves behind, the cap that hands the frame back to the ordinary idle
    halt so a pipeline that never converges cannot keep a window spinning forever, and the
    rule that a frame source which does not answer is treated as owing nothing -- which is
    what keeps an ARP-off session behaving exactly as it did before the door existed.
    """

    def setUp(self) -> None:
        _app()
        self.tabs: list = []

    def tearDown(self) -> None:
        for tab in self.tabs:
            try:
                tab.dispose()
            except Exception:  # pragma: no cover - teardown may not fail a case
                pass
        _pump(2)
        for tab in self.tabs:
            _destroy(tab)
        self.tabs = []

    def _tab(self, renderer=None) -> ViewportTab:
        """A mounted, visible viewport whose timer will never fire on its own."""
        tab = ViewportTab()
        self.tabs.append(tab)
        tab.set_pump_interval_ms(60000.0)
        if renderer is not None:
            tab.set_renderer(renderer)
        tab.resize(320, 240)
        tab.attach_canvas(QWidget())
        tab.show()
        _pump(2)
        tab.set_pump_interval_ms(60000.0)
        return tab

    def test_a_frame_source_that_ows_frames_re_arms_the_ask(self):
        tab = self._tab(renderer=_FramesOwed(wanted=3))
        tab._needs_render = False
        tab._pump.stop_pump()
        tab._pump_arp_convergence()
        state = tab.arp_convergence_state()
        self.assertTrue(state["pending"], state)
        self.assertEqual(1, state["frames"], state)
        self.assertEqual(0, state["stops"], state)
        self.assertTrue(tab._needs_render,
                        "the pump recorded the debt but never re-armed the request")
        self.assertTrue(tab._pump.isActive(),
                        "the request stands but nothing is going to collect it")

    def test_the_first_holder_with_a_door_decides(self):
        """The tab's own renderer is asked before the controller's, and the walk stops."""
        direct = _FramesOwed(wanted=1)
        owned = _FramesOwed(wanted=7)
        tab = self._tab(renderer=direct)
        tab._facade = owned

        class _Facade(object):
            def convergence_frames_needed(self_inner) -> int:
                owned.reads += 1
                return 7

        tab._facade = _Facade()
        self.assertEqual(1, tab._arp_frames_wanted(),
                         "the holder order does not match the documented walk")
        self.assertEqual(0, owned.reads, "a holder behind the answer was still asked")

    def test_a_filled_history_closes_the_run_with_a_sentence(self):
        source = _FramesOwed(wanted=4)
        tab = self._tab(renderer=source)
        for _ in range(2):
            tab._pump_arp_convergence()
        self.assertEqual(2, tab.arp_convergence_state()["frames"],
                         tab.arp_convergence_state())
        source.wanted = 0
        tab._pump_arp_convergence()
        state = tab.arp_convergence_state()
        self.assertFalse(state["pending"], state)
        self.assertIn("arp history filled after 2 kept-alive frames", state["note"], state)
        self.assertEqual(0, state["frames"], "the run counter outlived the run")

    def test_the_ask_cap_hands_the_frame_back_to_the_idle_halt(self):
        """A pipeline that never converges must not keep a window asking forever."""
        tab = self._tab(renderer=_FramesOwed(wanted=5))
        for _ in range(viewport_tab_module.ARP_CONVERGENCE_ASKS + 4):
            tab._pump_arp_convergence()
        state = tab.arp_convergence_state()
        self.assertEqual(viewport_tab_module.ARP_CONVERGENCE_ASKS, state["frames"], state)
        self.assertEqual(state["limit"], state["frames"], state)
        self.assertEqual(1, state["stops"], state)
        self.assertFalse(state["pending"], state)
        self.assertIn("idle halt stands", state["note"], state)

    def test_a_source_without_the_door_owes_nothing_and_says_nothing(self):
        """The ARP-off shape: no door, no counters, no note, no extra ask."""
        tab = self._tab(renderer=_Injected())
        before = tab.frame_requests()
        tab._needs_render = False
        self.assertEqual(0, tab._arp_frames_wanted())
        tab._pump_arp_convergence()
        self.assertFalse(tab._needs_render,
                         "an unanswered door still re-armed the tab")
        self.assertEqual(
            {"pending": False, "frames": 0, "stops": 0,
             "limit": viewport_tab_module.ARP_CONVERGENCE_ASKS, "note": ""},
            tab.arp_convergence_state())
        self.assertEqual(before, tab.frame_requests(),
                         "a frame source that never answered was kept alive anyway")

    def test_a_door_that_raises_or_answers_nonsense_owes_nothing(self):
        for source in (_FramesOwed(raises=True), _FramesOwed(wanted=-3),
                       _FramesOwed(wanted="three"), _FramesOwed(wanted=None)):
            tab = self._tab(renderer=source)
            try:
                self.assertEqual(0, tab._arp_frames_wanted(), source.wanted)
                tab._pump_arp_convergence()
            finally:
                tab.dispose()
                _pump(1)
                _destroy(tab)
                self.tabs.remove(tab)
        self.assertEqual([], self.tabs, "a case leaked its viewport")

    def test_the_state_is_json_safe_and_the_note_is_one_ascii_line(self):
        tab = self._tab(renderer=_FramesOwed(wanted=9))
        for _ in range(viewport_tab_module.ARP_CONVERGENCE_ASKS + 1):
            tab._pump_arp_convergence()
        state = tab.arp_convergence_state()
        self.assertEqual({"pending", "frames", "stops", "limit", "note"}, set(state))
        pump = tab.arp_pump_state()
        self.assertEqual({"needed", "settled_at", "declined", "inline", "asked",
                          "last_wanted", "short_wanted", "read_note"}, set(pump))
        json.dumps(pump)
        # No paint asked for a read here, so nothing was read short: the disclosure sentence is
        # gated on a declined readback, not on the countdown standing above zero.
        self.assertEqual("", pump["read_note"], pump)
        json.dumps(state)
        self.assertTrue(state["note"].isascii(), state["note"])
        self.assertNotIn("\n", state["note"], state["note"])

    def test_the_pump_is_read_once_per_drawn_frame_and_nowhere_else(self):
        """The call site is the promise; a second one would double-count every frame.

        Read out of the source with ``ast`` rather than by monkeypatching a tick, because
        no case in this file can draw a real frame without a device.
        """
        with open(viewport_tab_module.__file__, "r", encoding="utf-8") as handle:
            tree = ast.parse(handle.read(), filename=viewport_tab_module.__file__)
        sites = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef):
                continue
            for call in ast.walk(node):
                if isinstance(call, ast.Call):
                    name = getattr(call.func, "attr", None) or getattr(
                        call.func, "id", None)
                    if name == "_pump_arp_convergence":
                        sites.append(node.name)
        self.assertEqual(["_apply_frame"], sites,
                         "the pump is not read at the end of a drawn frame")


class TestLaunchWarmup(unittest.TestCase):
    """:mod:`atreeviewer.app` decides who waits, and only for a launch a person watches."""

    def test_a_scripted_launch_neither_arms_nor_releases(self):
        """A child measured against inline timings must not change what it measures.

        Every self test and acceptance launch passes ``--exit-after`` (and an offscreen
        launch with no switch lands on ``UNATTENDED_EXIT_MS``), so the gate that keeps the
        warm-up away from them is load bearing for the suite's timings, not decoration.
        """
        session = _Report(dict(_RUNNING))
        self.assertEqual(app_module.warm_renderer(session, 350), {})
        self.assertEqual(app_module.release_warmup(session, 350), {})
        self.assertEqual((session.arms, session.starts, session.releases), (0, 0, 0))

    def test_a_human_launch_arms_and_then_releases(self):
        session = _Report(dict(_RUNNING))
        self.assertEqual(app_module.warm_renderer(session, 0), dict(_RUNNING))
        self.assertEqual(session.arms, 1, session.starts)
        self.assertEqual(app_module.release_warmup(session), dict(_RUNNING))
        self.assertEqual(session.releases, 1)

    def test_a_session_without_the_doors_is_left_alone(self):
        for session in (None, object(), FakeController(4)):
            self.assertEqual(app_module.warm_renderer(session, 0), {}, session)
            self.assertEqual(app_module.release_warmup(session, 0), {}, session)

    def test_no_launch_line_raises_for_a_controller_that_refuses(self):
        """A warm-up that cannot start is the ordinary startup path, not a failed window."""
        class Exploding(object):
            def renderer_warmup_state(self):
                return dict(_RUNNING)

            def arm_renderer_warmup(self, *args, **kwargs):
                raise RuntimeError("no wgpu device")

            def release_renderer_warmup(self):
                raise RuntimeError("no wgpu device")

        self.assertEqual(app_module.warm_renderer(Exploding(), 0), {})
        self.assertEqual(app_module.release_warmup(Exploding(), 0), {})

    def test_the_order_inside_run_gui_is_the_fix(self):
        """Arm before the window exists, release after ``show()`` has returned.

        Neither half is visible at a glance and both are measurable: the reason is in the
        module docstring (an import storm shares the interpreter with another one), so this
        reads the source rather than trusting the comment above the call.
        """
        source = inspect.getsource(app_module.run_gui)
        delay = source.index("_exit_after_ms(args)")
        arm = source.index("warm_renderer(controller")
        build = source.index("make_window(controller")
        show = source.index("window.show()")
        release = source.index("release_warmup(controller")
        self.assertLess(delay, arm, "the warm-up no longer knows if a script owns the launch")
        self.assertLess(arm, build, "the pump cannot park a build that starts after the window")
        self.assertLess(show, release, "the build would compete with window construction again")

    def test_launch_once_keeps_the_inline_build(self):
        """A one-shot render has no window to keep responsive and no pump to park."""
        source = inspect.getsource(app_module.launch_once)
        self.assertNotIn("warm_renderer", source)
        self.assertNotIn("release_warmup", source)

    def test_the_doors_are_exported(self):
        for name in ("warm_renderer", "release_warmup"):
            self.assertIn(name, app_module.__all__)
            self.assertTrue(callable(getattr(app_module, name)), name)


if __name__ == "__main__":  # pragma: no cover - direct run
    _app()
    unittest.main(verbosity=2)
