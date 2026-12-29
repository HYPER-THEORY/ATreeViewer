"""The viewport presents a frame without buying its history, and the pump buys it instead.

``tests/test_advrender_host_cost.py`` pins the seam half of the lag fix: ``read_pixels`` now
takes ``converge=False`` and says so in ``stats()`` when the picture it hands back is short of
its accumulation.  That half is worthless on its own -- the window presents through a pixel
readback on every frame, so until the *caller* declines the catch-up the live path still draws
up to 32 whole ARP frames inside the paint.  Measured on the cherry tree through a real
``MainWindow`` -- 1280x720 logical, 2240x1124 physical at this box's 1.75 device pixel ratio, six
seconds of continuous orbit, card warm: the inline route presented 11 to 12 frames in that window
(1.8 to 2.0 a second, 500 to 545 ms per frame) with 477 ms of every 507 ms tick spent inside
``_arp_converge``, while this branch presents 151 to 159 frames (25 to 27 a second, 38 to 40 ms)
with ``_arp_converge`` never called at all.  ``last_frame_ms`` reads 15 to 20 ms on both arms,
which is the original complaint.  Reproduce with
``tools/window_frame_time.py --arp on --arm mesh --seconds 6 --settle 4 [--inline-converge]``.

This file pins the caller half, in the only form that does not need a device:

* The presentation read declines.  A blit against a frame source that knows the keyword asks for
  its pixels with ``converge=False`` and never with ``converge=True``; a source that does not know
  it is called exactly as it always was, and the shortfall is *counted* rather than assumed away.
* A read that declines is not memoized against the frame, so the next tick reads the device rather
  than a stale array of a history that has since filled.
* An export still converges.  ``capture_png`` has no pump, so the route it falls back to must keep
  asking for the settled picture.
* The pump actually pumps.  One accumulation frame per tick, the countdown going down, the run
  closing with a sentence, and -- the bug the decline exposed -- a long drag must not spend the
  ask budget so that a camera which then stands still is never filled.
* The HUD reads the milliseconds a frame costs.  ``presented_frame_ms`` covers the tab's own tail
  (readback, bitmap push, re-arm) on top of the render reply, and it is the number written to the
  overlay; ``last_frame_ms`` keeps its narrower meaning because the acceptance tool samples that.
* A picture that is still short admits it.  The tab pins one sentence on the first declined read
  of a run, publishes it in the tick that earned it, and drops it in the tick that fills the
  history -- the renderer's own lane line cannot do this work because the controller copies the
  lane before the read that moves it.

No pytest (contract 7), ASCII only, no device: a stand-in frame source counts the calls, which is
the invariant.  The picture itself is evidenced with real frames in ``cache/host/``.
"""

from __future__ import annotations

import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_PKG_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)

from PySide6.QtCore import QEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from atreeviewer.ui import viewport_tab as viewport_tab_module  # noqa: E402
from atreeviewer.ui.viewport_tab import ViewportTab  # noqa: E402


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
    """Flush the deferred deletes by hand; these cases never run an event loop."""
    application = _app()
    for widget in widgets:
        if widget is None:
            continue
        try:
            widget.setParent(None)
            widget.deleteLater()
        except RuntimeError:  # pragma: no cover - wrapper already dead
            continue
    application.sendPostedEvents(None, QEvent.DeferredDelete)


class _Source(object):
    """A frame source with the three doors this lane uses, counting every call.

    ``wanted`` is the accumulation countdown, walked down one per drawn frame the way a real
    TAA history does.  ``pixels`` is the one array shape the bitmap route accepts.
    """

    def __init__(self, wanted: int = 4, keyword: bool = True, rows: int = 4) -> None:
        import numpy

        self.wanted = int(wanted)
        self.keyword = bool(keyword)
        self.pixels = numpy.zeros((rows, rows, 4), dtype=numpy.uint8)
        self.converge_calls = []
        self.bare_calls = 0
        self.frames = 0
        self.reads = 0

    # -- frame door -------------------------------------------------------
    def render(self, *args, **kwargs) -> dict:
        self.frames += 1
        if self.wanted > 0:
            self.wanted -= 1
        return {"ms": 1.0, "cpu_ms": 1.0}

    def resize(self, *args, **kwargs) -> None:
        pass

    def dispose(self) -> None:
        pass

    # -- readback door ----------------------------------------------------
    def convergence_frames_needed(self) -> int:
        self.reads += 1
        return int(self.wanted)

    def read_pixels(self, refresh: bool = False, converge: bool = True) -> "object":
        if self.keyword:
            self.converge_calls.append(bool(converge))
        return self.pixels


class _BareSource(_Source):
    """A frame source whose readback has no ``converge`` keyword (a stand-in, an old door)."""

    def read_pixels(self):  # noqa: D102 - deliberately keyword-less
        self.bare_calls += 1
        return self.pixels


class _BitmapContext(object):
    """The one door :meth:`ViewportTab._blit_bitmap` uses, counting what it was handed."""

    def __init__(self) -> None:
        self.pushes = []

    def set_bitmap(self, array) -> None:
        self.pushes.append(array)


class _Canvas(QWidget):
    """A widget that offers a bitmap context, which is the route a real window settles on.

    A bare ``QWidget`` has no context at all, and the tab then reports ``canvas_present``
    ``"none"`` and never blits -- which would let every case below pass while presenting nothing.
    No frame source here publishes a device, so the wgpu route is skipped for the same reason it
    is skipped in a headless test run, and the bitmap route is decided.
    """

    def __init__(self, parent=None) -> None:
        QWidget.__init__(self, parent)
        self.context = _BitmapContext()
        self.updates = 0

    def get_bitmap_context(self):  # noqa: D102 - rendercanvas' own name
        return self.context

    def update(self, *args) -> None:
        self.updates += 1


class _TabCase(unittest.TestCase):
    """A visible tab on a bitmap route, driven only by hand."""

    def setUp(self) -> None:
        _app()
        self.tabs = []
        self.canvases = []

    def tearDown(self) -> None:
        for tab in self.tabs:
            try:
                tab.dispose()
            except Exception:  # pragma: no cover - teardown may not fail a case
                pass
        _pump(2)
        for tab in self.tabs:
            _destroy(tab)
        for canvas in self.canvases:
            _destroy(canvas)
        self.tabs = []
        self.canvases = []

    def _tab(self, source) -> ViewportTab:
        tab = ViewportTab()
        self.tabs.append(tab)
        tab.set_pump_interval_ms(60000.0)
        tab.set_renderer(source)
        tab.resize(64, 48)
        canvas = _Canvas()
        canvas.resize(64, 48)
        canvas.show()
        self.canvases.append(canvas)
        tab.attach_canvas(canvas)
        tab.show()
        _pump(2)
        tab.set_pump_interval_ms(60000.0)
        # The route has to be the one the window really uses; a fixture that silently
        # settles on "none" would pass every case below without presenting anything.
        tab.step(1)
        self.assertEqual("bitmap", tab.snapshot().get("canvas_present"),
                         "the fixture is not on the blit route: %r" % (tab.canvas_note(),))
        return tab


class TestPresentationDeclines(_TabCase):
    """The blit asks for the picture, not for the history behind it."""

    def test_a_presented_frame_reads_with_converge_false(self):
        source = _Source(wanted=4)
        tab = self._tab(source)
        before = len(source.converge_calls)
        tab.step(1)
        self.assertGreater(len(source.converge_calls), before,
                           "the blit never reached a readback that takes the keyword")
        self.assertIn(False, source.converge_calls[before:],
                      "the presentation asked the renderer to catch the history up inline")
        self.assertNotIn(True, source.converge_calls[before:],
                         "one presented frame asked for a settled picture as well")

    def test_the_decline_is_counted_and_the_fallback_is_not_hidden(self):
        """A source with the door gets declined; a source without it is counted as inline."""
        honored = _Source(wanted=0)
        tab = self._tab(honored)
        tab.step(2)
        state = tab.arp_pump_state()
        self.assertGreater(state["declined"], 0, state)
        self.assertEqual(0, state["inline"], state)

    def test_a_source_without_the_keyword_is_still_read(self):
        """No picture may be lost to a door that has not grown the keyword."""
        source = _BareSource(wanted=0)
        tab = self._tab(source)
        tab.step(2)
        self.assertGreater(source.bare_calls, 0, "a keyword-less door was never called")
        self.assertGreater(tab.presented_frames(), 0, tab.snapshot())
        state = tab.arp_pump_state()
        self.assertEqual(0, state["declined"], state)
        self.assertGreater(state["inline"], 0,
                           "a blit that could not decline reported no shortfall: %r" % (state,))

    def test_the_shipped_renderer_still_declares_the_keyword(self):
        """The decline is only live while the door the window uses advertises ``converge``.

        Every case above exercises a stand-in, so none of them can notice the real renderer
        becoming unrecognisable to :meth:`ViewportTab._converge_honored`, which decides by reading
        a *signature*.  A ``*args, **kwargs`` shim over ``read_pixels`` -- a profiler, a logging
        decorator, a measurement harness that wraps the class -- hides the keyword, the tab falls
        back to the old call, and the whole accumulation history goes back inside the paint without
        a single assertion here failing.  ``tools/window_frame_time.py`` did exactly that and
        reported 2 frames a second on the branch that presents 25, which is why the tool wraps with
        ``functools.wraps`` and why this pin exists.
        """
        import inspect

        from atreeviewer.render.renderer import ViewerRenderer

        tab = self._tab(_Source(wanted=0))
        params = inspect.signature(ViewerRenderer.read_pixels).parameters
        self.assertIn("converge", params,
                      "read_pixels lost the keyword the presentation read depends on")
        self.assertTrue(ViewportTab._converge_honored(tab, ViewerRenderer,
                                                      ViewerRenderer.read_pixels),
                        "the tab would call the shipped renderer the old way")

    def test_a_declined_read_is_not_memoized_against_the_frame(self):
        """Two ticks of one frame number must not share an array of a filling history."""
        source = _Source(wanted=0)
        tab = self._tab(source)
        tab._blit_frame = -1
        tab._frame_count = 7
        first = tab._readback_array(converge=False)
        second = tab._readback_array(converge=False)
        self.assertEqual([False, False], source.converge_calls[-2:],
                         "a declined read was served from the frame memo")
        self.assertIs(first, second, "the source's own per-frame memo is what should repeat")

    def test_an_export_still_asks_for_the_settled_picture(self):
        """``capture_png`` has no pump, so the array it falls back to must converge."""
        source = _Source(wanted=0)
        tab = self._tab(source)
        tab._readback_memo = None
        array, note = tab._capture_array()
        self.assertIsNotNone(array, note)
        self.assertIn(True, source.converge_calls,
                      "an export declined the catch-up it has no pump to repay")


class TestHudReadsTheFrameCost(_TabCase):
    """The number on screen is the number the window paid."""

    def test_the_overlay_prints_the_presented_cost_not_the_encode(self):
        source = _Source(wanted=0)
        tab = self._tab(source)
        tab.step(1)
        snapshot = tab.snapshot()
        self.assertGreater(tab.presented_frame_ms(), 0.0, snapshot)
        self.assertEqual(round(tab.presented_frame_ms(), 2),
                         round(float(tab.overlay.frame_ms()), 2),
                         "the HUD is printing a different quantity than presented_frame_ms")
        self.assertGreaterEqual(tab.presented_frame_ms(), float(snapshot["last_ms"]) - 0.001,
                                "a presented frame costs less than its own render call?")

    def test_the_two_clocks_are_separate_snapshot_fields(self):
        source = _Source(wanted=0)
        tab = self._tab(source)
        tab.step(1)
        snapshot = tab.snapshot()
        for key in ("last_ms", "presented_ms", "arp_convergence", "arp_pump"):
            self.assertIn(key, snapshot, "snapshot lost %r" % (key,))
        self.assertIn("declined", snapshot["arp_pump"], snapshot["arp_pump"])

    def test_no_frame_means_no_milliseconds(self):
        tab = self._tab(_Source(wanted=0))
        tab._frame_count = 0
        self.assertEqual(0.0, tab.presented_frame_ms())


class TestPumpFillsTheHistory(_TabCase):
    """Once the blit declines, the pump is the only thing left that can converge a still frame."""

    def test_the_countdown_reaches_zero_within_the_ask_cap(self):
        source = _Source(wanted=viewport_tab_module.ARP_CONVERGENCE_ASKS - 8)
        tab = self._tab(source)
        frames_at_start = source.frames
        ticks = 0
        while tab._arp_frames_wanted() > 0 and ticks < viewport_tab_module.ARP_CONVERGENCE_ASKS:
            tab.step(1)
            ticks += 1
        self.assertEqual(0, tab._arp_frames_wanted(),
                         "the pump did not fill the history: %d ticks, %r"
                         % (ticks, tab.arp_convergence_state()))
        self.assertLessEqual(ticks, viewport_tab_module.ARP_CONVERGENCE_ASKS,
                             tab.arp_convergence_state())
        self.assertEqual(ticks, source.frames - frames_at_start,
                         "a tick drew more than one accumulation frame")
        state = tab.arp_convergence_state()
        self.assertFalse(state["pending"], state)
        self.assertIn("arp history filled", state["note"], state)
        self.assertEqual(0, state["stops"], state)
        pump = tab.arp_pump_state()
        self.assertEqual(0, pump["needed"], pump)
        self.assertEqual(int(tab.snapshot()["frames"]), pump["settled_at"],
                         "settled_at does not name the frame that filled it: %r" % (pump,))

    def test_a_saturated_drag_still_fills_the_frame_it_left_behind(self):
        """The regression the decline exposed.

        A drag longer than the cap used to leave ``_arp_convergence_frames`` pinned at the limit,
        because only a run that ended in "history full" cleared it.  With the presentation read no
        longer catching up inline, that meant a camera which stopped moving was never filled: the
        idle halt arrived first, the tab stayed silent about it, and the picture on screen was the
        one-sample frame.  A request that comes from anything but the pump starts a new run.
        """
        source = _Source(wanted=4)
        tab = self._tab(source)
        # Spend the whole budget on a camera that keeps owing frames, with no outside request.
        for _ in range(viewport_tab_module.ARP_CONVERGENCE_ASKS + 6):
            tab.step(1)
            source.wanted = 4
        self.assertGreater(tab.arp_convergence_state()["stops"], 0,
                           "the cap never bound, so this case proves nothing about it")
        self.assertGreater(tab._arp_frames_wanted(), 0, "the saturated run somehow converged")
        # Now the camera stands still: one interaction, and the run must start over.
        tab.mark_dirty()
        for _ in range(viewport_tab_module.ARP_CONVERGENCE_ASKS):
            tab.step(1)
            if tab._arp_frames_wanted() == 0:
                break
        self.assertEqual(0, tab._arp_frames_wanted(),
                         "a settled camera was left unfilled after a saturated drag: %r"
                         % (tab.arp_convergence_state(),))

    def test_the_pumps_own_rearm_does_not_restart_the_run(self):
        """Only an outside request may reset the counter, or the cap stops being a cap."""
        source = _Source(wanted=10 ** 4)
        tab = self._tab(source)
        for _ in range(viewport_tab_module.ARP_CONVERGENCE_ASKS + 12):
            tab._pump_arp_convergence()
        state = tab.arp_convergence_state()
        self.assertEqual(viewport_tab_module.ARP_CONVERGENCE_ASKS, state["frames"], state)
        self.assertEqual(1, state["stops"], state)
        self.assertFalse(state["pending"], state)

    def test_a_source_that_ows_nothing_still_costs_no_extra_ask(self):
        """ARP-off neutrality: no countdown, no re-arm, no counters moving."""
        source = _Source(wanted=0)
        tab = self._tab(source)
        tab._needs_render = False
        requests = tab.frame_requests()
        tab._pump_arp_convergence()
        self.assertFalse(tab._needs_render, "an answered-zero countdown still re-armed the tab")
        self.assertEqual(requests, tab.frame_requests(), "a tick was spent on a history already full")
        state = tab.arp_convergence_state()
        self.assertFalse(state["pending"], state)
        self.assertEqual(0, state["frames"], state)
        self.assertEqual(0, tab.arp_pump_state()["needed"], tab.arp_pump_state())


class TestShortReadDisclosure(_TabCase):
    """A picture the window is showing while it is still short says so, in the same tick.

    The renderer writes its own ``arp readback took an unconverged picture`` line into the note
    lane of the frame, but the controller snapshots that lane when the frame is *drawn*, and the
    read that moves it happens afterwards, so no window fed by frame replies would ever print it.
    The tab therefore carries the sentence itself, and it carries it on the tick that earned it:
    pinned on the first declined read of a run, gone on the tick that fills the history.
    """

    def _watch(self, tab):
        seen = []
        tab.fidelity_notes_changed.connect(lambda lines: seen.append(list(lines)))
        return seen

    def test_a_declined_read_publishes_the_shortfall_the_same_tick_it_took(self):
        source = _Source(wanted=0)
        tab = self._tab(source)
        emits = self._watch(tab)
        source.wanted = 5          # a camera move: the history is empty again
        tab.mark_dirty()
        tab.step(1)
        state = tab.arp_pump_state()
        self.assertGreater(state["needed"], 0, state)
        self.assertIn("short", state["read_note"], state)
        self.assertIn(state["read_note"], tab.frame_notes(), tab.frame_notes())
        self.assertEqual(state["needed"], state["short_wanted"], state)
        self.assertTrue(any(any("short:" in line for line in notes) for notes in emits),
                        "the note signal never carried the shortfall: %r" % (emits,))

    def test_the_sentence_is_pinned_once_per_run_not_once_per_frame(self):
        """A countdown walking down 31, 30, 29 would be a status bar counting, not stating."""
        source = _Source(wanted=6)
        tab = self._tab(source)
        tab.step(1)
        first = tab.arp_pump_state()["read_note"]
        self.assertTrue(first)
        published = list(tab._reported_notes)
        for _ in range(3):
            tab.step(1)
        self.assertEqual(first, tab.arp_pump_state()["read_note"],
                         "the pinned line moved as the countdown came down")
        self.assertEqual(published, tab._reported_notes,
                         "the lane churned on a run that only got closer to settled")

    def test_the_line_is_gone_on_the_tick_that_fills_the_history(self):
        """The first frame of a route has no blit yet (the route is decided after it), so the
        run needs at least two ticks before a declined read can be the one on screen."""
        source = _Source(wanted=4)
        tab = self._tab(source)
        emits = self._watch(tab)
        tab.mark_dirty()
        tab.step(1)
        self.assertIn("short", tab.arp_pump_state()["read_note"], tab.arp_pump_state())
        for _ in range(8):
            tab.step(1)
            if tab.arp_pump_state()["needed"] <= 0:
                break
        state = tab.arp_pump_state()
        self.assertEqual(0, state["needed"], state)
        self.assertEqual("", state["read_note"], state)
        self.assertEqual(0, state["short_wanted"], state)
        self.assertFalse(any("short:" in line for line in tab.frame_notes()), tab.frame_notes())
        self.assertTrue(emits, "the lane was never republished once the history filled")
        self.assertFalse(any("short:" in line for line in emits[-1]),
                         "the last publish still showed the shortfall: %r" % (emits[-1],))

    def test_a_source_that_cannot_decline_is_not_called_short(self):
        """An inline catch-up settles the picture inside the paint, so there is nothing to say."""
        source = _BareSource(wanted=5)
        tab = self._tab(source)
        tab.step(2)
        state = tab.arp_pump_state()
        self.assertGreater(state["inline"], 0, state)
        self.assertEqual(0, state["declined"], state)
        self.assertEqual("", state["read_note"], state)
        self.assertFalse(any("short:" in line for line in tab.frame_notes()), tab.frame_notes())


if __name__ == "__main__":
    unittest.main()
