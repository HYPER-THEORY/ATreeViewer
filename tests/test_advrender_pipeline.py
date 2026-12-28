"""The ARP frame order, switch routes, failure policy and target lifetime (owner dev6).

Nothing in ``atreeviewer/render/advrender`` besides ``params``, ``context`` and ``pipeline``
is needed to run this file -- with one exception, :class:`ArpResetSplitTest`, which asks the
real ``ShadowStage`` for its reuse key and hands it a device object no method of this file
ever calls, because the key is pure arithmetic and that key is precisely what an orbit has to
leave alone. Every other stage is a stub that writes down what it was asked to do.
That is the point. SPEC 6.2 fixes six methods, so the orchestrator can be pinned against a
recorder long before dev3, dev4 and dev5 land, and a merge that changes a stage's internals
cannot quietly change the frame.

What the cases decide, in order:

1. the slots run in SPEC 5's order, and ``ensure`` precedes ``encode`` for each of them
2. a switch taken off removes that stage from the frame -- no ``ensure``, no ``encode`` --
   and changes nothing else about the route; the same switch state walks the same route on
   the next frame
3. a stage that raises costs only itself: the frame still reaches the tone map, the note
   lane carries one ASCII line naming it, and the rest of the route is untouched
4. ``convergence_frames_needed`` counts down while a TAA accumulation is live and is zero
   when there is nothing to accumulate
5. ``dispose`` reaches each stage object once, is idempotent, and a later frame is refused
   with a message that says what was refused
6. an extent change rebuilds the target set, clears the history and resets the stages
7. SPEC 5.2's invalidation is two actions and every reason is classified between them: a
   camera push clears the temporal history without reaching one stage's ``reset``, while a
   parameter change, a content change, a resize and a caller request drop the caches as well.
   The report counts the two apart, and the shadow reuse key is what proves the camera half is
   a cache that survived rather than a picture that went stale.
8. ``context`` allocates and releases as many device objects as it created, on a real device
9. the frame ends on the surface the caller owns: the tone map is the last pass, it is
   handed the view it was given, and the pool never allocates a target of its own
10. ``pipeline`` and ``context`` never reach the channel table, the debug overlay, the
    renderer, or a second MSAA probe -- the four things SPEC 5 says an ARP frame must not
    touch

No pytest (contract 7), every line ASCII. The device cases skip with a reason when wgpu has
no adapter, the same rule ``tests/test_render_msaa.py`` states; the ordering cases need no
device at all, which is what makes the frame contract checkable on a machine with no GPU.
"""

from __future__ import annotations

import ast
import gc
import os
import sys
import unittest
import weakref

import wgpu

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import types  # noqa: E402

from atreeviewer.render.advrender import context as ctx_mod  # noqa: E402
from atreeviewer.render.advrender import params as arp_params  # noqa: E402
from atreeviewer.render.advrender import pipeline as pipe_mod  # noqa: E402

WIDTH, HEIGHT = 64, 48
OTHER_WIDTH, OTHER_HEIGHT = 80, 60

#: One texture per screen entry plus the pyramid, so a set is this many allocations before
#: the shadow trio and the DFAO field. Derived from the module's own table so the number
#: cannot drift away from the formats SPEC 5.1 fixes.
SCREEN_TEXTURE_COUNT = len(ctx_mod.screen_textures_for(WIDTH, HEIGHT))
SHADOW_TEXTURE_COUNT = len(ctx_mod.shadow_textures_for())
DFAO_TEXTURE_COUNT = len(ctx_mod.dfao_textures_for())
SET_TEXTURE_COUNT = SCREEN_TEXTURE_COUNT + SHADOW_TEXTURE_COUNT + DFAO_TEXTURE_COUNT

#: Slots a fully switched-on frame encodes. Written out rather than derived from
#: ``PASS_SLOTS`` so a change to the table has to be argued about here as well.
FULL_ROUTE = (
    "shadow",
    "visibility",
    "hiz",
    "shading",
    "dfao",
    "gtao",
    "contact",
    "composite",
    "taa",
    "tonemap",
)

#: A switch that takes its own pass out of the route, and nothing else's.
SWITCH_TO_SLOT = (
    ("shadow.enable", "shadow"),
    ("dfao.enable", "dfao"),
    ("gtao.enable", "gtao"),
    ("contact.enable", "contact"),
)

#: The banned imports, as module paths, because the products' docstrings discuss them.
BANNED_IMPORTS = (
    "atreeviewer.ui",
    "atreeviewer.core",
    "atreeviewer.render.channels",
    "atreeviewer.render.debug_overlay",
    "atreeviewer.render.renderer",
    "atreeviewer.render.device",
)

#: The two modules this slice owns, as stems for ``_source``.
PRODUCT_FILES = ("pipeline", "context")


def _device_state() -> dict:
    """The module-level device probe, or the reason it has to be skipped."""
    return _STATE


_STATE = {"skip": None, "device": None}


class StubStage:
    """A stage that only remembers what it was asked to do.

    Every stub of a run appends to the same shared ``log`` list, which is what lets a case
    assert on the interleaving of stages instead of on each stage in isolation.
    """

    def __init__(self, name, log, fail_on=None, notes=(), stats=None, boom=None) -> None:
        self.name = name
        self.log = log
        self.notes_given = list(notes)
        self.stats_given = dict(stats or {"passes": 1})
        #: ``("ensure"|"encode"|"reset"|"dispose", call_number)`` pairs that raise.
        self.fail_on = set(fail_on or ())
        self.boom = boom or RuntimeError
        self.ensure_calls = 0
        self.encode_calls = 0
        self.note_calls = 0
        self.stats_calls = 0
        self.reset_calls = []
        self.dispose_calls = 0
        self.seen_slots = []
        self.seen_produced = []
        self.seen_targets = []
        self.seen_encoders = []
        #: The surface each frame was told to end on. ARP replaces what is drawn, never
        #: where it is drawn, and a stage that could not see the target could not honour that.
        self.seen_color = []
        #: Whether the history was readable at the moment each frame was encoded. This is
        #: the only way to see a clear that the finished frame's own flag hides again.
        self.seen_history = []

    # -- SPEC 6.2 surface -------------------------------------------------

    def ensure(self, ctx) -> None:
        self.ensure_calls += 1
        self.log.append(("ensure", self.name))
        self.seen_slots.append(str(getattr(ctx, "slot", "")))
        if ("ensure", self.ensure_calls) in self.fail_on:
            raise self.boom("ensure refused in %s" % self.name)

    def encode(self, encoder, ctx, targets) -> None:
        self.encode_calls += 1
        self.log.append(("encode", self.name))
        self.seen_produced.append(tuple(getattr(ctx, "produced", ())))
        self.seen_targets.append(targets)
        self.seen_encoders.append(encoder)
        self.seen_color.append(getattr(ctx, "color_view", None))
        self.seen_history.append(bool(getattr(targets, "history_valid", False)))
        if ("encode", self.encode_calls) in self.fail_on:
            raise self.boom("encode exploded in %s" % self.name)

    def notes(self):
        self.note_calls += 1
        self.log.append(("notes", self.name))
        if ("notes", self.note_calls) in self.fail_on:
            raise self.boom("notes refused in %s" % self.name)
        return list(self.notes_given)

    def stats(self):
        self.stats_calls += 1
        self.log.append(("stats", self.name))
        if ("stats", self.stats_calls) in self.fail_on:
            raise self.boom("stats refused in %s" % self.name)
        return dict(self.stats_given)

    def reset(self, reason) -> None:
        self.reset_calls.append(str(reason))
        self.log.append(("reset", self.name, str(reason)))
        if ("reset", len(self.reset_calls)) in self.fail_on:
            raise self.boom("reset refused in %s" % self.name)

    def dispose(self) -> None:
        self.dispose_calls += 1
        self.log.append(("dispose", self.name))
        if ("dispose", self.dispose_calls) in self.fail_on:
            raise self.boom("dispose refused in %s" % self.name)


class _PartialStage:
    """An object with five of the six stage methods: the sixth is missing, not broken."""

    def __init__(self, missing: str) -> None:
        self.missing = missing
        for name in ("ensure", "encode", "notes", "stats", "reset", "dispose"):
            if name != missing:
                setattr(self, name, lambda *a, **k: None)


class _RowTakingStage(StubStage):
    """A stub with the extra door ``stages.SharedStage`` has: ``stats`` plus the frame's row.

    Only the pipeline knows that a slot was left out of the route, so a stage covering several
    slots learns it from the row this class records. ``seen_rows`` is the proof of the handoff.
    """

    def __init__(self, name, log, **over) -> None:
        StubStage.__init__(self, name, log, **over)
        self.seen_rows = []

    def slot_stats(self, row):
        self.stats_calls += 1
        self.seen_rows.append(row)
        out = dict(self.stats_given)
        out["row"] = row
        return out


class RecordingEncoder:
    """A stand-in for ``device.create_command_encoder()``, recording pass labels."""

    def __init__(self) -> None:
        self.passes = []

    def begin_render_pass(self, **kwargs):
        self.passes.append(str(kwargs.get("label", "")))
        return _NullPass()

    def begin_compute_pass(self, **kwargs):
        self.passes.append(str(kwargs.get("label", "")))
        return _NullPass()

    def finish(self):
        return object()


class _NullPass:
    def __getattr__(self, name):
        def _noop(*args, **kwargs):
            return None
        return _noop

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _RefusingDevice:
    """A device that fails loudly if ARP reaches for a GPU object outside the pool."""

    def create_texture(self, **kwargs):  # pragma: no cover - must never be reached
        raise AssertionError("the pipeline allocated a texture outside the target pool")

    def create_buffer(self, **kwargs):  # pragma: no cover
        raise AssertionError("the pipeline allocated a buffer outside the target pool")


# ---------------------------------------------------------------------------
# in-memory stand-ins: the frame contract must be checkable with no driver at all
# ---------------------------------------------------------------------------


class _StubTargets:
    """The SPEC 6.1 field names, with strings where the real set has wgpu objects."""

    def __init__(self, width=WIDTH, height=HEIGHT) -> None:
        self.width = int(width)
        self.height = int(height)
        self.key = (self.width, self.height, 2048, 64)
        self.hiz_mips = ctx_mod.hiz_mip_count(self.width, self.height)
        self.history_valid = False
        self.history_flip = False
        self.history_reason = ""
        for name in ctx_mod._TEXTURE_FIELDS:
            setattr(self, name, "%s-texture" % name)
            setattr(self, "%s_view" % name, "%s-view" % name)
        self.hiz_mip_views = ["hiz-view-mip%d" % i for i in range(self.hiz_mips)]

    def invalidate_history(self, reason) -> None:
        self.history_valid = False
        self.history_reason = str(reason)

    def swap_history(self) -> None:
        self.history_flip = not self.history_flip
        self.history_valid = True
        self.history_reason = ""

    def history_pair(self):
        if self.history_flip:
            return ((self.history_b, self.history_b_view),
                    (self.history_a, self.history_a_view))
        return ((self.history_a, self.history_a_view),
                (self.history_b, self.history_b_view))

    def textures(self):
        return []

    def views(self):
        return []


class _StubPool:
    """A target pool that tracks extents only, so a resize is visible without a driver."""

    def __init__(self) -> None:
        self.sets = {}
        self.live = None
        self.history_clears = []
        self.set_creates = 0
        self.disposed = False
        self.view_releases = 0
        self.acquire_calls = []

    def acquire(self, width, height, shadow_edge=None, field_edge=None, state=None):
        if state is not None:
            shadow_edge = int(state.get("shadow.resolution") or shadow_edge or 2048)
            field_edge = int(state.get("dfao.resolution") or field_edge or 64)
        key = (int(width), int(height), int(shadow_edge or 2048), int(field_edge or 64))
        self.acquire_calls.append(key)
        targets = self.sets.get(key)
        if targets is None:
            targets = _StubTargets(int(width), int(height))
            self.sets[key] = targets
            self.set_creates += 1
        self.live = targets
        return targets

    def live_targets(self):
        return self.live

    def invalidate_history(self, reason) -> None:
        self.history_clears.append(str(reason))
        for targets in self.sets.values():
            targets.invalidate_history(reason)

    def release_views(self) -> None:
        self.view_releases += 1

    def dispose(self) -> None:
        self.disposed = True

    def stats(self):
        return {
            "resident": len(self.sets),
            "limit": ctx_mod.VIEW_CACHE_LIMIT,
            "live": list(self.acquire_calls[-1]) if self.acquire_calls else None,
            "views_valid": bool(self.acquire_calls),
            "texture_creates": 0,
            "texture_releases": 0,
            "view_creates": 0,
            "view_releases": int(self.view_releases),
            "set_creates": int(self.set_creates),
            "set_evictions": 0,
            "history_clears": len(self.history_clears),
            "disposed": bool(self.disposed),
        }


# ---------------------------------------------------------------------------
# harness
# ---------------------------------------------------------------------------


def make_state(**over) -> dict:
    """A complete merged ARP state with the given keys applied."""
    state = arp_params.defaults()
    state.update(over)
    return state


def make_pipeline(stages=None) -> pipe_mod.AdvRenderPipeline:
    """A pipeline on the refusing device, with the in-memory pool installed."""
    pipe = pipe_mod.AdvRenderPipeline(_RefusingDevice(), stages=dict(stages or {}),
                                      width=WIDTH, height=HEIGHT)
    pipe._pool = _StubPool()
    return pipe


def all_stages(log=None, fail=(), state=None):
    """One stub per SPEC 5 slot, sharing one log. ``fail`` names slots that raise once."""
    log = [] if log is None else log
    fail = set(fail)
    stages = {}
    for name in pipe_mod.PASS_SLOTS:
        stages[name] = StubStage(name, log,
                                 fail_on={("encode", 1)} if name in fail else None)
    return log, stages


def build(fail=(), stages=None, log=None):
    """A pipeline with every slot stubbed, plus its log and its stage table."""
    fresh_log, default_stages = all_stages(log=log, fail=fail)
    used = dict(default_stages)
    used.update(stages or {})
    return make_pipeline(used), used, fresh_log


def draw(pipe, state=None, log=None, **over):
    """One frame through ``pipe``; returns the context the frame was drawn with."""
    merged = arp_params.normalize(dict(state if state is not None else make_state()))
    ctx = ctx_mod.ArpFrameContext(
        state=merged,
        scene_revision=int(over.pop("scene_revision", 1)),
        camera_revision=int(over.pop("camera_revision", 1)),
        frame_index=int(over.pop("frame_index", pipe._frames + 1)),
        width=int(over.pop("width", WIDTH)),
        height=int(over.pop("height", HEIGHT)),
        color_view="existing-single-sample-color-view",
        target_format="rgba8unorm",
        srgb_target=1,
    )
    for key, value in over.items():
        setattr(ctx, key, value)
    encoder = RecordingEncoder()
    pipe.render(encoder, ctx)
    return ctx


def encodes(log):
    """The slot names the log says were encoded, in order."""
    return [entry[1] for entry in log if entry[0] == "encode"]


def ops(log, op):
    return [entry[1] for entry in log if entry[0] == op]


class _Table:
    """A draw set as the report sees one: the records belong to the stages, the notes do not."""

    def __init__(self, notes=()):
        self.notes = list(notes)
        self.records = ()


# ---------------------------------------------------------------------------
# 1. frame order
# ---------------------------------------------------------------------------


class ArpPassOrderTest(unittest.TestCase):
    """SPEC 5's pass order, read off the log rather than off a comment."""

    def test_a_full_frame_encodes_the_slots_in_spec_order(self):
        pipe, _stages, log = build()
        draw(pipe)
        self.assertEqual(list(FULL_ROUTE), encodes(log),
                         "the ARP frame did not walk SPEC 5")
        self.assertNotIn("smaa", encodes(log), "SMAA ran beside TAA")

    def test_ensure_precedes_encode_for_every_slot(self):
        pipe, _stages, log = build()
        draw(pipe)
        first = {}
        for entry in log:
            if entry[0] in ("ensure", "encode"):
                first.setdefault(entry[1], []).append(entry[0])
        for name in sorted(first):
            self.assertEqual(["ensure", "encode"], first[name][:2],
                             "slot %s was used in the order %s" % (name, first[name]))

    def test_a_stage_is_built_and_used_before_the_next_is_built(self):
        """The frame interleaves, rather than building ten stages and then encoding ten.

        A stage that cannot build is dropped from the frame, so building them all up front
        would hold compiled modules for passes this frame will not use, and would make the
        drop a teardown problem instead of a route decision.
        """
        pipe, _stages, log = build()
        draw(pipe)
        pairs = [(entry[1], entry[0]) for entry in log
                 if entry[0] in ("ensure", "encode")]
        self.assertEqual([(n, "ensure") for n in FULL_ROUTE], pairs[0::2])
        self.assertEqual([(n, "encode") for n in FULL_ROUTE], pairs[1::2])

    def test_a_stage_is_told_which_slot_it_is_and_what_has_run(self):
        """Two facts a multi-slot stage cannot derive from itself.

        dev5's post module is expected to hold several slots, and SPEC 5.4's composite has to
        know which AO terms actually ran. Both reach it as ``ctx.slot`` and ``ctx.produced``,
        which keeps the contract at six methods.
        """
        pipe, stages, _log = build()
        draw(pipe)
        self.assertEqual("composite", stages["composite"].seen_slots[0])
        self.assertEqual(["shadow", "visibility", "hiz", "shading", "dfao", "gtao",
                          "contact"], list(stages["composite"].seen_produced[0]),
                         "the composite was told the wrong things had run")
        self.assertEqual(list(FULL_ROUTE[:-1]),
                         list(stages["tonemap"].seen_produced[0]),
                         "the tone map was told a different frame than the one it ran on")
        self.assertEqual(["tonemap"], list(stages["tonemap"].seen_slots))
        ctx = draw(pipe)
        self.assertEqual(list(FULL_ROUTE), list(ctx.produced),
                         "the finished frame did not report what it encoded")

    def test_the_same_targets_object_reaches_every_stage(self):
        pipe, stages, _log = build()
        draw(pipe)
        seen = set(id(t) for t in stages["shading"].seen_targets)
        self.assertEqual(1, len(seen), "one frame handed out more than one target set")
        self.assertIs(pipe.targets, stages["shading"].seen_targets[0])
        self.assertIs(pipe.targets, stages["tonemap"].seen_targets[0])

    def test_the_encoder_handed_to_render_is_the_one_the_stages_get(self):
        pipe, stages, _log = build()
        draw(pipe)
        self.assertEqual(1, len(set(id(e) for e in stages["tonemap"].seen_encoders)))
        self.assertIsInstance(stages["tonemap"].seen_encoders[0], RecordingEncoder)

    def test_the_frame_ends_on_the_surface_the_caller_owns(self):
        """ARP changes what is drawn, not where it is drawn (SPEC 7.1).

        The tone map has to be handed the renderer's own view, because ``read_pixels``, the
        canvas and the screenshot all look at that one object. A pipeline that wrote an
        ARP-owned target instead would produce a correct picture the tools cannot see.
        """
        pipe, stages, log = build()
        ctx = draw(pipe, log=log)
        self.assertIs(ctx.color_view, stages["tonemap"].seen_color[0])
        self.assertEqual([ctx.color_view], list(stages["tonemap"].seen_color))
        self.assertEqual(1, len(set(id(c) for c in stages["composite"].seen_color)))
        self.assertEqual("tonemap", encodes(log)[-1],
                         "the frame did not end on the pass that writes the target")
        self.assertEqual("rgba8unorm", ctx.target_format)
        self.assertEqual(1, int(ctx.srgb_target))

    def test_registration_order_does_not_reach_the_encoder(self):
        """The route comes from the slot table, not from how dev8 wrote the literal."""
        _log, stages = all_stages()
        reversed_stages = {}
        for name in reversed(pipe_mod.PASS_SLOTS):
            reversed_stages[name] = stages[name]
        pipe = make_pipeline(reversed_stages)
        draw(pipe)
        self.assertEqual(list(FULL_ROUTE), list(pipe.route))


# ---------------------------------------------------------------------------
# 2. switches
# ---------------------------------------------------------------------------


class ArpSwitchRouteTest(unittest.TestCase):
    """A disabled algorithm leaves the chain, and the route is a function of the state."""

    def test_each_switch_takes_exactly_its_own_pass_out(self):
        for key, slot in SWITCH_TO_SLOT:
            with self.subTest(switch=key):
                state = make_state(**{key: False})
                pipe, stages, log = build()
                draw(pipe, state=state)
                draw(pipe, state=state)
                log[:] = []
                draw(pipe, state=state)
                self.assertEqual([n for n in FULL_ROUTE if n != slot], encodes(log),
                                 "%s off changed more than its own pass" % key)
                self.assertEqual(0, stages[slot].ensure_calls,
                                 "%s off but the stage was still built" % slot)
                self.assertEqual(0, stages[slot].encode_calls,
                                 "%s off but the stage still encoded" % slot)

    def test_taa_off_hands_the_temporal_pass_to_smaa(self):
        state = make_state()
        state["taa.enable"] = False
        pipe, stages, log = build()
        draw(pipe, state=state)
        self.assertEqual(
            ["shadow", "visibility", "hiz", "shading", "dfao", "gtao", "contact",
             "composite", "smaa", "tonemap"], encodes(log))
        self.assertEqual(0, stages["taa"].encode_calls)

    def test_no_ao_term_at_all_skips_the_composite_instead_of_running_it_neutral(self):
        """SPEC 5.4: a term that is off must be absent, not one.

        With nothing to multiply, the composite has no pass to record; running it anyway
        would read the ``ao`` texture, which this frame never wrote, and make "the pass never
        ran" and "the pass ran on stale memory" the same picture.
        """
        state = make_state()
        for key in ("gtao.enable", "contact.enable", "dfao.enable"):
            state[key] = False
        pipe, stages, log = build()
        draw(pipe, state=state)
        self.assertEqual(
            ["shadow", "visibility", "shading", "taa", "tonemap"], encodes(log))
        self.assertEqual(0, stages["composite"].ensure_calls)
        self.assertEqual(0, stages["hiz"].ensure_calls,
                         "the pyramid was built for nobody to walk")

    def test_dfao_alone_still_composites_without_a_pyramid(self):
        """The Hi-Z build is gated on the passes that march, the composite on any term."""
        state = make_state()
        state["gtao.enable"] = False
        state["contact.enable"] = False
        pipe, _stages, log = build()
        draw(pipe, state=state)
        self.assertEqual(
            ["shadow", "visibility", "shading", "dfao", "composite", "taa", "tonemap"],
            encodes(log))

    def test_one_ao_term_left_keeps_the_composite_and_the_pyramid(self):
        state = make_state()
        state["gtao.enable"] = False
        pipe, _stages, log = build()
        draw(pipe, state=state)
        self.assertEqual(
            ["shadow", "visibility", "hiz", "shading", "dfao", "contact", "composite",
             "taa", "tonemap"], encodes(log))

    def test_the_same_state_walks_the_same_route_for_twenty_frames(self):
        """No frame-dependendent route: a reader can reproduce a frame from the switches."""
        pipe, _stages, _log = build()
        routes = []
        for _index in range(20):
            draw(pipe)
            routes.append(pipe.route)
        self.assertEqual(1, len(set(routes)), "the route moved between identical frames")
        self.assertEqual(list(FULL_ROUTE), list(routes[0]))

    def test_a_switch_change_reroutes_on_the_very_next_frame(self):
        pipe, _stages, _log = build()
        draw(pipe)
        state = make_state()
        state["shadow.enable"] = False
        draw(pipe, state=state)
        self.assertNotIn("shadow", pipe.route)
        draw(pipe)
        self.assertIn("shadow", pipe.route, "a switch that came back did not re-enter")

    def test_plan_answers_the_route_without_touching_a_stage(self):
        """``plan`` is the route a frame will take, readable before the frame is drawn.

        The panel and the CLI report what a switch does without encoding a frame, which only
        works if the decision is a separate call.
        """
        pipe, _stages, log = build()
        merged = make_state()
        merged["shadow.enable"] = False
        ctx = ctx_mod.ArpFrameContext(state=arp_params.normalize(merged),
                                      width=WIDTH, height=HEIGHT,
                                      color_view="v")
        planned = [r.name for r in pipe.plan(ctx) if r.in_route and r.stage is not None]
        self.assertEqual([n for n in FULL_ROUTE if n != "shadow"], planned)
        self.assertEqual([], log, "planning encoded something")

    def test_shadow_resolution_and_dfao_resolution_are_extent_keys(self):
        """A new map size is a new set: SPEC 5.2's "size changed, rebuild" reads both."""
        pipe, _stages, _log = build()
        draw(pipe)
        first = pipe._pool.live
        state = make_state()
        state["shadow.resolution"] = 1024
        draw(pipe, state=state)
        self.assertIsNot(first, pipe._pool.live, "a new shadow edge reused the old map")
        state2 = make_state()
        state2["dfao.resolution"] = 128
        draw(pipe, state=state2)
        self.assertIsNot(first, pipe._pool.live)
        self.assertEqual(3, pipe._pool.set_creates)


# ---------------------------------------------------------------------------
# 3. a failure costs one pass
# ---------------------------------------------------------------------------


class ArpFailureTest(unittest.TestCase):
    """One bad pass costs that pass (SPEC 6.2), and says so in one line."""

    def test_a_failing_stage_does_not_stop_the_frame(self):
        pipe, stages, log = build(fail=["gtao"])
        draw(pipe)
        self.assertEqual(list(FULL_ROUTE), encodes(log),
                         "a failure in gtao changed who else encoded")
        self.assertEqual(1, stages["tonemap"].encode_calls,
                         "the frame never reached the display encode")

    def test_the_failure_leaves_exactly_one_note_naming_the_pass(self):
        pipe, _stages, _log = build(fail=["shadow"])
        draw(pipe)
        hits = [n for n in pipe.notes() if "skipped after a failure" in n]
        self.assertEqual(1, len(hits), "notes() was %s" % pipe.notes())
        note = hits[0]
        self.assertEqual(note, note.strip())
        self.assertNotIn("\n", note)
        self.assertNotIn("\r", note)
        self.assertTrue(note.isascii(), "a note must be ASCII for the reply envelope")
        self.assertIn("shadow", note)
        self.assertIn("RuntimeError", note, "the note lost the exception type")
        self.assertIn("encode exploded in shadow", note, "the note lost the reason")

    def test_the_failed_pass_is_the_only_one_leaveable_the_route(self):
        for slot in FULL_ROUTE:
            with self.subTest(slot=slot):
                pipe, stages, _log = build(fail=[slot])
                draw(pipe)
                self.assertEqual(1, stages[slot].encode_calls,
                                 "%s raised without trying to encode" % slot)
                self.assertNotIn(slot, pipe.route, "%s stayed in the route" % slot)
                self.assertEqual([n for n in FULL_ROUTE if n != slot], list(pipe.route),
                                 "%s failed and something else was lost with it" % slot)

    def test_a_stage_that_cannot_build_is_treated_as_absent(self):
        _log, stages = all_stages()
        stages["shading"].fail_on = {("ensure", 1)}
        pipe = make_pipeline(stages)
        draw(pipe)
        self.assertNotIn("shading", pipe.route)
        self.assertIn("tonemap", pipe.route, "an unbuilt shading pass blanked the frame")
        self.assertTrue([n for n in pipe.notes()
                         if "shading" in n and "skipped after a failure" in n])

    def test_a_failure_notes_only_the_pass_that_raised(self):
        pipe, _stages, _log = build(fail=["contact"])
        draw(pipe)
        hits = [n for n in pipe.notes() if "skipped after a failure" in n]
        self.assertEqual(1, len(hits))
        self.assertIn("contact", hits[0])
        for other in ("shadow", "gtao", "composite", "tonemap"):
            self.assertNotIn("pass %s skipped" % other, " ".join(pipe.notes()))

    def test_the_next_frame_tries_the_pass_again(self):
        """A note is for this frame; a stage is not blacklisted for the session.

        The reported failure is usually one parameter combination or a device object an
        asset retired, both of which can stop being true while the switches stay put. A
        pipeline that gave up would need a further switch change to recover.
        """
        log, stages = all_stages()
        stages["gtao"].fail_on = {("encode", 1)}
        pipe = make_pipeline(stages)
        draw(pipe, log=log)
        self.assertNotIn("gtao", pipe.route)
        draw(pipe, log=log)
        self.assertIn("gtao", pipe.route, "one failure retired the pass for good")
        self.assertEqual(2, stages["gtao"].encode_calls)
        self.assertEqual(0, len([n for n in pipe.notes()
                                 if "skipped after a failure" in n]),
                         "a clean frame still carried the old failure note")

    def test_a_note_survives_a_non_string_and_a_non_ascii_reason(self):
        log, stages = all_stages()

        class _Odd(Exception):
            def __str__(self):
                return "line one\n\tline two  with a non ascii mark"

        stages["contact"].fail_on = {("encode", 1)}
        stages["contact"].boom = _Odd
        pipe = make_pipeline(stages)
        draw(pipe, log=log)
        hits = [n for n in pipe.notes() if "skipped after a failure" in n]
        self.assertEqual(1, len(hits))
        self.assertTrue(hits[0].isascii(), hits[0])
        self.assertNotIn("\n", hits[0])
        self.assertIn("_Odd", hits[0])

    def test_a_stage_that_reports_notes_has_them_forwarded_once(self):
        log, stages = all_stages()
        stages["hiz"].notes_given = ["arp: hiz capped at 6 levels"]
        pipe = make_pipeline(stages)
        draw(pipe, log=log)
        draw(pipe, log=log)
        hits = [n for n in pipe.notes() if "hiz capped" in n]
        self.assertEqual(1, len(hits), "a stage note was lost or repeated")

    def test_a_stage_note_on_a_skipped_pass_is_still_read(self):
        """A pass that did not run can still say why, and the frame reports it.

        dev4's shadow stage is expected to explain a declined filter choice from ``notes()``
        even on a frame where the shadow pass itself is switched off.
        """
        log, stages = all_stages()
        state = make_state()
        state["shadow.enable"] = False
        stages["shadow"].notes_given = ["arp: shadow filter needs a map"]
        pipe = make_pipeline(stages)
        draw(pipe, state=state, log=log)
        self.assertTrue([n for n in pipe.notes() if "shadow filter needs a map" in n])


# ---------------------------------------------------------------------------
# 4. convergence
# ---------------------------------------------------------------------------


class ArpConvergenceTest(unittest.TestCase):
    """"Frames still needed", the number the viewport pump is allowed to read."""

    def test_the_countdown_starts_at_the_budget_and_reaches_zero(self):
        pipe, _stages, _log = build()
        self.assertEqual(0, pipe.convergence_frames_needed(),
                         "a pipeline that never drew asked for frames")
        seen = []
        for _index in range(pipe_mod.ARP_CONVERGENCE_FRAMES):
            draw(pipe)
            seen.append(pipe.convergence_frames_needed())
        self.assertEqual(pipe_mod.ARP_CONVERGENCE_FRAMES - 1, seen[0])
        self.assertEqual(0, seen[-1], "the accumulation never reported converged")
        self.assertEqual(list(range(pipe_mod.ARP_CONVERGENCE_FRAMES - 1, -1, -1)), seen,
                         "the countdown was not monotonic by one")

    def test_no_frames_are_asked_for_when_the_accumulator_is_off(self):
        state = make_state()
        state["taa.enable"] = False
        pipe, _stages, _log = build()
        for _index in range(4):
            draw(pipe, state=state)
        self.assertEqual(0, pipe.convergence_frames_needed())

    def test_no_frames_are_asked_for_without_a_temporal_stage(self):
        """A session that has not wired the TAA pass must not pump frames for it."""
        _log, stages = all_stages()
        del stages["taa"]
        pipe = make_pipeline(stages)
        for _index in range(3):
            draw(pipe)
        self.assertEqual(0, pipe.convergence_frames_needed())

    def test_a_failed_temporal_pass_restarts_the_countdown(self):
        log, stages = all_stages()
        stages["taa"].fail_on = {("encode", 2)}
        pipe = make_pipeline(stages)
        draw(pipe, log=log)
        self.assertEqual(1, pipe._history_frames)
        draw(pipe, log=log)
        self.assertEqual(0, pipe._history_frames,
                         "a failed TAA frame counted as one more sample")
        self.assertEqual(pipe_mod.ARP_CONVERGENCE_FRAMES,
                         pipe.convergence_frames_needed(),
                         "the pump was told the image was converged")
        draw(pipe, log=log)
        self.assertEqual(1, pipe._history_frames, "the restart did not begin at one again")

    def test_the_number_is_reported_inside_the_stats_section(self):
        pipe, _stages, _log = build()
        draw(pipe)
        data = pipe.arp_stats()
        self.assertEqual(pipe_mod.ARP_CONVERGENCE_FRAMES - 1,
                         data["convergence_frames_needed"])
        self.assertEqual(pipe_mod.ARP_CONVERGENCE_FRAMES, data["convergence_frames"])
        self.assertEqual(1, data["history_frames"])
        self.assertTrue(data["history_valid"])


# ---------------------------------------------------------------------------
# 5. teardown
# ---------------------------------------------------------------------------


class ArpDisposeTest(unittest.TestCase):
    """A disposed pipeline refuses work loudly and releases each stage exactly once."""

    def test_dispose_reaches_every_stage_object_once(self):
        """One object may hold several slots, and it is released once.

        dev5's post module is expected to cover the composite, the temporal pass and the tone
        map. Three ``dispose`` calls on it either double-free a pipeline or force the stage
        to be written defensively, which is a worse contract than calling it once.
        """
        log, stages = all_stages()
        shared = StubStage("post", log)
        for name in ("composite", "taa", "smaa", "tonemap"):
            stages[name] = shared
        pipe = make_pipeline(stages)
        pipe.dispose()
        self.assertEqual(1, shared.dispose_calls,
                         "a multi-slot stage was disposed %d times" % shared.dispose_calls)
        for name in ("shadow", "visibility", "hiz", "shading", "dfao", "gtao", "contact"):
            self.assertEqual(1, stages[name].dispose_calls, name)

    def test_a_frame_after_dispose_is_refused_with_a_named_reason(self):
        pipe, _stages, _log = build()
        draw(pipe)
        pipe.dispose()
        with self.assertRaises(pipe_mod.ArpPipelineError) as caught:
            draw(pipe)
        message = str(caught.exception)
        self.assertTrue(message.isascii(), message)
        self.assertNotIn("\n", message)
        self.assertIn("disposed", message)
        self.assertEqual(0, pipe.convergence_frames_needed())

    def test_the_other_entry_points_are_refused_after_dispose_too(self):
        pipe, _stages, _log = build()
        pipe.dispose()
        for call in (pipe.reset, lambda: pipe.set_extent(10, 10),
                     lambda: pipe.release_views(),
                     lambda: pipe.set_stage("shadow", StubStage("x", []))):
            with self.assertRaises(pipe_mod.ArpPipelineError):
                call()

    def test_dispose_is_idempotent_and_reaches_the_pool(self):
        pipe, stages, _log = build()
        draw(pipe)
        pool = pipe._pool
        pipe.dispose()
        pipe.dispose()
        self.assertEqual(1, stages["shadow"].dispose_calls)
        self.assertTrue(pool.disposed, "the target pool outlived the pipeline")
        self.assertTrue(pipe.disposed)

    def test_a_stage_that_raises_in_dispose_does_not_stop_the_others(self):
        log, stages = all_stages()
        stages["shadow"].fail_on = {("dispose", 1)}
        pipe = make_pipeline(stages)
        pipe.dispose()
        self.assertEqual(1, stages["visibility"].dispose_calls,
                         "one bad dispose cancelled the rest of the teardown")
        self.assertTrue([n for n in pipe.notes() if "dispose" in n])

    def test_an_unregistered_slot_and_an_unknown_name_are_refused(self):
        pipe, _stages, _log = build()
        self.assertIsNone(pipe.stage("nope"))
        with self.assertRaises(pipe_mod.ArpPipelineError):
            pipe.set_stage("not_a_slot", StubStage("x", []))
        with self.assertRaises(pipe_mod.ArpPipelineError):
            pipe.set_stage("shadow", object())

    def test_a_pipeline_needs_a_device(self):
        with self.assertRaises(pipe_mod.ArpPipelineError):
            pipe_mod.AdvRenderPipeline(None)


# ---------------------------------------------------------------------------
# 6. history and resize
# ---------------------------------------------------------------------------


class ArpHistoryTest(unittest.TestCase):
    """SPEC 5.2: resize, switch change and a camera jump all clear the history."""

    def test_a_resize_rebuilds_the_targets_and_clears_the_history(self):
        pipe, stages, _log = build()
        draw(pipe)
        draw(pipe)
        self.assertEqual(2, pipe._history_frames)
        self.assertTrue(pipe.targets.history_valid, "the history was never accepted")
        first = pipe.targets
        draw(pipe, width=OTHER_WIDTH, height=OTHER_HEIGHT)
        self.assertIsNot(first, pipe.targets, "an extent change reused one target set")
        self.assertEqual((OTHER_WIDTH, OTHER_HEIGHT),
                         (pipe.targets.width, pipe.targets.height))
        self.assertEqual(2, pipe._pool.set_creates, "a new extent did not allocate")
        self.assertEqual(1, pipe._history_frames,
                         "the new extent resumed the old accumulation")
        self.assertIn("resize", pipe._resets, "a resize was not recorded as a reset reason")
        self.assertIn("resize", "+".join(stages["taa"].reset_calls),
                      "the temporal stage was never told to drop its cache")
        self.assertFalse(first.history_valid,
                         "the retired extent kept a history the next visit would read")

    def test_a_switch_change_resets_a_shared_stage_once(self):
        log, stages = all_stages()
        shared = StubStage("post", log)
        for name in ("composite", "taa", "tonemap"):
            stages[name] = shared
        pipe = make_pipeline(stages)
        draw(pipe, log=log)
        state = make_state()
        state["shadow.enable"] = False
        log[:] = []
        draw(pipe, state=state, log=log)
        self.assertEqual(["parameter change"], shared.reset_calls,
                         "a shared stage was reset once per slot")
        self.assertEqual(0, shared.dispose_calls)

    def test_a_camera_revision_change_clears_the_history(self):
        """A moved camera is a history action; section 7 pins that it is not a cache action.

        The assertion that used to close this case -- that the temporal stage was handed a
        ``"camera revision"`` reset -- was the single-action shape, and it asked a stage to
        throw away a product for the one change that cannot reach it. The history half stays
        exactly as demanding as it was.
        """
        pipe, stages, _log = build()
        draw(pipe, camera_revision=1)
        draw(pipe, camera_revision=1)
        self.assertEqual(2, pipe._history_frames)
        draw(pipe, camera_revision=2)
        self.assertEqual(1, pipe._history_frames)
        self.assertEqual([False, True, False], stages["taa"].seen_history,
                         "the frame after a camera jump read the pre-jump history")
        self.assertEqual(["camera revision"], list(pipe._resets))

    def test_a_scene_revision_change_clears_the_history(self):
        pipe, stages, _log = build()
        draw(pipe, scene_revision=4)
        draw(pipe, scene_revision=4)
        self.assertEqual(2, pipe._history_frames)
        draw(pipe, scene_revision=5)
        self.assertEqual(1, pipe._history_frames)
        self.assertIn("scene revision", stages["shadow"].reset_calls,
                      "the shadow cache was not told the scene it was painted for is gone")

    def test_an_explicit_reset_drops_the_accumulation_without_reallocating(self):
        pipe, _stages, _log = build()
        draw(pipe)
        draw(pipe)
        created = pipe._pool.set_creates
        pipe.reset("caller asked")
        self.assertEqual(0, pipe._history_frames)
        draw(pipe)
        self.assertEqual(created, pipe._pool.set_creates,
                         "a reset threw away textures it had no reason to touch")
        self.assertEqual(1, pipe._history_frames)

    def test_reset_history_on_the_context_is_consumed_once(self):
        pipe, _stages, _log = build()
        draw(pipe)
        ctx = draw(pipe)
        self.assertEqual(2, pipe._history_frames)
        ctx.reset_history = True
        pipe.render(RecordingEncoder(), ctx)
        self.assertEqual(1, pipe._history_frames)
        self.assertFalse(ctx.reset_history, "the flag was not consumed")
        pipe.render(RecordingEncoder(), ctx)
        self.assertEqual(2, pipe._history_frames, "the restart lasted one frame only")

    def test_a_frame_without_a_temporal_pass_never_marks_history_valid(self):
        state = make_state()
        state["taa.enable"] = False
        pipe, _stages, _log = build()
        for _index in range(3):
            draw(pipe, state=state)
        self.assertFalse(pipe.targets.history_valid)
        self.assertEqual(0, pipe._history_frames)
        self.assertEqual("no temporal pass in the frame", pipe.targets.history_reason)

    def test_the_history_buffers_alternate_and_carry_the_pre_tone_image(self):
        pipe, stages, _log = build()
        pairs = []
        for _index in range(4):
            draw(pipe)
            pairs.append(pipe.targets.history_flip)
        self.assertEqual([True, False, True, False], pairs,
                         "the double buffer did not alternate")
        self.assertEqual(4, stages["taa"].encode_calls)
        self.assertEqual([False, True, True, True], stages["taa"].seen_history,
                         "a frame after the first read an empty history")

    def test_set_extent_resets_without_waiting_for_a_frame(self):
        pipe, stages, _log = build()
        draw(pipe)
        pipe.set_extent(OTHER_WIDTH, OTHER_HEIGHT)
        self.assertIn("resize", pipe._resets)
        self.assertEqual(["resize"], stages["gtao"].reset_calls)
        self.assertEqual(0, pipe._history_frames)
        self.assertEqual(1, len(pipe._pool.history_clears))


# ---------------------------------------------------------------------------
# 7. the two reset actions
# ---------------------------------------------------------------------------


def _caster_set(count):
    """A draw set the shadow reuse key can name, with no device and no buffer behind it."""
    return types.SimpleNamespace(
        records=tuple(range(count)),
        table_buffer=object(), vertex_buffer=object(), index_buffer=object())


class ArpResetSplitTest(unittest.TestCase):
    """SPEC 5.2 split in two: clearing the temporal history, and dropping the caches.

    The pipeline used to answer every invalidation reason with the same action, so an orbit --
    which moves the camera and nothing a cached product is a function of -- discarded a painted
    shadow map, a built bind group and a filled DFAO volume along with the accumulated image.
    These cases pin the two actions apart on the reason each one earns, on the report that has
    to say which of them ran, and on the product whose survival is the actual risk: the shadow
    map, keyed on light and caster set, which has to survive an orbit and must not survive a
    new caster.

    Device free. ``content_revision`` on the context is the seam's contract, pinned in
    ``tests/test_advrender_seam.py``: the renderer moves ``scene_revision`` for a camera push
    because the camera owns 36 lanes of the frame uniform, and leaves the content counter
    alone for it.
    """

    def test_a_camera_only_frame_clears_history_and_calls_no_stage_reset(self):
        pipe, stages, _log = build()
        draw(pipe, scene_revision=1, camera_revision=1, content_revision=1)
        draw(pipe, scene_revision=1, camera_revision=1, content_revision=1)
        self.assertEqual(2, pipe._history_frames)
        # The orbit: the camera counter moves, and the whole-block counter moves with it
        # because the camera shares the uniform. The content counter does not move.
        draw(pipe, scene_revision=2, camera_revision=2, content_revision=1)
        self.assertEqual(1, pipe._history_frames,
                         "a camera move kept the accumulation across the move")
        self.assertEqual(["camera revision"], list(pipe._resets))
        self.assertEqual(1, len(pipe._pool.history_clears),
                         "the history pair was not invalidated for the camera move")
        for name, stage in stages.items():
            self.assertEqual([], stage.reset_calls,
                             "slot %s was told to drop its cache for a camera move" % name)
        stats = pipe.arp_stats()
        self.assertEqual(1, stats["history_clears"], "the history clear went uncounted")
        self.assertEqual(0, stats["cache_drops"], "a camera move counted as a cache drop")
        self.assertEqual({"reasons": "camera revision", "caches": ""}, stats["last_reset"])

    def test_a_light_move_clears_the_history_and_drops_the_caches(self):
        """``light.dir`` is lane 36 or higher, so it is content: both actions run."""
        pipe, stages, _log = build()
        draw(pipe, scene_revision=1, camera_revision=1, content_revision=1)
        draw(pipe, scene_revision=2, camera_revision=1, content_revision=2)
        self.assertEqual(1, pipe._history_frames)
        self.assertEqual(1, len(pipe._pool.history_clears))
        for name in ("shadow", "taa", "gtao", "composite"):
            self.assertEqual(["content revision+scene revision"], stages[name].reset_calls,
                             "slot %s kept its cache across a content change" % name)
        stats = pipe.arp_stats()
        self.assertEqual(1, stats["history_clears"])
        self.assertEqual(1, stats["cache_drops"])

    def test_a_resize_clears_the_history_and_drops_the_caches(self):
        pipe, stages, _log = build()
        draw(pipe, scene_revision=1, camera_revision=1, content_revision=1)
        draw(pipe, scene_revision=1, camera_revision=1, content_revision=1,
             width=OTHER_WIDTH, height=OTHER_HEIGHT)
        self.assertEqual(1, pipe._history_frames)
        self.assertEqual(["resize"], stages["shadow"].reset_calls,
                         "a new extent left the shadow map keyed to the old one")
        self.assertEqual(["resize"], stages["taa"].reset_calls)
        stats = pipe.arp_stats()
        self.assertEqual(1, stats["history_clears"])
        self.assertEqual(1, stats["cache_drops"],
                         "a resize cleared the history without dropping a cache")

    def test_the_two_actions_are_recorded_in_two_different_strings(self):
        """An action that did not run must not be reported, and one that did must be.

        The pool's reason names every invalidation the frame saw. The string a stage receives
        names only the cache-dropping ones, so ``"camera revision"`` on its own can only be
        read as "history cleared, caches kept", and a frame that did both says both.
        """
        pipe, stages, _log = build()
        draw(pipe, scene_revision=1, camera_revision=1, content_revision=1)
        draw(pipe, scene_revision=1, camera_revision=2, content_revision=1)
        draw(pipe, scene_revision=1, camera_revision=3, content_revision=1,
             width=OTHER_WIDTH, height=OTHER_HEIGHT)
        self.assertEqual(["camera revision", "camera revision+resize"],
                         pipe._pool.history_clears,
                         "the history report lost which frame had only moved the camera")
        self.assertEqual(["resize"], stages["shadow"].reset_calls,
                         "the stage report named a cache drop the camera alone did not earn")
        stats = pipe.arp_stats()
        self.assertEqual(2, stats["history_clears"])
        self.assertEqual(1, stats["cache_drops"])
        self.assertEqual({"reasons": "camera revision+resize", "caches": "resize"},
                         stats["last_reset"])

    def test_a_caller_request_and_a_parameter_change_both_drop_caches(self):
        """The two reasons left, both of which the revision counters cannot localise."""
        pipe, stages, _log = build()
        draw(pipe, scene_revision=1, camera_revision=1, content_revision=1)
        ctx = draw(pipe, scene_revision=1, camera_revision=1, content_revision=1)
        ctx.reset_history = True
        pipe.render(RecordingEncoder(), ctx)
        self.assertEqual(["caller request"], stages["shadow"].reset_calls)
        self.assertEqual(1, pipe.arp_stats()["cache_drops"])
        state = make_state()
        state["shadow.mode"] = "vsm"
        draw(pipe, state=state, scene_revision=1, camera_revision=1, content_revision=1)
        self.assertEqual(["caller request", "parameter change"],
                         stages["shadow"].reset_calls,
                         "a switch change never reached the shadow cache")
        self.assertEqual(2, pipe.arp_stats()["cache_drops"])

    def test_a_scene_move_the_content_counter_cannot_explain_still_drops_caches(self):
        """The conservative edge of the table, in both directions it has to be conservative.

        A context that reports no content revision (``-1``, the pre-split shape) resolves
        through ``cache_revision_of`` to ``scene_revision``, so a moved scene has no narrower
        story and keeps the full action. A context that DOES report one, with the scene moved
        and neither the camera nor the content to account for it, is a frame whose counters
        disagree -- and a disagreement is not a licence to keep a cache.
        """
        for label, over in (("unreported", {}), ("unexplained", {"content_revision": 1})):
            pipe, stages, _log = build()
            draw(pipe, scene_revision=1, camera_revision=1, **over)
            draw(pipe, scene_revision=5, camera_revision=1, **over)
            self.assertEqual(["scene revision"], stages["shadow"].reset_calls,
                             "%s: a scene move with no content story dropped nothing" % label)
            self.assertEqual(1, pipe.arp_stats()["cache_drops"],
                             "%s: the cache drop went uncounted" % label)

    def test_every_reason_the_pipeline_emits_is_classified_by_name(self):
        """An unclassified reason drops caches, and the table is the audit trail of that.

        ``RESET_ACTIONS`` is the one place the classification is written down. A reason added
        to ``_sync_state`` without a row keeps today's behaviour by default, and this case is
        what stops the table from quietly drifting away from the names the method emits.
        """
        self.assertEqual(
            set(("parameter change", "scene revision", "content revision",
                 "camera revision", "resize", "caller request")),
            set(pipe_mod.RESET_ACTIONS),
            "the reset action table no longer names every reason _sync_state can emit")
        self.assertFalse(pipe_mod.RESET_ACTIONS["camera revision"],
                         "a camera move is back to dropping caches")
        self.assertTrue(pipe_mod.reset_drops_caches("a name nobody classified"),
                        "an unknown reason stopped dropping caches by default")

    def test_the_shadow_key_survives_an_orbit_and_repaints_for_a_new_caster(self):
        """The product the split exists for, on the key ``encode`` actually compares.

        :meth:`ShadowStage.encode` skips the paint while :meth:`ShadowStage._cache_key` repeats,
        and the revision member of that key is ``context.cache_revision_of``. So a camera push
        cannot move it -- and the caster set and the light are members in their own right, so
        they still can. Were that second half false the split would not be a cache that
        survived, it would be a shadow map painted for a scene that is gone.
        """
        from atreeviewer.render.advrender import shadow as shadow_mod
        stage = shadow_mod.ShadowStage(object(), adapter=None)
        state = make_state()
        lit_elsewhere = dict(state)
        lit_elsewhere["light.dir"] = (0.2, 1.0, 0.35)
        edge = stage.map_edge(None, 1024)

        def key(content, camera, draws, at=state):
            return stage._cache_key(
                ctx_mod.cache_revision_of(types.SimpleNamespace(
                    scene_revision=content + camera, content_revision=content)),
                at, (0.0, 0.0, 0.0), 1.0, draws, None, edge)

        casters = _caster_set(3)
        orbit = key(7, 2, casters)
        self.assertEqual(key(7, 3, casters), orbit,
                         "a camera push moved the shadow reuse key, so an orbit repaints")
        self.assertEqual(key(7, 9, casters), orbit,
                         "the reuse of a map depends on how far the camera went")
        self.assertNotEqual(key(8, 3, casters), orbit,
                            "a content move changed no shadow key")
        self.assertNotEqual(key(7, 3, _caster_set(4)), orbit,
                            "a draw set that gained a caster reused the old shadow map")
        self.assertNotEqual(key(7, 3, casters, at=lit_elsewhere), orbit,
                            "a moved light reused a map painted along the old axis")

    def test_a_camera_only_frame_leaves_no_cache_dropped_note(self):
        """The notes lane is the product-visible half of the honesty requirement.

        ``ShadowStage.reset`` appends "shadow map cache dropped: <reason>" only when it had a
        key to lose, and the pipeline forwards stage notes into ``notes()``. An orbit reaches
        no ``reset``, so it cannot leave a line claiming a drop; a content change reaches one,
        and the line has to be there.
        """
        class _Noting(StubStage):
            def reset(self, reason):
                StubStage.reset(self, reason)
                self.notes_given.append("map cache dropped: %s" % reason)

        log = []
        stage = _Noting("shadow", log)
        pipe = make_pipeline({"shadow": stage})
        draw(pipe, scene_revision=1, camera_revision=1, content_revision=1, log=log)
        draw(pipe, scene_revision=1, camera_revision=2, content_revision=1, log=log)
        self.assertEqual([], [line for line in pipe.notes() if "dropped" in line],
                         "an orbit reported a cache drop the split says never happened")
        draw(pipe, scene_revision=2, camera_revision=2, content_revision=2, log=log)
        self.assertEqual(["map cache dropped: content revision+scene revision"],
                         [line for line in pipe.notes() if "dropped" in line],
                         "a content drop left the note lane silent")


# ---------------------------------------------------------------------------
# 8. reporting surface
# ---------------------------------------------------------------------------


class ArpReportTest(unittest.TestCase):
    """What ``fidelity_notes()["arp"]`` and ``stats()["arp"]`` are allowed to claim."""

    def test_the_two_inert_switches_are_explained_not_ignored(self):
        pipe, _stages, _log = build()
        draw(pipe)
        notes = pipe.notes()
        channel = [n for n in notes if "channel" in n]
        overlay = [n for n in notes if "overlay" in n]
        self.assertEqual(1, len(channel), notes)
        self.assertEqual(1, len(overlay), notes)
        self.assertIn("visibility buffer", channel[0],
                      "the channel note does not say why the code is unused")
        self.assertIn("pass B", overlay[0],
                      "the overlay note does not say where overlays are recorded")

    def test_the_notes_are_stable_across_frames(self):
        pipe, _stages, _log = build()
        draw(pipe)
        once = list(pipe.notes())
        draw(pipe)
        self.assertEqual(once, list(pipe.notes()), "a note appeared or vanished per frame")

    def test_every_encoded_pass_reports_a_cpu_time_and_the_clock_says_cpu(self):
        pipe, _stages, _log = build()
        draw(pipe)
        data = pipe.arp_stats()
        self.assertEqual("cpu", data["timing"])
        self.assertEqual(sorted(pipe_mod.PASS_SLOTS), sorted(data["passes"].keys()))
        for name in FULL_ROUTE:
            entry = data["passes"][name]
            self.assertTrue(entry["encoded"], name)
            self.assertIsInstance(entry["cpu_ms"], float, name)
            self.assertGreaterEqual(entry["cpu_ms"], 0.0, name)
            self.assertEqual(1, entry["encodes"], name)
        self.assertFalse(data["passes"]["smaa"]["encoded"])
        self.assertIn("taa", data["passes"]["smaa"]["last_reason"])
        self.assertGreaterEqual(data["cpu_ms"], 0.0)

    def test_a_switched_off_pass_costs_no_cpu_time_and_carries_a_reason(self):
        state = make_state()
        state["shadow.enable"] = False
        pipe, _stages, _log = build()
        draw(pipe, state=state)
        entry = pipe.arp_stats()["passes"]["shadow"]
        self.assertFalse(entry["in_route"])
        self.assertEqual(0.0, entry["cpu_ms"])
        self.assertEqual("off: shadow.enable is false", entry["last_reason"])
        self.assertEqual(1, entry["skips"])

    def test_the_stats_section_carries_the_frame_and_the_stage_counts(self):
        log, stages = all_stages()
        stages["gtao"].stats_given = {"gtao_samples": 16}
        pipe = make_pipeline(stages)
        draw(pipe, log=log)
        data = pipe.arp_stats()
        self.assertEqual(1, data["frames"])
        self.assertEqual(list(FULL_ROUTE), data["route"])
        self.assertEqual(list(FULL_ROUTE), data["produced"])
        self.assertEqual({"gtao_samples": 16}, data["stages"]["gtao"])
        self.assertIn("targets", data)
        self.assertIsInstance(data["cpu_ms"], float)

    def test_a_stage_whose_stats_raise_is_reported_rather_than_lost(self):
        log, stages = all_stages()
        # The frame's own report is the first ``stats()`` call and the explicit read the
        # second, so a stage that cannot answer either is what the section has to show.
        stages["dfao"].fail_on = {("stats", 1), ("stats", 2)}
        pipe = make_pipeline(stages)
        draw(pipe, log=log)
        data = pipe.arp_stats()
        self.assertIn("error", data["stages"]["dfao"])
        self.assertIn("RuntimeError", data["stages"]["dfao"]["error"])
        self.assertTrue(data["enabled"])
        self.assertEqual({"passes": 1}, data["stages"]["gtao"])

    def test_the_route_row_reaches_a_stage_that_asks_for_it(self):
        """The keying of one object's report under four slots is the pipeline's job.

        ``stage_stats`` and the frame report are the two readers, and both hand the stage the
        slot's own row, so a shared stage can separate the counters its passes produced from
        the ones a sibling shares its dict with. An ``encodes``-counting row is the pipeline's
        existing claim, quoted rather than reinvented.
        """
        stage = _RowTakingStage("smaa", [])
        pipe, _stages, _log = build(stages={"smaa": stage})
        draw(pipe)
        off = pipe.arp_stats()["stages"]["smaa"]["row"]
        self.assertFalse(off["in_route"], off)
        self.assertIn("taa", off["last_reason"], off)
        state = make_state()
        state["taa.enable"] = False
        draw(pipe, state=state)
        on = pipe.arp_stats()["stages"]["smaa"]["row"]
        self.assertTrue(on["in_route"], on)
        # ``last_reason`` is a lane's last STATED reason and survives the way back into the
        # route; the row hands it over unchanged and ``stages.SlotAccount`` decides what to do
        # with it, which is the division these two files keep.
        self.assertIn("taa", on["last_reason"], on)
        self.assertEqual(on, pipe.stage_stats()["smaa"]["row"],
                         "an explicit read and the frame report answered differently")
        # Every read of a frame is handed that frame's row, and nothing else: the frame report
        # ``render`` returns, the explicit ``arp_stats`` and ``stage_stats`` reads all agree.
        self.assertIn(off, stage.seen_rows, stage.seen_rows)
        self.assertEqual(on, stage.seen_rows[-1], stage.seen_rows)
        self.assertEqual([off, off, on, on, on], stage.seen_rows, stage.seen_rows)

    def test_a_stage_without_the_door_is_called_exactly_as_before(self):
        """A plain stage keeps its own ``stats`` and is not handed a row it cannot read."""
        log, stages = all_stages()
        pipe = make_pipeline(stages)
        draw(pipe)
        data = pipe.arp_stats()
        self.assertEqual({"passes": 1}, data["stages"]["gtao"], data["stages"]["gtao"])
        self.assertEqual(data["stages"], pipe.stage_stats(),
                         "the two readers disagree about an unshared stage")

    def test_a_missing_stage_is_reported_once_and_the_frame_still_runs(self):
        log, stages = all_stages()
        del stages["shadow"]
        del stages["dfao"]
        pipe = make_pipeline(stages)
        draw(pipe, log=log)
        self.assertNotIn("shadow", encodes(log))
        self.assertIn("tonemap", encodes(log))
        notes = pipe.notes()
        self.assertEqual(1, len([n for n in notes if "shadow" in n]), notes)
        self.assertIn("not available", " ".join(notes))

    def test_render_returns_the_same_section_as_arp_stats(self):
        pipe, _stages, _log = build()
        returned = pipe.render(RecordingEncoder(), _context())
        self.assertEqual(returned["frames"], pipe.arp_stats()["frames"])
        self.assertEqual(returned["route"], pipe.arp_stats()["route"])

    def test_a_frame_without_a_color_target_is_refused_before_anything_is_encoded(self):
        """ARP writes the existing single-sample target, so it has to be told which one.

        A frame that allocated its own would put the picture somewhere ``read_pixels``, the
        canvas and the screenshot do not look, which is the parity break SPEC 7.1 forbids.
        """
        pipe, stages, _log = build()
        ctx = _context()
        ctx.color_view = None
        with self.assertRaises(pipe_mod.ArpPipelineError) as caught:
            pipe.render(RecordingEncoder(), ctx)
        self.assertIn("color target", str(caught.exception))
        self.assertEqual([], encodes(_log_of(stages)))

    def test_a_frame_without_an_extent_is_refused(self):
        pipe, _stages, _log = build()
        ctx = _context()
        ctx.width = 0
        ctx.height = 0
        pipe._width = pipe._height = 0
        with self.assertRaises(pipe_mod.ArpPipelineError):
            pipe.render(RecordingEncoder(), ctx)

    def test_a_none_encoder_or_a_none_context_is_refused(self):
        """Both arguments are needed before a line of anything, so both are checked first.

        A ``None`` encoder that reached the loop would be discovered by the first pass,
        after the target set had been built, and the report would blame the stage.
        """
        pipe, stages, _log = build()
        with self.assertRaises(pipe_mod.ArpPipelineError):
            pipe.render(None, _context())
        with self.assertRaises(pipe_mod.ArpPipelineError):
            pipe.render(RecordingEncoder(), None)
        self.assertEqual([], encodes(_log_of(stages)))

    def test_a_table_that_merged_nothing_says_which_geometry_it_refused(self):
        """An empty ARP table is a frame of sky, and no stage is the one that knows why.

        Every pass is handed the table it is expected to rasterise, so a draw record that
        never made it into that table is invisible to each of them individually. Without the
        builder's own lines the whole evidence that a geometry was refused is a picture with
        nothing in it -- contract 10.71's null-read-as-zero with the roles changed, and the
        reason ``notes()`` carries the table's account and not only the stages'.
        """
        pipe, _stages, _log = build()
        draw(pipe, draws=_Table(["a geometry has no live source and its buffers carry no "
                                 "COPY_SRC, so it cannot be merged into the arp streams"]))
        hits = [n for n in pipe.notes() if "draw table" in n]
        self.assertEqual(1, len(hits), "notes() was %s" % pipe.notes())
        self.assertIn("no live source", hits[0], "the note lost the reason")
        self.assertEqual(hits[0], hits[0].strip())
        self.assertTrue(hits[0].isascii(), "a note must be ASCII for the reply envelope")

    def test_a_borrowed_table_that_cannot_report_leaves_the_frame_running(self):
        """``notes`` is a list on the object the builder returns and anything on a borrowed one."""
        pipe, _stages, log = build()
        draw(pipe, draws=object())
        self.assertEqual([], [n for n in pipe.notes() if "draw table" in n])
        self.assertEqual(list(FULL_ROUTE), encodes(log),
                         "a draw set with nothing to say stopped the passes after it")

    def test_a_repeated_table_line_is_reported_once(self):
        """A builder that says the same thing twice still describes one fact."""
        pipe, _stages, _log = build()
        note = "1 draw records were left out of the arp table this build"
        draw(pipe, draws=_Table([note, note]))
        self.assertEqual(1, len([line for line in pipe.notes()
                                 if line == "arp: draw table: " + note]),
                         "notes() was %s" % pipe.notes())


# ---------------------------------------------------------------------------
# 8. layer rules
# ---------------------------------------------------------------------------


def _source(stem: str) -> str:
    path = os.path.join(_ROOT, "atreeviewer", "render", "advrender", stem + ".py")
    with open(path, "r", encoding="ascii") as handle:
        return handle.read()


_PACKAGE = "atreeviewer.render.advrender"


def _imported(stem: str):
    """Every module path ``stem`` imports, resolved against the package it lives in.

    A relative import is resolved, not passed through: ``from .. import device`` is the
    banned module, and reading it as a name would let it through the check.
    """
    tree = ast.parse(_source(stem))
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                out.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = _PACKAGE
                for _step in range(int(node.level) - 1):
                    base = base.rpartition(".")[0]
                out.add("%s.%s" % (base, node.module) if node.module else base)
            elif node.module:
                out.add(node.module)
    return out


def _attribute_names(stem: str):
    tree = ast.parse(_source(stem))
    return set(node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute))


def _call_sites(name: str):
    """Every product file that defines or calls ``name``, as a path under ``atreeviewer``.

    Syntax, not text: ARP's modules explain the MSAA rule in their docstrings, and an
    explanation is not a second probe. Only a ``def`` by that name or a call to it is.
    """
    base = os.path.join(_ROOT, "atreeviewer")
    owners = set()
    for root, dirs, names in os.walk(base):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for fname in names:
            if not fname.endswith(".py"):
                continue
            path = os.path.join(root, fname)
            rel = os.path.relpath(path, base).replace("\\", "/")
            with open(path, "r", encoding="ascii") as handle:
                text = handle.read()
            if name not in text:
                continue  # the cheap filter; the parse below is the actual verdict
            tree = ast.parse(text)
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if node.name == name:
                        owners.add(rel)
                elif isinstance(node, ast.Call):
                    func = node.func
                    if isinstance(func, ast.Attribute) and func.attr == name:
                        owners.add(rel)
                    elif isinstance(func, ast.Name) and func.id == name:
                        owners.add(rel)
    return owners


class ArpLayerTest(unittest.TestCase):
    """The four things an ARP frame must never reach, checked where they are written."""

    def test_neither_module_imports_the_ui_or_the_core_layer(self):
        for stem in PRODUCT_FILES:
            for name in sorted(_imported(stem)):
                self.assertFalse(name.startswith("atreeviewer.ui"),
                                 "%s imports %s" % (stem, name))
                self.assertFalse(name.startswith("atreeviewer.core"),
                                 "%s imports %s" % (stem, name))

    def test_the_forbidden_render_modules_are_not_imported(self):
        for stem in PRODUCT_FILES:
            imported = _imported(stem)
            for banned in BANNED_IMPORTS:
                self.assertNotIn(banned, imported,
                                 "%s imports %s" % (stem, banned))

    def test_no_second_msaa_probe_and_no_channel_or_overlay_call(self):
        names = set()
        for stem in PRODUCT_FILES:
            names |= _attribute_names(stem)
        for forbidden in ("msaa_sample_count", "set_channel", "channel_code",
                          "set_debug_layers", "debug_layers", "common_source",
                          "read_shader"):
            self.assertNotIn(forbidden, names,
                             "%s calls %s, which ARP does not have"
                             % (" / ".join(PRODUCT_FILES), forbidden))

    def test_the_msaa_probe_still_has_the_two_call_sites_it_had(self):
        """SPEC 5.2: exactly one code path may ask whether the device takes 4x.

        ``render/device.py`` defines the probe and ``render/renderer.py`` is the only caller.
        A second probe would be a second answer to the same question, which is how the MSAA
        disagreement in the shipped pipeline started, so an ARP module that asked would be a
        bug even if the answer it got were right.
        """
        owners = _call_sites("msaa_sample_count")
        self.assertEqual({"render/device.py", "render/renderer.py"}, owners,
                         "a new file reaches the MSAA probe: %s" % sorted(owners))
        self.assertFalse([p for p in owners if p.startswith("render/advrender/")])

    def test_arp_allocates_nothing_at_construction(self):
        """SPEC 7.1: an ARP session that never drew must not have built a GPU object.

        ``_RefusingDevice`` raises on ``create_texture``, so this fails at the line that
        allocated -- which is the shape dev8's op-sequence parity test needs too.
        """
        log, stages = all_stages()
        pipe = pipe_mod.AdvRenderPipeline(_RefusingDevice(), stages=stages)
        self.assertIsNone(pipe._pool)
        self.assertIsNone(pipe.targets)
        self.assertEqual([], list(log), "constructing a pipeline reached a stage")
        stats = pipe.arp_stats()
        self.assertEqual(0, stats["frames"])
        self.assertEqual(0, stats["targets"]["resident"])
        self.assertEqual(0, stats["targets"]["texture_creates"])
        self.assertEqual({"stats"}, set(entry[0] for entry in log),
                         "a report asked a stage to do something but read its numbers")
        del log[:]
        pipe.dispose()
        self.assertEqual({"dispose"}, set(entry[0] for entry in log))
        self.assertEqual(len(stages), len(set(entry[1] for entry in log)),
                         "a stage was disposed twice, or never")

    def test_a_pipeline_rejects_a_stage_that_is_not_a_stage(self):
        """The six methods are the whole contract, and a partial object is refused early.

        Failing at ``set_stage`` names the slot that was wired wrong; failing inside
        ``render`` would cost a frame and report whichever pass happened to run first.
        """
        for member in ("ensure", "encode", "notes", "stats", "reset", "dispose"):
            pipe, stages, _log = build()
            with self.assertRaises(pipe_mod.ArpPipelineError) as caught:
                pipe.set_stage("shadow", _PartialStage(member))
            self.assertIn("shadow", str(caught.exception))
            self.assertIn(member, str(caught.exception))
            self.assertIs(stages["shadow"], pipe.stage("shadow"),
                          "a refused registration replaced the slot it refused")

    def test_a_slot_is_reachable_by_name_and_an_unknown_slot_is_refused(self):
        pipe, stages, _log = build()
        self.assertIs(stages["gtao"], pipe.stage("gtao"))
        with self.assertRaises(pipe_mod.ArpPipelineError):
            pipe.set_stage("bloom", stages["gtao"])
        pipe.set_stage("shadow", None)
        self.assertIsNone(pipe.stage("shadow"))
        draw(pipe)
        self.assertNotIn("shadow", encodes(_log))
        self.assertIn("tonemap", encodes(_log))

    def test_both_names_from_spec_1_and_spec_5_address_the_same_class(self):
        self.assertIs(pipe_mod.ArpPipeline, pipe_mod.AdvRenderPipeline)
        self.assertEqual(pipe_mod.PASS_SLOTS, tuple(pipe_mod.stage_names()))
        self.assertEqual(set(pipe_mod.CORE_SLOTS), set(pipe_mod.PASS_SLOTS)
                         & set(pipe_mod.CORE_SLOTS))


def _context(**over) -> ctx_mod.ArpFrameContext:
    ctx = ctx_mod.ArpFrameContext(
        state=arp_params.normalize(make_state()),
        scene_revision=1,
        camera_revision=1,
        frame_index=1,
        width=WIDTH,
        height=HEIGHT,
        color_view="existing-single-sample-color-view",
        target_format="rgba8unorm",
        srgb_target=1,
    )
    for key, value in over.items():
        setattr(ctx, key, value)
    return ctx


def _log_of(stages) -> list:
    """The shared log of a stage table (every stub of one run shares one list)."""
    for stage in stages.values():
        if isinstance(stage, StubStage):
            return stage.log
    return []


# ---------------------------------------------------------------------------
# 9. the target pool on a real device
# ---------------------------------------------------------------------------


class _TrackedView:
    """A view whose ``_release`` is visible to the counter."""

    def __init__(self, view, counter) -> None:
        self._view = view
        self._counter = counter
        self.released = False

    def _release(self):
        self.released = True
        self._counter.note_release()
        self._view._release()

    def __getattr__(self, name):
        return getattr(self._view, name)

    @property
    def texture(self):
        return self._view.texture


class _TrackedTexture:
    """A texture whose ``_release`` and every view it hands out are visible."""

    def __init__(self, texture, counter) -> None:
        self._texture = texture
        self._counter = counter
        self.views = []
        self.released = False

    def create_view(self, **kwargs):
        view = _TrackedView(self._texture.create_view(**kwargs), self._counter)
        self.views.append(view)
        self._counter.note_view(view)
        return view

    def _release(self):
        self.released = True
        self._counter.note_release()
        self._texture._release()

    def __getattr__(self, name):
        return getattr(self._texture, name)


class _CountingDevice:
    """Forwards to a real device and pairs every create with a release.

    The pool's own counters are one claim about residency; this is the second, independent
    one, and it is the version that catches a resource the pool forgot it owned. Same reason
    ``tests/test_render_msaa.py`` wraps a device instead of trusting a report.

    The wrapper holds weakrefs only. A strong list of created objects would itself keep every
    texture alive past ``dispose`` and turn the leak assertion into a tautology.
    """

    def __init__(self, device) -> None:
        self._device = device
        self.n_textures = 0
        self.n_views = 0
        self.n_releases = 0
        self._alive = []

    def __getattr__(self, name):
        return getattr(self._device, name)

    def create_texture(self, **kwargs):
        texture = _TrackedTexture(self._device.create_texture(**kwargs), self)
        self.n_textures += 1
        self._alive.append(weakref.ref(texture))
        return texture

    def note_view(self, view) -> None:
        self.n_views += 1
        self._alive.append(weakref.ref(view))

    def note_release(self) -> None:
        self.n_releases += 1

    @property
    def made(self) -> int:
        return self.n_textures + self.n_views

    @property
    def freed(self) -> int:
        return self.n_releases

    def live(self) -> int:
        """Tracked objects the collector still can reach."""
        return len([reference() for reference in self._alive if reference() is not None])


class ArpTargetPoolDeviceTest(unittest.TestCase):
    """SPEC 5.1 formats and SPEC 5.2 lifetime, against a driver that checks both."""

    def setUp(self):
        if _device_state().get("skip"):
            self.skipTest("no wgpu device: %s" % _device_state().get("skip"))
        self.device = _CountingDevice(_device_state()["device"])
        self.pool = ctx_mod.ArpTargetPool(self.device)

    def tearDown(self):
        # No ``gc.collect()`` here on purpose: a full collection costs more than the whole
        # device suite when the selftest heap is large, and the one case that reads object
        # lifetime (``test_no_texture_outlives_dispose``) collects where it needs it.
        self.pool.dispose()

    def acquire(self, width=WIDTH, height=HEIGHT, shadow_edge=512, field_edge=32):
        return self.pool.acquire(width, height, shadow_edge=shadow_edge,
                                 field_edge=field_edge)

    def test_the_formats_of_spec_5_1_are_the_formats_the_driver_got(self):
        targets = self.acquire()
        want = {
            "visibility": "rgba32uint",
            "depth": "depth32float",
            "hdr": "rgba16float",
            "resolved": "rgba16float",
            "ao": "rgba16float",
            "hiz": "r32float",
            "shadow_depth": "depth32float",
            "shadow_moments": "rg16float",
            "shadow_blurred": "rg16float",
            "history_a": "rgba16float",
            "history_b": "rgba16float",
            "smaa_edge": "rgba8unorm",
            "smaa_weights": "rgba8unorm",
            "dfao_field": "r8unorm",
        }
        self.assertEqual(SET_TEXTURE_COUNT, len(want),
                         "the format table and the pool no longer describe one set")
        for name, fmt in sorted(want.items()):
            texture = getattr(targets, name)
            self.assertIsNotNone(texture, name)
            self.assertEqual(fmt, str(texture.format), name)
        self.assertEqual("2d", str(targets.visibility.dimension))
        self.assertEqual("3d", str(targets.dfao_field.dimension))
        self.assertEqual((32, 32, 32), tuple(targets.dfao_field.size))
        self.assertEqual((512, 512, 1), tuple(targets.shadow_depth.size))
        self.assertEqual((WIDTH, HEIGHT, 1), tuple(targets.hdr.size))

    def test_every_arp_texture_is_single_sample(self):
        """SPEC 5.2, asserted where a driver can contradict it."""
        for targets in (self.acquire(), self.acquire(48, 32, shadow_edge=1024)):
            for texture in targets.textures():
                self.assertEqual(1, int(texture.sample_count),
                                 "ARP built a %d sample texture"
                                 % int(texture.sample_count))

    def test_the_usages_a_pass_needs_are_the_usages_the_texture_has(self):
        """The usage column of SPEC 5.1, on the live object rather than in a comment.

        A storage binding that was not asked for fails at ``encoder.finish``, i.e. after the
        whole frame is encoded, so it has to be checked here rather than in a frame test.
        """
        targets = self.acquire()
        want = int(ctx_mod._USAGE_HDR)
        for name in ("hdr", "resolved", "ao", "history_a", "history_b"):
            self.assertEqual(want, int(getattr(targets, name).usage), name)
        self.assertEqual(int(ctx_mod._USAGE_VISIBILITY), int(targets.visibility.usage))
        self.assertEqual(int(ctx_mod._USAGE_HIZ), int(targets.hiz.usage))
        self.assertEqual(int(ctx_mod._USAGE_FIELD), int(targets.dfao_field.usage))
        # And what is deliberately absent from those masks. No attachment of this set other than
        # the chain is copyable, because nothing copies from it: the visibility texels are read
        # through a sampling compute probe, and the depth values reach the host through the hi-z
        # chain, whose level 0 is written from ``targets.depth_view`` and which does carry the
        # bit. wgpu-py 0.33.0 refuses an unflagged copy at ``encoder.finish()``, so a future
        # reader widens the mask first -- and this is the assertion that makes that widening a
        # decision rather than a quiet fix for a bug nobody had.
        copy_src = int(wgpu.TextureUsage.COPY_SRC)
        for name in ("visibility", "depth", "shadow_depth", "resolved", "smaa_edge"):
            self.assertFalse(int(getattr(targets, name).usage) & copy_src,
                             "%s took COPY_SRC, which no reader in the tree asks for" % name)
        self.assertTrue(int(targets.hiz.usage) & copy_src,
                        "the chain lost the COPY_SRC that HizStage.readback is built on")

    def test_the_hiz_chain_has_spec_s_mip_count_and_one_view_per_level(self):
        targets = self.acquire()
        self.assertEqual(ctx_mod.hiz_mip_count(WIDTH, HEIGHT), targets.hiz_mips)
        self.assertEqual(targets.hiz_mips, int(targets.hiz.mip_level_count))
        self.assertEqual(targets.hiz_mips, len(targets.hiz_mip_views))
        # floor(log2(64)) + 1 = 7: the chain runs to the 1x1 reduction, which is what
        # the device will allocate and what the build loop iterates.
        self.assertEqual(7, targets.hiz_mips, "64x64 allocates seven mips, not six")
        self.assertEqual(3, int(self.acquire(4, 4).hiz_mips))

    def test_one_acquire_reuses_the_same_set_and_a_new_extent_rebuilds(self):
        first = self.acquire()
        made = self.device.made
        again = self.acquire()
        self.assertIs(first, again, "the same extent allocated twice")
        self.assertEqual(made, self.device.made, "a cache hit allocated a device object")
        other = self.acquire(OTHER_WIDTH, OTHER_HEIGHT)
        self.assertIsNot(first, other)
        self.assertNotEqual((first.width, first.height), (other.width, other.height))
        self.assertEqual(2, self.pool.resident())

    def test_a_shadow_resolution_change_is_a_new_set_not_a_repair(self):
        """A map built for 512 texels cannot describe a frame that asks for 1024.

        Including the two auxiliary edges in the key is what makes "size changed, rebuild"
        cover ``shadow.resolution`` and ``dfao.resolution`` without a second cache.
        """
        first = self.acquire()
        second = self.acquire(shadow_edge=1024)
        self.assertIsNot(first, second)
        self.assertEqual((1024, 1024, 1), tuple(second.shadow_depth.size))
        third = self.acquire(field_edge=128)
        self.assertIsNot(second, third)
        self.assertEqual((128, 128, 128), tuple(third.dfao_field.size))

    def test_the_lru_cap_bounds_residency_and_protects_the_live_extent(self):
        keys = [(32, 32), (48, 32), (64, 48), (80, 60), (96, 64), (112, 80)]
        for width, height in keys:
            self.acquire(width, height)
        live = self.acquire(WIDTH, HEIGHT)
        self.assertLessEqual(self.pool.resident(), ctx_mod.VIEW_CACHE_LIMIT + 1,
                             "the pool kept more sets than its cap plus the live one")
        self.assertIs(live, self.pool.live_targets(), "the extent just asked for was evicted")
        self.assertGreater(self.pool.stats()["set_evictions"], 0,
                           "nothing aged out across six extents")

    def test_release_views_keeps_textures_and_rebuilds_only_views(self):
        """A hidden window drops what a pass names, not what holds the memory.

        Views are what an attachment refers to, so nothing can encode while the window is
        away; textures are what a restore would have to refill. Reallocating the set on a
        minimise would turn a no-op into a chain of device allocations.
        """
        targets = self.acquire()
        textures_before = self.device.n_textures
        views = list(targets.views())
        self.assertTrue(views)
        self.assertEqual(len(views), self.device.n_views)
        self.pool.release_views()
        self.assertIsNone(targets.visibility_view, "a released view stayed reachable")
        self.assertIsNone(targets.hiz_view)
        self.assertEqual([], list(targets.hiz_mip_views))
        self.assertEqual(0, self.pool.stats()["texture_releases"],
                         "the pool released a texture it was only asked to unbind")
        again = self.acquire()
        self.assertIs(targets, again, "a view rebuild was a full reallocation")
        self.assertEqual(textures_before, self.device.n_textures,
                         "the extent was reallocated instead of only its views")
        self.assertIsNotNone(again.visibility_view)
        for view in views:
            self.assertTrue(view.released, "a view was dropped without being released")

    def test_dispose_releases_every_object_the_pool_created(self):
        for width, height in ((32, 32), (48, 32), (WIDTH, HEIGHT)):
            self.acquire(width, height)
        self.assertGreaterEqual(self.device.made, 3 * SET_TEXTURE_COUNT)
        self.assertGreater(self.pool.stats()["texture_creates"], 3 * SCREEN_TEXTURE_COUNT)
        self.pool.dispose()
        self.assertEqual(self.device.made, self.device.freed,
                         "ARP leaked %d of %d device objects"
                         % (self.device.made - self.device.freed, self.device.made))
        self.assertEqual(0, self.pool.resident())
        self.assertTrue(self.pool.disposed)
        pool_stats = self.pool.stats()
        self.assertEqual(pool_stats["texture_creates"], pool_stats["texture_releases"])
        self.assertEqual(pool_stats["view_creates"], pool_stats["view_releases"])

    def test_no_texture_outlives_dispose(self):
        """The pool must not keep a strong reference it never released.

        ``dispose`` nulls the fields; this checks the same fact from the collector's side,
        because a list the pool forgot to clear would show up as a texture that stays alive
        after every named owner has let go of it.
        """
        targets = self.acquire()
        references = [weakref.ref(t) for t in targets.textures()]
        references += [weakref.ref(v) for v in targets.views()]
        self.assertTrue(all(r() is not None for r in references))
        self.assertEqual(self.device.made, len(references))
        self.pool.dispose()
        del targets
        gc.collect()
        alive = [r() for r in references if r() is not None]
        self.assertEqual([], alive,
                         "%d ARP objects survived dispose" % len(alive))
        self.assertEqual(0, self.device.live())

    def test_history_clearing_reaches_every_resident_set(self):
        """SPEC 5.2 clears the history, and a cached extent must come back empty.

        The other sets are reachable again as soon as a window is dragged back to a size that
        was in the cache, so a set that survived a switch change would resume accumulating
        behind an image from before it.
        """
        first = self.acquire()
        second = self.acquire(OTHER_WIDTH, OTHER_HEIGHT)
        first.swap_history()
        second.swap_history()
        self.assertTrue(first.history_valid and second.history_valid)
        self.pool.invalidate_history("switch change")
        self.assertFalse(first.history_valid)
        self.assertFalse(second.history_valid)
        self.assertEqual("switch change", second.history_reason)
        second.swap_history()
        self.assertTrue(second.history_valid, "a cleared set could not accept a frame")
        self.assertEqual(SET_TEXTURE_COUNT, len(first.textures()))

    def test_a_disposed_pool_refuses_to_allocate_again(self):
        self.acquire()
        self.pool.dispose()
        with self.assertRaises(ctx_mod.ArpContextError) as caught:
            self.acquire()
        self.assertIn("disposed", str(caught.exception))
        self.assertTrue(str(caught.exception).isascii())
        self.assertNotIn("\n", str(caught.exception))

    def test_a_pool_needs_a_device(self):
        with self.assertRaises(ctx_mod.ArpContextError):
            ctx_mod.ArpTargetPool(None)

    def test_state_overrides_pick_the_map_sizes(self):
        """An acquire that is handed the state needs no separate edge arguments."""
        state = arp_params.normalize(make_state())
        targets = self.pool.acquire(WIDTH, HEIGHT, state=state)
        self.assertEqual(int(state["shadow.resolution"]),
                         tuple(targets.shadow_depth.size)[0])
        self.assertEqual(int(state["dfao.resolution"]), tuple(targets.dfao_field.size)[0])
        state2 = arp_params.normalize(make_state())
        state2["dfao.resolution"] = 32
        other = self.pool.acquire(WIDTH, HEIGHT, state=state2)
        self.assertEqual(32, tuple(other.dfao_field.size)[0])

    def test_the_pool_stats_add_up_against_the_device(self):
        """The pool's own counters are the numbers the driver saw, not a story.

        ``stats()["arp"]["targets"]`` is what a session report reads, and dev8's parity test
        compares it against nothing but its own history, so the counters have to be the real
        create and release counts.
        """
        targets = self.acquire()
        stats = self.pool.stats()
        self.assertEqual(1, stats["resident"])
        self.assertEqual(1, stats["set_creates"])
        self.assertEqual(SET_TEXTURE_COUNT, stats["texture_creates"])
        self.assertEqual(self.device.n_textures, stats["texture_creates"])
        self.assertEqual(self.device.n_views, stats["view_creates"])
        self.assertEqual(len(targets.views()), stats["view_creates"])
        self.assertEqual(0, stats["texture_releases"])
        self.assertEqual(0, stats["view_releases"])
        self.assertEqual((WIDTH, HEIGHT, 512, 32), tuple(stats["live"]))
        self.pool.release_views()
        after = self.pool.stats()
        self.assertEqual(stats["view_creates"], after["view_creates"],
                         "releasing views does not create views")
        self.assertEqual(after["view_creates"], after["view_releases"])
        self.assertEqual(0, after["texture_releases"])
        self.pool.acquire(WIDTH, HEIGHT, shadow_edge=512, field_edge=32)
        rebuilt = self.pool.stats()
        self.assertEqual(stats["texture_creates"], rebuilt["texture_creates"],
                         "a view rebuild allocated textures")
        self.assertEqual(0, rebuilt["set_creates"] - stats["set_creates"])


class ArpPipelineDeviceTest(unittest.TestCase):
    """The pipeline over the real pool, so the frame is wired to live objects."""

    def setUp(self):
        if _device_state().get("skip"):
            self.skipTest("no wgpu device: %s" % _device_state().get("skip"))
        self.device = _CountingDevice(_device_state()["device"])
        self.log, self.stages = all_stages()
        self.pipe = pipe_mod.AdvRenderPipeline(self.device, stages=self.stages)

    def tearDown(self):
        self.pipe.dispose()

    def test_a_frame_allocates_the_set_it_hands_out(self):
        """The set the stages receive is one the pool really built on this device.

        Every case above runs on stubs, so this is where the names a stage reads have to be
        live objects: a field left ``None`` because the pool lost it would only fail inside
        ``begin_render_pass``, i.e. after the frame is half encoded.
        """
        draw(self.pipe, log=self.log)
        targets = self.pipe.targets
        self.assertIsNotNone(targets)
        self.assertEqual(SET_TEXTURE_COUNT, self.device.n_textures,
                         "one frame did not allocate exactly one set")
        self.assertEqual(SET_TEXTURE_COUNT, len(targets.textures()))
        self.assertEqual(self.device.n_views, len(targets.views()))
        self.assertIs(targets, self.stages["shading"].seen_targets[0])
        self.assertEqual((WIDTH, HEIGHT), (targets.width, targets.height))
        for name in ("visibility_view", "depth_view", "hdr_view", "resolved_view",
                     "ao_view", "hiz_view", "history_a_view", "history_b_view",
                     "shadow_depth_view", "dfao_field_view"):
            self.assertIsNotNone(getattr(targets, name), name)

    def test_the_textures_a_frame_names_are_attachable_at_one_sample(self):
        """ARP replaces the shipped depth attachment, so its own must be compatible.

        The visibility pass attaches ``rgba32uint`` next to ``depth32float`` at one sample;
        that combination is what SPEC 0 verified, and it is the pair a stage will hand to
        ``begin_render_pass``.
        """
        draw(self.pipe, log=self.log)
        targets = self.pipe.targets
        self.assertEqual("rgba32uint", str(targets.visibility.format))
        self.assertEqual("depth32float", str(targets.depth.format))
        self.assertEqual(tuple(targets.visibility.size), tuple(targets.depth.size))
        self.assertEqual(1, int(targets.depth.sample_count))

    def test_a_real_resize_clears_history_and_resets_the_temporal_stage(self):
        draw(self.pipe, log=self.log)
        draw(self.pipe, log=self.log)
        self.assertEqual(2, self.pipe._history_frames)
        draw(self.pipe, log=self.log, width=OTHER_WIDTH, height=OTHER_HEIGHT)
        self.assertEqual(1, self.pipe._history_frames)
        self.assertEqual((OTHER_WIDTH, OTHER_HEIGHT),
                         (self.pipe.targets.width, self.pipe.targets.height))
        self.assertTrue(any("resize" in r for r in self.stages["taa"].reset_calls),
                        self.stages["taa"].reset_calls)

    def test_the_pool_never_allocates_the_surface_the_frame_ends_on(self):
        """With a real device, the identity check means something.

        A pool that built its own final target would leave ``read_pixels``, the canvas and
        the screenshot showing whatever was there before, which is the parity break SPEC 7.1
        forbids -- so the assertion is that the caller's texture is not among ARP's.
        """
        raw = self.device._device
        color = raw.create_texture(
            label="arp-parity-color", size=(WIDTH, HEIGHT, 1), format="rgba8unorm",
            usage=int(wgpu.TextureUsage.RENDER_ATTACHMENT)
            | int(wgpu.TextureUsage.COPY_SRC))
        view = color.create_view(label="arp-parity-color-view")
        try:
            draw(self.pipe, log=self.log, color_view=view, color_texture=color)
            targets = self.pipe.targets
            self.assertIsNotNone(targets)
            self.assertNotIn(color, list(targets.textures()))
            self.assertNotIn(view, list(targets.views()))
            for texture in targets.textures():
                self.assertEqual(1, int(texture.sample_count))
            self.assertIs(view, self.stages["tonemap"].seen_color[0])
        finally:
            view._release()
            color._release()

    def test_dispose_of_the_pipeline_empties_the_pool(self):
        draw(self.pipe, log=self.log)
        self.pipe.dispose()
        self.assertEqual(self.device.made, self.device.freed,
                         "the pipeline released %d of %d objects"
                         % (self.device.freed, self.device.made))
        self.assertEqual(0, self.pipe._pool.resident())


def setUpModule():
    """One device for the pool cases, or the reason those cases cannot run."""
    try:
        from atreeviewer.render import device as device_util
        _adapter, device, _queue = device_util.get_device()
    except Exception as exc:  # pragma: no cover - environment dependent
        _STATE["skip"] = " ".join(str(exc).split())[:120] or type(exc).__name__
        _STATE["device"] = None
        return
    _STATE["skip"] = None
    _STATE["device"] = device


def tearDownModule():
    _STATE["skip"] = None
    _STATE["device"] = None


if __name__ == "__main__":
    unittest.main(verbosity=2)
