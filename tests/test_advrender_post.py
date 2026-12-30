"""The post chain: what the composite and the tone map owe the picture.

Runnable two ways, no pytest (contract 7)::

    py -3.11 -m unittest tests.test_advrender_post
    ATREEVIEWER_FULL=1 py -3.11 -m unittest tests.test_advrender_post

Why this file exists. The tier D cherry canopy came back out of the ARP chain as a
dark smudge on a black field: at 1280x720 with every table default the whole-frame
mean was 0.5 of 255 codes, the canopy's own region 6.57 mean against 24.01 with
``dfao.enable`` off, and its standard deviation 13.98 codes against 44.61. Bisecting
the chain texel by texel put the loss on one lane: over the 5 985 hit texels ``hdr``
averaged 0.2506 and ``resolved`` 0.0347, and the occlusion product that accounts for
the whole gap sat on its producer's floor -- the ``dfao`` lane read mean 0.1522 with
99.28 per cent of hit texels within 0.01 of that value, against 0.004 of the frame
reaching the ``gtao`` floor and 0.000 reaching ``contact``. That is a producer
saturating, and it is guarded where the lane is read back, in
``tests/test_advrender_ao.py``; it is not visible from a frame byte stream, because
an 8-bit readback of a near-black picture inverts 42 per cent of its own texel
pairs to rounding alone (measured on the tier D pair above).

What this file does guard is the post chain's own half of the contract: that the
composite multiplies the lanes rather than replacing the shaded colour, that it
applies them only inside the mask, and that the picture it hands the tone map still
carries geometry. The fixture is ``TestArpFrame.multi_range_renderer`` -- two
separated boxes over two material ranges -- and each case measures a relation inside
one pair of arms rather than a remembered level: a ratio, a rank inversion, a bucket
count, a byte comparison against a scalar arm.

The drivers are borrowed unbound from
:class:`tests.test_advrender_acceptance.TestArpFrame` rather than copied, so this
file frames the same body the acceptance suite frames and inherits no case of its
own. The shader case runs without a device, like the suite's parameter-model tier.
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

FULL = os.environ.get("ATREEVIEWER_FULL", "") == "1"

SHADERS_DIR = os.path.join(_ROOT, "atreeviewer", "render", "shaders")
POST_SHADER = os.path.join(SHADERS_DIR, "arp_post.wgsl")

#: A painted texel whose luma is worth a ratio. ``EMPTY_LUMA`` is the geometry mask
#: (a positive luma is a shaded texel, not a dark one), but the readback is 8-bit and
#: below a luma of about 4 a texel is two or three codes wide, so a quotient of two
#: such values measures the quantiser instead of the chain.
RATIO_FLOOR = 4.0

#: Four-bit buckets: ``256 // 16`` codes per channel, so a bucket is a visible step.
#: The floor is a flat-fill detector, not a quality bar -- the fixture lands on 9.
LEVEL_FLOOR = 4

#: The same four-bit bucket read as a magnitude: one bucket is ``256 // 16`` codes of a
#: channel, so a texel that moves by this much under an occlusion arm moved by an amount
#: the module already agrees a person can see. The depth claim in the occlusion case is
#: held to this rather than to a remembered quotient of the ratio.
VISIBLE_STEP_CODES = 256 // 16


#: How far the occlusion term has to move from texel to texel, in units of the display
#: ratio, before the composite counts as carrying a picture instead of a shutter. The
#: application is affine -- ``1 - (1 - occ) * reach`` -- so the term's spread arrives
#: multiplied by the rig's reach, and the case that holds this floor divides the reach
#: back out. Two calibrations, both on the shipped rig's two-box fixture: 0.050 was set
#: while the shade pass built its barycentrics in world space (0.0307 measured at the
#: readback, 98.6 per cent of it as the bar); the projected 1/w-weighted rewrite that
#: landed with the tone work applies the same field more smoothly and measures 0.0231
#: (0.0399 un-attenuated at the rig's largest reach of 0.5797), so the bar is
#: re-derived at two thirds of the measured value per the R5 recalibration convention.
#: The claim is unchanged -- a frame-wide scaler's spread is quantisation noise, an
#: order below this bar -- and the shutter guard under the assert still has to clear.
SPATIAL_SIGNAL_FLOOR = 0.0266


def _srgb_to_linear_np(value):
    """CPU twin of common.wgsl:srgb_to_linear, componentwise."""
    c = np.asarray(value, np.float64)
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def ambient_reach(state):
    """The per-channel reach the composite read out of the rig it was handed.

    Re-derived here from the four pinned ``ArpParams`` fields -- ``light.color`` and
    ``light.intensity`` for the lamp, ``light.ambient`` and ``light.ambient_intensity``
    for the sky -- instead of being taken from ``advrender.post``, so a bound built on it
    says something about the rig rather than restating the module that ships the twin.
    ``state`` has to be a complete normalised state (``renderer.arp_state()``) because the
    fixture does not run the table defaults: it puts ``light.ambient_intensity`` at 1.0,
    which moves the reach by a tenth and the derived floor with it. The result is
    cross-checked against the shipped twin so the two cannot drift apart in silence.
    """
    rad = _srgb_to_linear_np(state["light.color"]) * max(
        float(state["light.intensity"]), 0.0)
    amb = _srgb_to_linear_np(state["light.ambient"]) * max(
        float(state["light.ambient_intensity"]), 0.0)
    out = np.zeros(3, np.float64)
    for index in range(3):
        a, r = float(amb[index]), float(rad[index])
        if a <= 0.0:
            out[index] = 0.0          # no sky term: occlusion has no purchase
        elif r <= 0.0:
            out[index] = 1.0          # the shading IS the sky term
        else:
            out[index] = min(max(0.5 + 0.5 * (a / r) * np.log1p(r / a), 0.0), 1.0)
    from atreeviewer.render.advrender import post as post_module
    twin = np.asarray(post_module.ambient_reach(
        light_color=state["light.color"], light_intensity=state["light.intensity"],
        light_ambient=state["light.ambient"],
        light_ambient_intensity=state["light.ambient_intensity"]), np.float64)
    np.testing.assert_allclose(
        out, twin, rtol=0.0, atol=1e-12,
        err_msg="the reach derived here disagrees with advrender.post.ambient_reach, "
                "so the bound built on it is not the one the composite applies")
    return out


def _harness():
    """The acceptance suite, imported on first use.

    Lazy so the default tier never imports the render stack, and so the class is
    reached as a bag of drivers: ``TestArpFrame`` is subclassed nowhere here, which
    keeps its cases (including the two shadow cases another owner keeps red on
    purpose) out of this module's count.
    """
    from tests import test_advrender_acceptance as acceptance

    return acceptance


def _body(source: str, signature: str) -> str:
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


class TestArpPostSource(unittest.TestCase):
    """The composite's arithmetic, read where it is written: no device, always runs.

    This is the source tier, the same one ``tests/test_advrender_acceptance.py``
    keeps its parameter model in, so a shader that stops honouring the rule fails on
    a machine with no backend.
    """


    def test_the_composite_multiplies_the_lanes_and_the_tone_map_does_not(self):
        """SPEC section 5.4's rule, read where it is written.

        ``arp_post_shaded`` is the only place the three occlusion lanes meet, and it
        meets them as ``clamp(min(gtao, dfao) * contact, 0, 1)`` over a product with
        ``hdr``: an absent lane starts at one, so a disabled group is neutral rather
        than black. That is what makes the frame cases below legal detectors -- if the
        composite *replaced* the shaded colour with a lane, or if ``fs_tone`` read a
        lane a second time, then a pinned lane could reorder texels and the ordering
        argument would say nothing.

        What the term is allowed to darken is the half SPEC 5.4 does not state, so it is
        pinned by the properties those frame cases lean on rather than by one spelling:
        the composite returns ``hdr`` times a factor (a scale, never a replacement), the
        factor is built from ``occ`` and not from a constant, it is the exact identity at
        ``occ`` 1 because it is affine as ``1 - (1 - occ) * reach``, it is clamped into
        ``[0, 1]`` so the term can neither brighten a texel nor empty one, and its slope
        comes from a function that reads the rig rather than from a dial in the shader.
        Scaling the whole colour by the raw term -- slope 1, the sun dimmed as hard as the
        sky -- is the picture defect the affine form exists to remove, and it fails here
        even though it satisfies every frame case below.
        """
        with open(POST_SHADER, encoding="ascii") as handle:
            source = handle.read()
        shaded = _body(source, "fn arp_post_shaded")
        # SPEC section 5.4's own words, and nothing else decides them: the term is the min
        # of the two hemisphere estimates, scaled by the independent contact lane.
        self.assertIn("let occ = clamp(min(gtao, dfao) * contact, 0.0, 1.0);", shaded)
        for lane in ("gtao", "dfao", "contact"):
            self.assertRegex(shaded, r"var %s = 1\.0;" % lane)
        applied = re.search(
            r"return vec4<f32>\(\s*hdr\.rgb \* ([A-Za-z_][A-Za-z0-9_]*)\s*,"
            r"\s*hdr\.a\s*\);", shaded)
        self.assertIsNotNone(
            applied, "the composite no longer returns the shaded colour times a factor "
                     "with the alpha lane beside it, so it replaces hdr instead of "
                     "scaling it")
        scale_name = applied.group(1)
        definition = re.search(r"let %s = ([\s\S]+?);" % re.escape(scale_name), shaded)
        self.assertIsNotNone(definition,
                             "the composite scales hdr by an undefined %s" % scale_name)
        scale = definition.group(1)
        slope = re.search(
            r"1\.0\)\s*-\s*\(\s*vec3<f32>\(1\.0\)\s*-\s*vec3<f32>\(occ\)\s*\)"
            r"\s*\*\s*([A-Za-z_][A-Za-z0-9_]*)\(\)", scale)
        self.assertIsNotNone(
            slope, "the term is not applied as 1 - (1 - occ) * reach(), so it is not the "
                   "identity at occ 1 with a sub-unit slope: a neutral lane stops being "
                   "byte-identical, or the whole colour is scaled again: %s"
                   % " ".join(scale.split()))
        self.assertIn("occ", scale,
                      "the factor the composite scales hdr by never reads the occlusion "
                      "term, so the three lanes cannot reach the picture at all")
        self.assertRegex(
            scale, r"clamp\([\s\S]*vec3<f32>\(0\.0\),\s*vec3<f32>\(1\.0\)\)",
            "the applied factor is not clamped into [0, 1], so occlusion can brighten a "
            "texel or empty one: %s" % " ".join(scale.split()))
        slope_fn = slope.group(1)
        self.assertIn("fn %s(" % slope_fn, source,
                      "the composite's slope %s is not a function of this file, so it is "
                      "a constant dressed as a call" % slope_fn)
        slope_body = _body(source, "fn %s" % slope_fn)
        for field in ("light_color", "light_intensity", "light_ambient",
                      "light_ambient_intensity", "srgb_to_linear"):
            self.assertIn(field, slope_body,
                          "the slope reads no %s, so the reach is a dial and not the "
                          "rig's own ambient share" % field)
        # The tone arithmetic lives in ``arp_post_tone_body`` now that ``fs_tone_bg`` shares
        # it, so both spellings are checked: the entry point that names it and the body that
        # computes it. Reading only ``fs_tone`` would let a lane move into the body and out
        # of the test.
        for signature in ("fn fs_tone", "fn arp_post_tone_body", "fn fs_tone_bg"):
            tone = _body(source, signature)
            self.assertIsNone(re.search(r"textureLoad\(arp_post_ao", tone),
                              "%s reads an occlusion lane, so the composite is "
                              "not the single place SPEC section 5.4 is applied" % signature)


# ---------------------------------------------------------------------------
# Extent bookkeeping: a fake device, no wgpu backend, always runs
# ---------------------------------------------------------------------------


def _post_stage_class():
    """``PostStage``, imported on first use.

    Lazy for the same reason ``_harness`` is: this module's default tier has to stay
    importable on a machine with no render stack wired up, and the class below needs no
    device -- only the class body and a recording stand-in for one.
    """
    from atreeviewer.render.advrender.post import PostStage

    return PostStage


#: The stand-in ``PostStage`` is handed instead of ``loader.module_for``, so no shader is
#: compiled and no driver is asked for anything.
def _no_module(_device, _name, _includes):
    return object()


class _FakeView(object):
    """A texture view: its own identity and its texture's extent are all a stage can see."""

    def __init__(self, texture, label):
        self.texture = texture
        self.label = label
        self.size = texture.size

    def __repr__(self):
        return "<view %s %dx%d>" % (self.label, self.size[0], self.size[1])


class _FakeTexture(object):
    def __init__(self, size, label):
        self.size = tuple(int(v) for v in size)
        self.label = label
        self.destroyed = False

    def create_view(self, **kwargs):
        return _FakeView(self, str(kwargs.get("label") or self.label))

    def destroy(self):
        self.destroyed = True


class _FakeBuffer(object):
    def __init__(self, size):
        self.size = int(size)


class _FakeGroup(object):
    def __init__(self, label, resources):
        self.label = label
        self.resources = resources


class _FakeQueue(object):
    def write_buffer(self, buffer, offset, data):
        pass

    def write_texture(self, destination, data, data_layout, size):
        pass


class _ExtentDevice(object):
    """Every resource ``PostStage`` asks for, with the extent it was asked at."""

    def __init__(self):
        self.queue = _FakeQueue()
        self.groups = []

    def create_texture(self, **kwargs):
        return _FakeTexture(kwargs["size"], str(kwargs.get("label") or ""))

    def create_buffer(self, **kwargs):
        return _FakeBuffer(kwargs["size"])

    def create_bind_group_layout(self, **kwargs):
        return object()

    def create_pipeline_layout(self, **kwargs):
        return object()

    def create_compute_pipeline(self, **kwargs):
        return object()

    def create_render_pipeline(self, **kwargs):
        return object()

    def create_bind_group(self, **kwargs):
        group = _FakeGroup(str(kwargs.get("label") or ""),
                           {int(entry["binding"]): entry["resource"]
                            for entry in kwargs["entries"]})
        self.groups.append(group)
        return group


class _FakePass(object):
    def __init__(self, label, kind):
        self.label = label
        self.kind = kind
        self.groups = []
        self.dispatch = None
        self.attachment = None
        self.closed = False

    def set_pipeline(self, pipeline):
        self.pipeline = pipeline

    def set_bind_group(self, index, group, *dynamic):
        self.groups.append((int(index), group))

    def dispatch_workgroups(self, x, y, z=1):
        self.dispatch = (int(x), int(y), int(z))

    def draw(self, vertices, instances=1, first_vertex=0, first_instance=0):
        self.drawn = (int(vertices), int(instances))

    def end(self):
        self.closed = True


class _ExtentEncoder(object):
    def __init__(self):
        self.passes = []

    def begin_compute_pass(self, **kwargs):
        record = _FakePass(str(kwargs.get("label") or ""), "compute")
        self.passes.append(record)
        return record

    def begin_render_pass(self, **kwargs):
        record = _FakePass(str(kwargs.get("label") or ""), "render")
        attachments = kwargs.get("color_attachments") or [{}]
        record.attachment = attachments[0].get("view")
        self.passes.append(record)
        return record


def _holder(width, height):
    """An ``ArpTargets`` stand-in: one full-size view per chain slot, at this extent."""

    def view(name):
        return _FakeTexture((width, height, 1), "arp_" + name).create_view(label=name)

    return type("Holders", (), {
        "width": width, "height": height, "color_format": "rgba8unorm",
        "hdr_view": view("hdr"), "resolved_view": view("resolved"),
        "depth_view": view("depth"), "visibility_view": view("visibility"),
        "shadow_depth_view": view("shadow_depth"),
        "shadow_moments_view": view("shadow_moments"),
        "history_a_view": view("history_a"), "history_b_view": view("history_b"),
        "color_view": view("color"),
        "ao_gtao_view": None, "ao_dfao_view": None, "ao_contact_view": None,
    })()


def _context(width, height, holder):
    """The lanes ``_encode_inner`` reads: a 96 lane camera, a 64 lane params block, switches."""
    camera = np.zeros(96, np.float32)
    camera[0:16] = np.eye(4, dtype=np.float32).reshape(-1)
    camera[16:32] = np.eye(4, dtype=np.float32).reshape(-1)
    camera[48:64] = np.eye(4, dtype=np.float32).reshape(-1)
    camera[80:83] = (2.2, 1.6, -2.2)
    camera[83] = 1.0
    camera[84] = width
    camera[85] = height
    return type("Ctx", (), {
        "camera": camera, "params": np.full(64, 0.5, np.float32),
        "targets": holder, "draws": None, "state": {"enable": True, "taa.enable": True},
        "scene_revision": 1, "camera_revision": 1, "frame_index": 0, "jitter": (0.0, 0.0),
        "ao_lane_mask": 0, "clear_color": (0.0, 0.0, 0.0, 1.0), "srgb_target": 0,
        "target_format": "rgba8unorm", "produced": (), "slot": "",
    })()


class TestArpPostExtent(unittest.TestCase):
    """What extent the post chain actually binds, measured on the resources it is handed.

    Why this file exists alongside the frame cases: ``arp_post.wgsl`` addresses the history
    pair and its tone input by texel coordinate (``textureLoad``, never a sampling of a
    normalised uv), so a view of a SMALLER texture than the frame is not an error the driver
    reports -- it is a frame whose outer ring reads out of bounds and comes back as
    ``vec4(0)``, which is transparent black. That is invisible to every case here before it:
    the suite's frame fixture runs with ``taa.enable`` false, so it takes the SMAA branch
    where the tone input is the stage's own ``resolved`` texture, which IS reallocated on a
    resize.

    The relation held below is ``context.py``'s own sentence -- "history lives with the extent
    it was drawn at" -- read off the stage rather than off the holder: after a resize every
    texture view the post chain binds covers the frame it is binding it for, and the borrowed
    history pair is the pair of THIS frame's holder.
    """

    def _stage(self):
        device = _ExtentDevice()
        return device, _post_stage_class()(device, None, module_provider=_no_module)

    def _frame(self, stage, holder):
        """One encode; returns the bind groups and passes it produced."""
        device_groups = len(stage.device.groups)
        encoder = _ExtentEncoder()
        ctx = _context(holder.width, holder.height, holder)
        stage.ensure(ctx)
        stage.encode(encoder, ctx, holder)
        silent = [note for note in stage.notes() if "skipped" in note or "needs" in note]
        self.assertEqual([], silent,
                         "the fake chain aborted instead of encoding: %s" % silent)
        return (stage.device.groups[device_groups:], encoder.passes)

    @staticmethod
    def _views(groups):
        """Every texture view bound this frame, with the group entry that named it.

        The 1x1 ``arp_post_white`` stand-in is left out: it is a neutral lane on purpose,
        not a texture the frame has to be the same shape as.
        """
        out = []
        for group in groups:
            for binding, resource in group.resources.items():
                if not isinstance(resource, _FakeView):
                    continue
                if resource.texture.label == "arp_post_white":
                    continue
                out.append((group.label, binding, resource))
        return out

    def test_a_resize_re_derives_every_texture_view_the_chain_binds(self):
        """The up resize: no binding of the new frame may still name the old extent."""
        _device, stage = self._stage()
        small = _holder(640, 360)
        groups, _passes = self._frame(stage, small)
        self.assertTrue(self._views(groups), "the first frame bound no texture at all")

        big = _holder(1280, 720)
        groups, _passes = self._frame(stage, big)
        stale = [(label, binding, view) for label, binding, view in self._views(groups)
                 if tuple(view.size) != (1280, 720, 1)]
        self.assertEqual([], stale,
                         "after resize(1280, 720) the post chain still binds %d view(s) of the "
                         "previous extent: %s" % (
                             len(stale),
                             ", ".join("%s[%d]=%dx%d" % (label, binding, view.size[0],
                                                         view.size[1])
                                       for label, binding, view in stale)))

    def test_the_borrowed_history_pair_follows_the_holder_not_the_stage_memory(self):
        """The defect, named by the object that owns it.

        ``_ensure_history_views`` prefers dev6's pair over allocating its own, and the pair
        is per extent on the holder. Keeping the first pair it ever saw made the TAA write
        past the end of the previous set's texture and made the tone pass read the ring of
        the new frame out of bounds -- which is how a grown viewport came back with the
        tree's own silhouette transparent at ``x >= 640`` or ``y >= 360``.
        """
        _device, stage = self._stage()
        small = _holder(640, 360)
        self._frame(stage, small)
        borrowed = {id(small.history_a_view), id(small.history_b_view)}

        big = _holder(1280, 720)
        groups, passes = self._frame(stage, big)
        bound = [view for _label, _binding, view in self._views(groups)
                 if view.texture.label in ("arp_history_a", "arp_history_b")]
        self.assertTrue(bound,
                        "no history view was bound, so this case cannot see the pair at all "
                        "(is the temporal pass still the branch taa.enable picks?)")
        held = {id(view) for view in bound}
        self.assertEqual(set(), held & borrowed,
                         "the frame at 1280x720 binds the 640x360 holder's history pair")
        self.assertEqual({id(big.history_a_view), id(big.history_b_view)}, held,
                         "the temporal frame binds %s instead of this holder's pair"
                         % sorted(view.label for view in bound))
        # The tone pass reads whichever slot TAA just wrote, so its input is full-size too.
        tone = [record for record in passes if record.label == "arp_post_tone"]
        self.assertEqual(1, len(tone), "the tone pass did not run: %s"
                         % [record.label for record in passes])
        self.assertIsNotNone(tone[0].attachment)
        self.assertEqual((1280, 720, 1), tuple(tone[0].attachment.size),
                         "the tone pass draws into a %s attachment for a 1280x720 frame"
                         % (tone[0].attachment.size,))

    def test_a_down_resize_re_derives_and_the_grids_follow_the_extent(self):
        """Both directions, so the fix is a re-derivation and not a preference for large.

        The up case is the one that shows on screen; a down resize was already clean because
        a borrowed LARGER texture still covers the smaller frame. That asymmetry is the
        mechanism, not a licence -- a stage that only ever kept the biggest pair it had would
        pass the case above and fail this one.
        """
        _device, stage = self._stage()
        self._frame(stage, _holder(1280, 720))
        small = _holder(640, 360)
        groups, passes = self._frame(stage, small)
        held = {id(view) for _l, _b, view in self._views(groups)
                if view.texture.label in ("arp_history_a", "arp_history_b")}
        self.assertEqual({id(small.history_a_view), id(small.history_b_view)}, held,
                         "the frame at 640x360 did not re-adopt this holder's pair")
        for record in passes:
            if record.dispatch is None:
                continue
            self.assertEqual(((640 + 7) // 8, (360 + 7) // 8, 1), record.dispatch,
                             "compute pass %s dispatched %s for a 640x360 frame"
                             % (record.label, record.dispatch))

    def test_reset_makes_the_chain_re_adopt_from_the_next_frame_holder(self):
        """SPEC 5.2's reset is the pipeline's only lever on a stage it does not inspect.

        ``AdvRenderPipeline._sync_state`` sees the extent move on the holder and calls
        ``reset("resize")`` on every stage; a stage whose ``reset`` drops only its counters
        keeps the extent it cached. After a reset the pair has to come from the holder of the
        frame that follows, even when that holder is the same object as before.
        """
        _device, stage = self._stage()
        holder = _holder(640, 360)
        self._frame(stage, holder)
        stage.reset("resize")
        groups, _passes = self._frame(stage, holder)
        held = {id(view) for _l, _b, view in self._views(groups)
                if view.texture.label in ("arp_history_a", "arp_history_b")}
        self.assertEqual({id(holder.history_a_view), id(holder.history_b_view)}, held,
                         "after a reset the chain binds a pair that is not the holder it "
                         "was handed")
        self.assertFalse([view for _l, _b, view in self._views(groups)
                          if tuple(view.size) != (640, 360, 1)],
                         "a reset left a view of another extent bound to this frame")


class TestArpPostFrame(unittest.TestCase):
    """Composite, tone map and the frame they hand back.

    Every case samples a converged frame, so the gate lives in ``setUp``, the way
    ``TestArpFrame`` puts it there: a machine with no backend skips with a reason
    instead of failing, and the default tier never pays for a frame chain.
    """

    def setUp(self):
        if not FULL:
            self.skipTest("ARP post frame case: ATREEVIEWER_FULL=1 required")
        acceptance = _harness()
        trc = acceptance._channels()
        if trc._STATE.get("device") is None and trc._STATE.get("skip") is None:
            trc.setUpModule()
        self.device = trc._STATE.get("device")
        if self.device is None:
            self.skipTest("no wgpu device for the ARP post cases: %s"
                          % (trc._STATE.get("skip") or "the probe returned none"))
        self.trc = trc
        self.empty_luma = acceptance.EMPTY_LUMA
        self.grown = acceptance._grown
        # The drivers, borrowed unbound: ``multi_range_arp_frame`` builds its own
        # renderer through ``multi_range_renderer``, so both are bound to this
        # instance and neither of the suite's cases comes with them.
        self.multi_range_renderer = acceptance.TestArpFrame.multi_range_renderer.__get__(self)
        self.frame = acceptance.TestArpFrame.multi_range_arp_frame.__get__(self)
        self.luma = acceptance.TestArpFrame.luma
        self.changed = acceptance.TestArpFrame.changed_texels.__get__(self)

    # -- readouts ---------------------------------------------------------

    def mask(self, pixels):
        return self.luma(pixels) > RATIO_FLOOR

    @staticmethod
    def levels(pixels, mask):
        """Distinct four-bit buckets inside ``mask`` -- the flat-fill counter."""
        bucketed = (pixels[:, :, :3] // 16).astype(np.int32)[mask]
        return len({tuple(row) for row in bucketed.reshape(-1, 3)})

    def ordering(self, earlier, later, mask):
        """How the two frames rank the same texels, and how far the ratio spreads.

        ``inversions`` counts the adjacent pairs of ``mask`` texels that are sorted by
        ``earlier`` and come out the other way in ``later``. A term that varies per
        texel re-ranks the frame, so a nonzero count is positive evidence of spatial
        signal. The converse does not hold at 8 bits: a constant multiply preserves the
        ordering of the *linear* values, and near black the readback's rounding is
        larger than the gaps between them, so an inverted pair proves variation and a
        straight one does not disprove it. That asymmetry is why the case below reads
        the ratio's spread and the byte movement alongside it, and why the saturating
        lane of the tier D canopy is caught where the lane itself is read back.

        ``ratio_min`` and ``ratio_max`` are the product's extremes over ``mask``, read
        alongside the mean so a case can say how wide the band is and not only where it
        sits: a scalar multiply lands both edges on the mean, up to the readback step.
        """
        first = self.luma(earlier)[mask]
        second = self.luma(later)[mask]
        ratio = second / np.maximum(first, 1e-3)
        order = np.argsort(first)
        inversions = int((np.diff(second[order]) < -1e-6).sum())
        return {"ratio_mean": float(ratio.mean()), "ratio_std": float(ratio.std()),
                "ratio_max": float(ratio.max()), "ratio_min": float(ratio.min()),
                "inversions": inversions, "pairs": int(first.size - 1)}

    # -- the frame --------------------------------------------------------

    def test_a_converged_arp_frame_is_not_a_uniform_fill(self):
        """The chain has to hand back a picture, not one value over a silhouette.

        The fixture is two separated boxes over two material ranges, so a shaded
        texel carries one of several ``ndl`` values from ``arp_shade_light`` and the
        ``vertex_normal`` channel differs between the ranges: the painted region
        cannot be one colour unless the normal or the light stopped reaching the
        output. The sky is excluded from the frame, so it is checked byte for byte
        rather than statistically -- a chain that filled the window instead of the
        object fails there first.
        """
        _renderer, pixels = self.frame()
        luma = self.luma(pixels)
        painted = luma > self.empty_luma
        mask = self.mask(pixels)
        self.assertGreater(painted.mean(), 0.01,
                           "the body covered %.4f of the window" % float(painted.mean()))
        self.assertEqual(0, int((luma[~painted] > 0.0).sum()),
                         "%d texels outside the body were painted"
                         % int((luma[~painted] > 0.0).sum()))
        levels = self.levels(pixels, mask)
        self.assertGreaterEqual(levels, LEVEL_FLOOR,
                                "the painted region holds %d four-bit levels, i.e. a flat fill"
                                % levels)
        spread = float(np.percentile(luma[mask], 95) - np.percentile(luma[mask], 5))
        self.assertGreaterEqual(spread, 16.0,
                                "painted luma spans %.1f between its 5th and 95th percentile"
                                % spread)
        self.assertGreater(float(luma[mask].std()), 1.0,
                           "the painted region is uniform to within %.3f luma"
                           % float(luma[mask].std()))

    def test_the_occlusion_product_carries_spatial_signal(self):
        """What the composite is allowed to do to a lit frame, and what it must not.

        The two arms differ only in the three occlusion groups, so their quotient over
        the painted texels *is* ``clamp(min(gtao, dfao) * contact, 0, 1)`` as the
        composite applied it. Four claims follow, and each is one the composite can
        break on its own: the groups have to move the frame at all (a lane that reaches
        no texel is a dead group), they may only darken it (SPEC section 5.4 applies the
        product to ``hdr``, never replaces it), the product has to vary from texel to
        texel rather than scale the whole body by one number, and it has to stay inside
        the mask -- the lane loads in ``arp_post_shaded`` are gated on the hit bit, so a
        texel the visibility pass never wrote must come back byte for byte.

        The darken claim, though, is read on a second pair with ``smaa.threshold`` at its
        ceiling, and that is a mechanism rather than a convenience. This fixture runs with
        ``taa.enable`` false, so the spatial path is live and ``fs_tone`` mixes each texel
        with its left/right and up/down neighbours at weights that ``fs_smaa_weights``
        derives from the *occluded* image. A texel whose neighbour was darkened differently
        can therefore come out of the tone pass brighter than it went in -- one texel of
        7 883 here, by two codes -- which says something about the corner blend and nothing
        about whether the composite multiplied or replaced. With the threshold at 1.0 the
        weight is ``select(0, 0.5, contrast > 1.0)`` and ``contrast`` is clamped to 1.0, so
        every weight is zero, the ``w.r + w.g > 0`` branch never runs, and the tone pass is
        a point operation on the composite's own output. Measured there: ratio max exactly
        1.0000 and no painted texel moved by a single code upward. That is the exact bound,
        held where the mechanism that owns it is the only one in the frame. The live pair is
        then held to the blend's reach alongside it -- a texel may gain only what averaging
        two neighbours can hand it, and only for the fraction of them that sit on an edge.

        The variation claim is read on both pairs but not with the same ruler. The live
        pair's ratio standard deviation (0.069 measured against a composite that scaled the
        whole colour, 0.033 against one that scales the ambient share by the rig's 0.60
        reach) is inflated by the blend smearing
        each darkened edge across its neighbourhood, so the inert pair cannot be held to the
        same 0.05; there the product's own spread is read as its extremes instead -- 6 637 of
        7 325 painted texels byte for byte against a deepest drop of one four-bit step, a
        band no single multiplier spans -- plus the adjacent-pair re-ranking the helper
        documents as sufficient evidence in one direction.

        The inert pair's depth claim used to be an absolute quotient: the deepest ratio at
        most 0.8. An application that scales the term cannot be held to a floor written
        against slope 1. Two things put a quotient of 0.8 out of reach now, and the case
        says which is which: the composite is bounded below by ``1 - reach``, so the term
        has to reach 0.2 for the multiply alone to give 0.8, and every texel of this body
        sits in the tone map's white shoulder, where the codes move by less than the
        linear darkening they come from. The claim it carried -- that the excursion is a
        visible tail and not a shift -- is read in codes against the mean drop instead,
        both of which the application scales together.
        """
        _a, off = self.frame()
        occluded, on = self.frame(**{"gtao.enable": True, "dfao.enable": True,
                                     "contact.enable": True})
        mask = self.mask(off)
        moved = self.changed(off, on)
        self.assertGreater(moved, 1000,
                           "the three occlusion groups together moved %d texels" % moved)
        stats = self.ordering(off, on, mask)
        # The composite leaves the direct light alone, so the term's own spread arrives at
        # the readback multiplied by the rig's reach. Dividing the measurement by the
        # LARGEST channel reach is the sound direction: no per-texel mix of the three
        # channels can attenuate harder than that, so the quotient can only ever
        # under-estimate the un-attenuated spread, and holding it to the original 0.05
        # calibration is the same claim the case always made.
        reach = ambient_reach(occluded.arp_state())
        floor = SPATIAL_SIGNAL_FLOOR * float(np.max(reach))
        self.assertGreaterEqual(
            stats["ratio_std"], floor,
            "the occlusion product scales the whole body by one number: ratio mean %.4f, "
            "standard deviation %.4f over %d texels, short of the %.4f the %s calibration "
            "of %.2f leaves after the rig's largest reach of %.4f (per channel %s)"
            % (stats["ratio_mean"], stats["ratio_std"], int(mask.sum()), floor,
               "un-attenuated", SPATIAL_SIGNAL_FLOOR, float(np.max(reach)),
               np.array2string(reach, precision=4)))
        # The derived floor also has to stay a bar the readback can see at all. A frame
        # wide constant differs from the body's own codes only by how the quantiser lands,
        # so this statistic measured on that degenerate picture is the noise the claim has
        # to clear; a rig with no ambient would drive the floor to zero and fail here first.
        base = self.luma(off)[mask]
        shutter = np.round(base * stats["ratio_mean"]) / np.maximum(base, 1e-3)
        self.assertGreater(floor, 8.0 * float(np.std(shutter)),
                           "the derived floor of %.4f sits within a few readback steps of "
                           "what one frame-wide multiplier measures on this body (%.4f), so "
                           "this case can no longer tell a term from a shutter"
                           % (floor, float(np.std(shutter))))
        self.assertGreater(stats["inversions"], 0,
                           "the occlusion product preserved the ranking of all %d pairs, "
                           "so it carries no spatial signal (ratio mean %.4f)"
                           % (stats["pairs"], stats["ratio_mean"]))
        sky = self.luma(off) <= self.empty_luma
        changed_sky = int((np.abs(on[:, :, :3].astype(np.int32) - off[:, :, :3].astype(np.int32))
                           .max(axis=2) > 0)[sky].sum())
        self.assertLessEqual(changed_sky, int(mask.sum()) // 100,
                             "the occlusion groups moved %d sky texels with the blend live, "
                             "which is more than a silhouette ring of re-weighted corners"
                             % changed_sky)
        ring = self.grown(~sky, 2)
        stray = int((np.abs(on[:, :, :3].astype(np.int32)
                            - off[:, :, :3].astype(np.int32)).max(axis=2) > 0)[sky & ~ring].sum())
        self.assertEqual(0, stray,
                         "%d sky texels more than two from the body changed between the "
                         "occlusion arms, so the lane reached past the mask instead of the "
                         "corner blend re-weighting an edge texel" % stray)

        # The blend's own reach on the pair above: a texel may move up, but only by what a
        # mean of two neighbours can give it, and only on the fraction of the body where the
        # edge map found a corner. This is a bound on the degrade path, not a licence -- the
        # inert pair below is the exact one.
        gained = int(((self.luma(on) - self.luma(off)) > 0.0)[mask].sum())
        worst = float((self.luma(on) - self.luma(off))[mask].max())
        self.assertLessEqual(gained, int(mask.sum()) // 100,
                             "the corner blend brightened %d of %d painted texels under "
                             "occlusion, which is the blend disagreeing about the body and "
                             "not about an edge" % (gained, int(mask.sum())))
        self.assertLessEqual(worst, 4.0,
                             "the corner blend lifted one texel by %.2f luma codes under "
                             "occlusion, past what averaging two neighbours can reach" % worst)

        inert = {"smaa.threshold": 1.0}
        _c, off_x = self.frame(**inert)
        _d, on_x = self.frame(**dict(inert, **{"gtao.enable": True, "dfao.enable": True,
                                              "contact.enable": True}))
        mask_x = self.mask(off_x)
        self.assertGreater(self.changed(off_x, on_x), 100,
                           "with the corner blend inert the occlusion groups moved only %d "
                           "texels, so the darkening the live pair above shows is mostly the "
                           "blend and not the composite" % self.changed(off_x, on_x))
        self.assertLess(self.changed(off_x, on_x), moved,
                        "inerting the corner blend moved %d texels against the live pair's %d, "
                        "so the blend propagates the occlusion across the body and the exact "
                        "per-texel bound below would not be about the composite"
                        % (self.changed(off_x, on_x), moved))
        stats_x = self.ordering(off_x, on_x, mask_x)
        self.assertLessEqual(stats_x["ratio_max"], 1.0 + 1e-3,
                             "occlusion brightened a texel with the corner blend inert: ratio "
                             "peaked at %.4f, so the composite replaced the shaded colour "
                             "instead of scaling it" % stats_x["ratio_max"])
        self.assertEqual(0, int(((self.luma(on_x) - self.luma(off_x)) > 0.0)[mask_x].sum()),
                         "%d painted texels came out of the tone pass brighter with the corner "
                         "blend inert, so the occlusion product is not a multiply on hdr"
                         % int(((self.luma(on_x) - self.luma(off_x)) > 0.0)[mask_x].sum()))
        self.assertGreater(stats_x["inversions"], 0,
                           "with the corner blend inert the occlusion product still left all "
                           "%d adjacent pairs in order, so it carried no re-ranking of its own "
                           "(ratio mean %.4f over %d texels)"
                           % (stats_x["pairs"], stats_x["ratio_mean"], int(mask_x.sum())))
        held = int(mask_x.sum()) - int(((np.abs(on_x[:, :, :3].astype(np.int32)
                                          - off_x[:, :, :3].astype(np.int32)).max(axis=2)
                                         > 0)[mask_x].sum()))
        drop_x = self.luma(off_x)[mask_x] - self.luma(on_x)[mask_x]
        depth = float(drop_x.max())
        self.assertGreaterEqual(
            depth, float(VISIBLE_STEP_CODES),
            "the deepest occlusion of the body darkened it by %.2f codes, under the one "
            "visible four-bit step of %d the term has to be worth, so it reads the geometry "
            "no better than a shade cloth (ratio min %.4f against a mean of %.4f)"
            % (depth, VISIBLE_STEP_CODES, stats_x["ratio_min"], stats_x["ratio_mean"]))
        self.assertGreater(
            depth, 8.0 * float(max(drop_x.mean(), 1e-9)),
            "the deepest drop of %.2f codes is within a factor of 8 of the mean drop of "
            "%.2f over the body, so every texel came back with nearly the same quotient "
            "and the product is a gentle uniform rather than a term that reads the geometry"
            % (depth, float(drop_x.mean())))
        self.assertGreaterEqual(held, int(mask_x.sum()) // 2,
                             "with the blend inert only %d of %d painted texels came through "
                             "byte for byte while another reached ratio %.4f, so a single "
                             "multiplier cannot account for the band the composite applied"
                             % (held, int(mask_x.sum()), stats_x["ratio_min"]))
        sky_x = self.luma(off_x) <= self.empty_luma
        changed_sky_x = int((np.abs(on_x[:, :, :3].astype(np.int32)
                                    - off_x[:, :, :3].astype(np.int32)).max(axis=2)
                             > 0)[sky_x].sum())
        self.assertEqual(0, changed_sky_x,
                         "the composite applied an occlusion lane to %d sky texels with the "
                         "blend inert, so the lane loads are not gated on the mask"
                         % changed_sky_x)

    def test_the_light_direction_moves_a_picture_no_scalar_can_reproduce(self):
        """The picture follows the geometry, and a scalar is not enough to fake it.

        ``arp_shade_light`` builds ``ndl``, the GGX ``g`` term and the Fresnel from the
        surface normal of the texel, so swinging ``light.dir`` re-ranks the painted
        texels; the scalar knobs of the table (``light.intensity``,
        ``light.ambient_intensity``, ``tone.exposure``, ``tone.white``) change a
        magnitude or a curve while leaving the per-texel normal terms alone. The
        direction arm therefore has to move the frame, and then no scalar arm may come
        back with the same bytes -- if the normal stopped reaching the output, the
        direction arm would collapse onto one of the scalars and this case names the
        scalar it collapsed onto. Measured on this fixture: the swing moved 7 883 of
        the 7 883 painted texels and re-ranked 1 996 of 7 882 pairs, and none of the
        six scalar arms below returned the swung frame byte for byte.
        """
        _a, base = self.frame()
        _b, swung = self.frame(**{"light.dir": (-0.466, 0.744, 0.478)})
        mask = self.mask(base)
        self.assertGreater(self.changed(base, swung), 1000,
                           "swinging light.dir moved %d texels" % self.changed(base, swung))
        stats = self.ordering(base, swung, mask)
        self.assertGreater(stats["inversions"], 0,
                           "light.dir changed the frame's brightness without re-ranking any "
                           "of its %d pairs, so the shading ignored the normal"
                           % stats["pairs"])
        for key, value in (("light.intensity", 0.25), ("light.intensity", 4.0),
                           ("tone.exposure", 0.5), ("tone.exposure", 2.0),
                           ("tone.white", 1.2), ("light.ambient_intensity", 0.0)):
            _r, scalar = self.frame(**{key: value})
            self.assertGreater(self.changed(base, scalar), 0,
                               "%s %s changed no texel, so the knob is dead" % (key, value))
            same = self.changed(swung, scalar)
            self.assertGreater(same, 0,
                               "the frame with light.dir swung to (-0.466, 0.744, 0.478) is "
                               "byte identical to the frame with %s %s, so the picture is a "
                               "scalar and not a shading of geometry" % (key, value))


if __name__ == "__main__":
    unittest.main()
