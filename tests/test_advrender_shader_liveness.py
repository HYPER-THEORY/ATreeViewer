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


if __name__ == "__main__":
    unittest.main()
