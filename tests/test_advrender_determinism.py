"""ARP frame determinism: two renders of one unchanged configuration are one picture.

The project accepts a picture by looking at it, so a frame that changes while nothing is
changed is not a cosmetic problem -- it makes every screenshot-based claim unreproducible.
Measured on the tier D cherry at 700x700 with ``taa.enable off``, two consecutive renders
moved 17.6% of their texels by up to 213 luma, and frames 1, 2 and 3 moved by the same
amount, so it was not an accumulation settling.

Two tiers, split the way ``tests/test_advrender_acceptance.py`` splits its own:

* ``TestArpTemporalGate`` needs no device and always runs. It pins the mechanism: the only
  things that make one ARP frame differ from the next are ``ArpCamera.jitter.xy``, which
  ``abi.pack_camera`` shears into ``view_proj`` and which therefore moves every triangle in
  the frame, and ``ArpCamera.jitter.z``, the frame index ``arp_r1`` rotates the GTAO spiral
  (``arp_ao.wgsl``'s ``cs_gtao``) and the DFAO hemisphere (``cs_dfao_sample``) by. Both are
  temporal sampling inputs, so ``ids.temporal_sampling`` returns a frozen phase when
  ``taa.enable`` is false and the sequence untouched when it is true.
* ``TestArpFrameDeterminism`` samples actual pictures, gated on ``ATREEVIEWER_FULL=1`` and a
  live device in ``setUp``.

The claims are exact, not thresholded: ``assertArrayEqual`` on two readbacks, and a
non-zero texel count for the arms that are supposed to differ. Nothing here asserts a
magnitude, so the file cannot drift with a light rig.

The contract for ``taa.enable on`` is different in kind and the last case states it. With
TAA on, consecutive frames are *meant* to differ: the blend weight is
``min(taa.history, 1 - 1/frames)``, which saturates at ``taa.history`` and never reaches 1.0
while that is below 1, so the current jittered sample keeps a non-zero share of every
resolved frame forever. Demanding byte-identity there would be demanding that the
accumulator stop accumulating. What must hold instead is that the sequence is a
deterministic function of the configuration: the Nth frame of a cold run is the same bytes
in every run. That is what a screenshot needs, and it is what
``test_the_taa_on_sequence_repeats_across_two_cold_runs`` measures.

One warning about reading that ceiling as the whole explanation of a moving frame. The same
reasoning was used to explain a static tier D cherry moving 17% of its texels per frame with
no decay, and it was the wrong explanation: a saturated average still averages, and that
frame was not averaging at all. ``tests/test_advrender_taa_history.py`` is where the
difference between the two is pinned -- a ceiling that quiets the frame versus a history lane
that nothing reads. Nothing here is weaker for the distinction; the claims below are about
reproducibility and about the ``taa.enable off`` freeze, and both held before and after.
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

from atreeviewer.render import offscreen  # noqa: E402
from atreeviewer.render.advrender import abi as arp_abi  # noqa: E402
from atreeviewer.render.advrender import ids as arp_ids  # noqa: E402
from atreeviewer.render.advrender import params as arp_params  # noqa: E402

FULL = os.environ.get("ATREEVIEWER_FULL", "") == "1"

WIDTH, HEIGHT = 480, 300

#: Frames each arm of the TAA-on repeatability case runs. Past the ``max(8, ...)``
#: saturation the post stage counts to, so the history is genuinely full in both runs.
TAA_RUN_FRAMES = 14


def _channels():
    """The module that owns the shared fixtures, imported on first use.

    Lazy so the default tier never builds a wgpu device, the reason
    ``tests/test_advrender_acceptance.py`` gives for the same shape.
    """
    import tests.test_render_channels as trc
    return trc


def _project(fov_y_deg, aspect, near, far):
    """A plain depth-window projection, row major.

    Hand built rather than borrowed from ``camera_util`` because the assertion it feeds
    compares ``pack_camera``'s product against ``abi.mat4_mul(proj, view)`` for the *same*
    matrix, so which convention the projection uses is beside the point.
    """
    f = 1.0 / np.tan(np.radians(float(fov_y_deg)) * 0.5)
    out = np.zeros((4, 4), np.float64)
    out[0][0] = f / float(aspect)
    out[1][1] = f
    out[2][2] = float(far) / (float(far) - float(near))
    out[2][3] = -(float(far) * float(near)) / (float(far) - float(near))
    out[3][2] = -1.0
    return out


class TestArpTemporalGate(unittest.TestCase):
    """The gate itself, on the host: no device, so it runs in the default tier."""

    def test_a_frame_with_no_temporal_pass_samples_a_frozen_phase(self):
        """``taa.enable`` false pins both the offset and the rotation index."""
        state = {"taa.enable": False, "taa.jitter": 1.0}
        for frame in (0, 1, 2, 7, 33, 1000):
            with self.subTest(frame=frame):
                self.assertEqual(((0.0, 0.0), 0),
                                 arp_ids.temporal_sampling(state, frame))

    def test_the_frozen_phase_ignores_the_amplitude_it_is_handed(self):
        """A non-zero amplitude must not leak through when nothing averages it.

        This is the half that the shipped default hid: ``taa.jitter`` defaults to 1.0, so a
        gate that only zeroed the offset for a caller who remembered to move the amplitude
        would still translate the frame by a full texel.
        """
        for amplitude in (0.0, 0.5, 1.0, 2.0):
            with self.subTest(amplitude=amplitude):
                jitter, index = arp_ids.temporal_sampling(
                    {"taa.enable": False, "taa.jitter": amplitude}, 11)
                self.assertEqual((0.0, 0.0), jitter)
                self.assertEqual(0, index)

    def test_a_temporal_frame_keeps_the_sequence_untouched(self):
        """``taa.enable`` true is byte-for-byte the old behaviour, offset and index."""
        for frame in (0, 1, 5, 32):
            with self.subTest(frame=frame):
                jitter, index = arp_ids.temporal_sampling(
                    {"taa.enable": True, "taa.jitter": 1.0}, frame)
                self.assertEqual(frame, index)
                self.assertEqual(arp_ids.jitter_sequence(frame, 1.0), tuple(jitter))
                self.assertNotEqual((0.0, 0.0), tuple(jitter),
                                    "frame %d of the TAA sequence must still jitter"
                                    % frame)

    def test_a_state_that_names_nothing_falls_back_to_the_table_defaults(self):
        """An offscreen probe hands over a partial dict and must get the panel's answer."""
        self.assertEqual(arp_ids.jitter_sequence(3, arp_params.default("taa.jitter")),
                         tuple(arp_ids.temporal_sampling({}, 3)[0]))
        self.assertEqual(((0.0, 0.0), 0),
                         arp_ids.temporal_sampling({"taa.enable": False}, 3))

    def test_the_frozen_phase_projects_through_the_unjittered_matrix(self):
        """The mechanism, at the block level: no shear means the geometry cannot move.

        ``pack_camera`` folds the offset into ``view_proj`` as a row shear, so a frozen phase
        has to leave ``view_proj`` equal to the plain ``proj * view`` product. If this ever
        stops holding, the visibility raster is translating the frame again and the picture
        is unstable for the reason this file exists.
        """
        view = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float64)
        proj = _project(50.0, 1.6, 0.1, 250.0)
        plain = arp_abi.mat4_mul(proj, view)
        state = {"taa.enable": False, "taa.jitter": 1.0}
        for frame in (1, 2, 3):
            jitter, sample_frame = arp_ids.temporal_sampling(state, frame)
            block = arp_abi.pack_camera(
                view, proj, (0.0, 0.0, 4.0), 3.0, WIDTH, HEIGHT, jitter, sample_frame,
                0.1, 250.0, 0.01)
            with self.subTest(frame=frame):
                self.assertTrue(np.allclose(np.asarray(block.view_proj, np.float64),
                                            np.asarray(plain, np.float64)),
                                "a frozen phase still shears view_proj at frame %d" % frame)
                self.assertEqual((0.0, 0.0), tuple(block.jitter))
                # Lane 90 of the block is jitter.z, the index arp_r1 rotates the AO by.
                lanes = np.frombuffer(block, np.float32)
                self.assertEqual(0.0, float(lanes[90]))

    def test_a_temporal_frame_does_shear_the_projection(self):
        """The other arm of the same pin, so the case above cannot pass by disabling all
        jitter everywhere."""
        view = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float64)
        proj = _project(50.0, 1.6, 0.1, 250.0)
        plain = np.asarray(arp_abi.mat4_mul(proj, view), np.float64)
        block = arp_abi.pack_camera(
            view, proj, (0.0, 0.0, 4.0), 3.0, WIDTH, HEIGHT, (0.5, -0.25), 9,
            0.1, 250.0, 0.01)
        self.assertFalse(np.allclose(np.asarray(block.view_proj, np.float64), plain))
        self.assertEqual(9.0, float(np.frombuffer(block, np.float32)[90]))


class TestArpFrameDeterminism(unittest.TestCase):
    """Actual pictures: skipped whole without the FULL tier or a live device."""

    def setUp(self):
        if not FULL:
            self.skipTest("ARP frame case: ATREEVIEWER_FULL=1 required")
        trc = _channels()
        if trc._STATE.get("device") is None and trc._STATE.get("skip") is None:
            trc.setUpModule()
        self.device = trc._STATE.get("device")
        if self.device is None:
            self.skipTest("no wgpu device for the ARP frame cases: %s"
                          % (trc._STATE.get("skip") or "the probe returned none"))
        self.trc = trc

    # -- drivers ----------------------------------------------------------

    def new_renderer(self, state):
        """A renderer drawing interpenetrating bodies, with ``state`` applied, then armed.

        Several copies of the cube at different transforms, not one cube: the defect showed
        as a whole-frame translation, and overlapping bodies are also what gives GTAO, DFAO
        and the composite a per-frame rotation to expose. Materials before items, for the
        reason ``Controller._frame`` gives -- ``_rebuild_draws`` skips an item whose material
        bind group is missing.
        """
        from atreeviewer.render.geometry import RenderItem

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
        """One real GPU frame and one real readback.

        ``refresh=True`` is not hygiene. ``read_pixels`` memoises against the frame counter,
        and a case that silently hit that cache would assert that a cached array equals
        itself -- green with the defect still in the tree. This asks the device.
        """
        renderer.render()
        return renderer.read_pixels(refresh=True)

    def state(self, **over):
        base = arp_params.defaults()
        base["enable"] = True
        base.update(over)
        return base

    # -- the regression ---------------------------------------------------

    def test_two_frames_of_one_unchanged_configuration_are_the_same_bytes(self):
        """The defect, stated as the test that would have caught it.

        ARP on, TAA off, nothing moved between the renders: the two readbacks must be equal
        element for element. Before the gate this failed by roughly 17% of the texels and a
        peak of 213 luma, because the visibility raster projected through a matrix sheared by
        a fresh sub-texel offset every frame while the pass that would have averaged those
        offsets out was switched off.
        """
        renderer = self.new_renderer(self.state(**{"taa.enable": False}))
        first = self.frame(renderer)
        second = self.frame(renderer)
        third = self.frame(renderer)
        self.assertTrue(np.array_equal(first, second),
                        "frame n+1 differs from frame n at %d texels with an unchanged "
                        "configuration and no temporal pass"
                        % int(np.count_nonzero(np.any(first != second, axis=2))))
        self.assertTrue(np.array_equal(second, third),
                        "the frame is still moving between n+1 and n+2")

    def test_the_still_frame_is_not_a_cache_that_never_invalidates(self):
        """Freezing the phase must not freeze the picture.

        For each input that decides the output: move it and the frame has to change, put it
        back and the frame has to be the original bytes again. A memo keyed on nothing passes
        the first half of this file and fails this one; a frame that never rebuilt fails both.
        ``taa.jitter`` is the inverse case -- with no temporal pass it is inert, so moving it
        alone must not change anything.
        """
        renderer = self.new_renderer(self.state(**{"taa.enable": False}))
        base = self.frame(renderer)
        self.frame(renderer)
        self.assertTrue(np.array_equal(base, self.frame(renderer)))

        for key, moved, restored in (
                ("light.intensity", 0.5, arp_params.default("light.intensity")),
                ("shadow.enable", False, True),
                ("gtao.enable", False, True),
                ("dfao.enable", False, True),
                ("contact.enable", False, True),
        ):
            with self.subTest(key=key):
                renderer.set_arp_params(self.state(**{
                    "taa.enable": False, key: moved}))
                changed = self.frame(renderer)
                self.assertFalse(np.array_equal(base, changed),
                                 "%s moved and the frame did not notice" % key)
                renderer.set_arp_params(self.state(**{
                    "taa.enable": False, key: restored}))
                self.assertTrue(np.array_equal(base, self.frame(renderer)),
                                "%s came back and the frame did not" % key)

        renderer.set_arp_params(self.state(**{
            "taa.enable": False, "taa.jitter": 0.0}))
        self.assertTrue(np.array_equal(base, self.frame(renderer)),
                        "the jitter amplitude moved a frame that has no temporal pass")

    def test_moving_the_camera_still_moves_the_frame(self):
        """The gate pins the sampling phase, never the camera.

        A camera change raises ``camera_revision``, which is a history-reset reason in its own
        right; the picture must follow the eye and then come back byte-exact when the eye
        does. That is the difference between a deterministic frame and a frozen one.
        """
        renderer = self.new_renderer(self.state(**{"taa.enable": False}))
        base = self.frame(renderer)
        eye = np.asarray(self.trc._STATE["cube_camera"][2], np.float64)
        renderer.set_camera(*self.trc._STATE["cube_camera"][:2],
                            (float(eye[0]) * 0.8, float(eye[1]) * 0.8,
                             float(eye[2]) * 0.8))
        moved = self.frame(renderer)
        self.assertFalse(np.array_equal(base, moved),
                         "the eye moved and the frame did not")
        renderer.set_camera(*self.trc._STATE["cube_camera"])
        self.assertTrue(np.array_equal(base, self.frame(renderer)),
                        "the eye came back and the frame did not")

    def test_the_taa_on_sequence_repeats_across_two_cold_runs(self):
        """The TAA-on contract: reproducibility, not stillness.

        With a temporal pass running the jitter is the mechanism, so consecutive resolved
        frames differ by construction -- ``w = min(taa.history, 1 - 1/frames)`` saturates at
        ``taa.history`` and the current sample never drops out (see the module docstring for
        why that is not a licence for any amount of movement). What has to hold is that the
        sequence is a pure function of the configuration: the same frame number of two cold
        runs of one scene is the same bytes. A real write race or an unordered build would
        break this and the case says so.
        """
        state = self.state(**{"taa.enable": True})
        runs = []
        for _ in range(2):
            renderer = self.new_renderer(state)
            pixels = None
            for _ in range(TAA_RUN_FRAMES):
                pixels = self.frame(renderer)
            runs.append(pixels)
        self.assertTrue(np.array_equal(runs[0], runs[1]),
                        "frame %d of two cold TAA runs differs at %d texels, so the "
                        "sequence is not a function of the configuration"
                        % (TAA_RUN_FRAMES,
                           int(np.count_nonzero(np.any(runs[0] != runs[1], axis=2)))))

    def test_the_convergence_report_separates_full_from_absent_accumulation(self):
        """The second bug: a countdown of zero was readable as "settled".

        ``stats()["arp"]["convergence_frames"]`` is frames still *wanted*, not samples held,
        and it answers zero both when the history is full and when no temporal pass is in the
        route at all. Those two are different claims about the picture and a caller that
        cannot tell them apart will screenshot an unsettled frame believing it converged, so
        the block now carries ``accumulating`` and ``accumulated_frames`` beside it.
        """
        off = self.new_renderer(self.state(**{"taa.enable": False}))
        self.frame(off)
        section = (off.stats() or {}).get("arp") or {}
        self.assertIn("accumulating", section)
        self.assertIn("accumulated_frames", section)
        self.assertFalse(bool(section["accumulating"]),
                         "a TAA-off frame reports a temporal pass in its route")
        self.assertEqual(0, int(section["accumulated_frames"]),
                         "no accumulation and the history still counts samples")
        self.assertEqual(0, int(section["convergence_frames"]),
                         "with no accumulation the pump should not be asked for frames")

        on = self.new_renderer(self.state(**{"taa.enable": True}))
        for _ in range(4):
            self.frame(on)
        section = (on.stats() or {}).get("arp") or {}
        self.assertTrue(bool(section["accumulating"]),
                        "TAA on and the report says nothing is accumulating")
        self.assertGreater(int(section["accumulated_frames"]), 0,
                           "TAA on, four frames drawn, and the history is empty")


if __name__ == "__main__":
    unittest.main()
