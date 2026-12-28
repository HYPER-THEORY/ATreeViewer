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
        """
        with open(POST_SHADER, encoding="ascii") as handle:
            source = handle.read()
        shaded = _body(source, "fn arp_post_shaded")
        self.assertIn("let occ = clamp(min(gtao, dfao) * contact, 0.0, 1.0);", shaded)
        self.assertIn("return vec4<f32>(hdr.rgb * occ, hdr.a);", shaded)
        for lane in ("gtao", "dfao", "contact"):
            self.assertRegex(shaded, r"var %s = 1\.0;" % lane)
        # The tone arithmetic lives in ``arp_post_tone_body`` now that ``fs_tone_bg`` shares
        # it, so both spellings are checked: the entry point that names it and the body that
        # computes it. Reading only ``fs_tone`` would let a lane move into the body and out
        # of the test.
        for signature in ("fn fs_tone", "fn arp_post_tone_body", "fn fs_tone_bg"):
            tone = _body(source, signature)
            self.assertIsNone(re.search(r"textureLoad\(arp_post_ao", tone),
                              "%s reads an occlusion lane, so the composite is "
                              "not the single place SPEC section 5.4 is applied" % signature)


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
        pair's ratio standard deviation (0.069 measured) is inflated by the blend smearing
        each darkened edge across its neighbourhood, so the inert pair cannot be held to the
        same 0.05; there the product's own spread is read as its extremes instead -- 6 637 of
        7 325 painted texels byte for byte against a floor of 0.68, a band no single
        multiplier spans -- plus the adjacent-pair re-ranking the helper documents as
        sufficient evidence in one direction.
        """
        _a, off = self.frame()
        _b, on = self.frame(**{"gtao.enable": True, "dfao.enable": True,
                               "contact.enable": True})
        mask = self.mask(off)
        moved = self.changed(off, on)
        self.assertGreater(moved, 1000,
                           "the three occlusion groups together moved %d texels" % moved)
        stats = self.ordering(off, on, mask)
        self.assertGreaterEqual(stats["ratio_std"], 0.05,
                                "the occlusion product scales the whole body by one number: "
                                "ratio mean %.4f, standard deviation %.4f over %d texels"
                                % (stats["ratio_mean"], stats["ratio_std"], int(mask.sum())))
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
        self.assertLessEqual(stats_x["ratio_min"], 0.8,
                             "the deepest occlusion of the body only reaches ratio %.4f against "
                             "a mean of %.4f, so the product is a gentle uniform rather than a "
                             "term that reads the geometry"
                             % (stats_x["ratio_min"], stats_x["ratio_mean"]))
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
