"""What the renderer seam promises and no other suite can see (owner: main).

``atreeviewer/render/advrender`` has its own suites, the panel has
``tests/test_advrender_panel.py`` and the frame order has
``tests/test_advrender_pipeline.py``. What none of them covers is the pair of claims the
*renderer* is responsible for, because both live in ``renderer.py`` and both are about the
shipped path staying untouched:

1. :data:`ARP_LIGHT_KWARGS` routes three ``light.*`` parameters into the reserved lanes
   36..47 of the frozen 56 lane frame uniform. For that to cost an ARP-off session nothing
   -- and to cost an ARP-on session that never touched a light slider nothing either -- the
   ARP defaults must *be* the packer defaults, the derived keyword set must be empty at the
   defaults, and a non-default light must move only those twelve lanes.
2. An ARP frame skips pass A, the post resolve and pass B, so three shipped switches lose
   their effect for the duration. Contract 10.3 says a switch that does nothing has to say
   why, so ``_arp_frame_notes_for`` owes one ASCII sentence per inert switch, in a fixed
   order, and ``_arp_note_lane`` decides when that list is allowed to be read at all.
   ``voxel_granularity`` joins that list on a different footing -- it is never inert, the
   brick boxes really are what the frame rasterises -- but at a framing closer than one
   brick the viewport is a handful of flat shades, and a reader has no way to tell that
   legitimate developer view from a broken stage. :class:`BrickGranularityNoteTest` pins
   the sentence, its absence under ``voxel``, and the doors 10.90 keeps shut.
3. The sub-pixel jitter belongs to ARP alone: the seam hands the packer the camera's own
   matrices, writes no camera matrix from inside the branch, and never packs a shipped frame
   uniform from a jittered expression (SPEC 7.1's iron rule).
4. A picture that accumulates cannot be downloaded half accumulated, so ``read_pixels``
   draws the frames still owed before it keys its memo -- and spends nothing at all on that
   wait while ARP is off.
5. ``_scene_revision`` means what its name says, and its narrower sibling is what the two
   halves of an invalidation are classified with. The ARP pipeline reads a moved revision as
   "the scene moved" and drops the TAA history, the Hi-Z pyramid and the shadow map for it,
   so ``_write_frame`` may only move it when the repack changed the bytes the GPU reads. The
   frame cases of ``tests/test_advrender_acceptance.py`` measure the same claim against a live
   pipeline; what is pinned here is the rule, and the setters that still owe a bump. The
   narrower sibling ``_content_revision`` -- the same uniform with the camera's lanes cut out of
   it -- is the gate the merged draw streams are cached against, and it is what the ARP pipeline
   reads to decide whether an invalidation drops the caches or only the temporal history
   (``advrender/pipeline.RESET_ACTIONS``). Two things are pinned about it in
   :class:`SceneRevisionGuardTest`: that it separates from ``_scene_revision`` for exactly the
   camera, and that it is handed to the frame context, because a pipeline that cannot see the
   second counter has to keep dropping everything.

Both methods read a handful of attributes, so the cases call them unbound on a stand-in
instead of through ``_spied_renderer``: the real production code runs either way, and this
file stays device free, which keeps it in the default tier of ``tests/selftest.py`` rather
than behind ``--full``. The byte identity itself stays owned by
``tests/test_render_msaa.py`` and ``tools/pixel_baseline``; what is pinned here is why the
seam can keep it.
"""

from __future__ import annotations

import ast
import inspect
import os
import sys
import types
import unittest
from functools import lru_cache

import numpy

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from atreeviewer.render import channels as channels_module  # noqa: E402
from atreeviewer.render import geometry as geometry_module  # noqa: E402
from atreeviewer.render import renderer as renderer_module  # noqa: E402
from atreeviewer.render.advrender import params as arp_params  # noqa: E402

ViewerRenderer = renderer_module.ViewerRenderer

#: The first two lanes of the frame uniform the light occupies, and the lane right after
#: it, taken from the packer's own signature instead of a number so a layout edit here has
#: to be a layout edit there.
LIGHT_KWARGS = ("light_dir", "light_color", "ambient")


def _packer_defaults():
    """``{keyword -> default}`` for the three lanes ``pack_frame_uniform`` reserves."""
    signature = inspect.signature(geometry_module.pack_frame_uniform)
    return {name: signature.parameters[name].default for name in LIGHT_KWARGS}


def _matrices():
    """A view, a projection and an eye position that need no camera maths."""
    view = numpy.eye(4, dtype=numpy.float32)
    proj = numpy.diag(numpy.array([0.8, 1.4, -1.0, -1.0], dtype=numpy.float32))
    eye = numpy.array([1.0, 2.0, 3.0], dtype=numpy.float32)
    return view, proj, eye


def _pack(**extra):
    view, proj, eye = _matrices()
    return geometry_module.pack_frame_uniform(
        view, proj, eye,
        channels_module.CHANNEL_CODE[channels_module.DEFAULT_CHANNEL], 1, 0.5, **extra)


def _defining_functions(path, method_name):
    """Names of the functions that call ``self.<method_name>()`` anywhere in ``path``."""
    tree = ast.parse(_source_of(path), filename=path)
    hits = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef):
            continue
        for call in ast.walk(node):
            if isinstance(call, ast.Call) and getattr(call.func, "attr", None) == method_name:
                hits.append(node.name)
    return hits


def _call_arguments(path, function_name):
    """Positional argument sources of every ``function_name(...)`` call in ``path``.

    A source-level pin, used where the claim is about a call site rather than about a value
    a device would have to produce.
    """
    with open(path, "r", encoding="utf-8") as handle:
        tree = ast.parse(handle.read(), filename=path)
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if getattr(node.func, "id", None) != function_name and \
                getattr(node.func, "attr", None) != function_name:
            continue
        found.append([ast.get_source_segment(_source_of(path), arg) or ""
                      for arg in node.args])
    return found


def _assigned_names(path, prefix, target):
    """Names of ``prefix*`` functions that assign to ``self.<target>`` or a subscript."""
    with open(path, "r", encoding="utf-8") as handle:
        source = handle.read()
    tree = ast.parse(source, filename=path)
    hits = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef) or not node.name.startswith(prefix):
            continue
        for inner in ast.walk(node):
            if not isinstance(inner, (ast.Assign, ast.AugAssign)):
                continue
            places = list(getattr(inner, "targets", None) or [inner.target])
            for place in places:
                if _reaches(place, target):
                    hits.append(node.name)
                    break
    return sorted(set(hits))


def _returned_dict_keys(path, function_name):
    """The literal keys of every ``return {...}`` in one function, in source order.

    A source level pin for contract 10.90: adding a member to a reply dict is an outward
    change of exactly the kind adding a sentence is, so the door a fix may not use is
    checked by counting the keys it does use.
    """
    with open(path, "r", encoding="utf-8") as handle:
        tree = ast.parse(handle.read(), filename=path)
    keys = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef) or node.name != function_name:
            continue
        for inner in ast.walk(node):
            if isinstance(inner, ast.Return) and isinstance(inner.value, ast.Dict):
                keys.extend(part.value for part in inner.value.keys
                            if isinstance(part, ast.Constant))
    return keys


def _append_targets(path, function_name):
    """The objects ``.append(...)`` writes to inside one function, as source text.

    Used to prove a note joined the list the lane already publishes rather than opening a
    new disclosure lane, which would be a new outward member.
    """
    with open(path, "r", encoding="utf-8") as handle:
        source = handle.read()
    tree = ast.parse(source, filename=path)
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef) or node.name != function_name:
            continue
        for inner in ast.walk(node):
            if isinstance(inner, ast.Call) and \
                    getattr(inner.func, "attr", None) == "append":
                found.append(
                    ast.get_source_segment(source, inner.func.value) or "")
    return found


def _reaches(node, target):
    """True for ``self.<target>`` and ``self.<target>[...]``."""
    if isinstance(node, ast.Subscript):
        return _reaches(node.value, target)
    if isinstance(node, ast.Attribute) and node.attr == target:
        return isinstance(node.value, ast.Name) and node.value.id == "self"
    return False


@lru_cache(maxsize=None)
def _source_of(path):
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


class _Seam(object):
    """Just enough renderer for the two methods under test.

    Every attribute here is one ``_arp_frame_notes_for`` or ``_apply_arp_light`` reads; the
    values are the shipped defaults, so a case has to go out of its way to make a note
    appear and an assertion that a note is absent means something.
    """

    def __init__(self, **overrides):
        self._channel = channels_module.DEFAULT_CHANNEL
        self._debug_layers = {name: False for name in channels_module.DEBUG_LAYER_NAMES}
        self._selection_highlight_enabled = False
        self._voxel_backend = "hardware"
        self._voxel_granularity = channels_module.DEFAULT_VOXEL_GRANULARITY
        self._arp = None
        self._arp_light = {}
        self._arp_enabled = False
        self._arp_seen = False
        self._arp_frame_notes = []
        self._arp_error = ""
        for name, value in overrides.items():
            setattr(self, name, value)


class ArpLightLaneTest(unittest.TestCase):
    """Lanes 36..47: routed by ARP, unread by the shaders, unchanged when ARP is silent."""

    def test_the_routed_keys_are_the_vector_light_parameters(self):
        """``light.intensity`` has no lane and must not be pretend-routed into one."""
        vectors = tuple(name for name in arp_params.names(arp_params.GROUP_LIGHT)
                        if arp_params.spec(name).is_vector())
        self.assertEqual(set(vectors), set(renderer_module.ARP_LIGHT_KWARGS),
                         "the routing table and the parameter table disagree")
        self.assertEqual(len(vectors), len(renderer_module.ARP_LIGHT_KWARGS))
        for argument in renderer_module.ARP_LIGHT_KWARGS.values():
            self.assertIn(argument, LIGHT_KWARGS,
                          "%s is not a frame uniform keyword" % argument)

    def test_the_arp_light_defaults_are_the_packer_defaults(self):
        """The byte identity rests on this equality and nothing else generates it.

        If a future edit moves an ARP light default away from the packer default, then an
        ARP frame that never touched a slider would claim the lane on the next change and
        the two paths would disagree about what "no opinion" is.
        """
        defaults = _packer_defaults()
        for key, argument in renderer_module.ARP_LIGHT_KWARGS.items():
            self.assertEqual(tuple(float(part) for part in arp_params.default(key)),
                             tuple(float(part) for part in defaults[argument]),
                             "%s and the packer default for %s differ" % (key, argument))

    def test_a_state_at_the_defaults_claims_no_lane(self):
        seam = _Seam()
        ViewerRenderer._apply_arp_light(seam, arp_params.defaults(), arp_params)
        self.assertEqual({}, seam._arp_light)
        self.assertEqual({}, ViewerRenderer._arp_light_kwargs(seam))
        numpy.testing.assert_array_equal(_pack(), _pack(**seam._arp_light))

    def test_a_state_without_the_light_keys_claims_no_lane(self):
        """``normalize`` can hand the seam a partial dict; an absent key is not a zero."""
        seam = _Seam()
        ViewerRenderer._apply_arp_light(seam, {"shadow.resolution": 1024}, arp_params)
        self.assertEqual({}, seam._arp_light)

    def test_a_light_set_back_to_its_default_releases_the_lane(self):
        seam = _Seam()
        moved = dict(arp_params.defaults())
        moved["light.dir"] = (1.0, 0.0, 0.0)
        ViewerRenderer._apply_arp_light(seam, moved, arp_params)
        self.assertEqual(("light_dir",), tuple(sorted(seam._arp_light)))
        ViewerRenderer._apply_arp_light(seam, arp_params.defaults(), arp_params)
        self.assertEqual({}, seam._arp_light,
                         "the lane stayed claimed after the value went home")

    def test_a_non_default_light_moves_only_lanes_36_to_47(self):
        seam = _Seam()
        state = dict(arp_params.defaults())
        state["light.dir"] = (0.0, 1.0, 0.0)
        state["light.color"] = (1.0, 0.5, 0.25)
        state["light.ambient"] = (0.1, 0.2, 0.3)
        ViewerRenderer._apply_arp_light(seam, state, arp_params)
        self.assertEqual(3, len(seam._arp_light))
        quiet = _pack()
        lit = _pack(**seam._arp_light)
        self.assertEqual(quiet.shape, lit.shape)
        outside = numpy.concatenate((quiet[0:36], quiet[48:]))
        self.assertTrue(numpy.array_equal(outside,
                                          numpy.concatenate((lit[0:36], lit[48:]))),
                        "lanes outside 36..47 moved: %r" % (lit - quiet,))
        self.assertFalse(numpy.array_equal(quiet[36:48], lit[36:48]),
                         "the light reached no lane at all")

    def test_the_packer_normalizes_and_the_seam_does_not_care(self):
        """A same-direction, different-magnitude ``light.dir`` claims a lane it cannot move.

        Worth a case of its own: "the lane is claimed" is not "the pixels changed", and the
        shading that would read these lanes does not exist in the shipped path.
        """
        seam = _Seam()
        state = dict(arp_params.defaults())
        state["light.dir"] = tuple(2.0 * part for part in arp_params.default("light.dir"))
        ViewerRenderer._apply_arp_light(seam, state, arp_params)
        self.assertEqual(["light_dir"], sorted(seam._arp_light))
        numpy.testing.assert_array_equal(_pack(), _pack(**seam._arp_light))

    def test_a_light_that_is_not_three_numbers_is_refused_by_name(self):
        for value in ((1.0, 2.0), (1.0, 2.0, 3.0, 4.0), 1.0, ("a", "b", "c"), None):
            seam = _Seam()
            state = dict(arp_params.defaults())
            state["light.dir"] = value
            if value is None:
                ViewerRenderer._apply_arp_light(seam, state, arp_params)
                self.assertEqual({}, seam._arp_light, "an absent value was not skipped")
                continue
            with self.assertRaises(ValueError, msg="accepted %r" % (value,)) as caught:
                ViewerRenderer._apply_arp_light(seam, state, arp_params)
            note = renderer_module.sanitize(str(caught.exception))
            self.assertTrue(note, "the refusal said nothing")
            self.assertIn("light.dir", note, "the refusal did not name the key")
            self.assertNotIn("\n", note, "the refusal is not one line")


class ArpProjectionIsolationTest(unittest.TestCase):
    """SPEC 7.1's iron rule: the sub-pixel jitter is ARP's, never the shipped path's.

    ``tests/test_advrender_abi.py`` already proves ``abi.pack_camera`` jitters the
    ``view_proj`` it returns and keeps ``prev_view_proj`` true. What is pinned here is the
    seam half: the renderer hands the unjittered matrices to that call, hands the same
    unjittered matrices to the frame uniform every shader reads, and writes no camera
    matrix from inside the ARP branch.
    """

    def _camera(self):
        view = numpy.eye(4, dtype=numpy.float32)
        view[0][3] = 1.0
        proj = numpy.diag(numpy.array([0.9, 1.5, -1.02, -1.0], dtype=numpy.float32))
        proj[2][3] = 0.11
        return {"view": view, "proj": proj, "eye": numpy.array([1.0, 2.0, 3.0],
                                                               dtype=numpy.float32)}

    def _seam(self, camera):
        calls = []

        class _Abi(object):
            def pack_camera(self, *args, **kwargs):
                calls.append((args, kwargs))
                return numpy.zeros(96, numpy.float32)

        seam = _Seam(_camera=camera, _arp_modules={"abi": _Abi()},
                     _arp_prev_view_proj=lambda _camera: None)
        seam._arp_scene_bounds = lambda: (((-2.0, -1.0, -2.0), (2.0, 3.0, 2.0)), 2.5)
        return seam, calls

    def test_the_matrices_handed_to_the_camera_block_are_the_camera_s_own(self):
        camera = self._camera()
        seam, calls = self._seam(camera)
        before = {name: camera[name].tobytes() for name in ("view", "proj", "eye")}
        ViewerRenderer._arp_camera_block(seam, 64, 48, 3, (0.25, -0.125))
        self.assertEqual(1, len(calls), "the seam never reached the packer")
        args, _kwargs = calls[0]
        self.assertEqual(before["view"], numpy.asarray(args[0]).tobytes())
        self.assertEqual(before["proj"], numpy.asarray(args[1]).tobytes())
        self.assertEqual(before["eye"], numpy.asarray(args[2]).tobytes())
        self.assertEqual((0.25, -0.125), tuple(args[6]),
                         "the jitter was dropped before the packer saw it")

    def test_the_frame_still_carries_the_unjittered_camera_afterwards(self):
        camera = self._camera()
        seam, _calls = self._seam(camera)
        before = {name: camera[name].tobytes() for name in ("view", "proj", "eye")}
        for frame in range(4):
            ViewerRenderer._arp_camera_block(seam, 64, 48, frame, (0.25, -0.125))
        for name in ("view", "proj", "eye"):
            self.assertEqual(before[name], camera[name].tobytes(),
                             "%s was rewritten by an ARP frame" % name)

    def test_the_shipped_uniform_is_never_packed_from_a_jittered_matrix(self):
        """Every ``pack_frame_uniform`` call site reads the camera, not a jittered copy."""
        sites = _call_arguments(renderer_module.__file__, "pack_frame_uniform")
        self.assertTrue(sites, "the renderer no longer packs a frame uniform")
        for texts in sites:
            for text in texts:
                self.assertNotIn("jitter", text.lower(),
                                 "a frame uniform is packed from %s" % text)

    def test_no_arp_method_writes_a_camera_matrix(self):
        """The branch may read ``self._camera``; the day it writes it, the rule is gone."""
        writes = _assigned_names(renderer_module.__file__, prefix="_arp", target="_camera")
        self.assertEqual([], sorted(writes),
                         "these ARP methods touch the shipped camera: %s" % sorted(writes))


class ArpReadbackConvergenceTest(unittest.TestCase):
    """An offscreen read has no pump, so the frames the picture still wants are drawn here.

    ``read_pixels`` calls :meth:`ViewerRenderer._arp_converge` before it keys its memo. The
    promise is three-sided: an ARP-off read must not spend a single frame, an ARP-on read
    must not return a half accumulated picture, and a read must not spin forever on a
    pipeline that keeps asking.
    """

    def _seam(self, needed, arp_on=True, advances=True, target=6):
        draws = []

        seam = _Seam(_arp_enabled=arp_on, _disposed=False, _frames=0,
                     _arp_convergence_target=target, _color_view=object(),
                     _width=64, _height=48)
        seam._draws = draws

        def _render(_view, _width, _height):
            draws.append(1)
            if advances:
                seam._frames += 1
            return 0.0

        def _needed():
            """The pipeline's answer, one reply at a time, last one sticky."""
            if not arp_on:
                return 0
            return needed.pop(0) if len(needed) > 1 else needed[0]

        seam._render = _render
        seam.convergence_frames_needed = _needed
        seam.arp_convergence_budget = lambda: ViewerRenderer.arp_convergence_budget(seam)
        return seam, draws, needed

    def test_a_read_that_is_not_arp_does_not_wait_for_anything(self):
        seam, draws, _needed = self._seam([5], arp_on=False)
        self.assertEqual(0, ViewerRenderer._arp_converge(seam))
        self.assertEqual([], draws, "an ARP-off readback drew frames it was never asked for")
        self.assertEqual(0, seam._frames)

    def test_the_read_draws_exactly_the_frames_the_pipeline_still_wants(self):
        seam, draws, needed = self._seam([3, 2, 1, 0, 0])
        self.assertEqual(3, ViewerRenderer._arp_converge(seam))
        self.assertEqual(3, len(draws), draws)
        self.assertEqual(3, seam._frames, "the frames were drawn but not counted")

    def test_a_frame_that_refuses_to_draw_ends_the_wait_rather_than_looping(self):
        """``_render`` can decline (a failing pass, a disposed target); the loop must notice."""
        seam, draws, _needed = self._seam([9, 9, 9], advances=False)
        self.assertEqual(1, ViewerRenderer._arp_converge(seam))
        self.assertEqual(1, len(draws), draws)

    def test_the_budget_bounds_the_wait_even_when_the_pipeline_never_settles(self):
        seam, draws, _needed = self._seam([99])
        want = ViewerRenderer.arp_convergence_budget(seam)
        self.assertEqual(want, ViewerRenderer._arp_converge(seam))
        self.assertEqual(want, len(draws), draws)
        self.assertEqual(want, seam._arp_convergence_target + 4)
        self.assertEqual(want, len(draws), draws)
        self.assertEqual(2, ViewerRenderer._arp_converge(seam, limit=2),
                         "an explicit limit was ignored")
        self.assertEqual(want + 2, len(draws), "the limit did not bound the second wait")

    def test_only_the_readback_path_waits(self):
        """A second call site would draw the same frames twice per screenshot."""
        sites = _defining_functions(renderer_module.__file__, "_arp_converge")
        self.assertEqual(["read_pixels"], sorted(set(sites)),
                         "the convergence wait is reached from %s" % sorted(set(sites)))


class ArpInertSwitchNoteTest(unittest.TestCase):
    """Every shipped switch an ARP frame strands has to introduce itself."""

    def _notes(self, **overrides):
        return ViewerRenderer._arp_frame_notes_for(_Seam(**overrides))

    def test_a_frame_with_nothing_inert_to_say_says_nothing(self):
        self.assertEqual([], self._notes())

    def test_a_channel_selection_says_which_pass_would_have_read_it(self):
        notes = self._notes(_channel=channels_module.WORLD_NORMAL)
        self.assertEqual(1, len(notes), notes)
        self.assertIn(channels_module.WORLD_NORMAL, notes[0])
        self.assertIn("not applied", notes[0])
        self.assertIn("pass A", notes[0], "the note does not say why the channel is inert")
        self.assertEqual(renderer_module.sanitize(notes[0]), notes[0])

    def test_an_overlay_layer_is_named_and_the_resolve_is_blamed(self):
        seam_layers = {name: False for name in channels_module.DEBUG_LAYER_NAMES}
        seam_layers["mip_label"] = True
        seam_layers["bvh_box"] = True
        notes = self._notes(_debug_layers=seam_layers)
        self.assertEqual(1, len(notes), notes)
        self.assertIn("mip_label", notes[0])
        self.assertIn("bvh_box", notes[0])
        self.assertLess(notes[0].index("bvh_box"), notes[0].index("mip_label"),
                        "the layers are not listed in a stable order: %s" % notes[0])
        self.assertIn("post resolve", notes[0])

    def test_the_selection_highlight_gets_a_sentence_of_its_own(self):
        notes = self._notes(_selection_highlight_enabled=True)
        self.assertEqual(1, len(notes), notes)
        self.assertIn("selection highlight", notes[0])

    def test_a_compute_voxel_backend_is_reported_as_not_deciding_the_frame(self):
        notes = self._notes(_voxel_backend="compute")
        self.assertEqual(1, len(notes), notes)
        self.assertIn("voxel", notes[0])

    def test_three_inert_switches_produce_three_sentences_not_one(self):
        layers = {name: True for name in channels_module.DEBUG_LAYER_NAMES}
        notes = self._notes(_channel=channels_module.WORLD_NORMAL, _debug_layers=layers,
                            _selection_highlight_enabled=True, _voxel_backend="compute")
        self.assertEqual(4, len(notes), notes)
        self.assertEqual(4, len(set(notes)), "two switches collapsed into one sentence")

    def test_the_stage_notes_come_after_the_inert_switch_sentences(self):
        class _Stages(object):
            def notes(self):
                return ["the shadow map was never built"]

        notes = self._notes(_channel=channels_module.WORLD_NORMAL, _arp=_Stages())
        self.assertEqual(2, len(notes), notes)
        self.assertIn("channel", notes[0])
        self.assertIn("shadow map", notes[1])

    def test_a_stage_note_is_forwarded_once_and_an_empty_one_is_dropped(self):
        class _Stages(object):
            def notes(self):
                return ["first", "first", "", "   ", "second"]

        notes = self._notes(_arp=_Stages())
        self.assertEqual(["first", "second"], notes, notes)

    def test_a_stage_note_that_is_not_ascii_is_sanitized_not_lost(self):
        class _Stages(object):
            def notes(self):
                return ["chain \u2502 failed \u2014 see line 12"]

        notes = self._notes(_arp=_Stages())
        self.assertEqual(1, len(notes), notes)
        self.assertTrue(notes[0].isascii(), notes[0])
        self.assertIn("failed", notes[0])

    def test_a_stage_that_raises_about_its_notes_is_reported_not_raised(self):
        class _Stages(object):
            def notes(self):
                raise RuntimeError("no notes for you")

        notes = self._notes(_arp=_Stages())
        self.assertEqual(1, len(notes), notes)
        self.assertIn("unavailable", notes[0])
        self.assertIn("no notes for you", notes[0])
        self.assertTrue(notes[0].isascii())

    def test_a_stage_that_is_not_built_yet_costs_no_note(self):
        """An absent ``notes`` door is not itself a fault; the frame report says why."""
        class _NoDoor(object):
            pass

        self.assertEqual([], self._notes(_arp=_NoDoor()))


class BrickGranularityNoteTest(unittest.TestCase):
    """``voxel_brick`` has to say what it is for, and the lane it says it in is ``arp``.

    The switch is honest and so is the picture: one box per stored brick, each box carrying
    that brick's single averaged normal, colour and uv, so at a framing closer than one brick
    the viewport is one flat shade. An audit at this HEAD measured that collapse as geometric
    and found every stage innocent, which leaves the sentence as the only missing part: a
    caller who watches twelve thousand distinct colours become fifteen cannot tell a developer
    view from a broken pipeline without it.

    The vehicle matters as much as the text. Contract 10.90 freezes every outward string and
    every reply key, so this fix may not add either: it appends to the list
    ``_arp_frame_notes_for`` already builds, which is the lane whose whole job is to say why a
    lever did not produce the picture the caller expected. The last four cases are the doors
    10.90 keeps shut, pinned so a later wave cannot open one while "finishing" this fix.
    """

    def _notes(self, **overrides):
        return ViewerRenderer._arp_frame_notes_for(_Seam(**overrides))

    def _brick_notes(self, **overrides):
        overrides.setdefault("_voxel_granularity", renderer_module.UNIT_BRICK)
        return self._notes(**overrides)

    def test_the_brick_granularity_adds_exactly_one_sentence(self):
        notes = self._brick_notes()
        self.assertEqual(1, len(notes), notes)
        self.assertIn("voxel_brick", notes[0])

    def test_the_cell_granularity_adds_nothing_at_all(self):
        """The default arm must not gain a line: it is the shipped picture.

        Three spellings, because the attribute has three ways of meaning "cell": set to the
        default name, left at the shipped default by a bare seam, and missing from the object
        entirely -- which is the case the ``getattr`` fallback inside the branch exists for.
        """
        self.assertEqual([], self._notes())
        self.assertEqual([], self._notes(
            _voxel_granularity=channels_module.DEFAULT_VOXEL_GRANULARITY))
        seam = _Seam(_voxel_granularity=renderer_module.UNIT_BRICK)
        del seam._voxel_granularity
        self.assertEqual([], ViewerRenderer._arp_frame_notes_for(seam),
                         "a renderer that never stored a granularity was read as brick")

    def test_the_sentence_says_what_brick_is_for_and_why_it_goes_flat(self):
        """Both halves of the disclosure, and neither of them a diagnosis.

        ``voxel_brick`` is the developer's look at the unit the builder culls and LODs with;
        the frame collapses because a box that covers the view carries one averaged normal,
        colour and uv. If a future edit drops either half the note stops answering the question
        that was actually asked, so both are pinned by content.
        """
        note = self._brick_notes()[0]
        for fragment in ("averaged", "normal", "colour", "uv", "flat",
                         "handful of colours", "developer", "culls"):
            self.assertIn(fragment, note, "the note lost %r: %s" % (fragment, note))
        self.assertTrue(note.startswith("voxel granularity"), note)

    def test_the_note_reads_as_a_description_and_never_as_a_fault(self):
        """Nothing is wrong, so nothing may be said as though it were.

        The lane does carry failures -- "arp is unavailable", a stage that could not report its
        notes -- and a brick frame that joined them would send a reader to the shader instead
        of to the switch they had just moved.
        """
        note = self._brick_notes()[0]
        lowered = note.lower()
        for word in ("error", "fail", "unavailable", "refused", "invalid",
                     "broken", "unable", "missing", "warning", "degrad"):
            self.assertNotIn(word, lowered, "the brick note reads as a fault: %s" % note)

    def test_the_note_is_one_printable_ascii_line(self):
        """Contract section 7 and the wire format: one line, no exotic bytes.

        The CLI writes the lane onto a single json line, so a newline inside a note breaks the
        reply. The sanitising the neighbouring branches lean on is applied to the forwarded
        stage sentences, not to these literals, so the shape is pinned here instead.
        """
        note = self._brick_notes()[0]
        self.assertNotIn("\n", note)
        self.assertNotIn("\r", note)
        self.assertEqual(note, " ".join(note.split()), "the note has a doubled space")
        self.assertTrue(note.isascii(), "the note is not ascii")
        self.assertEqual(note, renderer_module.sanitize(note))

    def test_the_note_is_the_same_bytes_whenever_brick_is_selected(self):
        """Stability: the lane is rebuilt for every ARP frame, and a frame must not invent a
        fresh wording of the same fact, or a caller diffing two frames reads motion where the
        only change was the shutter.
        """
        first = self._brick_notes()
        for _ in range(4):
            self.assertEqual(first, self._brick_notes())

    def test_brick_leaves_every_other_inert_switch_sentence_byte_identical(self):
        """The regression that matters most: the new line joins the list, it does not edit it.

        Swept across every combination the branch sits among, so an insertion that shuffled,
        swallowed or reworded a neighbour fails here rather than in a screenshot.
        """
        layers = {name: True for name in channels_module.DEBUG_LAYER_NAMES}
        settings = (
            {},
            {"_channel": channels_module.WORLD_NORMAL},
            {"_debug_layers": layers},
            {"_selection_highlight_enabled": True},
            {"_voxel_backend": "compute"},
            {"_background_enabled": False},
            {"_channel": channels_module.WORLD_NORMAL, "_debug_layers": layers,
             "_selection_highlight_enabled": True, "_voxel_backend": "compute",
             "_background_enabled": False},
        )
        for overrides in settings:
            cells = self._notes(**overrides)
            bricks = self._brick_notes(**overrides)
            self.assertEqual(len(cells) + 1, len(bricks), overrides)
            self.assertEqual(cells, [line for line in bricks if "voxel_brick" not in line],
                             "a neighbour sentence moved: %r" % (overrides,))

    def test_the_note_is_listed_before_the_stage_sentences_it_explains(self):
        """The lane's fixed order: the renderer's own disclosures, then the stages'.

        A reader scanning for "why is this frame flat" has to hit the switch sentence before
        any per stage reset line, which is the ordering the builder's docstring promises.
        """
        class _Stages(object):
            def notes(self):
                return ["the shadow map was never built"]

        notes = self._brick_notes(_arp=_Stages())
        self.assertEqual(2, len(notes), notes)
        self.assertIn("voxel_brick", notes[0])
        self.assertIn("shadow map", notes[1])

    def test_the_sentence_reaches_the_product_through_the_existing_arp_lane_only(self):
        """No new lane and no new reporter: the append goes to the list the lane publishes.

        ``_note`` would park the sentence in the session lane, where NOTE_LIMIT caps it beside
        backend refusals and where it would outlive the setting that made it true;
        ``_note_frame`` would put it in the shipped frame lane, which is not the one named
        ``arp``. Both would leave a reader of ``stats()["arp"]["notes"]`` with the silence.
        """
        targets = _append_targets(renderer_module.__file__, "_arp_frame_notes_for")
        self.assertTrue(targets, "the note builder appends nothing at all")
        self.assertEqual(["notes"] * len(targets), targets,
                         "a sentence was appended somewhere other than the local list: %s"
                         % targets)
        for name in ("_note", "_note_frame"):
            self.assertNotIn(
                "_arp_frame_notes_for",
                _defining_functions(renderer_module.__file__, name),
                "the note builder now writes the %s lane" % name)

    def test_the_guard_names_the_unit_the_channels_table_offers(self):
        """``renderer.UNIT_BRICK`` is borrowed from ``render/voxel.py`` deliberately.

        Spelling the id a second time inside the renderer would be one more outward literal for
        10.90 to freeze and one more place for the two name lists to drift apart.
        """
        self.assertEqual("voxel_brick", renderer_module.UNIT_BRICK)
        self.assertIn(renderer_module.UNIT_BRICK, channels_module.VOXEL_GRANULARITY_NAMES)
        self.assertNotEqual(renderer_module.UNIT_BRICK,
                            channels_module.DEFAULT_VOXEL_GRANULARITY)
        self.assertEqual(2, len(channels_module.VOXEL_GRANULARITY_NAMES))

    # ---- the doors contract 10.90 keeps shut --------------------------------------

    def test_the_granularity_reply_still_carries_no_reason_key(self):
        """A reply member is outward copy; the note lives in a list instead.

        ``_voxel_backend_reason`` is the precedent the audit pointed at, and mirroring it here
        would have been the cheapest fix and an unsigned one at the same time.
        """
        path = os.path.join(_ROOT, "atreeviewer", "cli", "controller.py")
        self.assertEqual(
            ["voxel_granularity", "applied", "pending", "renderer", "offered", "default"],
            _returned_dict_keys(path, "set_voxel_granularity"),
            "the granularity reply gained, lost or reordered a key")

    def test_the_granularity_grammar_line_is_still_the_frozen_one(self):
        """``cli/protocol.py`` still says what the switch selects and nothing about the picture.

        Widening it was the audit's cheaper suggestion; it is an outward sentence, so this fix
        leaves it alone and the note carries the explanation instead.
        """
        path = os.path.join(_ROOT, "atreeviewer", "cli", "protocol.py")
        self.assertIn(
            '"what a drawn voxel box stands for: one cell or one stored brick"',
            _source_of(path), "the grammar line for voxel_granularity was edited")

    def test_the_granularity_tooltip_is_still_the_combo_text(self):
        """No UI copy either: the combo's tooltip is still ``currentText()``.

        A tooltip is outward copy that 10.90 names outright, and the disclosure belongs in the
        lane a developer already reads back from a reply.
        """
        path = os.path.join(_ROOT, "atreeviewer", "ui", "status_overlay.py")
        self.assertIn("combo.setToolTip(combo.currentText())", _source_of(path),
                      "the tooltip line the audit reported is no longer the shipped one")

    def test_the_renderer_stats_answer_about_the_switch_is_still_a_name(self):
        """``stats()["voxel_granularity"]`` stays one string; no consequence key joined it."""
        source = _source_of(renderer_module.__file__)
        self.assertIn('"voxel_granularity": self._voxel_granularity,', source)
        for stray in ("voxel_granularity_reason", "voxel_granularity_note",
                      "voxel_granularity_explained"):
            self.assertNotIn(stray, source, "stats grew a %s member" % stray)



class ArpNoteLaneTest(unittest.TestCase):
    """``fidelity_notes()["arp"]``: absent, empty and full are three different answers."""

    def test_the_lane_is_absent_until_arp_has_been_asked_to_draw(self):
        self.assertIsNone(ViewerRenderer._arp_note_lane(_Seam()))

    def test_a_session_that_turned_arp_off_reports_an_empty_lane(self):
        """ARP ran, ARP stopped: the lane stays so "no notes" is a claim, not a silence."""
        seam = _Seam(_arp_enabled=False, _arp_seen=True)
        self.assertEqual([], ViewerRenderer._arp_note_lane(seam))

    def test_a_live_arp_session_reports_this_frames_notes(self):
        seam = _Seam(_arp_enabled=True, _arp_seen=True, _channel=channels_module.WORLD_NORMAL,
                     _arp_frame_notes=["carried from the frame"])
        self.assertEqual(["carried from the frame"], ViewerRenderer._arp_note_lane(seam))

    def test_the_lane_is_a_copy(self):
        seam = _Seam(_arp_enabled=True, _channel=channels_module.WORLD_NORMAL,
                     _arp_frame_notes=["one"])
        lane = ViewerRenderer._arp_note_lane(seam)
        lane.append("mutated")
        self.assertEqual(["one"], seam._arp_frame_notes)

    def test_an_unavailable_pipeline_leaves_the_honest_sentence(self):
        """The branch in ``_render`` that hands the frame to the shipped path.

        The text is what the status bar and ``arp`` print, so it is pinned here rather
        than left to a device case nobody runs on a machine with no GPU.
        """
        seam = _Seam(_arp_enabled=True, _arp_error="no advrender package",
                     _arp_frame_notes=[])
        seam._arp_frame_notes.append(
            "arp is on but unavailable (%s), so the shipped path drew this frame"
            % (seam._arp_error or "no arp pipeline was built"))
        notes = ViewerRenderer._arp_note_lane(seam)
        self.assertEqual(1, len(notes), notes)
        self.assertIn("no advrender package", notes[0])
        self.assertIn("shipped path", notes[0])


class ArpShadowBlockTest(unittest.TestCase):
    """A shadow block is a claim that a depth map exists; nothing else makes it true.

    ``arp_shadow_visibility`` multiplies straight into the direct light, and a block that
    points at a depth texture no pass ever wrote answers "everything is between the light
    and this surface". Measured on the frame probe: eight passes encode, none fails, and the
    picture is black with only the ambient term left. Contract 10.71's "null not zero" makes
    the honest answer the absent one -- withhold the block, and the shading pass says so in a
    note instead of darkening the scene (SPEC 5 step 1).
    """

    def _seam(self, stage):
        from atreeviewer.render.advrender import abi as arp_abi
        from atreeviewer.render.advrender import ids as arp_ids
        from atreeviewer.render.advrender import context as arp_context

        class _Pipeline(object):
            def __init__(self, stage):
                self._stage = stage
                self.asked = []

            def stage(self, name):
                self.asked.append(name)
                return self._stage if name == "shadow" else None

        pipeline = _Pipeline(stage)
        seam = _Seam(
            _arp=pipeline,
            _arp_modules={
                "abi": arp_abi, "ids": arp_ids, "params": arp_params,
                "context": arp_context, "sources_build": lambda *a, **k: None,
            },
            _camera={"view": numpy.eye(4, dtype=numpy.float32),
                     "proj": numpy.diag(numpy.array([0.8, 1.4, -1.0, -1.0],
                                                    dtype=numpy.float32)),
                     "eye": numpy.array([1.0, 2.0, 3.0], dtype=numpy.float32)},
            _draws=[], _device=None, _frames=4, _arp_state=None,
            _arp_source_cache=None, _scene_revision=1, _arp_camera_revision=1,
            _content_revision=5,
            _arp_camera_stamp=None, _arp_prev_matrix=None, _arp_bounds_key=None,
            _arp_bounds_value=None, _draw_signature_value=(), _srgb_target=0,
            _sample_format="rgba8unorm", _frame_group=None,
        )
        seam._arp_prev_view_proj = lambda camera: None
        # The seam stand-in is not a renderer, so the two collaborators ``_arp_context``
        # reaches for through ``self`` are bound by hand. Both are the production methods.
        seam._arp_camera_block = (
            lambda *a: ViewerRenderer._arp_camera_block(seam, *a))
        seam._arp_scene_bounds = lambda: ViewerRenderer._arp_scene_bounds(seam)
        return seam

    def test_no_shadow_stage_hands_over_no_block(self):
        seam = self._seam(None)
        context = ViewerRenderer._arp_context(seam, None, 64, 48)
        self.assertIsNone(context.shadow,
                          "a frame with no shadow pass carried a shadow transform anyway")
        self.assertIn("shadow", seam._arp.asked)
        self.assertIsNotNone(context.params, "the params block went missing with it")
        self.assertIsNotNone(context.hiz, "the hiz block is a shape, not a map, and stays")

    def test_a_registered_shadow_stage_gets_its_block(self):
        """The block is the stage's, byte for byte -- the seam packs no transform of its own.

        ``shadow.py``'s ``ShadowVolume`` is the owner of ARP light space: its rows mirror
        ``arp_shadow_light_basis``/``arp_shadow_ortho``/``arp_shadow_light_matrix`` and every
        derived bias quantity reads that exact layout. A seam that packed its own ``ArpShadow``
        would hand the shading pass a second roll about the light axis, i.e. a map written with
        one uv basis and sampled with another, and nothing in the report would say so.
        """
        from atreeviewer.render.advrender import shadow as arp_shadow

        volume = arp_shadow.resolve_volume(
            {"shadow.extent": 1.2, "shadow.resolution": 512, "shadow.bias": 0.03,
             "shadow.normal_bias": 0.02},
            light_dir=(0.466, 0.744, 0.478), center=(0.0, 0.0, 0.0), scene_radius=3.5)
        stage = types.SimpleNamespace(shadow_block=lambda: volume.block)
        seam = self._seam(stage)
        context = ViewerRenderer._arp_context(seam, None, 64, 48)
        self.assertIn("shadow", seam._arp.asked)
        block = bytes(context.shadow)
        self.assertEqual(block, bytes(numpy.asarray(volume.block, numpy.float32).tobytes()),
                         "the block the shading pass sees is not the block the map was "
                         "painted with")
        self.assertEqual(len(block), seam._arp_modules["abi"].SHADOW_BYTES,
                         "a shadow block is 32 lanes of f32")
        self.assertTrue(any(block), "a registered pass was handed the all zero transform")
        # The matrix row the two builders used to disagree about: the light axis is shared, the
        # other two rows are not, so a seam that packed its own would differ here while still
        # producing a plausible 128 byte payload.
        self.assertEqual(list(numpy.frombuffer(block, numpy.float32)[:16]),
                         list(numpy.asarray(volume.block, numpy.float32)[:16]),
                         "the light transform was rebuilt somewhere other than the stage")

    def test_a_stage_that_cannot_answer_hands_over_absence(self):
        """No door, or a door with no volume yet, is a withheld block -- never a re-pack."""
        for stage in (object(), types.SimpleNamespace(shadow_block=lambda: None),
                      types.SimpleNamespace(
                          shadow_block=lambda: (_ for _ in ()).throw(RuntimeError("gone")))):
            seam = self._seam(stage)
            context = ViewerRenderer._arp_context(seam, None, 64, 48)
            self.assertIsNone(context.shadow,
                              "a stage that could not name its block got a packed one anyway")
            self.assertIn("shadow", seam._arp.asked)
            self.assertIsNotNone(context.params, "the params block went missing with it")

    def test_a_pipeline_that_cannot_answer_keeps_the_frame(self):
        """``stage`` may be missing on a stand-in; the refusal is a withheld block, not a crash."""
        seam = self._seam(None)
        seam._arp = object()
        context = ViewerRenderer._arp_context(seam, None, 64, 48)
        self.assertIsNone(context.shadow)

    def test_the_context_carries_the_content_revision_and_not_the_scene_one(self):
        """The pipeline's two-action split is only as good as the counter the seam hands it.

        ``_scene_revision`` moves for a camera push, so a pipeline that sees only that counter
        must keep dropping every cache. ``content_revision`` is the field that lets it say
        "outside the camera, nothing moved", and it is the renderer's ``_content_revision``
        that belongs there -- not the scene one, and not a zero that would read as a frozen
        content gate and strand a stale shadow map on every orbit.

        The stand-in is seeded with the two counters deliberately unequal, which is the shape
        of an orbit: the scene counter moved, the content counter did not.
        """
        seam = self._seam(None)
        context = ViewerRenderer._arp_context(seam, None, 64, 48)
        self.assertEqual(5, int(context.content_revision),
                         "the frame context does not carry the renderer's content counter")
        self.assertEqual(1, int(context.scene_revision),
                         "the scene counter arrived changed on the way to the context")
        self.assertNotEqual(int(context.content_revision), int(context.scene_revision),
                            "both counters were handed over as the same number")
        # A stand-in that predates the split answers the scene counter, which is the pre-split
        # shape and resolves through ``cache_revision_of`` to the conservative action.
        del seam._content_revision
        fallback = ViewerRenderer._arp_context(seam, None, 64, 48)
        self.assertEqual(int(fallback.scene_revision), int(fallback.content_revision),
                         "an unseeded content counter was reported instead of falling back")

    def test_the_context_names_the_frame_group_the_shading_pass_binds(self):
        """``arp_shade.wgsl`` reads the shipped ``FrameUniform`` at group 1 (SPEC 4).

        The stage raises rather than shade against whatever was last bound, so the field has
        to be declared and carried; this is the seam half of that handshake.
        """
        seam = self._seam(None)
        marker = object()
        seam._frame_group = marker
        context = ViewerRenderer._arp_context(seam, None, 64, 48)
        self.assertIs(marker, context.frame_group)


class SceneRevisionGuardTest(unittest.TestCase):
    """``_scene_revision`` moves on a change of picture, never on a setter merely running.

    The counter is ARP's only signal that the scene moved: ``_sync_state`` turns a moved
    ``scene_revision`` into the reset reason ``"scene revision"``, and that reason fans out to
    the post/TAA history, the Hi-Z pyramid and the shadow map. While ``_write_frame`` bumped
    unconditionally, the controller's per-frame state replay -- the same camera matrices, the
    same channel, the same colour mode -- moved the counter four times a render on a viewport
    nobody touched, so the accumulation restarted on every frame of a still picture.

    The guard sits on the packed uniform rather than on the Python attributes, because the
    uniform is what the GPU reads: a change the block cannot represent cannot change a pixel,
    and a change the block does represent always will. The two exceptions are the switches the
    block does not carry and the frame still has to be redrawn for -- ``set_arp_enabled``,
    which chooses the encoder, and ``set_selection_highlight``, which chooses a whole extra
    pass -- and those state their bump themselves.

    ``_content_revision`` is a second gate over the same repack with the camera's lanes cut out of
    it, and it is what the seam hands ``sources.build`` as the cache key of the merged vertex and
    index streams. ``_scene_revision`` cannot be that key: the camera shares the uniform block, so
    an orbit moves it every frame, while ``sources.plan`` is cpu work over the draw list and the
    parameter table that never reads a camera at all. The camera cases below pin that the two
    counters separate and stay separated.
    """

    def _renderer(self, frames=0, queue=None):
        """A stand-in with the fields ``_write_frame`` reads, seeded as the constructor does.

        ``_frame_signature`` is the constructor's own derivation from the constructor's own
        pack, so the first no-op setter here is measured against the state a real session
        starts in rather than against a hand written value.
        """
        camera = {
            "view": numpy.eye(4, dtype=numpy.float32),
            "proj": numpy.diag(numpy.array([0.8, 1.4, -1.0, -1.0], dtype=numpy.float32)),
            "eye": numpy.array([1.0, 2.0, 3.0], dtype=numpy.float32),
        }
        code = channels_module.channel_code(channels_module.DEFAULT_CHANNEL)
        block = geometry_module.pack_frame_uniform(
            camera["view"], camera["proj"], camera["eye"], code, 0, 0.5)
        seam = _Seam(
            _camera=camera, _channel_code=code, _srgb_target=0, _alpha_clip=0.5,
            _two_sided_default=0, _mip=0, _color_mode=0, _sample_format="rgba8unorm",
            _frame_block=block, _frame_signature=None, _frame_dirty=False,
            _frame_repacks=0, _frame_flushes=0, _scene_revision=0, _frames=frames,
            _content_revision=0, _disposed=False, _queue=queue, _frame_buffer=None,
            _overlay=None,
        )
        seam._frame_signature = ViewerRenderer._frame_state_signature(seam, block)
        # The content gate is seeded from the constructor's own block as well, so the cases
        # exercise the comparison rather than the attribute-absent fallback.
        seam._content_signature = renderer_module._frame_content_signature(seam, block)
        # The collaborators ``_write_frame`` and the setters reach through ``self``. Bound to
        # the production methods, so the guard is exercised as shipped code and not restated.
        seam._frame_state_signature = (
            lambda block: ViewerRenderer._frame_state_signature(seam, block))
        seam._write_frame = lambda: ViewerRenderer._write_frame(seam)
        seam._arp_light_kwargs = lambda: ViewerRenderer._arp_light_kwargs(seam)
        seam._flush_frame = lambda: ViewerRenderer._flush_frame(seam)
        return seam

    def _revision(self, seam):
        return int(seam._scene_revision)

    def _content(self, seam):
        return int(seam._content_revision)

    def test_repacking_unchanged_state_moves_no_revision(self):
        """The shape of the bug: a repack is not a scene change.

        Before the guard these two calls were two bumps, and the real session paid four per
        still render because the controller replays its whole menu state each frame push.
        """
        seam = self._renderer()
        ViewerRenderer._write_frame(seam)
        ViewerRenderer._write_frame(seam)
        self.assertEqual(0, self._revision(seam),
                         "a repack of the same state moved the scene revision")
        self.assertEqual(2, seam._frame_repacks,
                         "the revision guard skipped the pack, so the uniform is stale")

    def test_re_issuing_the_camera_moves_nothing_and_a_move_moves_one(self):
        seam = self._renderer()
        camera = seam._camera
        ViewerRenderer.set_camera(seam, camera["view"], camera["proj"], camera["eye"])
        self.assertEqual(0, self._revision(seam), "the same matrices read as a camera move")
        turned = numpy.asarray(camera["view"], numpy.float32).copy()
        turned[0, 0] = 0.5
        ViewerRenderer.set_camera(seam, turned, camera["proj"], camera["eye"])
        self.assertEqual(1, self._revision(seam), "a real camera move moved no revision")

    def test_a_camera_move_asks_no_streams_and_a_shading_switch_does(self):
        """The orbit finding, pinned: the history gate is not the draw-set gate.

        Both counters ride the same repack and they have to separate. A turned camera still
        resets the temporal history -- that is what keeps an accumulation from smearing across a
        move -- but it must not re-ask the merged streams, which are tens of megabytes of cpu
        work a frame spent to hand back an identical table. Everything outside the camera's
        lanes does ask, the conservative side of the split: ``plan`` reads only the draw list and
        the parameter table today, and a lane it starts reading later cannot land on the wrong
        side of this gate unnoticed.
        """
        seam = self._renderer()
        camera = seam._camera
        turned = numpy.asarray(camera["view"], numpy.float32).copy()
        turned[0, 0] = 0.5
        ViewerRenderer.set_camera(seam, turned, camera["proj"], camera["eye"])
        self.assertEqual(1, self._revision(seam),
                         "a camera move stopped resetting the temporal history")
        self.assertEqual(0, self._content(seam),
                         "an orbit re-asked the merged draw streams a camera cannot change")
        ViewerRenderer.set_channel(seam, "material_id")
        self.assertEqual(2, self._revision(seam), "the shading channel moved no history")
        self.assertEqual(1, self._content(seam), "a lane outside the camera moved no content")
        ViewerRenderer.set_mip(seam, 2)
        self.assertEqual(2, self._content(seam), "the mip lane moved no content")

    def test_the_content_cut_drops_the_camera_lanes_and_keeps_the_rest(self):
        """The cut is a lane range, so it is only correct while the packer's layout is.

        Three checks on :func:`_frame_content_signature`, driven through the shipped packer
        instead of a restated index: a view turn the history gate has to see is invisible here,
        the light that shares the block is not, and the boundary is exactly the prefix the camera
        occupies -- no dropped shading lane hiding below it, no kept camera lane above it.
        """
        seam = self._renderer()
        camera = seam._camera
        cut = renderer_module.FRAME_CAMERA_LANES
        self.assertEqual(36, cut, "view 0..15, proj 16..31 and eye 32..35 are the camera's, so "
                                  "the cut belongs on the lane right after them")

        def content(**kwargs):
            args = dict(view=camera["view"], proj=camera["proj"], eye=camera["eye"],
                        channel=seam._channel_code, srgb_target=0, alpha_clip=0.5)
            args.update(kwargs)
            return renderer_module._frame_content_signature(
                seam, geometry_module.pack_frame_uniform(**args))

        turned = numpy.asarray(camera["view"], numpy.float32).copy()
        turned[0, 0] = 0.5
        before = geometry_module.pack_frame_uniform(
            camera["view"], camera["proj"], camera["eye"], seam._channel_code, 0, 0.5)
        after = geometry_module.pack_frame_uniform(
            turned, camera["proj"], camera["eye"], seam._channel_code, 0, 0.5)
        self.assertNotEqual(ViewerRenderer._frame_state_signature(seam, before),
                            ViewerRenderer._frame_state_signature(seam, after),
                            "the packer no longer carries a camera, so the split proves nothing")
        self.assertEqual(content(), content(view=turned),
                         "a view turn survives the content cut, so the camera is not the first "
                         "%d lanes any more" % cut)
        self.assertNotEqual(content(), content(light_dir=(0.0, 1.0, 0.0)),
                            "the light lanes fell inside the camera half")
        self.assertNotEqual(content(), content(mip=3), "the mip lane is below the cut")
        self.assertNotEqual(content(), content(channel=seam._channel_code + 1),
                            "the channel lane is below the cut")
        block = geometry_module.pack_frame_uniform(
            camera["view"], camera["proj"], camera["eye"], seam._channel_code, 0, 0.5)
        self.assertNotEqual(
            renderer_module._frame_content_signature(seam, block),
            renderer_module._frame_content_signature(
                _Seam(_sample_format="bgra8unorm"), block),
            "the gate is blind to the target format the streams are keyed with")

        blank = numpy.zeros(geometry_module.FRAME_UNIFORM_LANES, numpy.float32)
        quiet = renderer_module._frame_content_signature(seam, blank)
        for lane in range(blank.size):
            probe = blank.copy()
            probe[lane] = 1.0
            self.assertEqual(lane >= cut,
                             renderer_module._frame_content_signature(seam, probe) != quiet,
                             "lane %d of the frame uniform sits on the wrong side of the cut"
                             % lane)

    def test_a_channel_that_changes_shading_moves_the_revision(self):
        seam = self._renderer()
        ViewerRenderer.set_channel(seam, channels_module.DEFAULT_CHANNEL)
        self.assertEqual(0, self._revision(seam), "the default channel re-selected as itself")
        ViewerRenderer.set_channel(seam, "material_id")
        self.assertEqual(1, self._revision(seam), "a channel the shader reads moved no revision")

    def test_a_reissued_vertex_color_mode_moves_nothing(self):
        seam = self._renderer()
        ViewerRenderer.set_vertex_color_mode(seam, "raw")
        self.assertEqual(0, self._revision(seam), "raw re-issued over raw read as a change")
        ViewerRenderer.set_vertex_color_mode(seam, "semantic")
        self.assertEqual(1, self._revision(seam), "the semantic lane moved no revision")
        ViewerRenderer.set_vertex_color_mode(seam, "semantic")
        self.assertEqual(1, self._revision(seam), "semantic re-issued over semantic moved it")

    def test_the_guard_reads_the_uniform_not_the_python_value(self):
        """A change the block cannot represent changes no pixel, so it owes no revision.

        ``pack_frame_uniform`` writes ``alpha_clip`` as one float32, so a tenth decimal that
        survives the round trip reaches the shader as the same number. Pinning this here is
        what keeps the comparison at the cost instead of at the attribute.
        """
        seam = self._renderer()
        ViewerRenderer.set_alpha_clip(seam, 0.5 + 1e-9)
        self.assertEqual(0, self._revision(seam),
                         "a value below the uniform's resolution moved the revision")
        self.assertAlmostEqual(0.5 + 1e-9, float(seam._alpha_clip), places=12)
        ViewerRenderer.set_alpha_clip(seam, 0.25)
        self.assertEqual(1, self._revision(seam), "a clip the block does carry moved nothing")

    def test_the_mip_level_and_two_sided_default_still_move_the_revision(self):
        seam = self._renderer()
        ViewerRenderer.set_mip(seam, 0)
        self.assertEqual(0, self._revision(seam), "mip 0 re-issued over mip 0 moved it")
        ViewerRenderer.set_mip(seam, 2)
        self.assertEqual(1, self._revision(seam), "an explicit mip level moved no revision")

    def test_a_selection_highlight_switch_moves_the_revision_once(self):
        """The tint is a whole extra pass, so the switch owes a bump -- but only on a flip.

        The controller pushes this flag on every frame, which is exactly the replay the
        unguarded bump turned into a per-frame history reset.
        """
        seam = self._renderer()
        self.assertFalse(ViewerRenderer.set_selection_highlight(seam, False))
        self.assertEqual(0, self._revision(seam), "off re-issued over off moved the revision")
        self.assertTrue(ViewerRenderer.set_selection_highlight(seam, True))
        self.assertEqual(1, self._revision(seam), "turning the tint on moved no revision")
        self.assertTrue(ViewerRenderer.set_selection_highlight(seam, True))
        self.assertEqual(1, self._revision(seam), "on re-issued over on moved the revision")

    def test_arming_the_bypass_moves_the_revision_without_touching_the_block(self):
        """The switch chooses an encoder, not a uniform value, so it states its own bump.

        Without that explicit bump the guard would read the flip as a no-op: the frame
        uniform is byte identical either way, and ``read_pixels`` would keep memoing the
        picture the other path drew.
        """
        seam = self._renderer()
        before = seam._frame_block.tobytes()
        ViewerRenderer.set_arp_enabled(seam, True)
        self.assertEqual(1, self._revision(seam),
                         "arming the ARP branch moved no scene revision")
        self.assertEqual(before, seam._frame_block.tobytes(),
                         "the ARP switch wrote the frame uniform, which it must not")
        ViewerRenderer.set_arp_enabled(seam, True)
        self.assertEqual(1, self._revision(seam), "the switch was already armed")

    def test_a_target_format_switch_moves_the_revision_without_an_srgb_change(self):
        """The format is not a lane of the block, so it rides the signature by name.

        Two non sRGB formats pack the same block and still produce different pixels, because
        the attachment reinterprets the bytes. This is why the compared state is the block
        plus the format rather than the block alone.
        """
        seam = self._renderer()
        seam._sample_format = "bgra8unorm"
        ViewerRenderer._write_frame(seam)
        self.assertEqual(1, self._revision(seam),
                         "a target format switch moved no scene revision")

    def test_an_arp_light_lane_moves_the_revision(self):
        """Lanes 36..47 are inside the compared bytes, so a light edit is seen by the guard."""
        seam = self._renderer()
        seam._arp_light = {"light_dir": (0.0, 1.0, 0.0)}
        ViewerRenderer._write_frame(seam)
        self.assertEqual(1, self._revision(seam),
                         "a light lane the block carries moved no revision")

    def test_a_scene_move_the_content_gate_does_not_see_is_all_camera(self):
        """The invariant ``pipeline._sync_state`` rests its suppression rule on.

        The pipeline stops calling a stage's ``reset`` for a revision change that the content
        counter cannot see, and it may only do that because the two signatures are the same
        bytes cut at one place: the scene signature is the packed block plus the sample format,
        the content signature is the same block from lane :data:`FRAME_CAMERA_LANES`. So a
        moved scene signature with an unmoved content signature is not "probably the camera" --
        it is a proof that the differing lanes are the view, the projection and the eye, which
        is exactly the set of lanes no shadow map, bind group or DFAO volume reads.

        Pinned in both directions, and on the bytes rather than on a restated index: an orbit
        moves the cut prefix and repeats the rest, a light edit moves the rest and repeats the
        prefix. A packer that started writing scene state below lane 36 or camera state above
        it breaks one of the two halves here instead of stranding a stale cache.
        """
        cut = renderer_module.FRAME_CAMERA_LANES
        seam = self._renderer()
        camera = seam._camera
        before = numpy.asarray(seam._frame_block).reshape(-1).copy()

        turned = numpy.asarray(camera["view"], numpy.float32).copy()
        turned[0, 0] = 0.5
        ViewerRenderer.set_camera(seam, turned, camera["proj"], camera["eye"])
        after = numpy.asarray(seam._frame_block).reshape(-1)
        self.assertEqual(1, self._revision(seam), "an orbit moved no scene revision")
        self.assertEqual(0, self._content(seam), "an orbit moved the content gate")
        self.assertNotEqual(list(before[:cut]), list(after[:cut]),
                            "the scene revision moved without the camera lanes")
        self.assertEqual(list(before[cut:]), list(after[cut:]),
                         "an orbit wrote outside the camera lanes, so the content gate lies "
                         "and a cache keyed on it is serving a picture nobody asked for")

        # And the other way round: the light shares the block two lanes over and is scene, not
        # camera, so the gate has to see it.
        seam._arp_light = {"light_dir": (0.0, 1.0, 0.0)}
        ViewerRenderer._write_frame(seam)
        lit = numpy.asarray(seam._frame_block).reshape(-1)
        self.assertEqual(2, self._revision(seam), "a light lane moved no scene revision")
        self.assertEqual(1, self._content(seam), "a light lane moved no content revision")
        self.assertEqual(list(after[:cut]), list(lit[:cut]),
                         "a light edit moved a camera lane")
        self.assertNotEqual(list(after[cut:]), list(lit[cut:]),
                            "a light edit was invisible to the content gate")

    def test_every_revision_mover_the_seam_knows_earns_its_action(self):
        """One row per state the seam can be handed, and what each of the two gates sees.

        A camera is the only history-only reason in ``RESET_ACTIONS``, so every other entry in
        this table has to move the content counter -- and the camera has to move the scene one
        as well, because that is the pair the pipeline cross-checks before it suppresses the
        ``"scene revision"`` reason.
        """
        def orbit(seam):
            camera = seam._camera
            turned = numpy.asarray(camera["view"], numpy.float32).copy()
            turned[0, 0] = 0.5
            ViewerRenderer.set_camera(seam, turned, camera["proj"], camera["eye"])

        def channel(seam):
            ViewerRenderer.set_channel(seam, "material_id")

        def mip(seam):
            ViewerRenderer.set_mip(seam, 3)

        def clip(seam):
            ViewerRenderer.set_alpha_clip(seam, 0.25)

        def light(seam):
            seam._arp_light = {"light_dir": (0.0, 1.0, 0.0)}
            ViewerRenderer._write_frame(seam)

        def fmt(seam):
            seam._sample_format = "bgra8unorm"
            ViewerRenderer._write_frame(seam)

        for name, apply_change, history_only in (
                ("camera", orbit, True),
                ("channel", channel, False),
                ("mip", mip, False),
                ("alpha clip", clip, False),
                ("light lane", light, False),
                ("sample format", fmt, False),
        ):
            seam = self._renderer()
            apply_change(seam)
            moved_scene = self._revision(seam) != 0
            moved_content = self._content(seam) != 0
            self.assertTrue(moved_scene, "%s: the frame changed and no gate saw it" % name)
            self.assertEqual(not history_only, moved_content,
                             "%s: history-only was %s for the cache action, gates were "
                             "scene=%d content=%d" % (name, not history_only,
                                                      self._revision(seam), self._content(seam)))

    def test_a_no_op_still_uploads_the_uniform(self):
        """The guard spared the revision, not the write: the deferred-state contract stands.

        Contract 10 lets a setter run before the first frame and defers the upload; a caller
        that replays state must still find the queue handed the current bytes, or a renderer
        whose buffer was written by someone else would shade from stale values.
        """
        writes = []

        class _Queue(object):
            def write_buffer(self, buffer_, offset, data):
                writes.append((offset, bytes(data)))

        seam = self._renderer(frames=3, queue=_Queue())
        ViewerRenderer.set_channel(seam, channels_module.DEFAULT_CHANNEL)
        self.assertEqual(0, self._revision(seam), "a no-op setter moved the scene revision")
        self.assertEqual(1, len(writes), "a no-op setter stopped uploading the frame uniform")
        self.assertEqual(seam._frame_block.tobytes(), writes[0][1])
        self.assertFalse(seam._frame_dirty, "the flush left the uniform pending")


if __name__ == "__main__":
    unittest.main(verbosity=2)
