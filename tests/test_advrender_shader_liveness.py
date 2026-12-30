"""A WGSL compile refusal costs a note and a counter, never the frame, and is read.

The fault-tolerance contract (docs/CONTRACT.md, SPEC 6.2) says a failing pass must
cost a note, not the frame. For a shader module that stops compiling -- a driver
update, a WGSL dialect change, a bad merge of a shader file -- that is exactly what
the tree already does: the loader raises synchronously inside
``create_shader_module``, the raster stage latches itself down through ``_fail``,
notes ``"<label> disabled: <one line>"``, and for an optional slot member (the ground
plane inside the visibility pair) the frame still presents, because the pair's
mandatory half is untouched and the core slots never learn about it. What the tree
did not do before this file is read any of that: nothing asserted that the note is
written, that a counter moved, or that a recovery after the variant is fixed leaves
the stage drawing again. A shader that stopped compiling shipped silently green.

The cull got a liveness counter for exactly this class of failure -- the lesson
recorded when it landed: a note is not an assertion. The compile-refusal path now
carries ``compile_refusals`` beside the other liveness counters of
``_RasterStage`` (``frames``/``draws``/``draws_skipped``), incremented once per
refused ``_module`` call, and this file reads it three ways:

1. **The positive control, on a device.** The normal variant compiles, the ground
   pass encodes a frame, the note lane claims no refusal, and the counter is at
   zero. Without this half the negative below would not know the pass it broke is
   the pass that runs.
2. **The negative, on a device.** The loader is aimed at a temporary copy of the
   shipped shader directory with one marker function appended to
   ``arp_ground.wgsl`` (the loader's documented test door: ``ARP_SHADER_DIR`` is a
   module global "because a test aims the loader at a temporary tree by rebinding
   this name"). One renderer frame later: the frame still presents, the note lane
   carries exactly one ``"arp-ground disabled: arp shader module arp_ground
   failed: ..."`` line, and the ground's stats carry ``compile_refusals == 1``
   while the other raster members stay at zero -- the break landed on one pass.
3. **The recovery.** The normal variant is put back, the caches are dropped, the
   pipeline is reset, and the next frame compiles and draws again: the ground's
   ``frames`` move while ``compile_refusals`` stays at one, and the note lane does
   not repeat the refusal. The stage note list is cumulative and deduped by
   design, so "does not repeat" is pinned as the count staying at exactly one.

The CPU tier (always on) pins the counter's whole life against a device stand-in
whose ``create_shader_module`` refuses every module, and pins the loader door's
mechanics at the source level, so the guard is red on a machine with no adapter
too. The device tier is one test method, three frames, a 64x48 fixture -- the
smallest the suite uses -- and makes no timing claims.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import types
import unittest

import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

FULL = os.environ.get("ATREEVIEWER_FULL", "") == "1"

from atreeviewer.render.advrender import loader as loader_module  # noqa: E402
from atreeviewer.render.advrender import params as arp_params  # noqa: E402
from atreeviewer.render.advrender import raster as raster_module  # noqa: E402

#: The one-line refusal the stand-in device raises. The loader wraps whatever
#: ``create_shader_module`` raises into ``ShaderCompileError`` with the stem in
#: front, so the stage sees the stem and this text in one line.
REFUSAL_TEXT = "Parse error at 3:7 unexpected token 'not_a_symbol'"

#: The stable part of the note a refused ground compile writes: the stage's label,
#: the loader's stem, and the word the loader puts between them. Neither the WGSL
#: dialect nor the driver's own message text is pinned here -- only the two names
#: this repository owns.
REFUSAL_NOTE = "arp-ground disabled: arp shader module arp_ground failed"

#: The WGSL the negative case appends to the copied tree. ``not_a_symbol`` is the
#: marker ``tests/test_render_channels.py`` already proves ``create_shader_module``
#: refuses synchronously on this binding, so the raise lands in ``_module`` and not
#: in some later draw that a latched-down frame would skip.
BROKEN_WGSL = "\nfn broken() -> f32 { return not_a_symbol; }\n"


def _state(**overrides):
    # type: (** object) -> dict
    """A complete ARP state with the pipeline and the floor on, the rest at defaults."""
    base = {"enable": True, "ground.enable": True, "taa.enable": False,
            "shadow.enable": False, "dfao.enable": False, "gtao.enable": False,
            "contact.enable": False}
    base.update(overrides)
    return arp_params.normalize(base)


def _context(**overrides):
    # type: (** object) -> types.SimpleNamespace
    """The frame context a failing ensure actually reads: the state and nothing else.

    ``ArpGroundStage._ensure`` asks for the module as its first statement, so the
    refusal fires before the stage touches a plane lane, a draw set or a target.
    """
    ctx = types.SimpleNamespace()
    ctx.state = _state(**overrides)
    return ctx


class _RefusingDevice(object):
    """A device stand-in whose module door refuses every text, the way a broken
    WGSL file does on a real adapter: synchronously, at ``create_shader_module``."""

    def __init__(self, message=REFUSAL_TEXT):
        # type: (str) -> None
        self._message = message

    def create_shader_module(self, label=None, code=None):
        # type: (object, object) -> object
        raise RuntimeError(self._message)


class CompileRefusalCounterTest(unittest.TestCase):
    """The counter moves exactly when the compile door refuses, and the note stays
    one line that never repeats."""

    def _stage(self):
        # type: () -> raster_module.ArpGroundStage
        """A ground stage on the refusing device, nothing else built."""
        return raster_module.ArpGroundStage(_RefusingDevice())

    def test_the_counter_is_born_zero_beside_the_liveness_counters(self):
        # type: () -> None
        """compile_refusals starts at zero next to frames/draws/draws_skipped."""
        stats = self._stage().stats()
        self.assertEqual(stats["compile_refusals"], 0)
        self.assertEqual(stats["frames"], 0)
        self.assertEqual(stats["draws"], 0)
        self.assertEqual(stats["draws_skipped"], 0)
        self.assertTrue(stats["active"], "a stage that never refused is not dead")

    def test_a_refused_compile_costs_one_note_and_one_count(self):
        # type: () -> None
        """One failed ensure raises, latches the stage down, and counts one refusal.

        The note is the contract's sentence in the stage's own words -- label, stem,
        the loader's verdict, then the driver's line -- and it is one ASCII line,
        because it is sized for a status bar (contract 10.71's shape for a reason).
        """
        stage = self._stage()
        with self.assertRaises(raster_module.ArpRasterError) as caught:
            stage.ensure(_context())
        message = str(caught.exception)
        self.assertEqual(len(message.splitlines()), 1)
        self.assertTrue(message.isascii())
        self.assertIn("arp-ground", message)
        self.assertIn("arp shader module arp_ground failed", message)
        stats = stage.stats()
        self.assertEqual(stats["compile_refusals"], 1, "the refusal did not reach the counter")
        self.assertFalse(stats["active"], "a refused compile must latch the stage down")
        self.assertTrue(stats["error"].startswith("arp shader module arp_ground failed"))
        notes = stage.notes()
        self.assertEqual(notes, ["%s: %s" % (REFUSAL_NOTE, REFUSAL_TEXT)], notes)
        for line in notes:
            self.assertEqual(len(line.splitlines()), 1)
            self.assertTrue(line.isascii())

    def test_the_latch_holds_without_a_second_count(self):
        # type: () -> None
        """A latched stage ensures quietly: no second raise, no second count."""
        stage = self._stage()
        with self.assertRaises(raster_module.ArpRasterError):
            stage.ensure(_context())
        stage.ensure(_context())  # must not raise: the latch short-circuits the door
        stats = stage.stats()
        self.assertEqual(stats["compile_refusals"], 1, "a quiet latch re-counted")
        refusal = [line for line in stage.notes() if line.startswith("arp-ground disabled:")]
        self.assertEqual(len(refusal), 1, stage.notes())

    def test_a_reset_reopens_the_door_and_the_dedup_holds(self):
        # type: () -> None
        """After a reset the next ensure refuses again; the note is not written twice.

        The counter is the liveness evidence (it moved again), the note list is the
        report a reader sees (one line, deduped) -- the same split the cull counters
        were added for. A second refusal after a reset is a new fact and a new count,
        but the text is the text the reader already saw, so the list does not grow.
        """
        stage = self._stage()
        with self.assertRaises(raster_module.ArpRasterError):
            stage.ensure(_context())
        stage.reset("manual")
        with self.assertRaises(raster_module.ArpRasterError):
            stage.ensure(_context())
        stats = stage.stats()
        self.assertEqual(stats["compile_refusals"], 2, "the reopened door did not count")
        self.assertFalse(stats["active"])
        refusal = [line for line in stage.notes() if line.startswith("arp-ground disabled:")]
        self.assertEqual(len(refusal), 1, "the refusal note repeated: %r" % (stage.notes(),))
        self.assertIn("reset for manual", stage.notes())


class LoaderDoorTest(unittest.TestCase):
    """The door the device tier drives: rebind the loader's directory, drop the caches."""

    def setUp(self):
        # type: () -> None
        self._saved_dir = loader_module.ARP_SHADER_DIR

    def tearDown(self):
        # type: () -> None
        loader_module.ARP_SHADER_DIR = self._saved_dir
        loader_module.clear_cache()

    def _tree_with(self, stem, marker):
        # type: (str, str) -> str
        """A full copy of the shipped shader tree outside the repo, with one marker
        function appended to one file -- the whole tree, so the other stages compile
        the bytes they always compile."""
        tmp = tempfile.mkdtemp(prefix="arp_shader_liveness_")
        self.addCleanup(shutil.rmtree, tmp, True)
        tree = os.path.join(tmp, "shaders")
        shutil.copytree(self._saved_dir, tree)
        path = os.path.join(tree, stem + loader_module.SHADER_SUFFIX)
        with open(path, "a", encoding="ascii") as handle:
            handle.write(marker)
        return tree

    def test_the_loader_serves_whatever_tree_is_aimed_at(self):
        # type: () -> None
        """A rebind plus clear_cache swaps the text the loader serves, and back again.

        This is the door's own mechanics, read at the source level so the guard is
        red without an adapter too: the compiled-module caches are keyed on the
        device, so a test that rebinds the directory without dropping the caches
        would be testing the old tree.
        """
        marker = "fn broken_liveness_marker() -> f32 { return 0.0; }"
        clean = loader_module.read_arp_source("arp_ground")
        self.assertNotIn("broken_liveness_marker", clean)
        loader_module.ARP_SHADER_DIR = self._tree_with("arp_ground", "\n" + marker + "\n")
        loader_module.clear_cache()
        broken = loader_module.read_arp_source("arp_ground")
        self.assertIn(marker, broken)
        loader_module.ARP_SHADER_DIR = self._saved_dir
        loader_module.clear_cache()
        self.assertNotIn("broken_liveness_marker", loader_module.read_arp_source("arp_ground"))


@unittest.skipUnless(FULL, "needs ATREEVIEWER_FULL=1: a real adapter, three frames")
class ArpShaderLivenessDeviceTest(unittest.TestCase):
    """One adapter, one 64x48 scene, three frames: healthy, broken, recovered.

    The injection goes through the loader's documented door (``ARP_SHADER_DIR`` is
    a module global "because a test aims the loader at a temporary tree by
    rebinding this name"), so no production hook beyond the counter exists. The
    temporary tree is a full copy of the shipped shader directory with
    ``arp_ground.wgsl`` broken, which is why exactly one pass of the route refuses:
    the visibility pair's mandatory member compiles the untouched ``arp_mesh``.
    """

    WIDTH = 64
    HEIGHT = 48

    #: The ARP state the frames run: the pipeline and the floor on, every pass a
    #: liveness guard does not need off. The card this runs on is shared, so the
    #: fixture is the smallest the suite uses and the route keeps the two core
    #: rasters, the post chain and the floor -- nothing else.
    DEVICE_PARAMS = {
        "enable": True,
        "ground.enable": True,
        "taa.enable": False,
        "shadow.enable": False,
        "dfao.enable": False,
        "gtao.enable": False,
        "contact.enable": False,
    }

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
        # type: () -> object
        """A renderer with the one-draw cube scene the assembly tests use."""
        renderer = self._ViewerRenderer(self.device, "rgba8unorm", self.WIDTH,
                                        self.HEIGHT)
        self.addCleanup(renderer.dispose)
        self.geometry = self._fake.cube_geometry(representation_index=11, half=0.7)
        ident = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
        camera = self._camera_util.fit_view(self.geometry.bounds,
                                            float(self.WIDTH) / float(self.HEIGHT))
        renderer.set_camera(*camera[:3])
        # A table before the items: a scene without one reaches the frame as an
        # empty draw list (contract 9.5), and an empty draw list is a frame of sky.
        renderer.set_materials(self._fake.material_table(count=1))
        entry = renderer.geometry_cache.upload(self.geometry, ident)
        renderer.set_items([self._RenderItem(geo=entry, node=1,
                                             representation_index=11)])
        self.assertEqual(len(renderer._draws), 1, "the test scene reached no draw")
        return renderer

    def _arm(self, renderer):
        # type: (object) -> None
        """Publish the guard's state and switch ARP on, in the caller's order."""
        renderer.set_arp_params(dict(self.DEVICE_PARAMS))
        renderer.set_arp_enabled(True)

    def _ground_stats(self, renderer):
        # type: (object) -> dict
        """The visibility pair's optional member, read off ``stats()["arp"]``."""
        section = renderer.stats()["arp"]
        pipeline = section.get("pipeline") or {}
        members = ((pipeline.get("stages") or {}).get("visibility") or {}).get("members") or {}
        ground = members.get("arp-ground")
        self.assertIsNotNone(ground, "the visibility slot did not report the ground member")
        return ground

    def _refusal_lines(self, notes):
        # type: (object) -> list
        """The note lines that claim this ground compile refused."""
        return [line for line in notes if REFUSAL_NOTE in line]

    @staticmethod
    def _restore_loader(saved_dir):
        # type: (str) -> None
        loader_module.ARP_SHADER_DIR = saved_dir
        loader_module.clear_cache()

    def test_a_broken_variant_costs_its_note_not_the_frame(self):
        # type: () -> None
        """Healthy compiles and draws; broken presents and names the refusal;
        recovery compiles and draws again without the note repeating."""
        saved_dir = loader_module.ARP_SHADER_DIR
        self.addCleanup(self._restore_loader, saved_dir)

        # -- frame 1, the positive control: the normal variant compiles and draws.
        healthy = self._renderer()
        self._arm(healthy)
        healthy.render()
        section = healthy.stats()["arp"]
        self.assertTrue(section["active"], section.get("reason"))
        self.assertEqual(section["frames"], 1, "the healthy frame did not submit")
        ground = self._ground_stats(healthy)
        self.assertEqual(ground["frames"], 1,
                         "the ground pass did not encode on the healthy frame, so the "
                         "pass this guard breaks is not the pass that runs")
        self.assertEqual(ground["compile_refusals"], 0,
                         "the normal variant compiled clean, so the counter must be at zero")
        self.assertFalse([line for line in section["notes"]
                          if "disabled: " in line or "shader module" in line],
                         "the healthy frame claimed a refusal: %r" % (section["notes"],))
        bitmap = healthy.read_pixels().copy()
        self.assertEqual(bitmap.shape, (self.HEIGHT, self.WIDTH, 4))
        self.assertTrue(bitmap.any(), "the healthy frame delivered a flat picture")
        healthy.dispose()

        # -- frame 2, the negative: one broken variant on one pass, and the frame
        # -- still presents. This is the contract sentence this file exists for.
        tmp = tempfile.mkdtemp(prefix="arp_shader_liveness_")
        self.addCleanup(shutil.rmtree, tmp, True)
        tree = os.path.join(tmp, "shaders")
        shutil.copytree(saved_dir, tree)
        with open(os.path.join(tree, "arp_ground" + loader_module.SHADER_SUFFIX),
                  "a", encoding="ascii") as handle:
            handle.write(BROKEN_WGSL)
        loader_module.ARP_SHADER_DIR = tree
        loader_module.clear_cache()
        broken = self._renderer()
        self._arm(broken)
        broken.render()
        section = broken.stats()["arp"]
        self.assertTrue(section["active"],
                        "the broken ground cost the frame, not a note: %s" % section.get("reason"))
        self.assertEqual(section["frames"], 1,
                         "the refusal voided the ARP frame instead of one pass")
        bitmap = broken.read_pixels().copy()
        self.assertEqual(bitmap.shape, (self.HEIGHT, self.WIDTH, 4))
        self.assertTrue(bitmap.any(),
                        "the frame with the broken ground delivered a flat picture")
        notes = list(section["notes"])
        refusal = self._refusal_lines(notes)
        self.assertEqual(len(refusal), 1, "exactly one refusal note was expected: %r" % (notes,))
        line = refusal[0]
        self.assertEqual(len(line.splitlines()), 1, "the note is not one line: %r" % line)
        self.assertTrue(line.isascii(), "the note is not ASCII: %r" % line)
        ground = self._ground_stats(broken)
        self.assertEqual(ground["compile_refusals"], 1, "the refusal did not reach the counter")
        self.assertEqual(ground["frames"], 0, "a latched-down stage encoded a frame")
        self.assertFalse(ground["active"], "the refused stage did not report itself down")
        self.assertTrue(ground.get("error", "").startswith("arp shader module arp_ground failed"))
        pipeline = broken.stats()["arp"]["pipeline"]
        members = pipeline["stages"]["visibility"]["members"]
        self.assertEqual(members["arp-visibility"]["compile_refusals"], 0,
                         "the break leaked into the mandatory member of the pair")
        self.assertEqual(pipeline["stages"]["shading"]["compile_refusals"], 0,
                         "the break leaked into the shading pass")
        self.assertEqual(pipeline["stages"]["shading"]["frames"], 1,
                         "the shading pass stopped drawing with the ground")

        # -- frame 3, the recovery: the normal variant back, caches dropped, the
        # -- pipeline reset. The stage compiles again and draws again, and the one
        # -- refusal note stays one note.
        loader_module.ARP_SHADER_DIR = saved_dir
        loader_module.clear_cache()
        broken._arp.reset("manual")
        broken.render()
        section = broken.stats()["arp"]
        self.assertTrue(section["active"], section.get("reason"))
        self.assertEqual(section["frames"], 2, "the recovery frame did not submit")
        bitmap = broken.read_pixels().copy()
        self.assertEqual(bitmap.shape, (self.HEIGHT, self.WIDTH, 4))
        ground = self._ground_stats(broken)
        self.assertEqual(ground["frames"], 1,
                         "the ground pass did not draw again after the normal variant "
                         "returned: the refusal poisoned the session")
        self.assertEqual(ground["compile_refusals"], 1,
                         "the refusal history was lost, so the counter is not cumulative")
        self.assertEqual(len(self._refusal_lines(section["notes"])), 1,
                         "the refusal note repeated on a healthy frame: %r" % (section["notes"],))


# ---------------------------------------------------------------------------
# rev5: the remaining doors
#
# ``_module()`` is the compile door of the three latch-down raster passes; every
# other ARP pass compiles through its own door, and each door's refusal has a
# different REAL behavior. This section guards each of them against what it
# actually does, not against the raster pattern:
#
# * ``hiz`` (``HizStage._shader_module``, ``arp_hiz``) and ``shadow``
#   (``ShadowStage._module``, one variant of ``arp_shadow``) let the refusal
#   raise out of ``encode``; the pipeline lane catches it, so the refusal already
#   feeds a cumulative counter (``passes.<slot>.failures``) and the pipeline's
#   "skipped after a failure" note. Neither stage latches, so the guard pins the
#   retry: the note names the door, the lane counts the frame that failed, and
#   the frame after the source came back compiles again without a reset.
# * ``ao`` (``AoStage._module``, ``arp_ao``) and ``post`` (``PostStage._module``,
#   ``arp_post``) swallow their refusal inside the stage, so no pipeline lane
#   counter ever moves. Each got a ``compile_refusals`` counter of its own,
#   counted in ``_module`` before the raise -- the raster shape. Their real
#   behaviors differ: ao retries the compile every frame the switch asks for it
#   (the count climbs), post latches ``_dead`` between resets (the count stays at
#   one between them; dev1f's adjudication made ``PostStage.reset`` lift the latch,
#   the raster rule, so a reset re-opens the door and a refusal after one counts
#   again).
# * the visibility stage's indexed downgrade (``_ensure_indexed`` ->
#   ``_disable_indexed``) never latches the stage, only the capability: the note
#   exists (pinned by ``tests.test_advrender_visibility``), the shipped draw
#   keeps running, and the latch is ``_primitive_index = False``. A counter here
#   could only ever duplicate that boolean, so the guard pins the latch's
#   persistence through the device's build log instead: one refused attempt, then
#   the door is never knocked on again.
# ---------------------------------------------------------------------------


class _RefusingQueueDevice(_RefusingDevice):
    """The refusing device plus the ``queue`` attribute the ao and post stages store."""

    def __init__(self, message=REFUSAL_TEXT):
        # type: (str) -> None
        _RefusingDevice.__init__(self, message)
        self.queue = None


class AoCompileRefusalCounterTest(unittest.TestCase):
    """The ao counter's whole life, pinned against a refusing stand-in.

    The CPU tier runs the counter through the exact statement it was added to --
    ``AoStage._module`` -- rather than through a full stub encode: the note and the
    frame are the device tier's half (``AoDoorDeviceTest``), and the counter's own
    contract is that it moves on every refused resolve and never resets, because
    the lane retries the compile every frame.
    """

    def _stage(self):
        # type: () -> object
        from atreeviewer.render.advrender import ao as ao_module
        return ao_module.AoStage(_RefusingQueueDevice())

    def test_the_counter_is_born_zero_in_the_stats(self):
        # type: () -> None
        """compile_refusals starts at zero beside frames, and survives in stats()."""
        stats = self._stage().stats()
        self.assertEqual(stats["compile_refusals"], 0)
        self.assertEqual(stats["frames"], 0)

    def test_a_refused_compile_counts_and_the_lane_retries(self):
        # type: () -> None
        """Every refused resolve counts, cumulatively: the lane does not latch.

        The loader wraps the driver's refusal into ``ShaderCompileError``, the same
        refusal the raster stage's counter sees; ao differs from the raster stage in
        that nothing latches, so a second resolve of the same broken tree is a second
        count, not a quiet short-circuit.
        """
        from atreeviewer.render.advrender import ao as ao_module
        stage = self._stage()
        with self.assertRaises(loader_module.ShaderCompileError):
            stage._module(ao_module.AO_SHADER)
        self.assertEqual(stage.stats()["compile_refusals"], 1,
                         "the refused arp_ao compile did not reach the counter")
        with self.assertRaises(loader_module.ShaderCompileError):
            stage._module(ao_module.AO_SHADER)
        stats = stage.stats()
        self.assertEqual(stats["compile_refusals"], 2,
                         "the lane's retry was not counted: the door does not latch")
        self.assertEqual(stats["frames"], 0, "a refused compile must not count a frame")


class PostCompileRefusalCounterTest(unittest.TestCase):
    """The post counter's whole life, pinned against a refusing stand-in.

    ``ensure`` swallows the refusal and latches ``_dead``, so the counter is the
    latch evidence: zero or one for the stage's whole life. The CPU tier also pins
    the note shape and the one behavior a device test cannot see cheaply -- that
    the next ``ensure`` rebuilds the note list, so the refusal note itself is a
    per-frame report while the latch is what persists.
    """

    def _stage(self):
        # type: () -> object
        from atreeviewer.render.advrender import post as post_module
        return post_module.PostStage(_RefusingQueueDevice())

    def test_the_counter_is_born_zero_in_the_stats(self):
        # type: () -> None
        """compile_refusals starts at zero beside frames."""
        stats = self._stage().stats()
        self.assertEqual(stats["compile_refusals"], 0)
        self.assertEqual(stats["frames"], 0)

    def test_a_refused_compile_latches_once_and_a_reset_reopens_the_door(self):
        # type: () -> None
        """One refusal, one count, one dead stage; a reset is the fresh attempt.

        ``ensure`` never raises -- it notes, latches, and returns -- and every later
        ``ensure`` between resets returns before reaching ``_module``, so the count
        cannot grow there. The note a refusal writes is cleared by the next ``ensure``
        (the per-frame note lane by design); what persists is ``_dead``, and the dead
        stage's ``encode`` answers every frame with its own skip note instead of
        drawing. ``PostStage.reset`` lifts the latch -- the ``_RasterStage.reset`` rule
        ("including the failure latch"), the symmetry dev1f's adjudication closed -- so
        the ensure after one refuses again: a new fact and a new count, the raster
        counter's cumulative shape.
        """
        stage = self._stage()
        stage.ensure(types.SimpleNamespace())  # must not raise: the latch is inside
        stats = stage.stats()
        self.assertEqual(stats["compile_refusals"], 1,
                         "the refused arp_post compile did not reach the counter")
        self.assertEqual(stats["frames"], 0, "a refused compile must not count a frame")
        notes = stage.notes()
        self.assertEqual(len(notes), 1, notes)
        self.assertTrue(notes[0].startswith("arp post unavailable: "), notes)
        self.assertEqual(len(notes[0].splitlines()), 1)
        self.assertTrue(notes[0].isascii())
        stage.ensure(types.SimpleNamespace())
        self.assertEqual(stage.stats()["compile_refusals"], 1,
                         "a latched stage re-opened the compile door before any reset")
        self.assertEqual(stage.notes(), [],
                         "the refusal note is a per-frame report; the latch persists")
        stage.encode(None, None, None)
        notes = stage.notes()
        self.assertEqual(notes, ["arp post skipped: stage unavailable"], notes)
        self.assertEqual(len(notes[0].splitlines()), 1)
        self.assertTrue(notes[0].isascii())
        stage.reset("manual")
        self.assertEqual(stage.stats()["compile_refusals"], 1,
                         "a reset lost the refusal history: the counter is cumulative")
        stage.ensure(types.SimpleNamespace())  # the reopened door refuses again
        stats = stage.stats()
        self.assertEqual(stats["compile_refusals"], 2,
                         "the reopened door did not count the new refusal")
        notes = stage.notes()
        self.assertEqual(len(notes), 1, notes)
        self.assertTrue(notes[0].startswith("arp post unavailable: "), notes)
        self.assertEqual(len(notes[0].splitlines()), 1)
        self.assertTrue(notes[0].isascii())
        stage.encode(None, None, None)
        notes = stage.notes()
        self.assertEqual(notes, ["arp post skipped: stage unavailable"], notes)


class IndexedDowngradeLatchTest(unittest.TestCase):
    """The indexed downgrade latch, pinned across frames on the recorder stubs.

    ``tests.test_advrender_visibility.test_a_refused_indexed_descriptor_keeps_the_shipped_draw``
    pins the downgrade's first frame: one note, the shipped draw, no indexed
    pipelines in stats. What it cannot see is the latch's persistence -- that the
    downgraded stage stops asking, so the note does not repeat and no driver that
    changed its mind is asked twice per frame. The device tier cannot reach this
    door at all (the shared adapter grants ``primitive-index``, and building a
    second, feature-stripped device just to refuse one descriptor is scaffolding
    the contract does not need), so this is the CPU-tier pin the task's option (c)
    names: the stub's build log is the evidence.
    """

    def _refusing_device(self):
        # type: () -> object
        """The feature stub whose indexed pipelines are refused, and which counts
        every indexed pipeline descriptor it was handed."""
        from tests.test_advrender_visibility import _FeatureDevice

        class _Counting(_FeatureDevice):
            # type: (...) -> None
            def __init__(self, *args, **kwargs):
                _FeatureDevice.__init__(self, *args, **kwargs)
                self.indexed_attempts = 0

            def create_render_pipeline(self, **kwargs):
                if "indexed" in str(kwargs.get("label") or ""):
                    self.indexed_attempts += 1
                return _FeatureDevice.create_render_pipeline(self, **kwargs)

        return _Counting(indexed_refusal=RuntimeError)

    def _context(self):
        # type: () -> object
        """A one-draw-set context on the visibility suite's recorder stubs.

        The rows mirror the visibility suite's ``_ROWS``: two voxel ranges and one
        mesh range, so a downgraded stage draws all three the shipped way.
        """
        from tests.test_advrender_visibility import (_CpuBuffer, _CpuStub,
                                                     _CullDrawSet, _CullTargets,
                                                     _Context, _Record,
                                                     _camera_block, _params_block,
                                                     _shadow_block, _state)
        rows = (
            _Record(index_count=36, voxel=True, index_base=0, vertex_base=0),
            _Record(index_count=36, voxel=True, two_sided=True, index_base=36,
                    vertex_base=8),
            _Record(index_count=108, voxel=False, index_base=72, vertex_base=16),
        )
        # vis.cells off: the two-raster regime the visibility suite's own downgrade
        # pin runs under. The shipped default is cells on, and the cell form takes
        # the box rows away from these rasters entirely, which would leave this
        # fixture one mesh draw and no voxel rows to latch with.
        draws = _CullDrawSet(())
        draws.records = rows
        draws.vertex_buffer = _CpuBuffer(1 << 16, 0)
        draws.index_buffer = _CpuBuffer(1 << 16, 0)
        state = _state(**{"vis.cells": False})
        return _Context(
            camera=_camera_block(), params=_params_block(state),
            shadow=_shadow_block(), state=state, draws=draws,
            scene_aabb=((-1.0, -1.0, 0.0), (1.0, 1.0, 0.0)),
            scene_radius=1.4142135, frame_group=_CpuStub("frame_group"),
            targets=_CullTargets())

    def _draw_ops(self, encoder):
        # type: (object) -> list
        """The names of the draw commands one encode produced."""
        return [name for name, _ in encoder.ops if name in ("draw", "draw_indexed")]

    def test_the_downgrade_holds_and_never_knocks_on_the_door_again(self):
        # type: () -> None
        """One refused attempt, one note, and the shipped draw keeps running."""
        device = self._refusing_device()
        ctx = self._context()
        stage = raster_module.ArpVisibilityStage(device)
        self.addCleanup(stage.dispose)
        # Frame 1: the module compiles (the stub compiles anything), the first
        # indexed pipeline descriptor is refused, and the stage downgrades instead
        # of dying. One attempt, one single-line note, the shipped draw.
        stage.ensure(ctx)
        encoder = device.create_command_encoder(label="arp-liveness-f1")
        stage.encode(encoder, ctx, ctx.targets)
        self.assertEqual(device.indexed_attempts, 1,
                         "the refusal was not the first indexed attempt")
        self.assertEqual([line for line in stage.notes()
                          if "indexed visibility disabled" in line],
                         stage.notes(), "the downgrade must be the only note")
        note = stage.notes()[0]
        self.assertIn("indexed visibility disabled, non indexed draw kept", note)
        self.assertEqual(len(note.splitlines()), 1)
        self.assertTrue(note.isascii())
        stats = stage.stats()
        self.assertTrue(stats["active"], stats)
        self.assertNotIn("indexed_pipelines", stats)
        self.assertNotIn("primitive_index", stats)
        self.assertEqual(self._draw_ops(encoder), ["draw", "draw", "draw"],
                         "the shipped draw did not replace the indexed one")
        self.assertEqual(stats["vertex_slots"], 180, stats)
        # Frame 2, same stage: the latch holds. No second knock (the stub counts
        # every attempt), no second note (the stage's notes accumulate, so a
        # repeated downgrade would grow this list), and the shipped draw again.
        stage.ensure(ctx)
        encoder = device.create_command_encoder(label="arp-liveness-f2")
        stage.encode(encoder, ctx, ctx.targets)
        self.assertEqual(device.indexed_attempts, 1,
                         "the downgraded stage asked the driver again")
        self.assertEqual(len(stage.notes()), 1,
                         "the downgrade note repeated: %r" % (stage.notes(),))
        stats = stage.stats()
        self.assertTrue(stats["active"], stats)
        self.assertNotIn("indexed_pipelines", stats)
        self.assertNotIn("primitive_index", stats)
        self.assertEqual(self._draw_ops(encoder), ["draw", "draw", "draw"],
                         "the shipped draw stopped on the latch frame")


def _broken_tree(saved_dir, stem):
    # type: (str, str) -> str
    """A full copy of the shipped shader tree with one file broken, in a temp dir.

    The caller owns the temp dir's lifetime (``shutil.rmtree`` in a cleanup) and the
    loader re-aim (``_restore_loader``).
    """
    tmp = tempfile.mkdtemp(prefix="arp_shader_liveness_")
    tree = os.path.join(tmp, "shaders")
    shutil.copytree(saved_dir, tree)
    with open(os.path.join(tree, stem + loader_module.SHADER_SUFFIX),
              "a", encoding="ascii") as handle:
        handle.write(BROKEN_WGSL)
    return tree


def _notes_with(section, needle):
    # type: (dict, str) -> list
    """The frame's note lines that carry ``needle``."""
    return [line for line in (section.get("notes") or []) if needle in line]


class ArpDoorFixtureTest(unittest.TestCase):
    """The device fixture the door tests share, in the rev4 class's shape.

    A fresh base rather than a subclass of ``ArpShaderLivenessDeviceTest`` on
    purpose: that class carries the ground door's own test, and a subclass would
    run it under the doors' params -- where the ground pass is switched off and
    the test's first assertion is false by construction.
    """

    WIDTH = ArpShaderLivenessDeviceTest.WIDTH
    HEIGHT = ArpShaderLivenessDeviceTest.HEIGHT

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
        # type: () -> object
        """A renderer with the one-draw cube scene the assembly tests use."""
        renderer = self._ViewerRenderer(self.device, "rgba8unorm", self.WIDTH,
                                        self.HEIGHT)
        self.addCleanup(renderer.dispose)
        self.geometry = self._fake.cube_geometry(representation_index=11, half=0.7)
        ident = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
        camera = self._camera_util.fit_view(self.geometry.bounds,
                                            float(self.WIDTH) / float(self.HEIGHT))
        renderer.set_camera(*camera[:3])
        # A table before the items: a scene without one reaches the frame as an
        # empty draw list (contract 9.5), and an empty draw list is a frame of sky.
        renderer.set_materials(self._fake.material_table(count=1))
        entry = renderer.geometry_cache.upload(self.geometry, ident)
        renderer.set_items([self._RenderItem(geo=entry, node=1,
                                             representation_index=11)])
        self.assertEqual(len(renderer._draws), 1, "the test scene reached no draw")
        return renderer

    def _arm(self, renderer):
        # type: (object) -> None
        """Publish the door's own params and switch ARP on, in the caller's order."""
        renderer.set_arp_params(dict(self.DEVICE_PARAMS))
        renderer.set_arp_enabled(True)

    @staticmethod
    def _restore_loader(saved_dir):
        # type: (str) -> None
        loader_module.ARP_SHADER_DIR = saved_dir
        loader_module.clear_cache()


class HizDoorDeviceTest(ArpDoorFixtureTest):
    """The hi-z compile door: a refusal rides the pipeline lane, so the lane's
    existing counters and note are the guard, and the pin is the retry.

    ``HizStage._shader_module`` raises ``HizStageError("hi-z shader failed to
    compile: ...")`` out of ``encode``, so no new counter is needed -- the task's
    option (a): the door already feeds ``passes.hiz.failures`` and the pipeline's
    "skipped after a failure" note. What nothing asserted is that a hi-z that
    stopped compiling costs the gtao frame nothing, and that the stage retries --
    it has no latch, so the recovery needs no reset: the frame after the source
    came back compiles, and ``hiz_builds`` moves for the first time.
    """

    DEVICE_PARAMS = {
        "enable": True,
        "gtao.enable": True,
        "ground.enable": False,
        "taa.enable": False,
        "shadow.enable": False,
        "dfao.enable": False,
        "contact.enable": False,
    }

    @unittest.skipUnless(FULL, "needs ATREEVIEWER_FULL=1: a real adapter, three frames")
    def test_a_refused_hiz_costs_the_lane_a_note_and_retries_without_a_reset(self):
        # type: () -> None
        saved_dir = loader_module.ARP_SHADER_DIR
        self.addCleanup(self._restore_loader, saved_dir)

        # -- the positive control: the march route carries hiz, it builds, and
        # -- the lane is clean. Without this the negative would not know the
        # -- pass it breaks is the pass that runs.
        healthy = self._renderer()
        self._arm(healthy)
        healthy.render()
        pipeline = healthy.stats()["arp"]["pipeline"]
        self.assertTrue(pipeline["displayable"], pipeline["defect"])
        self.assertEqual(pipeline["stages"]["hiz"]["hiz_builds"], 1, pipeline["stages"]["hiz"])
        self.assertEqual(pipeline["passes"]["hiz"]["failures"], 0, pipeline["passes"]["hiz"])
        self.assertFalse(_notes_with(healthy.stats()["arp"], "hi-z"),
                         "the healthy frame claimed a hiz failure: %r"
                         % (healthy.stats()["arp"]["notes"],))
        healthy.dispose()

        # -- the negative: arp_hiz refuses, the lane catches it, and the frame
        # -- still presents with gtao encoded.
        loader_module.ARP_SHADER_DIR = _broken_tree(saved_dir, "arp_hiz")
        loader_module.clear_cache()
        broken = self._renderer()
        self._arm(broken)
        broken.render()
        section = broken.stats()["arp"]
        pipeline = section["pipeline"]
        self.assertTrue(section["active"], section.get("reason"))
        self.assertEqual(section["frames"], 1, "the refusal voided the ARP frame")
        lane = pipeline["passes"]["hiz"]
        self.assertEqual(lane["failures"], 1, lane)
        self.assertEqual(lane["encodes"], 0, "a stage that never encoded counted an encode")
        self.assertEqual(pipeline["stages"]["hiz"]["hiz_builds"], 0, pipeline["stages"]["hiz"])
        self.assertTrue(pipeline["passes"]["gtao"]["encoded"], pipeline["passes"]["gtao"])
        notes = _notes_with(section, "arp: pass hiz skipped after a failure:")
        self.assertEqual(len(notes), 1, section["notes"])
        self.assertIn("hi-z shader failed to compile", notes[0], notes[0])
        self.assertEqual(len(notes[0].splitlines()), 1, notes[0])
        self.assertTrue(notes[0].isascii(), notes[0])
        bitmap = broken.read_pixels().copy()
        self.assertTrue(bitmap.any(), "the frame with the broken hiz delivered a flat picture")

        # -- the recovery: no latch in this stage, so no reset. The source back,
        # -- caches dropped, and the NEXT frame compiles: hiz_builds moves for
        # -- the first time while the lane's failure history stays.
        self._restore_loader(saved_dir)
        broken.render()
        section = broken.stats()["arp"]
        pipeline = section["pipeline"]
        self.assertEqual(section["frames"], 2, "the recovery frame did not submit")
        self.assertEqual(pipeline["stages"]["hiz"]["hiz_builds"], 1,
                         "the recovery frame did not compile: the door latched down")
        self.assertEqual(pipeline["passes"]["hiz"]["failures"], 1,
                         "the lane's failure history was lost")
        self.assertFalse(_notes_with(section, "hi-z"),
                         "the recovery frame repeated the refusal: %r" % (section["notes"],))
        broken.dispose()


class AoDoorDeviceTest(ArpDoorFixtureTest):
    """The ao compile door: the stage swallows its refusal, so the new
    ``compile_refusals`` counter is the only thing that moves, and it climbs.

    ``AoStage._module`` counts the refused ``arp_ao`` compile and re-raises
    inside ``_encode_march``, where the lane's own catch notes
    ``"arp ao gtao skipped: ..."`` -- so ``passes.gtao.failures`` never moves.
    That blind spot is why the counter exists (task option (b)), and because the
    lane does not latch, the pin is the count CLIMBING across two broken frames
    and holding after the recovery.
    """

    DEVICE_PARAMS = HizDoorDeviceTest.DEVICE_PARAMS

    @unittest.skipUnless(FULL, "needs ATREEVIEWER_FULL=1: a real adapter, four frames")
    def test_a_refused_ao_counts_per_retry_and_the_lane_never_sees_it(self):
        # type: () -> None
        from atreeviewer.render.advrender import ao as ao_module
        saved_dir = loader_module.ARP_SHADER_DIR
        self.addCleanup(self._restore_loader, saved_dir)

        # -- the positive control: gtao runs, its lane bit is set, hiz builds
        # -- (the march route carries it), and the counter is at zero.
        healthy = self._renderer()
        self._arm(healthy)
        healthy.render()
        pipeline = healthy.stats()["arp"]["pipeline"]
        self.assertTrue(pipeline["displayable"], pipeline["defect"])
        gtao = pipeline["stages"]["gtao"]
        self.assertEqual(gtao["compile_refusals"], 0, gtao)
        self.assertNotEqual(gtao["lane_mask"] & ao_module.LANE_GTAO, 0,
                            "the healthy frame did not set the gtao lane bit: %s" % gtao)
        self.assertEqual(pipeline["stages"]["hiz"]["hiz_builds"], 1, pipeline["stages"]["hiz"])
        healthy.dispose()

        # -- the negative, two broken frames: the counter climbs with the lane's
        # -- retry, the note repeats, and the pipeline's own lane stays clean.
        loader_module.ARP_SHADER_DIR = _broken_tree(saved_dir, "arp_ao")
        loader_module.clear_cache()
        broken = self._renderer()
        self._arm(broken)
        broken.render()
        section = broken.stats()["arp"]
        pipeline = section["pipeline"]
        self.assertTrue(section["active"], section.get("reason"))
        self.assertEqual(section["frames"], 1, "the refusal voided the ARP frame")
        gtao = pipeline["stages"]["gtao"]
        self.assertEqual(gtao["compile_refusals"], 1, gtao)
        self.assertEqual(gtao["lane_mask"] & ao_module.LANE_GTAO, 0,
                         "a lane whose compile refused claims it ran: %s" % gtao)
        self.assertEqual(pipeline["passes"]["gtao"]["failures"], 0,
                         "the pipeline counted a refusal its stage swallowed -- the "
                         "blind spot the counter exists for")
        self.assertEqual(pipeline["stages"]["hiz"]["hiz_builds"], 1,
                         "the break leaked into the hiz door")
        notes = _notes_with(section, "arp ao gtao skipped")
        self.assertEqual(len(notes), 1, section["notes"])
        self.assertIn("arp shader module arp_ao failed", notes[0], notes[0])
        self.assertEqual(len(notes[0].splitlines()), 1, notes[0])
        self.assertTrue(notes[0].isascii(), notes[0])
        self.assertTrue(broken.read_pixels().copy().any(),
                        "the frame with the broken gtao delivered a flat picture")

        broken.render()
        section = broken.stats()["arp"]
        gtao = section["pipeline"]["stages"]["gtao"]
        self.assertEqual(gtao["compile_refusals"], 2,
                         "the lane's second try was not counted: the door latched")
        self.assertEqual(gtao["lane_mask"] & ao_module.LANE_GTAO, 0,
                         "the broken frame's lane bit claims the lane ran")
        self.assertEqual(len(_notes_with(section, "arp ao gtao skipped")), 1,
                         "the per-frame note stopped repeating: %r" % (section["notes"],))

        # -- the recovery: no latch, so no reset. The count holds at two, the
        # -- lane bit comes back, and hiz (unaffected) built every frame.
        self._restore_loader(saved_dir)
        broken.render()
        section = broken.stats()["arp"]
        pipeline = section["pipeline"]
        self.assertEqual(section["frames"], 3, "the recovery frame did not submit")
        gtao = pipeline["stages"]["gtao"]
        self.assertEqual(gtao["compile_refusals"], 2, "the refusal history was lost")
        self.assertNotEqual(gtao["lane_mask"] & ao_module.LANE_GTAO, 0,
                            "the recovery frame did not set the gtao lane bit: %s" % gtao)
        self.assertEqual(pipeline["stages"]["hiz"]["hiz_builds"], 3,
                         "hiz is its own door: it built on every frame of this "
                         "session, broken gtao or not: %s" % pipeline["stages"]["hiz"])
        self.assertEqual(pipeline["stages"]["hiz"]["hiz_skipped"], 0,
                         "the hiz lane skipped while gtao was broken: %s"
                         % pipeline["stages"]["hiz"])
        self.assertFalse(_notes_with(section, "arp ao"),
                         "the recovery frame repeated the refusal: %r" % (section["notes"],))
        broken.dispose()


class PostDoorDeviceTest(ArpDoorFixtureTest):
    """The post compile door: the stage swallows the refusal and latches dead,
    and makes NO liveness claim -- so the frame submits on an untouched target.

    ``PostStage._module`` counts the refused ``arp_post`` compile; ``ensure``
    catches it and latches ``_dead`` (``"arp post unavailable: ..."``), and every
    later encode reports ``"arp post skipped: stage unavailable"``. Since post
    stats carry no ``"active"`` key, the pipeline takes the stage at its word --
    ``displayable`` stays true, ``defect`` stays empty, and the frame presents a
    picture that was never tone mapped. The latch holds between frames (the count
    stays at one through the repeats, and the driver is not knocked per frame),
    and a pipeline reset re-opens the door: ``PostStage.reset`` clears ``_dead``,
    the ``_RasterStage.reset`` rule ("including the failure latch") that dev1f's
    adjudication extended to this stage. Over a fixed source the frame after the
    reset compiles, draws and presents, and the cumulative count keeps its one --
    a recovery is not a new refusal. A fresh stage starts from zero, which the
    next renderer session proves.
    """

    DEVICE_PARAMS = {
        "enable": True,
        "ground.enable": False,
        "taa.enable": False,
        "shadow.enable": False,
        "dfao.enable": False,
        "gtao.enable": False,
        "contact.enable": False,
    }

    @unittest.skipUnless(FULL, "needs ATREEVIEWER_FULL=1: a real adapter, four frames")
    def test_a_refused_post_latches_and_the_frame_still_submits_untouched(self):
        # type: () -> None
        saved_dir = loader_module.ARP_SHADER_DIR
        self.addCleanup(self._restore_loader, saved_dir)

        # -- the positive control: the core post chain runs and writes the
        # -- target, and the counter is at zero.
        healthy = self._renderer()
        self._arm(healthy)
        healthy.render()
        section = healthy.stats()["arp"]
        pipeline = section["pipeline"]
        self.assertTrue(pipeline["displayable"], pipeline["defect"])
        self.assertEqual(pipeline["stages"]["composite"]["compile_refusals"], 0,
                         pipeline["stages"]["composite"])
        # The healthy post chain still writes informational notes ("arp post: smaa-lite
        # active ..."); the refusal shapes are what must be absent.
        self.assertFalse(_notes_with(section, "arp post unavailable")
                         + _notes_with(section, "arp post skipped"), section["notes"])
        self.assertTrue(healthy.read_pixels().copy().any(),
                        "the healthy frame delivered a flat picture")
        healthy.dispose()

        # -- the negative: arp_post refuses, the stage latches, and the pipeline
        # -- still calls the frame displayable -- post makes no liveness claim.
        # -- The frame submits on a target the dead chain never wrote.
        loader_module.ARP_SHADER_DIR = _broken_tree(saved_dir, "arp_post")
        loader_module.clear_cache()
        broken = self._renderer()
        self._arm(broken)
        broken.render()
        section = broken.stats()["arp"]
        pipeline = section["pipeline"]
        self.assertTrue(section["active"], section.get("reason"))
        self.assertEqual(section["frames"], 1, "the dead post chain voided the ARP frame")
        self.assertEqual(pipeline["stages"]["composite"]["compile_refusals"], 1,
                         pipeline["stages"]["composite"])
        self.assertEqual(pipeline["passes"]["composite"]["failures"], 0,
                         "the pipeline counted a refusal its stage swallowed -- the "
                         "blind spot the counter exists for")
        self.assertTrue(pipeline["displayable"],
                        "the pipeline condemned a frame whose post made no claim")
        self.assertEqual(pipeline["defect"], "")
        notes = _notes_with(section, "arp post skipped: stage unavailable")
        self.assertEqual(len(notes), 1, section["notes"])
        self.assertEqual(len(notes[0].splitlines()), 1, notes[0])
        self.assertTrue(notes[0].isascii(), notes[0])
        bitmap = broken.read_pixels().copy()
        self.assertFalse(bitmap.any(),
                         "the frame the post chain never wrote carried picture data")

        # -- the second broken frame: the latch holds (no second count), and the
        # -- per-frame note reports again.
        broken.render()
        section = broken.stats()["arp"]
        self.assertEqual(section["frames"], 2, "the second broken frame did not submit")
        self.assertEqual(section["pipeline"]["stages"]["composite"]["compile_refusals"], 1,
                         "a latched stage counted again: %s"
                         % section["pipeline"]["stages"]["composite"])
        self.assertEqual(len(_notes_with(section, "arp post skipped: stage unavailable")), 1,
                         "the per-frame note stopped reporting: %r" % (section["notes"],))
        self.assertFalse(broken.read_pixels().copy().any(),
                         "the second untouched frame carried picture data")

        # -- the reset RE-OPENS this door: ``PostStage.reset`` clears ``_dead``, the
        # -- same rule ``_RasterStage.reset`` states ("including the failure latch")
        # -- and rev4's ground already rode. Over the restored source the next
        # -- ensure compiles, the chain writes the target, and the frame presents;
        # -- the cumulative count keeps its one, because a recovery is not a new
        # -- refusal.
        self._restore_loader(saved_dir)
        broken._arp.reset("manual")
        broken.render()
        section = broken.stats()["arp"]
        pipeline = section["pipeline"]
        self.assertEqual(section["frames"], 3, "the reset frame did not submit")
        self.assertEqual(pipeline["stages"]["composite"]["compile_refusals"], 1,
                         "the recovered compile lost or re-counted the refusal")
        self.assertEqual(pipeline["passes"]["composite"]["failures"], 0,
                         "a recovered post cost the pipeline lane a failure")
        self.assertTrue(pipeline["displayable"], pipeline["defect"])
        self.assertEqual(pipeline["defect"], "")
        self.assertEqual(_notes_with(section, "arp post skipped: stage unavailable"), [],
                         "the reset frame still reported the dead stage: %r"
                         % (section["notes"],))
        self.assertEqual(_notes_with(section, "arp post unavailable"), [],
                         "the reset frame reported a refusal that did not happen: %r"
                         % (section["notes"],))
        bitmap = broken.read_pixels().copy()
        self.assertTrue(bitmap.any(),
                        "the frame after the reset over a fixed source carried no picture")
        broken.dispose()

        recovered = self._renderer()
        self._arm(recovered)
        recovered.render()
        section = recovered.stats()["arp"]
        self.assertTrue(section["active"], section.get("reason"))
        self.assertEqual(section["frames"], 1, "the fresh session's frame did not submit")
        self.assertEqual(section["pipeline"]["stages"]["composite"]["compile_refusals"], 0,
                         "a fresh stage did not start from a zero count")
        self.assertFalse(_notes_with(section, "arp post unavailable")
                         + _notes_with(section, "arp post skipped"), section["notes"])
        self.assertTrue(recovered.read_pixels().copy().any(),
                        "the recovered frame delivered a flat picture")


class ShadowDoorDeviceTest(ArpDoorFixtureTest):
    """The shadow compile door: a refusal rides the pipeline lane like hiz, and
    the pin is the retry and the first successful paint.

    ``ShadowStage._module`` raises ``ShadowStageError("shadow variant %s/%d
    failed to compile: ...")`` out of ``encode`` (one variant per filter/taps
    pair, all of them through the same broken file), so the guard is the task's
    option (a): ``passes.shadow.failures`` and the pipeline's note already carry
    it. The stage has no latch, so the recovery needs no reset and
    ``shadow_paints`` moves for the first time on the frame after the source
    came back.
    """

    DEVICE_PARAMS = {
        "enable": True,
        "shadow.enable": True,
        "shadow.resolution": 512,
        "ground.enable": False,
        "taa.enable": False,
        "dfao.enable": False,
        "gtao.enable": False,
        "contact.enable": False,
    }

    @unittest.skipUnless(FULL, "needs ATREEVIEWER_FULL=1: a real adapter, three frames")
    def test_a_refused_shadow_costs_the_lane_a_note_and_retries_without_a_reset(self):
        # type: () -> None
        saved_dir = loader_module.ARP_SHADER_DIR
        self.addCleanup(self._restore_loader, saved_dir)

        # -- the positive control: the shadow paints, the lane is clean.
        healthy = self._renderer()
        self._arm(healthy)
        healthy.render()
        pipeline = healthy.stats()["arp"]["pipeline"]
        self.assertTrue(pipeline["displayable"], pipeline["defect"])
        self.assertEqual(pipeline["stages"]["shadow"]["shadow_paints"], 1,
                         pipeline["stages"]["shadow"])
        self.assertEqual(pipeline["passes"]["shadow"]["failures"], 0,
                         pipeline["passes"]["shadow"])
        healthy.dispose()

        # -- the negative: every arp_shadow variant refuses, the lane catches
        # -- it, and the shaded frame still presents.
        loader_module.ARP_SHADER_DIR = _broken_tree(saved_dir, "arp_shadow")
        loader_module.clear_cache()
        broken = self._renderer()
        self._arm(broken)
        broken.render()
        section = broken.stats()["arp"]
        pipeline = section["pipeline"]
        self.assertTrue(section["active"], section.get("reason"))
        self.assertEqual(section["frames"], 1, "the refusal voided the ARP frame")
        lane = pipeline["passes"]["shadow"]
        self.assertEqual(lane["failures"], 1, lane)
        self.assertEqual(lane["encodes"], 0, "a stage that never encoded counted an encode")
        self.assertEqual(pipeline["stages"]["shadow"]["shadow_paints"], 0,
                         pipeline["stages"]["shadow"])
        self.assertTrue(pipeline["passes"]["shading"]["encoded"], pipeline["passes"]["shading"])
        notes = _notes_with(section, "arp: pass shadow skipped after a failure:")
        self.assertEqual(len(notes), 1, section["notes"])
        self.assertIn("failed to compile", notes[0], notes[0])
        self.assertIn("shadow variant", notes[0], notes[0])
        self.assertEqual(len(notes[0].splitlines()), 1, notes[0])
        self.assertTrue(notes[0].isascii(), notes[0])
        bitmap = broken.read_pixels().copy()
        self.assertTrue(bitmap.any(),
                        "the frame with the broken shadow delivered a flat picture")

        # -- the recovery: no latch, so no reset. The variant compiles, the
        # -- first paint lands, and the lane's failure history stays.
        self._restore_loader(saved_dir)
        broken.render()
        section = broken.stats()["arp"]
        pipeline = section["pipeline"]
        self.assertEqual(section["frames"], 2, "the recovery frame did not submit")
        self.assertEqual(pipeline["stages"]["shadow"]["shadow_paints"], 1,
                         "the recovery frame did not paint: the door latched down")
        self.assertEqual(pipeline["passes"]["shadow"]["failures"], 1,
                         "the lane's failure history was lost")
        self.assertFalse(_notes_with(section, "arp: pass shadow skipped"),
                         "the recovery frame repeated the refusal: %r" % (section["notes"],))
        broken.dispose()


if __name__ == "__main__":
    unittest.main()
