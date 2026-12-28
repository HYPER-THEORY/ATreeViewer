"""Phase 8 (owner dev4): a session with no asset loaded is a renderable state.

Contract 10.20 makes the empty viewport a *rendered* frame, and requirement 1 plus
4.3 says the window a user first sees is 1280x800 with the sky-to-ground gradient
behind an empty draw list.  Until this round the CLI refused that state: both frame
doors began with ``require_resource()``, so ``render`` answered
``no asset loaded, run 'load <path>' first``.  Measured consequence on merged main:
the live viewport tab opened its frame debt, burned all eight attempts on that
refusal, presented nothing, and ``tools/visual_acceptance.py`` could not write either
empty viewport PNG.

This suite is the regression gate for that refusal.  Three layers, cheapest first:

* :class:`EmptySessionPostureTest` -- no GPU at all.  Every data verb keeps the exact
  refusal line, the camera verbs of ruling 10.39 answer it, a finished async load is
  adopted by the next command instead of waiting for ``wait``, and one refused command
  costs one error.  A frame requested while a decode is still in flight keeps the
  ``still running`` refusal, a bad size keeps its grammar error, a machine that cannot
  enumerate an adapter is refused in one line by both frame doors with nothing written,
  and constructing a controller plus refusing its commands creates no renderer and no
  device.
* :class:`EmptySessionFrameTest` -- one asset-free ``HeadlessController`` in this
  process, so the wgpu device is initialised once.  The frame record, the PNG pixel
  column, the UI's ``render_to_target`` door and the repeatability of the frame.
* :class:`EmptySessionWireTest` -- one real ``python -m atreeviewer.cli --json-stdio``
  child, so the answers are the JSON lines a user gets.  It also proves the state
  transition the ruling cares about: empty frames first, an asset after that, and one
  renderer drawing both, which is why no submitted frame can reference a target the
  empty state retired (the exit-127 symptom constraint 3 warns about).  Since phase 8 it
  is additionally the envelope witness for the map: the twenty nine replies it already
  pays for carry the five envelope keys, a timing and ASCII JSON each, which is what
  two separate ``EnvelopeTest`` children used to cost to learn.

Skip policy for a machine without a GPU.  Contract 9.4 keeps "a missing driver or
adapter is a failure, never a skip" for the suites that owe pixel evidence, and
``harness.require_gpu`` implements that.  The phase 8 ruling asks one narrower thing
of the empty-session cases: they must skip with a stated reason on a machine that has
no adapter, so this module gates on ``harness.gpu_adapter_present()``, which
enumerates adapters and creates no device.  On this machine the probe reports the
discrete Vulkan adapter, so the gate never fires and every case here runs.

Cost, measured on this machine with python 3.13.11 and the discrete adapter.  The
posture class touches no GPU.  The in-process session costs one renderer object plus
its first frame (0.35 s and 0.20 s once some earlier suite in the process has created
the cached device, 2.62 s more when this module runs alone).  The wire child always
pays its own cold device: 0.17 s to start the process, 1.15 s for the first frame in
a fresh process whatever its size, 0.06-0.08 s for each 1280x800 frame after it and
0.15 s for the load, which is 1.9-2.4 s for the whole conversation.  Frame size is not
the cost driver, the device is, which is why the child draws requirement 1's real
1280x800 rather than a token.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import math
import os
import sys
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for entry in (ROOT, HERE, os.path.join(ROOT, "tests", "fixtures")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import harness  # noqa: E402
from atreeviewer.cli import controller as controller_module  # noqa: E402
from atreeviewer.cli import protocol  # noqa: E402
from atreeviewer.cli import repl  # noqa: E402
from atreeviewer.render import device as render_device  # noqa: E402

#: Requirement 1's startup size, restated here so the frame this suite proves is the
#: frame the brief asks for and not whatever a helper happens to default to.
STARTUP_WIDTH = 1280
STARTUP_HEIGHT = 800

#: Contract section 4's endpoints.  ``harness.BACKGROUND_TOP`` and
#: ``harness.BACKGROUND_BOTTOM`` carry the same numbers, and
#: ``test_the_gradient_constants_are_the_contract_colors`` pins the two together, so a
#: constant edited in one place cannot pass quietly.
SKY_TOP = (189, 195, 199)
GROUND_BOTTOM = (44, 62, 80)

#: Contract 10.40 gives the ramp an interleaved-gradient-noise dither one byte peak to
#: peak, and the shader agrees with the CPU model only to that step, so the dither itself
#: is the largest deviation a clean background can honestly show.  Anything past it means
#: geometry, a channel or a stale camera leaked into a background row.
DITHER_DEVIATION = 1

#: The honest refusal the data verbs keep, verbatim from the phase 7 wording.
NO_ASSET = "no asset loaded, run 'load <path>' first"

#: One runnable line per name in ``HeadlessController.REQUIRES_ASSET``.
#: ``test_the_data_verbs_keep_the_exact_refusal`` asserts the two lists cover each other,
#: so a verb cannot leave the asset gate without this suite noticing.
DATA_LINES = (
    "info",
    "describe",
    "describe 0",
    "nodes",
    "node drawn",
    "node draw 0",
    "representations 0",
    "select 0",
    "unselect 0",
    "pick 0",
    "channel base_color",
    "vertex_color raw",
    "voxel_backend hardware",
    "voxel_granularity voxel",
    "debug all on",
    "material list",
)

#: The camera verbs an empty session answers, because the camera belongs to the session and
#: not to the asset (ruling 10.39): with 10.38 the background is a world ray, so dragging is
#: the only way to see the sky before a file is loaded.  These go through the command door --
#: ``drive_camera`` itself was fixed for that ruling long before the gate was.
CAMERA_LINES = (
    "camera orbit 12 -6",
    "camera pan 2 1",
    "camera zoom 0.4",
    "camera focus -1 -1 -1 1 1 1",
)

#: ``camera fit`` is the one camera verb that still refuses, and 10.39 says why: it places the
#: camera from geometry, and there is no geometry yet.  It keeps its own reason rather than the
#: data verb line, because the thing missing is a box to frame, not a session to draw in.
FIT_REFUSAL = "camera fit needs an asset to frame, run 'load <path>' first"

#: The camera arguments ruling 10.76 refuses.  ``float()`` spells every one of these, the
#: orbit camera adds them to itself, and the envelope has no form for them, so accepting
#: one used to mean the session answered ``NaN`` from then on: ``camera fit`` reframes
#: target and distance and leaves ``yaw`` alone, so nothing but a reload rebuilt the object.
#: The guard sits on the verb and not on the spelling, so each mover is probed with more
#: than one of the words -- ``nan``, ``NaN``, ``inf``, ``-inf``, ``-Infinity``.
POISON_CAMERA_LINES = (
    "camera orbit nan 0",
    "camera orbit 0 NaN",
    "camera pan inf 1",
    "camera pan 1 -Infinity",
    "camera zoom inf",
    "camera zoom nan",
    "camera focus nan 0 0 1 1 1",
    "camera focus 0 0 0 1 1 -inf",
)

#: A legal move sent directly after every refusal above.  A refusal has to be a refusal and
#: not a broken session, so this line answers, and it moves the yaw the refusals left alone.
CAMERA_RECOVERY_LINE = "camera orbit 0.5 -0.25"

#: The verbs that answered an empty session before this round and still do.  The three
#: tab lines came over from ``EnvelopeTest`` in phase 8: a dock layout claim needs the
#: same asset-free session the frame verbs need, and paying a second child for it would
#: only buy the same answer twice.
STATE_LINES = (
    "ping",
    "stats",
    "tab list",
    "tab new viewport extra",
    "tab hide 0",
    "tab show 0",
    "layout grid",
    "help render",
)

#: sha1 of an empty buffer, which is what ``foreground_signature`` is when nothing was
#: drawn.  Written out through hashlib rather than read back from a private helper.
EMPTY_FOREGROUND = hashlib.sha1(b"").hexdigest()[:16]


def synthetic() -> str:
    return harness.synthetic_assets()["default_lz4"].replace("\\", "/")


def source_of(member: str) -> str:
    import inspect

    return inspect.getsource(getattr(controller_module.HeadlessController, member))


def run_line(controller, line: str) -> tuple:
    """The single reply tuple of one input line, failing loudly on a split line."""
    replies = controller.run_line(line)
    if len(replies) != 1:
        raise harness.HarnessError("'%s' answered %d replies, expected 1" % (line, len(replies)))
    return replies[0]


def data_of(reply: dict, *keys):
    """Walk one reply's data payload, naming the command when a key is not there."""
    node = reply.get("data", {})
    for key in keys:
        if not isinstance(node, dict) or key not in node:
            raise harness.HarnessError(
                "the reply to %r has no data[%r]: %s"
                % (reply.get("cmd"), key, sorted(node) if isinstance(node, dict) else node)
            )
        node = node[key]
    return node


def require_adapter(context: str) -> None:
    """Skip with a stated reason when this machine has no adapter to draw with."""
    ready, info = harness.gpu_adapter_present()
    if not ready:
        raise unittest.SkipTest(
            "%s draws real pixels and this machine offered no wgpu adapter to draw with: %s"
            % (context, info.get("reason") or info)
        )


def endpoint_delta(row, expected) -> int:
    """Worst per-channel distance between a pixel row and an expected endpoint."""
    return max(abs(int(row[index]) - int(expected[index])) for index in range(3))


def row_median(array, row) -> list:
    """The median byte triple of one image row, which is how a reply summarises it.

    Contract 4.3's ramp is an elevation, so within one row the corner rays sit lower in the
    sky than the centre ray does: a row is a profile, not a colour. ``_frame_stats`` reports
    its measured and expected endpoints as row medians, so a PNG has to be read the same way.
    """
    import numpy as np

    return [int(value) for value in np.median(array[row, :, :3], axis=0)]


_SHARED: dict = {}


class _SilentLoader(object):
    """A reader that hands back nothing at all, which is the shape that used to arrive nameless."""

    def load(self, path):
        return None


class _BoomLoader(object):
    """A reader that fails across two lines, which the reply has to flatten into one."""

    def load(self, path):
        raise RuntimeError("the container is truncated\nat byte 4096")


def shared_session() -> dict:
    """One asset-free controller and its frames, built once per process.

    Memoised on purpose: the assertions live in test methods, so a regression is a
    named failure rather than a class setup error, while the device, the renderer and
    the three frames are paid once for the whole suite.
    """
    if _SHARED:
        return _SHARED
    if threading.current_thread() is not threading.main_thread():
        # An invariant, not a preference: building here runs product render code, which
        # assembles its shaders through ``renderer.read_shader`` and
        # ``renderer.common_source`` -- ordinary module globals that any other suite in
        # this process is free to patch for the length of one case (see the note above
        # ``_WARMUP``).  A build on a worker thread can land inside such a window; a
        # build on the thread that owns the case cannot.
        raise AssertionError(
            "the shared empty session has to be built by the class that reads it, not "
            "from a background thread that outlives the suite which asked for it"
        )
    controller = controller_module.HeadlessController()
    directory = harness.cache_dir("cli_empty_session")
    png = os.path.join(directory, "empty_startup_%dx%d.png" % (STARTUP_WIDTH, STARTUP_HEIGHT))
    snapshot = {
        "controller": controller,
        "renderer_before_frame": controller.renderer,
        "devices_before_frame": len(render_device._CACHE),
        "png": png.replace("\\", "/"),
    }
    try:
        # The frames go in through ``run_line``, the entry point the REPL itself uses, so
        # what is measured is the gated command path rather than a direct method call.
        snapshot["frame"] = _frame_of(controller, "render %d %d %s" % (STARTUP_WIDTH, STARTUP_HEIGHT, snapshot["png"]))
        snapshot["repeated"] = _frame_of(controller, "render %d %d" % (STARTUP_WIDTH, STARTUP_HEIGHT))
        # The facade call is the UI's own convention: ``ui/viewport_tab.py`` reaches the
        # same method through ``facade_attempt``, which is why there is no verb for it.
        snapshot["facade"] = controller.render_to_target(STARTUP_WIDTH, STARTUP_HEIGHT)
    except Exception as exc:  # the phase 8 regression, reported as a failure with its text
        raise AssertionError(
            "an empty session must answer the frame verbs with a frame, got %s: %s"
            % (type(exc).__name__, exc)
        ) from None
    snapshot["array"] = harness.load_png(snapshot["png"])
    _SHARED.update(snapshot)
    return _SHARED


def _frame_of(controller, line: str) -> dict:
    ok, _name, data, _ms, err = run_line(controller, line)
    if not ok:
        raise AssertionError("'%s' answered %r instead of a frame" % (line, err))
    return data


#: Contract 10.8 bills this group for its setup, and its setup is one adapter probe plus a
#: controller and three frames, all of it spent inside ``setUpClass``.  This build used to be
#: fired on a daemon thread from module scope, and that is what made the two drawing classes
#: fail in a full-suite run while the module passed on its own.  ``unittest`` imports every
#: named module during its *load* phase, before a single case runs, so the thread was alive --
#: and drawing the session's very first frame -- while whatever suite came next held the
#: interpreter.  ``atreeviewer/render/renderer.py`` reaches ``read_shader`` and
#: ``common_source`` as *module globals* every time ``Renderer._module`` builds a shader it has
#: not built before, so a patch of either attribute is live for whoever is drawing, and
#: ``tests/test_advrender_abi.py`` -- alphabetically ahead of this module, so it runs first --
#: replaces both with ``self.fail`` sentinels inside
#: ``LoaderTest.test_common_is_not_prefixed_by_default``.  When the warm-up frame was assembled
#: inside that window it answered ``loader called read_shader`` instead of drawing,
#: :func:`shared_session` turned the refusal into its phase 8 assertion, and
#: :func:`_ensure_shared_session` re-raised it as a class-setup error in both classes.  The
#: window only opens when the machine is busy enough to keep the build alive that long, which
#: is how it survived this many rounds.
#:
#: Building on the caller's thread moves those seconds back into the class that contract 10.8
#: already bills them to, and it is the only property the overlap was never allowed to trade:
#: no product code of this suite runs while another suite owns the mutable module globals.  No
#: claim moves -- the cases below still read the same memoised dicts, the device is still
#: created exactly once, and a missing adapter still skips while a broken frame still fails, in
#: the class that owns the assertion.
_WARMUP: dict = {}


def _build_shared_session() -> None:
    """Probe the adapter and build :func:`shared_session`, once per process, on the caller."""
    require_adapter("the empty session frame suite")
    shared_session()
    _WARMUP["built"] = True


def _ensure_shared_session() -> None:
    """Build the shared session once per process, on the caller's thread, and replay a bad build.

    Memoised, so the second class to ask is free; a build that raised -- an absent adapter, or
    a frame verb that refused -- is replayed for every class that asks instead of being tried
    again, because a second attempt would build a second device in the same process, which is
    exactly what the frame-count claims below count.
    """
    error = _WARMUP.get("error")
    if error is not None:
        raise error
    if _WARMUP.get("built"):
        return
    try:
        _build_shared_session()
    except BaseException as exc:  # a SkipTest is a result too, and the next class must see it
        _WARMUP["error"] = exc
        raise


class _EmptySessionCase(unittest.TestCase):
    """Base: the adapter gate and the shared asset-free session."""

    CONTEXT = "the empty session frame suite"

    @classmethod
    def setUpClass(cls):
        _ensure_shared_session()
        require_adapter(cls.CONTEXT)
        cls.session = shared_session()


class EmptySessionPostureTest(unittest.TestCase):
    """What still refuses with nothing loaded, and what no longer does.

    No case here may create a wgpu device: a refusal is a reply, not a draw, and
    constraint 2 of the phase 8 ruling is that the device appears at the first frame
    request and nowhere earlier.
    """

    @classmethod
    def setUpClass(cls):
        cls.controller = controller_module.HeadlessController()
        cls.devices_at_start = len(render_device._CACHE)

    def test_a_bad_size_and_an_incomplete_line_keep_their_errors(self):
        """Removing the asset gate must not hide the range check behind a draw."""
        ok, _name, _data, _ms, err = run_line(self.controller, "render 0 0")
        self.assertFalse(ok, "render 0 0 must not draw")
        self.assertIn("out of range", err, err)
        ok, _name, _data, _ms, err = run_line(self.controller, "render 1280")
        self.assertFalse(ok, "an incomplete frame command must not draw")
        self.assertIn("render", err.lower(), err)

    def test_the_camera_moves_an_empty_session_as_ruling_10_39_orders(self):
        """A drag, a pan, a wheel and a flight answer with nothing loaded.

        The method was given the frame guard by 10.39, but the gate in front of it still asked
        for an asset, so every one of these lines answered ``no asset loaded`` on the wire while
        the Qt route -- which calls the method through the facade and never passes ``execute`` --
        worked.  Two doors answering one request two ways is what 9.6 forbids, so this is sent
        as a command.  None of it may reach for a device: constraint 2 keeps the device at the
        first frame, and moving a camera is not a frame.
        """
        before = self.controller.camera_state()
        for line in CAMERA_LINES:
            ok, _name, data, _ms, err = run_line(self.controller, line)
            self.assertTrue(ok, "%s refused an empty session: %s" % (line, err))
            self.assertEqual(data.get("camera", {}).get("backend"), "atreeviewer.core.camera",
                             "%s did not answer with the session camera: %s" % (line, data))
        after = self.controller.camera_state()
        self.assertNotAlmostEqual(before["yaw"], after["yaw"], places=5, msg="camera orbit moved nothing")
        self.assertNotAlmostEqual(before["pitch"], after["pitch"], places=5, msg="camera orbit moved nothing")
        self.assertGreater(after["revision"], before["revision"], "the camera revision did not advance")
        self.assertIsNotNone(after["target"], "camera focus did not place the camera")
        self.assertGreater(self.controller.camera_revision, 0, "the session counted no camera move")
        ok, _name, _data, _ms, err = run_line(self.controller, "camera fit")
        self.assertFalse(ok, "camera fit framed an asset that is not there")
        self.assertEqual(err, FIT_REFUSAL, "the framing refusal changed: %s" % err)
        self.assertNotEqual(err, NO_ASSET, "fit must name what it is missing, not the data verb line")
        self.assertIsNone(self.controller.renderer, "a camera move built a renderer")
        self.assertEqual(
            len(render_device._CACHE),
            self.devices_at_start,
            "moving the empty session camera created a wgpu device",
        )

    def test_a_non_finite_camera_argument_refuses_and_changes_nothing(self):
        """Ruling 10.76: an empty session cannot be poisoned through its own camera verb.

        10.39 put ``camera`` outside ``REQUIRES_ASSET`` -- the sky is a world ray, so a drag
        has to answer with nothing loaded -- which handed a session with no asset four verbs
        that take numbers from text.  :meth:`HeadlessController.drive_camera` then converted
        them with a bare ``float(arg)``, so ``camera orbit nan 0`` answered ``ok:true`` with
        ``yaw: nan`` and ``eye: [NaN, NaN, NaN]``.  ``focus`` already refused that
        (``_focus_camera`` asks for finite box corners), which is how the leak reads: a guard
        applied per verb instead of at the door.  Because orbit, pan and zoom add, the value
        never left on its own, and every reply that carries the camera state -- ``stats``
        included -- carried it after; ``camera fit`` reframes target and distance and leaves
        ``yaw`` alone, so only a reload rebuilt the object.

        So the refusal has to be the whole effect of the argument: the same state in, the
        same state out, a line a strict reader accepts, and a legal move still a move.
        """
        before = self.controller.camera_state()
        for line in POISON_CAMERA_LINES:
            reply = run_line(self.controller, line)
            ok, _name, _data, _ms, err = reply
            self.assertFalse(ok, "%s was accepted into the session state" % line)
            self.assertIn("finite", err, "%s refused without naming the rule: %s" % (line, err))
            carried = protocol.parse_envelope(protocol.envelope(*reply))
            self.assertFalse(carried["ok"], "%s reached the wire as a success" % line)
        self.assertEqual(self.controller.camera_state(), before, "a refused argument moved the camera")
        after = self.controller.camera_state()
        for key in ("yaw", "pitch", "distance", "near", "far", "fov_deg", "aspect"):
            self.assertTrue(math.isfinite(after[key]), "camera %s is not finite: %r" % (key, after[key]))
        for key in ("target", "up", "eye"):
            self.assertTrue(all(math.isfinite(v) for v in after[key]), "camera %s holds a non-finite value" % key)
        ok, _name, moved, _ms, err = run_line(self.controller, CAMERA_RECOVERY_LINE)
        self.assertTrue(ok, "a legal move was refused after the refusals: %s" % err)
        self.assertNotAlmostEqual(
            moved["camera"]["yaw"], before["yaw"], places=6, msg="the camera stopped steering"
        )
        self.assertEqual(
            len(render_device._CACHE),
            self.devices_at_start,
            "refusing a camera argument created a wgpu device",
        )

    def test_a_machine_without_an_adapter_refuses_the_frame_in_one_line(self):
        """Constraint 2 with contract 10.17: the device appears at the frame request.

        ``get_device`` is the single availability entry point, so replacing it with a
        refuser is the only honest way to ask what a machine with no adapter answers.
        The reply must be one line naming the cause, the session must still hold no
        renderer and no device, and nothing may be written: a refusal is a reply, and
        the process keeps serving, which is what the wire class proves for the refusals
        that need no patch at all.
        """

        def refuse():
            raise RuntimeError("no adapter enumerated on this machine")

        target = os.path.join(harness.cache_dir("cli_empty_session"), "no_adapter.png").replace("\\", "/")
        original = render_device.get_device
        render_device.get_device = refuse
        controller = controller_module.HeadlessController()
        devices_before = len(render_device._CACHE)
        try:
            ok, _name, _data, _ms, err = run_line(controller, "render 1280 800")
            self.assertFalse(ok, "render claimed a frame on a machine with no device")
            self.assertIn("no wgpu device", err, err)
            self.assertIn("RuntimeError", err, "the refusal must name the cause: %s" % err)
            self.assertNotIn("Traceback", err, err)
            self.assertNotIn("\n", err.strip(), "the refusal is not one line: %r" % err)
            self.assertEqual(
                len(render_device._CACHE),
                devices_before,
                "the refusal reached the device helper and kept the device",
            )
            # The facade method the viewport tab calls is not a REPL verb, so it is
            # asked directly: it must raise the same one line refusal, and the REPL
            # turns that into ok false with no traceback on stderr.
            with self.assertRaises(protocol.CommandError) as caught:
                controller.render_to_target(1280, 800, target)
            message = str(caught.exception)
            self.assertIn("no wgpu device", message, message)
            self.assertNotIn("\n", message.strip(), "the facade refusal is not one line: %r" % message)
            self.assertFalse(os.path.exists(target), "a refused frame wrote its png anyway")
            self.assertIsNone(controller.renderer, "a refusal built a renderer")
        finally:
            render_device.get_device = original

    def test_a_frame_asked_while_a_decode_runs_still_refuses(self):
        """The one frame refusal that survives: nothing to show *and* a decode in flight.

        Deterministic by construction: the reader is held on a gate instead of racing a
        real parse, so the reply is measured against a decode that is provably still
        running and has produced no resource.
        """
        controller = controller_module.HeadlessController()
        entered = threading.Event()
        release = threading.Event()

        class _BlockedLoader(object):
            def load(self, path):
                entered.set()
                if not release.wait(20.0):
                    raise RuntimeError("the test never released the loader")
                raise RuntimeError("the released loader still refuses to produce a resource")

        controller._resource_loader = lambda: (_BlockedLoader(), "blocked")
        devices_before = len(render_device._CACHE)
        try:
            ok, _name, data, _ms, err = run_line(controller, "load_async %s" % synthetic())
            self.assertTrue(ok, err)
            self.assertTrue(data.get("pending"), "load_async must report a pending decode")
            self.assertTrue(entered.wait(10.0), "the background decode never started")
            ok, _name, _data, _ms, err = run_line(controller, "render 64 64")
            self.assertFalse(ok, "the frame verb drew while its first decode was running")
            self.assertIn("still running", err, err)
            self.assertIn("run 'wait' first", err, err)
            self.assertNotIn(NO_ASSET, err, "the in-flight refusal must stay distinct: %s" % err)
            ok, _name, _data, _ms, err = run_line(controller, "info")
            self.assertFalse(ok, "a data verb answered during an in-flight decode")
            self.assertIn("still running", err, err)
            self.assertIsNone(controller.renderer, "a refused frame built a renderer")
            self.assertEqual(len(render_device._CACHE), devices_before, "a refused frame built a device")
        finally:
            release.set()
            record = getattr(controller, "_async", None)
            thread = record["thread"] if isinstance(record, dict) else None
            if isinstance(thread, threading.Thread):
                thread.join(20.0)

    def test_a_finished_async_load_is_adopted_without_a_wait(self):
        """Section 6: ``load_async`` returns at once and readiness is reported by ``info``.

        The decode ran, the record said ready, and the session still held no resource: only
        ``wait`` installed one, so every data verb refused a session that already had its asset
        parsed, and a caller who followed the grammar line -- ``load_async``, then ``info`` --
        was told to run ``load <path>`` for a file that was already read.  The thread is joined
        first so the claim is about adoption, not about timing.
        """
        controller = controller_module.HeadlessController()
        devices_before = len(render_device._CACHE)
        ok, _name, data, _ms, err = run_line(controller, "load_async %s" % synthetic())
        self.assertTrue(ok, err)
        self.assertTrue(data.get("pending"), "load_async answered as though it had loaded: %s" % data)
        record = controller._async
        self.assertIsInstance(record, dict, "load_async left no record to adopt from")
        record["thread"].join(30.0)
        self.assertFalse(record["thread"].is_alive(), "the background decode never finished")
        ok, _name, info, _ms, err = run_line(controller, "info")
        self.assertTrue(ok, "info refused a session whose decode had already finished: %s" % err)
        self.assertNotEqual(err, NO_ASSET, "the finished load was never installed: %s" % err)
        self.assertEqual(info["nodes"], 5, "the adopted asset is not the one that was requested: %s" % info)
        self.assertIsNotNone(controller.resource, "the reply was built without a resource")
        self.assertIsNone(controller._async, "the adopted record lingered as though it were still in flight")
        ok, _name, idle, _ms, err = run_line(controller, "wait")
        self.assertTrue(ok, "wait refused after the load was adopted: %s" % err)
        self.assertFalse(idle["pending"], "wait still thinks a load is running")
        self.assertTrue(idle["ready"], "wait cannot see the asset the session is holding")
        ok, _name, described, _ms, err = run_line(controller, "describe 0")
        self.assertTrue(ok, "a data verb still refused the adopted session: %s" % err)
        self.assertEqual(described["node"], 0, described)
        self.assertIsNone(controller.renderer, "adoption built a renderer, which constraint 2 forbids")
        self.assertEqual(
            len(render_device._CACHE),
            devices_before,
            "adopting a finished decode created a wgpu device",
        )

    def test_a_failed_async_load_names_its_reason(self):
        """A decode that produced nothing says what it produced, and stops being pending.

        A loader that returned ``None`` was recorded as a failure with no text at all, so
        ``wait`` answered the fixed prefix and nothing after it, and the record stayed on the
        session as the only trace of why.  Both shapes are named here: the silent loader and
        the one that raised across two lines.
        """
        for label, loader, wanted in (
            ("silent", lambda: (_SilentLoader(), "silent"), "no resource"),
            ("loud", lambda: (_BoomLoader(), "loud"), "truncated"),
        ):
            controller = controller_module.HeadlessController()
            controller._resource_loader = loader
            ok, _name, _data, _ms, err = run_line(controller, "load_async %s" % synthetic())
            self.assertTrue(ok, "%s: %s" % (label, err))
            record = controller._async
            self.assertIsInstance(record, dict, "%s left no record" % label)
            record["thread"].join(20.0)
            self.assertFalse(record["thread"].is_alive(), "%s: the decode never stopped" % label)
            ok, _name, _data, _ms, err = run_line(controller, "wait")
            self.assertFalse(ok, "%s: a load with no resource reported success" % label)
            self.assertNotEqual(
                err.strip(), "async load failed:",
                "%s: the failure had no reason, only the prefix" % label,
            )
            self.assertIn(wanted, err, "%s: the reason does not name the cause: %s" % (label, err))
            self.assertNotIn("\n", err.strip(), "%s: the refusal is not one line: %r" % (label, err))
            self.assertIsNone(controller.resource, "%s: a failed load installed a resource" % label)
            self.assertIsNone(controller._async, "%s: the session still holds the failed record" % label)
            ok, _name, stats, _ms, err = run_line(controller, "stats")
            self.assertTrue(ok, err)
            self.assertIsNone(stats["pending_load"], "%s: stats still reports the dead load" % label)
            self.assertEqual(stats["errors"], 1, "%s: one failed command cost %d errors"
                             % (label, stats["errors"]))

    def test_one_refusal_costs_exactly_one_error(self):
        """``stats.errors`` counts refused commands, so one command cannot be two errors.

        ``load`` and ``wait`` bumped the counter and then raised, and ``run_line`` bumped it
        again for the same reply, so a session that failed to read a file reported two errors
        for it while a bad node index reported one.  The number is what the acceptance run
        quotes, so it has to mean one thing.
        """
        controller = controller_module.HeadlessController()
        before = self._error_count(controller)
        for line in ("load C:/no/such/file.atree", "info", "camera fit", "pick 0"):
            ok, _name, _data, _ms, err = run_line(controller, line)
            self.assertFalse(ok, "%s was answered ok: %s" % (line, err))
            after = self._error_count(controller)
            self.assertEqual(
                after - before,
                1,
                "%s charged %d errors for one refusal (%s)" % (line, after - before, err),
            )
            before = after
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(repl.preload(controller, "C:/no/such/file.atree"), "the --load door claimed success")
        after = self._error_count(controller)
        self.assertEqual(
            after - before,
            1,
            "the --load door, which calls load straight, charged the failure twice",
        )

    @staticmethod
    def _error_count(controller) -> int:
        """The published refusal tally, read through the command door rather than a field."""
        ok, _name, data, _ms, err = run_line(controller, "stats")
        if not ok:
            raise harness.HarnessError("stats refused an empty session: %s" % err)
        return int(data["errors"])

    def test_the_data_verbs_keep_the_exact_refusal(self):
        for line in DATA_LINES:
            ok, _name, _data, _ms, err = run_line(self.controller, line)
            self.assertFalse(ok, "%s answered ok, but nothing is loaded" % line)
            self.assertEqual(err, NO_ASSET, "%s changed the honest refusal text" % line)
        self.assertEqual(
            sorted({line.split()[0] for line in DATA_LINES}),
            sorted(self.controller.REQUIRES_ASSET),
            "DATA_LINES and HeadlessController.REQUIRES_ASSET drifted apart, so a verb "
            "left the asset gate without this suite noticing",
        )

    def test_the_refusals_built_neither_a_renderer_nor_a_device(self):
        self.assertIsNone(
            self.controller.renderer,
            "an asset-free session that was only refused created a renderer",
        )
        self.assertEqual(
            len(render_device._CACHE),
            self.devices_at_start,
            "refusing commands created a wgpu device, which constraint 2 forbids",
        )

    def test_the_gradient_constants_are_the_contract_colors(self):
        self.assertEqual(tuple(harness.BACKGROUND_TOP), SKY_TOP, "harness drifted from contract 4")
        self.assertEqual(tuple(harness.BACKGROUND_BOTTOM), GROUND_BOTTOM, "harness drifted from contract 4")
        self.assertEqual(
            harness.GRADIENT_LSB_TOLERANCE,
            2,
            "the render suite derives its gradient with a 2 LSB tolerance, so the CLI must share it",
        )

    def test_the_state_verbs_answer_an_empty_session(self):
        for line in STATE_LINES:
            ok, _name, _data, _ms, err = run_line(self.controller, line)
            self.assertTrue(ok, "%s refused an empty session: %s" % (line, err))


class EmptySessionFrameTest(_EmptySessionCase):
    """The frame an empty session answers with, measured down to the pixel column."""

    CONTEXT = "the empty session frame record"

    def test_the_frame_verbs_are_answered_by_the_controller(self):
        frame = self.session["frame"]
        self.assertEqual(frame["width"], STARTUP_WIDTH, "requirement 1 asks for a 1280 wide window")
        self.assertEqual(frame["height"], STARTUP_HEIGHT, "requirement 1 asks for an 800 tall window")
        self.assertEqual(frame["items"], 0, "an empty session has an empty draw list")
        self.assertIsNone(frame["asset"], "the frame must state that nothing is loaded")
        self.assertGreater(frame["ms"], 0.0, "the frame does not report the time it took")

    def test_the_reply_reports_the_real_renderer(self):
        frame = self.session["frame"]
        self.assertEqual(frame["backend"], "wgpu", "the CLI half of 10.20 runs on the real renderer")
        self.assertEqual(frame["renderer"], "ViewerRenderer", "a stub renderer proves nothing")
        self.assertIsNotNone(self.session["controller"].renderer, "the first frame never built a renderer")
        self.assertGreater(self.session["controller"].last_frame_ms(), 0.0, "last_frame_ms lost the frame")
        pixels = frame["pixels"]
        self.assertEqual(pixels["source"], "renderer", "the pixels did not come from the draw")
        self.assertEqual(pixels["format"], "%dx%dx4" % (STARTUP_WIDTH, STARTUP_HEIGHT), "wrong readback shape")
        self.assertEqual(pixels["width"], STARTUP_WIDTH)
        self.assertEqual(pixels["height"], STARTUP_HEIGHT)

    def test_the_empty_frame_measures_nothing_drawn(self):
        pixels = self.session["frame"]["pixels"]
        harness.assert_undrawn(pixels, "the empty session frame")
        self.assertEqual(pixels["coverage"], 0.0, "an empty draw list covers no pixel")
        self.assertEqual(pixels["background_rows"], STARTUP_HEIGHT, "some row is not background")
        self.assertLessEqual(
            pixels["max_background_deviation"],
            DITHER_DEVIATION,
            "a background row left the gradient by more than the contract 10.40 dither step",
        )
        self.assertEqual(pixels["foreground_histogram"], {}, "there is a foreground to count")
        self.assertEqual(
            pixels["foreground_signature"],
            EMPTY_FOREGROUND,
            "the foreground hash of an empty draw list must be the hash of nothing",
        )

    def test_the_reply_carries_the_renderers_own_substitution_list(self):
        """The notes already existed inside the renderer; the reply is where a reader looks.

        A frame assembled from a placeholder is the one thing this viewer may not display
        silently, so the lanes a real renderer reports have to arrive in the reply with the
        same contents -- not a copy taken at a different moment, and not an empty block that
        reads as "nothing fell back" when the renderer never answered at all.
        """
        frame = self.session["frame"]
        notes = frame["renderer_notes"]
        self.assertIsInstance(notes, dict, frame["renderer_notes"])
        self.assertEqual(
            sorted(notes),
            ["arp", "frame", "material", "overlay", "runtime", "voxel_compute"],
            "the reply lost a lane the renderer reports",
        )
        for lane, lines in sorted(notes.items()):
            # A lane is a list or ``None``, and the two answers mean different things
            # (contract 10.72): ``[]`` is the lane answering for itself and finding
            # nothing to substitute, ``None`` is the lane not existing yet.  An empty
            # session has neither a compute raster nor an overlay, because nothing was
            # drawn that would have created one, and reporting ``[]`` there would claim a
            # measurement nobody made.  ``arp`` joins them from SPEC.md 7.1 on the same
            # rule: the side pipeline reports only for a session that was actually asked
            # to switch it on, so an untouched session must not look like a converged one.
            self.assertTrue(lines is None or isinstance(lines, list),
                            "%s=%r" % (lane, lines))
            for line in lines or ():
                self.assertTrue(line.isascii(), line)
                self.assertNotIn("\n", line, line)
                self.assertEqual(line, " ".join(line.split()), line)
        renderer = self.session["controller"].renderer
        self.assertEqual(
            [lane for lane in sorted(notes) if notes[lane] is None],
            ["arp", "overlay", "voxel_compute"],
            "the sub-reporters of a session that drew no representations and lit no debug layer "
            "were reported as having answered empty",
        )
        self.assertEqual(notes["frame"], [], notes)
        self.assertEqual(notes["runtime"], [], notes)
        self.assertEqual(notes["material"], [], notes)
        live = renderer.fidelity_notes()
        self.assertEqual(sorted(live), sorted(notes), live)
        for lane in live:
            self.assertEqual(live[lane], notes[lane], lane)

    def test_a_foreground_histogram_states_its_own_cap(self):
        """Eight rows is a view of the levels, not the levels, and the reply says which.

        ``foreground_levels`` is the count the frame really has; the histogram is the top
        eight of them. Without the pair a reader of a full histogram cannot tell a scene
        with eight colours from one with eight hundred.
        """
        pixels = self.session["frame"]["pixels"]
        self.assertEqual(pixels["foreground_levels"], 0, pixels["foreground_histogram"])
        self.assertEqual(pixels["foreground_histogram_cap"], 8, pixels)
        self.assertLessEqual(len(pixels["foreground_histogram"]),
                             pixels["foreground_histogram_cap"], pixels)

    def test_the_first_frame_is_what_created_the_renderer(self):
        """Laziness, measured around the call rather than asserted from a comment."""
        self.assertIsNone(self.session["renderer_before_frame"], "the session built a renderer up front")
        self.assertIsNotNone(self.session["controller"].renderer, "the frame left the renderer unset")

    def test_the_png_is_the_gradient_row_by_row(self):
        """Real pixels: endpoints within the render suite's LSB tolerance, monotonic between."""
        array = self.session["array"]
        self.assertEqual(array.shape[0], STARTUP_HEIGHT, "the png is not 800 rows tall")
        self.assertEqual(array.shape[1], STARTUP_WIDTH, "the png is not 1280 columns wide")
        cam = self.session["frame"]["pixels"]
        measured = harness.assert_frame_gradient(
            array, "the empty session PNG", view=cam["view"], proj=cam["proj"]
        )
        self.assertLessEqual(measured["worst_lsb"], harness.GRADIENT_LSB_TOLERANCE)
        self.assertLessEqual(
            endpoint_delta(row_median(array, 0), cam["background_top"]),
            harness.GRADIENT_LSB_TOLERANCE,
        )
        self.assertLessEqual(
            endpoint_delta(row_median(array, STARTUP_HEIGHT - 1), cam["background_bottom"]),
            harness.GRADIENT_LSB_TOLERANCE,
        )

    def test_the_reply_endpoints_match_the_png(self):
        pixels = self.session["frame"]["pixels"]
        array = self.session["array"]
        for key, row in (("top_row_rgb", 0), ("bottom_row_rgb", STARTUP_HEIGHT - 1)):
            centre = row_median(array, row)
            for index in range(3):
                self.assertLessEqual(
                    abs(int(pixels[key][index]) - int(centre[index])),
                    harness.GRADIENT_LSB_TOLERANCE,
                    "pixels.%s disagrees with the png it describes on channel %d" % (key, index),
                )
        harness.assert_background_gradient(pixels)

    def test_the_ui_door_returns_the_same_frame_as_the_verb(self):
        """No divergence: the facade the viewport tab calls is this method, not a second path."""
        facade = self.session["facade"]
        self.assertEqual(facade["width"], STARTUP_WIDTH)
        self.assertEqual(facade["height"], STARTUP_HEIGHT)
        self.assertEqual(facade["items"], 0, "the UI door drew something with nothing loaded")
        self.assertIsNone(facade["asset"], "the UI door did not say the session is empty")
        self.assertFalse(facade["attached"], "a facade call without a view must not attach a target")
        self.assertEqual(facade["draws"], 1, "the UI door drew more than once")
        harness.assert_undrawn(facade["pixels"], "render_to_target on an empty session")
        harness.assert_frames_match(
            self.session["frame"]["pixels"], facade["pixels"], "the UI door versus the render verb"
        )
        source = source_of("render_to_target")
        self.assertIn("self.require_frame_session()", source, "the UI door lost its empty-session guard")
        self.assertIn("self.render(", source, "the UI door no longer draws through the render verb")
        self.assertNotIn("require_resource()", source, "the UI door asked for a resource again")

    def test_the_empty_frame_repeats_exactly(self):
        first = self.session["frame"]
        again = self.session["repeated"]
        harness.assert_frames_match(first["pixels"], again["pixels"], "two empty frames")
        self.assertEqual(first["items"], again["items"])
        self.assertIsNone(again["asset"])
        for key, mkey in (("top_row_rgb", "background_top"), ("bottom_row_rgb", "background_bottom")):
            self.assertLessEqual(
                endpoint_delta(again["pixels"][key], again["pixels"][mkey]),
                harness.GRADIENT_LSB_TOLERANCE,
                "the repeated frame moved pixels.%s off the contract gradient" % key,
            )


class _NoteBearingCache(object):
    """A geometry cache whose every upload reports notes, so the trim has something to cut.

    The count is the subject: the bound itself is under it and the bound plus three is over,
    and the reply has to distinguish those two states instead of just getting shorter.
    """

    def __init__(self, count: int) -> None:
        self.count = count
        self.uploads = 0

    def upload(self, geometry, transform, unit="voxel"):
        self.uploads += 1
        return _GpuGeometry(self.count)


class _GpuGeometry(object):
    def __init__(self, count: int) -> None:
        self.notes = ["the representation was rewritten %d times" % i for i in range(count)]
        self.vertex_count = 8
        self.index_count = 36


class _UntimedRenderer(object):
    """A renderer that draws, times nothing, and reports no substitution lanes.

    Contract 9.5 is the whole subject: a value nobody measured may not arrive as ``0.0``, and
    a reporter that does not exist may not arrive as an empty answer either.  ``None`` is the
    only reply that says "this renderer cannot tell you", and both of those cases have to stay
    distinguishable from the honest zero a measured frame produces.
    """

    def __init__(self, note_count: int = 0) -> None:
        self.geometry_cache = _NoteBearingCache(note_count)
        self.drawn: list = []
        self.camera = None

    def set_camera(self, view, proj, eye):
        self.camera = (view, proj, eye)

    def resize(self, width, height):
        self.size = (int(width), int(height))

    def set_items(self, items):
        self.drawn.append(list(items))

    def render(self):
        return None


class FrameReplyDisclosureTest(unittest.TestCase):
    """What a frame says about itself when a stage answered nothing, or answered too much."""

    def _render_with(self, note_count: int) -> dict:
        controller = controller_module.HeadlessController()
        self.addCleanup(self._dispose, controller)
        renderer = _UntimedRenderer(note_count)
        controller.renderer = renderer
        # The notes a frame reports come out of the uploads, and an empty session uploads
        # nothing, so the draw list is stated rather than loaded: this is the shape of a
        # frame that drew one representation whose upload had something to say.
        controller.render_items = lambda: [{
            "geometry": object(), "transform": None, "node": 0, "representation_index": 7,
        }]
        reply = controller.render(8, 8, pixel_evidence=False)
        self.assertEqual(renderer.geometry_cache.uploads, 1, reply)
        return reply

    @staticmethod
    def _dispose(controller) -> None:
        dispose = getattr(controller, "dispose", None)
        if callable(dispose):
            dispose()

    def test_an_unmeasured_gpu_stage_stays_unmeasured_in_the_reply(self):
        reply = self._render_with(0)
        # The two clocks, both unmeasured here.  ``gpu_ms`` used to sit in this reply and it
        # carried the CPU number: the milliseconds around the encode and the submit call.  The
        # pair is now ``cpu_ms`` for that same measurement and ``gpu_wait_ms`` for the device
        # side one, and a renderer that times neither has to leave both ``None``.
        self.assertIsNone(reply["cpu_ms"], reply)
        self.assertIsNone(reply["gpu_wait_ms"], reply)
        # And the old name stays retired rather than quietly redefined: a reader of a reply who
        # finds ``gpu_ms`` would read it as the GPU's own number again.
        self.assertNotIn("gpu_ms", reply, sorted(reply))
        # The wall clock the session measured itself is still a number, so the reply is not
        # simply all-None: only the stage nobody timed is missing.
        self.assertIsInstance(reply["ms"], float)
        self.assertGreater(reply["ms"], 0.0, reply["ms"])

    def test_a_renderer_that_reports_nothing_is_absent_not_empty(self):
        reply = self._render_with(0)
        self.assertIsNone(reply["renderer_notes"], reply)

    def test_a_trimmed_note_list_says_how_much_it_trimmed(self):
        kept = controller_module.GEOMETRY_NOTES_IN_REPLY
        under = self._render_with(kept)["geometry_notes"]
        self.assertEqual(len(under), kept, under)
        self.assertNotIn("not shown in this reply", " ".join(under), under)
        over = self._render_with(kept + 3)["geometry_notes"]
        self.assertEqual(len(over), kept + 1, over)
        self.assertEqual(over[-1],
                         "3 further geometry note(s) not shown in this reply", over)


_WIRE: dict = {}


def _wire_session() -> dict:
    """One run of the empty-session conversation across the real process boundary.

    Memoised, and paid for by ``EmptySessionWireTest.setUpClass`` alone: no case measures the
    child, so CONTRACT.md 10.8 bills it to the class that reads its replies.  It used to ride on
    the module-scope warm thread, which is also why the frame class reported its failures.  The
    same lines go to the same child in the same order, so every reply a case reads below is the
    reply it read before this moved; only the moment it was paid for changed.  A failure inside
    the child conversation surfaces in the class that asks for it.
    """
    if _WIRE:
        return _WIRE
    directory = harness.cache_dir("cli_empty_session")
    png_a = os.path.join(directory, "wire_empty_a.png").replace("\\", "/")
    png_b = os.path.join(directory, "wire_empty_b.png").replace("\\", "/")
    png_c = os.path.join(directory, "wire_geometry.png").replace("\\", "/")
    lines = (
        ["ping"]
        + list(STATE_LINES)
        + list(CAMERA_LINES)
        + list(POISON_CAMERA_LINES)
        + [CAMERA_RECOVERY_LINE]
        + ["camera fit"]
        + list(DATA_LINES)
        + [
            "render %d %d %s" % (STARTUP_WIDTH, STARTUP_HEIGHT, png_a),
            "render %d %d %s" % (STARTUP_WIDTH, STARTUP_HEIGHT, png_b),
            "load %s" % synthetic(),
            "select 0",
            # Ruling 10.42: the selection alone leaves the frame empty, so the geometry
            # claim below has to ask for the node by name.
            "node draw 0",
            "render 96 64 %s" % png_c,
            "info",
            "nodes 2",
            "stats",
            "quit",
        ]
    )
    replies, code, stderr = harness.run_cli(lines, timeout=90.0)
    pairs = list(zip(lines, replies))
    answered: dict = {}
    for line, reply in pairs:
        answered.setdefault(reply["cmd"], []).append((line, reply))
    _WIRE.update(
        {
            "png_a": png_a,
            "png_b": png_b,
            "png_c": png_c,
            "lines": lines,
            "replies": replies,
            "code": code,
            "stderr": stderr,
            "pairs": pairs,
            "answered": answered,
        }
    )
    return _WIRE


class EmptySessionWireTest(unittest.TestCase):
    """The same answers across the real process boundary, as JSON lines."""

    @classmethod
    def setUpClass(cls):
        require_adapter("the empty session REPL session")
        session = _wire_session()
        cls.png_a = session["png_a"]
        cls.png_b = session["png_b"]
        cls.png_c = session["png_c"]
        cls.lines = session["lines"]
        cls.replies = session["replies"]
        cls.code = session["code"]
        cls.stderr = session["stderr"]
        cls.pairs = session["pairs"]
        cls.answered = session["answered"]

    def frames(self):
        return [reply["data"] for _line, reply in self.answered["render"] if reply["ok"]]

    def reply_for(self, line: str) -> dict:
        for candidate, reply in self.answered.get(line.split()[0], []):
            if candidate == line:
                return reply
        raise harness.HarnessError("the REPL never answered %r, answered verbs: %s" % (line, sorted(self.answered)))

    def last_reply_for(self, verb: str) -> dict:
        """The newest answer for a verb, because the session sends ``stats`` twice."""
        answers = [reply for _candidate, reply in self.answered.get(verb, [])]
        if not answers:
            raise harness.HarnessError("the REPL never answered %r" % verb)
        return answers[-1]

    def latest_reply_line(self, line: str) -> dict:
        """The newest reply to this exact input line.

        ``info`` and ``nodes 2`` are sent twice on purpose: once while the session is
        empty, where they must refuse, and once after the load, where they must answer.
        """
        matches = [reply for candidate, reply in self.pairs if candidate == line]
        if not matches:
            raise harness.HarnessError("the REPL never answered %r" % line)
        return matches[-1]

    def test_the_wire_answers_state_verbs_and_keeps_the_envelope(self):
        """One ASCII JSON object per line, and no state verb needs an asset.

        This is the claim ``EnvelopeTest.test_state_only_commands_work_without_an_asset``
        and ``EnvelopeTest.test_replies_are_single_line_json`` used to buy with two extra
        child processes.  It is measured here against the twenty nine replies this session
        already pays for, so the wire format is proven on refusals and on frames and not
        only on the ok path.  ``harness.CliProcess`` already rejects a reply that is
        missing an envelope key or whose ``ok`` and ``err`` disagree; what is added here is
        the key set, the timing field and the ASCII rule.
        """
        for line in STATE_LINES:
            reply = self.reply_for(line)
            self.assertTrue(reply["ok"], "%s refused an empty session over the wire: %s" % (line, reply["err"]))
        self.assertEqual(
            data_of(self.reply_for("tab new viewport extra"), "tabs")[-1]["title"],
            "extra",
            "the dock command did not add the tab it was asked for",
        )
        self.assertFalse(
            data_of(self.reply_for("tab hide 0"), "tabs")[0]["visible"],
            "tab hide 0 answered ok without hiding anything",
        )
        self.assertTrue(
            data_of(self.reply_for("tab show 0"), "tabs")[0]["visible"],
            "tab show 0 answered ok without showing the tab again",
        )
        self.assertEqual(data_of(self.reply_for("layout grid"), "layout"), "grid", "layout grid did not take")
        self.assertEqual(data_of(self.latest_reply_line("info"), "backend"), "core", "the loaded session lost its reader")
        self.assertEqual(data_of(self.latest_reply_line("nodes 2"), "shown"), 2, "nodes 2 did not honour its limit")
        self.assertEqual(len(self.replies), len(self.lines), "a command went unanswered")
        for reply in self.replies:
            self.assertEqual(
                set(reply), set(protocol.ENVELOPE_KEYS), "a reply line lost the envelope: %s" % sorted(reply)
            )
            self.assertGreaterEqual(reply["ms"], 0.0, "a reply line carries no timing")
            self.assertTrue(json.dumps(reply, sort_keys=True).isascii(), "a reply line is not ASCII JSON")

    def test_the_conversation_survived_its_own_refusals(self):
        self.assertEqual(len(self.replies), len(self.lines), "a command went unanswered")
        self.assertEqual(self.stderr, "", "the REPL wrote to stderr: %s" % self.stderr[:400])
        self.assertNotIn("Traceback", self.stderr, "a refusal reached the user as a traceback")
        self.assertEqual(self.code, 1, "a session that contains a refusal must exit 1")

    def test_the_wire_refuses_data_verbs_and_answers_frame_verbs(self):
        for line in DATA_LINES:
            reply = self.reply_for(line)
            self.assertFalse(reply["ok"], "%s answered ok over the wire" % line)
            self.assertEqual(reply["err"], NO_ASSET, "%s changed the refusal over the wire" % line)
        # Ruling 10.39 on the wire: the moves answer, the framing verb alone refuses, and it
        # refuses for the reason the ruling states rather than with the data verb line.
        for line in CAMERA_LINES:
            reply = self.reply_for(line)
            self.assertTrue(reply["ok"], "%s refused an empty session over the wire: %s" % (line, reply["err"]))
        fit = self.reply_for("camera fit")
        self.assertFalse(fit["ok"], "camera fit framed an asset that was never loaded")
        self.assertEqual(fit["err"], FIT_REFUSAL, "the framing refusal changed over the wire: %s" % fit["err"])
        frames = self.frames()
        self.assertEqual(len(frames), 3, "the REPL answered a different number of frames than it was sent")
        for index in (0, 1):
            frame = frames[index]
            self.assertEqual(frame["width"], STARTUP_WIDTH, "requirement 1's width is missing from the wire reply")
            self.assertEqual(frame["height"], STARTUP_HEIGHT, "requirement 1's height is missing from the wire reply")
            self.assertEqual(frame["items"], 0, "the wire frame drew something with nothing loaded")
            self.assertIsNone(frame["asset"], "the wire reply did not say the session is empty")
            self.assertEqual(frame["renderer"], "ViewerRenderer")
            harness.assert_undrawn(frame["pixels"], "the wire frame")

    def test_the_wire_refuses_a_non_finite_camera_argument_and_still_steers(self):
        """Ruling 10.76 across the process boundary, on a session with nothing loaded.

        A reply existing is already half the claim: every line of this conversation is decoded
        by ``harness.strict_reply_loads``, so a single ``NaN`` anywhere in the transcript ends
        the run rather than passing quietly.  What is pinned here is the other half -- the
        refusal names the rule, it touches no state, and the camera steers afterwards.
        """
        before = data_of(self.reply_for(CAMERA_LINES[-1]), "camera")
        for line in POISON_CAMERA_LINES:
            reply = self.reply_for(line)
            self.assertFalse(reply["ok"], "%s was accepted over the wire" % line)
            self.assertIn("finite", reply["err"], "%s refused without naming the rule: %s" % (line, reply["err"]))
            self.assertEqual(set(reply), set(protocol.ENVELOPE_KEYS), "%s lost the envelope" % line)
            self.assertTrue(json.dumps(reply, sort_keys=True).isascii(), "%s wrote a non-ASCII reply" % line)
        moved = data_of(self.reply_for(CAMERA_RECOVERY_LINE), "camera")
        # ``camera orbit 12 -6`` reported revision 4 and the one legal move after eight
        # refusals reports 5, so the refusals between them did nothing at all -- which is the
        # half of ruling 10.76 that a refusal has to be: no state, no count, no poison.
        self.assertEqual(
            moved["revision"],
            before["revision"] + 1,
            "a refused argument counted as a camera move: %r then %r" % (before, moved),
        )
        self.assertNotAlmostEqual(moved["yaw"], before["yaw"], places=4, msg="the camera stopped steering")
        self.assertNotAlmostEqual(moved["pitch"], before["pitch"], places=4, msg="the camera stopped steering")
        for key in ("yaw", "pitch", "distance", "fov_deg", "near", "far", "aspect"):
            self.assertTrue(math.isfinite(moved[key]), "camera %s is not finite: %r" % (key, moved[key]))
        self.assertTrue(all(math.isfinite(v) for v in moved["eye"]), "camera eye holds a non-finite value")

    def test_the_wire_png_is_the_gradient(self):
        self.assertTrue(os.path.isfile(self.png_a), "the wire render wrote no png")
        self.assertTrue(os.path.isfile(self.png_b), "the repeated wire render wrote no png")
        measured = harness.assert_frame_gradient(
            harness.load_png(self.png_a), "the wire png",
            view=self.frames()[0]["pixels"]["view"], proj=self.frames()[0]["pixels"]["proj"],
        )
        self.assertLessEqual(measured["worst_lsb"], harness.GRADIENT_LSB_TOLERANCE)
        frames = self.frames()
        harness.assert_frames_match(
            frames[0]["pixels"], frames[1]["pixels"], "two wire frames of an empty session"
        )

    def test_the_same_session_draws_geometry_after_an_asset_arrives(self):
        """One renderer serves the empty state and the loaded one, so an empty frame
        never leaves a destroyed target behind for a submitted command to reference."""
        frames = self.frames()
        geometry = frames[2]
        self.assertEqual(geometry["width"], 96)
        self.assertEqual(geometry["height"], 64)
        self.assertGreater(geometry["items"], 0, "the selection drew nothing after the load")
        self.assertIsNotNone(geometry["asset"], "the frame record lost the asset it drew")
        harness.assert_geometry_drawn(geometry["pixels"], 0.001, "the frame after the load")
        harness.assert_background_gradient(geometry["pixels"])
        self.assertNotEqual(
            frames[0]["pixels"]["signature"], geometry["pixels"]["signature"], "loading changed no pixel"
        )
        stats = self.last_reply_for("stats")["data"]
        self.assertEqual(int(stats["renders"]), 3, "the session miscounted the frames it drew")
        # One error per refused line: the data verbs, ``camera fit`` with its own reason, and
        # the non-finite arguments ruling 10.76 refuses.  The legal move that follows them is
        # not an error, so it is in none of these three counts.
        refused = len(DATA_LINES) + 1 + len(POISON_CAMERA_LINES)
        self.assertEqual(
            int(stats["errors"]),
            refused,
            "stats.errors is not one per refused line: %d refused, %d counted" % (refused, int(stats["errors"])),
        )
        self.assertEqual(int(stats["loads"]), 1, "the wire session miscounted loads")
