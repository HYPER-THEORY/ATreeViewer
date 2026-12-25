"""The ARP-off promise is structural, not incidental (owner dev8, SPEC.md 10).

SPEC.md 10 states the acceptance claim for the experimental pipeline in one sentence: while
nobody asks for it, the shipped path is byte-for-byte the path it was before ARP existed --
same device operations, same frame summary, same pixels. A promise like that is only worth
what pins it down, and "it happens to work on my adapter" is not a pin. This file puts the
promise under three independent guards, cheapest first:

1. **Nobody pays for a module that is not used.** ``atreeviewer/render/renderer.py`` imports
   ``advrender`` inside :func:`~atreeviewer.render.renderer.arp_params_module` and nowhere
   else, so an inert process never loads the side pipeline (``ArpInertImportTest``). The
   child also calls the lazy door, which proves the check is not vacuous: the module shows
   up exactly when the seam asks for it.
2. **The shipped frame's own statements run before ARP is consulted, and the ARP branch
   cannot reach them.** ``_render`` resets the frame-scoped counters, and only then asks
   ``self._arp_enabled``; the ARP frame returns from inside that branch. That ordering is
   read off the syntax tree, so moving a reset below the branch -- which would make an ARP
   frame report the previous shipped frame's highlight, voxel and raster numbers -- is a red
   test rather than a review comment (``ArpFrameOrderPinTest``).
3. **The bytes the shipped frame uploads are the bytes it always was.** The ARP light lane
   reaches ``pack_frame_uniform`` through three reserved lanes (36..47 of the 56 lane
   block), and the seam only fills them for a key that moved off the table default; the
   table's own light defaults are the packer's own parameter defaults, so an untouched
   session packs the identical 224 byte block (``ArpInertUniformTest``,
   ``ArpInertSeamTest``).

The frame-reply half (SPEC 10 evidence 2) is proved on a CPU frame target in
``ArpInertFrameDigestTest``: the same session, the same command sequence, and an
``arp enable``/``arp enable off`` round trip in the middle have to leave the reply's pixel
digest and the whole measured block unchanged.

What a CPU target cannot prove is what a real ``ViewerRenderer`` does with a real adapter:
whether the device operation sequence of an inert frame is the shipped one, whether the
pixels come back identical after the switch round trip, whether an ARP frame really clears
the frame-scoped counters, whether arming a renderer that never used ARP writes a single
shipped field, and whether one and the same scene really yields the ARP off/on pair that
docs/CONTRACT.md 10.101's debt row left without a delivered case: the off half still the
shipped frame of that scene, the on half a picture the shipped path never drew. Those five
cases need a device, so ``@unittest.skipUnless(FULL, ...)`` puts them in the ``--full``
tier, in the same shape ``tests/test_cli_vram_pressure.py`` and
``tests/test_gates_wired.py`` already use; on a machine without an adapter they skip with
the reason the device probe gave, following ``tests/test_render_msaa.py``.

Nothing here draws a window, touches ``tools/pixel_baseline``, or runs
``tools/visual_acceptance.py``: SPEC 10's third evidence line is the archived baseline
comparison, and that is the acceptance door's own job, not a unit suite's.
"""

from __future__ import annotations

import ast
import inspect
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for entry in (ROOT, HERE, os.path.join(ROOT, "tests", "fixtures")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import harness  # noqa: E402
import numpy as np  # noqa: E402
from atreeviewer.render import geometry as geometry_module  # noqa: E402
from atreeviewer.render import renderer as renderer_module  # noqa: E402
from atreeviewer.render.advrender import params as arp_params  # noqa: E402

#: The delivered tier runs without a device probe at all, so the GPU half costs nothing.
FULL = os.environ.get("ATREEVIEWER_FULL", "") == "1"

#: ``pack_frame_uniform`` is a ``(56,)`` float32 block; the light sits in lanes 36..47.
UNIFORM_LANES = 56
UNIFORM_BYTES = 224
LIGHT_FIRST_LANE = 36
LIGHT_LAST_LANE = 48

#: The frame statements that are scoped to one frame. SPEC 7.1 lists them; the pin below
#: reads them off ``_render`` itself, so a renamed counter has to be renamed here too.
FRAME_SCOPED_COUNTERS = (
    "_voxel_fallback_ranges",
    "_voxel_witness_fallbacks",
    "_voxel_witness_arm",
    "_highlight_records",
    "_highlight_matched",
    "_highlight_skipped",
    "_frame_notes",
)

_STATE: dict = {}


def _method_tree(class_name: str, method_name: str):
    """The ``FunctionDef`` of one method, with absolute file line numbers."""
    path = os.path.join(ROOT, "atreeviewer", "render", "renderer.py")
    with open(path, "r", encoding="utf-8") as handle:
        source = handle.read()
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            for child in node.body:
                if isinstance(child, ast.FunctionDef) and child.name == method_name:
                    return child
    harness.fail("%s.%s is no longer in atreeviewer/render/renderer.py" % (class_name, method_name))


def _attributes(node) -> list:
    """Every attribute name read or written inside one AST node, in source order."""
    return [child.attr for child in ast.walk(node) if isinstance(child, ast.Attribute)]


def _assigned_names(node) -> dict:
    """``{attribute: first lineno}`` for every ``self.<name> = ...`` inside one node.

    Both shapes count: a bare assignment and the annotated one the renderer seam uses to
    document each field (``self._arp: Any = None``).
    """
    found = {}
    for child in ast.walk(node):
        if isinstance(child, ast.Assign):
            targets = child.targets
        elif isinstance(child, ast.AnnAssign):
            targets = [child.target]
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name):
                if target.value.id == "self":
                    found.setdefault(target.attr, child.lineno)
    return found


def _arp_literals(node) -> dict:
    """``{attribute: value node}`` for every ``self._arp<X> = <literal>`` inside one node."""
    out = {}
    for child in ast.walk(node):
        if isinstance(child, ast.Assign):
            if len(child.targets) != 1:
                continue
            target, value = child.targets[0], child.value
        elif isinstance(child, ast.AnnAssign):
            target, value = child.target, child.value
        else:
            continue
        if isinstance(target, ast.Attribute) and target.attr.startswith("_arp"):
            out[target.attr] = value
    return out


class ArpInertImportTest(unittest.TestCase):
    """An inert process never loads the side pipeline, and says so honestly."""

    def test_the_render_layer_imports_no_advrender_module_at_all(self):
        """``renderer.py`` has to stay importable on a tree without ``advrender/``.

        The child does three things in one process: import the render layer, list what
        ``advrender`` it pulled in, and only then call the lazy door and list it again. The
        second list is what makes the first one worth reading -- a probe that never imports
        anything anywhere would report an empty list for the wrong reason. Reaching the
        owner table by dotted name necessarily registers the package root beside it, so the
        exact two names are pinned rather than "nothing": ``abi``, ``ao``, ``context``,
        ``loader``, ``pipeline``, ``post`` and ``sources`` must stay unmentioned until a
        frame actually asks for them.
        """
        code = (
            "import json, sys\n"
            "import atreeviewer.render.renderer as r\n"
            "def lanes():\n"
            "    return sorted(m for m in sys.modules if '.advrender' in m)\n"
            "before = lanes()\n"
            "module, reason = r.arp_params_module()\n"
            "print(json.dumps({'before': before, 'after': lanes(),\n"
            "                  'named': module is not None and module.__name__,\n"
            "                  'reason': reason, 'renderer': bool(r.ViewerRenderer)}))\n"
        )
        result = harness.run_python_code(code, timeout=90.0)
        self.assertEqual(result.returncode, 0, result.stderr[-900:])
        seen = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertTrue(seen["renderer"], "the render layer stopped importing")
        self.assertEqual(
            seen["before"], [],
            "importing the shipped render layer now drags the side pipeline in: %s"
            % (seen["before"],),
        )
        self.assertTrue(seen["named"], "the lazy door stopped reaching the owner table")
        self.assertEqual(seen["reason"], "", seen)
        self.assertEqual(
            seen["after"],
            ["atreeviewer.render.advrender", "atreeviewer.render.advrender.params"],
            "the seam's own door pulled in more than the parameter table it asks for: %s"
            % (seen["after"],),
        )

    def test_the_renderer_seam_is_built_inert(self):
        """The constructor arms nothing: no branch, no pipeline object, no light kwargs."""
        init = _method_tree("ViewerRenderer", "__init__")
        assigned = _assigned_names(init)
        for name in ("_arp_enabled", "_arp", "_arp_state", "_arp_light", "_arp_seen",
                     "_arp_frames"):
            self.assertIn(name, assigned, "the constructor no longer initialises %s" % name)
        literals = _arp_literals(init)
        self.assertIs(literals["_arp_enabled"].value, False,
                      "the viewport branch starts armed")
        self.assertIs(literals["_arp"].value, None, "the constructor already built a pipeline")
        self.assertIs(literals["_arp_state"].value, None,
                      "a fresh renderer holds a table nobody set")
        self.assertIs(literals["_arp_seen"].value, False,
                      "an untouched renderer claims it saw ARP")
        self.assertEqual(literals["_arp_frames"].value, 0,
                         "the ARP frame counter starts already counting")
        light = literals["_arp_light"]
        self.assertIsInstance(light, (ast.Dict, ast.List),
                              "the light lane is no longer initialised empty: %s"
                              % ast.dump(light))
        self.assertEqual(len(light.keys) if isinstance(light, ast.Dict) else len(light.elts),
                         0, "the light lane starts filled")
        built = sorted(
            name for name, value in literals.items() if isinstance(value, ast.Call)
        )
        self.assertEqual(
            built, [],
            "the constructor calls something for %s: an inert renderer now does side "
            "pipeline work at build time" % (built,),
        )


class ArpFrameOrderPinTest(unittest.TestCase):
    """``_render`` decides about ARP after the frame bookkeeping and before the encoder."""

    @classmethod
    def setUpClass(cls):
        cls.body = _method_tree("ViewerRenderer", "_render").body
        cls.branch = None
        for node in cls.body:
            if isinstance(node, ast.If) and "_arp_enabled" in _attributes(node.test):
                cls.branch = node
                break
        if cls.branch is None:
            harness.fail(
                "_render no longer asks self._arp_enabled at its top level, so the shipped "
                "path and the side path are no longer separated by one visible branch"
            )

    def test_the_frame_scoped_counters_are_reset_before_the_branch_decides(self):
        assigned = _assigned_names(ast.Module(body=self.body, type_ignores=[]))
        for name in FRAME_SCOPED_COUNTERS:
            self.assertIn(
                name, assigned,
                "%s is no longer reset in _render, so its last frame's number survives" % name,
            )
            self.assertLess(
                assigned[name], self.branch.lineno,
                "%s is reset at line %d, below the ARP branch at line %d: an ARP frame "
                "would report the previous shipped frame's count"
                % (name, assigned[name], self.branch.lineno),
            )
        raster = [
            child.lineno
            for child in ast.walk(ast.Module(body=self.body, type_ignores=[]))
            if isinstance(child, ast.Attribute) and child.attr == "clear_frame_report"
        ]
        self.assertTrue(raster, "_render no longer clears the raster's frame report")
        self.assertLess(
            min(raster), self.branch.lineno,
            "the raster's per frame counts are cleared below the ARP branch (%d vs %d)"
            % (min(raster), self.branch.lineno),
        )

    def test_an_inert_frame_executes_not_one_arp_statement(self):
        """Before the branch, ``_render`` must not touch a single ``_arp`` name."""
        for node in self.body:
            if node.lineno >= self.branch.lineno:
                break
            touched = [name for name in _attributes(node) if name.startswith("_arp")]
            self.assertEqual(
                touched, [],
                "line %d of _render reads %s before the switch is consulted, so the ARP-off "
                "path is no longer the shipped path" % (node.lineno, sorted(set(touched))),
            )

    def test_the_arp_frame_returns_from_the_branch_and_cannot_fall_through(self):
        encoder = [
            node.lineno
            for node in ast.walk(ast.Module(body=self.body, type_ignores=[]))
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "create_command_encoder"
        ]
        self.assertTrue(encoder, "_render no longer builds an encoder named atree-frame")
        self.assertLess(
            self.branch.lineno, min(encoder),
            "the ARP branch sits below the shipped encoder, so an inert frame is no longer "
            "built by the lines it always was",
        )
        returns = [
            node
            for node in ast.walk(self.branch)
            if isinstance(node, ast.Return) and node.value is not None
        ]
        self.assertTrue(
            returns,
            "the ARP branch has no return, so an ARP frame would run into the shipped passes",
        )
        handed = [
            node for node in returns
            if "_render_arp" in _attributes(node.value)
            or isinstance(node.value, ast.Call)
            and getattr(node.value.func, "attr", "") == "_render_arp"
        ]
        self.assertTrue(handed, "no return of the ARP branch hands the frame to _render_arp: %s"
                        % ast.dump(returns[0]))

    def test_the_branch_reports_a_degraded_frame_instead_of_drawing_silently(self):
        """An ARP frame nobody could build has to say so in the note lane (contract 10.3)."""
        names = set(_attributes(self.branch))
        self.assertIn("_arp_frame_notes", names, "the branch no longer writes a note lane")
        self.assertIn("_arp_seen", names, "the branch stopped recording that ARP was asked")
        texts = [
            node.value for node in ast.walk(self.branch)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        ]
        self.assertTrue(
            any("shipped path" in text for text in texts),
            "the degradation sentence no longer says who drew the frame: %s" % (texts,),
        )


class ArpInertUniformTest(unittest.TestCase):
    """The frame uniform an untouched session uploads is the one it always uploaded."""

    @classmethod
    def setUpClass(cls):
        cls.common = dict(
            view=np.eye(4, dtype=np.float32),
            proj=np.eye(4, dtype=np.float32),
            eye=np.array([0.5, -1.5, 3.0], dtype=np.float32),
            channel=0,
            srgb_target=0,
            alpha_clip=0.5,
        )

    def test_the_table_light_defaults_pack_the_same_bytes_as_no_light_at_all(self):
        plain = geometry_module.pack_frame_uniform(**self.common)
        with_defaults = geometry_module.pack_frame_uniform(
            light_dir=arp_params.default("light.dir"),
            light_color=arp_params.default("light.color"),
            ambient=arp_params.default("light.ambient"),
            **self.common
        )
        self.assertEqual(plain.shape, (UNIFORM_LANES,), plain.shape)
        self.assertEqual(plain.nbytes, UNIFORM_BYTES, plain.nbytes)
        self.assertEqual(
            plain.tobytes(), with_defaults.tobytes(),
            "handing the packer the table's own light defaults moved the frame uniform: "
            "the seam cannot claim byte identity any more",
        )

    def test_the_packer_defaults_are_the_owner_table_defaults(self):
        """Light has two homes; this is the pin that keeps them one number.

        ``pack_frame_uniform`` carries literal defaults from before ARP, and
        ``advrender/params.py`` declares the same three triples as table defaults. If one
        side is retuned and the other is not, an ARP session that never touched a light key
        starts shading differently from a shipped frame, and the parity promise is gone
        without a single line of the shipped path changing.
        """
        signature = inspect.signature(geometry_module.pack_frame_uniform)
        for key_name, argument in (("light.dir", "light_dir"), ("light.color", "light_color"),
                                   ("light.ambient", "ambient")):
            packed = signature.parameters[argument].default
            declared = tuple(arp_params.default(key_name))
            self.assertEqual(
                tuple(float(part) for part in packed),
                tuple(float(part) for part in declared),
                "%s defaults to %r in the packer and %r in the table"
                % (argument, packed, declared),
            )

    def test_a_moved_light_key_touches_only_the_reserved_lanes(self):
        plain = geometry_module.pack_frame_uniform(**self.common)
        moved = geometry_module.pack_frame_uniform(
            light_dir=(0.0, 1.0, 0.0), **self.common)
        self.assertEqual(plain.nbytes, moved.nbytes, "the block changed size")
        self.assertFalse(np.array_equal(plain.tobytes(), moved.tobytes()),
                         "a moved light did not reach the uniform at all")
        self.assertEqual(plain[:LIGHT_FIRST_LANE].tobytes(),
                         moved[:LIGHT_FIRST_LANE].tobytes(),
                         "lanes before the light block moved")
        self.assertEqual(plain[LIGHT_LAST_LANE:].tobytes(), moved[LIGHT_LAST_LANE:].tobytes(),
                         "lanes after the light block moved")
        self.assertTrue(
            np.allclose(moved[LIGHT_FIRST_LANE:LIGHT_FIRST_LANE + 3],
                        np.array([0.0, 1.0, 0.0], dtype=np.float32)),
            moved[LIGHT_FIRST_LANE:LIGHT_FIRST_LANE + 3],
        )


class ArpInertSeamTest(unittest.TestCase):
    """The seam that routes the table into the uniform fills nothing while ARP is unused.

    The three cases run against an instance built with ``__new__``: ``_apply_arp_light``
    reads only its arguments and writes only ``_arp_light``, so the routing rule can be
    pinned without a device, which is the whole point of the guard -- the promise being
    tested is about a frame nobody armed.
    """

    def _routing(self, state):
        inert = renderer_module.ViewerRenderer.__new__(renderer_module.ViewerRenderer)
        renderer_module.ViewerRenderer._apply_arp_light(inert, state, arp_params)
        return inert._arp_light

    def test_the_route_names_exactly_the_three_light_keys_of_the_table(self):
        kwargs = renderer_module.ARP_LIGHT_KWARGS
        self.assertEqual(
            sorted(kwargs), ["light.ambient", "light.color", "light.dir"],
            "the seam routes a key that is not one of the table's three light lanes: %s"
            % (sorted(kwargs),),
        )
        import inspect

        signature = inspect.signature(geometry_module.pack_frame_uniform)
        for name, argument in sorted(kwargs.items()):
            self.assertIn(argument, signature.parameters, (name, argument))
            self.assertNotEqual(
                argument, name,
                "the packer argument for %s is spelled after the table key, which is the "
                "drift the mapping exists to absorb" % name,
            )

    def test_the_default_table_routes_no_keyword_at_all(self):
        self.assertEqual(
            self._routing(dict(arp_params.defaults())), {},
            "an untouched table still hands the packer a light keyword, so the shipped "
            "frame uniform is no longer the one built from the packer's own defaults",
        )

    def test_only_a_moved_light_key_is_routed(self):
        state = dict(arp_params.defaults())
        state["light.dir"] = (0.0, 0.0, 1.0)
        self.assertEqual(self._routing(state), {"light_dir": (0.0, 0.0, 1.0)}, state)
        state = dict(arp_params.defaults())
        state["light.ambient"] = (0.1, 0.2, 0.3)
        self.assertEqual(self._routing(state), {"ambient": (0.1, 0.2, 0.3)}, state)
        state = dict(arp_params.defaults())
        state["gtao.radius"] = 0.5
        self.assertEqual(self._routing(state), {},
                         "a non light key reached the frame uniform through the light route")

    def test_switching_an_unused_arm_off_writes_no_shipped_field(self):
        """SPEC 7.1: ``set_arp_enabled(False)`` on a renderer that never ran ARP is a no-op."""
        inert = renderer_module.ViewerRenderer.__new__(renderer_module.ViewerRenderer)
        inert._arp_enabled = False
        renderer_module.ViewerRenderer.set_arp_enabled(inert, False)
        self.assertEqual(
            sorted(vars(inert)), ["_arp_enabled"],
            "turning an already disarmed switch off touched more than the flag it read",
        )
        self.assertFalse(inert._arp_enabled)


class ArpInertFrameDigestTest(unittest.TestCase):
    """SPEC 10 evidence 2, on a CPU frame target: the reply digest survives the round trip.

    The frame target here has the two ARP doors and no ARP pipeline behind them, so this
    case pins the *plumbing* half of the promise -- that switching the arm and the table
    and switching back leaves the reply's measured block and the note lane exactly where
    they were. What a real ``ViewerRenderer`` does to its own pixels with a real adapter is
    :meth:`ArpOffDeviceParityTest.test_the_pixels_come_back_byte_for_byte_when_the_switch_goes_back_off`,
    which the ``--full`` tier owns. :meth:`ArpInertFrameDigestTest.test_the_digest_is_a_function_of_the_pixels_not_of_the_frame_counter` is
    what keeps the equality below from being vacuous: a number that never moves would pass
    any comparison ever made against it.
    """

    def setUp(self):
        from atreeviewer.cli import controller as controller_module
        from atreeviewer.cli._stub_renderer import StubRenderer

        class Seam(StubRenderer):
            """A frame target with the two doors, so the switch has somewhere to go."""

            def __init__(self, *args, **kwargs):
                StubRenderer.__init__(self, *args, **kwargs)
                self.switches = []
                self.states = []

            def set_arp_params(self, state):
                self.states.append(dict(state))

            def set_arp_enabled(self, enabled):
                self.switches.append(bool(enabled))

        self.seam = Seam()
        self.session = controller_module.HeadlessController(renderer=self.seam)
        self.addCleanup(self.session.dispose)

    def frame(self):
        return _reply(self.session, "render 64 48")

    def test_the_digest_is_a_function_of_the_pixels_not_of_the_frame_counter(self):
        first = self.frame()["pixels"]
        second = self.frame()["pixels"]
        self.assertTrue(first["signature"], first)
        self.assertEqual(first["signature"], second["signature"],
                         "two identical frames give two digests, so a digest proves nothing")

    def test_the_measured_block_is_identical_across_an_arp_round_trip(self):
        before = self.frame()["pixels"]
        _reply(self.session, "arp enable on")
        _reply(self.session, "arp gtao.radius 0.4")
        armed = self.frame()["pixels"]
        _reply(self.session, "arp enable off")
        after = self.frame()["pixels"]
        self.assertFalse(self.seam.switches[0], self.seam.switches)
        self.assertIn(True, self.seam.switches, "the arm never reached the frame target")
        self.assertFalse(
            self.seam.switches[-1],
            "the round trip left the target armed, so the last frame is not a shipped frame",
        )
        for state in self.seam.states:
            self.assertEqual(sorted(state), sorted(arp_params.ARP_PARAM_NAMES),
                             "the target got a partial table")
        defaults = arp_params.defaults()
        moved = [name for name, value in self.seam.states[-1].items()
                 if value != defaults[name]]
        self.assertEqual(
            moved, ["gtao.radius"],
            "switching the arm back off left more at the target than the one value that was "
            "actually set: %s" % (moved,),
        )
        self.assertEqual(
            before["signature"], after["signature"],
            "the frame after the switch came back is not the frame from before it",
        )
        self.assertEqual(
            before["foreground_signature"], after["foreground_signature"], before)
        for key in sorted(before):
            if key in ("view", "proj"):
                continue  # numpy arrays, compared by their bytes just below
            self.assertEqual(
                json.dumps(before[key], sort_keys=True),
                json.dumps(after[key], sort_keys=True),
                "pixels[%r] changed across a round trip that armed nothing" % key,
            )
        for key in ("view", "proj"):
            self.assertEqual(np.asarray(before[key]).tobytes(),
                             np.asarray(after[key]).tobytes(), key)
        self.assertEqual(armed["signature"], before["signature"],
                         "an inert door changed the frame the reply measures")

    def test_an_unasked_session_reports_no_arp_note_lane(self):
        """``None`` must stay ``None``: an unused lane is not a lane that answered nothing."""
        frame = self.frame()
        self.assertIsNone(frame["renderer_notes"]["arp"], frame["renderer_notes"])
        self.assertFalse(self.session.arp_enabled(), frame)
        metrics = self.session.metrics()
        self.assertFalse(metrics["arp_enabled"], metrics)
        self.assertIsNone(metrics["arp_active"], metrics)
        self.assertEqual(self.seam.states, [],
                         "a session that never asked still pushed a table at the target")


def _reply(session, line):
    """One CLI line through an in-process session; a refusal is a suite failure."""
    replies = session.run_line(line)
    if not replies:
        harness.fail("%s named no command" % line)
    ok, _name, data, _ms, error = replies[-1]
    result = dict(data) if isinstance(data, dict) else {}
    result["ok"] = bool(ok)
    result["error"] = str(error)
    if not ok:
        harness.fail("%s was refused: %s" % (line, error))
    return result


# ---------------------------------------------------------------------------
# The device half: SPEC 10 evidence 1 and the pixel identity of a real frame.
# ---------------------------------------------------------------------------


def setUpModule():
    if not FULL:
        return
    from atreeviewer.render import device as device_util

    try:
        _adapter, device, _queue = device_util.get_device()
    except Exception as exc:  # pragma: no cover - environment dependent
        _STATE["skip"] = renderer_module.sanitize(str(exc))
        return
    _STATE["skip"] = None
    _STATE["device"] = device


def tearDownModule():
    _STATE.clear()


class _OpsDevice(object):
    """A device forwarder that writes down the operations of the frames it is asked about.

    Installed as the *constructor* device, which is the only place that sees the pipelines
    ``ViewerRenderer.__init__`` builds (the idiom ``tests/test_render_msaa.py`` and
    ``tests/test_render_selection_highlight.py`` both use). Recording is armed per frame:
    while ``ops`` is ``None`` every call is forwarded untouched, so the warm-up frames that
    build the targets are not part of the sequence a case compares.
    """

    def __init__(self, target):
        object.__setattr__(self, "_target", target)
        object.__setattr__(self, "ops", None)

    def __getattr__(self, name):
        target = object.__getattribute__(self, "_target")
        attribute = getattr(target, name)
        return attribute

    def _record(self, text):
        ops = object.__getattribute__(self, "ops")
        if ops is not None:
            ops.append(text)

    def create_texture(self, **kwargs):
        self._record("create_texture:%s" % kwargs.get("label", ""))
        return self.__getattr__("create_texture")(**kwargs)

    def create_render_pipeline(self, **kwargs):
        self._record("create_render_pipeline:%s" % kwargs.get("label", ""))
        return self.__getattr__("create_render_pipeline")(**kwargs)

    def create_compute_pipeline(self, **kwargs):
        self._record("create_compute_pipeline:%s" % kwargs.get("label", ""))
        return self.__getattr__("create_compute_pipeline")(**kwargs)

    def create_command_encoder(self, **kwargs):
        self._record("create_command_encoder:%s" % kwargs.get("label", ""))
        encoder = self.__getattr__("create_command_encoder")(**kwargs)
        if object.__getattribute__(self, "ops") is None:
            return encoder
        return _wrap_encoder(encoder, self)

    def __deepcopy__(self, memo):  # pragma: no cover - never copied
        raise AssertionError("the recorder must not be copied")


def _wrap_encoder(encoder, device):
    """Arm the encoder's passes for recording; every other method forwards untouched."""
    real_begin = encoder.begin_render_pass

    def begin_render_pass(**kwargs):
        colors = []
        for entry in kwargs.get("color_attachments") or []:
            view = (entry or {}).get("view")
            colors.append(str(getattr(view, "label", getattr(view, "_label", "?"))))
        depth = (kwargs.get("depth_stencil_attachment") or {}).get("view")
        device._record("begin_render_pass:%s:%s:%s" % (
            kwargs.get("label", ""), ",".join(colors),
            str(getattr(depth, "label", "")) if depth is not None else "-"))
        return _wrap_pass(real_begin(**kwargs), device)

    encoder.begin_render_pass = begin_render_pass
    real_compute = getattr(encoder, "begin_compute_pass", None)
    if callable(real_compute):
        def begin_compute_pass(**kwargs):
            device._record("begin_compute_pass:%s" % kwargs.get("label", ""))
            return _wrap_pass(real_compute(**kwargs), device)

        encoder.begin_compute_pass = begin_compute_pass
    return encoder


def _wrap_pass(render_pass, device):
    for name in ("draw", "draw_indexed", "set_pipeline", "set_bind_group", "end",
                 "dispatch_workgroups"):
        original = getattr(render_pass, name, None)
        if not callable(original):
            continue

        def forward(*args, _name=name, _call=original, **kwargs):
            device._record("%s:%s" % (_name, _args_tag(args)))
            return _call(*args, **kwargs)

        setattr(render_pass, name, forward)
    return render_pass


def _args_tag(args):
    """A stable, content free tag for one call: the counts, never the buffers."""
    tag = []
    for value in args:
        if isinstance(value, int):
            tag.append(str(value))
        elif value is None:
            tag.append("-")
        else:
            tag.append(type(value).__name__)
    return ",".join(tag)


@unittest.skipUnless(FULL, "one real ViewerRenderer per case, so the --full tier owns them")
class ArpOffDeviceParityTest(unittest.TestCase):
    """What only a real adapter can answer about a frame nobody armed."""

    WIDTH = 240
    HEIGHT = 180

    def setUp(self):
        if _STATE.get("skip"):
            self.skipTest("no wgpu device: %s" % _STATE.get("skip"))
        from atreeviewer.render import _fake, camera_util
        from atreeviewer.render.renderer import ViewerRenderer

        self._camera_util = camera_util
        recorder = _OpsDevice(_STATE["device"])
        renderer = ViewerRenderer(recorder, "rgba8unorm", self.WIDTH, self.HEIGHT)
        self.addCleanup(renderer.dispose)
        (cube, voxels), transforms, materials, _flags = _fake.fake_scene()
        cache = renderer.geometry_cache
        cube_geo = cache.upload(cube, transforms[0])
        voxel_geo = cache.upload(voxels, transforms[1])
        renderer.set_materials(materials)
        renderer.set_items([
            geometry_module.RenderItem(geo=cube_geo, node=1, representation_index=1),
            geometry_module.RenderItem(geo=voxel_geo, node=2, representation_index=2),
        ])
        bounds = _fake.transformed_bounds([cube, voxels], transforms)
        renderer.set_camera(*camera_util.fit_view(bounds, self.WIDTH / self.HEIGHT)[:3])
        # A quiet frame: no background gradient to bake, no debug layers, but a selection
        # the highlight pass really runs over, because its counters are what
        # :meth:`test_an_arp_frame_leaves_the_previous_frames_counts_behind` reads.
        renderer.set_background_enabled(False)
        renderer.set_debug_layers([])
        renderer.set_selection_highlight(True)
        renderer.set_debug_selection([1, 2])
        self.renderer = renderer
        self.recorder = recorder

    def record(self):
        """One frame, and the device operations it cost, in order."""
        self.recorder.ops = []
        self.renderer.render()
        ops = list(self.recorder.ops)
        self.recorder.ops = None
        return ops

    def pixels(self):
        return self.renderer.read_pixels().copy()

    def test_an_inert_frame_reaches_no_advrender_module(self):
        """A real shipped frame, in its own process, with the module ledger read after it."""
        code = (
            "import json, sys\n"
            "from atreeviewer.render import device as dv, renderer as rd\n"
            "_a, device, _q = dv.get_device()\n"
            "r = rd.ViewerRenderer(device, 'rgba8unorm', 128, 96)\n"
            "r.render()\n"
            "stats = r.stats(); notes = r.fidelity_notes()\n"
            "def lanes():\n"
            "    return sorted(m for m in sys.modules if '.advrender' in m)\n"
            "print(json.dumps({'lanes': lanes(), 'frames': stats['frames'],\n"
            "                  'arp': stats['arp']['enabled'], 'notes': notes['arp'] is None,\n"
            "                  'pipeline': r._arp is None}))\n"
            "r.dispose()\n"
        )
        result = harness.run_python_code(code, timeout=180.0)
        self.assertEqual(result.returncode, 0, result.stderr[-1200:])
        seen = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertGreaterEqual(seen["frames"], 1, seen)
        self.assertEqual(
            seen["lanes"], [],
            "a shipped frame imported the side pipeline into its own process: %s"
            % (seen["lanes"],),
        )
        self.assertFalse(seen["arp"], seen)
        self.assertTrue(seen["pipeline"], "a frame that never asked built an ARP pipeline")
        self.assertTrue(seen["notes"], "the note lane reported a measurement nobody took")

    def test_the_frame_operation_sequence_survives_an_arp_round_trip(self):
        """SPEC 10 evidence 1: same device operations, in the same order, before and after."""
        # Two frames nobody watches first: the first frame of a renderer is not a steady
        # state frame (lazy pipelines, the one overlay bake), and a sequence comparison
        # against a build frame would say nothing about ARP.
        self.renderer.render()
        self.renderer.render()
        before = self.record()
        self.assertTrue(before, "the recorder saw nothing, so the comparison is vacuous")
        self.assertTrue(
            any(text.startswith("begin_render_pass") for text in before),
            "the recorder never saw a render pass, so it cannot tell two frames apart: %s"
            % (before,),
        )
        again = self.record()
        self.assertEqual(
            before, again,
            "two shipped frames in a row already differ, so nothing below can attribute a "
            "difference to ARP:\n%s\n%s" % ("\n".join(before), "\n".join(again)),
        )
        self.renderer.set_arp_enabled(True)
        self.record()
        self.renderer.set_arp_enabled(False)
        after = self.record()
        self.assertEqual(
            before, after,
            "an ARP round trip changed the shipped frame's device operations:\n%s\n%s"
            % ("\n".join(before), "\n".join(after)),
        )

    def test_an_arp_frame_leaves_the_previous_frames_counts_behind(self):
        """The counters of the shipped frame must not be carried into ``stats`` by an ARP one."""
        self.renderer.render()
        shipped = self.renderer.selection_highlight_state()
        self.assertGreater(
            shipped["records"], 0, "the fixture drew no highlight records at all")
        self.renderer.set_arp_enabled(True)
        self.renderer.render()
        stats = self.renderer.stats()
        notes = self.renderer.fidelity_notes()
        if stats["arp"]["active"]:
            after = self.renderer.selection_highlight_state()
            self.assertEqual(
                after["records"], 0,
                "an ARP frame kept the shipped frame's highlight tally: %s vs %s"
                % (after, shipped),
            )
            self.assertEqual(stats["voxel_fallbacks"], 0, stats)
        else:
            lane = notes["arp"]
            self.assertTrue(
                lane and any("shipped path" in text for text in lane),
                "an ARP frame that fell back said nothing about it: %s" % (notes,),
            )
        self.renderer.set_arp_enabled(False)
        self.renderer.render()
        back = self.renderer.selection_highlight_state()
        self.assertGreater(
            back["records"], 0,
            "the shipped path did not come back after the switch, so the counters stayed 0",
        )

    def test_the_pixels_come_back_byte_for_byte_when_the_switch_goes_back_off(self):
        """The picture a user gets back from an ARP round trip is the picture they left."""
        self.renderer.render()
        first = self.pixels()
        self.renderer.set_arp_enabled(True)
        self.renderer.render()
        self.renderer.set_arp_enabled(False)
        self.renderer.render()
        self.renderer.render()
        last = self.pixels()
        self.assertEqual(first.shape, last.shape, (first.shape, last.shape))
        self.assertEqual(
            first.tobytes(), last.tobytes(),
            "the frame after switching ARP back off is not the frame from before it",
        )
        self.assertIsNotNone(
            self.renderer.fidelity_notes()["arp"],
            "a session that armed the switch lost its arp note lane",
        )

    def test_one_scene_gives_a_real_arp_pair_around_the_shipped_reference(self):
        """The pair CONTRACT.md 10.101's debt row asked for, pinned where CI can reach it.

        ``tools/visual_acceptance.py`` step 13 delivers the measured pair on a real desktop session,
        and a tool is not a gate: CI cannot be assumed to have a monitor, so the cheap invariant has
        to live in a suite. This is that invariant on one scene, one camera and one material table.

        Three claims, in the order the ruling states them:

        * the **off half is the shipped reference**, byte for byte. The reference here is a frame this
          renderer produced before it was handed any ARP state at all, which is the only shipped
          reference a unit suite is entitled to name -- :meth:`setUp` builds the scene the way
          ``tests/test_render_channels.py`` does, and no archived PNG is opened. Publishing the
          complete table with the switch down may not move one pixel: that is SPEC 10's claim about
          ``set_arp_params`` reaching ``pack_frame_uniform`` through the reserved light lanes, made
          visible on the device instead of on the packed block;
        * the **on half differs**, which is what makes it a pair. Without this claim the case above is
          vacuous: a build whose switch draws the shipped frame twice would satisfy it, and would
          satisfy ``test_the_pixels_come_back_byte_for_byte_when_the_switch_goes_back_off`` too. That
          is the failure mode the debt row exists to catch, so "differs" is asserted, not narrated;
        * the on frame was **settled** when it was read, and the seam says so. ``read_pixels`` pumps
          the frames a TAA blend still wants (``_arp_converge``), so a readback of a real session is
          the converged picture -- but the counter is what carries that claim, and a non-zero reading
          here would mean a half-accumulated frame was being compared to a shipped one, which is a
          difference about the pump and not about the bypass.

        The route and the encoded passes are read before the switch goes back down, because
        ``set_arp_enabled(False)`` drops the frame report the lanes come from.
        """
        from atreeviewer.render.advrender import params as arp_params

        self.renderer.render()
        self.renderer.render()
        reference = self.pixels()
        self.renderer.set_arp_params(arp_params.defaults())
        self.renderer.set_arp_enabled(False)
        self.renderer.render()
        off = self.pixels()
        self.assertEqual(
            reference.tobytes(), off.tobytes(),
            "the off half of an ARP session is not the shipped frame of the same scene: publishing "
            "the parameter table with the switch down moved the picture",
        )

        self.renderer.set_arp_enabled(True)
        self.renderer.render()
        on = self.pixels()
        report = self.renderer.stats()["arp"]
        pipeline = report.get("pipeline") or {}
        route = list(pipeline.get("route") or [])
        encoded = sorted(name for name, lane in (pipeline.get("passes") or {}).items()
                         if lane.get("encoded"))
        self.assertTrue(report["active"], report.get("reason"))
        self.assertTrue(route, "the arp frame reported no route, so nothing below is a bypass frame")
        self.assertTrue(encoded, "no arp pass encoded, so the on frame is the shipped frame again")
        self.assertEqual(
            0, self.renderer.convergence_frames_needed(),
            "the arp picture was not settled when it was read back, so the pair below compares a "
            "half-accumulated blend against a shipped frame",
        )
        self.assertFalse(
            np.array_equal(on, reference),
            "the on half of the pair is the shipped frame, so this lane has no pair: route %r, "
            "encoded %r, arp frames %r" % (route, encoded, report["frames"]),
        )
        self.assertFalse(
            np.array_equal(on, off),
            "the two halves of the pair are the same picture (route %r, encoded %r)"
            % (route, encoded),
        )

        self.renderer.set_arp_enabled(False)
        self.renderer.render()
        back = self.pixels()
        self.assertEqual(
            reference.tobytes(), back.tobytes(),
            "the way back off is not the shipped reference, so the switch leaves a trace in the "
            "frame the shipped path draws",
        )


if __name__ == "__main__":
    unittest.main()
