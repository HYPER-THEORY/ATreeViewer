"""An ARP frame must present the picture it drew and not the one it inherited.

Three defects are pinned here, all of them in the seam between ``renderer.py`` and
``advrender``, and all of them of the same family: the report said one thing and the
picture said another.

1. **A frame whose geometry passes drew nothing still reached the screen.** ``arp_shade``
   and ``arp_visibility`` latch themselves down on a bind group the driver refuses (the
   voxel arm at 146 leaves overflows ``max_*_buffer_binding_size``), and from then on their
   ``encode`` returns at once -- nothing reaches the pipeline as an exception, so
   ``_Record.encoded`` stays true and the pipeline counts the pass as run. The frame that
   meets the refusal for the first time is caught inside ``_run_stage`` and counted as a
   skip, and neither shape stops the submit: the tone pass then faithfully maps an ``hdr``
   target the last frame filled. Measured (``_rescue/probes/probe_arms_head.py``): a session
   that drew the mesh arm and then switched the same nodes to their voxel representation
   reported ``shading = {active: False, frames: 33}`` -- thirty-three frames from the
   *mesh* arm, zero from the voxel one -- and still produced a PNG of a plausible canopy,
   which on opening is the dim, smeared mesh silhouette with the branch shape still in it.
   A fresh session that never drew the mesh arm produces pure black from the same switch.
   The black one is honest; the canopy is a lie, and it is the lie contract 10.3 forbids in
   its worst form: nothing about the picture tells the viewer the switch did nothing.
   The mechanism is ``pipeline.CORE_SLOTS`` -- already declared, already documented as
   "a frame that loses one of these has no picture to report", and never read by any
   production code. ``render()`` now decides displayability from it, and the seam routes a
   frame it refuses through the one strike path it already uses for a raising pipeline, so
   the shipped path draws the frame and the note lane says so. The refused frame's report is
   kept for the panel as values and nothing else: the pipeline it describes has been disposed
   by then, so the snapshot passes through the seam's own ``arp_plain_fields`` rule and names in
   ``held`` the tables it had to drop.

2. **``_arp_prev_view_proj`` multiplied the wrong way round.** The frame projects through
   ``abi.pack_camera``'s ``base = mat4_mul(proj_m, view_m)``, and ``abi.mat4_flat`` reads a
   flat sixteen as rows, so the previous frame's matrix has to be ``proj @ view``. The seam
   handed over ``view @ proj``. It is invisible today only because the TAA pass overwrites
   that lane with its own correct product (``post._taa_camera_bytes``), which is the same
   reason the reprojection bug survived as long as it did. The cases below pin the seam
   against the two things that actually consume the value -- ``abi.pack_camera`` and the
   working ``post.unjittered_view_proj`` -- with matrices chosen so that a transposition
   cannot satisfy both.

3. **``ARP_REQUIRED_MEMBERS`` certified a call the seam no longer makes and omitted the one
   it does**, and the door that reads it recorded a gap only when *none* of a module's
   members was callable, so the stale name hid the missing one forever.

No pytest (contract 7), ASCII only. Cases 1 to 3 need no device; the frame cases at the
bottom need ``ATREEVIEWER_FULL=1``, a live wgpu device and the shipped tree asset, and skip
with the reason otherwise.
"""

from __future__ import annotations

import ast
import hashlib
import os
import sys
import unittest

import numpy

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from atreeviewer.render import camera_util  # noqa: E402
from atreeviewer.render import renderer as renderer_module  # noqa: E402
from atreeviewer.render.advrender import abi as arp_abi  # noqa: E402
from atreeviewer.render.advrender import ids as arp_ids  # noqa: E402
from atreeviewer.render.advrender import params as arp_params  # noqa: E402
from atreeviewer.render.advrender import pipeline as arp_pipeline  # noqa: E402
from atreeviewer.render.advrender import post as arp_post  # noqa: E402

ViewerRenderer = renderer_module.ViewerRenderer
FULL = os.environ.get("ATREEVIEWER_FULL", "") == "1"

RENDERER_SOURCE = os.path.join(_ROOT, "atreeviewer", "render", "renderer.py")

#: A camera whose view and projection do not commute, which is what makes the
#: order cases below able to fail. An identity anywhere would pass in both orders.
VIEW = camera_util.look_at((1.7, 2.3, -4.1), (0.0, 0.2, 0.0), (0.1, 1.0, 0.0))
PROJ = camera_util.perspective(fov_y_deg=50.0, aspect=1.6, near=0.05, far=40.0)


# ---------------------------------------------------------------------------
# 1. the pipeline's own verdict on the frame it just encoded
# ---------------------------------------------------------------------------


def _ttp():
    """``tests/test_advrender_pipeline.py``, for its stub stages and its recorder.

    Imported lazily for the reason the acceptance suite gives for ``_channels``: the file
    builds no device and imports no shader at module scope, so the default tier pays
    nothing for reusing its scaffolding.
    """
    from tests import test_advrender_pipeline as module

    return module


def _lying_stage(name, log, alive, extra=None):
    """A stage whose ``encode`` returns without touching the encoder.

    This is exactly what ``advrender/raster.py`` does once it has latched itself down:
    ``if self._dead: return`` ahead of any device call, so nothing raises, the pipeline
    records the pass as encoded, and the frame carries on with an attachment the earlier
    frame filled.
    """
    ttp = _ttp()
    stats = {"frames": 0, "active": alive}
    stats.update(extra or {})
    return ttp.StubStage(name, log, stats=stats)


def _pair_report(mandatory_alive, optional_alive=True):
    """A ``stages.StagePair.stats()`` shape, mandatory member first as it builds it."""
    return {
        "slot": "visibility",
        "members": {
            "arp-visibility": {"active": mandatory_alive,
                               "error": "" if mandatory_alive
                               else "Validation Error: binding too large"},
            "arp-ground": {"active": optional_alive},
        },
    }


def _foreign_values(value, seen=None):
    """The leaves of a report no reply can carry -- live objects, in practice.

    The mirror of the seam's own rule (``renderer.arp_wire_field``): scalars, ``numpy`` scalars
    and containers of them travel; anything else is a thing a frame owns. The refused frame's
    snapshot is stored after the pipeline has been disposed, so a report holding one of these
    would name an object the session already destroyed.
    """
    seen = set() if seen is None else seen
    if id(value) in seen:
        return []
    seen.add(id(value))
    if value is None or isinstance(value, (bool, int, float, str)):
        return []
    unwrap = getattr(value, "item", None)
    if callable(unwrap):
        try:
            scalar = unwrap()
        except Exception:
            return [value]
        return _foreign_values(scalar, seen)
    if isinstance(value, (dict, list, tuple)):
        members = value.values() if isinstance(value, dict) else value
        out = []
        for member in members:
            out.extend(_foreign_values(member, seen))
        return out
    return [value]


class ArpFrameContributionTest(unittest.TestCase):
    """``CORE_SLOTS`` gets teeth: the frame says whether it is its own picture."""

    def _pipeline(self, **stages):
        ttp = _ttp()
        log = []
        table = {}
        for name in arp_pipeline.PASS_SLOTS:
            table[name] = stages.get(name) or ttp.StubStage(name, log)
        pipe, _used, _log = ttp.build(stages=table, log=log)
        return pipe, log

    def _draw(self, pipe):
        _ttp().draw(pipe)
        return pipe

    def test_a_frame_that_drew_everything_is_displayable(self):
        pipe, _log = self._pipeline()
        self._draw(pipe)
        self.assertEqual("", pipe.frame_defect(),
                         "a healthy ARP frame was called not displayable")
        self.assertTrue(pipe.arp_stats()["displayable"])

    def test_a_core_pass_that_raised_leaves_the_frame_not_displayable(self):
        pipe, _log = self._pipeline()
        _ttp().draw(pipe, )  # first frame is clean
        # The stub raises on its second encode, which is the "pass left the frame" shape.
        pipe._stages["shading"].fail_on.add(("encode", 2))
        self._draw(pipe)
        self.assertFalse(pipe.arp_stats()["displayable"])
        self.assertIn("shading", pipe.frame_defect())

    def test_a_core_pass_that_silently_drew_nothing_is_still_caught(self):
        """The shape the repro actually produces, and the one ``encoded`` cannot see."""
        dead = _lying_stage("shading", [], False, {"error": "binding too large"})
        pipe, _log = self._pipeline(shading=dead)
        self._draw(pipe)
        passes = pipe.arp_stats()["passes"]["shading"]
        self.assertTrue(passes["encoded"],
                        "the test stage raised, which is not the case under test")
        self.assertFalse(passes["contributed"],
                         "a pass that drew nothing was recorded as having contributed")
        self.assertFalse(pipe.arp_stats()["displayable"])
        defect = pipe.frame_defect()
        self.assertIn("shading drew nothing (binding too large)", defect)
        self.assertNotIn("visibility", defect,
                         "a pass that drew was blamed for a frame it did draw")

    def test_a_dead_pair_member_voids_the_visibility_slot(self):
        """``visibility`` is a pair, so its liveness claim sits one level down."""
        ttp = _ttp()
        log = []
        dead = ttp.StubStage("visibility", log, stats=_pair_report(False))
        pipe, _used, _log = ttp.build(stages={"visibility": dead}, log=log)
        _ttp().draw(pipe)
        self.assertFalse(pipe.arp_stats()["displayable"])
        self.assertIn("visibility drew nothing", pipe.frame_defect())
        self.assertIn("Validation Error: binding too large", pipe.frame_defect())

    def test_a_dead_optional_pair_member_does_not_void_the_frame(self):
        """Only the mandatory half of a pair decides; the optional half is a note."""
        ttp = _ttp()
        log = []
        half = ttp.StubStage("visibility", log, stats=_pair_report(True, False))
        pipe, _used, _log = ttp.build(stages={"visibility": half}, log=log)
        _ttp().draw(pipe)
        self.assertTrue(pipe.arp_stats()["displayable"],
                        "a dead optional member voided a frame that drew its geometry")

    def test_a_stage_that_reports_no_liveness_is_not_accused(self):
        """Absence of a claim is not a confession.

        ``advrender/post.py``, ``hiz.py`` and ``shadow.py`` report timings and
        counters and no ``active`` key at all (``ao.py`` scopes one to its DFAO
        lane since the build chain learned the cull's shape); a rule that read
        silence as deadness would turn every healthy frame into a refused one.
        """
        quiet = _lying_stage("tonemap", [], True, None)
        quiet.stats_given = {"frames": 1}
        pipe, _log = self._pipeline(tonemap=quiet)
        _ttp().draw(pipe)
        self.assertTrue(pipe.arp_stats()["displayable"])

    def test_a_non_core_pass_may_stay_out_of_the_frame(self):
        """A switched-off AO term degrades the picture; it does not void it."""
        for name in ("shadow", "hiz", "dfao", "gtao", "contact", "composite", "smaa"):
            pipe, _log = self._pipeline(**{name: _lying_stage(name, [], False)})
            _ttp().draw(pipe)
            self.assertTrue(pipe.arp_stats()["displayable"],
                            "slot %s voided a frame whose geometry drew" % name)

    def test_a_missing_core_stage_is_not_displayable(self):
        """No stage in a core slot means no picture, and it has to be said that way."""
        ttp = _ttp()
        log = []
        table = {}
        for name in arp_pipeline.PASS_SLOTS:
            if name != "shading":
                table[name] = ttp.StubStage(name, log)
        pipe = ttp.make_pipeline(table)
        _ttp().draw(pipe)
        self.assertFalse(pipe.arp_stats()["displayable"])
        self.assertIn("shading has no stage", pipe.frame_defect())

    def test_the_verdict_reaches_the_note_lane_in_words(self):
        dead = _lying_stage("shading", [], False, {"error": "buffer binding exceeds limit"})
        pipe, _log = self._pipeline(shading=dead)
        _ttp().draw(pipe)
        joined = " | ".join(pipe.notes())
        self.assertIn("frame is not presentable", joined)
        self.assertIn("shading drew nothing (buffer binding exceeds limit)", joined)

    def test_the_stats_row_says_which_slots_ran_and_which_did_not(self):
        dead = _lying_stage("shading", [], False, {"error": "boom"})
        pipe, _log = self._pipeline(shading=dead)
        _ttp().draw(pipe)
        stats = pipe.arp_stats()
        self.assertFalse(stats["displayable"])
        core = stats["core"]
        self.assertEqual(sorted(arp_pipeline.CORE_SLOTS), sorted(core))
        self.assertTrue(core["visibility"]["ran"])
        self.assertFalse(core["shading"]["ran"])
        self.assertEqual("boom", core["shading"]["why"])
        self.assertTrue(core["tonemap"]["ran"])

    def test_a_clean_frame_after_a_dead_one_retracts_the_verdict(self):
        """The claim is about this frame and must not outlive it."""
        alive = _lying_stage("shading", [], True)
        pipe, _log = self._pipeline(shading=alive)
        _ttp().draw(pipe)
        self.assertTrue(pipe.arp_stats()["displayable"])
        pipe._stages["shading"].stats_given = {"active": False, "error": "latched down"}
        _ttp().draw(pipe)
        self.assertFalse(pipe.arp_stats()["displayable"])
        pipe._stages["shading"].stats_given = {"active": True}
        _ttp().draw(pipe)
        self.assertTrue(pipe.arp_stats()["displayable"],
                        "a recovered stage left the session reporting a dead frame")

    def test_a_stage_whose_stats_raise_is_not_read_as_dead(self):
        """A reporting fault costs the claim, not the frame."""
        ttp = _ttp()
        log = []
        noisy = ttp.StubStage("shading", log, stats={"active": True},
                              fail_on={("stats", 1), ("stats", 2), ("stats", 3),
                                       ("stats", 4), ("stats", 5), ("stats", 6)})
        pipe, _used, _log = ttp.build(stages={"shading": noisy}, log=log)
        _ttp().draw(pipe)
        self.assertTrue(pipe.arp_stats()["displayable"])

    def test_the_defect_line_is_one_printable_ascii_run(self):
        dead = _lying_stage("shading", [], False,
                            {"error": "line one\nline\ttwo \x00 bell"})
        pipe, _log = self._pipeline(shading=dead)
        _ttp().draw(pipe)
        line = pipe.frame_defect()
        self.assertNotIn("\n", line)
        self.assertTrue(all(0x20 <= ord(ch) <= 0x7E for ch in line), repr(line))

    def test_a_reason_longer_than_the_budget_is_clipped_and_marked(self):
        dead = _lying_stage("shading", [], False, {"error": "x" * 900})
        pipe, _log = self._pipeline(shading=dead)
        _ttp().draw(pipe)
        line = pipe.frame_defect()
        self.assertLess(len(line), 400, "the frame defect grew without a bound")
        self.assertTrue(line.endswith("...") or "..." in line, repr(line[-40:]))


# ---------------------------------------------------------------------------
# 2. the seam: a refused frame never reaches the screen
# ---------------------------------------------------------------------------


class _Encoder(object):
    def __init__(self, log):
        self._log = log

    def finish(self):
        self._log.append("finish")
        return "command-buffer"


class _Device(object):
    def __init__(self, log):
        self._log = log

    def create_command_encoder(self, label=""):
        self._log.append(("encoder", label))
        return _Encoder(self._log)


class _Queue(object):
    def __init__(self):
        self.submits = []

    def submit(self, buffers):
        self.submits.append(list(buffers))


class _FramePipeline(object):
    """A pipeline object as the seam sees it: one report, one verdict."""

    def __init__(self, defect="", stats=None):
        self._defect = defect
        self._stats = stats if stats is not None else {"passes": {}, "frames": 1}
        self.renders = 0
        self.disposed = 0

    def render(self, encoder, ctx):
        self.renders += 1
        return dict(self._stats)

    def frame_defect(self):
        return self._defect

    def arp_stats(self):
        return dict(self._stats)

    def notes(self):
        return []

    def convergence_frames_needed(self):
        return 0

    def dispose(self):
        self.disposed += 1


class _FrameSeam(object):
    """Just enough ``ViewerRenderer`` for ``_render_arp`` to run against.

    The methods the frame reaches for are the production ones wherever they carry the
    decision under test (``_arp_pipeline_stats``), and fixed stand-ins where they only
    touch a device the case has not got. ``_render`` records that the shipped path was
    asked for the frame, which is the whole point of the refusal.
    """

    def __init__(self, pipeline):
        self._log = []
        self._device = _Device(self._log)
        self._queue = _Queue()
        self._arp = pipeline
        self._arp_modules = {}
        self._arp_report = None
        self._arp_stage_view = None
        self._arp_stage_notes = []
        self._arp_frame_notes = []
        self._arp_frames = 0
        self._arp_history_frames = 0
        self._arp_encode_ms = 0.0
        self._arp_frame_ms = 0.0
        self._arp_convergence = 0
        self._arp_convergence_target = 32
        self._arp_seen = False
        self._arp_enabled = True
        self._arp_failed = False
        self._arp_error = ""
        self._frames = 10
        self._scene_revision = 3
        self._frame_scene_revision = -1
        self._last_gpu_wait_ms = None
        self._last_frame_ms = 0.0
        self._last_submit_ms = 0.0
        self._disposed = False
        self.shipped = []
        self.notes_written = []
        self.released = 0

    # -- collaborators the frame owns -------------------------------------

    def _arp_context(self, view, width, height):
        return "frame-context"

    def _arp_frame_notes_for(self):
        return list(self._arp_frame_notes)

    def _arp_pipeline_stats(self):
        return ViewerRenderer._arp_pipeline_stats(self)

    def _arp_frame_snapshot(self, stats):
        return ViewerRenderer._arp_frame_snapshot(self, stats)

    def _arp_frame_verdict(self):
        return ViewerRenderer._arp_frame_verdict(self)

    def _arp_convergence_after(self):
        return 0

    def _arm_gpu_sentinel(self, encoder):
        return None

    def _collect_gpu_sentinel(self, sentinel, submitted):
        return None

    def _release_arp_objects(self):
        self.released += 1
        self._arp = None
        self._arp_modules = {}

    def _note(self, text):
        self.notes_written.append(str(text))

    def _render(self, view, width, height):
        self.shipped.append((view, width, height))
        return 1.0


class ArpRefusedFrameTest(unittest.TestCase):
    """A frame the pipeline calls unpresentable must not be submitted, and must be redrawn."""

    def _seam(self, defect="", stats=None):
        return _FrameSeam(_FramePipeline(defect=defect, stats=stats))

    def test_a_frame_that_drew_its_geometry_is_submitted_once(self):
        seam = self._seam("")
        ViewerRenderer._render_arp(seam, "color-view", 64, 48)
        self.assertEqual([["command-buffer"]], seam._queue.submits)
        self.assertEqual([], seam.shipped,
                         "a healthy ARP frame was handed to the shipped path")
        self.assertEqual(1, seam._arp_frames)
        self.assertFalse(seam._arp_failed)

    def test_a_frame_with_no_picture_of_its_own_is_never_submitted(self):
        seam = self._seam("shading drew nothing (binding too large)")
        ViewerRenderer._render_arp(seam, "color-view", 64, 48)
        self.assertEqual([], seam._queue.submits,
                         "an ARP frame with no picture of its own reached the queue")
        self.assertEqual([("color-view", 64, 48)], seam.shipped,
                         "the shipped path was not asked to draw the frame")
        self.assertTrue(seam._arp_failed,
                        "the session kept trying an ARP route that draws nothing")
        self.assertEqual(1, seam.released)
        self.assertEqual(0, seam._arp_frames,
                         "a frame nobody submitted was counted as an ARP frame")

    def test_the_refused_frame_names_its_passes_in_the_note_lane(self):
        seam = self._seam("visibility drew nothing (too large); shading has no stage")
        ViewerRenderer._render_arp(seam, "color-view", 64, 48)
        joined = " || ".join(seam.notes_written)
        self.assertIn("arp is unavailable", joined)
        self.assertIn("visibility drew nothing (too large)", joined)
        self.assertIn("shading has no stage", joined)

    def test_the_reported_reason_is_the_panel_sentence(self):
        seam = self._seam("shading drew nothing (binding too large)")
        ViewerRenderer._render_arp(seam, "color-view", 64, 48)
        self.assertEqual(
            "the arp frame is not presentable: shading drew nothing (binding too large)",
            seam._arp_error)

    def test_the_stage_reports_of_a_refused_frame_survive_for_the_panel(self):
        """The refusal must not cost the evidence that explains it."""
        stats = {"frames": 4, "displayable": False,
                 "core": {"shading": {"ran": False, "why": "binding too large"}},
                 "passes": {"shading": {"encoded": True, "contributed": False,
                                        "encodes": 0},
                            "tonemap": {"encoded": True, "contributed": True,
                                        "encodes": 4}},
                 "stages": {"shading": {"active": False, "frames": 33}}}
        seam = self._seam("shading drew nothing (binding too large)", stats=stats)
        ViewerRenderer._render_arp(seam, "color-view", 64, 48)
        self.assertIsNotNone(seam._arp_report,
                             "a refused frame left the stage lane with nothing to quote")
        pipeline = seam._arp_report["pipeline"]
        self.assertFalse(pipeline["displayable"])
        self.assertFalse(pipeline["passes"]["shading"]["contributed"])
        self.assertTrue(pipeline["passes"]["tonemap"]["contributed"])

    def test_a_refused_frame_holds_no_object_of_the_pipeline_it_disposed(self):
        """The snapshot is written after the release, so it may not pin the frame's buffers.

        ``shadow.shadow_painted_for`` is the real case: it records the draw set per node as
        ``(node, buffer, buffer, buffer)``, and a report that keeps it keeps the objects the
        one strike just destroyed for as long as the renderer lives.
        """
        class _Buffer(object):
            def __init__(self, label):
                self.label = label

        draws = _Buffer("arp_draws")
        stats = {"displayable": False, "defect": "shadow left the frame",
                 "core": {"shading": {"ran": False, "why": "binding too large"}},
                 "passes": {"shading": {"encoded": True, "contributed": False,
                                        "encodes": 0}},
                 "stages": {"shadow": {"shadow_painted_for": [[7, draws]], "frames": 33}}}
        seam = self._seam("shading drew nothing (binding too large)", stats=stats)
        ViewerRenderer._render_arp(seam, "color-view", 64, 48)
        pipeline = seam._arp_report["pipeline"]
        self.assertEqual([], _foreign_values(pipeline),
                         "the kept report still names a disposed frame object")
        self.assertEqual(["stages.shadow.shadow_painted_for"], pipeline.get("held"),
                         "a withheld table reads as a stage that never painted anything")
        # The drop is per field, not per table: the stage keeps what it measured.
        self.assertEqual(33, pipeline["stages"]["shadow"]["frames"])
        # And the refusal itself is untouched: the row that condemned the frame is plain.
        self.assertFalse(pipeline["displayable"])
        self.assertEqual("binding too large", pipeline["core"]["shading"]["why"])
        self.assertFalse(pipeline["passes"]["shading"]["contributed"])

    def test_the_snapshot_drops_nothing_a_reply_could_carry(self):
        """The projection is a guard, not a summary: a plain report passes through as is."""
        stats = {"displayable": True, "defect": "", "frames": 4, "cpu_ms": 1.25,
                 "core": {"tonemap": {"ran": True, "why": ""}},
                 "passes": {"tonemap": {"encoded": True, "contributed": True,
                                        "encodes": 4, "last_reason": ""}},
                 "route": ["shading", "tonemap"], "extent": [320, 200]}
        seam = self._seam("")
        self.assertEqual(stats, ViewerRenderer._arp_frame_snapshot(seam, stats))
        self.assertEqual({"value": None}, ViewerRenderer._arp_frame_snapshot(seam, None))

    def test_a_pipeline_that_has_no_such_door_is_left_alone(self):
        """The verdict is additive: a pipeline that cannot answer is not accused."""
        class _Old(object):
            def __init__(self):
                self.renders = 0

            def render(self, encoder, ctx):
                self.renders += 1
                return {"frames": 1}

            def arp_stats(self):
                return {"frames": 1}

        seam = _FrameSeam(_Old())
        ViewerRenderer._render_arp(seam, "color-view", 64, 48)
        self.assertEqual([["command-buffer"]], seam._queue.submits)
        self.assertEqual([], seam.shipped)
        self.assertFalse(seam._arp_failed)

    def test_a_defect_that_cannot_be_read_is_reported_and_not_raised(self):
        class _Broken(_FramePipeline):
            def frame_defect(self):
                raise RuntimeError("the verdict itself blew up")

        seam = _FrameSeam(_Broken())
        ViewerRenderer._render_arp(seam, "color-view", 64, 48)
        self.assertEqual([["command-buffer"]], seam._queue.submits,
                         "a fault in a report path cost the frame that was fine")
        # Any lane a panel reads is acceptable; saying nothing is not. The arp note lane is
        # where a per-frame ARP observation belongs, so that is what production writes.
        channels = seam.notes_written + seam._arp_frame_notes + [seam._arp_error]
        self.assertIn("verdict", " ".join(channels),
                      "an unreadable verdict was silently dropped")
        self.assertFalse(seam._arp_failed,
                         "a reporting fault latched the session out of ARP")


# ---------------------------------------------------------------------------
# 3. the seam's previous-frame matrix
# ---------------------------------------------------------------------------


class ArpPrevMatrixConventionTest(unittest.TestCase):
    """``prev_view_proj`` is the product a frame projects with, not its transpose."""

    def _camera(self):
        return {"view": numpy.asarray(VIEW, numpy.float32),
                "proj": numpy.asarray(PROJ, numpy.float32),
                "eye": numpy.array([1.7, 2.3, -4.1], numpy.float32)}

    def _seam(self):
        seam = _FrameSeam(None)
        seam._camera = self._camera()
        seam._arp_camera_stamp = None
        seam._arp_camera_revision = 1
        seam._arp_prev_matrix = None
        return seam

    def test_the_matrices_under_test_do_not_commute(self):
        """Without this the order cases could pass either way round."""
        self.assertFalse(numpy.allclose(PROJ @ VIEW, VIEW @ PROJ))

    def test_the_previous_matrix_is_proj_over_view(self):
        seam = self._seam()
        previous = ViewerRenderer._arp_prev_view_proj(seam, seam._camera)
        self.assertIsNone(previous, "the first frame has no previous camera to hand back")
        stored = seam._arp_prev_matrix
        self.assertTrue(numpy.allclose(numpy.asarray(stored).reshape(4, 4),
                                       numpy.asarray(arp_abi.mat4_mul(PROJ, VIEW)
                                                    ).reshape(4, 4),
                                       atol=1e-6),
                        "the seam stores a product no frame uses")
        self.assertFalse(numpy.allclose(numpy.asarray(stored).reshape(4, 4),
                                        numpy.asarray(arp_abi.mat4_mul(VIEW, PROJ)
                                                     ).reshape(4, 4),
                                        atol=1e-6),
                        "the stored matrix is the transposed order again")

    def test_the_stored_matrix_reads_back_row_major_as_abi_does(self):
        seam = self._seam()
        ViewerRenderer._arp_prev_view_proj(seam, seam._camera)
        flat = numpy.asarray(seam._arp_prev_matrix, numpy.float32).reshape(-1)
        self.assertEqual(16, flat.size)
        self.assertEqual(tuple(arp_abi.mat4_flat(seam._arp_prev_matrix)),
                         tuple(arp_abi.mat4_flat(flat)),
                         "the flat form the packer reads is not the matrix the seam stored")

    def test_the_lane_the_seam_packs_is_the_lane_taa_would_write(self):
        """Pin against the working path rather than against my own arithmetic.

        ``post._taa_camera_bytes`` overwrites the previous-frame lane with
        ``post.unjittered_view_proj`` of the block, and 49096e9 fixed that function against
        the real shader. If the seam's value disagrees with it, the seam is wrong.
        """
        seam = self._seam()
        ViewerRenderer._arp_prev_view_proj(seam, seam._camera)
        block = arp_abi.pack_camera(
            seam._camera["view"], seam._camera["proj"], seam._camera["eye"], 2.0,
            64, 40, (0.0, 0.0), 7, 0.05, 40.0, 0.01,
            prev_view_proj=seam._arp_prev_matrix)
        lanes = numpy.frombuffer(bytes(block), dtype=numpy.float32)
        packed_prev = lanes[arp_post.CAMERA_PREV_LANES].reshape(4, 4).T
        self.assertTrue(numpy.allclose(packed_prev,
                                       arp_post.unjittered_view_proj(lanes).reshape(4, 4).T,
                                       atol=1e-5),
                        "the seam's prev lane and the TAA's product are different matrices")

    def test_a_frame_at_the_same_camera_repeats_the_same_previous_matrix(self):
        seam = self._seam()
        ViewerRenderer._arp_prev_view_proj(seam, seam._camera)
        first = seam._arp_prev_matrix
        again = ViewerRenderer._arp_prev_view_proj(seam, seam._camera)
        self.assertIs(first, again)
        self.assertTrue(numpy.allclose(numpy.asarray(again).reshape(4, 4),
                                       numpy.asarray(first).reshape(4, 4)))

    def test_the_convention_is_written_against_the_packer_and_not_a_literal(self):
        """A reader must find the order stated where the seam sets it.

        The bug was possible because the line carried no order claim at all, so the guard is
        that the multiplication in ``_arp_prev_view_proj`` names the projection first.
        """
        source = "\n".join(_renderer_source_lines())
        tree = ast.parse(source)
        body = None
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "_arp_prev_view_proj":
                body = node
                break
        self.assertIsNotNone(body, "the seam no longer owns the previous matrix")
        products = [node for node in ast.walk(body)
                    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.MatMult)]
        self.assertEqual(1, len(products), "the seam multiplies twice in one place")
        dumped = ast.dump(products[0].left)
        self.assertIn("proj", dumped, "projection is not the left factor any more")


# ---------------------------------------------------------------------------
# 4. the membership door
# ---------------------------------------------------------------------------


def _table_row(name):
    for module_name, members in renderer_module.ARP_REQUIRED_MEMBERS:
        if module_name == name:
            return tuple(members)
    raise AssertionError("no row for %s" % name)


def _requirements(row):
    """A row's entries as ``(alternative names)`` pairs.

    The table lets one entry offer several spellings of the same call -- ``sources`` answers
    under ``build_arp_draws`` or ``build`` -- which is the only reason a stale name could sit
    in a row at all. Each entry is a name, or a tuple of names of which one must exist.
    """
    out = []
    for entry in row:
        if isinstance(entry, str):
            out.append((entry,))
        else:
            out.append(tuple(entry))
    return out


def _renderer_source_lines():
    with open(RENDERER_SOURCE, "r", encoding="utf-8") as handle:
        return handle.read().splitlines()


def _table_literal_lines():
    """The lines the ``ARP_REQUIRED_MEMBERS`` declaration owns in ``renderer.py``.

    That is the literal plus the ``#:` comment block above it: the comment explains the table's
    history, and a name it cites in prose is not a name the seam calls. Both are excluded from
    the "is this member still reached" search, because a declaration that certifies itself by
    mentioning the member would make the search vacuous.
    """
    lines = _renderer_source_lines()
    tree = ast.parse("\n".join(lines))
    node = None
    for found in ast.walk(tree):
        if isinstance(found, ast.AnnAssign):
            target = found.target
        elif isinstance(found, ast.Assign) and found.targets:
            target = found.targets[0]
        else:
            continue
        if isinstance(target, ast.Name) and target.id == "ARP_REQUIRED_MEMBERS":
            node = found
            break
    if node is None:
        raise AssertionError("renderer.py no longer declares ARP_REQUIRED_MEMBERS")
    first = node.lineno
    while first > 1 and lines[first - 2].lstrip().startswith(("#:", "#")):
        first -= 1
    return set(range(first, (node.end_lineno or node.lineno) + 1))


class ArpMembershipDoorTest(unittest.TestCase):
    """A certified name has to be a name the seam calls, and every one has to exist."""

    def _called_names(self, member):
        """Lines of ``renderer.py`` outside the table that reach for ``.<member>``."""
        hits = []
        literal = _table_literal_lines()
        with open(RENDERER_SOURCE, "r", encoding="utf-8") as handle:
            for number, line in enumerate(handle, 1):
                if number in literal:
                    continue
                if (".%s" % member) in line or ('"%s"' % member) in line:
                    hits.append(number)
        return hits

    def test_no_certified_name_is_staler_than_the_seam(self):
        """A member nobody calls is a lie in the table, and it hid a missing one.

        ``jitter_sequence`` was exactly that: certified, callable, and unreachable from any
        frame, while the helper the seam really calls went uncertified.
        """
        for name, row in renderer_module.ARP_REQUIRED_MEMBERS:
            for entry in _requirements(row):
                for member in entry:
                    self.assertTrue(
                        self._called_names(member),
                        "ARP_REQUIRED_MEMBERS certifies %s.%s, which the seam never "
                        "reaches" % (name, member))

    def test_the_ids_row_certifies_the_calls_the_seam_makes(self):
        self.assertEqual(["mip_chain_size", "temporal_sampling"],
                         sorted(_table_row("ids")))

    def test_every_certified_requirement_is_answered_by_the_shipped_module(self):
        for name, row in renderer_module.ARP_REQUIRED_MEMBERS:
            module = __import__("atreeviewer.render.advrender." + name, fromlist=["x"])
            for entry in _requirements(row):
                live = [member for member in entry
                        if callable(getattr(module, member, None))]
                self.assertTrue(live,
                                "advrender/%s answers none of %s" % (name, ", ".join(entry)))

    def test_the_door_refuses_a_module_whose_only_callable_member_is_the_stale_one(self):
        """The exact masking bug: one live name in a row used to certify the whole row."""
        import types

        fake = types.ModuleType("atreeviewer.render.advrender.ids")
        fake.jitter_sequence = lambda *a: (0.0, 0.0)
        fake.mip_chain_size = lambda w, h: 1
        seam = _FrameSeam(None)
        seam._arp = None
        seam._arp_failed = False
        seam._arp_error = ""
        seam._device = None
        original = sys.modules.get("atreeviewer.render.advrender.ids")
        sys.modules["atreeviewer.render.advrender.ids"] = fake
        try:
            answer = ViewerRenderer._ensure_arp(seam)
        finally:
            if original is not None:
                sys.modules["atreeviewer.render.advrender.ids"] = original
            else:
                sys.modules.pop("atreeviewer.render.advrender.ids", None)
        self.assertIsNone(answer, "the seam built a pipeline it could not have called")
        self.assertTrue(seam._arp_failed)
        self.assertIn("temporal_sampling", seam._arp_error,
                      "the gap was reported as a name the caller cannot act on: %s"
                      % seam._arp_error)

    def test_the_door_still_accepts_the_sources_module_under_either_name(self):
        """The one row that offers alternatives keeps offering them."""
        import types

        fake = types.ModuleType("atreeviewer.render.advrender.sources")
        fake.build = lambda *a, **k: None
        seam = _FrameSeam(None)
        seam._arp = None
        seam._arp_failed = False
        seam._arp_error = ""
        seam._device = None
        original = sys.modules.get("atreeviewer.render.advrender.sources")
        sys.modules["atreeviewer.render.advrender.sources"] = fake
        try:
            ViewerRenderer._ensure_arp(seam)
        finally:
            if original is not None:
                sys.modules["atreeviewer.render.advrender.sources"] = original
            else:
                sys.modules.pop("atreeviewer.render.advrender.sources", None)
        self.assertNotIn("sources", seam._arp_error,
                         "the either-name row was reported as a gap: %s" % seam._arp_error)


# ---------------------------------------------------------------------------
# 5. the frame tier: the repro itself, on a real device and a real tree
# ---------------------------------------------------------------------------


def _asset_path():
    try:
        from tests import harness
    except Exception:  # noqa: BLE001 - the harness needs its own import path
        return None
    try:
        return harness.asset_file("D")
    except Exception:  # noqa: BLE001
        return None


class ArpStaleFrameGpuTest(unittest.TestCase):
    """The measured repro: mesh ARP then voxel ARP in one session.

    Skipped without ``ATREEVIEWER_FULL=1``, a device, or the shipped asset, because the
    defect needs all three: a real bind-group refusal, a real target that keeps its
    previous contents, and a tree big enough that the voxel arm overflows the limit.
    """

    def setUp(self):
        if not FULL:
            self.skipTest("ARP stale frame case: ATREEVIEWER_FULL=1 required")
        self.asset = _asset_path()
        if not self.asset or not os.path.isfile(self.asset):
            self.skipTest("ARP stale frame case: the shipped .atree asset is not present")

    def _controller(self):
        from atreeviewer.cli import controller as controller_module

        session = controller_module.HeadlessController()
        self.addCleanup(self._dispose)
        return session

    def _dispose(self, *args):
        renderer = getattr(getattr(self, "session", None), "renderer", None)
        if renderer is not None:
            try:
                renderer.dispose()
            except Exception:  # noqa: BLE001 - the cleanup must not mask the failure
                pass

    def _run(self, session, line):
        out = session.run_line(line)
        ok = out[0][0] if out else False
        self.assertTrue(ok, "%s was refused: %s" % (line, out[0][4] if out else "silence"))
        return out[0]

    def _leaves(self, session):
        reply = session.run_line("nodes 400")[0]
        items = (reply[2] or {}).get("items") or []
        return [int(item["node"]) for item in items if item.get("instance") is not None]

    def _representation(self, session, node, voxel):
        for row in session.representations(node):
            if bool(row.get("is_voxel")) == voxel and not (
                    voxel and str(row.get("kind")) == "mesh"):
                return int(row["representation_index"])
        return None

    def _arm(self, session, nodes, voxel):
        for node in nodes:
            index = self._representation(session, node, voxel)
            if index is not None:
                session.choose(node, {"representation_index": index})

    def _png(self, session, directory, name):
        path = os.path.join(directory, name)
        self._run(session, "render 320 200 %s" % path)
        self._run(session, "render 320 200 %s" % path)
        with open(path, "rb") as handle:
            return hashlib.sha256(handle.read()).hexdigest()

    def _luma(self, directory, name):
        from PIL import Image

        pixels = numpy.asarray(
            Image.open(os.path.join(directory, name)).convert("RGB"), numpy.float64)
        return float(pixels.mean(axis=2).mean()), int(
            len(numpy.unique(pixels.reshape(-1, 3), axis=0)))

    def test_an_arm_whose_geometry_died_is_not_presented_as_an_arp_frame(self):
        """The lie, and the two sentences that replace it."""
        import tempfile

        directory = os.environ.get("ATREE_ARP_SCRATCH") or tempfile.mkdtemp(
            prefix="atree-stale-")
        session = self.session = self._controller()
        self._run(session, "arp enable off")
        self._run(session, "load %s" % self.asset)
        nodes = self._leaves(session)
        self.assertGreater(len(nodes), 40, "the asset did not expose its leaves")
        self._run(session, "node draw none")
        for start in range(0, len(nodes), 40):
            self._run(session, "node draw " + " ".join(
                str(node) for node in nodes[start:start + 40]))
        self._run(session, "material autoload")
        self._run(session, "camera fit")
        self._run(session, "arp enable on")
        self._arm(session, nodes, voxel=False)
        mesh_hash = self._png(session, directory, "mesh_on.png")
        mesh_luma, mesh_colours = self._luma(directory, "mesh_on.png")
        self.assertGreater(mesh_luma, 8.0, "the mesh arm did not draw a scene")
        self.assertGreater(mesh_colours, 64, "the mesh arm drew a flat colour")

        # The withheld arm has to come from a device that cannot bind it, not from one asset
        # overflowing this machine. The per-payload merge made the voxel streams small enough
        # to bind here, so an assertion leaning on that overflow is an assertion about a bug
        # that no longer exists; a lowered ceiling is the class of machine the guard is for
        # and it reproduces on every device.
        import atreeviewer.render.advrender.sources as sources

        real_limit = sources.binding_limit
        sources.binding_limit = lambda device: 1 << 20
        try:
            self._arm(session, nodes, voxel=True)
            voxel_hash = self._png(session, directory, "voxel_on.png")
        finally:
            sources.binding_limit = real_limit
        stats = (session.renderer.stats() or {}).get("arp") or {}
        notes = " | ".join(str(note) for note in stats.get("notes") or [])
        self.assertNotEqual(mesh_hash, voxel_hash,
                            "the voxel arm presented the mesh arm's pixels again (%s)"
                            % voxel_hash[:12])
        self.assertTrue("not presentable" in notes or "failed (" in notes,
                        "NOCASE: %s" % notes)
        self.assertTrue("shading" in notes or "visibility" in notes or "arp_vertices" in notes,
                        "TWOSHAPE: %s" % notes)
        # Which of the two shapes the withheld pass reports depends on whether the driver had
        # already refused it: the first ARP frame after the switch is the one that raises, and a
        # frame after that latch is the one that returns silently. The seam strikes on the first,
        # so the repro at the frame level is the raising shape -- and the silent shape, which is
        # the one ``encoded`` cannot see at all, is pinned at the pipeline level in
        # ``test_a_core_pass_that_silently_drew_nothing_is_still_caught``.
        self.assertTrue("drew nothing" in notes or "failed (" in notes,
                        "the withheld frame named no cause: %s" % notes)
        self.assertFalse(stats.get("active"),
                         "the seam still calls itself an active ARP session")
        self.assertIn("shipped path", notes)
        self.assertTrue(stats.get("reason"),
                        "the arp section reports no reason on a session that refused ARP")
        stages = stats.get("stages") or {}
        shading = stages.get("shading") or {}
        # Two shapes withhold a frame and they leave different evidence. A frame caught by the
        # verdict ran its stages and died quietly, so the stage lane is what proves it, and the
        # snapshot has to survive the pipeline being disposed two lines earlier. A frame the
        # build refused never reached a stage at all, and its proof is the sentence naming the
        # stream. Only the first shape exercises the snapshot, and this arm no longer reaches
        # it on a device that can bind its streams.
        self.assertTrue(shading.get("reported") is not None or "arp_vertices" in notes,
                        "the withheld arm kept neither stage reports nor a refusal sentence: %s"
                        % sorted(shading))
        # The refused report is stored after the pipeline was disposed, so this is the one place
        # the arm can keep a live object past its frame: the draw set that overflowed the binding
        # limit is exactly what the stage tables name. Measured before the snapshot existed, the
        # report pinned ``arp_draws``, ``arp_vertices`` and ``arp_indices`` for the session.
        self.assertEqual([], _foreign_values(stats),
                         "the refused frame's report still holds buffers of the disposed pipeline")
        self._run(session, "arp enable off")
        shipped_hash = self._png(session, directory, "voxel_off.png")
        self.assertEqual(shipped_hash, voxel_hash,
                         "the refused ARP frame is not the frame the shipped path draws")

    def test_a_fresh_voxel_arm_draws_and_says_it_drew(self):
        """The control, turned round by the per-payload merge.

        This case used to be the proof that a session with nothing to inherit still refused
        to claim a draw, because the voxel arm's merged streams could not be bound. They can
        now, so the honest control is the opposite one: a fresh session that has never drawn
        the other arm renders a real ARP frame, reports itself active, and says nothing about
        withholding. It is the regression guard for the arm being alive at all.
        """
        import tempfile

        directory = os.environ.get("ATREE_ARP_SCRATCH") or tempfile.mkdtemp(
            prefix="atree-fresh-")
        session = self.session = self._controller()
        self._run(session, "load %s" % self.asset)
        nodes = self._leaves(session)
        self._run(session, "node draw none")
        for start in range(0, len(nodes), 40):
            self._run(session, "node draw " + " ".join(
                str(node) for node in nodes[start:start + 40]))
        self._arm(session, nodes, voxel=True)
        self._run(session, "material autoload")
        self._run(session, "camera fit")
        self._run(session, "arp enable on")
        fresh_hash = self._png(session, directory, "fresh_voxel_on.png")
        luma, colours = self._luma(directory, "fresh_voxel_on.png")
        stats = (session.renderer.stats() or {}).get("arp") or {}
        notes = " | ".join(str(note) for note in stats.get("notes") or [])
        self.assertTrue(stats.get("active"),
                        "the fresh voxel arm is still not an active ARP session: %s" % notes)
        self.assertNotIn("not presentable", notes)
        self.assertNotIn("arp is unavailable", notes)
        self.assertGreater(int((stats.get("stages") or {}).get("shading", {})
                               .get("frames") or 0), 0,
                           "the fresh voxel arm reports an active session with no shaded frame")
        self.assertGreater(luma, 8.0,
                           "the fresh frame is a black viewport reported as a draw")
        self.assertGreater(colours, 64, "the fresh frame drew one colour")
        self.assertNotEqual(fresh_hash, hashlib.sha256(b"").hexdigest())


if __name__ == "__main__":
    unittest.main()
