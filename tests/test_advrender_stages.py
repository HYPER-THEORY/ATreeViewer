"""ARP stage assembly tests (owner: the assembly step, ``advrender/stages.py``).

Runnable three ways, no pytest::

    py -3.11 -m unittest tests.test_advrender_stages
    ATREEVIEWER_FULL=1 py -3.11 -m unittest tests.test_advrender_stages
    python tests/test_advrender_stages.py

Tiers, per the budget rule in cache/arp/INTEGRATION.md: the CPU tier always runs and the
one case that draws a real offscreen ARP frame is demoted behind ``ATREEVIEWER_FULL=1``,
because a renderer, a device, a scene and a readback do not fit the default 50 s budget.

What is pinned here is the decision the module docstring writes down, as data rather than
as prose: which slot gets which object, that an object registered under several slots
encodes its work once per frame, that a module which has not landed leaves exactly its own
slots unregistered (so ``plan()`` can call them absent), and that a constructor which
raises costs one group rather than the frame. The stand-in modules are installed over
``stages.stage_module``, the single import door that exists for this purpose.

The stand-ins are deliberately not the landed stages: they record the calls the pipeline
makes, which is the only way to count "encoded once" without a device. The landed classes
are checked where their shapes matter -- that the assembly hands the constructor arguments
each one declares, and that everything it registers passes ``set_stage``'s six method test.
"""

from __future__ import annotations

import gc
import os
import sys
import types
import unittest

import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

FULL = os.environ.get("ATREEVIEWER_FULL", "") == "1"

import wgpu  # noqa: E402
from atreeviewer.render.advrender import pipeline as pipeline_module  # noqa: E402
from atreeviewer.render.advrender import stages as stages_module  # noqa: E402
from atreeviewer.render.advrender.context import ArpFrameContext  # noqa: E402
from atreeviewer.render.advrender.pipeline import AdvRenderPipeline  # noqa: E402
from atreeviewer.render.advrender.stages import (  # noqa: E402
    SLOT_MAP,
    SharedStage,
    StagePair,
    build_stages,
)

#: The decision, written out a second time on purpose. If the module and this table ever
#: disagree the mapping changed, and a change to it is a change to the frame.
EXPECTED_MAP = {
    "shadow": ("shadow", "single", "shadow"),
    "visibility": ("raster", "pair", "visibility"),
    "hiz": ("hiz", "single", "hiz"),
    "shading": ("raster", "single", "shading"),
    "dfao": ("ao", "shared", "ao"),
    "gtao": ("ao", "shared", "ao"),
    "contact": ("ao", "shared", "ao"),
    "composite": ("post", "shared", "post"),
    "taa": ("post", "shared", "post"),
    "smaa": ("post", "shared", "post"),
    "tonemap": ("post", "shared", "post"),
}

#: The modules ``_landed_modules()`` hands the stand-in door. ``shadow`` and ``hiz`` are left
#: out on purpose: the cases that read this list pin what the assembly does with a tree that
#: does not have them, which is the shape the absent-module rule has to keep.
STAND_IN_GROUPS = ("raster", "ao", "post")

#: Every module the map names. ``shadow`` and ``hiz`` are dev4's two stage modules, landed, so
#: this tree has a module behind every row; a checkout from before that is what the door above
#: stands in for.
LANDED_GROUPS = tuple(dict.fromkeys(row[0] for row in SLOT_MAP.values()))

STAGE_METHODS = ("ensure", "encode", "notes", "stats", "reset", "dispose")


class _Stage:
    """A stage object that records what the assembly and the pipeline ask of it."""

    #: ``ctor_fail`` makes the constructor raise, which is the failure the assembly has to
    # contain; ``encode_fail`` makes one frame fail after the object exists.
    ctor_fail = None
    encode_fail = None
    accepts_provider = True

    def __init__(self, device=None, adapter=None, module_provider=None):
        if type(self).ctor_fail is not None:
            raise type(self).ctor_fail
        self.device = device
        self.adapter = adapter
        self.module_provider = module_provider
        self.calls = []
        self.lane_mask = 0
        self.outputs_ready = False
        self.notes_list = []
        self.disposed = False
        type(self).live.append(self)

    def __repr__(self) -> str:
        return "<%s %d calls>" % (type(self).__name__, len(self.calls))

    def ensure(self, ctx) -> None:
        self.calls.append("ensure")

    def encode(self, encoder, ctx, targets) -> None:
        self.calls.append("encode")
        if type(self).encode_fail is not None:
            raise type(self).encode_fail

    def notes(self):
        return list(self.notes_list)

    def stats(self):
        return {"stage": type(self).__name__, "calls": dict(
            (name, self.calls.count(name)) for name in ("ensure", "encode"))}

    def reset(self, reason):
        self.calls.append("reset")

    def dispose(self):
        self.calls.append("dispose")
        self.disposed = True


def _stage_class(name, label=None, accepts_provider=True, takes_adapter=True):
    """A fresh recording subclass, so cases never share counters.

    ``takes_adapter``/``accepts_provider`` reproduce the constructor shapes the landed
    modules actually have: ``raster.py`` takes ``(device, adapter)``, ``ao.py`` and
    ``post.py`` take ``(device, adapter, module_provider)``, and the assembly must not hand
    either an argument it did not declare.
    """
    def _two(self, device=None, adapter=None):
        _Stage.__init__(self, device, adapter if takes_adapter else None, None)
        self.declared = ("device", "adapter")

    def _three(self, device=None, adapter=None, module_provider=None):
        _Stage.__init__(self, device, adapter, module_provider)
        self.declared = ("device", "adapter", "module_provider")

    body = {"__init__": _three if accepts_provider else _two, "live": [],
            "ctor_fail": None, "encode_fail": None, "LABEL": label or name}
    cls = type(str(name), (_Stage,), body)
    cls.provider_accepting = accepts_provider
    return cls


class _Door:
    """Stand-in for ``stages.stage_module``: answers only the modules it was given."""

    def __init__(self, **modules):
        self.modules = dict(modules)
        self.asked = []

    def __call__(self, name):
        self.asked.append(name)
        if name in self.modules:
            return self.modules[name]
        raise ImportError("No module named 'atreeviewer.render.advrender.%s'" % name)


def _landed_modules(**overrides):
    """The three modules this tree has, each carrying its own landed class names."""
    modules = {
        "raster": types.SimpleNamespace(
            ArpVisibilityStage=_stage_class("ArpVisibilityStage", "arp-visibility",
                                            accepts_provider=False),
            ArpGroundStage=_stage_class("ArpGroundStage", "arp-ground",
                                        accepts_provider=False),
            ArpShadeStage=_stage_class("ArpShadeStage", "arp-shade",
                                       accepts_provider=False)),
        "ao": types.SimpleNamespace(AoStage=_stage_class("AoStage", "arp-ao")),
        "post": types.SimpleNamespace(PostStage=_stage_class("PostStage", "arp-post")),
    }
    modules.update(overrides)
    return modules


class _AssembleCase(unittest.TestCase):
    """Shared plumbing: install a door, restore the real one afterwards."""

    def assemble(self, **modules):
        door = _Door(**modules)
        original = stages_module.stage_module
        stages_module.stage_module = door
        self.addCleanup(setattr, stages_module, "stage_module", original)
        self.door = door
        return door

    def build(self, **modules):
        self.assemble(**modules)
        return build_stages(object())


class _Frame:
    """A stand-in for what ``AdvRenderPipeline.render`` maintains around one stage call."""

    def __init__(self, targets=None):
        self.slot = ""
        self.produced = ()
        self.state = {}
        self.failures = []
        self.color_view = "the existing single sample color view"
        self.target_format = "rgba8unorm"
        self.targets = targets if targets is not None else types.SimpleNamespace()

    def run(self, table, slots):
        """Call ``ensure``/``encode`` for ``slots`` the way the pipeline does, in order.

        Mirrors ``AdvRenderPipeline.render``: ``ctx.slot`` and ``ctx.produced`` are refreshed
        before every call, and a stage that raises is left out of the route -- the pipeline
        turns it into a note and keeps encoding the rest (SPEC 6.2).
        """
        route = []
        for slot in slots:
            stage = table[slot]
            self.slot = slot
            self.produced = tuple(route)
            try:
                stage.ensure(self)
                stage.encode(None, self, self.targets)
            except Exception as exc:
                self.failures.append("%s: %s" % (slot, exc))
                continue
            route.append(slot)
        self.slot = ""
        self.produced = tuple(route)
        return route


def _members(stage):
    """Every inner object one registration actually drives."""
    if isinstance(stage, StagePair):
        return [obj for _name, obj in stage.members]
    if isinstance(stage, SharedStage):
        return [stage.inner]
    return [stage]


# -- the map -------------------------------------------------------------

class SlotMapTest(unittest.TestCase):
    """``SLOT_MAP`` is the documented decision, and the decision is the contract."""

    def test_the_map_is_the_documented_decision(self):
        self.assertEqual(dict(SLOT_MAP), EXPECTED_MAP,
                         "the slot to object mapping changed")

    def test_the_map_covers_every_slot_in_frame_order(self):
        self.assertEqual(list(SLOT_MAP), list(pipeline_module.PASS_SLOTS),
                         "the assembly is not keyed on dev6's slots in dev6's order")
        for name in pipeline_module.CORE_SLOTS:
            self.assertIn(name, SLOT_MAP, "a core slot has no assembly row")

    def test_the_map_is_the_same_data_the_plan_reads(self):
        rows = dict((slot, (module, kind, key))
                    for slot, module, kind, key in stages_module.slot_plan())
        self.assertEqual(rows, EXPECTED_MAP)
        self.assertEqual(
            sorted(set(stages_module.AO_SLOTS)), ["contact", "dfao", "gtao"],
            "the AO group is not the three slots the composite rule of SPEC 5.4 names")

    def test_the_assembly_imports_no_device_at_import_time(self):
        """Reading the table must not reach for a stage module, let alone build one."""
        original = stages_module.stage_module
        calls = []
        stages_module.stage_module = lambda name: calls.append(name) or None
        try:
            stages_module.slot_plan()
            dict(SLOT_MAP)
        finally:
            stages_module.stage_module = original
        self.assertEqual(calls, [], "the map is built by importing stage modules")


class MapAgainstLandedClassesTest(unittest.TestCase):
    """The rows name classes that exist, with the constructor each one declares."""

    def test_the_landed_modules_answer_the_names_the_map_asks_for(self):
        import importlib
        modules = {}
        for name in LANDED_GROUPS:
            modules[name] = importlib.import_module(
                "atreeviewer.render.advrender." + name)
        for slot, (module_name, kind, _key) in SLOT_MAP.items():
            if module_name not in modules:
                continue
            group = next(g for g in stages_module.GROUPS if g.key == SLOT_MAP[slot][2])
            if kind == "pair":
                # Both members of the visibility pair are in the tree, and the second one is
                # the ground plane the slot is allowed to lose with a note.
                wanted = group.names
            else:
                # ``names`` is a preference list -- "so a module that renames its class is
                # still found" -- so a single slot needs one of them, not all of them.
                wanted = group.names[:1]
            for class_name in wanted:
                self.assertTrue(callable(getattr(modules[module_name], class_name, None)),
                                "advrender/%s.py has no %s (slot %s)"
                                % (module_name, class_name, slot))
            if kind == "single":
                answered = [name for name in group.names
                            if callable(getattr(modules[module_name], name, None))]
                self.assertEqual(len(answered), 1,
                                 "advrender/%s.py answers two of the candidate names %s, so "
                                 "the slot's object depends on tuple order"
                                 % (module_name, ", ".join(group.names)))

    def test_every_slot_the_map_names_has_a_module_in_this_tree(self):
        """The shape of the absent-module rule, read against the real tree.

        No row of ``SLOT_MAP`` is a promise this tree cannot keep, so ``build_stages`` has no
        module level failure to record. The failure path itself -- an unbuildable stage leaves
        a named reason and an empty slot, never a stub -- is pinned by ``AbsentModuleTest`` and
        ``FailingConstructorTest`` against a door that answers nothing, which is the case a
        checkout with half the wave in it actually hits.
        """
        import importlib.util
        missing = []
        for slot, (module_name, _kind, _key) in SLOT_MAP.items():
            if importlib.util.find_spec(
                    "atreeviewer.render.advrender." + module_name) is None:
                missing.append(slot)
        self.assertEqual(missing, [],
                         "a slot the assembly intends has no module behind it")
        # The two dev4 groups build against a plain stand-in device, which is all the
        # assembly asks of one: nothing is allocated until a frame is encoded.
        table = build_stages(object())
        try:
            for key in ("shadow", "hiz"):
                self.assertNotIn(key, table.failures,
                                 "the real %s module did not assemble: %s"
                                 % (key, table.failures.get(key)))
            self.assertEqual([type(table[slot]).__name__ for slot in ("shadow", "hiz")],
                             ["ShadowStage", "HizStage"])
        finally:
            table.dispose()


# -- the table -----------------------------------------------------------

class TableShapeTest(_AssembleCase):
    """Which object ends up under which slot, with every group present."""

    def setUp(self):
        self.table = self.build(**_landed_modules(
            shadow=types.SimpleNamespace(ShadowStage=_stage_class("ShadowStage")),
            hiz=types.SimpleNamespace(ArpHiZStage=_stage_class("ArpHiZStage"))))

    def test_every_slot_gets_exactly_one_object(self):
        self.assertEqual(sorted(self.table), sorted(EXPECTED_MAP))
        for slot, stage in self.table.items():
            self.assertIsNotNone(stage, slot)
            self.assertFalse(isinstance(stage, (list, tuple)),
                             "slot %s was registered with several objects" % slot)
            self.assertEqual(stages_module.SLOT_MAP[slot][2], EXPECTED_MAP[slot][2], slot)

    def test_the_single_slots_hold_the_object_itself(self):
        for slot in ("shadow", "hiz", "shading"):
            self.assertEqual(type(self.table[slot]).__name__,
                             {"shadow": "ShadowStage", "hiz": "ArpHiZStage",
                              "shading": "ArpShadeStage"}[slot], slot)

    def test_visibility_holds_both_rasters_in_order(self):
        pair = self.table["visibility"]
        self.assertIsInstance(pair, StagePair)
        self.assertEqual([name for name, _obj in pair.members],
                         ["arp-visibility", "arp-ground"])

    def test_the_shared_groups_hold_shims_over_one_inner(self):
        ao = set(id(self.table[s].inner) for s in stages_module.AO_SLOTS)
        post = set(id(self.table[s].inner) for s in
                   ("composite", "taa", "smaa", "tonemap"))
        self.assertEqual(len(ao), 1, "the AO slots were given more than one AoStage")
        self.assertEqual(len(post), 1, "the post slots were given more than one PostStage")
        self.assertEqual(len(self.table), 11)
        self.assertEqual(len(self.table.inners), 7,
                         "one object per assembly group, not one per slot")
        for slot in stages_module.AO_SLOTS + ("composite", "tonemap"):
            self.assertIsInstance(self.table[slot], SharedStage, slot)

    def test_one_object_is_never_registered_twice_under_the_same_identity(self):
        seen = []
        for slot, stage in self.table.items():
            self.assertNotIn(id(stage), seen,
                             "slot %s shares its registration object with another slot"
                             % slot)
            seen.append(id(stage))

    def test_the_pipeline_accepts_the_whole_table(self):
        pipeline = AdvRenderPipeline(object())
        self.addCleanup(pipeline.dispose)
        pipeline.set_stages(dict(self.table))
        for slot in self.table:
            self.assertIs(pipeline.stage(slot), self.table[slot])

    def test_every_registration_satisfies_the_stage_protocol(self):
        for slot, stage in self.table.items():
            for method in STAGE_METHODS:
                self.assertTrue(callable(getattr(stage, method, None)),
                                "%s has no callable %s" % (slot, method))

    def test_constructors_get_only_the_arguments_they_declare(self):
        seen = set()
        for stage in self.table.values():
            for member in _members(stage):
                if id(member) in seen:
                    continue
                seen.add(id(member))
                self.assertIsNotNone(member.device)
                if member.provider_accepting:
                    self.assertIn("module_provider", member.declared)
                else:
                    self.assertEqual(member.declared, ("device", "adapter"),
                                     "a raster was handed an argument it does not take")
        self.assertEqual(len(seen), len(self.table.inners))

    def test_the_assembly_handed_the_adapter_through(self):
        adapter = object()
        self.assemble(**_landed_modules())
        table = build_stages(object(), adapter)
        self.assertIs(table["shading"].adapter, adapter)
        self.assertIs(table["dfao"].inner.adapter, adapter)


# -- the frame -----------------------------------------------------------

class OncePerFrameTest(_AssembleCase):
    """The guard the multi slot registrations owe the frame (SPEC 6.2, SPEC 5)."""

    def setUp(self):
        self.table = self.build(**_landed_modules())

    def test_a_shared_group_encodes_once_for_three_slots(self):
        frame = _Frame()
        route = frame.run(self.table, ["visibility", "shading", "dfao", "gtao",
                                       "contact", "composite", "smaa", "tonemap"])
        self.assertEqual(route, ["visibility", "shading", "dfao", "gtao", "contact",
                                 "composite", "smaa", "tonemap"])
        ao = self.table["dfao"].inner
        post = self.table["composite"].inner
        self.assertEqual(ao.calls.count("encode"), 1,
                         "three AO slots encoded the same stage three times")
        self.assertEqual(post.calls.count("encode"), 1,
                         "four post slots encoded the same chain four times")
        self.assertEqual(ao.calls.count("ensure"), 1)
        self.assertEqual(post.calls.count("ensure"), 1)

    def test_the_raster_pair_encodes_both_members_in_order(self):
        frame = _Frame()
        frame.run(self.table, ["visibility"])
        pair = self.table["visibility"]
        mesh = pair.members[0][1]
        ground = pair.members[1][1]
        self.assertEqual(mesh.calls, ["ensure", "encode"])
        self.assertEqual(ground.calls, ["ensure", "encode"])
        self.assertLess(mesh.calls.index("encode"), len(mesh.calls))

    def test_a_failed_leader_hands_the_group_to_the_next_slot(self):
        """The leader comes from ``ctx.produced``, so a failure is not silence.

        ``dfao`` is first in frame order and its ``ensure`` raises on that call only. The
        pipeline notes that slot and moves on; ``gtao`` is then the earliest unreached member
        of the group, so the group still gets exactly one encode in the frame it lost a leader.
        """
        ao = self.table["dfao"].inner
        boom = RuntimeError("arp ao ensure failed")
        armed = [True]

        def ensure(ctx):
            ao.calls.append("ensure")
            if armed[0]:
                armed[0] = False
                raise boom

        ao.ensure = ensure
        frame = _Frame()
        route = frame.run(self.table, list(stages_module.AO_SLOTS))
        self.assertEqual(route, ["gtao", "contact"],
                         "the group encoded %d times after its leader failed"
                         % ao.calls.count("encode"))
        self.assertEqual(ao.calls.count("encode"), 1)
        self.assertEqual(frame.failures, ["dfao: arp ao ensure failed"])

    def test_lifecycle_reaches_each_inner_once(self):
        frame_slots = list(self.table)
        for slot in frame_slots:
            self.table[slot].reset("resize")
        for slot in frame_slots:
            self.table[slot].dispose()
        for slot in ("dfao", "gtao", "contact", "composite", "tonemap"):
            inner = self.table[slot].inner
            self.assertEqual(inner.calls.count("reset"), 1,
                             "slot %s forwarded a second reset" % slot)
            self.assertTrue(inner.disposed, "slot %s never disposed its inner stage" % slot)
            self.assertEqual(inner.calls.count("dispose"), 1)

    def test_disposing_the_table_reaches_each_inner_once_too(self):
        table = self.table
        inners = list(table.inners)
        table.dispose()
        for inner in inners:
            self.assertEqual(inner.calls.count("dispose"), 1,
                             "%r was disposed twice" % inner)
        self.assertEqual(len(table), 0)


class HandoffTest(_AssembleCase):
    """What the assembly publishes for the stages that read after it."""

    def setUp(self):
        self.table = self.build(**_landed_modules())
        self.frame = _Frame()

    def test_the_post_group_hands_over_the_color_target(self):
        targets = self.frame.targets
        self.frame.run(self.table, ["composite"])
        self.assertEqual(targets.color_view, self.frame.color_view)
        self.assertEqual(targets.color_format, "rgba8unorm")

    def test_the_post_group_clears_an_ao_term_that_did_not_run(self):
        targets = self.frame.targets
        targets.ao_gtao_view = "a view from a frame before this one"
        targets.ao_dfao_view = "and another"
        self.frame.produced = ("visibility", "shading")
        self.table["tonemap"].encode(None, self.frame, targets)
        self.assertEqual(self.frame.ao_lane_mask, 0,
                         "the composite was told an AO lane exists that did not run")
        self.assertIsNone(targets.ao_gtao_view)
        self.assertIsNone(targets.ao_dfao_view)

    def test_the_ao_group_publishes_what_ran(self):
        self.frame.run(self.table, list(stages_module.AO_SLOTS))
        self.table["dfao"].inner.lane_mask = 5
        stages_module._publish_ao(self.frame, self.frame.targets, self.table["dfao"].inner)
        self.assertEqual(self.frame.ao_lane_mask, 5)

    def test_an_ao_term_that_ran_keeps_its_views(self):
        targets = self.frame.targets
        targets.ao_gtao_view = "written by AoStage.encode this frame"
        self.frame.produced = ("gtao",)
        self.table["composite"].encode(None, self.frame, targets)
        self.assertEqual(targets.ao_gtao_view, "written by AoStage.encode this frame")


class NoteAndStatsTest(_AssembleCase):
    """Per inner reasons, which is the only way a composite slot can be debugged."""

    def setUp(self):
        self.table = self.build(**_landed_modules())

    def test_pair_notes_name_the_member_that_complained(self):
        pair = self.table["visibility"]
        pair.members[0][1].notes_list.append("mesh raster could not link")
        pair.members[1][1].notes_list.append("ground has no plane")
        self.assertEqual(pair.notes(),
                         ["arp-visibility: mesh raster could not link",
                          "arp-ground: ground has no plane"])

    def test_an_optional_member_failure_is_a_note_not_a_lost_pass(self):
        pair = self.table["visibility"]
        ground = pair.members[1][1]
        ground.ensure = (lambda ctx: (_ for _ in ()).throw(
            RuntimeError("arp ground pipeline refused")))
        frame = _Frame()
        frame.run(self.table, ["visibility"])
        mesh = pair.members[0][1]
        self.assertEqual(mesh.calls, ["ensure", "encode"],
                         "the ground took the visibility pass down with it")
        self.assertTrue(any("arp-ground skipped" in note for note in pair.notes()),
                        pair.notes())

    def test_a_mandatory_member_failure_reaches_the_pipeline(self):
        """A pair must not swallow a failure in the pass it exists to run.

        ``_run_stage`` is what turns a raise into a note (SPEC 6.2), so the shim's half of the
        bargain is to let the error out rather than report a quiet success -- and the frame
        stand-in has to show the pass leaving the route with a reason, which is the "a note,
        not a lost frame" rule of the seam.
        """
        pair = self.table["visibility"]
        pair.members[0][1].encode = (lambda enc, ctx, t: (_ for _ in ()).throw(
            RuntimeError("no arp_mesh module")))
        frame = _Frame()
        with self.assertRaises(RuntimeError):
            pair.ensure(frame)
            pair.encode(None, frame, frame.targets)
        self.assertEqual(frame.run(self.table, ["visibility"]), [])
        self.assertEqual(frame.failures, ["visibility: no arp_mesh module"])

    def test_pair_stats_keep_both_members_apart(self):
        stats = self.table["visibility"].stats()
        self.assertEqual(stats["slot"], "visibility")
        self.assertEqual(sorted(stats["members"]), ["arp-ground", "arp-visibility"])

    def test_shared_stats_forward_the_inner_and_say_who_leads(self):
        stats = self.table["gtao"].stats()
        self.assertEqual(stats["stage"], "AoStage")
        self.assertEqual(stats["shared"], {"slot": "gtao",
                                           "group": list(stages_module.AO_SLOTS),
                                           "inner": "arp-ao", "primary": False})
        self.assertTrue(self.table["dfao"].stats()["shared"]["primary"])

    def test_a_shared_stage_notes_the_same_lines_as_its_inner(self):
        inner = self.table["composite"].inner
        inner.notes_list.append("arp post skipped: no hdr view")
        self.assertEqual(self.table["composite"].notes(), ["arp post skipped: no hdr view"])
        self.assertEqual(self.table["tonemap"].notes(),
                         ["arp post skipped: no hdr view"])


# -- one object, four accounts ------------------------------------------

#: The convergence target the stand-in counts against, as ``post.py`` holds its own.
TARGET = 32


class _ChainStage:
    """A post-group stand-in shaped like ``post.py``: one object, four slots, one flat report.

    It keeps the landed counter names and the landed branch -- the temporal pass *or* the
    spatial pass, never both, off ``ctx.state["taa.enable"]`` -- and it keeps them the way the
    landed module does: a timing once written stays in the report, because nothing in
    ``post.py`` clears ``_timings``. That persistence is half of defect D9, and a stand-in that
    answered only the passes of this frame would hide it.
    """

    LABEL = "arp-post"
    #: ``latched`` reproduces ``PostStage._dead``: asked for a frame, takes none. ``aborted``
    #: reproduces the chain raising before step 2, so the frame is counted and the spatial
    #: counters never appear.
    mode = ""

    def __init__(self, device=None, **_extra):
        self.frames = 0
        self.history = 0
        self.clears = 0
        self.timings = {}
        self.encodes = 0
        self.notes_list = []

    def ensure(self, ctx) -> None:
        pass

    def encode(self, encoder, ctx, targets) -> None:
        self.encodes += 1
        if self.mode == "latched":
            return
        self.frames += 1
        self.timings["composite_ms"] = 0.011
        if bool((getattr(ctx, "state", None) or {}).get("taa.enable", True)):
            self.timings["taa_ms"] = 0.022
            self.history = min(self.history + 1, TARGET)
        elif self.mode != "aborted":
            self.timings["smaa_edge_ms"] = 0.033
            self.timings["smaa_weights_ms"] = 0.044
        self.timings["tone_ms"] = 0.055

    def notes(self):
        return list(self.notes_list)

    def stats(self):
        out = {"timing": "cpu", "frames": self.frames, "total_ms": 0.301,
               "history_frames": self.history, "history_clears": self.clears,
               "frames_to_convergence": max(0, TARGET - self.history)}
        out.update(self.timings)
        return out

    def reset(self, reason) -> None:
        self.clears += 1

    def dispose(self) -> None:
        pass


#: The frame's route for each arm, as ``AdvRenderPipeline.plan`` decides it: TAA on leaves
#: ``smaa`` out, TAA off leaves ``taa`` out, and the tone map is in either way.
_TAA_ROUTE = ["composite", "taa", "tonemap"]
_SMAA_ROUTE = ["composite", "smaa", "tonemap"]
_SMAA_OFF = {"in_route": False, "last_reason": "off: taa owns the temporal pass"}
_SMAA_ON = {"in_route": True, "last_reason": ""}
_TAA_ON = {"in_route": True, "last_reason": ""}


class SlotAccountTest(_AssembleCase):
    """What one slot may say about numbers four slots share an object for.

    The assembly registers the same ``PostStage`` under ``composite``, ``taa``, ``smaa`` and
    ``tonemap``, and the object publishes one dict for the whole chain, so a row keyed by slot
    quotes counters it did not produce unless the report separates them. These cases drive the
    three readings a caller of the ``smaa`` row has to be able to tell apart, and then check the
    separation itself.
    """

    def _table(self, mode=""):
        cls = type(str("_Chain%s" % (mode or "Live")), (_ChainStage,), {"mode": mode})
        return self.build(post=types.SimpleNamespace(PostStage=cls))

    def test_the_ran_slot_reports_its_own_passes_for_this_frame(self):
        table = self._table()
        frame = _Frame()
        frame.state = {"taa.enable": False}
        self.assertEqual(frame.run(table, _SMAA_ROUTE), _SMAA_ROUTE)
        own = table["smaa"].slot_stats(_SMAA_ON)["own"]
        self.assertEqual("ran", own["state"], own)
        self.assertEqual(sorted(["smaa_edge_ms", "smaa_weights_ms"]),
                         sorted(own["values"]), own)
        self.assertEqual(1, own["chain_frames"], own)

    def test_the_skipped_slot_says_which_sibling_took_the_pass(self):
        table = self._table()
        first = _Frame()
        first.state = {"taa.enable": False}
        first.run(table, _SMAA_ROUTE)
        second = _Frame()
        second.state = {"taa.enable": True}
        self.assertEqual(second.run(table, _TAA_ROUTE), _TAA_ROUTE)
        stats = table["smaa"].slot_stats(_SMAA_OFF)
        self.assertEqual("skipped", stats["own"]["state"], stats["own"])
        self.assertEqual("off: taa owns the temporal pass",
                         stats["own"]["route_reason"], stats["own"])
        # The frame that skipped smaa still moved the chain, and the row must not read that
        # movement as this slot's own: the counters are one frame older than the report.
        self.assertEqual(1, stats["own"]["chain_frames"], stats["own"])
        self.assertEqual(2, stats["frames"], stats)

    def test_the_idle_slot_is_in_the_route_and_took_no_frame(self):
        """A stage that latched itself down keeps a rising ``frames`` from reading as work."""
        table = self._table("latched")
        frame = _Frame()
        frame.state = {"taa.enable": False}
        frame.run(table, _SMAA_ROUTE)
        stats = table["smaa"].slot_stats(_SMAA_ON)
        self.assertEqual("idle", stats["own"]["state"], stats["own"])
        self.assertEqual({}, stats["own"]["values"], stats["own"])
        self.assertEqual(0, stats["own"]["chain_frames"], stats["own"])

    def test_the_idle_slot_covers_a_chain_that_never_reached_its_step(self):
        """The other nothing: the frame was taken, and it aborted before the spatial pass."""
        table = self._table("aborted")
        frame = _Frame()
        frame.state = {"taa.enable": False}
        frame.run(table, _SMAA_ROUTE)
        own = table["smaa"].slot_stats(_SMAA_ON)["own"]
        self.assertEqual("idle", own["state"], own)
        self.assertEqual(1, own["chain_frames"], own)

    def test_the_three_readings_are_never_alike(self):
        ran = self._table()
        ran_frame = _Frame()
        ran_frame.state = {"taa.enable": False}
        ran_frame.run(ran, _SMAA_ROUTE)
        skipped = self._table()
        asked = _Frame()
        asked.state = {"taa.enable": False}
        asked.run(skipped, _SMAA_ROUTE)
        off = _Frame()
        off.state = {"taa.enable": True}
        off.run(skipped, _TAA_ROUTE)
        idle = self._table("latched")
        idle_frame = _Frame()
        idle_frame.state = {"taa.enable": False}
        idle_frame.run(idle, _SMAA_ROUTE)
        states = [ran["smaa"].slot_stats(_SMAA_ON)["own"]["state"],
                  skipped["smaa"].slot_stats(_SMAA_OFF)["own"]["state"],
                  idle["smaa"].slot_stats(_SMAA_ON)["own"]["state"]]
        self.assertEqual(["ran", "skipped", "idle"], states, states)
        self.assertEqual(3, len(set(states)), states)

    def test_a_slot_does_not_own_a_sibling_counter(self):
        table = self._table()
        frame = _Frame()
        frame.state = {"taa.enable": False}
        frame.run(table, _SMAA_ROUTE)
        frame.state = {"taa.enable": True}
        frame.run(table, _TAA_ROUTE)
        for slot, row in (("smaa", _SMAA_ON), ("tonemap", _TAA_ON),
                          ("composite", _TAA_ON)):
            stats = table[slot].slot_stats(row)
            own = stats["own"]
            declared = set(stages_module.SLOT_COUNTERS[slot])
            self.assertTrue(declared, slot)
            self.assertFalse(set(own["values"]) - declared,
                             "%s reported a counter it does not own: %s" % (slot, own))
            for name in own["foreign_keys"]:
                self.assertIn(name, stats, "%s named %s foreign and dropped it" % (slot, name))
                self.assertNotIn(name, declared, "%s owns %s" % (slot, name))
            self.assertNotIn("history_frames", own["values"], own)
            self.assertNotIn("taa_ms", own["values"], own)
            self.assertFalse(own["temporal"], own)
            if slot != "composite":
                self.assertIn("composite_ms", own["foreign_keys"], own)

    def test_only_the_temporal_slot_answers_for_the_history_counters(self):
        table = self._table()
        frame = _Frame()
        frame.state = {"taa.enable": True}
        frame.run(table, _TAA_ROUTE)
        taa = table["taa"].slot_stats(_TAA_ON)
        self.assertTrue(taa["own"]["temporal"], taa["own"])
        self.assertEqual(1, taa["own"]["values"]["history_frames"], taa["own"])
        self.assertEqual(TARGET - 1,
                         taa["own"]["values"]["frames_to_convergence"], taa["own"])
        for slot in ("composite", "tonemap"):
            own = table[slot].slot_stats(_TAA_ON)["own"]
            self.assertFalse(own["temporal"], own)
            self.assertNotIn("frames_to_convergence", own["values"], own)
            self.assertIn("frames_to_convergence", own["foreign_keys"], own)

    def test_a_slot_that_came_back_into_the_route_quotes_no_old_excuse(self):
        """``last_reason`` outlives the skip, so an in-route slot must not inherit it.

        The pipeline clears nothing on the way back in, and the shipped ``smaa`` row is the one
        a caller reads after toggling TAA: a reason that names a pass which just ran is worse
        than no reason.
        """
        table = self._table()
        off = _Frame()
        off.state = {"taa.enable": True}
        off.run(table, _TAA_ROUTE)
        self.assertEqual("skipped", table["smaa"].slot_stats(_SMAA_OFF)["own"]["state"])
        on = _Frame()
        on.state = {"taa.enable": False}
        on.run(table, _SMAA_ROUTE)
        own = table["smaa"].slot_stats(_SMAA_ON)["own"]
        self.assertEqual("ran", own["state"], own)
        self.assertEqual("", own["route_reason"], own)
        stale = table["smaa"].slot_stats({"in_route": True,
                                         "last_reason": "off: taa owns the temporal pass"})
        self.assertEqual("", stale["own"]["route_reason"], stale["own"])

    def test_the_account_adds_names_and_drops_none(self):
        """The reply keys of a shipped frame are frozen, so nothing here may go missing."""
        table = self._table()
        frame = _Frame()
        frame.state = {"taa.enable": False}
        frame.run(table, _SMAA_ROUTE)
        inner = table["smaa"].inner.stats()
        for slot in ("composite", "taa", "smaa", "tonemap"):
            stats = table[slot].slot_stats(_SMAA_ON)
            self.assertEqual(sorted(list(inner) + ["shared", "own"]),
                             sorted(stats), slot)
            self.assertEqual(inner["frames"], stats["frames"], slot)
            self.assertEqual(["composite", "taa", "smaa", "tonemap"],
                             stats["shared"]["group"], slot)

    def test_the_chain_names_belong_to_nobody_in_particular(self):
        table = self._table()
        frame = _Frame()
        frame.state = {"taa.enable": False}
        frame.run(table, _SMAA_ROUTE)
        own = table["smaa"].slot_stats(_SMAA_ON)["own"]
        for name in ("timing", "frames", "total_ms"):
            self.assertIn(name, own["chain_keys"], own)
        self.assertEqual(["smaa_edge_ms", "smaa_weights_ms"], own["keys"], own)

    def test_the_plain_stats_read_reports_the_account_it_can_afford(self):
        """A caller with no frame gets the shim's own facts and no invented route."""
        table = self._table()
        fresh = table["smaa"].stats()
        self.assertEqual("never", fresh["own"]["state"], fresh["own"])
        self.assertEqual("", fresh["own"]["route_reason"], fresh["own"])
        self.assertIsNone(fresh["own"]["chain_frames"], fresh["own"])
        frame = _Frame()
        frame.state = {"taa.enable": False}
        frame.run(table, _SMAA_ROUTE)
        self.assertEqual("ran", table["smaa"].stats()["own"]["state"],
                         table["smaa"].stats()["own"])

    def test_the_ao_lanes_are_separated_on_the_same_rule(self):
        """The AO group is the other shared table, so it gets the same accounting."""
        table = self.build(**_landed_modules())
        frame = _Frame()
        frame.run(table, ["dfao", "gtao", "contact"])
        for slot, owned in (("gtao", ("gtao_ms",)), ("contact", ("contact_ms",)),
                            ("dfao", ("dfao_ms", "dfao_rebuilds", "dfao_frames",
                                      "dfao_builds", "dfao_build_skips"))):
            own = table[slot].slot_stats({"in_route": True, "last_reason": ""})["own"]
            self.assertEqual(list(owned), own["keys"], own)
            self.assertFalse(own["temporal"], own)
        gtao = table["gtao"].slot_stats({"in_route": True, "last_reason": ""})["own"]
        # The landed ``AoStage`` publishes one flat dict whose lane names are the only claim
        # a lane has; a stand-in that names none of them gets an empty account rather than a
        # borrowed one, and nothing the shim adds is ever counted as a counter.
        self.assertEqual({}, gtao["values"], gtao)
        self.assertEqual([], gtao["foreign_keys"], gtao)
        self.assertIn("stage", gtao["chain_keys"], gtao)
        self.assertNotIn("shared", gtao["chain_keys"], gtao)


# -- what is missing or broken ------------------------------------------

class AbsentModuleTest(_AssembleCase):
    """A tree dev4 has not landed in: those slots are absent, and nothing is invented for them.

    The door answers only ``STAND_IN_GROUPS``, which is how a case reaches the absent-module
    path without deleting a module from the checkout. ``shadow.py`` and ``hiz.py`` are in this
    tree now, so this is the shape the rule keeps rather than the state of the branch.
    """

    def setUp(self):
        self.table = self.build(**_landed_modules())

    def test_exactly_the_absent_modules_slots_go_unregistered(self):
        self.assertEqual(sorted(self.table),
                         sorted(slot for slot, row in EXPECTED_MAP.items()
                                if row[0] in STAND_IN_GROUPS))
        self.assertEqual(self.table.missing_slots(), ["shadow", "hiz"])

    def test_the_reason_is_one_ascii_line_per_group(self):
        self.assertEqual(sorted(self.table.failures), ["hiz", "shadow"])
        for key, reason in self.table.failures.items():
            self.assertNotIn("\n", reason, key)
            self.assertTrue(all(32 <= ord(ch) < 127 for ch in reason), repr(reason))
            self.assertIn("is not available", reason)
        notes = self.table.notes()
        self.assertEqual(len(notes), 2)
        self.assertTrue(all(note.startswith("arp stage ") for note in notes), notes)

    def test_the_pipeline_reports_those_slots_as_absent(self):
        pipeline = AdvRenderPipeline(object())
        self.addCleanup(pipeline.dispose)
        pipeline.set_stages(dict(self.table))
        ctx = ArpFrameContext(state={"enable": True}, width=64, height=48)
        records = dict((r.name, r) for r in pipeline.plan(ctx))
        for slot in ("shadow", "hiz"):
            self.assertIsNone(records[slot].stage, slot)
            self.assertEqual(records[slot].reason, "no stage registered", slot)
        for slot in ("visibility", "shading", "tonemap"):
            self.assertIsNotNone(records[slot].stage, slot)

    def test_no_placeholder_is_registered_for_a_missing_group(self):
        for slot in ("shadow", "hiz"):
            self.assertNotIn(slot, self.table)
        self.assertNotIn("shadow", [type(s).__name__ for s in self.table.values()])

    def test_a_group_whose_classes_are_absent_is_reported_not_invented(self):
        empty = types.SimpleNamespace()
        table = self.build(**_landed_modules(raster=empty, ao=empty, post=empty))
        self.assertEqual(len(table), 0, "the assembly invented a stage")
        self.assertEqual(sorted(table.failures),
                         ["ao", "hiz", "post", "shading", "shadow", "visibility"],
                         table.failures)
        for group in ("visibility", "shading", "ao", "post"):
            self.assertIn("no callable", table.failures[group], table.failures[group])


class FailingConstructorTest(_AssembleCase):
    """A constructor that raises costs its own group, and says why in one line."""

    def test_the_ao_group_can_raise_and_the_rest_still_arrives(self):
        modules = _landed_modules()
        modules["ao"].AoStage.ctor_fail = RuntimeError(
            "arp ao needs a queue\nand a device")
        table = self.build(**modules)
        self.assertEqual(table.missing_slots(),
                         ["shadow", "hiz", "dfao", "gtao", "contact"],
                         "missing_slots is reported in frame order")
        self.assertEqual(sorted(k for k in table.failures if "/" in k), ["ao/AoStage"])
        reason = table.failures["ao/AoStage"]
        self.assertNotIn("\n", reason)
        self.assertIn("arp ao needs a queue and a device", reason)
        for slot in ("visibility", "shading", "composite", "tonemap"):
            self.assertIn(slot, table, slot)

    def test_a_failing_ground_leaves_the_visibility_slot_registered_alone(self):
        modules = _landed_modules()
        modules["raster"].ArpGroundStage.ctor_fail = RuntimeError("no arp_ground shader")
        table = self.build(**modules)
        pair = table["visibility"]
        self.assertIsInstance(pair, StagePair)
        self.assertEqual([name for name, _o in pair.members], ["arp-visibility"])
        self.assertEqual(sorted(k for k in table.failures if "/" in k),
                         ["visibility/ArpGroundStage"])
        self.assertEqual(table.missing_slots(), ["shadow", "hiz"],
                         "a missing optional member was counted as a missing slot")

    def test_the_mandatory_member_is_the_one_that_takes_the_slot_down(self):
        modules = _landed_modules()
        modules["raster"].ArpVisibilityStage.ctor_fail = RuntimeError("nope")
        table = self.build(**modules)
        self.assertNotIn("visibility", table)
        self.assertEqual(sorted(k for k in table.failures if "/" in k),
                         ["visibility/ArpVisibilityStage"])
        self.assertIn("visibility", table.missing_slots())
        self.assertIn("shading", table, "the whole raster module was abandoned")

    def test_no_device_is_a_caller_error_not_a_note(self):
        with self.assertRaises(stages_module.ArpStagesError):
            build_stages(None)


class PlanOrderTest(unittest.TestCase):
    """The route the table is designed for, with the switches SPEC 5 names."""

    def setUp(self):
        original = stages_module.stage_module
        # The dev4 stand-ins are assembled here as well: "attach by name" is only observable
        # once the module answers, and a slot with no object is a wiring gap rather than a
        # route decision. AbsentModuleTest pins the other half.
        stages_module.stage_module = _Door(**_landed_modules(
            shadow=types.SimpleNamespace(ShadowStage=_stage_class("ShadowStage")),
            hiz=types.SimpleNamespace(ArpHizStage=_stage_class("ArpHizStage"))))
        self.addCleanup(setattr, stages_module, "stage_module", original)
        self.table = build_stages(object())
        self.pipeline = AdvRenderPipeline(object())
        self.addCleanup(self.pipeline.dispose)
        self.pipeline.set_stages(dict(self.table))

    def _route(self, state):
        ctx = ArpFrameContext(state=dict(state), width=32, height=32)
        return dict((r.name, r) for r in self.pipeline.plan(ctx))

    def test_an_ao_free_frame_has_no_composite(self):
        records = self._route({"enable": True, "gtao.enable": False,
                               "contact.enable": False, "dfao.enable": False,
                               "taa.enable": True})
        self.assertFalse(records["composite"].in_route)
        self.assertEqual(records["composite"].reason, "off: no AO term to multiply")
        self.assertTrue(records["tonemap"].in_route)
        self.assertFalse(records["smaa"].in_route)

    def test_a_marching_frame_wants_the_hiz_module_by_name(self):
        """The assembly finds ``hiz.py`` by name and the plan routes it for the passes that
        march: ``hiz`` has no switch of its own, it runs when something reads the pyramid."""
        records = self._route({"enable": True, "gtao.enable": True,
                               "contact.enable": False, "dfao.enable": False})
        self.assertTrue(records["hiz"].in_route,
                        "a frame that marches the depth buffer asked for no pyramid")
        self.assertEqual(type(records["hiz"].stage).__name__, "ArpHizStage",
                         "the module's class was not attached under its own name")
        quiet = self._route({"enable": True, "gtao.enable": False,
                             "contact.enable": False, "dfao.enable": False})
        self.assertFalse(quiet["hiz"].in_route)
        self.assertEqual(quiet["hiz"].reason, "off: nothing marches the depth buffer")

    def test_an_absent_dev4_slot_is_reported_not_invented(self):
        """With no ``hiz.py`` in the tree the slot stays empty and the plan calls it absent."""
        original = stages_module.stage_module
        stages_module.stage_module = _Door(**_landed_modules())
        self.addCleanup(setattr, stages_module, "stage_module", original)
        table = build_stages(object())
        pipeline = AdvRenderPipeline(object())
        self.addCleanup(pipeline.dispose)
        pipeline.set_stages(dict(table))
        records = dict((r.name, r) for r in pipeline.plan(ArpFrameContext(
            state={"enable": True, "gtao.enable": True}, width=32, height=32)))
        self.assertIsNone(records["hiz"].stage,
                          "hiz must stay unregistered until dev4 lands, not be invented")
        self.assertEqual(records["hiz"].reason, "no stage registered")
        self.assertFalse(records["hiz"].in_route)
        self.assertNotIn("hiz", table)


# -- a real frame -------------------------------------------------------

#: One thread per texel of the visibility buffer, one atomic add per texel the raster wrote.
#: Exists because that buffer cannot be copied out (SPEC 5.1 gives it attachment and sampling
#: only) while sampling the very same texture from a compute shader is perfectly legal.
_PROBE_WGSL = """
struct ArpProbeCounter {
    value: atomic<u32>,
};

@group(0) @binding(0) var<storage, read_write> counter: ArpProbeCounter;
@group(0) @binding(1) var ids: texture_2d<u32>;

@compute @workgroup_size(8, 8, 1)
fn count_ids(@builtin(global_invocation_id) gid: vec3<u32>) {
    let size = textureDimensions(ids);
    if (gid.x >= size.x || gid.y >= size.y) {
        return;
    }
    let texel = textureLoad(ids, vec2<i32>(i32(gid.x), i32(gid.y)), 0);
    if (texel.w != 0u) {
        atomicAdd(&counter.value, 1u);
    }
}
"""


@unittest.skipUnless(FULL, "draws a real offscreen ARP frame; the default tier is CPU only")
class RealFrameTest(unittest.TestCase):
    """The assembly inside a renderer: does an ARP frame actually encode passes."""

    WIDTH = 64
    HEIGHT = 48
    #: The slots this tree can fill end to end: the visibility raster, and the post chain
    #: whose shader only needs ``common``. Everything below is landed code and landed WGSL.
    LANDED_ROUTE = ("visibility", "composite", "tonemap")
    #: The slots whose stage objects are registered and whose shader chain is not: shading
    #: wants dev4's ``arp_lib_shadow.wgsl`` and the AO lanes want ``arp_lib_hiz.wgsl``. They
    #: are asserted as reported failures rather than as route entries, because that is the
    #: contract the assembly owes either way, and it holds when dev4 lands too.
    BLOCKED_SLOTS = ("shading", "dfao", "gtao", "contact")

    def setUp(self):
        from atreeviewer.render import _fake, camera_util, device as device_util
        from atreeviewer.render.geometry import RenderItem
        from atreeviewer.render.renderer import ViewerRenderer
        self._fake = _fake
        self._camera_util = camera_util
        self._RenderItem = RenderItem
        self._ViewerRenderer = ViewerRenderer
        try:
            _adapter, device, _queue = device_util.get_device()
        except Exception as exc:  # pragma: no cover - environment dependent
            self.skipTest("no wgpu device: %s" % exc)
        self.device = device

    def _renderer(self):
        renderer = self._ViewerRenderer(self.device, "rgba8unorm", self.WIDTH,
                                        self.HEIGHT)
        self.addCleanup(renderer.dispose)
        # Held on the instance rather than in a local, and the reason is a lifetime: the
        # uploaded ``GpuGeometry`` keeps its source behind ``owner``, a weakref, and a frame
        # that borrows the table has to re-pack from those CPU bytes whenever the buffers are
        # not legal copy sources. A local here dies when this method returns, the merge
        # finds no live source, the table comes back empty, and the frame measures a scene the
        # test still believes it built.
        self.geometry = self._fake.cube_geometry(representation_index=11, half=0.7)
        ident = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
        camera = self._camera_util.fit_view(self.geometry.bounds,
                                            float(self.WIDTH) / float(self.HEIGHT))
        renderer.set_camera(*camera[:3])
        # A table before the items: ``_rebuild_draws`` drops every element range whose
        # material group is missing (contract 9.5), so a scene without one reaches the frame
        # as an empty draw list, and an empty draw list makes the visibility pass a clear.
        renderer.set_materials(self._fake.material_table(count=1))
        entry = renderer.geometry_cache.upload(self.geometry, ident)
        renderer.set_items([self._RenderItem(geo=entry, node=1, representation_index=11)])
        self.assertEqual(len(renderer._draws), 1, "the test scene reached no draw")
        return renderer

    def _frame(self, params):
        """One real ARP frame through the seam, plus the report it left behind."""
        renderer = self._renderer()
        renderer.set_arp_params(dict(params))
        renderer.set_arp_enabled(True)
        renderer.render()
        section = renderer.stats()["arp"]
        self.assertTrue(section["active"],
                        "the arp frame was refused: %s" % section["reason"])
        return renderer, list(renderer._arp.route), renderer._arp.arp_stats()

    def _occupied_texels(self, renderer):
        """How many texels of the visibility buffer hold an id.

        ``ArpTargetPool`` allocates that texture ``RENDER_ATTACHMENT | TEXTURE_BINDING``
        (SPEC 5.1) -- the shape the raster needs and the shape a copy refuses -- so the
        count comes from a compute pass that samples it instead: one thread per texel, one
        atomic add per non empty texel. The fragment writes ``vec4u(draw, primitive, node,
        1u)`` over a clear to zero, so the fourth channel is the "this texel was written"
        bit, which is also what ``tests/test_advrender_visibility.py`` counts sky on.
        """
        targets = renderer._arp.targets
        self.assertIsNotNone(targets, "the pipeline never allocated its targets")
        self.assertIsNotNone(targets.visibility, "there is no visibility target to read")
        device = self.device
        module = device.create_shader_module(label="arp-stage-probe", code=_PROBE_WGSL)
        layout = device.create_bind_group_layout(label="arp-stage-probe-layout", entries=[
            {"binding": 0, "visibility": int(wgpu.ShaderStage.COMPUTE),
             "buffer": {"type": "storage", "has_dynamic_offset": False}},
            {"binding": 1, "visibility": int(wgpu.ShaderStage.COMPUTE),
             "texture": {"sample_type": "uint", "view_dimension": "2d",
                         "multisampled": False}},
        ])
        probe = device.create_compute_pipeline(
            label="arp-stage-probe",
            layout=device.create_pipeline_layout(
                label="arp-stage-probe-pipeline", bind_group_layouts=[layout]),
            compute={"module": module, "entry_point": "count_ids"})
        counter = device.create_buffer(
            label="arp-stage-probe-counter", size=4,
            usage=int(wgpu.BufferUsage.STORAGE) | int(wgpu.BufferUsage.COPY_DST)
            | int(wgpu.BufferUsage.COPY_SRC))
        readback = device.create_buffer(
            label="arp-stage-probe-readback", size=4,
            usage=int(wgpu.BufferUsage.COPY_DST) | int(wgpu.BufferUsage.MAP_READ))
        group = device.create_bind_group(
            label="arp-stage-probe-group", layout=layout,
            entries=[{"binding": 0, "resource": counter},
                     {"binding": 1, "resource": targets.visibility_view}])
        device.queue.write_buffer(counter, 0, bytes(4))
        encoder = device.create_command_encoder(label="arp-stage-probe-encoder")
        compute = encoder.begin_compute_pass(label="arp-stage-probe-pass")
        compute.set_pipeline(probe)
        compute.set_bind_group(0, group)
        compute.dispatch_workgroups(-(-self.WIDTH // 8), -(-self.HEIGHT // 8), 1)
        compute.end()
        encoder.copy_buffer_to_buffer(counter, 0, readback, 0, 4)
        device.queue.submit([encoder.finish()])
        try:
            readback.map_sync(wgpu.MapMode.READ)
            raw = bytes(readback.read_mapped()[:4])
        finally:
            for release in (readback.unmap, counter.destroy, readback.destroy):
                try:
                    release()
                except Exception:
                    pass
        return int(np.frombuffer(raw, dtype=np.uint32)[0])

    def test_the_registered_slots_encode_into_one_frame(self):
        """The point of the assembly: with ARP on, a frame encodes real passes."""
        renderer, route, stats = self._frame({
            "enable": True, "gtao.enable": True, "contact.enable": True,
            "dfao.enable": True, "taa.enable": False, "shadow.enable": False,
            "ground.enable": False})
        notes = stats["notes"]
        for slot in self.LANDED_ROUTE + ("smaa",):
            self.assertIn(slot, route, "route %s left %s out: %s" % (route, slot, notes))
        self.assertNotIn("taa", route, "taa.enable is false and the route ignored it")
        self.assertNotIn("shadow", route, "shadow.enable is false and the route ignored it")
        # The once per frame guard on a device rather than in a stand-in: the post group is
        # one object behind four slots, and it drew its chain once for the frame.
        stages = stats["stages"]
        self.assertEqual(stages["tonemap"]["shared"]["group"],
                         ["composite", "taa", "smaa", "tonemap"], stages["tonemap"])
        for slot in ("composite", "taa", "smaa", "tonemap"):
            self.assertEqual(stages[slot]["frames"], 1,
                             "the shared post chain reported %s for a one frame session"
                             % stages[slot]["frames"])
        self.assertEqual(len(set(stages[slot]["shared"]["inner"] for slot in
                                 ("composite", "taa", "smaa", "tonemap"))), 1,
                         "the post slots were not driven by one object")
        # SPEC 6.2: a pass that cannot build is a note, never a lost frame. The AO lanes and
        # the shading pass want dev4's arp_lib_hiz / arp_lib_shadow include bodies, which are
        # not in this tree, so they may be the passes that fail here. What is required of the
        # assembly is that each one says so instead of taking the frame with it.
        for slot in self.BLOCKED_SLOTS:
            if slot in route:
                continue
            self.assertTrue(stats["passes"][slot]["failures"] or
                            any(slot in note for note in notes),
                            "%s left the route without a note: %s" % (slot, notes))
        members = stats["stages"]["visibility"]["members"]["arp-visibility"]
        counted = {key: members[key] for key in sorted(members)
                   if key in ("draws", "draws_skipped", "frames", "draw_set_switches")}
        occupied = self._occupied_texels(renderer)
        self.assertGreater(occupied, 0,
                           "the visibility target is empty: stage %s of %s, notes %s"
                           % (counted, renderer._arp.targets.visibility, notes))
        self.assertLess(occupied, self.WIDTH * self.HEIGHT,
                        "every texel holds an id, so nothing was rasterised against a sky")
        # Job 2's other half: what the assembly could not register reaches the note lane.
        lane = renderer.fidelity_notes()["arp"]
        self.assertTrue(any("shadow" in note for note in lane), lane)

    def test_the_aa_switch_moves_the_route_without_losing_the_frame(self):
        """SPEC 5.4's "off means off", through the assembly rather than around it."""
        _renderer, route, stats = self._frame({
            "enable": True, "gtao.enable": False, "contact.enable": False,
            "dfao.enable": False, "taa.enable": True, "shadow.enable": False,
            "ground.enable": False})
        for slot in ("visibility", "tonemap", "taa"):
            self.assertIn(slot, route, "route %s, notes %s" % (route, stats["notes"]))
        self.assertNotIn("smaa", route, "smaa runs only when taa does not")
        for slot in ("dfao", "gtao", "contact", "composite"):
            self.assertNotIn(slot, route, "a switch that was off reached the route")
        self.assertTrue(stats["passes"]["visibility"]["encoded"], stats["passes"])

    def test_a_released_source_still_merges_because_the_upload_is_a_copy_source(self):
        """The released-asset case, which the device copy path no longer strands.

        ``_renderer`` keeps the source object alive because a host side re-pack needs it. This
        frame does not re-pack: ``geometry._buffer_set_for`` carries ``COPY_SRC``, so
        ``sources._stage`` copies the attribute and index streams on the device and the merge
        needs only the buffers -- which the live ``GpuGeometry`` still holds. The shipped draw
        list kept its one draw across the collection, so an ARP table that came out empty here
        would be the parity break, not the answer. What a released *entry* costs the table is
        still refused and still noted: ``buffer_unusable`` drops the record, and the note lane
        for a table that merged nothing is pinned in ``tests/test_advrender_sources.py`` by
        :meth:`PlanTableTest.test_a_geometry_with_no_source_and_no_copy_src_is_dropped`.
        """
        renderer = self._renderer()
        del self.geometry
        gc.collect()
        renderer.set_arp_params({"enable": True, "shadow.enable": False,
                                 "ground.enable": False})
        renderer.set_arp_enabled(True)
        renderer.render()
        section = renderer.stats()["arp"]
        self.assertTrue(section["active"],
                        "an empty draw table refused the frame: %s" % section["reason"])
        self.assertEqual(1, len(renderer._draws),
                         "the shipped path lost its draw too, so this is not the arp merge alone")
        notes = renderer._arp.arp_stats()["notes"]
        self.assertFalse(any("draw table" in note for note in notes),
                         "the merge refused a geometry the device still holds: %s" % notes)
        self.assertGreater(self._occupied_texels(renderer), 0,
                           "a copyable upload left the visibility buffer empty")


if __name__ == "__main__":
    unittest.main(verbosity=2)
