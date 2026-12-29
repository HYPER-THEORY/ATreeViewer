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

The matrix was half of it, and this file's second regression is the other half. The history is
indexed by display slots, so texel c of the read image carries the accumulation for the
unjittered centre c + 0.5, while the jittered raster put the world point c + 0.5 - j in that
slot. ``cs_taa`` used to reconstruct the ray from the slot it was given and then truncate the
reprojected coordinate with ``i32()``, which reads a neighbour on roughly half the frames at any
jitter amplitude: a still camera converged to something that was neither the point nor the
footprint, and the picture came out flat. Both halves are pinned by
``test_the_reprojection_is_anchored_to_the_display_slot`` and
``test_the_guard_slack_does_not_cap_the_shipped_blend``, and the level they produce by
``test_a_still_sample_without_the_shear_settles_to_bytes``. Getting the vertical lane into this
file's arms honest also needed a one-line sign fix in ``tests/test_advrender_ao.py``'s camera
double, which sheared clip y the other way round from ``advrender/abi.py:pack_camera``.

The lane is filled by ``renderer._arp_prev_view_proj``, a file this task may not edit, so the
fix lives here instead, and it is the better home anyway: ``cs_taa`` is the only reader of
that lane in the whole pipeline, and the history it reprojects into belongs to the post
stage. ``PostStage`` now records the unjittered ``proj * view`` of the frame that wrote the
read slot and binds its own copy of the camera block for the TAA pass, so no caller can
silently turn the temporal pass into a copy of the current frame.

Two tiers, split the way ``tests/test_advrender_determinism.py`` splits:

* host tier, no device, always runs -- the lane arithmetic and the wiring.
* ``ATREEVIEWER_FULL=1`` tier, gated in ``setUp`` -- pictures.

The picture cases measure relations between arms of one rig -- a byte comparison against an arm
that should agree, a ratio between a blending weight and a non-blending one, a distance to an
average -- and the levels those relations have to land on are pinned in bands, each band with the
failure mode named on both sides of it: the ceiling is a blend that reaches nothing and the floor
is an accumulator that never admits a fresh sample. The floors and ceilings were read off the same
rig at 480x300 with 14 frames per arm, on the fixed build, and are quoted with the margin the
broken build sat outside.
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
        self.assertIn("arp_post_base_world(cam, coord, window)", shader,
                      "cs_taa no longer asks which world point its display slot is meant to "
                      "show, so the reprojection is back on the jittered ray")

    def test_the_reprojection_is_anchored_to_the_display_slot(self):
        """Both halves of the anchoring, read where they are written: no device.

        The history is indexed by display slots: texel c of the read image carries the
        accumulation for the unjittered centre ``c + 0.5``. Two separate errors put the read
        on another slot and the shipped pass had both. It traced the ray through the
        *jittered* texel, which recovers the world point the raster parked there (base
        ``c + 0.5 - j``) instead of the one the slot stands for, and it truncated the
        reprojected coordinate with ``i32()``, which for a shear of up to a texel lands on
        ``c`` or ``c + 1`` -- a whole-image integer shift that changes every frame. Either
        half on its own still reads a neighbour, so both are asserted.

        On the tier D cherry at 420x420, 20 frames per arm, the share of texels moving by
        more than 2 luma codes between adjacent frames (``cache/dev5/p6_table.py``): 0.3539
        shipped against 0.2407 fixed at ``taa.history`` 0.85, and 0.31325 against 0.09905 at
        0.98. With the shear off, where the anchoring has nothing to be wrong about, 0.03614
        against 0.00020. The split between the two halves is ``cache/dev5/p5_tune.py``, a CPU
        twin of the pass scored against an 8x8 supersampled area filter of the same scene:
        the shipped index 0.0641 from the truth, the anchored index with the old
        box-shrinking guard still 0.0463, and the anchored index reading bilinearly 0.00126.
        """
        shader = _text(POST_SHADER)
        taa = _body(shader, "fn cs_taa")
        self.assertNotIn("arp_world_from_depth(cam, coord, window)", taa,
                         "cs_taa traces the jittered texel again, which is the point the "
                         "raster happened to park in the slot, not the point the slot is "
                         "meant to accumulate")
        base = _body(shader, "fn arp_post_base_world")
        self.assertIn("+ cam.jitter.xy", base,
                      "the un-jittering half of the anchor is gone, so a still camera reads "
                      "c or c + 1 depending on this frame's sample offset")
        self.assertIn("cam.inv_view_proj * ndc", base,
                      "the slot centre is no longer unprojected through the frame's own "
                      "sheared inverse, the only matrix that cancels the shear")
        self.assertLess(taa.index("arp_post_base_world"), taa.index("cam.prev_view_proj"),
                        "something other than the un-jittered world point is being "
                        "reprojected into the previous frame")
        self.assertIn("arp_post_history_at(arp_post_history_tex", taa,
                      "the history read is back to a truncated integer texel, which is the "
                      "half of the error a zero jitter cannot hide")
        hist = _body(shader, "fn arp_post_history_at")
        self.assertEqual(4, hist.count("textureLoad("),
                         "the history tap is no longer four corners")
        self.assertNotIn("textureSample", hist,
                         "the history read went back to a filtered sample, which is not "
                         "bit-reproducible across drivers and breaks the determinism pin")
        self.assertIn("centre - vec2<f32>(0.5, 0.5)", hist,
                      "the bilinear is weighted from texel corners, so an identity "
                      "reprojection no longer comes out with zero weights")

    def test_the_neighbourhood_box_can_only_be_widened(self):
        """``taa.clamp`` is slack around the 3x3 box, not a scale toward its centre.

        A converged history is the area-filtered colour of the texel, which sits inside the
        plain 3x3 box but generally outside any box shrunk toward its centre. So a multiplier
        under 1 did not reject ghosts, it replaced the accumulation with the local mean --
        the flat picture the owner reported, and the reason the shipped arm measured a
        quieting ratio of 0.79 where the schedule alone gives 0.17. The floor of the slack is
        still the published ``taa.clamp`` minimum, which
        tests/test_advrender_params.py ties to ``params.py`` and to the value here.
        """
        taa = _body(_text(POST_SHADER), "fn cs_taa")
        self.assertEqual(1, len(re.findall(r"par\.taa_clamp", taa)),
                         "taa.clamp is read twice by the guard, or the guard moved")
        self.assertIn("extent + extent * max(par.taa_clamp, 0.05)", taa,
                      "the box is no longer the 3x3 extent plus slack, so a small "
                      "taa.clamp is shrinking it toward its centre again")
        self.assertIn("clamp(back.rgb, mid - half, mid + half)", taa,
                      "the guard no longer clamps the reprojection into the box this case "
                      "measures it against")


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

    def test_the_history_blends_when_the_guard_box_is_wide(self):
        """The accumulator on its own: shipped shear, 0.98 weight, a box that cannot bind.

        The case this one replaces measured the blend at shipped defaults, and so measured
        the disocclusion guard along with it -- the guard attribution is
        ``test_the_guard_slack_does_not_cap_the_shipped_blend`` and the shipped level is pinned
        by ``test_a_weight_that_blends_quiets_the_frame_to_its_schedule_band``. This is the
        claim the original name made, with the guard taken out of the way: same rig, the
        shipped ``taa.jitter`` 1.0 shear, the 0.98 ceiling, and one override that opens the
        box to twice the plain 3x3 neighbourhood. ``taa.clamp`` is slack ADDED to that box, so
        1.0 means double width; a shear of up to a texel cannot push a still surface out of
        that. What is left in the ratio is the schedule.

        Measured on this rig, ``pairs[2:]`` of a 14 frame arm: 0.008022 of the texels move per
        frame at ``taa.history`` 0.98 against 0.044662 for the matching 0.0 arm -- ratio 0.180.
        The 0.75 factor the sheared case was written with clears at four times its bar, and the
        arm would have to give back 87 percent of its quieting, rising to 0.033497, to fail
        this. ``_accum`` runs 32 to 45 across the arm, so the schedule is saturated in every
        pair in the window.

        The first assertion is what licenses the single denominator these three cases share:
        with ``taa.history`` 0.0 the mix is the current sample whatever the box is, so the wide
        box raw arm and the shipped raw arm are the same bytes (measured byte-identical again at
        the 0.05 floor and at the 2.0 ceiling). If that identity ever breaks, ``taa.clamp`` is
        reaching somewhere the history is not, and no ratio in this file means what its
        docstring says it means.
        """
        raw_shipped = self.arm("history0", **{"taa.history": 0.0})
        raw_wide = self.arm("clamp1h0", **{"taa.history": 0.0, "taa.clamp": 1.0})
        self.assertTrue(np.array_equal(raw_shipped["pixels"], raw_wide["pixels"]),
                        "opening the neighbourhood box changed a frame that mixes no "
                        "history at all, so taa.clamp reaches past the reprojection and "
                        "the shared denominator in the guard cases means nothing")
        blended = self.pair_changes(self.arm("clamp1h098", **{
            "taa.history": 0.98, "taa.clamp": 1.0}))[2:]
        raw = self.pair_changes(raw_wide)[2:]
        self.assertLess(np.mean(blended), 0.75 * np.mean(raw),
                        "with the box open to twice the plain 3x3 neighbourhood a 0.98 "
                        "history weight still leaves %.4f of the texels moving per frame "
                        "where the same arm at 0.0 moves %.4f (ratio %.4f), so the "
                        "accumulator is not reaching the frame"
                        % (float(np.mean(blended)), float(np.mean(raw)),
                           float(np.mean(blended) / float(np.mean(raw)))))

    def test_the_guard_slack_does_not_cap_the_shipped_blend(self):
        """One rig, five box widths, flat: the guard is no longer what caps the blend.

        This case used to read a falling ladder and name the neighbourhood box as the reason
        the shipped blend quieted only a fifth of the frame:

            ``taa.clamp`` 0.05 -> ratio 0.9253,  0.35 -> 0.7947,  1.0 -> 0.6054

        That ladder was the defect, not the guard working. ``taa.clamp`` used to scale the 3x3
        box toward its centre, so any value under 1.0 cut the accumulated colour back toward
        the local mean -- and the local mean of a jittered raster is a blur. A blur reads as a
        still frame for the wrong reason: the quieting is bought by throwing the accumulation
        away, which is the flat picture the owner reported. The parameter is now slack ADDED to
        the plain box (``extent + extent * max(taa.clamp, 0.05)`` in ``cs_taa``), and a
        converged history sits inside the plain box already, so nothing is cut away. Measured
        after the fix, every arm at ``taa.history`` 0.98 over the same ``pairs[2:]`` window,
        against the ``taa.history`` 0.0 arm of 0.044662:

            ``taa.clamp`` 0.05 (published floor) -> ratio 0.1675
            ``taa.clamp`` 0.35 (shipped)         -> ratio 0.1689
            ``taa.clamp`` 0.5                    -> ratio 0.1709
            ``taa.clamp`` 1.0                    -> ratio 0.1796
            ``taa.clamp`` 2.0 (top of the range)  -> ratio 0.1887

        Flat, and rising very slightly: the wider box keeps a little more of the history's own
        residual drift, which is what a guard that rejects almost nothing on a still camera
        looks like. The published range spans 0.021 of ratio where the shrink form spanned
        0.320, and the shipped rung is 0.169 where it read 0.795. The last two assertions keep
        the flatness from being an ignored parameter: the end rungs are different pictures
        (0.38% of texels by more than 2 luma codes, mean 0.21), so ``taa.clamp`` does reach the
        pass, and an arm that mixes no history is still byte-identical across box widths, which
        is the identity the denominator above depends on.
        """
        raw = float(np.mean(self.pair_changes(
            self.arm("history0", **{"taa.history": 0.0}))[2:]))
        self.assertGreater(raw, 0.0,
                           "the 0.0 weight arm does not move at all, so every ratio here "
                           "is a division by nothing")
        rungs = (("floor", 0.05, "clamp005h098", {"taa.history": 0.98, "taa.clamp": 0.05}),
                 ("shipped", 0.35, "history098", {"taa.history": 0.98}),
                 ("mid", 0.5, "clamp050h098", {"taa.history": 0.98, "taa.clamp": 0.5}),
                 ("wide", 1.0, "clamp1h098", {"taa.history": 0.98, "taa.clamp": 1.0}),
                 ("top", 2.0, "clamp2h098", {"taa.history": 0.98, "taa.clamp": 2.0}))
        ratio = {}
        for label, clamp, name, over in rungs:
            # Arm stacks are cached by name alone, so a label that disagrees with the
            # overrides would silently measure whichever arm was rendered first.
            self.assertEqual(clamp, over.get("taa.clamp", 0.35),
                             "rung %s is labelled taa.clamp %s but would render %s"
                             % (label, clamp, over.get("taa.clamp", 0.35)))
            ratio[label] = float(np.mean(
                self.pair_changes(self.arm(name, **over))[2:])) / raw
            self.assertGreater(ratio[label], 0.0,
                               "rung %s produced no measurable frame change" % label)
        self.assertLess(ratio["shipped"], 0.45,
                        "at the shipped box width a 0.98 weight still leaves %.4f of the raw "
                        "arm's motion, which is where the shrink form sat (0.7947): the "
                        "neighbourhood box is capping the blend again, so whatever this file "
                        "reads as convergence is a blur of the current frame"
                        % ratio["shipped"])
        spread = ratio["top"] - ratio["floor"]
        self.assertLess(spread, 0.15,
                        "widening the slack from the published floor to the top of the range "
                        "moved the quieting ratio by %.4f, which is the shrink form's 0.320 "
                        "coming back: taa.clamp is scaling the box toward its centre instead "
                        "of adding to it" % spread)
        self.assertGreater(spread, 0.0,
                           "the widest box the parameter accepts quiets no less than the "
                           "narrowest (%.4f against %.4f), so a slack this large cannot be "
                           "reaching the guard at all" % (ratio["top"], ratio["floor"]))
        tight_px = self.arm("clamp005h098", **{
            "taa.history": 0.98, "taa.clamp": 0.05})["pixels"][-1]
        top_px = self.arm("clamp2h098", **{"taa.history": 0.98, "taa.clamp": 2.0})["pixels"][-1]
        gap = np.abs(_luma(tight_px) - _luma(top_px))
        self.assertGreater(float(np.count_nonzero(gap > 2.0)) / gap.size, 1.0e-4,
                           "the two end rungs of taa.clamp are the same picture, so the "
                           "flatness above is an ignored parameter and not a guard that "
                           "barely binds")
        self.assertTrue(np.array_equal(
            self.arm("clamp005h0", **{"taa.history": 0.0, "taa.clamp": 0.05})["pixels"],
            self.arm("clamp2h0", **{"taa.history": 0.0, "taa.clamp": 2.0})["pixels"]),
            "the box width moved a frame that mixes no history, so taa.clamp reaches past "
            "the reprojection and the ratios above measure nothing")

    def test_a_weight_that_blends_quiets_the_frame_to_its_schedule_band(self):
        """Pinned at the corrected levels: 0.169 at 0.98, 0.282 at the shipped 0.85.

        Both bands moved by about a factor of five once the reprojection was anchored to the
        display slot, the other half of this file's fix
        (``test_the_reprojection_is_anchored_to_the_display_slot``). Before, against a
        ``taa.history`` 0.0 arm of 0.046711:

            ``taa.history`` 0.98            -> 0.037122 -> ratio 0.7947
            shipped defaults, 0.85          -> 0.041811 -> ratio 0.8951

        and no bar in this file could tell either from a frame with no history at all, because
        on the cherry the 0.0 and 0.98 arms differed on 0.21% of texels -- the inert-switch
        fingerprint the module docstring opens with. Now, against this build's 0.0 arm of
        0.044662:

            ``taa.history`` 0.5             -> 0.030900 -> ratio 0.6919
            ``taa.history`` 0.85 (shipped)  -> 0.012589 -> ratio 0.2819
            ``taa.history`` 0.98            -> 0.007544 -> ratio 0.1689

        The ceiling of each band is the inert blend: a weight forced to zero, a weight capped at
        ``1 / frames``, a lane that reprojects nowhere, a history cleared on every frame -- each
        lands back at 1.0, which is where the shipped arm read before the fix. The floor is the
        opposite failure, a history that never admits a fresh sample, and that measures 0.0001
        with the shear off (``test_a_still_sample_without_the_shear_settles_to_bytes``). At the
        shipped shear no correct accumulator can reach that floor, because the fresh sample is
        taken at a different point of the footprint every frame, so 0.05 is the floor for both
        bands here. Between them sits the schedule, ``w = min(taa.history, 1 - 1/frames)``,
        which keeps ``1 - taa.history`` of the resolved frame for good -- the reason the 0.85
        default reads 1.7 times the 0.98 arm rather than zero.

        The last assertion is the one no remembered level can fake, and it is what this case
        gained over the band it replaces: the ratio has to FALL as the weight RISES. The old
        build failed it -- 0.7947 against 0.55 times the 0.5-weight reading of 1.0739 -- because
        the shrink box was averaging space rather than time, so the weight could not reach the
        result.
        """
        raw = self.pair_changes(self.arm("history0", **{"taa.history": 0.0}))[2:]
        raw_mean = float(np.mean(raw))
        self.assertGreater(raw_mean, 0.0,
                           "the 0.0 weight arm is motionless, so the ratio below is a "
                           "division by nothing")

        def ratio(name, **over):
            mean = float(np.mean(self.pair_changes(self.arm(name, **over))[2:]))
            return mean, mean / raw_mean

        half_mean, half = ratio("history05", **{"taa.history": 0.5})
        shipped_mean, shipped = ratio("history098", **{"taa.history": 0.98})
        plain_mean, plain = ratio("plain")
        self.assertLess(shipped, 0.45,
                        "at shipped defaults a 0.98 history weight leaves %.4f of the texels "
                        "moving per frame against %.4f at a weight of 0.0 (ratio %.4f), so the "
                        "shipped arm moves as much as a frame with no history at all"
                        % (shipped_mean, raw_mean, shipped))
        self.assertGreater(shipped, 0.05,
                           "the 0.98 arm quieted to ratio %.4f (%.4f of texels per frame), "
                           "which is the shear-free settle level: the fresh sample has stopped "
                           "reaching the frame and a moving edge can never leave the history"
                           % (shipped, shipped_mean))
        self.assertLess(plain, 0.60,
                        "with no override at all the shipped frame moves %.4f of its texels "
                        "per frame against a weight of 0.0 at %.4f (ratio %.4f), which is what "
                        "a frame that keeps no history moves"
                        % (plain_mean, raw_mean, plain))
        self.assertGreater(plain, 0.05,
                           "the shipped default quieted to ratio %.4f (%.4f of texels per "
                           "frame), which is the never-admitting-a-fresh-sample level rather "
                           "than a blend at taa.history %s"
                           % (plain, plain_mean, self.state()["taa.history"]))
        self.assertLess(shipped, 0.55 * half,
                        "raising taa.history from 0.5 to 0.98 changed the frame's motion from "
                        "%.4f of texels per frame to %.4f (ratios %.4f and %.4f), so the "
                        "weight is not what reaches the picture"
                        % (half_mean, shipped_mean, half, shipped))
        self.assertLess(plain, half,
                        "the shipped 0.85 weight moves %.4f of its texels per frame, no quieter "
                        "than 0.5 at %.4f, so taa.history has stopped scaling the blend"
                        % (plain_mean, half_mean))

    def test_the_history_weight_quiets_the_frame_at_a_still_sample(self):
        """The same ratio at the same factor, with the shear out of the measurement.

        ``test_a_weight_that_blends_quiets_the_frame_to_its_schedule_band`` is a ratio of two
        numbers and only the numerator belongs to the temporal pass, which is why it moved with
        the light rig: at the shrink box it read 0.479 before the distance-weighted DFAO taps
        landed and 0.795 after, with the blended arm unmoved at 0.0347 to 0.0346 -- the
        denominator fell from 0.0725 to 0.0459 because the ambient share stopped dimming the sun
        as hard as the sky. A calmer scene therefore read as a blend that failed. This case
        measures the blend where the shear cannot widen or narrow anything.

        What that leaves is the schedule and the anchoring, and the anchoring is now the whole
        story: ``taa.jitter`` is a RADIUS, the shipped 1.0 translates the image by up to a
        texel between adjacent frames, and the sheared arm used to be worth 17 percent of its
        quieting to the matrix and 72 percent to the box (three reprojections of one frame
        agreeing at 0.0346, 0.0343 and 0.0403 while ``taa.clamp`` 1.0 reached 0.0241 and its
        0.05 floor 0.0414). With the box as slack and the read anchored to the display slot, at
        ``taa.jitter`` 0.0: 0.000003 of the texels move per frame at the 0.98 weight against
        0.030796 at 0.0 -- ratio 0.0001, against the 0.076 this case was written at. The motion
        left in the raw arm is neither the jitter (there is none) nor the lane: it is the AO
        lanes rotating with the frame index, which a frame that copies the current sample copies
        straight through and a frame that accumulates averages away. That reading is what
        ``test_a_still_sample_without_the_shear_settles_to_bytes`` pins; this case keeps the
        original bar, which it clears by three orders of magnitude.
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

    def test_a_still_sample_without_the_shear_settles_to_bytes(self):
        """The convergence claim at the amplitude where an anchored read must be exact.

        ``taa.jitter`` 0.0 is the case that separates an anchored accumulator from a merely
        quieter one. With no shear the ray, the un-jitter and the bilinear all reduce to the
        identity: the read lands on the same texel the previous frame wrote, with weights of
        exactly zero, so frame t + 1's history is frame t's stored value bit for bit and the
        only thing that can move the frame is a fresh sample that is itself unchanged. Measured
        over 14 frames at ``taa.history`` 0.98: 2 texels of 144000 move by more than 2 luma
        codes in the worst pair (0.000014 of the frame, and they sit on a silhouette where a
        float16 round trip is worth one code), against 4497 texels -- 0.031229 -- in the worst
        pair of the same arm at ``taa.history`` 0.0. On the cherry at 420x420 the matching pair
        is 0.00020 against 0.03614 of texels moving, a factor of 180
        (``cache/dev5/p6_table.py``, arms ``jitter0`` before and after).

        A frame that froze instead of converging would pass the ratio bar above and fail this
        one, which is why the raw arm is required to move: the AO lanes march per pixel, so a
        still camera at zero shear is not a still picture until the history averages it. The
        shipped shear keeps the frame moving by construction -- 0.007544 of texels per frame at
        the same 0.98 weight -- and that residual is the jitter doing its job rather than
        settling failing: each frame's fresh sample is taken at a different point of the
        footprint, so a displayed texel keeps moving by a fraction of an edge.
        """
        raw = self.pair_changes(self.arm("jitter0history0", **{
            "taa.history": 0.0, "taa.jitter": 0.0}))[2:]
        self.assertGreater(float(np.mean(raw)), 0.01,
                           "the shear-free arm at taa.history 0.0 is already motionless, so "
                           "no ratio of it can tell an accumulator from a frozen picture")
        arm = self.arm("jitter0history098", **{"taa.history": 0.98, "taa.jitter": 0.0})
        blended = self.pair_changes(arm)[2:]
        self.assertLess(float(np.max(blended)), 0.01 * float(np.mean(raw)),
                        "with no shear an anchored read has to be an identity, and the worst "
                        "pair of the accumulated arm still moves %.6f of its texels against a "
                        "raw arm mean of %.6f" % (float(np.max(blended)), float(np.mean(raw))))
        luma = arm["luma"]
        worst = max(int(np.count_nonzero(np.abs(luma[i] - luma[i - 1]) > 2.0))
                    for i in range(3, len(luma)))
        self.assertLessEqual(worst, 64,
                             "the worst pair of the shear-free accumulated arm moves %d texels "
                             "by more than 2 luma codes; the anchored read is an identity, so "
                             "the only thing that should move at all is a float16 round trip on "
                             "a silhouette" % worst)
        self.assertEqual(arm["holds"][-1] - arm["holds"][0], len(luma) - 1,
                         "the post stage's own sample counter did not advance one per read, so "
                         "the settle above was measured on a history that was not accumulating")
        dist = self.distance_to_own_average(arm)[-1]
        raw_dist = self.distance_to_own_average(self.arm("jitter0history0", **{
            "taa.history": 0.0, "taa.jitter": 0.0}))[-1]
        self.assertLess(dist, 0.25 * raw_dist,
                        "the shear-free accumulated frame sits %.4f luma from its own mean "
                        "against %.4f for a frame that never blends, so the history is not "
                        "reaching the picture" % (dist, raw_dist))

    def test_the_final_frame_fills_alpha_on_every_post_path(self):
        """The readback guard's own condition, pinned at the source of the write.

        ``ViewerRenderer`` treats a texel left at alpha 0 as a defect, and the post chain is the
        last thing to touch the target: the composite writes through, ``cs_taa`` stores the mixed
        history, and ``fs_tone`` is the only writer of the display target, through ``finalize``
        with the ``srgb_target`` rule. Both paths run on a sky texel as well as a lit one, so the
        arms here cover the sky (the ``arp_post_is_sky`` branch that skips the reprojection) and
        the temporal-off path where the tone pass reads the composite directly. Measured: alpha
        is 255 on every texel of every arm, first frame included.
        """
        for name, over in (("plain", {}), ("history0", {"taa.history": 0.0}),
                           ("jitter0", {"taa.jitter": 0.0}),
                           ("smaa", {"taa.enable": False, "smaa.threshold": 0.08}),
                           ("aa_off", {"taa.enable": False, "smaa.threshold": 1.0})):
            pixels = self.arm("alpha_" + name, **over)["pixels"]
            self.assertEqual(255, int(pixels[..., 3].min()),
                             "arm %s left a texel at alpha below 255 in the final frame" % name)
            self.assertEqual(255, int(pixels[..., 3].max()),
                             "arm %s wrote an alpha above 255, which the rgba8 target cannot "
                             "hold and the readback guard would read as a rounding artifact"
                             % name)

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
