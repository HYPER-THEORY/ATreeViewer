"""The TAA history lane: does the temporal pass actually get a previous frame?

Why this file exists. With ``taa.enable`` on -- a shipped default -- two renders of an
unchanged tier D cherry at 700x700 moved 17.0% of their texels by more than 2 luma codes,
flat, with the post stage's own sample counter running 32 -> 45 underneath. The same arm
after the fix moves 0.00% and ends byte-identical; ``test_a_still_sample_without_the_shear_settles_to_bytes``
holds that line. The reading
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

The third thing this file pins is what the audit that opened the lane could not: a still
camera's frame now STOPS. ``cs_taa`` keeps the schedule while the accumulation window is
filling and then hands a texel whose reprojection landed back on its own slot on untouched,
which is the only way a still view can produce a still image without a motion vector -- the
ceiling ``w = min(taa.history, 1 - 1/frames)`` left 1 - taa.history of every fresh jittered
sample in the frame forever, measured at 1.54 luma codes of residual at the shipped 0.85 and
1.40 at 0.98, unmoved by ``taa.clamp`` from 0.35 to 2.0. Getting there also needed the alpha
lane to mean coverage rather than the composite's alpha, which the shading pass leaves at 1.0
even where nothing was hit: a still camera at 1280x720 alternated 1.3% of its texels between
the shipped background and pure black with a period of exactly two frames, all of it on
alpha-tested leaf silhouettes, and that is the residue
``test_the_coverage_lane_counts_geometry_and_not_the_empty`` and
``test_the_settled_frame_is_still_a_picture_of_the_scene`` hold down in both directions. A
still frame is worthless as evidence if the picture is gone, and an earlier draft of the
coverage lane inverted exactly that.

Two tiers, split the way ``tests/test_advrender_determinism.py`` splits:

* host tier, no device, always runs -- the lane arithmetic, the wiring, and the reprojection
  round trip that decides whether a texel counts as still.
* ``ATREEVIEWER_FULL=1`` tier, gated in ``setUp`` -- pictures.

The picture cases measure relations between arms of one rig -- a byte comparison against an arm
that should agree, a ratio between a blending weight and a non-blending one, a distance to an
average -- and the levels those relations have to land on are pinned in bands, each band with the
failure mode named on both sides of it: the ceiling is a blend that reaches nothing and the floor
is a window that closed before it was full. The floors and ceilings were read off the same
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

#: The share of the frame a settled arm's one-time sky-coverage retirement may occupy in
#: any single pair. F1 (the dev7d ruling) hands the history on with ``a = 0`` wherever a
#: frozen frame's depth word says sky, so a settled still view is not byte-dead: each
#: silhouette-band texel the depth word retires changes once, on the read whose jitter
#: phase first puts its window in sky, and never again (the hand-on keeps the zero). The
#: pre-fix build this file was written against rewrote 7524-8456 texels -- 5.2-5.9% of
#: this rig's frame -- in EVERY settled pair; the rig's retirement burst measures 35-94
#: texels (0.02-0.07%) in one pair and 0 in the rest, and the 0.97 arm's trailing
#: retirement peaks at 339 (0.24%). One percent sits between the measured band and the
#: per-pair churn the contracts exist to forbid, and the per-texel count of one is the
#: hard half of the contract: nothing is rewritten at all.
COMMIT_BAND_SHARE = 0.01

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


def _orbit_view(eye, degrees):
    """The look-at-the-origin view from ``eye``, turned ``degrees`` about world z.

    Shared by the picture rig's ``_view_proj`` and the host tier's reprojection round
    trip, so the move the freeze has to survive is one spelling and not two.
    """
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
    return out, new_eye


def _window_span(history):
    """How many samples ``cs_taa`` waits for before it freezes a still texel.

    The host spelling of the shader's ``span`` -- the same expression
    ``PostStage.encode`` counts down, so a test can say "the window this weight wants"
    without reading it off a counter that a pin may have moved.
    """
    capped = min(float(history), 0.999)
    return max(arp_post.CONVERGENCE_FLOOR,
               int(np.floor(1.0 / max(1.0e-3, 1.0 - capped))) + 1)


def _view_proj(degrees):
    """The rig camera turned ``degrees`` about world z: a move, not a jump.

    Built here rather than through ``OrbitCamera`` because the case needs a delta it can
    state: this is 0.003 of a view matrix element, which post.py's own ``JUMP_VIEW_MAX``
    (0.05) calls a dolly.
    """
    _view, proj, eye = _channels()._STATE["cube_camera"]
    out, new_eye = _orbit_view(eye, degrees)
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

    # -- the freeze ---------------------------------------------------------

    def _still_band(self):
        """``ARP_TAA_STILL_TEXELS`` read off the shader, and the constants tied to it."""
        source = _text(POST_SHADER)
        match = re.search(r"const ARP_TAA_STILL_TEXELS: f32 = ([0-9.eE+-]+);", source)
        self.assertIsNotNone(match, "cs_taa's still-band constant is gone, so the freeze "
                                    "that lets a static view settle has no number")
        cap = re.search(r"const ARP_TAA_FRAMES_CAP: f32 = ([0-9.eE+-]+);", source)
        self.assertIsNotNone(cap, "the shader no longer spells post.py's frame cap, so the "
                                  "window the freeze waits for is two numbers")
        self.assertEqual(float(arp_post.FRAMES_CAP), float(cap.group(1)),
                         "post.py caps the countdown at %s while cs_taa caps its window at "
                         "%s: past the host cap the sample count stops and the freeze can "
                         "never arrive on schedule"
                         % (arp_post.FRAMES_CAP, cap.group(1)))
        body = _body(source, "fn cs_taa")
        flat = re.sub(r"\s+", " ", body)
        self.assertIn("max(%d.0, floor(1.0 / max(1.0e-3, 1.0 - min(par.taa_history, 0.999)))"
                      " + 1.0)" % arp_post.CONVERGENCE_FLOOR, flat,
                      "cs_taa's window is no longer the expression post.py counts down "
                      "(CONVERGENCE_FLOOR %d), so the frame that empties the countdown is "
                      "not the frame that freezes" % arp_post.CONVERGENCE_FLOOR)
        return float(match.group(1))

    def _travel(self, degrees, width=700, height=700, jitter=(0.37, -0.21)):
        """The texel distance ``cs_taa``'s round trip lands off its own slot, per texel.

        The host form of the arithmetic in ``arp_post_base_world`` plus the
        ``prev_view_proj`` multiply: this frame's SHEARED inverse against the previous
        frame's UNJITTERED product, both read back out of packed blocks so the float32
        rounding is the one the GPU sees. Both frames of a zero-degree move are the same
        camera, which is what makes the still reading a round trip and not a comparison.
        """
        _lanes, _view, proj = self._block(jitter=jitter)
        eye = (0.3, -1.2, 2.5)
        view, _eye = _orbit_view(eye, 0.0)
        prev_view, prev_eye = _orbit_view(eye, degrees)
        here = np.frombuffer(arp_abi.pack_camera(
            view, proj, eye, 3.0, width, height, jitter, 4, 0.1, 60.0, 0.02),
            np.float32)
        there = np.frombuffer(arp_abi.pack_camera(
            prev_view, proj, tuple(prev_eye), 3.0, width, height, (0.0, 0.0), 4,
            0.1, 60.0, 0.02), np.float32)
        inv = here[48:64].reshape(4, 4).T.astype(np.float32)
        prev = arp_post.unjittered_view_proj(there).reshape(4, 4).T
        jx, jy = np.float32(here[88]), np.float32(here[89])
        out = []
        for cx in range(3, width - 3, 53):
            for cy in range(3, height - 3, 47):
                for depth in (0.13, 0.5, 0.97):
                    centre = np.array([np.float32(cx) + np.float32(0.5) + jx,
                                       np.float32(cy) + np.float32(0.5) + jy,
                                       np.float32(depth), np.float32(1.0)], np.float32)
                    ndc = np.array([np.float32(2.0) * centre[0] / np.float32(width)
                                    - np.float32(1.0),
                                    np.float32(1.0) - np.float32(2.0) * centre[1]
                                    / np.float32(height),
                                    np.float32(depth), np.float32(1.0)], np.float32)
                    back = inv @ ndc
                    world = (back[:3] / back[3]).astype(np.float32)
                    home = (prev @ np.append(world, np.float32(1.0))).astype(np.float32)
                    u = home[0] / home[3] * np.float32(0.5) + np.float32(0.5)
                    v = np.float32(0.5) - home[1] / home[3] * np.float32(0.5)
                    land = np.array([u * np.float32(width), v * np.float32(height)],
                                    np.float32)
                    out.append(float(np.hypot(
                        land[0] - (cx + 0.5), land[1] - (cy + 0.5))))
        return np.asarray(out, np.float64)

    def test_a_still_camera_reprojects_onto_its_own_texel(self):
        """The freeze's condition, measured from the host side of the shader's maths.

        ``cs_taa`` hands a texel's history on untouched only when the reprojection lands
        back inside ``ARP_TAA_STILL_TEXELS`` of the slot it started in, so the number has
        to be (a) reachable by a still camera and (b) unreachable by an orbit. Both come
        out of the same round trip here, and the still half is the stronger claim: the
        frame's own shear is folded into ``inv_view_proj`` and added back by
        ``arp_post_base_world``, so it cancels, and what is left of a still camera's
        travel is float32 rounding in one matrix product and its inverse.

        Measured on this helper at 700x700 over 630 texels (every 53rd by every 47th, at
        window depths 0.13, 0.5 and 0.97) with the shear of the rig's own fixture,
        (0.37, -0.21) texels: the still camera round trips 0 to 0.000148 texels, median
        0.000042 -- rounding in one float32 matrix and its inverse, three hundred times
        inside the band. The 0.25 degree orbit that ``MOVE_AT`` performs medians 0.624
        texels with 1.75% of texels (those facing the rotation axis) still inside the band,
        and a two degree orbit medians 4.99 with none inside it.
        """
        band = self._still_band()
        self.assertLess(band, 0.25,
                        "the still band is wide enough that a sub-texel dolly counts as "
                        "settled, which is where a frozen history would start holding an "
                        "old view")
        still = self._travel(0.0)
        self.assertLess(float(still.max()), band,
                        "a still camera's reprojection travels %.6f texels at its worst, "
                        "outside the %.3f the freeze waits for, so no view ever settles"
                        % (float(still.max()), band))
        self.assertLess(float(np.median(still)), 1.0e-3,
                        "the still round trip is no longer rounding only (%.6f texels "
                        "median, %.6f worst): the shear is being cancelled twice, or not "
                        "at all" % (float(np.median(still)), float(still.max())))
        dolly = self._travel(0.25)
        self.assertGreater(float(np.median(dolly)), band,
                           "the median texel of a 0.25 degree orbit round trips inside the "
                           "still band (%.6f of %.3f), so the freeze would settle a moving "
                           "view onto the frame it started from"
                           % (float(np.median(dolly)), band))
        self.assertLess(float(np.mean(dolly < band)), 0.05,
                        "a 0.25 degree orbit leaves %.4f of the frame inside the still band, "
                        "so most of a moving picture is being frozen where it should be "
                        "blending" % float(np.mean(dolly < band)))
        orbit = self._travel(2.0)
        self.assertGreater(float(np.median(orbit)), 1.0,
                           "a two degree orbit round trips %.4f texels from its own slot, "
                           "which is not a move the temporal pass can be blamed for "
                           "holding" % float(np.median(orbit)))

    def test_the_coverage_lane_counts_geometry_and_not_the_empty(self):
        """The one line whose inversion turns the picture into its own background.

        ``cs_taa``'s alpha lane is the share of the window this slot was covered in, and
        ``fs_tone_bg`` mixes the shipped ramp UNDER the accumulated colour by that share.
        Both directions have to be spelled: ``arp_post_is_sky`` is the FAR plane, so a
        ``select`` that puts 1.0 on the sky arm hands the ramp to every leaf and the
        accumulation to every empty, and the frame goes quietly wrong -- byte-stable, which
        is the symptom the settle measurement is supposed to reward. An earlier draft of
        this lane had exactly that inversion, and the only reason it was caught is that the
        ``taa.history`` 0.0 arm stopped moving by a factor of nine, which no assertion in
        this file was written to notice. Hence the picture pins in
        ``test_a_still_view_freezes_only_when_its_window_is_full``.
        """
        source = _text(POST_SHADER)
        taa = _body(source, "fn cs_taa")
        self.assertIn("select(1.0, 0.0, arp_post_is_sky(window))", taa,
                      "the coverage lane is 1.0 on the sky: the history would accumulate "
                      "empties and the tone pass would paint the ramp over geometry")
        self.assertIn("let aw = covered * fresh;", taa,
                      "the fresh sample is no longer admitted in proportion to this "
                      "frame's coverage, so an empty sample averages its colour in")
        bg = _body(source, "fn fs_tone_bg")
        self.assertIn("mix(ramp, shown.rgb, clamp(shown.a, 0.0, 1.0))", bg,
                      "the ramp is back on top of the accumulated colour instead of under "
                      "it, which is the display slot arguing with the history slot")
        self.assertEqual(bg.count("return finalize("), bg.count("return "),
                         "the background entry point has a return that does not encode to "
                         "the display, so one of its branches bypasses srgb_target")
        for name in ("fn fs_tone", "fn fs_tone_bg"):
            entry = re.sub(r"//[^\n]*", "", _body(source, name))
            self.assertIn("arp_post_tone_body(frag)", entry,
                          "%s no longer shares the tone arithmetic with the other entry "
                          "point, so the two routes have become two curves" % name)
            self.assertIn("arp_post_ctl.srgb_target", entry,
                          "%s stopped passing the display rule to finalize" % name)
            self.assertNotIn("linear_to_srgb", entry,
                             "%s encodes the display itself, so the curve is applied twice "
                             "or the srgb_target rule is bypassed" % name)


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

    def arm(self, name, prev=None, move=False, spin=0.0, **over):
        """One rendered stack, cached for the whole module: ``name`` keys the cache.

        An arm is ``RUN_FRAMES`` reads, optionally with the caller's ``prev_view_proj``
        forced to a chosen spelling, with a single small camera move at ``MOVE_AT``, or
        with ``spin`` degrees of orbit added at EVERY read from the second one -- which is
        the only way this rig can ask for a view whose accumulation window never closes,
        since ``advrender/pipeline.py`` treats any ``camera_revision`` change as a history
        reset and a one-frame move therefore restarts from a single sample.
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
        needed = []
        for index in range(RUN_FRAMES):
            if move and index == MOVE_AT:
                view, proj, eye = _view_proj(0.25)
                renderer.set_camera(view, proj, eye)
            if spin and index:
                view, proj, eye = _view_proj(spin * index)
                renderer.set_camera(view, proj, eye)
            renderer.render()
            frames.append(np.array(renderer.read_pixels(refresh=True), np.uint8))
            block = (renderer.stats() or {}).get("arp") or {}
            held = set((value or {}).get("history_frames")
                       for value in (block.get("stages") or {}).values()
                       if isinstance(value, dict) and "history_frames" in value)
            holds.append(int(held.pop()) if len(held) == 1 else -1)
            needed.append(int(block.get("convergence_frames", -1)))
        renderer.dispose()
        out = {"pixels": np.stack(frames), "holds": holds, "needed": needed,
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
    def byte_pairs(arm):
        """Per-pair count of texels whose RGBA changed at all -- the settle floor.

        ``pair_changes`` measures luma by more than two codes, which is the right unit for
        "is the picture flickering" and the wrong one for "did anything move": a coverage
        lane still filling changes a stored alpha every frame long after the colour has
        stopped, and a still view that is not settling has to be visible in both.
        """
        px = arm["pixels"]
        return [int(np.count_nonzero(np.any(px[i] != px[i - 1], axis=-1)))
                for i in range(1, len(px))]

    @staticmethod
    def rewrite_counts(arm, first=1, last=None):
        """Per-texel count of how many of the arm's read pairs changed that texel.

        The dev7d ruling's F1 retires the frozen coverage of every texel the depth
        plane calls sky at some frozen frame, one time per texel: the hand-on keeps
        the zero, so a retired texel's picture never changes again. What that leaves
        in a settled arm is not a rewrite (the pre-fix defect this file exists for
        was the whole frame being re-blended every pair) but a bounded population of
        one-time retirements. This measure counts each texel's changes separately so
        the contracts can demand exactly that shape: nothing rewritten, and what
        does change confined to the band the depth word retires.
        """
        px = arm["pixels"]
        end = len(px) if last is None else last
        counts = np.zeros(px.shape[1:3], np.int32)
        for index in range(first, end):
            counts += np.any(px[index] != px[index - 1], axis=-1)
        return counts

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

        The comparison runs at ``taa.history`` 0.98 and not at the shipped 0.85, because a
        frozen texel is copied from its own slot and never multiplies anything: on a settled
        arm the three spellings agree for the wrong reason. At 0.98 the window (51 samples)
        outlasts the arm (45), so every read reprojects, and the case below checks that it
        actually did -- the arm has to move on at least 3000 texels per pair, which is what a
        live reprojection of a jittered raster looks like.
        """
        over = {"taa.history": 0.98}
        plain = self.arm("lane_plain98", **over)["pixels"]
        reversed_lane = self.arm("lane_reversed98", prev=REVERSED, **over)["pixels"]
        correct_lane = self.arm("lane_correct98", prev=CORRECT, **over)["pixels"]
        self.assertGreater(min(self.byte_pairs(self.arm("lane_plain98", **over))), 3000,
                           "the arm these three are compared on is nearly motionless, so "
                           "the byte equality below is the freeze and not the reprojection")
        for name, other in (("view @ proj", reversed_lane), ("proj @ view", correct_lane)):
            self.assertTrue(np.array_equal(plain, other),
                            "a caller that hands %s still decides the picture: the stage's "
                            "record is not reaching the pass (%d texels differ)"
                            % (name, int(np.count_nonzero(
                                np.any(plain != other, axis=3)))))

    def test_the_history_weight_is_a_live_switch(self):
        """The inert-switch fingerprint that says whether history is being read at all.

        ``taa.history`` 0.0 makes the blend a straight copy of the current frame, so the two
        arms can only agree if nothing is blending. Measured on this rig: 4.17% of texels and
        0.51 luma mean apart at the last read. Measured on the shipped renderer with the
        broken lane: 0.21% and 0.06 luma, which is the same picture twice. The gap between the
        two arms is wider than the frozen arm's distance to either, which is the point -- the
        switch changes the frame, and the change is the accumulation, not the schedule.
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
        now, every arm at ``taa.history`` 0.98 over the same ``pairs[2:]`` window, against the
        ``taa.history`` 0.0 arm of 0.044662 -- the same arms, after cs_taa stopped injecting
        the black of an empty sample into every edge:

            ``taa.clamp`` 0.05 (published floor) -> ratio 0.0096
            ``taa.clamp`` 0.35 (shipped)         -> ratio 0.0069
            ``taa.clamp`` 2.0 (top of the range)  -> ratio 0.0052

        Flat, and falling very slightly, which is the direction a guard that binds less should
        move: what the residual is made of is the few texels where the reprojection lands off
        its own slot, and every clamp pulls the stored colour onto a box face that changes with
        the frame's phase, so a wider box is a box that moves the value less. The published
        range spans 0.0045 of ratio where the shrink form spanned 0.320, and the shipped rung
        is 0.0069 where it read 0.795. Two assertions keep the flatness from being an ignored
        parameter: the end rungs are different pictures (0.14% of texels by more than 2 luma
        codes, 2187 texels at any byte), so ``taa.clamp`` does reach the pass, and an arm that
        mixes no history is still byte-identical across box widths, which is the identity the
        denominator above depends on.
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
        self.assertLess(abs(spread), 0.05,
                        "widening the slack from the published floor to the top of the range "
                        "moved the quieting ratio by %.4f, which is more than the whole "
                        "residual: taa.clamp is deciding the blend rather than trimming a "
                        "guard (the shrink form spanned 0.320)" % spread)
        self.assertLess(ratio["top"], ratio["shipped"],
                        "the widest box the parameter accepts quiets no MORE than the shipped "
                        "one (%.4f against %.4f), so the box is being scaled toward its centre "
                        "again and a wide slack is cutting the history back to the local mean"
                        % (ratio["top"], ratio["shipped"]))
        tight_px = self.arm("clamp005h098", **{
            "taa.history": 0.98, "taa.clamp": 0.05})["pixels"][-1]
        top_px = self.arm("clamp2h098", **{"taa.history": 0.98, "taa.clamp": 2.0})["pixels"][-1]
        gap = np.abs(_luma(tight_px) - _luma(top_px))
        self.assertGreater(float(np.count_nonzero(gap > 2.0)) / gap.size, 1.0e-4,
                           "the two end rungs of taa.clamp are the same picture, so the "
                           "flatness above is an ignored parameter and not a guard that "
                           "barely binds")
        self.assertGreater(int(np.count_nonzero(np.any(tight_px != top_px, axis=-1))), 500,
                           "the end rungs differ on so few bytes that the ratio band above "
                           "is measuring one texel rather than a guard")
        self.assertTrue(np.array_equal(
            self.arm("clamp005h0", **{"taa.history": 0.0, "taa.clamp": 0.05})["pixels"],
            self.arm("clamp2h0", **{"taa.history": 0.0, "taa.clamp": 2.0})["pixels"]),
            "the box width moved a frame that mixes no history, so taa.clamp reaches past "
            "the reprojection and the ratios above measure nothing")

    # -- the freeze ---------------------------------------------------------

    def test_a_still_view_freezes_only_when_its_window_is_full(self):
        """The new half of the blend rule: the window closes, and then the texel stops.

        ``cs_taa`` hands a texel's history on untouched once ``frames`` reaches the same
        ``max(CONVERGENCE_FLOOR, floor(1 / (1 - taa.history)) + 1)`` the host counts down,
        provided its reprojection landed back on its own slot. Three arms of one rig say
        the gate is the window and not the weight and not the freeze on sight:

        * ``taa.history`` 0.96 wants 26 samples and the arm runs 32 to 45: no texel is
          rewritten in any of the 13 pairs, and the only changes at all are the dev7e
          sky-coverage retirement (F1: a frozen frame whose depth word says sky hands
          the history on with ``a = 0``, so each silhouette-band texel the depth
          retires changes once, here a 94-texel burst in one pair and 2 stragglers in
          another, against 7524 to 8456 texels -- 5.2-5.9% of the frame -- rewritten in
          EVERY pair on the build this case was written against).
        * ``taa.history`` 0.97 wants 34: the pair ending at the read that reaches 34 is
          the last one that moves at full weight, and everything after it carries only
          the retirement -- no texel twice, no pair above the band budget. The closing
          pair moves because the window-closing read is the freeze's first frame, and
          the freeze retires the coverage of every texel its depth word calls sky on
          it; the pairs after it hand the same (rgb, 0) on and only the band texels
          whose phase first turns sky there still move, one time each.
        * ``taa.history`` 0.98 wants 51, which a 14 read arm never reaches: all 12 pairs
          move, by 3214 to 4217 texels -- the schedule, undisturbed.

        The counter is the same in all three arms, so this is not "the countdown hit zero
        so the stage stopped": it is the window. ``taa.history`` 0.0 is the fourth arm and
        it is exempt by construction, and it moves more than any of them (0.0412 to 0.0511
        of texels per pair by more than 2 luma codes).
        """
        for name, over in (("freeze096", {"taa.history": 0.96}),
                           ("freeze05", {"taa.history": 0.5})):
            arm = self.arm(name, **over)
            span = _window_span(over["taa.history"])
            self.assertLess(span, arm["holds"][0],
                            "arm %s wants %d samples and the arm starts at %d, so it "
                            "should have frozen before its first read" % (name, span,
                                                                          arm["holds"][0]))
            moved = self.byte_pairs(arm)
            counts = self.rewrite_counts(arm)
            self.assertLessEqual(int(counts.max()), 1,
                                 "a still view at taa.history %s had a texel rewritten "
                                 "%d times across reads %d-%d: the settled frame is "
                                 "still being edited, not handed on"
                                 % (over["taa.history"], int(counts.max()),
                                    arm["holds"][0], arm["holds"][-1]))
            self.assertLess(max(moved), COMMIT_BAND_SHARE * counts.size,
                            "a still view at taa.history %s moved %d texels between two "
                            "reads (%d samples in the window): past the one-time "
                            "sky-coverage retirement (%.2f of the frame budgeted) that "
                            "is the fresh sample still reaching a frozen frame"
                            % (over["taa.history"], max(moved), arm["holds"][-1],
                               COMMIT_BAND_SHARE))
            self.assertEqual(0, arm["needed"][-1],
                             "the countdown never reached zero in a frozen arm")
        edge = self.arm("freeze097", **{"taa.history": 0.97})
        span = _window_span(0.97)
        frozen_from = None
        for index, held in enumerate(edge["holds"]):
            if held >= span:
                frozen_from = index
                break
        self.assertIsNotNone(frozen_from,
                             "the 0.97 arm never reached its %d-sample window, so the "
                             "arms above froze on something else" % span)
        self.assertGreaterEqual(frozen_from, 2,
                                "the 0.97 arm reached its window by its second read, so "
                                "there is no open-window pair left to compare against and "
                                "the gate above is not being measured")
        moved = self.byte_pairs(edge)
        # ``moved[i]`` is the pair that ENDS at read i + 1, and the read the window
        # closes on is the freeze's first frame -- the read where the dev7e sky-coverage
        # retirement lands -- so the pair ending at ``frozen_from`` is the last one that
        # moves at full weight; the pairs after it carry only the retirement, which is
        # one change per texel and bounded by the band.
        last_live = frozen_from
        counts = self.rewrite_counts(edge, first=last_live + 1)
        self.assertLessEqual(int(counts.max()), 1,
                             "the 0.97 arm had a texel rewritten %d times after its "
                             "window closed at %d samples: the freeze is re-editing "
                             "the frame"
                             % (int(counts.max()), edge["holds"][frozen_from]))
        self.assertTrue(all(moved[index] < COMMIT_BAND_SHARE * counts.size
                            for index in range(last_live + 1, len(moved))),
                        "the 0.97 arm moved more than the sky-coverage retirement band "
                        "(%.2f of the frame) in a pair past its window of %d"
                        % (COMMIT_BAND_SHARE, span))
        self.assertTrue(all(moved[index] > 0 for index in range(last_live)),
                        "the 0.97 arm was motionless while its window (%d) was still "
                        "filling, so the freeze is not what stopped it and the ordering "
                        "above means nothing" % span)
        wide = self.arm("history098", **{"taa.history": 0.98})
        self.assertGreater(_window_span(0.98), wide["holds"][-1],
                           "the 0.98 arm now reaches its window, so this comparison is "
                           "no longer an open-window arm")
        self.assertGreater(max(self.byte_pairs(wide)), 0,
                           "an arm whose window is still open froze anyway, so the fresh "
                           "sample has stopped reaching the history at any weight")
        raw = self.pair_changes(self.arm("history0", **{"taa.history": 0.0}))[1:]
        self.assertGreater(float(np.mean(raw)), 0.02,
                           "the exempt arm (taa.history 0.0) no longer moves (%.5f of "
                           "texels per pair), so the freeze is swallowing the arm that "
                           "asks for a frame that is always fresh" % float(np.mean(raw)))

    def test_a_moving_view_never_freezes_onto_the_old_pose(self):
        """The risk the freeze adds, pinned: a settled texel holding a stale view.

        Two arms that move. The first is the rig's one 0.25 degree orbit at ``MOVE_AT``:
        the pair the move itself is differs at full weight (51388 texels, 0.0244 of the
        frame by more than 2 luma codes), and no other pair carries anything but the
        dev7e sky-coverage retirement (F1) -- a 35-texel burst and its stragglers before
        the move, 4 to 16 texels after it, each texel changed at most once per segment,
        against 7524 to 8456 texels per pair of rewrite on the build this case was
        written against. The camera revision clears the history and the readback then
        refills the whole window before the picture is asked for, so the new pose
        reaches the frame and the freeze re-arms on it -- which is the only way both
        halves of "it settled" can be true.

        The second moves at every read, half a degree at a time, and keeps answering: all
        twelve pairs differ (0.0240 to 0.0314 of texels per pair), its own counter is pinned
        at 32 by the per-read clear, and the settled still frame of the same rig is not the
        moving frame on 76% of its texels. A freeze keyed on anything weaker than the
        reprojection landing on its own slot -- on the countdown, say -- turns this arm into
        the still one.
        """
        arm = self.arm("move", move=True)
        moved = self.byte_pairs(arm)
        moving = [index for index, count in enumerate(moved) if count > 0]
        self.assertIn(MOVE_AT - 1, moving,
                      "a single camera move produced %s of moving read pairs and the "
                      "move itself (%d) is not one of them"
                      % (moving, MOVE_AT - 1))
        counts = self.rewrite_counts(arm, first=1, last=MOVE_AT - 1)
        self.assertLessEqual(int(counts.max()), 1,
                             "a moving view's pre-move segment had a texel rewritten %d "
                             "times across reads 1-%d: the freeze is re-editing the "
                             "frame around the move, not handing it on"
                             % (int(counts.max()), MOVE_AT - 1))
        # Post-move the orbit itself arrives (the full-weight pair, plus the edge
        # texels the new pose recolours on the pair after it), and on top of that the
        # retirement runs: the settled tail after the arrival carries it, and there a
        # texel changes at most once -- the hand-on keeps the zero.
        counts = self.rewrite_counts(arm, first=len(arm["pixels"]) - 6)
        self.assertLessEqual(int(counts.max()), 1,
                             "a moving view's settled tail had a texel rewritten %d "
                             "times across its last 6 reads: the freeze is re-editing "
                             "the frame, not handing it on" % int(counts.max()))
        self.assertTrue(all(moved[index] < COMMIT_BAND_SHARE * counts.size
                            for index in range(1, len(moved))
                            if index != MOVE_AT - 1),
                        "a moving view's non-move pair moved more than the "
                        "sky-coverage retirement band (%.2f of the frame budget): "
                        "pairs %s" % (COMMIT_BAND_SHARE, moving))
        self.assertEqual([index for index, count in enumerate(moved)
                          if count >= COMMIT_BAND_SHARE * counts.size],
                         [MOVE_AT - 1],
                         "a single camera move produced %s of full-weight moving read "
                         "pairs instead of the one pair the move itself is"
                         % [index for index, count in enumerate(moved)
                            if count >= COMMIT_BAND_SHARE * counts.size])
        pixels = arm["pixels"]
        self.assertFalse(np.array_equal(pixels[-1], pixels[MOVE_AT - 1]),
                         "the frame after a 0.25 degree orbit is the frame before it: the "
                         "history froze the old pose over the new one")
        gap = np.abs(arm["luma"][MOVE_AT] - arm["luma"][MOVE_AT - 1])
        self.assertGreater(float(np.count_nonzero(gap > 2.0)) / gap.size, 1.0e-3,
                           "the orbit reached the renderer but not the picture (%.4f of "
                           "texels moved by more than 2 luma codes)"
                           % float(np.count_nonzero(gap > 2.0) / gap.size))
        spin = self.arm("spin05", spin=0.5)
        pairs = self.pair_changes(spin)[1:]
        self.assertGreater(min(pairs), 0.005,
                           "a view that orbits every read quieted to %.5f of its texels per "
                           "pair, which is a still frame" % min(pairs))
        self.assertGreater(min(self.byte_pairs(spin)), 1000,
                           "an orbiting arm has a pair where only %d texels moved, which is "
                           "a frame that mostly held still while the camera did not"
                           % min(self.byte_pairs(spin)))
        self.assertEqual(1, len(set(spin["holds"])),
                         "the orbiting arm's sample counter moved, so the history is not "
                         "being cleared per read and the comparison above is not a moving "
                         "view")
        still = self.arm("plain")["pixels"][-1]
        d = np.abs(_luma(still) - _luma(spin["pixels"][-1]))
        self.assertGreater(float(np.count_nonzero(d > 2.0)) / d.size, 0.3,
                           "the settled still frame and the last frame of an orbiting arm "
                           "agree on %.4f of texels, so one of them is not showing its own "
                           "camera" % (1.0 - float(np.count_nonzero(d > 2.0)) / d.size))

    def test_the_settled_frame_is_still_a_picture_of_the_scene(self):
        """The failure mode a byte-still frame hides: settling onto the background.

        The coverage lane the freeze trusts is one ``select`` with two arms, and the wrong
        order makes a still camera perfectly, quietly wrong -- every slot reads as empty, the
        ramp paints over the geometry, and the settle measurement this file exists for comes
        out at zero. So the frozen frame is compared against the frame the same rig draws
        with the temporal pass off: 0.275 luma mean apart, 3.2% of texels by more than 2
        codes, and the same share of the frame within 2 codes of its own corner colour
        (0.039 both arms). The ceiling is the picture being thrown away, the floor is the
        temporal pass not having reached it at all, and both are byte claims on the last
        frame of two arms, not on a counter.
        """
        settled = self.arm("plain")["pixels"][-1]
        spatial = self.arm("taa_off", **{"taa.enable": False})["pixels"][-1]
        self.assertTrue(np.array_equal(settled[0, 0], spatial[0, 0])
                        and np.array_equal(settled[-1, -1], spatial[-1, -1]),
                        "the empty corners of the settled frame disagree with the spatial "
                        "arm, so the coverage lane and the background disagree about which "
                        "texels the ramp owns")

        def sky_share(px):
            corner = px[0, 0][:3].astype(np.int32)
            return float(np.mean(np.all(np.abs(px[..., :3].astype(np.int32) - corner) <= 2,
                                        axis=-1)))

        self.assertLess(abs(sky_share(settled) - sky_share(spatial)), 0.02,
                        "the settled frame is %.4f background and the spatial frame is "
                        "%.4f, so the accumulation lost the geometry along with the motion"
                        % (sky_share(settled), sky_share(spatial)))
        self.assertLess(sky_share(settled), 0.9,
                        "almost the whole settled frame is the corner colour: nothing is "
                        "being drawn on top of the background")
        d = np.abs(_luma(settled) - _luma(spatial))
        self.assertLess(float(d.mean()), 2.0,
                        "the settled frame is %.3f luma from the spatial frame of the same "
                        "camera, which is a different picture and not a still one"
                        % float(d.mean()))
        self.assertGreater(float(np.count_nonzero(d > 2.0)) / d.size, 1.0e-3,
                           "the settled frame is the spatial frame everywhere, so the "
                           "temporal pass is not reaching the display at all")
        self.assertGreater(len(np.unique(np.round(_luma(settled)))), 64,
                           "the settled frame has %d distinct luma codes, which is a flat "
                           "fill" % len(np.unique(np.round(_luma(settled)))))

    def test_the_countdown_zero_agrees_with_the_frame_at_shipped_history(self):
        """What ``convergence_frames`` reaching zero is allowed to be read as.

        Two claims, and the rig can say whether they agree. The countdown is a schedule:
        ``PostStage.frames_to_convergence`` counts samples against a target, and the target
        ``renderer.ARP_CONVERGENCE_FRAMES`` pins here is 32. The freeze runs on the
        ``taa.history`` window, which is 8 at the shipped 0.85 and 51 at 0.98. So at the
        shipped weight the two agree and this case asserts the agreement -- the counter
        reads 0 and no texel is rewritten in any pair, with the dev7e sky-coverage
        retirement (F1) the only changes left: a 35-texel burst in one pair, 0.02% of the
        frame, one change per texel, against the 1.37 to 3.32 LSB moving under the counter
        that the pre-fix audit read.

        At 0.98 they do NOT agree, and the case pins that too: the countdown reads 0 from the
        first read while all twelve pairs still move. A controller that screenshots on
        ``convergence_frames == 0`` believes it is looking at a settled frame; at 0.98 it is
        looking at 45 samples of a 51 sample window. That gap belongs to the pin, and it is
        what the ``accumulating`` lane next to the countdown is for.
        """
        plain = self.arm("plain")
        self.assertEqual(0, plain["needed"][-1],
                         "the countdown never reached zero at the shipped weight, so the "
                         "agreement below is not an agreement about anything")
        moved = self.byte_pairs(plain)
        counts = self.rewrite_counts(plain)
        self.assertLessEqual(int(counts.max()), 1,
                             "the countdown reads 0 while a texel is rewritten %d "
                             "times: reaching zero is being reported as having "
                             "settled, which is the claim the audit could not make"
                             % int(counts.max()))
        self.assertLess(max(moved), COMMIT_BAND_SHARE * counts.size,
                        "the countdown reads 0 while %d texels move in a pair (budget "
                        "%.2f of the frame): past the one-time sky-coverage retirement "
                        "that is the fresh sample still reaching a frozen frame"
                        % (max(moved), COMMIT_BAND_SHARE))
        wide = self.arm("history098", **{"taa.history": 0.98})
        self.assertEqual(0, wide["needed"][-1],
                         "the pinned target no longer empties inside a 14 read arm, so the "
                         "disagreement below has moved")
        self.assertGreater(max(self.byte_pairs(wide)), 0,
                           "the 0.98 arm is now motionless, so the countdown and the frame "
                           "agree everywhere and this case has nothing left to warn about")

    # -- the schedule -------------------------------------------------------

    def test_a_weight_that_blends_quiets_the_frame_to_its_schedule_band(self):
        """The schedule on the one arm the freeze has not taken: ratio 0.0069, and falling.

        Before the freeze this case read a ladder of three weights against a
        ``taa.history`` 0.0 arm of 0.044662 -- 0.6919 at 0.5, 0.2819 at the shipped 0.85,
        0.1689 at 0.98 -- and it refused any reading under 0.05, because quieter than that
        meant a history that never admitted a fresh sample. That floor was measuring the
        defect this file now fixes: most of the 0.0075 at 0.98 was the edge flicker
        ``cs_taa``'s coverage lane exists to stop, and the shipped arm reads exactly 0.0 now
        (``test_a_still_view_freezes_only_when_its_window_is_full``).

        What is left to pin is the arm the freeze has not taken, where the schedule is the
        only thing running: ``taa.history`` 0.98 wants 51 samples and this arm counts 32 to
        45, so every read admits a fresh jittered sample. Against the same 0.0 arm of 0.044662
        it reads 0.000310 of texels per pair by more than 2 luma codes -- ratio 0.0069, where
        the build with the reversed matrix read 0.7947 and the anchored-but-unfrozen build
        read 0.1689. The two bars are that number's two failure modes: 0.45 above is a blend
        that reaches nothing, and zero is a window that closed on an arm that is still
        filling -- which on a still view is now the CORRECT answer, so it has to be caught on
        the one arm where it is not.

        The last two assertions are what an averaging pass owes that a frozen frame cannot
        fake. Distance to the frame's own running mean keeps falling while the window fills
        (0.0309, 0.0295, 0.0282, 0.0267, 0.0248 luma over the last five reads, against 0.52
        for the arm that never blends and does not fall). It is the one measure here that a
        still camera cannot pass by standing still.
        """
        raw = self.pair_changes(self.arm("history0", **{"taa.history": 0.0}))[2:]
        raw_mean = float(np.mean(raw))
        self.assertGreater(raw_mean, 0.02,
                           "the 0.0 weight arm moves %.5f of its texels per frame, which is "
                           "no control for anything: the shear is not reaching the picture"
                           % raw_mean)
        self.assertLess(raw_mean, 0.08,
                        "the arm that mixes no history moves %.5f of its texels per frame, "
                        "which is past the band the shipped shear was measured at (0.0447) "
                        "and makes every ratio below a fraction of a changing scene"
                        % raw_mean)
        arm = self.arm("history098", **{"taa.history": 0.98})
        blended = float(np.mean(self.pair_changes(arm)[2:]))
        ratio = blended / raw_mean
        self.assertGreater(ratio, 0.0,
                           "an arm that wants %d samples and only gets %d quieted to exactly "
                           "nothing: the freeze is not waiting for the window, it is refusing "
                           "the fresh sample at any weight"
                           % (_window_span(0.98), arm["holds"][-1]))
        self.assertLess(ratio, 0.45,
                        "at a 0.98 history weight an open window still leaves %.5f of the "
                        "texels moving per frame against %.5f at a weight of 0.0 (ratio %.4f): "
                        "the accumulator is not averaging, and this is where the reversed "
                        "matrix sat (0.7947)" % (blended, raw_mean, ratio))
        dist = self.distance_to_own_average(arm)
        raw_dist = self.distance_to_own_average(
            self.arm("history0", **{"taa.history": 0.0}))
        self.assertLess(dist[-1], 0.25 * raw_dist[-1],
                        "the 0.98 frame sits %.4f luma from its own running mean against "
                        "%.4f for a frame that never blends, so the history is not reaching "
                        "the picture" % (dist[-1], raw_dist[-1]))
        self.assertLess(dist[-1], dist[-5],
                        "the open-window arm is no closer to its own average at read %d "
                        "(%.4f) than at read %d (%.4f), so the window is filling without "
                        "the picture converging"
                        % (len(dist) - 1, dist[-1], len(dist) - 5, dist[-5]))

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
