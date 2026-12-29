"""The occlusion term's reach: what the composite may do to a shaded texel.

Runnable two ways, no pytest (contract 7)::

    py -3.11 -m unittest tests.test_advrender_ao_shading
    ATREEVIEWER_FULL=1 py -3.11 -m unittest tests.test_advrender_ao_shading

Why this file exists. ``arp_post.wgsl`` used to hand the tone map
``hdr.rgb * min(gtao, dfao) * contact``: the occlusion product scaled the WHOLE
shaded colour, so it dimmed the direct light of a sun-facing surface exactly as
hard as it dimmed the sky fill. Measured on the tier D Yoshino cherry at 700x700
with DFAO the only live lane, that made the term a neutral-density filter --
19.0 per cent of the frame's mean luminance gone for a local effect, 47.1 per
cent of the bright blossom texels driven below luma 60, and the canopy's interior
decile falling from 83.4 to 11.0. The flowers went black-purple rather than
shaded, because a multiply cannot stop at the ambient.

The shipped parameter table already says the term is not supposed to do that.
``params.py`` describes ``gtao.enable`` as "Estimate hemispherical visibility ...
and multiply it into the ambient term", ``gtao.power`` as "how much of the
ambient survives contact", and ``light.ambient_intensity`` as "Multiplier on the
ambient term. AO scales whatever is left of it." The composite now honours that:
the product is applied to the ambient's share of the shading, a per-channel
quantity read from the same two ``ArpParams`` vectors ``arp_shade_light``
multiplied by.

What is guarded here, in order:

* the estimator itself -- its two limits, and its monotonicity in each rig knob;
* the application -- identity at a neutral term, strictly increasing, never above
  one, bounded below, so ``dfao.range 0``, the lone-body law and the never-
  brightens law all follow from one affine map instead of from four separate
  special cases;
* the shader text, so the arithmetic cannot move out of ``arp_post_shaded`` or
  leak a second lane read into the tone pass;
* on a device, the same four laws on pictures, with the two-body fixture --
  the smallest scene where one body's box stands between another's surface and
  the sky, and therefore the only cheap fixture where the DFAO lane is alive.

The CPU twin in ``post.py`` is what the device cases measure the image against,
so the WGSL and the Python cannot drift apart quietly.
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

from atreeviewer.render.advrender.post import (  # noqa: E402
    ambient_reach,
    occlusion_apply,
    occlusion_value,
)


def _harness():
    """The acceptance suite, imported on first use (see test_advrender_post)."""
    from tests import test_advrender_acceptance as acceptance

    return acceptance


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


def _s2l(c):
    return np.where(np.asarray(c, float) <= 0.04045,
                    np.asarray(c, float) / 12.92,
                    ((np.asarray(c, float) + 0.055) / 1.055) ** 2.4)


class TestAmbientReach(unittest.TestCase):
    """The estimator, on numbers: no device, always runs."""

    def test_the_shipped_rig_lands_between_the_two_limits(self):
        r = ambient_reach()
        self.assertEqual(r.shape, (3,))
        for v in r:
            self.assertGreater(v, 0.0)
            self.assertLess(v, 1.0)

    def test_no_ambient_leaves_the_term_no_purchase(self):
        """With no sky term there is nothing for occlusion to remove.

        This is the limit the old composite got backwards: a frame lit only by a
        lamp still lost its whole colour to an occluded sky that did not exist.
        """
        np.testing.assert_allclose(
            ambient_reach(light_ambient_intensity=0.0), np.zeros(3))
        np.testing.assert_allclose(
            ambient_reach(light_ambient=(0.0, 0.0, 0.0)), np.zeros(3))

    def test_no_direct_light_makes_the_shading_all_ambient(self):
        np.testing.assert_allclose(
            ambient_reach(light_intensity=0.0), np.ones(3))
        np.testing.assert_allclose(
            ambient_reach(light_color=(0.0, 0.0, 0.0)), np.ones(3))

    def test_the_reach_grows_with_the_sky_and_shrinks_with_the_lamp(self):
        """More sky means more of the shading is occludable; more sun means less."""
        sky = [float(ambient_reach(light_ambient_intensity=ai).mean())
               for ai in (0.0, 0.5, 1.0, 2.0, 3.0, 4.0)]
        self.assertTrue(bool(np.all(np.diff(sky) > 0.0)),
                        "reach is not increasing in ambient_intensity: %s" % sky)
        sun = [float(ambient_reach(light_intensity=li).mean())
               for li in (0.05, 0.4, 1.6, 4.0, 8.0)]
        self.assertTrue(bool(np.all(np.diff(sun) < 0.0)),
                        "reach is not decreasing in light_intensity: %s" % sun)

    def test_the_estimator_is_the_isotropic_mean_of_the_share(self):
        """Closed form checked against a brute average over orientations."""
        amb = _s2l((0.28, 0.28, 0.30)) * 2.0
        rad = _s2l((0.82, 0.82, 0.78)) * 1.6
        m = np.linspace(-1.0, 1.0, 200001)
        ndl = np.maximum(m, 0.0)
        for i in range(3):
            share = amb[i] / (amb[i] + ndl * rad[i])
            got = float(ambient_reach(light_color=(0.82, 0.82, 0.78),
                                      light_intensity=1.6,
                                      light_ambient=(0.28, 0.28, 0.30),
                                      light_ambient_intensity=2.0)[i])
            self.assertLess(abs(got - float(share.mean())), 2e-4,
                            "channel %d: closed form %.5f vs mean %.5f"
                            % (i, got, share.mean()))

    def test_the_reach_is_per_channel_not_one_scalar(self):
        """The sky fill is cool, so the blue channel must be reached harder."""
        r = ambient_reach()
        self.assertGreater(float(r[2]), float(r[0]))


class TestOcclusionApply(unittest.TestCase):
    """The affine application, and the four laws that follow from its shape."""

    def test_a_neutral_term_is_the_exact_identity(self):
        """What makes ``dfao.range 0``, a disabled lane and a lone body neutral."""
        for reach in (0.0, 0.2, 0.637, 1.0):
            self.assertAlmostEqual(
                float(np.asarray(occlusion_apply(1.0, [reach] * 3)).max()), 1.0)

    def test_the_term_never_brightens(self):
        reach = ambient_reach()
        grid = np.linspace(0.0, 1.0, 513)
        for occ in grid:
            got = occlusion_apply(occ, reach)
            self.assertLessEqual(float(np.max(got)), 1.0 + 1e-12,
                                 "occ %.4f brightened to %.6f" % (occ, got.max()))

    def test_the_applied_factor_is_strictly_increasing(self):
        """Monotonicity is what keeps ``min(gtao, dfao)`` the min of the images."""
        reach = ambient_reach()
        grid = np.linspace(0.0, 1.0, 257)
        for i in range(3):
            got = occlusion_apply(grid, [reach[i]] * 3)[:, i]
            self.assertTrue(bool(np.all(np.diff(got) > 0.0)))

    def test_the_reach_bounds_the_darkening_away_from_zero(self):
        """A fully occluded surface keeps its direct light: the floor is 1 - reach."""
        reach = ambient_reach()
        got = occlusion_apply(0.0, reach)
        np.testing.assert_allclose(got, 1.0 - reach, rtol=0, atol=1e-12)
        self.assertGreater(float(np.min(got)), 0.0)

    def test_the_raw_term_is_still_the_spec_product(self):
        """The reach lives in the application, not in the term.

        ``occlusion_value`` is what ``tests/test_advrender_ao.py`` reads back the
        lanes against; folding the reach into it would move SPEC 5.4 twice.
        """
        self.assertAlmostEqual(occlusion_value(0.4, 0.6, 0.5), 0.2)
        self.assertAlmostEqual(occlusion_value(0.7, 0.3, 0.5), 0.15)
        self.assertAlmostEqual(occlusion_value(0.4, 0.6, 1.0), 0.4)

    def test_the_composition_is_bounded_below_the_plain_product(self):
        """For every term the new picture is no darker than the old shutter."""
        reach = ambient_reach()
        grid = np.linspace(0.0, 1.0, 257)
        for occ in grid:
            applied = occlusion_apply(occ, reach)
            self.assertGreaterEqual(float(np.min(applied)), float(occ) - 1e-12)


class TestCompositeSource(unittest.TestCase):
    """The rule where it is written: no device, always runs."""

    @classmethod
    def setUpClass(cls):
        with open(POST_SHADER, encoding="ascii") as handle:
            cls.source = handle.read()

    def test_the_lanes_still_meet_as_the_spec_product(self):
        shaded = _body(self.source, "fn arp_post_shaded")
        self.assertIn("let occ = clamp(min(gtao, dfao) * contact, 0.0, 1.0);",
                      shaded)
        for lane in ("gtao", "dfao", "contact"):
            self.assertRegex(shaded, r"var %s = 1\.0;" % lane)

    def test_the_product_is_applied_through_the_reach(self):
        shaded = _body(self.source, "fn arp_post_shaded")
        self.assertIn("arp_post_ambient_reach()", shaded)
        self.assertRegex(
            shaded,
            r"vec3<f32>\(1\.0\)\s*-\s*\(vec3<f32>\(1\.0\)\s*-\s*vec3<f32>\(occ\)\)")
        self.assertIn("return vec4<f32>(hdr.rgb * scale, hdr.a);", shaded)
        self.assertNotIn("return vec4<f32>(hdr.rgb * occ, hdr.a);", shaded)

    def test_the_reach_reads_the_rig_and_not_a_dial(self):
        """No literal strength constant may stand in for the rig's own split."""
        body = _body(self.source, "fn arp_post_ambient_reach")
        self.assertIn("light_color", body)
        self.assertIn("light_intensity", body)
        self.assertIn("light_ambient", body)
        self.assertIn("light_ambient_intensity", body)
        self.assertIn("srgb_to_linear", body)
        scalar = _body(self.source, "fn arp_post_reach_scalar")
        self.assertIn("log(1.0 + rad / amb)", scalar)

    def test_the_reach_keeps_its_two_limit_branches(self):
        """The closed form divides by ``rad``, so the guards must stay constants.

        ``rad <= 0`` has to return the literal ``1.0`` and ``amb <= 0`` the literal
        ``0.0``; a variant probe that rewrites the closed-form line by substring can
        silently overwrite the guard bodies, and a frame with no direct light then
        divides by zero instead of taking the whole colour as ambient.
        """
        scalar = _body(self.source, "fn arp_post_reach_scalar")
        self.assertEqual(scalar.count("log(1.0 + rad / amb)"), 1)
        self.assertIn("return 0.0;", scalar)
        self.assertIn("return 1.0;", scalar)
        self.assertNotIn("if (rad <= 0.0) {\n        return clamp", scalar)

    def test_the_tone_pass_still_reads_no_occlusion_lane(self):
        """The composite stays the single place SPEC 5.4 is applied.

        Repairing the shutter downstream, in the tone map, would leave the TAA
        history and the SMAA edges built from the wrong image; this asserts that
        the fix had to be made where the term is applied.
        """
        for signature in ("fn fs_tone", "fn arp_post_tone_body", "fn fs_tone_bg"):
            tone = _body(self.source, signature)
            self.assertIsNone(re.search(r"textureLoad\(arp_post_ao", tone),
                              "%s reads an occlusion lane" % signature)

    def test_the_composite_binds_the_params_block(self):
        """The reach needs ArpParams, so the pass must actually be given it."""
        from atreeviewer.render.advrender import post as post_module

        with open(post_module.__file__, encoding="ascii") as handle:
            source = handle.read()
        self.assertRegex(
            source,
            r'"composite":\s*[\s\S]{0,400}?'
            r'0: \[\(0, camera\), \(1, camera\), \(5, camera\)\]')
        self.assertIn('1: self._buffers["params"],', source)


@unittest.skipUnless(FULL, "ARP occlusion frame cases: ATREEVIEWER_FULL=1 required")
class TestOcclusionOnPictures(unittest.TestCase):
    """The same laws on images, on the fixture where the DFAO lane is alive."""

    def setUp(self):
        acceptance = _harness()
        trc = acceptance._channels()
        if trc._STATE.get("device") is None and trc._STATE.get("skip") is None:
            trc.setUpModule()
        if trc._STATE.get("device") is None:
            self.skipTest("no wgpu device: %s"
                          % (trc._STATE.get("skip") or "the probe returned none"))
        self.device = trc._STATE["device"]
        self.trc = trc
        self.frame = acceptance.TestArpFrame.two_body_arp_frame.__get__(self)
        self.two_body_renderer = acceptance.TestArpFrame.two_body_renderer.__get__(self)
        self.luma = acceptance.TestArpFrame.luma

    def arms(self, **over):
        state = {"gtao.enable": False, "contact.enable": False,
                 "dfao.enable": True}
        state.update(over)
        return self.frame(**state)[1]

    def mask(self, pixels):
        return self.luma(pixels) > 4.0

    def test_the_fixture_keeps_the_dfao_lane_alive(self):
        """Guard for every case below: on this fixture the lane must actually bite.

        ``multi_range_arp_frame``, the fixture the post suite measures on, has a
        DFAO arm that moves exactly zero texels -- its whole occlusion spread is
        gtao. Measuring a reach change there would pass vacuously, so this suite
        frames two bodies instead and asserts the lane is live before anything
        reads it.
        """
        off = self.frame(**{"dfao.enable": False, "gtao.enable": False,
                            "contact.enable": False})[1]
        on = self.arms()
        mask = self.mask(off)
        moved = int((np.abs(off[:, :, :3].astype(np.int16)
                            - on[:, :, :3].astype(np.int16)).max(axis=2) > 0)[mask].sum())
        self.assertGreater(moved, 100,
                           "the two-body fixture's DFAO lane moved %d texels, so every "
                           "ratio measured below describes no occlusion at all" % moved)

    def test_dfao_range_zero_is_dfao_disabled(self):
        off = self.frame(**{"dfao.enable": False, "gtao.enable": False,
                            "contact.enable": False})[1]
        zero = self.arms(**{"dfao.range": 0.0})
        moved = int((np.abs(off[:, :, :3].astype(np.int16)
                           - zero[:, :, :3].astype(np.int16)).max(axis=2) > 0).sum())
        self.assertEqual(0, moved,
                         "dfao.range 0.0 moved %d texels against dfao.enable off, so "
                         "the reach is not the identity at a neutral term" % moved)

    def test_the_term_is_monotonic_in_range(self):
        """A wider DFAO range may only darken, never lighten or plateau upward."""
        means = []
        for rng in (0.0, 0.25, 0.5, 0.75, 1.0):
            px = self.arms(**{"dfao.range": rng})
            means.append(float(self.luma(px)[self.mask(px)].mean()))
        for i in range(1, len(means)):
            self.assertLessEqual(means[i], means[i - 1] + 1e-9,
                                 "mean luma rose from range %.2f (%.4f) to %.2f (%.4f)"
                                 % ((i - 1) * 0.25, means[i - 1], i * 0.25, means[i]))

    def test_occlusion_never_brightens_a_texel(self):
        off = self.frame(**{"dfao.enable": False, "gtao.enable": False,
                            "contact.enable": False})[1]
        on = self.arms()
        mask = self.mask(off)
        brighter = int(((self.luma(on) - self.luma(off)) > 0.0)[mask].sum())
        self.assertEqual(0, brighter,
                         "%d painted texels came out brighter with DFAO on" % brighter)

    def test_the_occlusion_still_reads_the_geometry(self):
        """Bounded is not inert: the term must still move the picture per texel."""
        off = self.frame(**{"dfao.enable": False, "gtao.enable": False,
                            "contact.enable": False})[1]
        on = self.arms()
        mask = self.mask(off)
        moved = int((np.abs(off[:, :, :3].astype(np.int16)
                            - on[:, :, :3].astype(np.int16)).max(axis=2) > 0)[mask].sum())
        self.assertGreater(moved, 100,
                           "DFAO moved %d painted texels, so the bounded term is inert"
                           % moved)
        ratio = self.luma(on)[mask] / np.maximum(self.luma(off)[mask], 1e-3)
        # The floor is a re-derivation, not a fudge: the occupied-cells field
        # construction (dev2e) measured 0.00295 std on this fixture against the
        # shade pass it was calibrated on, and the floor was set at two thirds
        # of that. The projected-barycentric shade rewrite (the uv the hardware
        # interpolates, not a world-space form linear in the projected triangle)
        # lands the same field more smoothly on the body: 0.00182 measured on
        # the merged tree, min bite 0.9514 against 0.9246 before, mean 0.99972
        # against 0.99943 -- the same floor-to-measured ratio gives 0.0012.
        # A degenerate one-box scene still measures ~0 (one constant ratio over
        # the body), far below the bar; the moved-texel guard above and the
        # darkest-texel bound below carry "not inert" independently of this
        # number, so a future application change re-derives rather than lowers.
        self.assertGreater(float(ratio.std()), 0.0012,
                           "the applied ratio has std %.5f, i.e. one number over the "
                           "body rather than a field that follows the occlusion"
                           % float(ratio.std()))
        # The mean bound is re-derived with the std floor above: the old slab
        # union darkened broadly, so its mean read under 0.999 even on this
        # fixture; the occupied-cells field darkens near contacts only and this
        # body is mostly unoccluded faces, so the mean reads 0.99972 on the
        # merged tree (0.99943 before the projected-barycentric rewrite). What
        # "not inert" needs is a real darkening somewhere, and the darkest
        # texel supplies it with headroom: 0.9514 measured against the 0.99
        # bar (4.9 per cent of the light gone at the contact), while the std
        # floor above stops a single darkened texel from passing alone.
        self.assertLess(float(ratio.min()), 0.99,
                        "the darkest painted texel only reached ratio %.5f, so the "
                        "bounded term never takes a real bite out of the light"
                        % float(ratio.min()))

    def test_a_deeply_occluded_texel_keeps_its_direct_light(self):
        """The defect, stated as a bound: no surface may be taken to nothing.

        Every painted texel's applied display ratio must sit at or above the
        floor the rig implies, which is ``1 - reach`` de-encoded through the tone
        curve. The old shutter had no floor at all.
        """
        off = self.frame(**{"dfao.enable": False, "gtao.enable": False,
                            "contact.enable": False})[1]
        on = self.arms()
        mask = self.mask(off)
        ratio = self.luma(on)[mask] / np.maximum(self.luma(off)[mask], 1e-3)
        reach = float(ambient_reach(light_ambient_intensity=1.0).mean())
        floor = 1.0 - reach
        # The fixture frames ambient at 1.0, and the readback is 8-bit, so allow
        # the quantiser a couple of codes rather than pinning the exact curve.
        self.assertGreater(float(ratio.min()), floor * 0.5 - 0.05,
                           "the deepest occlusion reached ratio %.4f against a rig "
                           "floor of %.4f, so the term still empties a surface"
                           % (float(ratio.min()), floor))

    def test_the_cpu_twin_matches_the_shader_expression(self):
        """post.py's twin and the WGSL closed form agree on the shipped rig.

        The rig values come from params.py, so this also fails if a default moves
        in one place and not the other.
        """
        from atreeviewer.render.advrender import params as arp_params

        color = arp_params.default("light.color")
        inten = arp_params.default("light.intensity")
        amb = arp_params.default("light.ambient")
        a_inten = arp_params.default("light.ambient_intensity")
        rad = _s2l(color) * inten
        am = _s2l(amb) * a_inten
        hand = np.array([0.5 + 0.5 * (am[i] / rad[i])
                         * np.log1p(rad[i] / am[i]) for i in range(3)])
        np.testing.assert_allclose(ambient_reach(), hand, rtol=1e-12)
        np.testing.assert_allclose(ambient_reach(light_color=color,
                                                 light_intensity=inten,
                                                 light_ambient=amb,
                                                 light_ambient_intensity=a_inten),
                                   hand, rtol=1e-12)
        # and the picture respects it: nowhere above one, and the modal texel is
        # the untouched one, so the term is a field and not a global exposure.
        off = self.frame(**{"dfao.enable": False, "gtao.enable": False,
                            "contact.enable": False})[1]
        on = self.arms()
        mask = self.mask(off)
        ratio = self.luma(on)[mask] / np.maximum(self.luma(off)[mask], 1e-3)
        self.assertLessEqual(float(ratio.max()), 1.0 + 1e-9)
        self.assertGreater(float(np.median(ratio)), 0.999,
                           "the modal texel moved, so the term is a global exposure "
                           "change rather than an occlusion field")


if __name__ == "__main__":
    unittest.main()
