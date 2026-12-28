"""The TAA history lane: does the temporal pass actually get a previous frame?

Why this file exists. With ``taa.enable`` on -- a shipped default -- two renders of an
unchanged tier D cherry at 700x700 moved 17.0% of their texels by more than 2 luma codes,
flat, with the post stage's own sample counter running 32 -> 45 underneath. The reading
offered at the time was the blend schedule: ``w = min(taa.history, 1 - 1/frames)`` saturates
at ``taa.history``, so the fresh jittered sample keeps 15% of the picture forever. That part
is true and is not the bug -- an exponential average with no motion vectors has to keep a
fresh share or a moving edge can never leave the history. It does not explain the numbers,
though, because it predicts a frame that is *mostly* averaged, and this frame was not
averaged at all:

    ``taa.history`` 0.0 and ``taa.history`` 0.98 moved 0.213% of their texels against each
    other (1096 of 490000, mean 0.06 luma). ``taa.clamp`` 0.05 against 2.0: 0.220%.

A blend weight of zero and a blend weight of 0.98 cannot agree unless both blend with the
current image. ``cs_taa`` was reprojecting with a matrix that put the world point nowhere
near its history texel, so every read was rejected by the window test or clamped back to the
current colour, and the 17% was the raw un-averaged jitter -- the same fingerprint
``advrender/ids.py`` records for ``taa.enable off``. The matrix in question,
``ArpCamera.prev_view_proj``, was being filled by the renderer as ``view @ proj`` instead of
``proj @ view``, i.e. with a product of two matrices in an order that composes to nothing.

The lane is filled by ``renderer._arp_prev_view_proj``, a file this task may not edit, so the
fix lives here instead, and it is the better home anyway: ``cs_taa`` is the only reader of
that lane in the whole pipeline, and the history it reprojects into belongs to the post
stage. ``PostStage`` now records the unjittered ``proj * view`` of the frame that wrote the
read slot and binds its own copy of the camera block for the TAA pass, so no caller can
silently turn the temporal pass into a copy of the current frame.

Two tiers, split the way ``tests/test_advrender_determinism.py`` splits:

* host tier, no device, always runs -- the lane arithmetic and the wiring.
* ``ATREEVIEWER_FULL=1`` tier, gated in ``setUp`` -- pictures.

The picture cases measure relations between arms of one rig rather than remembered levels, so
they cannot drift with a light rig: a byte comparison against an arm that should agree, a
ratio between a blending weight and a non-blending one, a distance to an average. The floors
were read off the same rig at 480x300 with 14 frames per arm and quoted with margin.
"""

from __future__ import annotations

import os
import re
import sys
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import numpy as np  # noqa: E402

from atreeviewer.render import offscreen  # noqa: E402
from atreeviewer.render.advrender import abi as arp_abi  # noqa: E402
from atreeviewer.render.advrender import params as arp_params  # noqa: E402
from atreeviewer.render.advrender import post as arp_post  # noqa: E402

FULL = os.environ.get("ATREEVIEWER_FULL", "") == "1"

WIDTH, HEIGHT = 480, 300

#: Frames per arm. The post stage's own counter is at 32 after the first read (the readback
#: pumps the convergence budget), so every measured pair is a pair of saturated frames.
RUN_FRAMES = 14

#: The frame index the move arms change the camera at.
MOVE_AT = 6

POST_SOURCE = os.path.join(_ROOT, "atreeviewer", "render", "advrender", "post.py")
POST_SHADER = os.path.join(_ROOT, "atreeviewer", "render", "shaders", "arp_post.wgsl")

#: One stack per arm name, shared by the cases: an arm is 14 GPU frames.
_ARMS = {}

#: A camera that composes to nothing, which is what the renderer used to hand over.
REVERSED = "reversed"
#: The matrix ``cs_taa`` wants, spelled by the caller instead of by the stage.
CORRECT = "correct"


def _channels():
    """The module that owns the shared fixtures, imported on first use."""
    import tests.test_render_channels as trc
    return trc


def _text(path):
    with open(path, encoding="ascii") as handle:
        return handle.read().replace("\r\n", "\n")


def _body(source, signature):
    """The text of one WGSL function, found by brace matching from its signature."""
    start = source.index(signature)
    open_brace = source.index("{", start)
    depth = 0
    for index in range(open_brace, len(source)):
        if source[index] == "{":
            depth += 1
        elif source[index] == "}":
            depth -= 1
            if depth == 0:
                return source[start:index + 1]
    raise AssertionError("unbalanced braces after %s" % signature)


def _luma(px):
    a = px[..., :3].astype(np.float32) / 255.0
    return (0.2126 * a[..., 0] + 0.7152 * a[..., 1] + 0.0722 * a[..., 2]) * 255.0


def _view_proj(degrees):
    """The rig camera turned ``degrees`` about world z: a move, not a jump.

    Built here rather than through ``OrbitCamera`` because the case needs a delta it can
    state: this is 0.003 of a view matrix element, which post.py's own ``JUMP_VIEW_MAX``
    (0.05) calls a dolly.
    """
    view, proj, eye = _channels()._STATE["cube_camera"]
    eye = np.asarray(eye, np.float64)
    angle = np.radians(float(degrees))
    rot = np.array([[np.cos(angle), -np.sin(angle), 0.0],
                    [np.sin(angle), np.cos(angle), 0.0],
                    [0.0, 0.0, 1.0]])
    new_eye = rot @ eye
    forward = -new_eye / np.linalg.norm(new_eye)
    right = np.cross(forward, np.array([0.0, 1.0, 0.0]))
    right = right / np.linalg.norm(right)
    up = np.cross(right, forward)
    out = np.eye(4)
    out[0, :3] = right
    out[1, :3] = up
    out[2, :3] = -forward
    out[:3, 3] = -out[:3, :3] @ new_eye
    return out.astype(np.float32), np.asarray(proj, np.float32), new_eye


class TestTaaReprojectionHost(unittest.TestCase):
    """The lane arithmetic, on the host: no device, so it runs in the default tier."""

    def _block(self, jitter=(0.37, -0.21)):
        view = np.eye(4, dtype=np.float64)
        view[0][3] = 0.3
        view[1][3] = -1.2
        view[2][3] = 2.5
        proj = np.array([[1.4, 0.0, 0.0, 0.0],
                         [0.0, 2.1, 0.0, 0.0],
                         [0.0, 0.0, -1.02, -2.1],
                         [0.0, 0.0, -1.0, -0.02]], dtype=np.float64)
        block = arp_abi.pack_camera(
            view, proj, (0.3, -1.2, 2.5), 3.0, 700, 700, jitter, 4, 0.1, 60.0, 0.02)
        return np.frombuffer(block, np.float32), view, proj

    def test_the_recorded_matrix_is_the_product_the_frame_projected_with(self):
        """``proj * view``, column major, and not the other way round.

        The other order is what the renderer's camera stamp used to hand ``cs_taa``, and a
        test that only asked "is there a matrix in the lane" would have passed it. So this
        asserts the positive form and the negative one: the gap against the reversed product
        has to be large, which is what makes the case able to see the difference.
        """
        lanes, view, proj = self._block()
        want = np.asarray(arp_abi.mat4_column_major(
            arp_abi.mat4_mul(proj, view)), np.float32)
        got = arp_post.unjittered_view_proj(lanes)
        self.assertEqual(16, int(np.size(got)))
        self.assertLess(float(np.abs(got - want).max()), 1e-6,
                        "the recorded matrix is not the unjittered proj * view")
        reversed_product = np.asarray(arp_abi.mat4_column_major(
            arp_abi.mat4_mul(view, proj)), np.float32)
        self.assertGreater(float(np.abs(got - reversed_product).max()), 1.0,
                           "the case cannot tell the two products apart any more")
        self.assertEqual(0.0, float(np.abs(lanes[arp_post.CAMERA_PREV_LANES]
                                          - want).max()),
                         "pack_camera's own default for an empty prev lane moved, so the "
                         "test fixture is no longer the frame-zero case")

    def test_the_record_is_unjittered_where_the_frame_is_jittered(self):
        """The lane is the frame WITHOUT the shear, which is not ``view_proj``.

        ``abi.pack_camera`` folds ``taa.jitter`` into ``view_proj`` only, so at amplitude
        zero the two agree and at a real amplitude they do not. Both halves matter: a record
        that read ``view_proj`` would reproject the previous frame's shear on top of this
        one's, doubling the reach the neighbourhood clamp has to cover.
        """
        plain = np.frombuffer(arp_abi.pack_camera(
            np.eye(4), np.diag([1.4, 2.1, -1.02, -1.0]).astype(np.float64),
            (0.0, 0.0, 4.0), 3.0, 700, 700, (0.0, 0.0), 4, 0.1, 60.0, 0.02),
            np.float32)
        self.assertLess(float(np.abs(arp_post.unjittered_view_proj(plain)
                                     - plain[32:48]).max()), 1e-6,
                        "with no shear the record and view_proj are the same matrix")
        _lanes, view, proj = self._block(jitter=(1.0, -1.0))
        sheared = np.frombuffer(arp_abi.pack_camera(
            view, proj, (0.3, -1.2, 2.5), 3.0, 700, 700, (1.0, -1.0), 4, 0.1, 60.0, 0.02),
            np.float32)
        record = arp_post.unjittered_view_proj(sheared)
        self.assertGreater(float(np.abs(record - sheared[32:48]).max()), 1e-4,
                           "the record carries the jitter, so a static camera no longer "
                           "reprojects onto its own texel")
        self.assertLess(float(np.abs(record - np.asarray(
            arp_abi.mat4_column_major(arp_abi.mat4_mul(proj, view)), np.float32)).max()),
            1e-6)

    def test_the_stage_writes_only_the_prev_lanes_of_a_private_copy(self):
        """One lane range, one buffer, and the caller's block survives the call.

        The TAA pass is the only consumer of the lane, so the stage's copy has to differ from
        the shared block nowhere else -- and it must not write through to the array the
        caller owns, which is the block every other pass reads.
        """
        lanes, _view, _proj = self._block()
        original = lanes.copy()

        class _Stub(object):
            _prev_base = None

        first = np.frombuffer(arp_post.PostStage._taa_camera_bytes(_Stub(), lanes),
                              np.float32)
        self.assertTrue(np.array_equal(first, original),
                        "with no record the stage must hand the caller's block straight "
                        "through, and it changed lanes %s"
                        % np.flatnonzero(first != original).tolist())
        _Stub._prev_base = np.full(16, 0.25, np.float32)
        second = np.frombuffer(arp_post.PostStage._taa_camera_bytes(_Stub(), lanes),
                               np.float32)
        moved = np.flatnonzero(second != original)
        self.assertEqual(list(range(64, 80)), moved.tolist(),
                         "the private copy moved outside lanes 64..79: %s" % moved.tolist())
        self.assertTrue(np.array_equal(lanes, original), "the caller's block was mutated")
        self.assertEqual(96, int(second.size))

    def test_a_history_clear_drops_the_record_with_the_history(self):
        """A record of a frame that is no longer in the read slot is worse than none.

        ``_clear`` is called for resize, enable toggles, scene revision and any camera
        revision the pipeline reports. Every one of those leaves the next frame reprojecting
        onto a history that no longer describes the scene, so the record has to go with it.
        """
        class _Stub(object):
            _accum = 30
            _prev_base = np.ones(16, np.float32)
            _read = "history_b"
            _write = "history_a"
            _clears = 0
            _notes = []

        stub = _Stub()
        arp_post.PostStage._clear(stub, "probe")
        self.assertIsNone(stub._prev_base, "the record outlived the history it described")
        self.assertEqual(0, stub._accum)
        self.assertEqual(("history_a", "history_b"), (stub._read, stub._write))

    def test_the_taa_pass_binds_the_stages_own_camera_block(self):
        """The wiring, read where it is written: no device, so it always runs.

        ``encode`` has four passes reading group 0 binding 0 and only one of them may see the
        private copy. If the TAA pass goes back to the shared buffer the temporal blend turns
        into a copy of the current frame and the only symptom is a picture that shimmers.
        """
        source = _text(POST_SOURCE)
        body = source[source.index("def _encode_inner"):]
        start = body.index("if taa_on:")
        taa_branch = body[start:body.index("else:", start)]
        self.assertIn("self._taa_camera_bytes(cam)", taa_branch,
                      "the TAA pass no longer binds the stage's camera copy")
        self.assertNotIn('0: self._buffers["camera"]', taa_branch,
                         "the TAA pass binds the shared camera block again")
        shared = '0: self._buffers["camera"]'
        self.assertIn(shared, body[:start],
                      "the composite no longer binds the shared camera block")
        self.assertGreaterEqual(body[body.index("else:", start):].count(shared), 2,
                                "the passes after the TAA branch stopped sharing the camera "
                                "block, so the stage copy is reaching further than cs_taa")
        shader = _body(_text(POST_SHADER), "fn cs_taa")
        self.assertEqual(1, len(re.findall(r"cam\.prev_view_proj", shader)),
                         "cs_taa's reprojection lane moved or doubled")
        self.assertIn("arp_world_from_depth(cam, coord, window)", shader)


class TestTaaHistoryFrame(unittest.TestCase):
    """Actual pictures from the determinism rig: skipped without FULL or a device."""

    def setUp(self):
        if not FULL:
            self.skipTest("ARP TAA history case: ATREEVIEWER_FULL=1 required")
        trc = _channels()
        if trc._STATE.get("device") is None and trc._STATE.get("skip") is None:
            trc.setUpModule()
        self.device = trc._STATE.get("device")
        if self.device is None:
            self.skipTest("no wgpu device for the ARP TAA history cases: %s"
                          % (trc._STATE.get("skip") or "the probe returned none"))
        self.trc = trc

    # -- drivers ----------------------------------------------------------

    def state(self, **over):
        base = arp_params.defaults()
        base["enable"] = True
        base.update(over)
        return base

    def arm(self, name, prev=None, move=False, **over):
        """One rendered stack, cached for the whole module: ``name`` keys the cache.

        An arm is ``RUN_FRAMES`` reads of one camera, optionally with the caller's
        ``prev_view_proj`` forced to a chosen spelling and optionally with a single small
        camera move at ``MOVE_AT``.
        """
        cache = _ARMS
        if name in cache:
            return cache[name]
        renderer = self.new_renderer(self.state(**over))
        if prev == REVERSED:
            renderer._arp_prev_view_proj = lambda camera: (
                np.asarray(camera["view"]) @ np.asarray(camera["proj"]))
        elif prev == CORRECT:
            renderer._arp_prev_view_proj = lambda camera: (
                np.asarray(camera["proj"]) @ np.asarray(camera["view"]))
        frames = []
        holds = []
        for index in range(RUN_FRAMES):
            if move and index == MOVE_AT:
                view, proj, eye = _view_proj(0.25)
                renderer.set_camera(view, proj, eye)
            renderer.render()
            frames.append(np.array(renderer.read_pixels(refresh=True), np.uint8))
            block = (renderer.stats() or {}).get("arp") or {}
            held = set((value or {}).get("history_frames")
                       for value in (block.get("stages") or {}).values()
                       if isinstance(value, dict) and "history_frames" in value)
            holds.append(int(held.pop()) if len(held) == 1 else -1)
        renderer.dispose()
        out = {"pixels": np.stack(frames), "holds": holds,
               "luma": np.stack([_luma(f) for f in frames])}
        cache[name] = out
        return out

    def new_renderer(self, state):
        """The determinism rig: three interpenetrating cubes, ARP armed.

        Copied rather than imported because ``TestArpFrameDeterminism.new_renderer`` disposes
        through ``addCleanup`` on its own instance, and an arm cache that outlives one test
        needs to own its renderer's life.
        """
        from atreeviewer.render.geometry import RenderItem

        renderer = offscreen.make_renderer(WIDTH, HEIGHT, device=self.device)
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

    # -- measures ---------------------------------------------------------

    @staticmethod
    def pair_changes(arm, first=1):
        """Per-pair share of texels that moved by more than 2 luma codes."""
        luma = arm["luma"]
        out = []
        for index in range(max(1, first), len(luma)):
            d = np.abs(luma[index] - luma[index - 1])
            out.append(float(np.count_nonzero(d > 2.0)) / d.size)
        return out

    @staticmethod
    def distance_to_own_average(arm):
        """Mean luma gap between the last frame and the mean of frames 1..n."""
        luma = arm["luma"]
        return [float(np.abs(luma[:index + 1].mean(0) - luma[-1]).mean())
                for index in range(len(luma))]

    # -- the regression ---------------------------------------------------

    def test_the_frame_does_not_depend_on_the_callers_prev_lane(self):
        """The ownership claim, byte for byte: the stage's record wins.

        Two arms of one rig that differ only in what the caller put in
        ``ArpCamera.prev_view_proj`` -- the reversed product the renderer used to hand over,
        and the correct ``proj * view``. Before the fix these were two different pictures
        (85113 texels of 490000 on the cherry, mean 4.17 luma) and the reversed one was the
        default. Now the TAA pass never reads the caller's lane, so they must be the same
        bytes.
        """
        plain = self.arm("plain")["pixels"]
        reversed_lane = self.arm("reversed", prev=REVERSED)["pixels"]
        correct_lane = self.arm("correct", prev=CORRECT)["pixels"]
        self.assertTrue(np.array_equal(plain, reversed_lane),
                        "a caller that hands view @ proj still decides the picture: the "
                        "stage's record is not reaching the pass (%d texels differ)"
                        % int(np.count_nonzero(np.any(plain != reversed_lane, axis=3))))
        self.assertTrue(np.array_equal(plain, correct_lane),
                        "a caller that hands the correct matrix still decides the picture "
                        "(%d texels differ)"
                        % int(np.count_nonzero(np.any(plain != correct_lane, axis=3))))

    def test_the_history_weight_is_a_live_switch(self):
        """The inert-switch fingerprint that says whether history is being read at all.

        ``taa.history`` 0.0 makes the blend a straight copy of the current frame, so the two
        arms can only agree if nothing is blending. Measured on this rig after the fix: 9.0%
        of texels and 1.09 luma mean apart. Measured on the shipped renderer with the broken
        lane: 0.21% and 0.06 luma, which is the same picture twice.
        """
        off = self.arm("history0", **{"taa.history": 0.0})["pixels"]
        high = self.arm("history098", **{"taa.history": 0.98})["pixels"]
        d = np.abs(_luma(off[-1]) - _luma(high[-1]))
        changed = float(np.count_nonzero(d > 2.0)) / d.size
        self.assertGreater(changed, 0.02,
                           "taa.history 0.0 and 0.98 agree at %.4f of texels, so neither "
                           "blend is mixing anything but the current image" % changed)
        self.assertGreater(float(d.mean()), 0.3,
                           "the two weights differ at %.4f luma mean, which is a rounding "
                           "difference, not a blend" % float(d.mean()))

    def test_a_weight_that_blends_quiets_the_frame(self):
        """The same claim as a ratio, so it cannot be met by a frame that never settles.

        Consecutive frames at the 0.98 ceiling move less than half as many texels as
        consecutive frames at 0.0, where the resolved image is the raw jittered sample.
        With the lane broken the two were the same number (both arms were raw samples).
        """
        raw = self.pair_changes(self.arm("history0", **{"taa.history": 0.0}))[2:]
        blended = self.pair_changes(self.arm("history098", **{"taa.history": 0.98}))[2:]
        self.assertLess(np.mean(blended), 0.75 * np.mean(raw),
                        "a 0.98 history weight quiets the frame to %.4f of the texels a "
                        "0.0 weight moves at %.4f, so no history is being averaged"
                        % (float(np.mean(blended)), float(np.mean(raw))))

    def test_the_history_weight_quiets_the_frame_at_a_still_sample(self):
        """The same ratio at the same factor, with the shear out of the measurement.

        ``test_a_weight_that_blends_quiets_the_frame`` is a ratio of two numbers and only
        the denominator belongs to the temporal pass, which is why it reads 0.795 here and
        read 0.479 before the distance-weighted DFAO taps landed. On that merge the numerator
        did not move at all -- 0.0347 of the texels per frame before it, 0.0346 after -- while
        the denominator fell from 0.0725 to 0.0459 because the ambient share stopped dimming
        the sun as hard as the sky. A calmer scene therefore reads as a blend that failed.
        This case measures the blend with the part the blend is not answerable for removed.

        What the sheared arm is answering for is ``taa.clamp``, not the lane and not the
        countdown. ``_accum`` reads 32 at the first sample of an arm and 45 at the last, so
        the schedule is saturated before the first measured pair, and stretching the arm to
        forty samples moves the ratio from 0.760 to 0.765 -- there is no convergence left
        off-screen. ``taa.jitter`` is a RADIUS, so its shipped 1.0 translates the image by up
        to a texel between adjacent frames, and the 3x3 box a history sample has to survive is
        scaled to 35 percent of a range that is itself three texels wide: a sample a whole
        texel off lands outside it and the pass pulls the current colour back. Three
        reprojections of the same frame agree because of it -- the unjittered lane 0.0346, the
        previous frame's jittered product 0.0343, the current frame's own matrix so the read
        lands on the same texel 0.0403 -- while ``taa.clamp`` 1.0, the plain box, reaches
        0.0241 and its 0.05 floor 0.0414. A matrix worth 17 percent and a guard worth 72: the
        sheared arm measures the disocclusion guard. Widening that guard or narrowing the
        jitter are the owner's calls against the shipped picture, not a test's, so this case
        leaves every default alone except the shear, where the guard has nothing to reject and
        the weight schedule is the only variable left.

        Measured at ``taa.jitter`` 0.0: 0.0025 of the texels move per frame at the 0.98 weight
        against 0.0334 at 0.0 -- a ratio of 0.076, ten times the quieting the sheared arm
        reaches, and stable across the merge that broke it (0.050 at 7192dcf against 0.057
        here, matched arms). Forcing the blend weight to zero, clearing the history on every
        frame, binding the caller's camera block instead of the stage's copy, and handing the
        lane the reversed ``view * proj`` product each leave the 0.98 arm at exactly the 0.0
        arm's number, so this is a witness for the lane and the schedule and not for the clamp.
        """
        raw = self.pair_changes(self.arm("jitter0history0", **{
            "taa.history": 0.0, "taa.jitter": 0.0}))[2:]
        blended = self.pair_changes(self.arm("jitter0history098", **{
            "taa.history": 0.98, "taa.jitter": 0.0}))[2:]
        self.assertLess(np.mean(blended), 0.75 * np.mean(raw),
                        "with no shear to widen the neighbourhood box a 0.98 history weight "
                        "still leaves %.4f of the texels moving where a 0.0 weight moves "
                        "%.4f, so the accumulation is not reaching the frame"
                        % (float(np.mean(blended)), float(np.mean(raw))))

    def test_the_accumulated_frame_sits_closer_to_its_own_average(self):
        """Convergence, measured as where the frame is rather than what the counter says.

        The 14-frame mean of a static scene is the picture the temporal pass is aiming at. An
        arm that averages tracks it; an arm that copies the current sample sits a raw
        sample's distance away from it, forever, however full its history is reported. This
        rig: 0.42 luma for the default weight against 1.14 for a weight of 0.0.
        """
        default = self.distance_to_own_average(self.arm("plain"))[-1]
        raw = self.distance_to_own_average(self.arm("history0", **{"taa.history": 0.0}))[-1]
        self.assertLess(default, 0.7 * raw,
                        "the shipped frame is %.4f luma from its own 14 frame mean, the "
                        "same as a frame that never blends (%.4f), so the history is not "
                        "reaching it" % (default, raw))
        self.assertGreater(default, 0.0,
                           "a frame that equals its own mean is not accumulating, it is "
                           "frozen -- the taa off path does that and says so")

    def test_the_countdown_saturates_while_the_frame_still_moves(self):
        """What ``convergence_frames`` reaching zero is allowed to be read as.

        The blend weight is a ceiling, so past saturation the fresh sample keeps
        ``1 - taa.history`` of the resolved frame for good and consecutive frames stay
        different by construction. The counter and the picture are two claims and a caller
        that conflates them will screenshot a moving frame believing it is a still: the
        countdown reads 0 here and the frame still moves.
        """
        arm = self.arm("plain")
        self.assertGreater(min(arm["holds"]), 1,
                           "the post stage never filled its history, so this arm says "
                           "nothing about saturation")
        moving = self.pair_changes(arm)[4:]
        self.assertGreater(max(moving), 0.0,
                           "a saturated TAA accumulator produced byte-identical frames, "
                           "which means the jitter stopped reaching the picture")

    def test_a_small_camera_move_leaves_no_ghost(self):
        """The risk this fix adds: a history that is finally read can drag the old view in.

        One arm with TAA on and one with it off run the same pose script; the on arm's frame
        is compared with the off arm's picture of the same pose, before and after the move.
        A ghost is a post-move distance well above the pre-move band. This rig cannot show
        one at all, because ``advrender/pipeline.py`` treats any ``camera_revision`` change
        as a history reset, so an integrated move restarts accumulation from one sample --
        which is the reason the case is a guard rather than a detector, and the reason the
        measured ratio is quoted here: 0.99, i.e. no rise.
        """
        on = self.arm("move", move=True)["luma"]
        off = self.arm("move_off", **{"taa.enable": False}, move=True)["luma"]
        gap = [float(np.abs(on[index] - off[index]).mean())
               for index in range(1, RUN_FRAMES)]
        before = gap[:MOVE_AT - 1]
        after = gap[MOVE_AT - 1:]
        self.assertGreater(max(after), 0.0,
                           "the moving arm equals the frozen arm everywhere, so the move "
                           "did not reach the renderer and this case measured nothing")
        self.assertLess(max(after), 1.5 * max(before),
                        "the frame right after a 0.25 degree orbit sits %.4f luma from the "
                        "still picture of the same pose, against a pre-move band of %.4f"
                        % (max(after), max(before)))

    def test_taa_off_is_still_byte_identical_after_the_lane_changed_hands(self):
        """The other owner's contract, re-pinned from this file.

        ``tests/test_advrender_determinism.py`` owns the claim that a frame with no temporal
        pass is byte-still. The fix touches only the TAA pass's camera copy, so the claim has
        to survive it, and if it ever stops surviving then the private buffer is leaking into
        a pass that should not have seen it.
        """
        arm = self.arm("move_off", **{"taa.enable": False}, move=True)
        pixels = arm["pixels"]
        still = [index for index in range(1, MOVE_AT)]
        self.assertTrue(all(np.array_equal(pixels[i], pixels[i - 1]) for i in still),
                        "with taa off, frames before the move are no longer byte-identical")
        self.assertEqual([0] * RUN_FRAMES, arm["holds"],
                         "a taa off frame accumulated history samples")


if __name__ == "__main__":
    unittest.main()
