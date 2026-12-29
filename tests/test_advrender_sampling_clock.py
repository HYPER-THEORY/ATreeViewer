"""The sampling clock: the accumulation and its jitter/rotation phase are one clock.

A temporal accumulation only converges if every sample of ONE accumulation walks the
SAME jitter and AO-rotation sequences, and a sample's position in those sequences is
the pipeline's per-accumulation clock. Before the fix that phase rode the renderer's
global frame counter -- ``renderer._frames``, which never resets -- so every entry
that was not the first frame of a fresh process opened its accumulation mid-sequence:
a re-applied parameter set moved 30,532 bytes against a fresh entry at one identical
state, a reopened pipeline pushed dev7's reopen canary past its bound, and a
run-position pair split 11.3% of their texels.

The clock now lives where the history lives and restarts wherever the history
restarts, so this file reads in two tiers, the way ``tests/test_advrender_determinism.py``
splits its own:

* ``TestArpSamplingClock`` needs no device and always runs. It pins the clock's
  mechanics on the pipeline stubs: one step per accepted temporal sample; no step when
  the temporal pass is absent or fails; a restart at every reason
  ``_invalidation_reasons`` names (parameter change, content revision, scene revision,
  camera revision, resize, caller request), at ``set_extent`` and at ``reset``; and --
  over a mixed scripted sequence, against a phase oracle the test keeps itself -- the
  seam's pre-flight question answered with exactly the phase the frame then keeps.
* ``TestArpSamplingClockPictures`` samples actual pictures, gated on
  ``ATREEVIEWER_FULL=1`` and a live device. The three corroborated measurements,
  restated as identity claims: a reopened entry, a re-applied parameter set and a
  run-position pair all converge to the bytes a fresh entry produces at the same
  state, and the reported clock walks and restarts on the real device.

One reading note, because the door's answer for a resetting frame looks wrong at
first glance. The door answers zero for a frame that fires a reset because that frame
IS the first sample of the accumulation that replaces the cleared one: the history
clears and the phase restarts in the same frame, not across two. So after the
resetting frame has been drawn the clock reads one, and the door only ever shows zero
at the moment the seam asks.
"""

from __future__ import annotations

import os
import sys
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import numpy as np  # noqa: E402

from atreeviewer.render.advrender import params as arp_params  # noqa: E402

FULL = os.environ.get("ATREEVIEWER_FULL", "") == "1"

WIDTH, HEIGHT = 480, 300

#: Frames each picture arm draws after its entry event. Past half of the 32-frame
#: budget, so a converged readback would still be dominated by samples of the
#: accumulation whose opening is what the defect moved -- but short of it, so a
#: divergent clock has not had 32 frames to paper over itself yet.
TAA_RUN_FRAMES = 12

#: Warm frames each non-fresh arm draws before its entry event, enough to push the
#: renderer's global frame counter well past where a fresh entry starts.
WARM_FRAMES = 3


def _tap():
    """The pipeline test module, imported lazily so the default tier stays device-free.

    The reason ``tests/test_advrender_determinism.py`` gives for the same shape.
    """
    import tests.test_advrender_pipeline as tap
    return tap


class TestArpSamplingClock(unittest.TestCase):
    """The clock's mechanics, on the pipeline stubs: no device, so always runs."""

    def setUp(self):
        self.tap = _tap()

    def door(self, pipe, **over):
        """The seam's pre-flight question, asked with a frame's raw inputs.

        The keyword set is the seam's own: ``sampling_index`` takes the same inputs
        ``_invalidation_reasons`` takes, and the defaults here are the ones
        ``draw`` frames with (scene and camera revision 1, no reported content
        counter, the module's extent).
        """
        return pipe.sampling_index(
            state=over["state"],
            scene_revision=int(over.get("scene_revision", 1)),
            camera_revision=int(over.get("camera_revision", 1)),
            content_revision=int(over.get("content_revision", -1)),
            width=int(over.get("width", self.tap.WIDTH)),
            height=int(over.get("height", self.tap.HEIGHT)),
            reset_history=bool(over.get("reset_history", False)),
        )

    def test_the_first_frame_of_a_fresh_pipeline_samples_the_sequence_head(self):
        """A fresh pipeline starts with the clock at zero and one frame moves it to one."""
        pipe, _stages, _log = self.tap.build()
        self.assertEqual(0, self.door(pipe, state=self.tap.make_state()),
                         "a fresh pipeline did not open at the sequence head")
        self.tap.draw(pipe)
        data = pipe.arp_stats()
        self.assertEqual(1, data["sampling_index"])
        self.assertEqual(1, data["history_frames"])

    def test_the_clock_advances_one_step_per_accepted_temporal_sample(self):
        """Five TAA frames walk the clock and the history in lockstep."""
        pipe, _stages, _log = self.tap.build()
        for index in range(1, 6):
            self.tap.draw(pipe)
            data = pipe.arp_stats()
            self.assertEqual(index, data["sampling_index"],
                             "the clock and the sample count disagree at frame %d" % index)
            self.assertEqual(index, data["history_frames"],
                             "the history and the clock disagree at frame %d" % index)

    def test_a_frame_without_a_temporal_pass_does_not_spend_the_sequence(self):
        """``taa.enable`` off hands the frame to SMAA; no sequence is consumed.

        This is the restart half of ``_advance_history``: a frame the temporal pass
        did not run for is not one more sample of anything, and the clock has no
        business reading further into the sequences either.
        """
        pipe, _stages, _log = self.tap.build()
        state = self.tap.make_state()
        state["taa.enable"] = False
        for _ in range(3):
            self.tap.draw(pipe, state=state)
        data = pipe.arp_stats()
        self.assertEqual(0, data["sampling_index"])
        self.assertEqual(0, data["history_frames"])
        self.assertFalse(data["history_valid"])

    def test_a_failed_temporal_pass_leaves_the_clock_where_it_found_it(self):
        """A temporal pass that exploded is not a sample; the accumulation restarts.

        The sibling of ``test_a_failed_temporal_pass_restarts_the_countdown``, which
        pinned the history counter and could not see the clock riding underneath it.
        """
        log, stages = self.tap.all_stages()
        stages["taa"].fail_on = {("encode", 2)}
        pipe = self.tap.make_pipeline(stages)
        self.tap.draw(pipe, log=log)
        self.assertEqual(1, pipe.arp_stats()["sampling_index"])
        self.tap.draw(pipe, log=log)
        data = pipe.arp_stats()
        self.assertEqual(0, data["sampling_index"],
                         "a failed TAA frame spent one more term of the sequence")
        self.assertEqual(0, data["history_frames"])
        self.tap.draw(pipe, log=log)
        self.assertEqual(1, pipe.arp_stats()["sampling_index"],
                         "the restart did not begin at the sequence head again")

    def test_a_parameter_change_restarts_the_clock(self):
        """A switch-shaped key moving clears the history and the phase in one frame."""
        pipe, _stages, _log = self.tap.build()
        for _ in range(3):
            self.tap.draw(pipe)
        state = self.tap.make_state()
        state["gtao.enable"] = False
        self.assertEqual(0, self.door(pipe, state=state),
                         "the frame that fires the reset must sample the sequence head")
        self.tap.draw(pipe, state=state)
        data = pipe.arp_stats()
        self.assertEqual(1, data["sampling_index"],
                         "after the resetting frame the clock reads one, not zero")
        self.assertEqual(1, data["history_frames"])

    def test_a_camera_move_restarts_the_clock(self):
        """A camera revision is a history-reset reason and a phase-reset reason."""
        pipe, _stages, _log = self.tap.build()
        for _ in range(3):
            self.tap.draw(pipe)
        self.assertEqual(0, self.door(pipe, state=self.tap.make_state(),
                                      camera_revision=2))
        self.tap.draw(pipe, camera_revision=2)
        data = pipe.arp_stats()
        self.assertEqual(1, data["sampling_index"])
        self.assertEqual(1, data["history_frames"])

    def test_a_scene_revision_restarts_the_clock(self):
        """A scene move the content counter does not explain restarts the clock."""
        pipe, _stages, _log = self.tap.build()
        for _ in range(3):
            self.tap.draw(pipe, scene_revision=1, camera_revision=1)
        self.assertEqual(0, self.door(pipe, state=self.tap.make_state(),
                                      scene_revision=2, camera_revision=1))
        self.tap.draw(pipe, scene_revision=2, camera_revision=1)
        data = pipe.arp_stats()
        self.assertEqual(1, data["sampling_index"])
        self.assertEqual(1, data["history_frames"])

    def test_a_caller_request_restarts_the_clock_and_is_consumed(self):
        """``ctx.reset_history`` is the caller's "start alone", and the clock obeys it."""
        pipe, _stages, _log = self.tap.build()
        for _ in range(3):
            self.tap.draw(pipe)
        self.assertEqual(0, self.door(pipe, state=self.tap.make_state(),
                                      reset_history=True))
        ctx = self.tap.draw(pipe, reset_history=True)
        self.assertFalse(ctx.reset_history, "the flag was not consumed")
        data = pipe.arp_stats()
        self.assertEqual(1, data["sampling_index"])
        self.assertEqual(1, data["history_frames"])

    def test_a_resize_restarts_the_clock(self):
        """An extent the live targets do not match is a restart, both ways."""
        pipe, _stages, _log = self.tap.build()
        for _ in range(3):
            self.tap.draw(pipe)
        self.assertEqual(0, self.door(pipe, state=self.tap.make_state(),
                                      width=200, height=100))
        self.tap.draw(pipe, width=200, height=100)
        data = pipe.arp_stats()
        self.assertEqual(1, data["sampling_index"])
        self.assertEqual(1, data["history_frames"])
        # Moving back is a resize again: the live targets are the 200x100 pair now.
        self.assertEqual(0, self.door(pipe, state=self.tap.make_state()))
        self.tap.draw(pipe)
        data = pipe.arp_stats()
        self.assertEqual(1, data["sampling_index"])
        self.assertEqual(1, data["history_frames"])

    def test_set_extent_restarts_the_clock_before_any_frame(self):
        """The resize door zeroes the clock before the next frame is built."""
        pipe, _stages, _log = self.tap.build()
        for _ in range(3):
            self.tap.draw(pipe)
        pipe.set_extent(200, 100)
        data = pipe.arp_stats()
        self.assertEqual(0, data["sampling_index"])
        self.assertEqual(0, data["history_frames"])
        self.assertEqual({"reasons": "resize", "caches": "resize"}, data["last_reset"])
        self.assertEqual(0, self.door(pipe, state=self.tap.make_state(),
                                      width=200, height=100))

    def test_reset_restarts_the_clock(self):
        """``reset`` is the structural door (arp off, structural params) and zeroes it."""
        pipe, _stages, _log = self.tap.build()
        for _ in range(3):
            self.tap.draw(pipe)
        pipe.reset("manual")
        data = pipe.arp_stats()
        self.assertEqual(0, data["sampling_index"])
        self.assertEqual(0, data["history_frames"])
        self.assertEqual(0, self.door(pipe, state=self.tap.make_state()))
        self.tap.draw(pipe)
        self.assertEqual(1, pipe.arp_stats()["sampling_index"])

    def test_a_disposed_pipeline_answers_zero(self):
        """The disposed answer is zero, so a late seam call cannot shear a dying frame."""
        pipe, _stages, _log = self.tap.build()
        self.tap.draw(pipe)
        pipe.dispose()
        self.assertEqual(0, self.door(pipe, state=self.tap.make_state()))

    def test_the_door_and_the_frame_agree_over_a_mixed_script(self):
        """The seam's pre-flight answer IS the phase the frame keeps, step after step.

        The door and ``_sync_state`` consult the same stored memory, so their answers
        must agree by construction -- but "by construction" is a claim about code, and
        this script is the claim made checkable: sixteen frames where resets and
        continuations interleave, each one preceded by the door question the seam
        would ask and followed by the clock the frame actually kept. The expected
        phases are counted by hand in the comment column, from the accumulation the
        script itself defines.
        """
        tap = self.tap
        steps = [
            # (state overrides, scene, camera, width, height, reset_history)  expected
            ({}, 1, 1, tap.WIDTH, tap.HEIGHT, False),   # fresh entry          -> 0
            ({}, 1, 1, tap.WIDTH, tap.HEIGHT, False),   # continuation         -> 1
            ({}, 1, 2, tap.WIDTH, tap.HEIGHT, False),   # camera move          -> 0
            ({}, 1, 2, tap.WIDTH, tap.HEIGHT, False),   # continuation         -> 1
            ({}, 2, 2, tap.WIDTH, tap.HEIGHT, False),   # scene move           -> 0
            ({"gtao.enable": False}, 2, 2, tap.WIDTH, tap.HEIGHT, False),  # param -> 0
            ({"gtao.enable": False}, 2, 2, tap.WIDTH, tap.HEIGHT, False),  # cont  -> 1
            ({}, 2, 2, tap.WIDTH, tap.HEIGHT, False),   # param back           -> 0
            ({}, 2, 2, tap.WIDTH, tap.HEIGHT, True),    # caller request       -> 0
            ({"taa.enable": False}, 2, 2, tap.WIDTH, tap.HEIGHT, False),   # taa off -> 0
            ({"taa.enable": False}, 2, 2, tap.WIDTH, tap.HEIGHT, False),   # cont    -> 0
            ({}, 2, 2, tap.WIDTH, tap.HEIGHT, False),   # taa on               -> 0
            ({}, 2, 2, 200, 100, False),                # resize               -> 0
            ({}, 2, 2, 200, 100, False),                # continuation         -> 1
            ({}, 2, 2, tap.WIDTH, tap.HEIGHT, False),   # resize back          -> 0
            ({}, 2, 2, tap.WIDTH, tap.HEIGHT, False),   # continuation         -> 1
        ]
        expected = [0, 1, 0, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0, 1, 0, 1]
        pipe, _stages, _log = tap.build()
        for index, (over, scene, camera, width, height, reset) in enumerate(steps):
            state = tap.make_state(**over)
            temporal = bool(state.get("taa.enable"))
            with self.subTest(step=index, moment="before"):
                self.assertEqual(
                    expected[index],
                    self.door(pipe, state=state, scene_revision=scene,
                              camera_revision=camera, width=width, height=height,
                              reset_history=reset),
                    "the door's phase at step %d" % index)
            tap.draw(pipe, state=state, scene_revision=scene, camera_revision=camera,
                     width=width, height=height, reset_history=reset)
            after = expected[index] + 1 if temporal else 0
            with self.subTest(step=index, moment="after"):
                data = pipe.arp_stats()
                self.assertEqual(after, data["sampling_index"],
                                 "the clock after step %d" % index)
                self.assertEqual(after if temporal else 0, data["history_frames"],
                                 "the history after step %d" % index)


class TestArpSamplingClockPictures(unittest.TestCase):
    """Actual pictures: the three corroborated measurements, as identity claims.

    Skipped whole without the FULL tier or a live device. The renderer-level shape
    follows ``tests/test_advrender_determinism.py`` -- overlapping bodies so the AO
    has something to rotate about, ``refresh=True`` so no grab silently reads the
    memo instead of the device.
    """

    def setUp(self):
        if not FULL:
            self.skipTest("ARP sampling clock case: ATREEVIEWER_FULL=1 required")
        import tests.test_render_channels as trc
        if trc._STATE.get("device") is None and trc._STATE.get("skip") is None:
            trc.setUpModule()
        self.device = trc._STATE.get("device")
        if self.device is None:
            self.skipTest("no wgpu device for the ARP sampling clock cases: %s"
                          % (trc._STATE.get("skip") or "the probe returned none"))
        self.trc = trc

    # -- drivers ----------------------------------------------------------

    def new_renderer(self, state):
        """A renderer drawing interpenetrating bodies, with ``state`` applied."""
        from atreeviewer.render.geometry import RenderItem
        from atreeviewer.render import offscreen

        renderer = offscreen.make_renderer(WIDTH, HEIGHT, device=self.device)
        self.addCleanup(renderer.dispose)
        renderer.set_materials(self.trc._STATE["scene_materials"])
        cube = self.trc._STATE["cube"]
        items = []
        for index, offset in enumerate((-0.45, 0.0, 0.45)):
            transform = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
            transform[0][3] = offset
            transform[1][3] = offset * 0.6
            transform[2][3] = -abs(offset) * 0.5
            items.append(RenderItem(
                geo=renderer.geometry_cache.upload(cube, transform),
                node=200 + index, representation_index=11))
        renderer.set_items(items)
        renderer.set_camera(*self.trc._STATE["cube_camera"])
        renderer.set_arp_params(state)
        renderer.set_arp_enabled(True)
        return renderer

    def frame(self, renderer):
        """One real GPU frame and one real readback (``refresh=True`` defeats the memo)."""
        renderer.render()
        return renderer.read_pixels(refresh=True)

    def renders(self, renderer, count):
        """``count`` bare frames, no readback.

        Bare, deliberately: every ``read_pixels`` grabs one more sample of the running
        accumulation (the blend keeps the current sample at a non-zero share forever),
        so arms that grab at different depths end at different sequence positions and
        the comparison would measure the test, not the clock. Each arm draws bare and
        grabs once, at the same post-reset depth.
        """
        for _ in range(count):
            renderer.render()

    def grabbed_run(self, renderer, count):
        """``count`` bare frames, then the pump and the readback.

        The final grab is the harness's ``_grab``: one more frame, then ``read_pixels``
        pumps the accumulation out to its full 32 samples from wherever its clock says
        it opened -- which is the whole claim. Every arm lands on the same 32-sample
        accumulation opened at the same phase, or the bytes say so.
        """
        self.renders(renderer, count)
        return self.frame(renderer)

    def state(self, **over):
        base = arp_params.defaults()
        base["enable"] = True
        base.update(over)
        return base

    def reference_entry(self):
        """The bytes a fresh entry produces: k bare frames from a cold pipeline, one grab."""
        fresh = self.new_renderer(self.state())
        return self.grabbed_run(fresh, TAA_RUN_FRAMES)

    def assert_same_picture(self, left, right, label):
        moved = int(np.count_nonzero(np.any(left != right, axis=2)))
        self.assertTrue(np.array_equal(left, right),
                        "%s differs from a fresh entry at %d texels of %d" %
                        (label, moved, left.shape[0] * left.shape[1]))

    # -- the three measurements -------------------------------------------

    def test_a_reopened_entry_opens_the_sequence_at_its_head(self):
        """Dispose + rebuild == cold start, bytes for bytes.

        The reopen defect: the rebuilt pipeline inherited the global frame counter,
        so its accumulation opened mid-sequence. The warm-up frames exist to push
        that counter before the close, so the rebuilt entry cannot agree with the
        reference unless the phase really comes from the new pipeline's clock.
        """
        reference = self.reference_entry()
        reopened = self.new_renderer(self.state())
        self.renders(reopened, WARM_FRAMES)
        reopened._dispose_arp()
        again = self.grabbed_run(reopened, TAA_RUN_FRAMES)
        self.assert_same_picture(reference, again, "the reopened entry")

    def test_a_reapplied_parameter_set_opens_the_sequence_at_its_head(self):
        """Apply -> render -> restore -> render == cold start.

        The re-apply defect (dev1's 30,532-byte delta): the intermediate render is
        what makes the restore a real state change the pipeline sees; without it the
        value-based state key never moves and nothing resets at all.
        """
        reference = self.reference_entry()
        reapplied = self.new_renderer(self.state())
        self.renders(reapplied, WARM_FRAMES)
        reapplied.set_arp_params(self.state(**{"gtao.enable": False}))
        reapplied.render()
        reapplied.set_arp_params(self.state())
        reapplied.render()
        again = self.grabbed_run(reapplied, TAA_RUN_FRAMES)
        self.assert_same_picture(reference, again, "the re-applied entry")

    def test_a_run_position_pair_lands_on_one_picture(self):
        """Two run positions, different warm-up lengths, one picture.

        dev2's pair split 11.3% of its texels: two sessions at one state whose only
        difference was how many frames the run had already spent elsewhere. The
        camera round trip is the common event both sessions recover from, so the
        bytes that come after it must depend on the accumulation, not on the history
        before it.
        """
        reference = self.reference_entry()
        eye = np.asarray(self.trc._STATE["cube_camera"][2], np.float64)
        away = (float(eye[0]) * 0.8, float(eye[1]) * 0.8, float(eye[2]) * 0.8)

        def run(warm):
            renderer = self.new_renderer(self.state())
            self.renders(renderer, warm)
            renderer.set_camera(*self.trc._STATE["cube_camera"][:2], away)
            renderer.render()
            renderer.set_camera(*self.trc._STATE["cube_camera"])
            return self.grabbed_run(renderer, TAA_RUN_FRAMES)

        first = run(WARM_FRAMES)
        second = run(2 * WARM_FRAMES + 1)
        self.assert_same_picture(reference, first, "run position A")
        self.assert_same_picture(first, second, "run position B")

    def test_the_reported_clock_walks_and_restarts_on_the_device(self):
        """``stats()["arp"]["sampling_index"]`` follows the real accumulation.

        The report is the operator's window into the clock; if it walked on the stubs
        but not on the device, every number above would be describing a pipeline the
        viewer never runs.
        """
        renderer = self.new_renderer(self.state())
        self.renders(renderer, 4)
        section = (renderer.stats() or {}).get("arp") or {}
        self.assertEqual(4, int(section["sampling_index"]),
                         "four accepted TAA frames and the clock did not walk")
        self.assertEqual(4, int(section["accumulated_frames"]),
                         "the reported history disagrees with the clock it rides")
        renderer.set_arp_params(self.state(**{"gtao.enable": False}))
        renderer.render()
        section = (renderer.stats() or {}).get("arp") or {}
        self.assertEqual(1, int(section["sampling_index"]),
                         "the frame that fired the reset did not keep its head sample")
        self.assertEqual(1, int(section["accumulated_frames"]))


if __name__ == "__main__":
    unittest.main()
