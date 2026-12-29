"""ARP shadow cache and fidelity-report tests (owner dev4, SPEC sections 5.3 and 10).

This file is about WHEN the map is repainted and WHAT the stage says about the rows that
cannot move the picture -- the two claims ``shadow.py`` makes that a single frame cannot show.
The sibling suite ``tests/test_advrender_shadow.py`` proves the arithmetic of one paint; this
one drives a stage through several encodes and reads the counters back, because the contract
under test is between frames:

* an unchanged light over an unchanged scene never redraws the cached map, so a still session
  pays nothing for the lane;
* a camera orbit is not a light change, and must not be treated as one;
* a resolution change rebuilds the texture and repaints it;
* the bias lanes are not part of the map's identity -- repainting a depth map because the
  compare amount moved would repaint bytes that cannot change -- and yet the block every
  prepass entry binds has to follow the row inside the same frame, or the acne and filter
  probes answer for a bias the panel never asked for;
* the direction the map was painted along is the direction the shading pass lights with, which
  is checked out of the packed block rather than out of a picture.

The last group is the report: ``fidelity_notes()`` lists the rows that cannot act on the
current ``shadow.mode``, and the measured dead bands the constants in ``shadow.py`` document.
Those cases are analytic and run with no device at all.

Runnable three ways, no pytest::

    py -3.11 tests/test_advrender_shadow_cache.py
    python -m unittest tests.test_advrender_shadow_cache
    python tests/selftest.py
"""

from __future__ import annotations

import os
import sys
import unittest

import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from atreeviewer.render.advrender import abi as abi_mod  # noqa: E402
from atreeviewer.render.advrender import shadow as shadow_mod  # noqa: E402

# The scene, the context stand-in and the device handling are the sibling suite's. Reused
# rather than rewritten so that a change to the fixture moves both files together, and so the
# GPU cases here paint the same two quads at the same 128 texels.
from tests import test_advrender_shadow as harness  # noqa: E402

STATE = dict(harness.STATE_BASE)
#: A light nudge this small is the same direction to the stage: ``dir_hash`` quantises at
#: 1e-5, so a slider step that lands inside it must not cost a repaint.
TINY_LIGHT = tuple(part + 1.0e-7 for part in harness.LIGHT_DIR)
#: A nudge outside the quantum, which is a different light and a different map.
MOVED_LIGHT = tuple(part + 1.0e-3 for part in harness.LIGHT_DIR)

_STATE = {}


def _key(stage, state, **kwargs):
    """``stage._cache_key`` over the fixture's own numbers, so a case states one knob."""
    merged = dict(STATE)
    merged.update(state)
    stage.set_settings(merged)
    center = kwargs.get("center", (0.0, 0.0, 0.0))
    radius = kwargs.get("radius", 1.0)
    draws = kwargs.get("draws", _STATE.get("draws"))
    edge = kwargs.get("edge", merged.get("shadow.resolution", harness.MAP_RES))
    return stage._cache_key(
        kwargs.get("revision", 1), merged, center, radius, draws,
        kwargs.get("bias_radius", 1.0), edge,
    )


class ShadowCacheKeyTest(unittest.TestCase):
    """The identity a map is filed under, knob by knob, with no device in sight."""

    def setUp(self):
        self.stage = shadow_mod.ShadowStage(object(), adapter=None)

    def tearDown(self):
        self.stage._disposed = True

    def test_01_an_identical_frame_is_the_same_key(self):
        first = _key(self.stage, {})
        second = _key(self.stage, {})
        self.assertEqual(first, second, "a still frame is not a new map")

    def test_02_a_light_inside_the_quantum_is_not_a_new_map(self):
        state = dict(STATE)
        state["light.dir"] = TINY_LIGHT
        self.assertEqual(_key(self.stage, {}), _key(self.stage, state),
                         "a slider step under dir_hash's quantum repainted a map")

    def test_03_a_light_outside_the_quantum_is_a_new_map(self):
        state = dict(STATE)
        state["light.dir"] = MOVED_LIGHT
        self.assertNotEqual(_key(self.stage, {}), _key(self.stage, state),
                            "the map key ignored a moved light")

    def test_04_the_resolution_the_map_is_painted_at_is_in_the_key(self):
        smaller = _key(self.stage, {"shadow.resolution": 512}, edge=512)
        self.assertNotEqual(_key(self.stage, {}), smaller)
        # And the same request answered by a different resident edge is a different key: the
        # frame's edge is what the tuple names, not the panel's.
        self.assertNotEqual(smaller, _key(self.stage, {"shadow.resolution": 512}, edge=1024))

    def test_05_extent_and_the_fitted_centre_are_in_the_key(self):
        wider = dict(STATE)
        wider["shadow.extent"] = float(STATE["shadow.extent"]) + 0.05
        self.assertNotEqual(_key(self.stage, {}), _key(self.stage, wider))
        moved = _key(self.stage, {}, center=(0.25, 0.0, 0.0))
        self.assertNotEqual(_key(self.stage, {}), moved)
        # Below the tuple's own 1e-3 world quantum the centre is the same place.
        near = _key(self.stage, {}, center=(1.0e-4, 0.0, 0.0))
        self.assertEqual(_key(self.stage, {}, center=(0.0, 0.0, 0.0)), near)

    def test_06_the_variant_is_in_the_key(self):
        for knob, value in (("shadow.mode", "pcss"), ("shadow.mode", "vsm"),
                            ("shadow.samples", 32)):
            self.assertNotEqual(_key(self.stage, {}), _key(self.stage, {knob: value}),
                                "%s=%r shares a key with the default variant" % (knob, value))

    def test_07_the_blur_radius_is_vsm_only(self):
        # A vsm map is painted WITH the radius, so a change is a different map.
        vsm = {"shadow.mode": "vsm"}
        self.assertNotEqual(_key(self.stage, vsm),
                            _key(self.stage, dict(vsm, **{"shadow.vsm_blur": 4.0})),
                            "a re-blurred moment map reused the old one")
        # pcf and pcss never open the blur, so for them the row cannot change the bytes and
        # must not cost a repaint.
        self.assertEqual(_key(self.stage, {}),
                         _key(self.stage, {"shadow.vsm_blur": 4.0}),
                         "a radius the map cannot read repainted it")
        # And a table step that only looks different in binary does not repaint.
        self.assertEqual(_key(self.stage, vsm),
                         _key(self.stage, dict(vsm, **{"shadow.vsm_blur": 2.0 + 1.0e-12})))

    def test_08_the_caster_set_is_in_the_key(self):
        self.assertNotEqual(_key(self.stage, {}, draws=None),
                            _key(self.stage, {}, draws=_STATE.get("draws")))

    def test_09_a_content_revision_is_enough_to_refile_the_map(self):
        self.assertNotEqual(_key(self.stage, {}, revision=1),
                            _key(self.stage, {}, revision=2))


class ShadowDirectionTest(unittest.TestCase):
    """The block carries the light the shader lights with -- the analytic half of item 4."""

    @staticmethod
    def _axis(block):
        """The raw light axis row inside a packed ArpShadow block, before normalising.

        ``pack_shadow`` writes the matrix column major, so row 2 of the row major product
        lives at lanes 2, 6 and 10, and that row is the light axis scaled by ``-1/span``.
        """
        return np.asarray(block, np.float64)[[2, 6, 10]]

    def _block_dir(self, block):
        axis = self._axis(block)
        length = float(np.linalg.norm(axis))
        self.assertGreater(length, 0.0, "the packed block has no light axis at all")
        return -axis / length

    def test_01_the_block_direction_is_the_requested_light(self):
        for name, direction in (
            ("default", harness.LIGHT_DIR),
            ("steep", (0.05, 0.98, 0.15)),
            ("low", (0.9, 0.30, 0.1)),
            ("away", (-0.9, 0.30, 0.1)),
            ("down", (0.2, -0.9, 0.3)),
        ):
            volume = shadow_mod.resolve_volume(STATE, light_dir=direction)
            got = self._block_dir(volume.block)
            want = np.asarray(shadow_mod.normalize3(direction), np.float64)
            self.assertTrue(np.allclose(got, want, atol=1.0e-5),
                            "%s: block direction %s is not light.dir %s" % (name, got, want))

    def test_02_the_params_lane_and_the_block_agree(self):
        # The shading pass takes its direction from ArpParams.light_dir and its transform from
        # ArpShadow. Two sources for one vector is how a shadow ends up falling one way while
        # the diffuse lights the other, so both are read out of the same state here.
        state = dict(STATE)
        state["light.dir"] = (0.466, 0.744, 0.478)
        # The fixture paints at 128 texels, which is not a published stop; the params table
        # refuses it, and the point of this case is the direction lane rather than the edge.
        state["shadow.resolution"] = 512
        lanes = np.frombuffer(abi_mod.pack_params(state), np.float32).reshape(-1)
        params_dir = np.asarray(lanes[24:27], np.float64)
        self.assertAlmostEqual(float(np.linalg.norm(params_dir)), 1.0, places=5,
                               msg="ArpParams.light_dir reached the shader unnormalised")
        volume = shadow_mod.resolve_volume(state)
        block_dir = self._block_dir(volume.block)
        self.assertGreater(float(np.dot(params_dir, block_dir)), 1.0 - 1.0e-6,
                           "the map was painted along %s and the shading pass lights along %s"
                           % (block_dir.tolist(), params_dir.tolist()))

    def test_03_the_shadow_falls_away_from_the_light(self):
        # An orthographic volume built for a +x light puts a point further along -x deeper in
        # the window, so a receiver down-light of a caster reads a caster in front of it. This
        # is the sign the whole lane lives or dies by.
        volume = shadow_mod.resolve_volume(STATE, light_dir=(1.0, 0.75, 0.0))
        up = volume.window_depth((0.0, harness.OCCLUDER_Y, 0.0))
        down_light = volume.window_depth((-0.6, 0.0, 0.0))
        self.assertLess(up, down_light,
                        "window depth grew toward the light instead of away from it")
        side = volume.window_depth((0.6, 0.0, 0.0))
        self.assertLess(side, down_light,
                        "a receiver up-light of the caster sat deeper than one down-light")


class ShadowFidelityNotesTest(unittest.TestCase):
    """An ineffective switch has to say why, in the report rather than in a picture."""

    def setUp(self):
        self.stage = shadow_mod.ShadowStage(object(), adapter=None)

    def _joined(self, state):
        self.stage.set_settings(dict(state))
        return " || ".join(self.stage.fidelity_notes())

    def test_01_disabled_lane_says_so_once(self):
        state = dict(STATE)
        state["shadow.enable"] = False
        text = self._joined(state)
        self.assertEqual(text.count("shadow.enable is off"), 1)
        self.assertNotIn("shadow.vsm_blur", text,
                         "a disabled stage listed per row inertness it cannot have")

    def test_02_pcf_hides_the_moment_rows(self):
        text = self._joined(dict(STATE, **{"shadow.mode": "pcf"}))
        self.assertIn("shadow.vsm_blur", text)
        self.assertIn("shadow.blocker", text)
        self.assertNotIn("shadow.bias", text)

    def test_03_pcss_is_the_only_reader_of_the_blocker_spread(self):
        pcss = self._joined(dict(STATE, **{"shadow.mode": "pcss"}))
        self.assertNotIn("shadow.blocker", pcss)
        self.assertIn("shadow.vsm_blur", pcss)

    def test_04_vsm_hides_the_depth_kernel_rows(self):
        text = self._joined(dict(STATE, **{"shadow.mode": "vsm"}))
        self.assertIn("shadow.bias", text)
        self.assertIn("shadow.radius", text)
        self.assertIn("tap count of the moment blur", text)
        self.assertNotIn("shadow.vsm_blur, shadow.vsm_min_variance", text)

    def test_05_a_sub_texel_blur_band_is_named(self):
        stage = self.stage
        stage.set_settings(dict(STATE, **{"shadow.mode": "vsm", "shadow.vsm_blur": 0.3}))
        stage._report_blur(2048)
        self.assertTrue(stage._blur_floored)
        text = " || ".join(stage.fidelity_notes())
        self.assertIn("shadow.vsm_blur 0.30", text)
        self.assertIn("floored", text)
        # A radius that can move a tap leaves the sentence out: the row is working.
        stage.set_settings(dict(STATE, **{"shadow.mode": "vsm", "shadow.vsm_blur": 2.0}))
        stage._report_blur(2048)
        self.assertFalse(stage._blur_floored)
        self.assertNotIn("floored a tap", " || ".join(stage.fidelity_notes()))

    def test_06_a_ceiling_the_moment_map_cannot_reach_is_named(self):
        stage = self.stage
        stage.set_settings(dict(STATE, **{"shadow.mode": "vsm", "shadow.vsm_max_variance": 1.0}))
        stage._report_variance()
        self.assertTrue(stage._variance_inert)
        self.assertIn("can hold", " || ".join(stage.fidelity_notes()))
        stage.set_settings(dict(STATE, **{"shadow.mode": "vsm",
                                          "shadow.vsm_max_variance": 0.0005,
                                          "shadow.vsm_min_variance": 0.02}))
        stage._report_variance()
        self.assertTrue(stage._variance_raised)
        self.assertIn("shadow.vsm_min_variance", " || ".join(stage.fidelity_notes()))

    def test_07_stats_carries_the_list(self):
        stage = self.stage
        stage.set_settings(dict(STATE))
        stats = stage.stats()
        self.assertIn("shadow_fidelity_notes", stats)
        self.assertIsInstance(stats["shadow_fidelity_notes"], list)
        self.assertTrue(all(isinstance(line, str) and line.isascii() and "\n" not in line
                            for line in stats["shadow_fidelity_notes"]))


class ShadowBlockLaneTest(unittest.TestCase):
    """A bias move reaches the bound block without a repaint (device required)."""

    def setUp(self):
        reason = _STATE.get("skip")
        if reason:
            self.skipTest(reason)
        self.device = _STATE["device"]
        self.queue = _STATE["queue"]
        self.draws = _STATE["draws"]
        self.targets = _STATE["targets"]

    def _encode(self, stage, state, label):
        ctx = harness._FrameContext(dict(state), self.draws, self.targets, scene_revision=3)
        encoder = self.device.create_command_encoder(label=label)
        stage.ensure(ctx)
        stage.encode(encoder, ctx, self.targets)
        self.queue.submit([encoder.finish()])
        return ctx

    def test_01_publish_skips_a_block_that_has_not_moved(self):
        stage = _STATE["shadow"]
        self._encode(stage, STATE, "cache-block-a")
        self.assertTrue(stage._block_bytes)
        self.assertEqual(stage._block_bytes,
                         np.asarray(stage.volume.block, np.float32).tobytes())
        # A reuse frame resolves the same volume, so the memo holds and the next publish is a
        # comparison and no submission: the steady cost of this fix is zero writes.
        self._encode(stage, STATE, "cache-block-b")
        self.assertFalse(stage._publish_block_buffer())
        # A moved bias breaks the memo and is written on the frame that asked for it.
        self._encode(stage, dict(STATE, **{"shadow.bias": 0.25}), "cache-block-c")
        self.assertEqual(stage._block_bytes,
                         np.asarray(stage.volume.block, np.float32).tobytes())
        self.assertNotEqual(stage._block_bytes,
                            np.asarray(shadow_mod.resolve_volume(STATE).block,
                                       np.float32).tobytes())

    def test_02_the_acne_probe_follows_the_bias_without_a_repaint(self):
        # The defect this case pins: the readback entries bind the stage's own ArpShadowBlock,
        # which used to be written only by paint(). A bias change is deliberately not a repaint,
        # so every bias sweep run through the probe measured the bias the last paint happened
        # to use and came back flat -- an instrument reading its own stale input.
        stage = shadow_mod.ShadowStage(self.device, adapter=None)
        try:
            self._encode(stage, STATE, "cache-bias-paint")
            paints = stage.stats()["shadow_paints"]
            fields = {}
            for bias in (0.0, 0.20, 0.45):
                state = dict(STATE)
                state["shadow.bias"] = bias
                self._encode(stage, state, "cache-bias-%g" % bias)
                stats = stage.stats()
                self.assertEqual(stats["shadow_paints"], paints,
                                 "bias %g repainted a map whose bytes cannot change" % bias)
                self.assertEqual(stats["shadow_paints_last"], 0)
                field = stage.readback(
                    "acne", scratch=stage.acne_scratch(stage.radius_texels()),
                    queue=self.queue, timeout_s=20.0)
                self.assertIsNotNone(field, "the acne readback returned nothing")
                fields[bias] = field
            self.assertFalse(np.array_equal(fields[0.0], fields[0.45]),
                             "shadow.bias moved the packed lane and not the probe")
            # The direction the constant is meant to have: a wider bias lifts surfaces out of
            # their own shadow, so the self shadow amount falls.
            self.assertGreater(float(np.mean(fields[0.0])), float(np.mean(fields[0.45])))
        finally:
            stage.dispose()

    def test_03_the_frame_lane_and_the_buffer_agree_after_a_bias_move(self):
        stage = shadow_mod.ShadowStage(self.device, adapter=None)
        try:
            self._encode(stage, STATE, "cache-lane-a")
            state = dict(STATE)
            state["shadow.bias"] = 0.30
            ctx = self._encode(stage, state, "cache-lane-b")
            frame = np.asarray(ctx.shadow, np.float32)
            packed = np.frombuffer(stage._block_bytes, np.float32)
            self.assertTrue(np.array_equal(frame, packed),
                            "the shading pass and the prepass were told two different blocks")
        finally:
            stage.dispose()


class ShadowPaintAttributionTest(unittest.TestCase):
    """Which frame painted -- the claim the timing tool was built to make and could not."""

    def setUp(self):
        reason = _STATE.get("skip")
        if reason:
            self.skipTest(reason)
        self.device = _STATE["device"]
        self.queue = _STATE["queue"]
        self.draws = _STATE["draws"]
        self.targets = _STATE["targets"]

    def _frame(self, stage, ctx, label):
        encoder = self.device.create_command_encoder(label=label)
        # ensure() first, because that is the frame order SPEC section 5 documents and it is
        # where a lane that went off releases its map; encode() alone would leave the texture
        # of a disabled stage resident and the case would be measuring the wrong door.
        stage.ensure(ctx)
        stage.encode(encoder, ctx, self.targets)
        self.queue.submit([encoder.finish()])
        return stage.stats()

    def test_01_a_still_scene_paints_once_and_reports_the_rest_as_reuse(self):
        stage = shadow_mod.ShadowStage(self.device, adapter=None)
        try:
            ctx = harness._FrameContext(dict(STATE), self.draws, self.targets,
                                        scene_revision=11)
            stage.ensure(ctx)
            stats = self._frame(stage, ctx, "attr-first")
            self.assertEqual(stats["shadow_paints"], 1)
            self.assertEqual(stats["shadow_paints_last"], 1)
            self.assertGreater(stats["shadow_draw_calls_last"], 0)
            for index in range(1, 6):
                ctx.frame_index = index
                stats = self._frame(stage, ctx, "attr-still-%d" % index)
                self.assertEqual(stats["shadow_paints"], 1,
                                 "frame %d repainted an unchanged light over an unchanged scene"
                                 % index)
                self.assertEqual(stats["shadow_paints_last"], 0)
                self.assertEqual(stats["shadow_draw_calls_last"], 0)
            self.assertEqual(stats["shadow_reused"], 5)
        finally:
            stage.dispose()

    def test_02_an_orbit_is_not_a_light_change(self):
        stage = shadow_mod.ShadowStage(self.device, adapter=None)
        try:
            ctx = harness._FrameContext(dict(STATE), self.draws, self.targets,
                                        scene_revision=4)
            stage.ensure(ctx)
            self._frame(stage, ctx, "orbit-seed")
            paints = stage.stats()["shadow_paints"]
            # Everything a camera move touches on the context: the frame counter, the camera
            # revision, the jitter and the params lane. None of it is in the map's identity,
            # and the map reads no viewer matrix.
            for index in range(1, 5):
                ctx.camera_revision = index + 1
                ctx.frame_index = index
                ctx.jitter = (0.001 * index, -0.001 * index)
                ctx.params = np.zeros(64, np.float32)
                stats = self._frame(stage, ctx, "orbit-%d" % index)
                self.assertEqual(stats["shadow_paints"], paints,
                                 "an orbit repainted the shadow map")
                self.assertEqual(stats["shadow_paints_last"], 0)
            # The content revision a camera push moves is likewise not the map's identity.
            self.assertEqual(stage.stats()["shadow_draw_calls_last"], 0)
        finally:
            stage.dispose()

    def test_03_a_moved_light_paints_and_a_moved_slider_does_not(self):
        stage = shadow_mod.ShadowStage(self.device, adapter=None)
        try:
            ctx = harness._FrameContext(dict(STATE), self.draws, self.targets,
                                        scene_revision=6)
            stage.ensure(ctx)
            self._frame(stage, ctx, "move-seed")
            self.assertEqual(stage.stats()["shadow_paints_last"], 1)

            state = dict(STATE)
            state["light.dir"] = (1.0, 1.25, 0.25)
            ctx.state = state
            stats = self._frame(stage, ctx, "move-light")
            self.assertEqual(stats["shadow_paints"], 2)
            self.assertEqual(stats["shadow_paints_last"], 1)
            self.assertGreater(stats["shadow_draw_calls_last"], 0)

            # Back to the original light: a third map, and the counter says so per frame.
            ctx.state = dict(STATE)
            stats = self._frame(stage, ctx, "move-back")
            self.assertEqual(stats["shadow_paints"], 3)
            self.assertEqual(stats["shadow_paints_last"], 1)

            # A row that only the read time filter reads costs nothing.
            ctx.state = dict(STATE, **{"shadow.radius": 2.5})
            stats = self._frame(stage, ctx, "move-radius")
            self.assertEqual(stats["shadow_paints"], 3)
            self.assertEqual(stats["shadow_paints_last"], 0)
            self.assertEqual(stats["shadow_reused"], 1)
        finally:
            stage.dispose()

    def test_04_a_resolution_change_rebuilds_and_repaints(self):
        stage = shadow_mod.ShadowStage(self.device, adapter=None)
        try:
            ctx = harness._FrameContext(dict(STATE), self.draws, self.targets,
                                        scene_revision=9)
            stage.ensure(ctx)
            self._frame(stage, ctx, "size-seed")
            depth = stage.views()["shadow_depth"]
            textures = stage.stats()["shadow_textures"]
            released = stage.stats()["shadow_released"]
            ctx.state = dict(STATE, **{"shadow.resolution": 256})
            self.targets.shadow_depth = None
            stats = self._frame(stage, ctx, "size-change")
            self.assertEqual(stats["shadow_paints"], 2)
            self.assertEqual(stats["shadow_paints_last"], 1)
            self.assertGreaterEqual(stats["shadow_rebuilds"], 2)
            self.assertGreaterEqual(stats["shadow_textures"], textures + 1)
            self.assertGreater(stats["shadow_released"], released,
                               "the old map was kept alive by the new one")
            self.assertIsNot(stage.views()["shadow_depth"], depth)
            self.assertEqual(stage.resolution, 256)
            # And the new edge is stable: the same request again is a reuse, not a rebuild.
            again = self._frame(stage, ctx, "size-again")
            self.assertEqual(again["shadow_paints"], 2)
            self.assertEqual(again["shadow_rebuilds"], stats["shadow_rebuilds"])
            self.assertEqual(again["shadow_paints_last"], 0)
        finally:
            stage.dispose()

    def test_05_toggling_the_lane_off_and_on_leaks_nothing(self):
        stage = shadow_mod.ShadowStage(self.device, adapter=None)
        try:
            ctx = harness._FrameContext(dict(STATE), self.draws, self.targets,
                                        scene_revision=13)
            stage.ensure(ctx)
            self._frame(stage, ctx, "toggle-on")
            self.assertTrue(stage.views()["shadow_depth"] is not None)
            off = dict(STATE)
            off["shadow.enable"] = False
            ctx.state = off
            stats = self._frame(stage, ctx, "toggle-off")
            self.assertEqual(stats["shadow_paints_last"], 0)
            self.assertIsNone(stage.views()["shadow_depth"])
            self.assertGreater(stats["shadow_released"], 0)
            self.assertIsNone(stage.painted_for, "a released map stayed in the cache")
            textures = stats["shadow_textures"]
            ctx.state = dict(STATE)
            stats = self._frame(stage, ctx, "toggle-back")
            self.assertEqual(stats["shadow_paints"], 2)
            self.assertIsNotNone(stage.views()["shadow_depth"])
            # One cycle: the re-enable allocated a fresh map, and the release before it gave
            # the old one back.
            self.assertGreaterEqual(stats["shadow_textures"], textures + 1)
            settled = self._frame(stage, ctx, "toggle-settle")
            self.assertEqual(settled["shadow_paints"], 2)
            self.assertEqual(settled["shadow_paints_last"], 0)
        finally:
            created = stage.stats()["shadow_textures"]
            released = stage.stats()["shadow_released"]
            stage.dispose()
            self.assertGreaterEqual(stage.stats()["shadow_released"], released,
                                    "dispose destroyed nothing the toggles had allocated")
            self.assertIsNone(stage.views()["shadow_depth"])
            self.assertEqual(created, stage.stats()["shadow_textures"])


class ShadowCasterSetTest(unittest.TestCase):
    """A caster list that changed is a different map, however steady the light is."""

    def setUp(self):
        reason = _STATE.get("skip")
        if reason:
            self.skipTest(reason)
        self.device = _STATE["device"]
        self.queue = _STATE["queue"]
        self.draws = _STATE["draws"]
        self.targets = _STATE["targets"]

    def test_01_losing_the_caster_list_repaints(self):
        stage = shadow_mod.ShadowStage(self.device, adapter=None)
        try:
            ctx = harness._FrameContext(dict(STATE), self.draws, self.targets,
                                        scene_revision=21)
            stage.ensure(ctx)
            encoder = self.device.create_command_encoder(label="casters-a")
            stage.encode(encoder, ctx, self.targets)
            self.queue.submit([encoder.finish()])
            paints = stage.stats()["shadow_paints"]
            ctx.draws = None
            encoder = self.device.create_command_encoder(label="casters-b")
            stage.encode(encoder, ctx, self.targets)
            self.queue.submit([encoder.finish()])
            stats = stage.stats()
            self.assertEqual(stats["shadow_paints"], paints + 1,
                             "the map kept a caster list that is no longer there")
            self.assertEqual(stats["shadow_paints_last"], 1)
        finally:
            stage.dispose()


def setUpModule():
    device, queue, reason = harness._device_or_skip()
    if device is None:
        _STATE["skip"] = "no wgpu device: %s" % reason
        return
    _STATE["skip"] = None
    _STATE["device"] = device
    _STATE["queue"] = queue
    _STATE["draws"] = harness._build_draw_set(device)
    _STATE["targets"] = harness._Targets(320, 180)
    _STATE["shadow"] = shadow_mod.ShadowStage(device, adapter=None)
    _STATE["shadow"].set_settings(dict(STATE))


def tearDownModule():
    stage = _STATE.get("shadow")
    if stage is not None:
        stage.dispose()
    _STATE.clear()


if __name__ == "__main__":
    unittest.main(verbosity=2)
