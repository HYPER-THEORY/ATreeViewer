"""An ARP frame pays for what changed, not for the frame.

The owner's complaint was that operating the window is laggy and that the number on
screen disagrees with the GPU. Three host-side mechanisms in the seam caused part of it,
and all three are invisible to a GPU timer because they are Python:

* ``read_pixels`` caught the TAA history up inline, and the viewport reads back every
  presented frame. That is up to 32 whole ``_render`` calls -- encodes and submissions
  included -- inside the paint, on top of the frames the pump is already spending the
  same accumulation on. ``converge=False`` is the opt-out for a caller that has a pump;
  measured in the shipped window on the acceptance framing -- the 146 leaf nodes of the tier D
  cherry tree, and on this arm only their mesh rows, which is what the instrument audits before
  it opens the window -- with an orbit under way and the card warm (1280x720 logical, 2240x1124
  physical at 1.75x, six seconds, other lanes live on the GPU so the rate is indicative): a
  presented frame went from 307 ms and 3.5 frames a second to 26 to 28 ms and 36 to 38, with
  ``stats()["arp"]["frames"]`` advancing 32 per presented frame before and 1 after
  (``tools/window_frame_time.py``, ``cache/lag/win3_n5_mesh*.json``, ``win3_n5_inline.json``).
* ``_render_arp`` threw away the report ``AdvRenderPipeline.render`` returns and then
  asked ``arp_stats`` to build the same table again -- eleven pass rows, the stage
  census and the note list, twice a frame, measured 0.11 ms of the second build.
* ``_arp_context`` re-derived three things that a frame does not move: the normalised
  parameter table (``params.normalize``, and ``abi.pack_params`` normalises it a second
  time inside), the packed ``ArpHiZ`` block, and the merged draw set -- where
  ``sources.build`` answers its own cache hit by walking every record in the scene,
  0.23 ms per frame on the 146 leaf cherry tree. Measured together: 0.50 ms per frame
  for an orbit frame in which nothing but the camera had moved, 0.17 ms for the same
  frame memoed.

Only the first is large. The other two are pinned here because they are the part of that
frame that is *purely* bookkeeping, and because a memo with no test next to it is a memo
somebody removes the next time the seam is reorganised.

Two tiers, split the way ``tests/test_advrender_bindcache.py`` splits its own:

* The ``Test*`` classes below need no device and always run. They count the calls the
  seam makes on its collaborators, which is the invariant: a steady frame asks once,
  and every event that genuinely moves an input -- a new parameter table, a new extent,
  a content revision bump, a replaced draw list -- moves exactly the lanes it should
  and no others. They also pin the two neutrality claims the change depends on: a
  pipeline that has no report door is still served by ``arp_stats``, and a readback that
  does not name ``converge`` still catches up, so the shipped screenshot and evidence
  callers cannot be affected by this file.
* ``TestSteadyFrameCreatesNothing`` renders real frames, gated on ``ATREEVIEWER_FULL=1``
  plus a live device, and counts at the pool rather than trusting the seam: a steady
  window creates no texture, no view and no target set, while a resize in the same
  harness does, so the zero cannot be a frame that never ran.

No pytest (contract 7), ASCII only.
"""

from __future__ import annotations

import math
import os
import time
import unittest

import numpy

FULL = os.environ.get("ATREEVIEWER_FULL", "") == "1"

from atreeviewer.render.renderer import ViewerRenderer              # noqa: E402
from atreeviewer.render.advrender import abi as real_abi            # noqa: E402
from atreeviewer.render.advrender import context as arp_context_mod  # noqa: E402
from atreeviewer.render.advrender import ids as real_ids            # noqa: E402
from atreeviewer.render.advrender import params as arp_params       # noqa: E402


class _Counter(object):
    """A call ledger that reads as a number of calls per name, never negative."""

    def __init__(self):
        self.calls = {}

    def hit(self, name):
        self.calls[name] = self.calls.get(name, 0) + 1

    def read(self, name):
        return int(self.calls.get(name, 0))

    def snapshot(self):
        return dict(self.calls)


class _Abi(object):
    """``abi`` with a tally on the two packers the frame context asks for."""

    def __init__(self, counter):
        self._counter = counter

    def pack_params(self, state):
        self._counter.hit("pack_params")
        return real_abi.pack_params(state)

    def pack_hiz(self, width, height, mip_count):
        self._counter.hit("pack_hiz")
        return real_abi.pack_hiz(width, height, mip_count)

    def pack_camera(self, *args, **kwargs):
        return real_abi.pack_camera(*args, **kwargs)


class _Ids(object):
    """``ids`` with a tally on the two helpers the seam reads every frame."""

    def __init__(self, counter):
        self._counter = counter

    def temporal_sampling(self, state, frame):
        return real_ids.temporal_sampling(state, frame)

    def mip_chain_size(self, width, height):
        self._counter.hit("mip_chain_size")
        return real_ids.mip_chain_size(width, height)


class _Params(object):
    """``params`` with a tally on ``normalize``."""

    def __init__(self, counter):
        self._counter = counter

    def normalize(self, state):
        self._counter.hit("normalize")
        return arp_params.normalize(state)

    def defaults(self):
        return arp_params.defaults()


class _Builder(object):
    """``sources.build``: returns a fresh sentinel per call so a reuse is observable."""

    def __init__(self, counter):
        self._counter = counter
        self.last = None
        self.built = 0

    def __call__(self, device, draws, cache, revision, state):
        self._counter.hit("sources_build")
        self.built += 1
        self.last = ("drawset", self.built, revision)
        return self.last


class _Buffer(object):
    """A readback staging buffer that maps, answers and unmaps without a device."""

    def __init__(self, size):
        self.size = int(size)
        self.maps = 0
        self.unmaps = 0

    def map_sync(self, mode):
        self.maps += 1

    def read_mapped(self):
        return b"\x00" * self.size

    def unmap(self):
        self.unmaps += 1


class _Encoder(object):
    def __init__(self, log):
        self._log = log

    def copy_texture_to_buffer(self, source, destination, size):
        self._log.append(("copy", size))

    def finish(self):
        return "commands"


class _Queue(object):
    def __init__(self, log):
        self._log = log

    def submit(self, batch):
        self._log.append(("submit", len(batch)))


class _Device(object):
    def __init__(self, log):
        self._log = log

    def create_command_encoder(self, label=""):
        return _Encoder(self._log)


class _Seam(object):
    """Just enough renderer for ``_arp_context``, ``_arp_pipeline_stats`` and a readback.

    Every attribute is one the production method reads; the values are the shipped
    defaults so a case has to go out of its way to make something move. Built the same
    way ``tests/test_advrender_seam.py`` builds its stand-in, because the point of a
    stand-in is that the seam reaches for nothing the renderer does not already own.
    """

    def __init__(self, **overrides):
        self.counter = _Counter()
        self.builder = _Builder(self.counter)
        self._arp_modules = {
            "abi": _Abi(self.counter),
            "ids": _Ids(self.counter),
            "params": _Params(self.counter),
            "context": arp_context_mod,
            "sources_build": self.builder,
        }
        self._arp = None
        self._arp_enabled = True
        self._arp_error = ""
        self._arp_convergence = 0
        self._arp_convergence_target = 4
        self._arp_frames = 0
        self._disposed = False
        self._device = None
        self._draws = []
        self._draw_rebuilds = 0
        self._draw_signature_value = ()
        self._arp_source_cache = None
        self._arp_state = None
        self._arp_state_memo = None
        self._arp_hiz_memo = None
        self._arp_draws_memo = None
        self._frames = 4
        self._scene_revision = 1
        self._content_revision = 5
        self._arp_camera_revision = 1
        self._arp_camera_stamp = None
        self._arp_prev_matrix = None
        self._arp_bounds_key = None
        self._arp_bounds_value = None
        self._srgb_target = 0
        self._sample_format = "rgba8unorm"
        self._frame_group = None
        self._clear_color = (0.0, 0.0, 0.0, 1.0)
        self._camera = {
            "view": numpy.eye(4, dtype=numpy.float32),
            "proj": numpy.diag(numpy.array([0.8, 1.4, -1.0, -1.0], dtype=numpy.float32)),
            "eye": numpy.array([1.0, 2.0, 3.0], dtype=numpy.float32),
        }
        for name, value in overrides.items():
            setattr(self, name, value)
        self._arp_prev_view_proj = lambda camera: None
        seam = self
        seam._arp_camera_block = lambda *a: ViewerRenderer._arp_camera_block(seam, *a)
        seam._arp_scene_bounds = lambda: ViewerRenderer._arp_scene_bounds(seam)
        seam._arp_pipeline_stats = lambda: ViewerRenderer._arp_pipeline_stats(seam)

    def context(self, width=64, height=48):
        return ViewerRenderer._arp_context(self, None, width, height)


class TestContextAsksOnce(unittest.TestCase):
    """A steady frame builds the frame-invariant half of its context once, not per frame."""

    def setUp(self):
        self.seam = _Seam()

    def test_five_steady_frames_ask_each_builder_once(self):
        first = self.seam.context()
        for _ in range(4):
            again = self.seam.context()
        self.assertEqual(self.seam.counter.snapshot(),
                         {"normalize": 1, "pack_params": 1, "pack_hiz": 1,
                          "mip_chain_size": 1, "sources_build": 1},
                         "a frame that changed nothing re-asked: "
                         + str(self.seam.counter.snapshot()))
        # And the reuse is the same answer, not merely the same number of calls.
        self.assertEqual(again.params, first.params)
        self.assertEqual(again.hiz, first.hiz)
        self.assertIs(again.draws, first.draws)
        self.assertIs(again.state, first.state)

    def test_a_new_parameter_table_moves_the_state_lanes_only(self):
        self.seam.context()
        before = self.seam.counter.snapshot()
        state = dict(arp_params.defaults())
        state["taa.enable"] = not bool(state["taa.enable"])
        self.seam._arp_state = state
        after = self.seam.context()
        self.assertEqual(after.params, real_abi.pack_params(arp_params.normalize(state)),
                         "the memo handed over a block packed from the old table")
        self.assertEqual(self.seam.counter.read("normalize") - before.get("normalize", 0), 1)
        self.assertEqual(self.seam.counter.read("pack_params")
                         - before.get("pack_params", 0), 1)
        self.assertEqual(self.seam.counter.read("pack_hiz") - before.get("pack_hiz", 0), 0,
                         "a parameter edit re-packed the extent block, which cannot move")
        self.assertGreaterEqual(self.seam.counter.read("sources_build")
                                - before.get("sources_build", 0), 1,
                                "the draw set is keyed on the state and must be re-asked")

    def test_a_new_extent_moves_the_shape_lanes_only(self):
        self.seam.context(64, 48)
        before = self.seam.counter.snapshot()
        after = self.seam.context(96, 96)
        self.assertEqual(after.hiz, real_abi.pack_hiz(96, 96, 7))
        self.assertEqual(self.seam.counter.read("pack_hiz") - before.get("pack_hiz", 0), 1)
        self.assertEqual(self.seam.counter.read("mip_chain_size")
                         - before.get("mip_chain_size", 0), 1)
        self.assertEqual(self.seam.counter.read("pack_params")
                         - before.get("pack_params", 0), 0,
                         "a resize re-packed 256 bytes of parameters that did not move")
        self.assertEqual(self.seam.counter.read("sources_build")
                         - before.get("sources_build", 0), 0,
                         "a resize re-planned the draw set; the merged streams do not "
                         "depend on the extent")

    def test_a_scene_edit_reasks_the_draw_set_and_nothing_else(self):
        self.seam.context()
        before = self.seam.counter.snapshot()
        self.seam._content_revision += 1
        self.seam.context()
        self.assertEqual(self.seam.counter.read("sources_build")
                         - before.get("sources_build", 0), 1)
        self.assertEqual(self.seam.counter.read("pack_params")
                         - before.get("pack_params", 0), 0)

    def test_a_replaced_draw_list_reasks_even_at_the_same_revision(self):
        """``_release_draw_groups`` empties the list without bumping a counter."""
        self.seam.context()
        before = self.seam.counter.read("sources_build")
        self.seam._draws = []
        self.seam.context()
        self.assertEqual(self.seam.counter.read("sources_build"), before + 1,
                         "a new draw list was answered from the memo of the old one")

    def test_a_rebuild_bump_reasks_even_with_the_same_list_object(self):
        self.seam.context()
        before = self.seam.counter.read("sources_build")
        self.seam._draw_rebuilds += 1
        self.seam.context()
        self.assertEqual(self.seam.counter.read("sources_build"), before + 1)

    def test_the_context_still_carries_the_revisions_it_documented(self):
        ctx = self.seam.context()
        self.assertEqual(ctx.content_revision, 5)
        self.assertEqual(ctx.scene_revision, 1)
        self.assertEqual(ctx.camera_revision, 1)
        self.assertEqual(ctx.width, 64)
        self.assertEqual(ctx.height, 48)


class TestReportIsBuiltOnce(unittest.TestCase):
    """The frame's report is read, not rebuilt, and a pipeline without the door is unaffected."""

    class _Reporting(object):
        def __init__(self):
            self.stats_calls = 0
            self.report_calls = 0
            self.report = {"frames": 3, "route": ("shading",)}

        def arp_frame_report(self):
            self.report_calls += 1
            return self.report

        def arp_stats(self):
            self.stats_calls += 1
            return {"frames": 3, "route": ("shading",)}

    class _Legacy(object):
        def __init__(self):
            self.stats_calls = 0

        def arp_stats(self):
            self.stats_calls += 1
            return {"frames": 1, "route": ()}

    class _NoneAnswering(_Reporting):
        def arp_frame_report(self):
            self.report_calls += 1
            return None

    def test_the_report_door_is_preferred_and_stats_is_not_called(self):
        seam = _Seam(_arp=self._Reporting())
        value = seam._arp_pipeline_stats()
        self.assertEqual(seam._arp.stats_calls, 0,
                         "the seam rebuilt the table the frame had already built")
        self.assertEqual(seam._arp.report_calls, 1)
        self.assertEqual(value["route"], ("shading",))

    def test_the_handed_report_is_copied_before_the_caller_holds_it(self):
        seam = _Seam(_arp=self._Reporting())
        value = seam._arp_pipeline_stats()
        value["route"] = ("tampered",)
        self.assertEqual(seam._arp.report["route"], ("shading",),
                         "a caller that edits its stats block edits the pipeline's own report")

    def test_a_pipeline_without_the_door_is_served_as_before(self):
        seam = _Seam(_arp=self._Legacy())
        value = seam._arp_pipeline_stats()
        self.assertEqual(seam._arp.stats_calls, 1)
        self.assertEqual(value, {"frames": 1, "route": ()})

    def test_a_door_answering_none_falls_through(self):
        seam = _Seam(_arp=self._NoneAnswering())
        value = seam._arp_pipeline_stats()
        self.assertEqual(seam._arp.stats_calls, 1,
                         "a pipeline with no frame yet reported a frame it never built")
        self.assertEqual(value["route"], ("shading",))

    def test_no_pipeline_at_all_still_says_reported_false(self):
        seam = _Seam(_arp=None)
        self.assertEqual(seam._arp_pipeline_stats(), {"reported": False})


class TestReadbackConvergenceGate(unittest.TestCase):
    """A readback that has a pump must not draw the whole history inside the paint."""

    class _Converging(object):
        def __init__(self, wanted=5):
            self.converge_calls = 0
            self._wanted = wanted

        def convergence_frames_needed(self):
            return self._wanted

    def _renderer(self, wanted=5):
        seam = _Seam(_arp=self._Converging(wanted))
        seam.log = []
        seam._device = _Device(seam.log)
        seam._queue = _Queue(seam.log)
        seam._color_texture = object()
        seam._color_view = object()
        seam._width, seam._height = 8, 4
        seam._frame_target = "internal"
        seam._target_generation = 1
        seam._frame_scene_revision = 1
        seam._read_cache = None
        seam._readback_hits = 0
        seam._readback_submits = 0
        seam._readback_repaints = 0
        seam._arp_frame_notes = []
        seam._arp_readback_unconverged = 0
        seam._readback_buffer = lambda s, h: (_Buffer(s * h), False)

        def _render(view, width, height, *args, **kwargs):
            # A real frame: the counter moves and the history is one sample fuller.
            seam._frames += 1
            seam._arp._wanted -= 1
            seam.renders += 1
        seam._render = _render
        seam.renders = 0
        seam._arp_converge = lambda limit=None: ViewerRenderer._arp_converge(seam, limit)
        seam._arp_disclose_unconverged = (
            lambda: ViewerRenderer._arp_disclose_unconverged(seam))
        seam.convergence_frames_needed = (
            lambda: ViewerRenderer.convergence_frames_needed(seam))
        seam.arp_convergence_budget = (
            lambda: ViewerRenderer.arp_convergence_budget(seam))
        return seam

    def test_the_default_still_draws_the_frames_the_history_wants(self):
        seam = self._renderer()
        array = ViewerRenderer.read_pixels(seam)
        self.assertEqual(array.shape, (4, 8, 4))
        self.assertEqual(seam.renders, 5,
                         "the shipped caller stopped catching up; its picture changed")
        self.assertEqual(seam._frames, 9)
        self.assertEqual(seam._arp_readback_unconverged, 0)
        self.assertEqual(seam._arp_frame_notes, [])

    def test_declining_the_catch_up_draws_nothing_and_says_so_once(self):
        seam = self._renderer()
        array = ViewerRenderer.read_pixels(seam, converge=False)
        self.assertEqual(array.shape, (4, 8, 4))
        self.assertEqual(seam.renders, 0)
        self.assertEqual(seam._frames, 4, "a readback that declined to converge advanced a frame")
        self.assertEqual(seam._arp_readback_unconverged, 1)
        ViewerRenderer.read_pixels(seam, converge=False, refresh=True)
        self.assertEqual(seam._arp_readback_unconverged, 2)
        self.assertEqual(len(seam._arp_frame_notes), 1,
                         "the note lane gained a line per readback instead of per frame: "
                         + str(seam._arp_frame_notes))
        note = seam._arp_frame_notes[0]
        self.assertIn("unconverged", note)
        self.assertIn("5", note)
        self.assertTrue(note.isascii() and "\n" not in note)

    def test_a_declined_readback_still_downloads_the_same_pixels(self):
        """The gate is about the frames drawn, not about the copy the caller gets."""
        seam = self._renderer()
        plain = ViewerRenderer.read_pixels(seam, converge=False)
        self.assertIn(("submit", 1), seam.log)
        self.assertEqual(seam._readback_submits, 1)
        again = ViewerRenderer.read_pixels(seam, converge=False)
        self.assertIs(again, plain, "the memo stopped honouring a read that did not converge")
        self.assertEqual(seam._readback_hits, 1)

    def test_a_settled_history_is_not_reported_as_short(self):
        seam = self._renderer(wanted=0)
        ViewerRenderer.read_pixels(seam, converge=False)
        self.assertEqual(seam._arp_readback_unconverged, 0)
        self.assertEqual(seam._arp_frame_notes, [])
        converged = self._renderer(wanted=0)
        ViewerRenderer.read_pixels(converged)
        self.assertEqual(converged.renders, 0, "a settled history was drawn again")

    def test_arp_off_reads_pay_nothing_to_either_branch(self):
        seam = self._renderer()
        seam._arp_enabled = False
        ViewerRenderer.read_pixels(seam)
        ViewerRenderer.read_pixels(seam, converge=False, refresh=True)
        self.assertEqual(seam.renders, 0)
        self.assertEqual(seam._arp_readback_unconverged, 0)
        self.assertEqual(seam._arp_frame_notes, [])
        self.assertEqual(seam.convergence_frames_needed(), 0)


class TestSteadyFrameCreatesNothing(unittest.TestCase):
    """Real frames: the pool creates nothing while a scene sits still, and does on a resize."""

    WIDTH = 320
    HEIGHT = 240

    def setUp(self):
        if not FULL:
            self.skipTest("ARP frame case: ATREEVIEWER_FULL=1 required")
        import tests.test_render_channels as trc
        self.trc = trc
        if trc._STATE.get("device") is None and trc._STATE.get("skip") is None:
            trc.setUpModule()
        self.device = trc._STATE.get("device")
        if self.device is None:
            self.skipTest("no wgpu device for the host-cost frames: %s"
                          % (trc._STATE.get("skip") or "the probe returned none"))

    def _renderer(self):
        from atreeviewer.render import offscreen
        from atreeviewer.render.geometry import RenderItem

        state = dict(arp_params.defaults())
        state["enable"] = True
        renderer = offscreen.make_renderer(self.WIDTH, self.HEIGHT, device=self.device)
        self.addCleanup(renderer.dispose)
        renderer.set_materials(self.trc._STATE["scene_materials"])
        cube = self.trc._STATE["cube"]
        items = []
        for index, offset in enumerate((-0.45, 0.0, 0.45)):
            transform = numpy.diag([1.0, 1.0, 1.0, 1.0]).astype(numpy.float32)
            transform[0][3] = offset
            items.append(RenderItem(
                geo=renderer.geometry_cache.upload(cube, transform),
                node=200 + index, representation_index=11))
        renderer.set_items(items)
        renderer.set_camera(*self.trc._STATE["cube_camera"])
        renderer.set_arp_params(state)
        renderer.set_arp_enabled(True)
        return renderer

    @staticmethod
    def _targets(renderer):
        pipeline = renderer._arp
        door = getattr(pipeline, "arp_stats", None)
        if not callable(door):
            return {}
        return (door().get("targets") or {})

    def test_a_steady_window_creates_no_gpu_object_and_asks_for_one_report(self):
        renderer = self._renderer()
        for _ in range(4):
            renderer.render()
        before = self._targets(renderer)
        if not before:
            self.skipTest("the pipeline reports no target census")
        counted = {"arp_stats": 0, "frame_report": 0}
        real_stats = renderer._arp.arp_stats
        real_report = renderer._arp.arp_frame_report

        def counted_stats():
            counted["arp_stats"] += 1
            return real_stats()

        def counted_report():
            counted["frame_report"] += 1
            return real_report()
        renderer._arp.arp_stats = counted_stats
        renderer._arp.arp_frame_report = counted_report
        frames0 = int(renderer._arp_frames)
        for _ in range(6):
            renderer.render()
        renderer._arp.arp_stats = real_stats
        renderer._arp.arp_frame_report = real_report
        after = self._targets(renderer)
        drawn = int(renderer._arp_frames) - frames0
        self.assertEqual(drawn, 6, "the steady window drew %d frames" % drawn)
        for key in ("texture_creates", "texture_releases", "view_creates", "set_creates",
                    "set_evictions"):
            if key in before:
                self.assertEqual(after.get(key), before.get(key),
                                 "%s moved across six frames of an unchanged scene" % key)
        self.assertEqual(counted["frame_report"], 6,
                         "6 frames read the frame report %d times" % counted["frame_report"])
        # ``AdvRenderPipeline.render`` builds the table once, as the last act of the frame
        # (pipeline.py, ``report = self.arp_stats()``), and the seam reads that through
        # ``arp_frame_report``. Six builds for six frames is therefore "the seam asked for one
        # of them itself"; twelve would be the old double build this change removes.
        self.assertEqual(counted["arp_stats"], 6,
                         "a frame built its report %d times; the seam must read the one the "
                         "pipeline already made" % counted["arp_stats"])
        self.assertEqual(after.get("cache_drops", 0), before.get("cache_drops", 0))

    def test_a_resize_still_builds_the_targets_it_must(self):
        """The companion case: without it the zero above could be a frame that never ran."""
        renderer = self._renderer()
        renderer.render()
        before = self._targets(renderer)
        renderer.resize(self.WIDTH + 64, self.HEIGHT + 32)
        renderer.render()
        after = self._targets(renderer)
        self.assertGreater(after.get("texture_creates", 0), before.get("texture_creates", 0),
                           "a resize created no textures, so nothing here was rendered")

    def test_the_packed_blocks_survive_the_memo_byte_for_byte(self):
        """The memo may not move the picture: the blocks must equal a fresh pack."""
        renderer = self._renderer()
        renderer.render()
        state = renderer._arp_state
        ctx = renderer._arp_context(None, self.WIDTH, self.HEIGHT)
        self.assertEqual(ctx.params, real_abi.pack_params(arp_params.normalize(state)))
        self.assertEqual(ctx.hiz, real_abi.pack_hiz(
            self.WIDTH, self.HEIGHT,
            max(1, int(real_ids.mip_chain_size(self.WIDTH, self.HEIGHT)))))


class TestPipelinedReadback(unittest.TestCase):
    """The pipelined presentation door against a real device: bytes, drain, generations.

    The three hazards the wiring has to answer for, pinned at the only level that can
    answer them -- the map itself:

    * a still camera delivers the same bytes one encode later as the synchronous read
      returns now, both through a live harvest and through the drain;
    * the drain waits on the promise of a copy that is still ``pending`` -- a second
      ``map_sync`` on a pending buffer raises in this binding, so a drain that took that
      route would drop exactly the settled frame it exists to deliver;
    * a resize between issue and harvest retires the copy by generation: no array of a
      dead target is ever handed to a caller, and the drop counter moves;
    * ``converge=True`` on this door is refused before anything moves -- pumping from a
      second door is exactly the second ``_arp_converge`` call site the seam audit pins,
      and a pump blocks, which contradicts the door's own never-blocks promise;
    * a recycled staging buffer delivers the frame it names, not the one still sitting
      in it: a live pump reuses the buffer it just harvested, so a promise that resolved
      before its copy landed would hand back the frame before last under the new frame's
      number. The still-target case cannot see this -- a recycled buffer holding the
      identical still picture is indistinguishable from the fresh copy;
    * both staging buffers still owned by unresolved copies -- the issue refuses: nothing
      is submitted, the stall counter is the tick's surfacing, the caller keeps the bitmap
      it holds, and the door issues again on the next call instead of dying of the stall.
    """

    WIDTH = 320
    HEIGHT = 240

    def setUp(self):
        if not FULL:
            self.skipTest("pipelined readback case: ATREEVIEWER_FULL=1 required")
        import tests.test_render_channels as trc
        self.trc = trc
        if trc._STATE.get("device") is None and trc._STATE.get("skip") is None:
            trc.setUpModule()
        self.device = trc._STATE.get("device")
        if self.device is None:
            self.skipTest("no wgpu device for the pipelined readback: %s"
                          % (trc._STATE.get("skip") or "the probe returned none"))

    def _renderer(self, arp: bool = True):
        from atreeviewer.render import offscreen
        from atreeviewer.render.geometry import RenderItem

        renderer = offscreen.make_renderer(self.WIDTH, self.HEIGHT, device=self.device)
        self.addCleanup(renderer.dispose)
        renderer.set_materials(self.trc._STATE["scene_materials"])
        cube = self.trc._STATE["cube"]
        items = []
        for index, offset in enumerate((-0.45, 0.0, 0.45)):
            transform = numpy.diag([1.0, 1.0, 1.0, 1.0]).astype(numpy.float32)
            transform[0][3] = offset
            items.append(RenderItem(
                geo=renderer.geometry_cache.upload(cube, transform),
                node=200 + index, representation_index=11))
        renderer.set_items(items)
        renderer.set_camera(*self.trc._STATE["cube_camera"])
        state = dict(arp_params.defaults())
        state["enable"] = bool(arp)
        renderer.set_arp_params(state)
        renderer.set_arp_enabled(bool(arp))
        return renderer

    @staticmethod
    def _gates(renderer):
        return renderer.stats().get("gates") or {}

    def _harvest_with_door(self, renderer, frame):
        """Poll the door (never the drain) until the copy of ``frame`` lands, or give up."""
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            pair = renderer.read_pixels_pipelined(converge=False)
            if pair is not None and int(pair[1]) == int(frame):
                return pair
            time.sleep(0.02)
        return None

    def test_the_gates_publish_the_four_door_counters(self):
        renderer = self._renderer()
        renderer.render()
        gates = self._gates(renderer)
        for key in ("readback_harvests", "readback_waits", "readback_stalls",
                    "readback_drops"):
            self.assertIn(key, gates, "stats() lost the pipelined door counter %s" % key)
            self.assertIsInstance(gates[key], int)

    def test_a_still_target_harvests_the_sync_bytes_one_encode_later(self):
        """Hazard (a): nothing re-drew, so the pipelined array is the synchronous read."""
        renderer = self._renderer()
        renderer.render()
        frame = int(renderer._frames)
        sync = numpy.asarray(renderer.read_pixels(refresh=False, converge=False))
        self.assertEqual(sync.shape[:2], (self.HEIGHT, self.WIDTH))
        before = self._gates(renderer)
        first = renderer.read_pixels_pipelined(converge=False)   # issues the copy
        self.assertIsNone(first, "the first door call handed out pixels it never copied")
        pair = self._harvest_with_door(renderer, frame)
        self.assertIsNotNone(pair, "the copy of frame %d never harvested through the door"
                             % frame)
        array, delivered = pair
        self.assertEqual(int(delivered), frame)
        self.assertEqual(array.shape, sync.shape)
        self.assertTrue(numpy.array_equal(array, sync),
                        "the pipelined harvest is not the byte-identical picture the "
                        "synchronous read returns for a target nothing re-drew")
        after = self._gates(renderer)
        self.assertGreater(after["readback_harvests"], before["readback_harvests"],
                           "a delivered copy did not move readback_harvests")
        self.assertEqual(after["readback_drops"], before["readback_drops"],
                         "a still target lost its copy: drops moved without any target change")

    def test_the_drain_waits_on_the_pending_promise_not_a_second_map(self):
        """Hazard (b): draining a still-pending copy delivers it instead of raising.

        Called straight after the issue tick, the slot is ``pending``; the binding
        refuses any fresh map on a buffer that is not unmapped, so this is the path the
        idle-stop pays and the one the original door got wrong.
        """
        renderer = self._renderer()
        renderer.render()
        frame = int(renderer._frames)
        before = self._gates(renderer)
        self.assertIsNone(renderer.read_pixels_pipelined(converge=False))
        pair = renderer.drain_readback()
        self.assertIsNotNone(pair, "the drain lost the copy the live tick left in flight")
        array, delivered = pair
        self.assertEqual(int(delivered), frame,
                         "the drain delivered frame %r, not the frame %d the tick issued"
                         % (delivered, frame))
        self.assertEqual(array.shape, (self.HEIGHT, self.WIDTH, 4))
        after = self._gates(renderer)
        self.assertGreater(after["readback_harvests"], before["readback_harvests"])
        self.assertEqual(after["readback_drops"], before["readback_drops"],
                         "a drain that could not wait took the settled frame as a drop")
        self.assertIsNone(renderer.drain_readback(), "the drain delivered the same copy twice")

    def test_a_resize_mid_flight_drops_the_dead_target_and_delivers_the_new_one(self):
        """Hazard (c): the generation check must never hand back an array of a dead target."""
        renderer = self._renderer()
        renderer.render()
        before = self._gates(renderer)
        self.assertIsNone(renderer.read_pixels_pipelined(converge=False))   # copy of gen N
        renderer.resize(self.WIDTH + 64, self.HEIGHT + 32)                  # bumps the generation
        mid = renderer.read_pixels_pipelined(converge=False)                # retires it, issues new
        self.assertIsNone(mid, "a copy of the retired target reached the caller")
        renderer.render()
        pair = renderer.drain_readback()
        after = self._gates(renderer)
        self.assertGreater(after["readback_drops"], before["readback_drops"],
                           "the stale-generation copy was retired without being counted")
        if pair is not None:
            array, _frame = pair
            self.assertEqual(array.shape, (self.HEIGHT + 32, self.WIDTH + 64, 4),
                             "the drain delivered an array of the dead extent")

    def test_an_arp_toggle_mid_flight_keeps_the_issued_copy(self):
        """The toggle re-arms passes but does not rebuild the color target: no stale drop."""
        renderer = self._renderer()
        renderer.render()
        frame = int(renderer._frames)
        before = self._gates(renderer)
        self.assertIsNone(renderer.read_pixels_pipelined(converge=False))
        renderer.set_arp_enabled(False)
        renderer.render()
        pair = renderer.drain_readback()
        after = self._gates(renderer)
        self.assertEqual(after["readback_drops"], before["readback_drops"],
                         "an ARP toggle retired a copy whose target is still alive")
        self.assertIsNotNone(pair, "the copy issued before the toggle never arrived")
        self.assertEqual(int(pair[1]), frame)
        self.assertEqual(pair[0].shape, (self.HEIGHT, self.WIDTH, 4))

    def test_the_door_refuses_to_pump(self):
        """Hazard (d): ``converge=True`` on this door must raise, not pump.

        Pumping from a second door is the second ``_arp_converge`` call site
        ``tests.test_advrender_seam`` audits ``read_pixels`` against, and a pump blocks
        by definition, which contradicts this door's own never-blocks promise. The
        refusal must also happen before anything moves: no frame drawn, no copy issued.
        """
        renderer = self._renderer()
        renderer.render()
        frames = int(renderer._frames)
        before = self._gates(renderer)
        with self.assertRaises(ValueError) as caught:
            renderer.read_pixels_pipelined(converge=True)
        message = str(caught.exception)
        self.assertEqual(len(message.splitlines()), 1,
                         "the door's refusal must stay one line, got %r" % message)
        self.assertTrue(message.isascii(),
                        "the door's refusal must stay ASCII: %r" % message)
        self.assertIn("read_pixels", message,
                      "the refusal must name the door that does pump")
        self.assertEqual(int(renderer._frames), frames,
                         "the refused call drew anyway: the pump is refused, not deferred")
        after = self._gates(renderer)
        for key in ("readbacks", "readback_harvests", "readback_waits",
                    "readback_stalls", "readback_drops"):
            self.assertEqual(after.get(key, 0), before.get(key, 0),
                             "the refused call moved %s" % key)

    def _orbit_step(self, renderer, step):
        """Draw one live tick of a slow orbit: a new camera, then a render."""
        from atreeviewer.render import camera_util
        view, proj, eye = self.trc._STATE["cube_camera"]
        center, _radius = camera_util.bounds_center_radius(
            self.trc._STATE["cube"].bounds)
        angle = 0.08 * float(step)
        center = numpy.asarray(center, numpy.float32)
        rel = numpy.asarray(eye, numpy.float32).reshape(3) - center
        rot = numpy.array([[math.cos(angle), 0.0, math.sin(angle)],
                           [0.0, 1.0, 0.0],
                           [-math.sin(angle), 0.0, math.cos(angle)]], numpy.float32)
        eye_k = center + rot @ rel
        view_k = camera_util.look_at(eye_k, center)
        renderer.set_camera(view_k, proj, eye_k)
        renderer.render()

    def test_a_recycled_buffer_delivers_the_frame_it_names(self):
        """Hazard (e): a reused staging buffer must carry its new frame, not its old one.

        The pool holds two buffers and a live pump reuses the one it just harvested, so
        every harvest after the first reads a buffer whose previous physical content is
        the frame before last. A promise that resolved before its copy landed would hand
        back exactly those stale bytes under the new frame's number. The still-target
        case cannot see this, so the sequence gives every frame a different picture and
        checks each harvest against the synchronous read of the frame it names, taken
        before anything re-drew.
        """
        renderer = self._renderer()
        syncs = {}
        self._orbit_step(renderer, 1)
        frame1 = int(renderer._frames)
        syncs[frame1] = numpy.asarray(renderer.read_pixels(refresh=False, converge=False))
        self.assertIsNone(renderer.read_pixels_pipelined(converge=False),
                          "the first door call handed out pixels it never copied")
        previous = frame1
        for step in (2, 3, 4):
            self._orbit_step(renderer, step)
            frame = int(renderer._frames)
            pair = self._harvest_with_door(renderer, previous)
            self.assertIsNotNone(pair,
                                 "the copy of frame %d never harvested through the door"
                                 % previous)
            array, delivered = pair
            self.assertEqual(int(delivered), previous,
                             "the door delivered frame %r, not the copy it was asked for"
                             % (delivered,))
            self.assertTrue(numpy.array_equal(array, syncs[previous]),
                            "the harvest labeled frame %d is not the picture the "
                            "synchronous read of that frame returned: a recycled "
                            "staging buffer delivered the frame before last" % previous)
            syncs[frame] = numpy.asarray(renderer.read_pixels(refresh=False, converge=False))
            self.assertFalse(numpy.array_equal(syncs[previous], syncs[frame]),
                             "orbit step %d drew the same picture twice, so this "
                             "sequence can no longer tell a stale buffer from a fresh "
                             "one" % step)
            previous = frame
        after = self._gates(renderer)
        self.assertEqual(after.get("readback_drops", 0), 0,
                         "a live orbit retired a copy of a target that never died")
        self.assertEqual(after.get("readback_stalls", 0), 0,
                         "a two-buffer pool stalled on a pump that frees as it harvests")

    def test_a_pool_exhaustion_stall_submits_nothing_and_the_door_survives_it(self):
        """Hazard (f): both staging buffers in flight -- the issue refuses and counts it.

        The pool holds two buffers at most, and a tick that finds both still owned by
        unresolved copies has nowhere to put a new one: ``_issue_copy`` counts
        ``readback_stalls``, submits nothing, and the caller keeps the bitmap it holds --
        the same hold the route gives a copy that is merely late, never a stale or
        repeated picture. The stall must not kill the door: the next call that finds a
        free buffer issues a copy again and the drain still delivers it. The counter is
        the surfacing the design specifies; this is the one degradation path that had
        no test.
        """
        renderer = self._renderer()
        renderer.render()
        frames = int(renderer._frames)
        before = self._gates(renderer)
        stride = ((self.WIDTH * 4 + 255) // 256) * 256

        class StuckBuffer:
            """A staging buffer that never resolves, so its pool slot stays owned."""

            def __init__(self):
                self.map_state = "pending"

            def unmap(self):
                self.map_state = "unmapped"

        stuck = [StuckBuffer(), StuckBuffer()]
        generation = int(renderer._target_generation)
        renderer._read_slots = [{"buffer": buffer, "frames": frames, "stride": stride,
                                 "height": self.HEIGHT, "generation": generation,
                                 "promise": None} for buffer in stuck]
        renderer._read_pool = [{"stride": stride, "height": self.HEIGHT,
                                "buffer": buffer} for buffer in stuck]
        pair = renderer.read_pixels_pipelined(converge=False)
        self.assertIsNone(pair, "a stalled tick handed out pixels it never copied")
        after = self._gates(renderer)
        self.assertEqual(after["readback_stalls"], before["readback_stalls"] + 1,
                         "a pool with no free buffer did not count its stall")
        self.assertEqual(after["readbacks"], before["readbacks"],
                         "a stalled tick submitted a copy anyway")
        self.assertEqual(after["readback_harvests"], before["readback_harvests"],
                         "a stalled tick harvested something it did not own")
        self.assertEqual(after["readback_drops"], before["readback_drops"],
                         "a stall retired the copies it refused to displace")
        self.assertGreater(after["readback_waits"], before["readback_waits"],
                           "a tick that harvested nothing did not book the wait")
        renderer._read_slots = []
        renderer._read_pool = []
        renderer.render()
        self.assertIsNone(renderer.read_pixels_pipelined(converge=False),
                          "the tick after the stall issued nothing to harvest")
        pair = renderer.drain_readback()
        self.assertIsNotNone(pair, "the door never recovered from one pool stall")
        array, delivered = pair
        self.assertEqual(int(delivered), int(renderer._frames),
                         "the recovery drain delivered %r, not the frame it issued"
                         % (delivered,))
        self.assertEqual(array.shape, (self.HEIGHT, self.WIDTH, 4))
        settled = self._gates(renderer)
        self.assertEqual(settled["readback_stalls"], after["readback_stalls"],
                         "the recovery tick stalled a second time")
        self.assertEqual(settled["readback_drops"], after["readback_drops"],
                         "the recovery retired a live copy")


if __name__ == "__main__":
    unittest.main(verbosity=2)
