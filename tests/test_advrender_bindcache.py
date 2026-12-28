"""ARP bind groups name resources, so a frame that changed nothing must re-name nothing.

The Advanced Render Pipeline created 17 bind groups per frame at 7192dcf -- 9 from the
occlusion stage and 8 from the post stage -- and every one of them named the same objects it
had named on the previous frame. A bind group is a list of NAMES, not a snapshot of what those
names contained: ``queue.write_buffer`` into a bound buffer reaches a group made before the
write, which is why the per-frame values (camera block, params block, control block, Hi-Z
block) travel through persistent buffers in the first place. A cached group therefore reads
this frame's bytes, and re-creating it would read the same bytes. That is the argument this
file tests, in both directions: reuse while the names hold, and a rebuild the moment one does
not.

Two tiers, split the way ``tests/test_advrender_determinism.py`` splits its own:

* ``TestAoBindCache``, ``TestPostBindCache`` and ``TestCacheFollowsTheResetRule`` need no
  device and always run. They pin the cache's own contract on a fake device that counts
  ``create_bind_group``: the same objects at the same extent is one build, a new extent is a
  second, a replaced resource is a second, ``reset`` empties the table, and the table is
  bounded, so a pathological identity churn degrades to the pre-cache cost instead of growing
  without limit.
* ``TestBindCacheFrames`` renders real frames, gated on ``ATREEVIEWER_FULL=1`` plus a live
  device. It counts at the device rather than trusting the stage's ledger, and filters on the
  label prefixes ``arp_ao_``/``arp_dfao_``/``arp_post_``, which belong to these two stages and
  to no other -- so a stage that stopped encoding cannot borrow another stage's zero, and the
  ledger has to say the frames were reached.

The lifetime rule is not invented here. ``pipeline.RESET_ACTIONS`` already decides which
invalidation keeps stage caches (``"camera revision"`` alone) and which drops them, and
``context.cache_revision_of`` already cuts the camera lanes out of the revision a stage keys
on. The table is cleared by exactly the paths the stages already honour -- ``AoStage.reset``,
``AoStage._drop_size_resources``, ``PostStage.reset``, ``PostStage._drop_size_textures``,
``PostStage._drop_borrowed_views`` -- so an orbit reuses and a resize rebuilds for the same
reason the AO targets and the history pair do, not for a third reason introduced here.

No pytest (contract 7), ASCII only.
"""

from __future__ import annotations

import os
import unittest

import numpy as np

FULL = os.environ.get("ATREEVIEWER_FULL", "") == "1"

from atreeviewer.render.advrender import params as arp_params      # noqa: E402
from atreeviewer.render.advrender import pipeline as pipeline_mod  # noqa: E402
from atreeviewer.render.advrender.ao import AoStage                # noqa: E402
from atreeviewer.render.advrender.post import PostStage            # noqa: E402


#: The bind-group labels of the two stages under test, and nobody else's. Checked against
#: every ``create_bind_group`` in ``atreeviewer/render/advrender/*.py``: the Hi-Z, raster and
#: shadow stages name their groups with their own prefixes, so a device-side count filtered on
#: these three strings is attributable to this change and to nothing else.
OWNED_PREFIXES = ("arp_ao_", "arp_dfao_", "arp_post_")


class _Thing(object):
    """One fake device resource. Distinct per creation, and it says what it was called."""

    def __init__(self, kind, label):
        self.kind = kind
        self.label = label

    def destroy(self):  # pragma: no cover - the drop paths call it on released textures
        pass

    def __repr__(self):  # pragma: no cover - failure text only
        return "<%s %s>" % (self.kind, self.label)


class _FakeDevice(object):
    """Just enough ``wgpu`` surface to build a group and nothing else.

    ``create_bind_group`` hands back a fresh object on every call and records its label, which
    is the whole measurement: a cache that works shows up here as a call that never happens.
    """

    def __init__(self):
        self.queue = self
        self.groups = []

    def create_bind_group(self, **kwargs):
        obj = _Thing("group", str(kwargs.get("label", "")))
        self.groups.append(obj)
        return obj

    def create_bind_group_layout(self, **kwargs):
        return _Thing("layout", str(kwargs.get("label", "")))

    def write_buffer(self, *args, **kwargs):  # pragma: no cover - unused
        pass

    def owned(self):
        """Only the groups these two stages name, so a stray label cannot pad a count."""
        return [g for g in self.groups if g.label.startswith(OWNED_PREFIXES)]


def _res(label, kind="buffer"):
    return _Thing(kind, label)


class TestAoBindCache(unittest.TestCase):
    """``AoStage._bind_group``: one build per identity set, and the extent is part of it."""

    def setUp(self):
        self.device = _FakeDevice()
        self.stage = AoStage(self.device)
        self.stage._size = (64, 32)
        self.layout = _res("gtao_g0", "layout")
        self.camera = _res("camera")
        self.hdr = _res("hdr", "view")
        self.sampler = _res("linear", "sampler")

    def bind(self, resources=None, slot="march:gtao:g0", label="arp_ao_gtao_g0",
             layout=None):
        return self.stage._bind_group(
            slot, label, self.layout if layout is None else layout,
            dict({0: self.camera, 3: self.hdr, 4: self.sampler}
                 if resources is None else resources))

    def test_the_same_objects_bind_once(self):
        first = self.bind()
        second = self.bind()
        self.assertIs(first, second, "the second frame rebuilt a group for the same names")
        self.assertEqual(1, len(self.device.groups))
        stats = self.stage.stats()
        self.assertEqual(1, stats["bind_group_builds"])
        self.assertEqual(1, stats["bind_group_hits"])
        self.assertEqual(1, stats["bind_group_cached"])

    def test_a_changed_extent_rebinds(self):
        """A view is sized by the texture it came from, so the extent is a name's content."""
        first = self.bind()
        self.stage._size = (96, 48)
        self.assertIsNot(first, self.bind(),
                         "the cache survived a resize it must not survive")
        self.assertEqual(2, len(self.device.groups))

    def test_a_replaced_resource_rebinds(self):
        self.bind()
        self.bind({0: self.camera, 3: _res("hdr_next", "view"), 4: self.sampler})
        self.assertEqual(2, len(self.device.groups))

    def test_a_different_layout_rebinds(self):
        """The key names the layout object, so a rebuilt layout cannot be served stale."""
        first = self.bind()
        second = self.bind(slot="march:contact:g0", label="arp_ao_contact_g0",
                           layout=_res("contact_g0", "layout"))
        self.assertIsNot(first, second)
        self.assertEqual(2, len(self.device.groups))

    def test_reset_drops_the_table(self):
        """``reset`` is the cache-dropping arm of the pipeline's rule, so it must clear."""
        first = self.bind()
        self.stage.reset("resize")
        self.assertEqual({}, self.stage._groups)
        self.assertIsNot(first, self.bind())
        self.assertEqual(2, len(self.device.groups))

    def test_the_table_is_bounded(self):
        """Past the limit the table is dropped: the old cost, never a wrong picture."""
        limit = self.stage._GROUP_CACHE_LIMIT
        for index in range(limit + 3):
            self.stage._size = (10 + index, 32)
            self.bind()
        self.assertLessEqual(len(self.stage._groups), limit)

    def test_the_cache_holds_the_objects_it_names(self):
        """The strong reference is what makes an ``id`` key honest.

        A key built from ``id()`` alone can match a recycled address. The cached entry stores
        the objects as well and the reuse path re-checks them with ``is``; holding them is what
        stops the interpreter handing the same address to a different resource.
        """
        self.bind()
        entry = self.stage._groups[next(iter(self.stage._groups))]
        self.assertEqual([self.camera, self.hdr, self.sampler], list(entry[1]))


class TestPostBindCache(unittest.TestCase):
    """``PostStage._bind``: the same contract, plus the history ping-pong it must survive."""

    def setUp(self):
        self.device = _FakeDevice()
        self.stage = PostStage(self.device)
        self.stage._size = (64, 32)
        self.stage._layouts["taa"] = {0: _res("taa_g0", "layout"),
                                      3: _res("taa_g3", "layout"),
                                      4: _res("taa_g4", "layout")}
        self.ctl = _res("ctl")
        self.resolved = _res("resolved", "view")

    def bind(self, group=3, resources=None):
        return self.stage._bind("taa", group, dict(
            {0: self.ctl, 1: self.resolved} if resources is None else resources))

    def test_the_same_objects_bind_once(self):
        first = self.bind()
        self.assertIs(first, self.bind())
        self.assertEqual(1, len(self.device.owned()))
        stats = self.stage.stats()
        self.assertEqual(1, stats["bind_group_builds"])
        self.assertEqual(1, stats["bind_group_hits"])

    def test_a_swapped_history_pair_keeps_both_groups(self):
        """The ping-pong is why this is a table and not one slot per group index.

        ``cs_taa`` reads one history view while it writes the other and exchanges them on the
        next accepted frame. A single slot per index would rebuild every frame and the stage
        would look uncached; two resident entries is the correct steady state.
        """
        read_a, read_b = _res("history_a", "view"), _res("history_b", "view")
        self.bind(resources={0: self.ctl, 1: read_a})
        self.bind(resources={0: self.ctl, 1: read_b})
        self.assertEqual(2, len(self.device.owned()))
        self.assertEqual(2, self.stage.stats()["bind_group_cached"])
        self.bind(resources={0: self.ctl, 1: read_a})
        self.assertEqual(2, len(self.device.owned()),
                         "the view that came back rebound: one slot per index only")
        self.assertEqual(1, self.stage.stats()["bind_group_hits"])

    def test_a_changed_extent_rebinds(self):
        first = self.bind()
        self.stage._size = (32, 32)
        self.assertIsNot(first, self.bind())
        self.assertEqual(2, len(self.device.owned()))

    def test_every_release_path_clears_the_table(self):
        """A group may not outlive a named object, whoever released it.

        ``_drop_borrowed_views`` is the one that matters most: a borrowed history pair is
        sized by the holder that lent it (``1afa621``, ``cac079f``), and it is by definition
        invisible to ``_drop_size_textures``, which walks ``_textures`` only.
        """
        self.bind()
        self.assertEqual(1, len(self.device.owned()))
        for name in ("_drop_borrowed_views", "_drop_size_textures"):
            step = getattr(self.stage, name)
            held = len(self.device.owned())
            step()
            self.assertEqual({}, self.stage._groups,
                             "%s left a group naming a view it let go" % name)
            self.bind()
            self.assertEqual(held + 1, len(self.device.owned()),
                             "%s cleared nothing: the bind was served from the table" % name)
        self.stage.reset("scene revision")
        self.assertEqual({}, self.stage._groups)


class TestCacheFollowsTheResetRule(unittest.TestCase):
    """The cache dies on the signals the stages already honour, and on no others."""

    def test_camera_revision_is_the_only_reason_that_keeps_caches(self):
        self.assertFalse(pipeline_mod.reset_drops_caches("camera revision"))
        for reason in ("content revision", "scene revision", "parameter change",
                       "resize", "caller request"):
            self.assertTrue(pipeline_mod.reset_drops_caches(reason),
                            "%s was expected to drop stage caches" % reason)
        self.assertTrue(pipeline_mod.reset_drops_caches("a reason nobody listed"),
                        "an unclassified invalidation must fail wide, not fast")

    def test_both_stages_clear_their_groups_on_reset(self):
        for stage in (AoStage(_FakeDevice()), PostStage(_FakeDevice())):
            stage._groups[("slot", (1, 1), 0)] = ("group", [], None)
            stage.reset("scene revision")
            self.assertEqual({}, stage._groups, type(stage).__name__)


def _channels():
    """The module that owns the shared GPU fixtures, imported on first use.

    Lazy for the same reason ``tests/test_advrender_determinism.py`` gives it: the default
    tier of this file must not touch a wgpu device.
    """
    import tests.test_render_channels as trc
    return trc


class TestBindCacheFrames(unittest.TestCase):
    """Real frames, counted at the device rather than read out of the stage's own ledger."""

    WIDTH = 320
    HEIGHT = 240

    def setUp(self):
        if not FULL:
            self.skipTest("ARP frame case: ATREEVIEWER_FULL=1 required")
        trc = _channels()
        if trc._STATE.get("device") is None and trc._STATE.get("skip") is None:
            trc.setUpModule()
        self.device = trc._STATE.get("device")
        if self.device is None:
            self.skipTest("no wgpu device for the bind-cache frames: %s"
                          % (trc._STATE.get("skip") or "the probe returned none"))
        self.trc = trc
        self.counts = []
        self._wrap_device()

    def _wrap_device(self):
        """Count ``create_bind_group`` on the shared device and put the method back."""
        original = self.device.create_bind_group

        def counted(**kwargs):
            self.counts.append(str(kwargs.get("label", "")))
            return original(**kwargs)

        self.device.create_bind_group = counted
        self.addCleanup(setattr, self.device, "create_bind_group", original)

    # -- drivers ----------------------------------------------------------

    def new_renderer(self, **state_over):
        from atreeviewer.render import offscreen
        from atreeviewer.render.geometry import RenderItem

        state = dict(arp_params.defaults())
        state["enable"] = True
        state.update(state_over)
        renderer = offscreen.make_renderer(self.WIDTH, self.HEIGHT, device=self.device)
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
        """One encoded frame, returning the labels these two stages asked the device for."""
        del self.counts[:]
        renderer.render()
        return [label for label in self.counts if label.startswith(OWNED_PREFIXES)]

    def stages(self, renderer):
        """The two stage objects, unwrapped from the ``stages.SharedStage`` registration.

        ``stage("gtao")`` answers with a registration that covers the ``("gtao", "contact")``
        group, and the cache table is on the object it registers, not on the wrapper.
        """
        pipe = renderer._arp
        return tuple(getattr(pipe.stage(name), "inner", pipe.stage(name))
                     for name in ("gtao", "taa"))

    def colours(self, pixels):
        return int(len(np.unique(pixels.reshape(-1, pixels.shape[-1]), axis=0)))

    # -- the claims -------------------------------------------------------

    def test_a_still_frame_binds_no_new_ao_or_post_groups(self):
        """The whole point: 17 per frame to none, with the passes still running.

        A zero from a stage that stopped encoding would pass this and be worthless, so the
        case reads the ledgers too. ``bind_group_hits`` moving is the only way to see that the
        frames reached the bind path and were served from the table, and ``resets`` staying at
        zero is the frame's own evidence that nothing invalidated it.
        """
        renderer = self.new_renderer()
        armed = self.frame(renderer)
        self.assertTrue(armed, "the first frame bound no AO or post groups at all")
        ao, post = self.stages(renderer)
        # Frame two is not slack. ``cs_taa`` reads one history view while it writes the
        # other and exchanges them on every accepted frame, so the second identity set is
        # only resident after it has been bound once -- measured here as three groups on
        # frame 1 and none from frame 2 on. Demanding zero on frame 1 would be demanding
        # that the ping-pong not happen, and it is the same three labels every settling
        # frame pays, which is why they are named rather than counted away.
        pingpong = self.frame(renderer)
        self.assertTrue(set(pingpong) < set(armed),
                        "the second frame rebound a group the first had already named: %s"
                        % pingpong)
        armed_builds = (ao.stats()["bind_group_builds"], post.stats()["bind_group_builds"])
        self.assertTrue(all(armed_builds), "a stage reported no build at all: %s"
                        % (armed_builds,))
        for _step in range(4):
            rebound = self.frame(renderer)
            self.assertEqual([], rebound, "an unchanged frame rebound %s" % rebound)
        self.assertEqual(armed_builds, (ao.stats()["bind_group_builds"],
                                        post.stats()["bind_group_builds"]))
        self.assertGreater(ao.stats()["bind_group_hits"], 0)
        self.assertGreater(post.stats()["bind_group_hits"], 0)
        self.assertEqual(0, ao.stats()["resets"],
                         "an unchanged configuration asked for a reset")

    def test_the_cached_frame_still_draws_a_picture(self):
        """The harness lesson: a byte-identical pair means nothing if nothing was drawn."""
        # TAA off, because the claim here is about the picture and not about the cache:
        # with a temporal pass on, consecutive frames are meant to differ (the blend weight
        # saturates below 1.0, so the current jittered sample keeps a share of every resolved
        # frame forever -- tests/test_advrender_determinism.py states that contract). A frozen
        # phase is what makes byte-for-byte equality the right expectation for a still frame.
        renderer = self.new_renderer(**{"taa.enable": False})
        self.frame(renderer)
        self.frame(renderer)
        self.assertEqual([], self.frame(renderer))
        pixels = renderer.read_pixels(refresh=True)
        self.assertGreater(self.colours(pixels), 8,
                           "the frame is a flat fill: %d colours" % self.colours(pixels))
        self.frame(renderer)
        again = renderer.read_pixels(refresh=True)
        self.assertTrue(np.array_equal(pixels, again),
                        "the cached groups served a different picture at %d texels"
                        % int(np.count_nonzero(np.any(pixels != again, axis=2))))

    def test_an_orbit_reuses_the_groups(self):
        """A camera-only frame sends no cache-dropping reset, so the names still hold."""
        from atreeviewer.render import camera_util

        renderer = self.new_renderer()
        self.frame(renderer)
        self.frame(renderer)
        self.assertEqual([], self.frame(renderer))
        aspect = float(self.WIDTH) / float(self.HEIGHT)
        moved = camera_util.fit_view(self.trc._STATE["cube"].bounds, aspect,
                                     direction=(0.92, 0.18, 0.34))
        renderer.set_camera(moved[0], moved[1], moved[2])
        rebound = self.frame(renderer)
        self.assertEqual([], rebound,
                         "orbiting the camera rebound %d groups it had to reuse"
                         % len(rebound))
        renderer.set_camera(*self.trc._STATE["cube_camera"])
        self.assertEqual([], self.frame(renderer))
        self.assertEqual(0, self.stages(renderer)[0].stats()["resets"],
                         "the orbit was filed as a cache-dropping reset")

    def test_a_resize_rebuilds_and_the_next_frame_caches_again(self):
        """The extent is in the key, so a resize must rebuild and must then settle."""
        renderer = self.new_renderer()
        self.frame(renderer)
        self.frame(renderer)
        self.assertEqual([], self.frame(renderer))
        ao, post = self.stages(renderer)
        before = (ao.stats()["bind_group_builds"], post.stats()["bind_group_builds"])
        old_size = ao._size
        renderer.resize(256, 192)
        created = self.frame(renderer)
        self.assertTrue(created, "a resize rebound nothing: the cache outlived its extent")
        self.assertGreater(ao.stats()["bind_group_builds"], before[0], "the AO stage kept")
        self.assertGreater(post.stats()["bind_group_builds"], before[1], "the post stage kept")
        self.frame(renderer)          # the new extent's history pair, armed once
        self.assertEqual([], self.frame(renderer),
                         "the frame after the resize was still rebuilding")
        sizes = set(key[1] for key in ao._groups)
        self.assertNotIn(old_size, sizes,
                         "the AO cache still names the extent it was resized away from")
        self.assertEqual({ao._size}, sizes,
                         "one table is serving two extents at once: %s" % sorted(sizes))

    def test_an_arp_off_frame_never_asks_these_caches(self):
        """The hard rule, counted at the device: with ARP off these groups are not made."""
        renderer = self.new_renderer()
        renderer.set_arp_enabled(False)
        self.frame(renderer)
        self.frame(renderer)
        self.assertEqual([], self.frame(renderer))
        pixels = renderer.read_pixels(refresh=True)
        self.assertGreater(self.colours(pixels), 8,
                           "the ARP-off frame drew nothing to compare")


if __name__ == "__main__":
    unittest.main()
