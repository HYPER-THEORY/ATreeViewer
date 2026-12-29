"""The viewport presents a frame without buying its history, and the pump buys it instead.

``tests/test_advrender_host_cost.py`` pins the seam half of the lag fix: ``read_pixels`` now
takes ``converge=False`` and says so in ``stats()`` when the picture it hands back is short of
its accumulation.  That half is worthless on its own -- the window presents through a pixel
readback on every frame, so until the *caller* declines the catch-up the live path still draws
up to 32 whole ARP frames inside the paint.  Measured through a real ``MainWindow`` on the
acceptance framing -- the 146 leaf nodes of the tier D cherry tree and only those, mesh rows on
this arm, which the instrument audits and refuses to mislabel -- at 1280x720 logical (2240x1124
physical at this box's 1.75 device pixel ratio), six seconds of continuous orbit, the card warm
and other lanes live on the GPU, so the rate is indicative rather than certified: the inline route
presented 21 frames in that window (3.5 a second, 307 ms between them) with 271 ms of every 292 ms
tick spent inside ``_arp_converge``, while this branch presents 216 to 226 frames (36 to 38 a
second, 26 to 28 ms) with ``_arp_converge`` never called at all.  ``last_frame_ms`` reads 8 to 12 ms
on both arms, which is the original complaint.  Reproduce with
``tools/window_frame_time.py --arp on --arm mesh --seconds 6 --settle 4 [--inline-converge]``; the
runs behind these figures are ``cache/lag/win3_n5_mesh*.json`` and ``win3_n5_inline.json``.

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
* The instrument that published the figures above refuses a frame that contradicts its label.  The
  first version of them came off a ``mesh`` arm that drew tier D's 296 storing nodes and armed only
  the 146 that own a mesh row, so the picture was 146 mesh cards plus 150 voxel cubes wearing a
  mesh name.  ``tools/window_frame_time.py`` now frames the 146 leaves the way
  ``tools/gpu_frame_time.py`` does and reads the rows back before the window opens; that audit is
  pinned here, without a window and without a device, because a label nobody checks is a label
  somebody will publish again.

No pytest (contract 7), ASCII only, no device: a stand-in frame source counts the calls, which is
the invariant.  The picture itself is evidenced with real frames in ``cache/host/``.
"""

from __future__ import annotations

import importlib.util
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
        self.sync_reads = 0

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
        self.sync_reads += 1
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


class _PipeSource(_Source):
    """A frame source carrying the pipelined presentation door, in the ``ViewerRenderer`` shape.

    Each ``read_pixels_pipelined`` call harvests the copy the previous call issued and issues a
    new one for the frame it now holds -- the same one-encode lag the real door has.
    ``repeat_harvest`` models the real door's other answer: when nothing new completed, the call
    hands back the *same* delivered pair again, and the tab must not push a frame twice because
    of it.  Every array is painted with the frame number it belongs to, so "which bytes are on
    the widget" is readable from the pixels.
    """

    def __init__(self, wanted: int = 0, rows: int = 4, repeat_harvest: bool = False) -> None:
        import numpy
        _Source.__init__(self, wanted=wanted, keyword=True, rows=rows)
        self.rows = int(rows)
        self.numpy = numpy
        self.pending: "tuple" = None
        self.delivered: "tuple" = None
        self.repeat_harvest = bool(repeat_harvest)
        self.pipeline_calls = []
        self.drain_calls = 0

    def render(self, *args, **kwargs) -> dict:
        out = _Source.render(self, *args, **kwargs)
        self.pixels = self.numpy.full((self.rows, self.rows, 4),
                                      self.frames % 251, self.numpy.uint8)
        return out

    def read_pixels_pipelined(self, converge: bool = True):
        self.pipeline_calls.append(bool(converge))
        current = (self.pixels, self.frames)
        if self.repeat_harvest:
            # Completes the very first copy and then stands still: every later call finds the
            # outstanding copy unmapped and hands back the same delivered pair, which is the
            # real door's shape on a tick that harvested nothing.
            if self.delivered is None and self.pending is not None:
                self.delivered = self.pending
            self.pending = current
            return self.delivered
        if self.pending is None:
            self.pending = current
            return None
        self.delivered, self.pending = self.pending, current
        return self.delivered

    def drain_readback(self):
        self.drain_calls += 1
        if self.pending is not None:
            self.delivered = self.pending
            self.pending = None
        return self.delivered


class TestPipelinedPresentation(_TabCase):
    """The blit rides the pipelined door when the source has one, and drains it when it stops."""

    def test_the_door_replaces_the_sync_read_on_every_blit(self):
        source = _PipeSource(wanted=2)
        tab = self._tab(source)
        self.assertEqual(source.sync_reads, 0,
                         "a source with the pipelined door was still read synchronously")
        self.assertGreaterEqual(len(source.pipeline_calls), 1)
        self.assertTrue(all(call is False for call in source.pipeline_calls),
                        "the presentation read must decline the inline catch-up: %r"
                        % (source.pipeline_calls,))

    def test_presentation_lags_the_draw_by_one_frame_not_zero(self):
        source = _PipeSource(wanted=0)
        tab = self._tab(source)          # tick 1: draws frame 1, door holds (nothing harvested)
        canvas = tab._canvas
        self.assertEqual(len(canvas.context.pushes), 0,
                         "the first tick pushed a bitmap the door had not harvested yet")
        self.assertEqual(tab.presented_frames(), 0, tab.snapshot())
        # mark_dirty per tick: once the presentation debt settles an undirty tab draws
        # nothing, and these cases are about the door, not about the idle stop.
        tab.mark_dirty()
        tab.step(1)                      # tick 2: draws 2, delivers 1
        self.assertEqual(len(canvas.context.pushes), 1, canvas.context.pushes)
        self.assertEqual(int(canvas.context.pushes[-1][0][0][0]), 1,
                         "the widget is showing a frame that is not the harvest of tick 1")
        self.assertEqual(tab.presented_frames(), 1, tab.snapshot())
        tab.mark_dirty()
        tab.step(1)                      # tick 3: draws 3, delivers 2
        self.assertEqual(int(canvas.context.pushes[-1][0][0][0]), 2, canvas.context.pushes)

    def test_a_repeated_pair_is_never_pushed_twice(self):
        source = _PipeSource(wanted=0, repeat_harvest=True)
        tab = self._tab(source)
        tab.mark_dirty()
        tab.step(1)
        pushes = len(tab._canvas.context.pushes)
        self.assertGreaterEqual(pushes, 1)
        for _ in range(4):
            tab.mark_dirty()
            tab.step(1)
        self.assertEqual(len(tab._canvas.context.pushes), pushes,
                         "the door handed back its old delivered pair and the tab pushed it again")

    def test_stopping_the_pump_drains_the_stranded_copy(self):
        source = _PipeSource(wanted=0)
        tab = self._tab(source)
        tab.mark_dirty()
        tab.step(1)                      # tick 2 delivers frame 1, issues frame 2
        self.assertIsNotNone(source.pending, "the newest frame should still be in flight")
        self.assertEqual(tab.presented_frames(), 1, tab.snapshot())
        tab._pump.stop_pump()            # the tick with no successor
        self.assertEqual(source.drain_calls, 1, "the stop never paid the drain")
        self.assertEqual(tab.presented_frames(), 2,
                         "the drained frame did not reach the widget: %r" % (tab.snapshot(),))
        last = tab._canvas.context.pushes[-1]
        self.assertEqual(int(last[0][0][0]), 2,
                         "the drained frame is not the copy the last tick issued")

    def test_a_source_without_both_doors_keeps_the_sync_route(self):
        source = _Source(wanted=0)       # has read_pixels(converge=...), no pipelined door
        tab = self._tab(source)
        tab.step(1)
        self.assertGreaterEqual(source.sync_reads, 1,
                                "a doorless source lost its synchronous presentation read")
        self.assertGreaterEqual(tab.presented_frames(), 1, tab.snapshot())
        self.assertEqual(tab._canvas.context.pushes, [source.pixels] * len(
            tab._canvas.context.pushes), "the sync route pushed something the source did not hand")


class _RowRecords(object):
    """``resource.representation(i)``: what a row IS, which is the only evidence a label has."""

    def __init__(self, records):
        self._records = records

    def representation(self, index):
        return self._records[int(index)]


class _AuditedScene(object):
    """The two doors :func:`window_frame_time.audit_drawn_rows` reads off a controller.

    ``resource.representation`` gives the row's own shape, ``representations(node)`` the arm kinds
    the CLI would have picked from.  Nothing here draws, so the case needs no device and no window:
    the audit is a question about a list, and it is asked the same way by the live tool.
    """

    def __init__(self, records, node_rows):
        self.resource = _RowRecords(records)
        self._node_rows = node_rows

    def representations(self, node):
        return list(self._node_rows.get(int(node), []))


_MESH_RECORD = {"num_tris": 96, "num_voxels": 0, "num_verts": 0}
_VOXEL_RECORD = {"num_tris": 0, "num_voxels": 27, "num_verts": 0}
_MESH_ROW = {"representation_index": 0, "kind": "mesh", "is_voxel": False}
_VOXEL_ROW = {"representation_index": 1, "kind": "voxel", "is_voxel": True}
_RECORDS = {0: _MESH_RECORD, 1: _VOXEL_RECORD}
#: Nodes 0 and 1 are leaves with both a mesh row and a voxel row; node 2 is the branch that has
#: only ever had a voxel row, which is the node the shipped tool drew and never armed.
_NODE_ROWS = {0: [_MESH_ROW, _VOXEL_ROW], 1: [_MESH_ROW, _VOXEL_ROW], 2: [_VOXEL_ROW]}


def _item(node, rep):
    return {"node": node, "representation_index": rep}


def _instrument():
    """``tools/window_frame_time.py`` loaded as a module, with no window and no device."""
    path = os.path.join(_PKG_ROOT, "tools", "window_frame_time.py")
    spec = importlib.util.spec_from_file_location("window_frame_time", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["window_frame_time"] = module
    spec.loader.exec_module(module)
    return module


def _ceiling_instrument():
    """``tools/gpu_frame_time.py`` read for its constants, with no device and no frame.

    Loaded by path like its sibling rather than by name: ``tests/test_static_checks.py`` keeps
    ``tests/`` out of ``tools/`` by reading ``import`` statements, and a test that typed
    ``from tools import gpu_frame_time`` to check one constant was a test that broke the boundary
    it was there to demonstrate.  It did -- ``test_the_selftest_does_not_launch_the_visual_acceptance_tool``
    failed on ``task-arp3`` over exactly that line.
    """
    path = os.path.join(_PKG_ROOT, "tools", "gpu_frame_time.py")
    spec = importlib.util.spec_from_file_location("gpu_frame_time", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["gpu_frame_time"] = module
    spec.loader.exec_module(module)
    return module


def _restore_environ(saved):
    # type: (dict) -> None
    """Put the process environment back the way a snapshot found it.

    Diffed rather than cleared, because ``os.environ`` is the object the rest of the process holds,
    and a probe that pins a leak must not become one itself.
    """
    for name in [n for n in list(os.environ) if n not in saved]:
        os.environ.pop(name, None)
    for name, value in saved.items():
        if os.environ.get(name) != value:
            os.environ[name] = value


class TestInstrumentFramesWhatItLabels(unittest.TestCase):
    """A window run that arms fewer nodes than it draws is refused, not published.

    The defect this pins is the one that put the published ``mesh`` figures on a picture of cubes:
    ``node draw all`` named tier D's 296 storing nodes, ``pick <node> rep:<mesh>`` armed the 146 that
    own a mesh row, and the JSON filed the result as ``mesh``.  ``audit_drawn_rows`` reads the rows
    back off the controller and refuses, and the refusal has to arrive as one ASCII line before the
    window opens -- an error a caller cannot print is an error a tool works around.
    """

    @classmethod
    def setUpClass(cls):
        cls.wft = _instrument()

    def audit(self, arm, items, planned, armed, named, allow_mixed=False):
        return self.wft.audit_drawn_rows(_AuditedScene(_RECORDS, _NODE_ROWS), arm, items,
                                         planned, armed, named, allow_mixed)

    def test_a_mesh_frame_carrying_unarmed_voxel_rows_is_refused(self):
        """Drew three nodes, armed two with a mesh row: that is a mixed frame under a mesh name."""
        with self.assertRaises(self.wft.ScopingError) as caught:
            self.audit("mesh", [_item(0, 0), _item(1, 0), _item(2, 1)], {0, 1, 2}, 2, 3)
        message = str(caught.exception)
        self.assertIn("voxel rows", message, message)
        self.assertIn("armed", message, message)
        self.assertNotIn("\n", message, "a multi-line error leaves the CLI lane: %r" % message)
        self.assertEqual(message, message.encode("ascii").decode("ascii"), "non-ASCII in an error")

    def test_the_same_frame_under_an_honest_label_is_kept(self):
        """``--allow-mixed`` still measures the old framing, and files it as what it is."""
        out = self.audit("mesh", [_item(0, 0), _item(1, 0), _item(2, 1)], {0, 1, 2}, 2, 3,
                         allow_mixed=True)
        self.assertEqual("mixed", out["label"], out)
        self.assertEqual("mesh", out["refused_label"], out)
        self.assertEqual(1, out["voxel_items"], out)
        self.assertTrue(out["problems"], out)

    def test_the_leaf_framing_passes_on_both_arms(self):
        """146 leaves and only those: the mesh arm holds mesh rows, the voxel0 arm holds voxel rows."""
        mesh = self.audit("mesh", [_item(0, 0), _item(1, 0)], {0, 1}, 2, 2)
        self.assertEqual("mesh", mesh["label"], mesh)
        self.assertEqual((2, 0), (mesh["mesh_items"], mesh["voxel_items"]), mesh)
        voxel = self.audit("voxel0", [_item(0, 1), _item(1, 1), _item(2, 1)], {0, 1, 2}, 3, 3)
        self.assertEqual("voxel0", voxel["label"], voxel)
        self.assertEqual((0, 3), (voxel["mesh_items"], voxel["voxel_items"]), voxel)

    def test_a_frame_wider_than_the_framing_it_claims_is_refused(self):
        """The subset case: 296 named, 146 on the frame is a claim about a different run."""
        with self.assertRaises(self.wft.ScopingError) as caught:
            self.audit("mesh", [_item(0, 0)], {0}, 1, 2)
        self.assertIn("the framing names 2 nodes", str(caught.exception), caught.exception)

    def test_the_shared_rules_are_the_offscreen_instruments(self):
        """One framing, two instruments: the window imports the rules instead of restating them."""
        leaf_nodes, storing_nodes, arm_rows, source = self.wft.load_shared_scoping()
        self.assertEqual("gpu_frame_time", source,
                         "the window fell back to its local copy of the arm rules")
        for name in (leaf_nodes, storing_nodes, arm_rows):
            self.assertTrue(callable(name), name)


class _StubWindow(object):
    """``QWidget`` enough for :func:`window_frame_time.extent_block`: a box and a ratio."""

    def __init__(self, width, height, ratio):
        self._w, self._h, self._r = width, height, ratio

    def width(self):
        return self._w

    def height(self):
        return self._h

    def devicePixelRatioF(self):
        return self._r


class _StubTab(object):
    def __init__(self, size, canvas=None):
        self._size = size
        self._canvas = canvas

    def physical_size(self):
        return self._size


class TestInstrumentNamesItsOwnNumbers(unittest.TestCase):
    """The record says what it drew, what limited it, and what it created -- or it is not evidence.

    Three claims the window instrument used to leave to the reader, each of which a lane repeated
    back wrongly: that the window renders "1280x720" (it renders the device extent, which on a 1.75x
    display is 2.73 that surface), that an ARP-off 16.6 ms frame costs 16.6 ms (it is a timer
    interval with 10 ms of work inside), and that the ARP frame rebuilds its bind groups per tick
    (the renderer's own counters say it does not). Every one of them is a sentence a number can prove
    or refute, so all three are computed inside the record and pinned here without a GPU, a window,
    or a frame.
    """

    @classmethod
    def setUpClass(cls):
        cls.wft = _instrument()

    def setUp(self):
        for table in (self.wft.REC, self.wft.CNT, self.wft.OPT):
            table.clear()
        self.addCleanup(lambda: [table.clear() for table in
                                 (self.wft.REC, self.wft.CNT, self.wft.OPT)])

    def test_the_record_names_the_device_extent_the_frame_drew(self):
        tab = _StubTab((2240, 1124))
        block = self.wft.extent_block(tab, _StubWindow(1280, 720, 1.75))
        self.assertEqual((block["width"], block["height"]), (2240, 1124), block)
        self.assertEqual(block["mode"], "dpr-native", block)
        self.assertEqual(block["texels"], 2240 * 1124, block)
        self.assertEqual(block["certified_extent"], "1280x720", block)
        self.assertEqual(block["certified_texels"], 1280 * 720, block)
        self.assertAlmostEqual(block["texel_ratio_vs_certified"], 2.732, places=3)
        self.assertIn("2240x1124", block["claim"])
        self.assertIn("certified", block["claim"])
        self.assertNotIn("\n", block["claim"])
        self.assertEqual(block["claim"], block["claim"].encode("ascii").decode("ascii"))

    def test_a_forced_extent_announces_that_it_is_not_the_product_number(self):
        """``--target`` is an experiment: the record has to refuse to be read as the window."""
        tab = _StubTab((1280, 720))
        block = self.wft.extent_block(tab, _StubWindow(1280, 720, 1.0), forced=(1280, 720))
        self.assertEqual(block["mode"], "forced", block)
        self.assertIn("NOT the window's cost", block["claim"], block["claim"])

    def test_the_certified_extents_are_read_from_the_ceiling_instrument(self):
        """An extent written twice is an extent that drifts, so the window asks the other tool."""
        named, source = self.wft.certified_extents()
        gft = _ceiling_instrument()
        self.assertEqual(source, "gpu_frame_time.ACCEPTANCE_SIZES", named)
        self.assertEqual(named, [str(s) for s in gft.ACCEPTANCE_SIZES], named)
        self.assertEqual(len(named), len(gft.ACCEPTANCE_SIZES), "an extent was dropped by the x filter")

    def test_an_idle_paced_baseline_is_not_reported_as_a_cost(self):
        """The 16.6 ms ARP-off figure is a timer, and the record is now the thing that says so."""
        for _ in range(10):
            self.wft.add("T._tick_body", 10.0)
            self.wft.add("R.read_pixels", 5.0)
            self.wft.add("B.map_sync", 4.0)
        out = self.wft.attribution(10, 16.0, 16.0, 16.0, 0)
        self.assertEqual(out["work_ms_per_tick"], 10.0, out)
        self.assertTrue(out["limiter"].startswith("pump-paced"), out["limiter"])
        self.assertIn("timer", out["limiter"], out["limiter"])

    def test_a_frame_that_outruns_the_interval_is_named_cost_bound(self):
        for _ in range(10):
            self.wft.add("T._tick_body", 26.0)
            self.wft.add("R._render_arp", 11.0)
            self.wft.add("Q.submit.arp_frame", 0.2)
        out = self.wft.attribution(10, 26.0, 16.0, 19.0, 10)
        self.assertTrue(out["limiter"].startswith("cost-bound"), out["limiter"])
        self.assertIn("16 ms pump interval", out["limiter"], out["limiter"])
        self.assertEqual(out["arp_encodes_per_presented"], 1.0, out)

    def test_a_bucket_never_counts_a_stage_and_the_frame_that_called_it(self):
        """``R._render_arp`` is nested inside ``R._render_shipped``; the sum has to say 12, not 23."""
        self.wft.add("R._render_shipped", 12.0)
        self.wft.add("R._render_arp", 11.0)
        self.wft.add("Q.submit.arp_frame", 2.0)
        out = self.wft.attribution(1, 12.0, 0.0, 0.0, 1)
        doors = out["per_door_self_ms"]
        self.assertEqual(doors["R._render_shipped"], 1.0, doors)
        self.assertEqual(doors["R._render_arp"], 9.0, doors)
        self.assertEqual(doors["Q.submit.arp_frame"], 2.0, doors)
        self.assertEqual(out["arp_encode_cpu_ms"], 11.0, out)
        self.assertEqual(out["renderer_other_cpu_ms"], 1.0, out)

    def test_the_churn_lane_answers_the_bind_group_claim_with_published_counters(self):
        """Zero is the finding, so the arithmetic that produces it is pinned, not trusted."""
        start = {"gates": {"params_groups": 3, "readbacks": 1},
                 "arp": {"frames": 1, "stages": {"shading": {"draw_set_switches": 1}}}}
        end = {"gates": {"params_groups": 3, "readbacks": 6},
               "arp": {"frames": 6, "stages": {"shading": {"draw_set_switches": 1,
                                                           "uniform_buffers": 0}}}}
        out = self.wft.churn((start, end, 5), 5)
        self.assertEqual(out["gates_delta"], {"params_groups": 0, "readbacks": 5}, out)
        self.assertEqual(out["gates_per_arp_frame"]["params_groups"], 0.0, out)
        self.assertEqual(out["gates_per_arp_frame"]["readbacks"], 1.0, out)
        self.assertEqual(out["stages_delta"]["shading"]["draw_set_switches"], 0, out)
        self.assertEqual(out["stage_counters_per_arp_frame"]["shading"]["draw_set_switches"],
                         0.0, out)
        self.assertIn("draw-set switch", out["claim"], out["claim"])

    def test_the_churn_lane_survives_a_renderer_that_publishes_nothing(self):
        out = self.wft.churn(({}, {}, 0), 0)
        self.assertEqual(out["gates_delta"], {}, out)
        self.assertEqual(out["stages_delta"], {}, out)
        self.assertEqual(out["arp_frames"], 0, out)


class TestInstrumentKeepsTheProcessItMeasures(unittest.TestCase):
    """Loading the window instrument reads a process; it does not edit one.

    The delivered self test runs every suite inside a single interpreter, and this file loads the
    tool from a ``setUpClass``.  The tool used to end that import by removing ``QT_QPA_PLATFORM``
    and by advertising ``<worktree>/assets/yoshino_cherry_01`` as ``ATREEVIEWER_ASSETS`` -- a
    directory that cannot exist, because ``assets/`` is gitignored and lives only in the main
    checkout.  :func:`atreeviewer._deps.assets_dir` trusts an override without asking whether it is
    there, so every later suite in that process was pointed at a dead path: the two
    ``tests.test_core_format.DepsTest`` asset cases passed alone (``Ran 186 tests ... OK`` with the
    variable unset, because discovery walks up to the real checkout) and failed inside the run, as
    ``False is not true`` for the directory and ``0 != 4`` for the asset count.  Both edits belong
    to :func:`window_frame_time.claim_environment` now, which :func:`main` calls and an import does
    not, and ``tests/harness.py`` restores the environment between suites so the next offender
    costs a printed line instead of a red tier.
    """

    def test_loading_the_instrument_writes_nothing_to_the_environment(self):
        saved = dict(os.environ)
        module = _instrument()
        self.addCleanup(_restore_environ, saved)
        self.assertEqual(sorted(saved), sorted(os.environ), "an import added or removed a variable")
        for name in ("ATREEVIEWER_ASSETS", "QT_QPA_PLATFORM", "QT_QPA_PLATFORM_OFFSCREEN"):
            self.assertEqual(saved.get(name), os.environ.get(name), name)
        self.assertTrue(callable(module.claim_environment), "the run still has a door to edit it")

    def test_the_asset_root_survives_the_import_for_the_next_suite(self):
        """The consequence that mattered: an asset case may not depend on which suite ran first."""
        from atreeviewer import _deps

        saved = dict(os.environ)
        try:
            os.environ.pop("ATREEVIEWER_ASSETS", None)
            before = _deps.assets_dir()
            if not before.is_dir():
                self.skipTest("shipped assets are not checked out beside this tree")
            _instrument()
            after = _deps.assets_dir()
            self.assertEqual(before, after, "importing an instrument moved the asset root")
            self.assertTrue(after.is_dir(), after)
            self.assertTrue(str(after).endswith(os.path.join("assets", "yoshino_cherry_01")), after)
            self.assertEqual(len([p for p in after.glob("*.atree") if p.is_file()]), 4, after)
        finally:
            _restore_environ(saved)

    def test_a_window_run_still_claims_the_environment_it_needs(self):
        """Refusing to edit the environment at import must not cost the tool its own settings."""
        saved = dict(os.environ)
        try:
            for name in ("ATREEVIEWER_ASSETS", "QT_QPA_PLATFORM", "QT_QPA_PLATFORM_OFFSCREEN"):
                os.environ.pop(name, None)
            # Executed with the variables already gone, so what the module resolves is its own
            # fallback rather than whatever the caller of this suite happened to export.
            module = _instrument()
            module.claim_environment()
            self.assertEqual(os.environ.get("ATREEVIEWER_ASSETS"), module.ASSETS)
            self.assertTrue(module.ASSETS.endswith(os.path.join("assets", "yoshino_cherry_01")),
                            module.ASSETS)
            self.assertNotIn("QT_QPA_PLATFORM", os.environ, "a native window needs the pop")
            self.assertNotIn("QT_QPA_PLATFORM_OFFSCREEN", os.environ)
        finally:
            _restore_environ(saved)


if __name__ == "__main__":
    unittest.main()
