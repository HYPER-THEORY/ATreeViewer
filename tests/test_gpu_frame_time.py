"""Does :mod:`tools.gpu_frame_time` actually measure GPU time? (FULL tier only).

This suite tests the INSTRUMENT, never the product's frame budget. The 5 ms ceiling the
owner stated is checked by ``tools/gpu_frame_time.py`` at its exit code, and deliberately
not here: a unit test that asserted it would go red on a slower GPU, on a machine whose
driver does not advertise ``timestamp-query``, or under a remote desktop session, and a red
suite that means "this machine is slower" is worse than no suite.

What is asserted instead:

1. the probe reads real wgpu timestamp queries and returns a positive frame span;
2. the measurement is monotone in work -- an empty frame is cheaper than a frame that
   holds every leaf node, and a handful of nodes sits between them. Each rung holds its
   set ``AMPLIFY`` times so that a light asset cannot pass by being on the fixed
   submission floor at both ends;
3. repeated frames of one state land inside a stated spread, so a median is worth quoting;
4. per pass spans never exceed the frame span that contains them;
5. bracketing a frame with timestamps does not move a single pixel, which is the promise
   that this instrument is a measurement and not a render change;
6. the asset's ``.T3D`` materials reach the right TABLE ROWS. The container stores material
   names only and the ``.T3D`` files carry different names of their own, so nothing matches
   by name and alphabetical order pairs bark with the leaf row. The role heuristic is what
   the owner verified by eye, and a test is the only place that verdict can be pinned;
7. a frame that got no textures is REFUSED (exit 5) rather than reported, and a frame that
   got them but was drawn under a non-colour channel is not sold as an acceptance picture;
8. the two swept voxel levers refuse a misspelling at the option parser (exit 1) instead of
   running one picture four times under four labels, and they are validated against the lists
   the render layer owns rather than a copy this file could outlive;
9. every cell carries the evidence that it drew what its row claims -- the tokens the CLI
   accepted, the tokens the renderer reports it used, the node and voxel counts behind the
   frame, and a picture grading of the frame itself -- and a cell that lacks any of it is
   reported invalid and cannot pass, which is exit 6 rather than a renumbered exit 3;
10. an ``arp`` row is judged on the pipeline its frames actually ran: at least one timed frame has
    to carry the ``atree-arp-frame`` encoder for ``arp=on``, and none may carry it for ``arp=off``;
    an ``arp=on`` picture that is byte-identical to its ``arp=off`` twin at the same size is void
    as well, with a sentence of its own so a reader can tell "ARP did not run" from "ARP ran and
    changed nothing". Both halves are needed: ``tools/gpu_frame_time_baseline.json`` recorded six
    ``arp=on`` cells whose every frame held ``atree-frame``, whose PNGs hashed equal to the off
    cells', and whose session flag still answered ``enabled``. The per-frame label sets ride in the
    cell JSON, so the claim can be re-checked after the run and not only during it;
11. an arm that has no lever gets one row, not a fake sweep;
13. ``--acceptance`` is the owner's four-cell grid -- ``mesh`` and ``voxel0`` at 1280x720 and
    1920x1080 over tier D's 146 leaf placements, ARP off, ``hardware`` backend, ``voxel`` granularity,
    materials bound, one pass of the set -- and a cell passes it only by clearing every rule of
    :func:`cell_defects` PLUS the strict lane of :func:`acceptance_strict_defects`. That lane refuses
    a draw set that was never audited, an arm label the drawn rows do not support, a ``voxel0`` row
    that is not the stored finest voxel level, a ``gpu_ms`` that came from the fallback encoder
    rather than the frame's own bracket, a frame whose submission is wider than the span reported, a
    readback of almost no distinct colours, and any pinned axis the caller tried to contradict on the
    command line. ``PASS`` is the only state that answers the criteria; ``INVALID`` and ``MISSING``
    leave by ``EXIT_INVALID_CELLS``;
12. the instrument cannot be held by its own readback. ``resolve_query_set`` of a timestamp slot whose
    write lives in a LATER submission does not lose the device and does not raise: the copy never
    lands and ``map_sync`` -- which takes no timeout -- waits forever at zero CPU. That is what froze
    five sweeps on the first frame after ``renderer.resize()``, where the ARP hi-Z pyramid resets
    itself in an ``arp-hiz-clear`` encoder closed inside the still open ``atree-arp-frame``. So the
    resolve range of a close is capped at the slots that close may legally reach, the map itself is
    bounded by ``--map-timeout``, and a frame that needs the bound is reported through the existing
    defect lane: ``map-stall`` in the millisecond columns, the query ledger under the table, and
    ``EXIT_INVALID_CELLS`` at the door. Both halves are pinned without a GPU by ``QueryLedgerTest``
    and ``MapBoundTest``, which drive the probe against a hand built device;
14. a record says what it was measured AT. Everything the sweep writes carries a provenance block --
    commit sha and dirty flag, frames resolved per cell, backend, granularity, node set, drawn item
    count, ARP mode, shadow state, and the two evidence thresholds -- and ``write_record`` refuses one
    that contradicts itself: a ``verdict.arp`` lane reading VOID takes its cells with it, so no arm lane
    may then state a pass/fail result, quote a median only the withdrawn cells produced, or admit it
    counted "both ARP modes". ``tools/gpu_frame_time_baseline.json`` did all three at once, and the
    suite reads that tracked file without writing a byte of it to prove it now surfaces as
    unattributable. Reading is device-free by design: ``classify_record`` labels a provenance-less file
    ``legacy``, warns when the recorded sha is not this checkout's, and refuses to certify a cell that
    timed fewer than ``MIN_CERTIFY_SAMPLES`` frames or ran while the card was at or over
    ``MAX_CERTIFY_UTILIZATION_PERCENT``. Whether the shadow map was painted inside the bracket is read
    off the renderer's own ``stats()["arp"]["stages"]["shadow"]`` counters, not guessed from the
    milliseconds. ``RecordProvenanceTest``, ``EvidenceCertificationTest``, ``ShadowEvidenceTest`` and
    ``AcceptanceEvidenceTest`` pin all of it without one timed frame.

Everything GPU-side is skipped when the tier is not ``--full`` or the device cannot be
asked for timestamps. A device without ``timestamp-query`` is a capability the instrument
needs and does not have, so that case says so out loud rather than passing on nothing.
"""

from __future__ import annotations

import importlib.util
import json
import os
import statistics
import sys
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for _entry in (HERE, os.path.join(HERE, "fixtures"), os.path.join(ROOT, "tools")):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

from tests import harness  # noqa: E402

FULL = os.environ.get("ATREEVIEWER_FULL", "") == "1"

#: Spread a median may claim on a shared desktop. The shipped tier D voxel frames move by
#: a few per cent run to run; a third is the loosest bound that still catches an
#: instrument reporting noise or zeroes.
STABILITY_TOLERANCE = 0.35

#: An empty frame has to be this much cheaper than the full one for the number to be
#: tracking drawn work rather than fixed submission overhead.
MIN_WORK_RATIO = 1.5

#: How many instances of each rung's set one timed frame holds. The lightest available
#: asset has to be amplified for the ratio above to mean anything; see the monotone test.
AMPLIFY = 8


def _load_tool():
    path = os.path.join(ROOT, "tools", "gpu_frame_time.py")
    spec = importlib.util.spec_from_file_location("gpu_frame_time", path)
    if spec is None or spec.loader is None:
        raise AssertionError("could not load %s" % path.replace("\\", "/"))
    module = importlib.util.module_from_spec(spec)
    sys.modules["gpu_frame_time"] = module
    spec.loader.exec_module(module)
    return module


def _skip_if_no_vram(exc):
    """Skip when the card is full, re-raise anything else.

    Another process holding the whole frame buffer pool is a missing capability of this
    machine right now, not a broken instrument, and a red suite that means "the GPU is
    busy" teaches nobody anything. An upload failure with any other reason still lands as
    a real error.
    """
    if "not enough memory" in str(exc).lower():
        raise unittest.SkipTest("the GPU would not take the frame's buffers: %s"
                                % " ".join(str(exc).split())[:160])
    raise exc


def _quiet_main(tool, argv):
    """Run the tool's entry point with its report captured, and hand back (code, text).

    A usage refusal prints to stderr; left attached to the terminal it looks like a failing test's
    own noise, which is the one thing a suite whose whole job is honest reporting must not do.
    """
    import contextlib
    import io

    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
        code = tool.main(argv)
    return code, buffer.getvalue()


class _ProbeCase(unittest.TestCase):
    """Shared device, controller and renderer for one class of probe assertions."""

    tool = None

    @classmethod
    def setUpClass(cls) -> None:
        if not FULL:
            raise unittest.SkipTest("GPU timing needs the full tier (ATREEVIEWER_FULL=1)")
        cls.tool = _load_tool()
        try:
            adapter, device, queue = cls.tool.timestamped_device()
        except Exception as exc:
            raise unittest.SkipTest(
                "this device cannot answer GPU timestamp queries: %s: %s"
                % (type(exc).__name__, exc))
        cls.device = device
        cls.adapter = adapter
        cls.assets = cls._pick_asset()
        if cls.assets is None:
            raise unittest.SkipTest("no .atree to time: no shipped tier and no replica writer")

    @classmethod
    def _pick_asset(cls):
        """(path, origin) -- the shipped tier D when it is checked out, else its replica."""
        try:
            if harness.has_asset("D"):
                return harness.asset_file("D"), "shipped"
        except Exception:
            pass
        try:
            return cls.tool.build_replica("D"), "replica"
        except Exception:
            return None


# -----------------------------------------------------------------------------
# the instrument on its own, with no scene at all
# -----------------------------------------------------------------------------


class ProbePlumbingTest(unittest.TestCase):
    """The probe's query accounting, which is where this instrument can silently lie."""

    def test_resolve_range_covers_only_written_queries(self) -> None:
        """An unwritten query inside a resolved range loses the wgpu device outright.

        ``resolve_query_set`` must be handed exactly the slots something stamped. This is
        not a style point: the first version of this tool resolved its whole query set and
        every measured frame died with "Parent device is lost".
        """
        tool = _load_tool()
        try:
            _adapter, device, _queue = tool.timestamped_device()
        except Exception as exc:
            raise unittest.SkipTest("no timestamp-capable device: %s" % exc)
        probe = tool.FrameProbe(device)
        self.assertEqual(probe._next, 0, "a fresh probe has written no queries")
        self.assertEqual(probe._written, 0)
        pair = probe._alloc("encoder", "atree-frame")
        self.assertIsNotNone(pair)
        second = probe._alloc("pass", "atree-voxel-raster")
        self.assertIsNotNone(second)
        # Slots are handed out in disjoint increasing pairs, so a resolve of ``_next``
        # cannot name a slot that no writer was told about.
        self.assertEqual(second[0], pair[1] + 1)
        self.assertEqual(probe._next, 4)


class _FakeBuffer(object):
    """A buffer stand-in, optionally one whose map never answers.

    ``map_sync`` on the real buffer is the call that wedged this instrument: it takes no timeout, and
    it waits on an event only the wgpu poll callback sets. ``gate`` reproduces that exactly -- the
    reader thread blocks with no CPU and no error -- while still being releasable from ``tearDown``
    so an abandoned test thread does not linger for the rest of the suite.
    """

    def __init__(self, label, size, ticks=None, block=False, gate=None, device=None):
        self.label = label
        self.size = size
        self.map_state = "unmapped"
        self.map_calls = 0
        self._device = device
        self._block = bool(block)
        self._gate = gate
        if ticks is None:
            self.payload = bytes(size)
        else:
            body = b"".join(int(v).to_bytes(8, "little") for v in ticks)
            self.payload = (body + bytes(size))[:size]

    def map_sync(self, mode):
        # The real call leaves ``map_state`` at "pending" for the whole wait, which is the only thing
        # a bystander can see about a wedge, so the stand-in says the same.
        self.map_calls += 1
        self.map_state = "pending"
        if self._device is not None:
            self._device.map_requests += 1
        if self._block:
            self._gate.wait()
        self.map_state = "mapped"

    def read_mapped(self):
        return self.payload

    def unmap(self):
        self.map_state = "unmapped"


class _FakeEncoder(object):
    """Records, in order, every timestamp question the probe asked, so a range can be read back."""

    def __init__(self, log, label=""):
        self.log = log
        self.label = label

    def _write_timestamp(self, query_set, index):
        self.log.append(("write", int(index)))

    def resolve_query_set(self, query_set, start, count, destination, offset):
        self.log.append(("resolve", int(start), int(count)))

    def copy_buffer_to_buffer(self, source, source_offset, destination,
                              destination_offset, size):
        self.log.append(("copy", int(size)))

    def begin_render_pass(self, **kwargs):
        self.log.append(("pass", str(kwargs.get("label") or "")))
        return object()

    def begin_compute_pass(self, **kwargs):
        self.log.append(("pass", str(kwargs.get("label") or "")))
        return object()

    def finish(self):
        self.log.append(("finish", self.label))
        return object()


class _FakeDevice(object):
    """Just enough of a wgpu device to drive :class:`FrameProbe` with no GPU in the room."""

    def __init__(self, tool, ticks=None, block_map=False):
        self.tool = tool
        self.features = set(str(name) for name in tool.TIMESTAMP_FEATURES)
        self.log = []
        self.buffers = {}
        self.encoders = []
        #: Map requests across EVERY buffer of this device: a probe owns its own readback, so a
        #: second probe on the same device allocates a second one and a per buffer count would read 0.
        self.map_requests = 0
        self.gate = threading.Event()
        self._ticks = ticks
        self._block = bool(block_map)

    def release(self):
        """Let any reader thread still parked in a blocked map finish and retire."""
        self.gate.set()

    def create_query_set(self, **kwargs):
        return object()

    def create_buffer(self, **kwargs):
        label = str(kwargs.get("label") or "")
        readback = label == "atree-gpu-time-read"
        buf = _FakeBuffer(label, int(kwargs.get("size") or 0),
                          ticks=self._ticks if readback else None,
                          block=readback and self._block, gate=self.gate, device=self)
        self.buffers[label] = buf
        return buf

    def create_command_encoder(self, **kwargs):
        encoder = _FakeEncoder(self.log, str(kwargs.get("label") or ""))
        self.encoders.append(encoder)
        return encoder


class _FakeRenderer(object):
    """A renderer whose one submission is a single bracketed encoder."""

    def __init__(self, device):
        self._device = device
        self.last_frame_ms = 1.0
        self.frames = 0

    def render(self):
        self.frames += 1
        encoder = self._device.create_command_encoder(label="atree-frame")
        encoder.finish()

    def stats(self):
        return {"voxel_backend": "hardware", "voxel_granularity": "voxel_brick"}


class _FakeController(object):
    """A controller that holds two nodes and needs no asset."""

    def __init__(self):
        self.pushed = []

    def render_items(self):
        return [{"node": "a"}, {"node": "b"}]

    def _push_to_renderer(self, renderer, items, width, height):
        self.pushed.append((len(list(items)), width, height))


class QueryLedgerTest(unittest.TestCase):
    """Which timestamp slots a submission may resolve, asserted with no GPU at all.

    These are the numbers behind the wedge. ``resolve_query_set`` of a slot whose write lives in a
    LATER submission does not lose the device and does not raise -- it makes the readback copy never
    land, and the frame's ``map_sync`` wait forever. The only defence is to never ask for such a
    range, and the only proof that this holds is a ledger test that can run without a card.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def setUp(self) -> None:
        self.devices = []

    def tearDown(self) -> None:
        for device in self.devices:
            device.release()

    def _device(self, ticks=None, block_map=False):
        device = _FakeDevice(self.tool, ticks=ticks, block_map=block_map)
        self.devices.append(device)
        return device

    def test_an_interleaved_encoder_resolves_nothing_until_the_outer_one_closes(self) -> None:
        """The resize shape: ``arp-hiz-clear`` closes inside the still open ``atree-arp-frame``.

        Its own pair is slots 2,3, but slots 0,1 -- the outer encoder's bracket -- are written by the
        submission that comes AFTER this one, so a resolve riding the inner close may name neither.
        The correct action is to resolve nothing at all and let the outer close carry the frame.
        """
        tool = self.tool
        device = self._device()
        probe = tool.FrameProbe(device)
        probe.begin()
        outer = probe.create_command_encoder(label="atree-arp-frame")
        inner = probe.create_command_encoder(label="arp-hiz-clear")
        inner.begin_compute_pass(label="arp-hiz-reset")
        outer.begin_render_pass(label="atree-voxel-raster")
        self.assertEqual(probe._next, 8, "two encoders and two passes take four pairs")
        inner.finish()
        self.assertEqual([entry for entry in device.log if entry[0] == "resolve"], [],
                         "a resolve on the inner submission would reach the outer encoder's slots")
        self.assertEqual(probe._written, 0)
        self.assertEqual(probe._resolve_skips, 1)
        outer.finish()
        resolves = [entry for entry in device.log if entry[0] == "resolve"]
        self.assertEqual(resolves, [("resolve", 0, 8)],
                         "the last close carries the whole frame, so nothing was lost by waiting")
        self.assertEqual([entry for entry in device.log if entry[0] == "copy"], [("copy", 64)])
        self.assertEqual(probe._written, probe._next)
        self.assertEqual(probe._resolve_skips, 1)

    def test_a_never_closed_encoder_caps_the_range_instead_of_wedging_the_run(self) -> None:
        """An encoder created and dropped keeps its pair open forever.

        That is a hole in the timings, not a licence to resolve it: the walk stops at the dead pair,
        the spans before it still come back, and the gap is recorded so the cell cannot read as a
        frame that simply had no more passes in it.
        """
        tool = self.tool
        ticks = [0] * tool.QUERY_COUNT
        ticks[0], ticks[1] = 1000000, 2000000
        device = self._device(ticks=ticks)
        probe = tool.FrameProbe(device)
        probe.begin()
        outer = probe.create_command_encoder(label="atree-frame")
        outer.begin_render_pass(label="atree-voxel-raster")
        probe.create_command_encoder(label="arp-post-taa")
        outer.finish()
        frame = probe.collect()
        self.assertEqual(probe._written, 4, "only the closed encoder's own bracket is resolvable")
        self.assertAlmostEqual(frame["gpu_ms"], 1.0, places=6)
        self.assertEqual(sorted(frame["encoder_ms"]), ["atree-frame"])
        self.assertEqual(frame["queries_allocated"], 6)
        self.assertEqual(frame["queries_resolved"], 4)
        self.assertEqual(frame["unresolved_queries"], 2)
        self.assertEqual(frame["resolve_calls_skipped"], 0)

    def test_a_frame_that_could_resolve_nothing_is_refused_before_the_map(self) -> None:
        """With no resolvable slot the readback was never written, so a map is not even asked for.

        Waiting on a buffer that no submission will ever complete is the same dead end as the wedge,
        reached one step earlier, and it is reported as one. The device is deliberately NOT poisoned:
        nothing is outstanding on it, so the next frame gets its own chance.
        """
        tool = self.tool
        device = self._device()
        probe = tool.FrameProbe(device, map_timeout=30.0)
        probe.begin()
        probe.create_command_encoder(label="arp-post-tone")
        inner = probe.create_command_encoder(label="arp-hiz-clear")
        inner.finish()
        started = time.perf_counter()
        with self.assertRaises(tool.ProbeStall) as caught:
            probe.collect()
        self.assertLess(time.perf_counter() - started, 1.0,
                        "the refusal is immediate; no bounded wait is spent on a buffer nobody wrote")
        self.assertIn("no timestamp resolve of this frame could be issued", str(caught.exception))
        self.assertEqual(device.map_requests, 0)
        self.assertIsNone(tool.map_stall_reason(device),
                          "a frame that failed to close is not a dead device")

    def test_a_resolve_never_names_a_slot_whose_encoder_is_still_open(self) -> None:
        """The invariant, stated once for every close order.

        Any slot inside a resolved range must belong to an encoder that had already closed, or to the
        encoder whose submission carries the resolve. The interleaved case is checked at every close,
        not only the first, because a frame grows as many encoders as a resize leaves behind.
        """
        tool = self.tool
        device = self._device()
        probe = tool.FrameProbe(device)
        probe.begin()
        first = probe.create_command_encoder(label="atree-arp-frame")
        second = probe.create_command_encoder(label="arp-hiz-clear")
        second.begin_compute_pass(label="arp-hiz-reset")
        first.begin_render_pass(label="atree-voxel-raster")
        third = probe.create_command_encoder(label="arp-post-taa")
        third.begin_compute_pass(label="arp-post-resolve")
        owners = dict(enumerate(probe._owner))
        self.assertEqual(len(owners), probe._next,
                         "every slot handed out is accounted for, and nothing else is")
        closed = set()
        for encoder, index in ((second, 1), (third, 2), (first, 0)):
            before = len([entry for entry in device.log if entry[0] == "resolve"])
            encoder.finish()
            fresh = [entry for entry in device.log if entry[0] == "resolve"][before:]
            closed.add(index)
            for _, start, count in fresh:
                for slot in range(start, start + count):
                    holder = owners.get(slot, -1)
                    self.assertTrue(holder == index or holder in closed,
                                    "resolve of %d slots reached slot %d, owned by encoder %d "
                                    "(%s), which was still open" % (count, slot, holder,
                                                                    probe._encoders[holder][0]
                                                                    if holder >= 0 else "unowned"))
        self.assertEqual(probe._written, probe._next, "the last close of a frame resolves it all")
        self.assertEqual(probe._resolve_skips, 2,
                         "both inner encoders closed while the main one was still open, so neither "
                         "could resolve anything of its bracket; the frame's last submission carries "
                         "all of it, which is what makes waiting free here and fatal before")


class MapBoundTest(unittest.TestCase):
    """A readback that never maps costs one invalid cell, not the run: asserted with no GPU.

    ``tools/gpu_frame_time.py`` used to sit inside ``map_sync`` forever on the first frame after
    ``renderer.resize()``: zero CPU, a live context, an idle card, no device lost callback and no
    wgpu error of any type. Whatever the next cause of that shape turns out to be, the wait below is
    what stops it from taking a sweep with it.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def setUp(self) -> None:
        self.devices = []
        self._stalls = dict(self.tool._MAP_STALLS)
        self.tool.clear_map_stalls()

    def tearDown(self) -> None:
        for device in self.devices:
            device.release()
        self.tool._MAP_STALLS.clear()
        self.tool._MAP_STALLS.update(self._stalls)

    def _device(self, ticks=None, block_map=False):
        device = _FakeDevice(self.tool, ticks=ticks, block_map=block_map)
        self.devices.append(device)
        return device

    def _frame(self, probe):
        encoder = probe.create_command_encoder(label="atree-frame")
        encoder.begin_render_pass(label="atree-voxel-raster")
        encoder.finish()
        return encoder

    def test_a_map_that_never_answers_becomes_a_stall(self) -> None:
        tool = self.tool
        device = self._device(block_map=True)
        probe = tool.FrameProbe(device, map_timeout=0.3)
        probe.begin()
        self._frame(probe)
        started = time.perf_counter()
        with self.assertRaises(tool.ProbeStall) as caught:
            probe.collect()
        took = time.perf_counter() - started
        self.assertLess(took, 10.0, "the wait expired instead of the process doing so")
        self.assertGreaterEqual(took, 0.29, "the bound is the one that was asked for")
        reason = str(caught.exception)
        self.assertIn("did not map within 0.3 s", reason)
        self.assertIn("4 of 4 slots resolvable", reason,
                      "the ledger is in the sentence, so a stall names what it held")
        self.assertLessEqual(len(reason), 200, "one line survives the reporter's truncation")
        evidence = probe.stall_evidence()
        self.assertEqual(evidence["queries_allocated"], 4)
        self.assertEqual(evidence["query_count"], tool.QUERY_COUNT)
        self.assertEqual([row["label"] for row in evidence["encoders"]], ["atree-frame"])
        self.assertTrue(evidence["encoders"][0]["closed"])
        self.assertEqual(evidence["readback_map_state"], "pending")

    def test_a_stalled_device_is_refused_at_once_thereafter(self) -> None:
        """One bad frame costs the sweep one wait, not one wait per cell."""
        tool = self.tool
        device = self._device(block_map=True)
        first = tool.FrameProbe(device, map_timeout=0.3)
        first.begin()
        self._frame(first)
        with self.assertRaises(tool.ProbeStall):
            first.collect()
        second = tool.FrameProbe(device, map_timeout=30.0)
        second.begin()
        self._frame(second)
        started = time.perf_counter()
        with self.assertRaises(tool.ProbeStall) as caught:
            second.collect()
        self.assertLess(time.perf_counter() - started, 1.0)
        self.assertIn("this device already stalled an earlier frame", str(caught.exception))
        self.assertEqual(device.map_requests, 1,
                         "the second cell never asks the card for a map it knows will not answer")
        tool.clear_map_stalls()
        self.assertIsNone(tool.map_stall_reason(device))

    def test_the_bound_cannot_be_switched_off(self) -> None:
        tool = self.tool
        self.assertEqual(tool.clamp_map_wait(None), tool.MAP_WAIT_SECONDS)
        self.assertEqual(tool.clamp_map_wait(0), tool.MAP_WAIT_SECONDS)
        self.assertEqual(tool.clamp_map_wait(-5), tool.MAP_WAIT_SECONDS)
        self.assertEqual(tool.clamp_map_wait("not a number"), tool.MAP_WAIT_SECONDS)
        self.assertEqual(tool.clamp_map_wait(10 ** 6), tool.MAP_WAIT_MAX)
        self.assertEqual(tool.clamp_map_wait(7.5), 7.5)
        device = self._device(block_map=True)
        for request in (None, 0, -1, "nonsense"):
            probe = tool.FrameProbe(device, map_timeout=request)
            self.assertEqual(probe._map_timeout, tool.MAP_WAIT_SECONDS)
        self.assertLessEqual(tool.MAP_WAIT_MAX, 120.0)

    def test_time_frames_returns_a_void_cell_instead_of_waiting(self) -> None:
        """The whole cell, end to end, on a hand built device: no milliseconds and no hang."""
        tool = self.tool
        device = self._device(block_map=True)
        renderer = _FakeRenderer(device)
        controller = _FakeController()
        saved = (tool.gpu_load, tool.renderer_voxel_state)
        tool.gpu_load = lambda: {}
        tool.renderer_voxel_state = lambda ignored: {
            "available": True, "voxel_backend": "hardware", "voxel_granularity": "voxel_brick"}
        try:
            started = time.perf_counter()
            timing = tool.time_frames(controller, renderer, 640, 360, 2, 0, None, "cell",
                                      map_timeout=0.3)
            first = time.perf_counter() - started
            frames_after_stall = renderer.frames
            second_started = time.perf_counter()
            again = tool.time_frames(controller, renderer, 1280, 720, 2, 0, None, "cell",
                                     map_timeout=30.0)
            second = time.perf_counter() - second_started
        finally:
            tool.gpu_load, tool.renderer_voxel_state = saved
        self.assertTrue(timing["map_stall"])
        self.assertIn("did not map within 0.3 s", timing["map_stall"])
        self.assertLess(first, 10.0)
        self.assertLess(second, 1.0, "the next cell of the stalled device does not wait again")
        self.assertIn("already stalled", again["map_stall"])
        for key in ("gpu_ms_median", "gpu_ms_min", "gpu_ms_max", "gpu_ms_p95",
                    "cpu_render_ms_median", "wall_ms_per_frame", "wait_ms_median",
                    "wall_ms_plain_device"):
            self.assertIsNone(timing[key], "%s may not be quoted from a wedged frame" % key)
        self.assertEqual(timing["samples"], 0)
        self.assertEqual(timing["frames"], [])
        self.assertEqual(timing["picture"]["error"],
                         "not graded: the timestamp readback of this cell stalled")
        self.assertEqual(timing["map_stall_evidence"]["queries_allocated"], 2)
        self.assertLessEqual(len(timing["map_stall"]), 200)
        defects = tool.cell_defects({"arm": "voxel0", "arp": "none", "items": 2, "settings": {}},
                                    timing)
        self.assertEqual(len(defects), 1, defects)
        self.assertTrue(defects[0].startswith("the cell stalled instead of measuring"), defects[0])
        self.assertEqual(frames_after_stall, 1,
                         "the stalled cell rendered one frame and was cut off at its readback")
        self.assertEqual(renderer.frames, 2, "the refused cell still renders exactly one")

    def _stalled_cell(self):
        """One stalled timing plus the record its row names, as the reporting layer sees them."""
        tool = self.tool
        timing = tool.stalled_timing(
            1280, 720, 1,
            "timestamp readback did not map within 20.0 s: 6 of 44 slots resolvable, "
            "1 close(s) skipped as reaching forward, still open: atree-arp-frame, map state pending; "
            "no ms figure of this cell may be quoted",
            evidence={"map_wait_seconds": 20.0, "queries_allocated": 44, "queries_resolved": 6,
                      "query_count": tool.QUERY_COUNT, "resolve_calls_skipped": 1,
                      "encoders": [{"label": "atree-arp-frame", "pair": [0, 1], "closed": False},
                                   {"label": "arp-hiz-clear", "pair": [2, 3], "closed": True}],
                      "open_encoders_at_stall": ["atree-arp-frame"], "passes_recorded": 18,
                      "readback_map_state": "pending"},
            state={"available": True, "voxel_backend": "hardware",
                   "voxel_granularity": "voxel_brick"},
            materials={"materials_bound": 2, "rows_total": 2}, channel="base_color")
        record = {"arm": "voxel0", "arp": "on", "backend": "hardware",
                  "granularity": "voxel_brick", "node_set": "leaves", "nodes_named": 146,
                  "nodes_arm_can_draw": 146, "nodes_skipped_by_arm": 0, "items": 146, "rows": 3,
                  "triangles": 0, "voxels": 2336559, "materials": {},
                  "settings": {"voxel_backend": _lane("hardware"),
                               "voxel_granularity": _lane("voxel_brick"),
                               "arp_enable": _lane("on"), "channel": _lane("base_color")},
                  "timings": [timing]}
        return record, timing

    def test_a_stalled_cell_is_a_defect_and_not_a_measurement(self) -> None:
        tool = self.tool
        record, timing = self._stalled_cell()
        defects = tool.cell_defects(record, timing)
        self.assertTrue(defects, "a stall must reach the invalid column")
        self.assertTrue(defects[0].startswith("the cell stalled instead of measuring:"), defects[0])
        self.assertIn("did not map within 20.0 s", defects[0])
        self.assertIn("6 of 44", defects[0], "the refusal names the ledger it found")
        self.assertFalse(tool.cell_certified(record, timing, 5.0))
        code, breach, invalid = tool.run_verdict([(record, timing, defects)], 5.0)
        self.assertEqual(code, tool.EXIT_INVALID_CELLS)
        self.assertEqual(breach, [], "a cell that never measured cannot breach a ceiling")
        self.assertIn("stalled", invalid[0])

    def test_a_stall_voids_the_frame_lanes_rather_than_inventing_defects_about_them(self) -> None:
        """The picture, encoder labels and channel of a cell that never finished are placeholders.

        Reporting them as defects would blame the render for the shape of the void record.
        """
        tool = self.tool
        record, timing = self._stalled_cell()
        record["items"] = 0
        record["settings"]["channel"] = _lane("normal", accepted=False)
        defects = tool.cell_defects(record, timing)
        self.assertEqual(len(defects), 3, defects)
        self.assertTrue(defects[0].startswith("the cell stalled instead of measuring"))
        self.assertIn("the draw set held no node", defects[1])
        self.assertIn("channel was refused", defects[2])

    def test_the_table_prints_the_stall_where_the_milliseconds_would_be(self) -> None:
        tool = self.tool
        record, timing = self._stalled_cell()
        table = tool.format_table([record], 5.0)
        body = [line for line in table.splitlines() if line.strip().startswith("voxel0")]
        self.assertEqual(len(body), 1, table)
        self.assertIn("NO+invalid", body[0],
                      "an unquotable cell can never read as under the ceiling")
        self.assertIn("NO(1)", body[0])
        self.assertEqual(body[0].count("map-stall"), 6,
                         "gpu ms, p95, min, max, wall ms and cpu ms all name the stall: %s" % body[0])
        self.assertNotRegex(body[0], r"\b\d+\.\d{3}\b", body[0])
        for key in ("gpu_ms_median", "gpu_ms_p95", "gpu_ms_min", "gpu_ms_max",
                    "wall_ms_per_frame", "cpu_render_ms_median"):
            self.assertEqual(tool._ms_cell(timing, key), "map-stall", key)
        self.assertEqual(tool._ms_cell(timing, "gpu_ms_median", "%.1f"), "map-stall")
        clean = _clean_timing(tool, "hardware", "voxel_brick")
        self.assertEqual(tool._ms_cell(clean, "gpu_ms_median"), "1.500")
        self.assertEqual(tool._ms_cell(clean, "wall_ms_per_frame", "%.1f"), "2.0")
        self.assertEqual(tool._ms_cell({}, "gpu_ms_median"), "unrecorded")
        self.assertEqual(tool._coverage_cell(timing), "?")
        breakdown = tool.pass_breakdown([record])
        self.assertIn("frame=map-stall", breakdown)
        self.assertIn("no pass timestamps recorded", breakdown)
        self.assertIn("stalled", tool.defect_lines([record]))

    def test_an_unmeasured_tail_is_a_defect_of_its_own(self) -> None:
        """Slots behind an encoder that never closed leave the map on time and still void the cell."""
        tool = self.tool
        record, timing = self._stalled_cell()
        timing.pop("map_stall")
        timing.update({"gpu_ms_median": 4.0, "gpu_ms_min": 3.9, "gpu_ms_max": 4.1,
                       "gpu_ms_p95": 4.05, "cpu_render_ms_median": 2.0,
                       "wall_ms_per_frame": 4.5, "wall_ms_plain_device": 4.4,
                       "unresolved_queries": 2, "queries_allocated": 6, "queries_resolved": 4,
                       "picture": {"coverage": 0.2, "black_fraction": 0.0,
                                   "all_one_colour": False, "png": "frame.png"},
                       "renderer_declines": {"voxel_fallbacks": 0},
                       "channel_drawn": {"drawn_as": "base_color"},
                       "frame_encoder_labels": [["atree-arp-frame"]],
                       "arp_encoder_frames": 1})
        defects = tool.cell_defects(record, timing)
        self.assertEqual(len(defects), 1, defects)
        self.assertIn("sat behind an encoder that never closed", defects[0])
        self.assertIn("2 of the 6", defects[0])
        self.assertTrue(tool.cell_certified(record, timing, 5.0) is False)
        timing["unresolved_queries"] = 0
        self.assertEqual(tool.cell_defects(record, timing), [])


# -----------------------------------------------------------------------------
# the instrument on a real scene
# -----------------------------------------------------------------------------


class GpuFrameTimeTest(_ProbeCase):

    #: Every monotonicity assertion runs on the arm that carries real payload, so a
    #: frame that drew nothing cannot pass by being cheap on both sides.
    HEAVY_ARM = "voxel0"

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        from atreeviewer.cli import controller as controller_module
        from atreeviewer.render.offscreen import make_renderer

        path, origin = cls.assets
        controller = controller_module.HeadlessController()
        controller.load(path)
        cls.controller = controller
        cls.origin = origin
        cls.leaves = cls.tool.leaf_nodes(controller)
        if not cls.leaves:
            raise unittest.SkipTest("the timed asset names no leaf nodes")
        cls.renderer = make_renderer(320, 240, device=cls.device)
        cls.png_dir = harness.cache_dir("gpu_frame_time_test")

    def test_the_harness_device_carries_the_arm_the_adapter_offered(self) -> None:
        """The conditional ask on the real card: granted if and only if the adapter advertised it.

        Nothing is timed here -- both feature lists already exist from :meth:`setUpClass`, which went
        through :func:`harness_require_device`. The direction that matters is the second one: a card
        without the indexed arm must still yield a timestamp device, because making that machine fail
        at the door is what an unconditional ask would do.
        """
        offered = set(str(f) for f in self.adapter.features)
        granted = set(str(f) for f in self.device.features)
        for feature in self.tool.TIMESTAMP_FEATURES:
            self.assertIn(feature, granted, "the timestamp contract did not reach the device")
        self.assertEqual("primitive-index" in granted, "primitive-index" in offered,
                         "the adapter offers %s and the device carries %s"
                         % (sorted(offered), sorted(granted)))

    def test_a_timed_cell_records_which_visibility_raster_its_frame_drew(self) -> None:
        """:func:`time_frames` writes the arm lanes off a real frame, not only off a stub.

        This is the shipped path with ARP off, so there is no ARP visibility stage to ask about and
        the honest answer is a lane that exists and says nothing: ``None``, rather than the tool
        guessing "indexed" -- which is the exact shape of hole this schema bump closes.
        """
        timing = self._timings(self.leaves[:6], self.HEAVY_ARM)
        self.assertIn("arp_visibility_delta", timing, sorted(timing))
        state = timing["renderer_state"]
        self.assertIn("arp_visibility_path", state, sorted(state))
        self.assertIsNone(state["arp_visibility_path"],
                          "a frame with no ARP stage must not be reported as one arm or the other")

    def _timings(self, nodes, arm, samples=5, warmup=2, repeat=1):
        """Time one frame state and return the tool's timing block."""
        chosen, skipped = self.tool.arm_rows(self.controller, nodes, arm)
        for node, rep in chosen.items():
            self.controller.choose(int(node), {"representation_index": int(rep)})
        self.controller.draw_nodes(sorted(chosen))
        self.renderer.resize(640, 360)
        try:
            return self.tool.time_frames(self.controller, self.renderer, 640, 360,
                                         samples, warmup, self.png_dir,
                                         "probe_%s_%d" % (arm, len(chosen)), repeat=repeat)
        except Exception as exc:
            _skip_if_no_vram(exc)

    def test_timestamps_measure_a_real_frame(self) -> None:
        """The instrument reports a positive span and a frame PNG with content."""
        from atreeviewer.render.offscreen import color_histogram

        timing = self._timings(self.leaves, self.HEAVY_ARM)
        self.assertGreater(len(self.controller.render_items()), 0,
                           "the draw set must hold nodes for the number to mean anything")
        median = float(timing["gpu_ms_median"])
        self.assertGreater(median, 0.0, "gpu_ms_median came back zero")
        self.assertLess(median, 1.0e4, "gpu_ms_median is not a millisecond scale number")
        self.assertEqual(timing["samples"], 5)
        pngs = sorted(row["png"] for row in timing["frames"] if "png" in row)
        self.assertTrue(pngs, "no frame PNG was written")
        pixels = harness.load_png(pngs[0])
        self.assertEqual(tuple(pixels.shape[:2]), (360, 640))
        self.assertGreaterEqual(len(color_histogram(pixels, 8)), 2,
                                "the timed frame holds no colors at all")

    def test_every_timed_frame_records_the_encoder_it_ran_under(self) -> None:
        """The pipeline claim survives the run, because the labels are written into the record.

        ``arp_frame_encoder_defects`` is only re-checkable afterwards by a reader of the JSON if
        :func:`time_frames` writes the per-frame label sets down, so this reads them back off a real
        frame. The shipped path measured here is the one every ``arp=on`` cell of
        ``tools/gpu_frame_time_baseline.json`` timed: it holds ``atree-frame`` and no
        ``atree-arp-frame``, which is exactly what makes those rows void rather than ARP results.
        """
        timing = self._timings(self.leaves[:6], self.HEAVY_ARM)
        labels = timing["frame_encoder_labels"]
        self.assertEqual(len(labels), int(timing["samples"]))
        self.assertEqual(labels, [sorted(row["encoder_ms"]) for row in timing["frames"]])
        self.assertTrue(all(self.tool.FRAME_ENCODER in names for names in labels), labels)
        self.assertNotIn(self.tool.ARP_FRAME_ENCODER,
                         [name for names in labels for name in names],
                         "an arp=off frame must not be bracketed by the ARP encoder")
        self.assertEqual(int(timing["arp_encoder_frames"]), 0)
        record = {"arm": "voxel0", "arp": "off", "backend": "hardware",
                  "granularity": "voxel", "node_set": "leaves", "items": 6, "rows": 1,
                  "triangles": 0, "voxels": 1000, "nodes_named": 6,
                  "nodes_skipped_by_arm": 0, "materials": {}, "settings": {}}
        self.assertEqual(self.tool.arp_frame_encoder_defects(record, timing), [])
        record["arp"] = "on"
        self.assertTrue(any("no ARP frame was measured here" in line
                            for line in self.tool.arp_frame_encoder_defects(record, timing)),
                        "the same frames under an arp=on row are void")

    def test_measurement_is_monotone_in_work(self) -> None:
        """Nothing drawn is cheaper than a few nodes, which is cheaper than everything.

        Every rung of the ladder multiplies its set by ``AMPLIFY`` instances, because the
        shape replica is a light asset: one pass of its 146 leaves costs a few
        microseconds and sits inside the fixed per frame floor, which would let a probe
        that only ever reported the submission overhead look monotone. Amplifying holds
        the floor constant and scales only the drawn instances, so the ratio below is a
        measurement of work and not of submit cost.
        """
        empty = self._timings([], self.HEAVY_ARM, samples=4, warmup=2, repeat=AMPLIFY)
        few = self._timings(self.leaves[:4], self.HEAVY_ARM,
                            samples=4, warmup=2, repeat=AMPLIFY)
        wide = self._timings(self.leaves, self.HEAVY_ARM,
                             samples=4, warmup=2, repeat=AMPLIFY)
        low, mid, high = (float(empty["gpu_ms_median"]), float(few["gpu_ms_median"]),
                          float(wide["gpu_ms_median"]))
        self.assertGreater(high, 0.0)
        self.assertLess(low, high,
                        "an empty frame (%.4f ms) was not cheaper than the wide one "
                        "(%.4f ms), so the probe is not tracking drawn work" % (low, high))
        self.assertGreaterEqual(high, low * MIN_WORK_RATIO,
                                "the wide frame is only %.2fx the empty frame, which is "
                                "not a measurement of work" % (high / max(low, 1e-9)))
        self.assertLessEqual(mid, high * (1.0 + STABILITY_TOLERANCE),
                             "four nodes measured above every node")

    def test_median_is_stable_within_a_stated_tolerance(self) -> None:
        """Repeated frames of one state agree, so the median is worth reporting."""
        timing = self._timings(self.leaves[:8], self.HEAVY_ARM,
                               samples=7, warmup=3)
        values = [float(row["gpu_ms"]) for row in timing["frames"]]
        self.assertEqual(len(values), 7)
        median = statistics.median(values)
        self.assertGreater(median, 0.0)
        spread = (max(values) - min(values)) / median
        self.assertLessEqual(spread, STABILITY_TOLERANCE,
                             "frame spread %.3f exceeds the %.3f tolerance: %s"
                             % (spread, STABILITY_TOLERANCE, values))
        self.assertLessEqual(float(timing["gpu_ms_min"]), float(timing["gpu_ms_median"]))
        self.assertLessEqual(float(timing["gpu_ms_median"]), float(timing["gpu_ms_max"]))

    def test_pass_spans_fit_inside_the_frame_span(self) -> None:
        """Per pass attribution cannot exceed the bracket that contains it."""
        timing = self._timings(self.leaves[:6], self.HEAVY_ARM,
                               samples=3, warmup=2)
        first = timing["frames"][0]
        frame = float(first["gpu_ms"])
        passes = first["pass_ms"]
        self.assertTrue(passes, "no pass was stamped, so the probe sees no passes at all")
        for name, ms in passes.items():
            self.assertGreaterEqual(ms, 0.0, "%s came back negative" % name)
            self.assertLessEqual(ms, frame * (1.0 + 1e-6),
                                 "%s (%.4f ms) exceeded the frame span (%.4f ms)"
                                 % (name, ms, frame))
        self.assertIn("atree-frame", first["encoder_ms"],
                      "the frame encoder was not bracketed; saw %s"
                      % sorted(first["encoder_ms"]))

    def test_stamping_a_frame_does_not_move_a_pixel(self) -> None:
        """The instrument is a measurement.

        An MSAA frame with 4x samples resolves hundreds of blended edge colors, so a
        change to the pass structure is visible bit for bit. If bracketing a frame with
        timestamps altered what it drew, this would fail, and the whole point of the tool
        -- reporting the shipped pipeline's cost -- would be void.
        """
        chosen, _skipped = self.tool.arm_rows(self.controller, self.leaves[:6],
                                              self.HEAVY_ARM)
        for node, rep in chosen.items():
            self.controller.choose(int(node), {"representation_index": int(rep)})
        self.controller.draw_nodes(sorted(chosen))
        items = self.controller.render_items()
        self.renderer.resize(320, 180)
        try:
            self.controller._push_to_renderer(self.renderer, items, 320, 180)
            self.renderer.render()
            plain = self.renderer.read_pixels()
            timing = self.tool.time_frames(self.controller, self.renderer, 320, 180,
                                           1, 0, None, "probe_pixel_identity")
            stamped = self.renderer.read_pixels()
        except Exception as exc:
            _skip_if_no_vram(exc)
        self.assertEqual(plain.tobytes(), stamped.tobytes(),
                         "timing the frame changed the pixels (median %.4f ms, passes %s)"
                         % (float(timing["gpu_ms_median"]), sorted(timing["pass_ms_median"])))
        self.assertEqual(self.renderer.stats().get("msaa_samples"),
                         self.renderer.stats().get("msaa_requested"),
                         "the timed renderer fell back off its requested sample count")


# -----------------------------------------------------------------------------
# material binding: the harness must texture the frame, or say that it did not
# -----------------------------------------------------------------------------


class MaterialBindingTest(unittest.TestCase):
    """The asset's materials must reach the frame, and a bare run must be refused.

    None of this needs a GPU. ``HeadlessController.load_material`` fills the ``MaterialTable``
    with paths and parameters on the host; the render layer decodes the images later. So the
    mapping assertions run everywhere, which matters, because the wrong pairing (bark on the
    leaf row) is invisible in a millisecond figure and only shows up in the picture.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    @classmethod
    def _shipped_asset(cls):
        """Tier D's shipped bake, but only when its ``Material/`` sidecars are checked out."""
        try:
            if not harness.has_asset("D"):
                return None
            path = harness.asset_file("D")
        except Exception:
            return None
        return path if cls.tool.material_files(path) else None

    def _controller(self, path):
        from atreeviewer.cli import controller as controller_module

        controller = controller_module.HeadlessController()
        controller.load(path)
        return controller

    def test_default_binding_is_by_role_not_by_filename_order(self) -> None:
        """Row 0 (the double sided leaf row) gets the FOLIAGE material, row 1 gets BARK.

        The container stores material names only, and the ``.T3D`` files carry their own names
        (``MI_Yoshino_Cherry_01_Foliage``), which match nothing in the table -- so there is no
        auto match to blame and no ordering to trust. Sorting the sidecar folder alphabetically
        puts ``MI_Yoshino_Cherry_01_Bark`` FIRST, which is exactly the wrong row 0. This test
        states the alphabetical order and then asserts the binding contradicts it.
        """
        path = self._shipped_asset()
        if path is None:
            raise unittest.SkipTest("no shipped tier D with a Material/ folder checked out")
        files = self.tool.material_files(path)
        self.assertIn("Bark", os.path.basename(files[0]),
                      "the fixture moved: alphabetical order no longer starts with Bark, "
                      "so this test's premise needs restating rather than deleting")

        controller = self._controller(path)
        report = self.tool.bind_materials(controller, path)
        self.assertEqual(report["errors"], [], "a sidecar failed to apply: %s" % report["errors"])
        self.assertEqual(report["materials_bound"], 2,
                         "the role heuristic should bind both rows of tier D: %s" % report["notes"])
        self.assertTrue(report["acceptance_picture"])

        by_index = {int(row["index"]): row for row in report["bound"]}
        self.assertIn("Foliage", os.path.basename(by_index[0]["source"]),
                      "row 0 is the double sided leaf material and must not wear bark")
        self.assertIn("Bark", os.path.basename(by_index[1]["source"]),
                      "row 1 is the tileable bark material and must not wear foliage")

        items = {int(row["index"]): row for row in controller.material_list()["items"]}
        self.assertIn("Foliage", items[0]["base_color_map"],
                      "the table's row 0 base colour map is not the foliage atlas")
        self.assertIn("Bark", items[1]["base_color_map"],
                      "the table's row 1 base colour map is not the bark texture")
        # Applying the leaf material must not quietly cancel the row's own shading.
        self.assertTrue(items[0]["double_sided"], "row 0 stopped being double sided")
        self.assertFalse(items[1]["double_sided"], "row 1 became double sided")

    def test_explicit_materials_override_the_heuristic_and_are_honoured(self) -> None:
        """``--materials INDEX=PATH`` decides the row, including when it decides it wrongly.

        Deliberately inverted here: if the explicit mapping were ignored, or applied by name
        rather than index, this would come back with the sensible pairing and hide the bug.
        """
        path = self._shipped_asset()
        if path is None:
            raise unittest.SkipTest("no shipped tier D with a Material/ folder checked out")
        files = self.tool.material_files(path)
        bark = next(f for f in files if "Bark" in os.path.basename(f))
        foliage = next(f for f in files if "Foliage" in os.path.basename(f))

        mapping = self.tool.parse_material_specs(["0=%s" % bark, "1=%s" % foliage])
        self.assertEqual(sorted(mapping), [0, 1])
        controller = self._controller(path)
        report = self.tool.bind_materials(controller, path, mapping)
        by_index = {int(row["index"]): row for row in report["bound"]}
        self.assertEqual(os.path.basename(by_index[0]["source"]), os.path.basename(bark))
        self.assertEqual(os.path.basename(by_index[1]["source"]), os.path.basename(foliage))
        items = {int(row["index"]): row for row in controller.material_list()["items"]}
        self.assertIn("Bark", items[0]["base_color_map"],
                      "the explicit index was not what reached the table")

    def test_maps_resolved_is_counted_not_assumed(self) -> None:
        """A ``.T3D`` that names textures the folder does not hold must report fewer, not 2."""
        path = self._shipped_asset()
        if path is None:
            raise unittest.SkipTest("no shipped tier D with a Material/ folder checked out")
        controller = self._controller(path)
        report = self.tool.bind_materials(controller, path)
        for row in report["bound"]:
            self.assertEqual(row["maps_resolved"], 2,
                             "row %d resolved %d of its maps: %s"
                             % (row["index"], row["maps_resolved"], row["maps"]))
            for one in row["maps"].values():
                self.assertTrue(os.path.isfile(one), "%s does not exist" % one)

    def test_ambiguous_or_unroled_names_are_left_unbound(self) -> None:
        """A name claiming both surfaces claims nothing; the tool refuses instead of guessing."""
        self.assertEqual(self.tool.role_of("MI_Plant_Foliage"), "foliage")
        self.assertEqual(self.tool.role_of("Tileable_Material"), "bark")
        self.assertIsNone(self.tool.role_of("MI_Yoshino_Cherry_01"))
        self.assertIsNone(self.tool.role_of("Bark_Leaves_Atlas"),
                          "a name that claims bark and leaf must not be guessed")

    def test_parse_material_specs_accepts_repeatable_and_comma_forms(self) -> None:
        tool = self.tool
        one = tool.parse_material_specs(["0=a/atlas.T3D", "1=a/skin.T3D"])
        two = tool.parse_material_specs(["0=a/atlas.T3D,1=a/skin.T3D"])
        self.assertEqual(one, two)
        self.assertEqual(sorted(one), [0, 1])
        for bad in ("atlas.T3D", "x=a.T3D", "-1=a.T3D", "0=", "0"):
            with self.assertRaises(tool.ProbeError, msg=repr(bad)):
                tool.parse_material_specs([bad])
        with self.assertRaises(tool.ProbeError):
            tool.parse_material_specs(["0=a.T3D,0=b.T3D"])

    def test_run_is_refused_when_nothing_is_bound(self) -> None:
        """The untextured guard: a bake with no ``Material/`` beside it exits 5, not 0.

        The whole tier D argument is argued over pictures, and a texture-less PNG is not the
        picture. Refusing is the point, so this asserts the exit code and that the tool named
        the rows it left bare. It runs before any device is created.
        """
        import shutil
        import tempfile

        source = None
        try:
            if harness.has_asset("D"):
                source = harness.asset_file("D")
        except Exception:
            source = None
        if source is None:
            raise unittest.SkipTest("no shipped tier D to hold out of reach of its materials")

        staging = tempfile.mkdtemp(prefix="atree_gpu_frame_time_untextured_")
        bare = os.path.join(staging, os.path.basename(source))
        shutil.copyfile(source, bare)
        self.assertFalse(self.tool.material_files(bare),
                         "the copy accidentally kept a Material/ folder")
        out = os.path.join(staging, "record.json")

        import io
        import contextlib

        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
            code = self.tool.main(["--asset", bare, "--arm", "mesh", "--sizes", "320x180",
                                   "--samples", "1", "--warmup", "0", "--no-control",
                                   "--json", out])
        text = buffer.getvalue()
        self.assertEqual(code, self.tool.EXIT_NO_MATERIALS,
                         "an untextured run was allowed through:\n%s" % text)
        self.assertIn("NOT BOUND", text)
        self.assertIn("--allow-untextured", text)
        self.assertFalse(os.path.exists(out), "a refused run must not write a record")

    def test_allow_untextured_escapes_the_guard(self) -> None:
        """The escape hatch escapes; it does not also claim to be textured."""
        import shutil
        import tempfile

        source = None
        try:
            if harness.has_asset("D"):
                source = harness.asset_file("D")
        except Exception:
            source = None
        if source is None:
            raise unittest.SkipTest("no shipped tier D to measure untextured")

        staging = tempfile.mkdtemp(prefix="atree_gpu_frame_time_hatch_")
        bare = os.path.join(staging, os.path.basename(source))
        shutil.copyfile(source, bare)

        import io
        import contextlib

        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
            code = self.tool.main(["--asset", bare, "--arm", "mesh", "--sizes", "320x180",
                                   "--samples", "1", "--warmup", "0", "--no-control",
                                   "--allow-untextured",
                                   "--json", os.path.join(staging, "record.json")])
        text = buffer.getvalue()
        self.assertNotEqual(code, self.tool.EXIT_NO_MATERIALS,
                            "--allow-untextured still hit the guard:\n%s" % text)
        self.assertIn("NOT BOUND", text, "the escape hatch must still name the bare rows")
        self.assertIn("acceptance picture", text.lower(),
                      "the escape hatch must still disclaim the picture")


class ChannelReadbackTest(unittest.TestCase):
    """Binding textures is not enough; the frame has to be drawn where colour is visible.

    ``atreeviewer/render/channels.DEFAULT_CHANNEL`` is ``vertex_normal`` -- normals packed into
    RGB. A tier D frame rendered that way shows no material colour at all, so the tool's
    ``acceptance_picture`` flag has to depend on the channel as well as on the binding, and it
    has to depend on what the renderer REPORTS, not on what the request replied with.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def test_channel_state_prefers_the_renderer_and_names_the_fallback(self) -> None:
        class Owner:
            def __init__(self, name):
                self._name = name

            def channel(self):
                return self._name

        state = self.tool.channel_state(Owner("base_color"), Owner("vertex_normal"))
        self.assertEqual(state["controller"], "base_color")
        self.assertEqual(state["renderer"], "vertex_normal")
        self.assertEqual(state["drawn_as"], "vertex_normal",
                         "the renderer decides what was drawn, not the session state")

    def test_channel_state_reports_a_missing_or_raising_accessor(self) -> None:
        class Boom:
            @property
            def channel(self):
                raise RuntimeError("no channel here")

        state = self.tool.channel_state(None, Boom())
        self.assertIsNone(state["controller"], "an owner with no channel accessor reads None")
        self.assertTrue(str(state["renderer"]).startswith("unreadable"),
                        "a raising accessor must be reported, not raised through the probe")

    def test_a_non_colour_channel_is_not_an_acceptance_picture(self) -> None:
        """The guard end to end: materials bound, wrong channel, picture claim withdrawn.

        This needs a device, so it is a full tier case. It asserts the record itself, not a
        reconstruction of the condition: two rows textured, and still no acceptance picture.
        """
        if not FULL:
            raise unittest.SkipTest("needs a device to draw a frame under a named channel")
        path = None
        try:
            if harness.has_asset("D"):
                path = harness.asset_file("D")
        except Exception:
            path = None
        if path is None or not self.tool.material_files(path):
            raise unittest.SkipTest("no shipped tier D with a Material/ folder checked out")

        import io
        import contextlib
        import tempfile

        staging = tempfile.mkdtemp(prefix="atree_gpu_frame_time_channel_")
        out = os.path.join(staging, "record.json")
        buffer = io.StringIO()
        try:
            with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
                code = self.tool.main(["--asset", path, "--arm", "mesh", "--sizes", "320x180",
                                       "--samples", "2", "--warmup", "1", "--no-control",
                                       "--channel", "vertex_normal", "--json", out])
        except Exception as exc:
            _skip_if_no_vram(exc)
            raise
        text = buffer.getvalue()
        if code == self.tool.EXIT_NO_ROOM:
            raise unittest.SkipTest("the GPU would not take the frame's buffers")
        self.assertIn("NOT AN ACCEPTANCE PICTURE", text,
                      "a normals frame was allowed to claim the picture:\n%s" % text)
        if not os.path.exists(out):
            raise unittest.SkipTest("no record written: %s" % " ".join(text.split())[:160])
        with open(out, encoding="utf-8") as handle:
            record = json.load(handle)
        self.assertEqual(record["materials_bound"], 2,
                         "the guard fired for the wrong reason -- nothing was textured")
        self.assertFalse(record["acceptance_picture"],
                         "vertex_normal was recorded as an acceptance picture")
        self.assertEqual(record["machine"]["channel_effective"], "vertex_normal")


class TextureReportingTest(unittest.TestCase):
    """The material state must be visible in the table and the record, not just the notes."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def _record(self, bound, rows, textures):
        return {"arm": "mesh", "arp": "off", "node_set": "leaves", "items": 146, "rows": 3,
                "triangles": 10, "voxels": 0, "materials_bound": bound,
                "timings": [{"width": 640, "height": 360, "gpu_ms_median": 1.0,
                             "gpu_ms_min": 0.9, "gpu_ms_max": 1.1, "gpu_ms_p95": 1.05,
                             "cpu_render_ms_median": 3.0, "pass_ms_median": {},
                             "wall_ms_per_frame": 2.0, "materials_bound": bound,
                             "material_rows": rows, "gpu_textures": textures}]}

    def test_tex_column_distinguishes_bound_from_bare(self) -> None:
        tool = self.tool
        textured = tool.format_table([self._record(2, 2, 4)], 5.0)
        bare = tool.format_table([self._record(0, 2, 0)], 5.0)
        self.assertIn("2/2+4", textured)
        self.assertIn("0/2+0", bare)
        self.assertNotIn("2/2+4", bare)
        self.assertEqual(textured.count("2/2+4"), bare.count("0/2+0"))

    def test_unrecorded_material_state_says_so(self) -> None:
        """A timing from before this field existed must read 'unrecorded', never '2/2'."""
        self.assertEqual(self.tool._tex_cell({}), "unrecorded")

    def test_material_lines_name_the_row_the_file_and_the_maps(self) -> None:
        report = {
            "how": "explicit --materials", "rows_total": 2, "materials_bound": 1,
            "bound": [{"index": 0, "row_name": "TwoSided_Material",
                       "source": "M/MI_Yoshino_Cherry_01_Foliage.T3D",
                       "t3d_name": "MI_Yoshino_Cherry_01_Foliage", "model": "megaplant_leaves",
                       "maps": {"base_color": "M/T_Foliage_CA.TGA", "normal": ""},
                       "maps_resolved": 1, "ignored": ["Season Color 1"],
                       "double_sided": True}],
            "unbound_rows": [{"index": 1, "name": "Tileable_Material", "role": "bark"}],
            "errors": [], "notes": ["row 0 <- Foliage"], "acceptance_picture": True,
        }
        text = self.tool.material_lines(report)
        self.assertIn("row 0 (TwoSided_Material) <- MI_Yoshino_Cherry_01_Foliage.T3D", text)
        self.assertIn("maps resolved 1", text)
        self.assertIn("normal=none", text)
        self.assertIn("row 1 (Tileable_Material) NOT BOUND", text)
        self.assertIn("Season Color 1", text)


class ToolContractTest(unittest.TestCase):
    """The parts of the tool a caller reads, which must not drift silently."""

    def test_ceiling_is_enforced_by_the_exit_code_not_a_test(self) -> None:
        """A run over the ceiling returns the over-ceiling status."""
        tool = _load_tool()
        record = {"arm": "mesh", "node_set": "leaves", "items": 146, "rows": 3,
                  "triangles": 10, "voxels": 0,
                  "timings": [{"width": 640, "height": 360, "gpu_ms_median": 9.0,
                               "gpu_ms_min": 8.0, "gpu_ms_max": 10.0, "gpu_ms_p95": 9.5,
                               "cpu_render_ms_median": 3.0, "pass_ms_median": {}}]}
        table = tool.format_table([record], 5.0)
        self.assertIn("NO", table)
        self.assertIn("gpu ms", table)
        self.assertNotIn("yes", table)

    def test_arm_rows_names_lod0_as_the_stored_first_voxel_row(self) -> None:
        """``voxel0`` is the stored order's first voxel row, not a minimum error guess."""
        if not FULL or not harness.has_asset("A"):
            raise unittest.SkipTest("needs the shipped tier A to state a stored ladder")
        tool = _load_tool()
        from atreeviewer.cli import controller as controller_module

        controller = controller_module.HeadlessController()
        controller.load(harness.asset_file("A"))
        leaves = tool.leaf_nodes(controller)
        chosen, skipped = tool.arm_rows(controller, leaves, "voxel0")
        self.assertFalse(skipped, "every leaf of a shipped bake has a voxel ladder")
        for node, rep in list(chosen.items())[:12]:
            rows = [r for r in controller.representations(int(node)) if r.get("is_voxel")]
            self.assertEqual(int(rows[0]["representation_index"]), int(rep),
                             "node %d's LOD0 must be the first voxel row stored" % node)


# -----------------------------------------------------------------------------
# the swept levers: an option list that cannot lie about what it asked for
# -----------------------------------------------------------------------------


class VoxelSwitchGrammarTest(unittest.TestCase):
    """The two new axes refuse a misspelling instead of measuring the default twice.

    ``voxel_granularity`` takes ``voxel_brick``. A caller who types ``brick`` is refused by the
    CLI, which records nothing and leaves ``voxel`` in place -- and a sweep that then reports four
    "granularity" cells has measured one picture four times at four different clock states. That
    produced a fake 2x lever in this project once already (3.306 against 3.138, 5.332 against
    2.832), so the option parser has to stop the run and name the accepted spellings.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def test_accepted_tokens_parse_in_order(self) -> None:
        tool = self.tool
        self.assertEqual(tool.parse_token_list("voxel,voxel_brick", tool.GRANULARITY_TOKENS,
                                              "voxel granularity"),
                         ["voxel", "voxel_brick"])
        self.assertEqual(tool.parse_token_list(" COMPUTE , hardware ", tool.BACKEND_TOKENS,
                                              "voxel backend"),
                         ["compute", "hardware"])
        self.assertEqual(tool.parse_token_list("voxel,voxel", tool.GRANULARITY_TOKENS,
                                              "voxel granularity"),
                         ["voxel"], "a repeated token must not double the cell count")

    def test_brick_is_refused_and_names_the_real_token(self) -> None:
        tool = self.tool
        with self.assertRaises(tool.UsageError) as caught:
            tool.parse_token_list("voxel,brick", tool.GRANULARITY_TOKENS, "voxel granularity",
                                  tool.GRANULARITY_FOOTGUNS)
        message = str(caught.exception)
        self.assertIn("voxel_brick", message, "the refusal must print the spelling that works")
        self.assertIn("'brick'", message, "the refusal must name what was rejected")
        self.assertEqual(len(message.splitlines()), 1, "a usage refusal is one line")
        self.assertTrue(message.isascii(), "a usage refusal is ASCII")

    def test_unknown_token_refuses_even_when_a_good_one_is_present(self) -> None:
        """A half valid list is a typo, and a typo must not quietly run the good half."""
        tool = self.tool
        for spec, name, accepted in (("hardware,naive", "voxel backend", tool.BACKEND_TOKENS),
                                     ("voxel_brick,bricks", "voxel granularity",
                                      tool.GRANULARITY_TOKENS)):
            with self.subTest(spec=spec):
                with self.assertRaises(tool.UsageError) as caught:
                    tool.parse_token_list(spec, accepted, name)
                self.assertIn(name, str(caught.exception))

    def test_empty_list_refuses_instead_of_running_no_cells(self) -> None:
        tool = self.tool
        for spec in ("", " , ", ",,"):
            with self.subTest(spec=spec):
                with self.assertRaises(tool.UsageError):
                    tool.parse_token_list(spec, tool.GRANULARITY_TOKENS, "voxel granularity")

    def test_main_returns_usage_before_touching_the_device(self) -> None:
        """Exit 1 with the named spellings, and no device, asset or frame involved."""
        tool = self.tool
        cases = ([["--granularity", "brick"], "voxel_brick"],
                 [["--backend", "boxes"], "hardware"],
                 [["--granularity", ""], "expected one or more of"])
        for argv, hint in cases:
            with self.subTest(argv=argv):
                code, text = _quiet_main(tool, argv)
                self.assertEqual(code, tool.EXIT_USAGE)
                self.assertIn(hint, text, "the refusal must print the spelling that works")
                self.assertEqual(len(text.strip().splitlines()), 1,
                                 "a usage refusal is one line: %r" % text)
                self.assertTrue(text.strip().isascii(), "and it is ASCII")

    def test_offered_names_follow_the_render_layer(self) -> None:
        """The tool validates against the owner of the names, not a copy it could outlive."""
        tool = self.tool
        self.assertEqual(tool.offered_names("voxel_granularities", ("nope",)),
                         list(tool.GRANULARITY_TOKENS))
        self.assertEqual(tool.offered_names("voxel_backends", ("nope",)),
                         list(tool.BACKEND_TOKENS))
        self.assertEqual(tool.offered_names("not_a_getter", ("fallback",)), ["fallback"])

    def test_a_module_level_sequence_is_read_too(self) -> None:
        """``ALL_CHANNELS`` is a list in ``channels.py``, not a getter, and it is the authority."""
        from atreeviewer.render import channels as channels_module

        self.assertEqual(self.tool.offered_names("ALL_CHANNELS", ("nope",)),
                         [str(name) for name in channels_module.ALL_CHANNELS])

    def test_the_channel_list_comes_from_the_channel_owner(self) -> None:
        tool = self.tool
        names = tool.offered_channels()
        self.assertIn("vertex_normal", names, "the session's own default must be askable")
        self.assertIn("base_color", names, "the albedo view is the only material a PNG can show")

    def test_a_retired_channel_name_is_refused_with_the_name_that_works(self) -> None:
        """``shade`` was deleted from the channel table; a sweep must not run on a ghost."""
        tool = self.tool
        self.assertNotIn("shade", tool.offered_channels())
        with self.assertRaises(tool.UsageError) as caught:
            tool.parse_token_list("shade", tool.offered_channels(), "visualization channel",
                                  tool.CHANNEL_FOOTGUNS)
        message = str(caught.exception)
        self.assertIn("base_color", message)
        self.assertEqual(len(message.splitlines()), 1)
        code, text = _quiet_main(tool, ["--channel", "shade"])
        self.assertEqual(code, tool.EXIT_USAGE)
        self.assertIn("base_color", text)

    def test_the_channel_group_names_what_a_png_can_show(self) -> None:
        """An attribute channel has no material in it, and that is a fact the tool must know."""
        tool = self.tool
        self.assertEqual(tool.channel_group("vertex_normal"), "attribute")
        self.assertEqual(tool.channel_group("base_color"), "material")
        self.assertEqual(tool.channel_group("no_such_channel"), "unknown")
        self.assertEqual(tool.channel_group(None), "unknown")


class SweepShapeTest(unittest.TestCase):
    """A row per picture, not a row per label a caller happened to type.

    The mesh arm cannot move a voxel switch, so crossing it anyway would print identical rows as
    if they were four measurements -- the same shape as the refused-token sweep, arriving from the
    other side. The voxel arm gets the real cross product and every cell has to bring back the
    token it asked for.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def test_the_mesh_arm_is_not_crossed_with_the_voxel_switches(self) -> None:
        tool = self.tool
        self.assertEqual(tool.sweep_axes("mesh", list(tool.BACKEND_TOKENS),
                                         list(tool.GRANULARITY_TOKENS)), [(None, None)])

    def test_the_voxel_arm_gets_the_full_cross_product(self) -> None:
        tool = self.tool
        cells = tool.sweep_axes("voxel0", list(tool.BACKEND_TOKENS),
                               list(tool.GRANULARITY_TOKENS))
        self.assertEqual(cells, [("hardware", "voxel"), ("hardware", "voxel_brick"),
                                ("compute", "voxel"), ("compute", "voxel_brick")])

    def test_a_one_token_axis_stays_one_cell_per_arm(self) -> None:
        tool = self.tool
        self.assertEqual(tool.sweep_axes("voxel0", ["compute"], ["voxel"]), [("compute", "voxel")])
        self.assertEqual(len(tool.sweep_axes("voxel0", ["compute"],
                                             list(tool.GRANULARITY_TOKENS))), 2)

    def test_the_table_prints_the_token_asked_and_the_token_used(self) -> None:
        """Both spellings of "this lever moved" have to be visible without opening the JSON."""
        tool = self.tool
        record = {"arm": "voxel0", "arp": "off", "backend": "hardware",
                  "granularity": "voxel_brick", "node_set": "leaves", "items": 146, "rows": 2,
                  "nodes_skipped_by_arm": 0, "triangles": 0, "voxels": 2336559,
                  "settings": {"voxel_granularity": {"requested": "voxel_brick",
                                                     "accepted": True, "applied": True,
                                                     "pending": False, "error": ""}},
                  "timings": [{"width": 640, "height": 360, "gpu_ms_median": 1.0,
                               "gpu_ms_min": 0.9, "gpu_ms_max": 1.1, "gpu_ms_p95": 1.05,
                               "cpu_render_ms_median": 2.0, "pass_ms_median": {},
                               "wall_ms_per_frame": 2.0,
                               "renderer_state": {"available": True, "voxel_backend": "hardware",
                                                  "voxel_granularity": "voxel_brick"}}]}
        table = tool.format_table([record], 5.0)
        self.assertIn("hardware", table)
        self.assertIn("voxel_brick", table, "the token the cell asked for must be on the row")
        self.assertIn("hardware+voxel_brick", table,
                      "the frame-used column must echo the renderer, not the request")
        self.assertEqual(tool._setting_cell(record), "accepted")
        self.assertEqual(tool._used_cell(record["timings"][0]), "hardware+voxel_brick")

    def test_a_refused_verb_shows_in_its_own_column(self) -> None:
        tool = self.tool
        record = {"arm": "voxel0", "backend": "compute", "granularity": "voxel_brick",
                  "settings": {"voxel_granularity": {"requested": "voxel_brick",
                                                     "accepted": False, "applied": False,
                                                     "pending": False,
                                                     "error": "unknown value"}}}
        self.assertEqual(tool._setting_cell(record), "REFUSED:voxel_granularity")
        record["settings"]["voxel_granularity"].update({"accepted": True, "applied": False,
                                                        "pending": False})
        self.assertEqual(tool._setting_cell(record), "NOT REACHED:voxel_granularity")
        self.assertEqual(tool._used_cell({}), "unreported")

    def test_a_row_that_drew_no_voxels_says_so_in_the_used_column(self) -> None:
        """The mesh arm sweeps nothing, so its renderer's voxel tokens are not a confirmation.

        A mesh frame still has a renderer sitting in the default voxel state, and echoing
        "hardware+voxel" on that row is the same shape of lie as the sweep that printed the token it
        asked for: it reads as a lever that agreed with itself. The row drew no voxels at all, so the
        column has to say that instead of implying a switch was taken and honoured.
        """
        tool = self.tool
        record = {"arm": "mesh", "arp": "off", "backend": "n/a", "granularity": "n/a",
                  "node_set": "leaves", "items": 146, "rows": 3, "triangles": 8074793,
                  "voxels": 0, "nodes_skipped_by_arm": 0, "settings": {},
                  "timings": [{"width": 640, "height": 360, "gpu_ms_median": 1.8,
                               "gpu_ms_min": 1.7, "gpu_ms_max": 2.0, "gpu_ms_p95": 1.9,
                               "cpu_render_ms_median": 2.0, "pass_ms_median": {},
                               "wall_ms_per_frame": 2.2,
                               "renderer_state": {"available": True, "voxel_backend": "hardware",
                                                  "voxel_granularity": "voxel"}}]}
        table = tool.format_table([record], 5.0)
        self.assertIn("hardware+voxel (no voxels)", table,
                      "the mesh row echoed the renderer's voxel state as if it had swept it")
        self.assertEqual(tool._used_label(record, record["timings"][0]),
                         "hardware+voxel (no voxels)")
        voxel = dict(record, arm="voxel0", voxels=2336559)
        self.assertEqual(tool._used_label(voxel, voxel["timings"][0]), "hardware+voxel",
                         "a row that did draw voxels keeps the bare token as its proof")


# -----------------------------------------------------------------------------
# driving the session verbs, which is the only way a lever can be proved accepted
# -----------------------------------------------------------------------------


class _SwitchSession(object):
    """A session that answers the setting verbs the way the CLI does, with no renderer inside.

    The reply shape is the real one: ``(accepted, name, reply, seconds, error)`` with ``applied``
    and ``pending`` inside the reply, because those two flags are the difference between "the
    session stored it" and "the object that will draw this frame took it".
    """

    def __init__(self, refusals=(), applied=True, pending=False, channel_reply=None):
        self.lines = []
        self.refusals = set(refusals)
        self.applied = applied
        self.pending = pending
        self.channel_reply = channel_reply

    def run_line(self, line):
        self.lines.append(line)
        words = line.split()
        verb = words[0]
        if verb in self.refusals:
            return [(False, verb, {}, 0.0,
                     "unknown value '%s' for %s" % (words[-1], verb))]
        if verb == "arp":
            value = words[-1] == "true"
            return [(True, "arp", {"applied": self.applied, "pending": self.pending,
                                   "enabled": value, "renderer": "ViewerRenderer"}, 0.0, "")]
        if verb == "channel":
            if self.channel_reply is not None:
                return [(True, "channel", {"applied": True, "pending": False,
                                           "channel": self.channel_reply}, 0.0, "")]
            return [(True, "channel", {"applied": self.applied, "pending": self.pending,
                                       "channel": words[-1]}, 0.0, "")]
        return [(True, verb, {"applied": self.applied, "pending": self.pending,
                              verb: words[-1], "renderer": "ViewerRenderer"}, 0.0, "")]


class SessionSwitchDriveTest(unittest.TestCase):
    """Every swept setting goes through the typed grammar and records the answer verbatim."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def test_every_verb_goes_through_the_cli_grammar(self) -> None:
        session = _SwitchSession()
        lanes = self.tool.drive_session_switches(session, "compute", "voxel_brick",
                                                False, "base_color")
        self.assertEqual(session.lines, ["voxel_backend compute",
                                        "voxel_granularity voxel_brick",
                                        "arp enable false", "channel base_color"],
                         "the sweep has to drive the same lines a person would type")
        self.assertEqual(sorted(lanes), ["arp_enable", "channel", "voxel_backend",
                                        "voxel_granularity"])
        for verb in ("voxel_backend", "voxel_granularity"):
            self.assertEqual(lanes[verb]["requested"],
                             "compute" if verb == "voxel_backend" else "voxel_brick")
            self.assertTrue(lanes[verb]["accepted"], lanes)
            self.assertTrue(lanes[verb]["applied"], "a verb that never reached a renderer is a "
                                                   "cell measuring the default")
            self.assertEqual(lanes[verb]["reply_value"], lanes[verb]["requested"])

    def test_the_arp_verb_is_the_session_switch_not_a_renderer_member(self) -> None:
        """``_finish_renderer_push`` replays the session flag, so only the CLI verb is a setting.

        Writing ``renderer.set_arp_enabled`` here was main's earlier behaviour and it silently
        lost: the next push overwrote the choice with the session's value, so an "arp on" row
        timed an arp-off frame.
        """
        session = _SwitchSession()
        lanes = self.tool.drive_session_switches(session, arp_mode=True)
        self.assertIn("arp enable true", session.lines)
        self.assertEqual(lanes["arp_enable"]["requested"], "true")
        self.assertTrue(lanes["arp_enable"]["accepted"])
        self.assertEqual(lanes["arp_enable"]["reply_value"], "True")
        self.assertEqual(self.tool.drive_session_switches(session), {},
                         "an arp_mode of None means this cell asks for no ARP move")
        self.assertEqual(session.lines, ["arp enable true"], "no verb was invented for it")

    def test_a_refusal_is_recorded_with_the_sentence_that_refused_it(self) -> None:
        session = _SwitchSession(refusals=("voxel_granularity",))
        lanes = self.tool.drive_session_switches(session, "hardware", "voxel_brick")
        self.assertTrue(lanes["voxel_backend"]["accepted"])
        self.assertFalse(lanes["voxel_granularity"]["accepted"],
                         "a refused token leaves the default in place, so the cell is a lie")
        self.assertIn("unknown value 'voxel_brick'", lanes["voxel_granularity"]["error"])
        self.assertEqual(len(lanes["voxel_granularity"]["error"].splitlines()), 1)

    def test_an_unbound_renderer_reports_pending_not_applied(self) -> None:
        """``pending`` is what an unbound session says, and the renderer readback outranks it.

        A CLI reply only ever names the session. The cell's proof is what the renderer that draws
        the frame reports, so a lane that merely says "queued" while the renderer answers a
        different token is a defect, and a lane that reached nothing at all is one on its own.
        """
        tool = self.tool
        session = _SwitchSession(applied=False, pending=True)
        lanes = tool.drive_session_switches(session, "compute", "voxel")
        for lane in lanes.values():
            self.assertFalse(lane["applied"])
            self.assertTrue(lane["pending"],
                            "an unbound session says pending, never applied")
        record = {"arm": "voxel0", "arp": "off", "node_set": "leaves", "items": 146,
                  "rows": 2, "triangles": 0, "voxels": 100, "nodes_skipped_by_arm": 0,
                  "materials": {}, "settings": lanes,
                  "backend": "compute", "granularity": "voxel"}
        stale = _clean_timing(tool, "hardware", "voxel")
        defects = tool.cell_defects(record, stale)
        self.assertTrue(any("backend 'hardware'" in line for line in defects),
                        "a queued verb over a renderer on the old token is the silent default: %s"
                        % defects)
        record["settings"]["voxel_granularity"].update({"applied": False, "pending": False})
        self.assertTrue(any("never reached a renderer" in line
                            for line in tool.cell_defects(record, stale)))

    def test_a_mesh_cell_drives_no_voxel_verbs(self) -> None:
        session = _SwitchSession()
        lanes = self.tool.drive_session_switches(session, None, None, False, "base_color")
        self.assertEqual(sorted(lanes), ["arp_enable", "channel"])
        self.assertEqual(session.lines, ["arp enable false", "channel base_color"])

    def test_binding_a_renderer_needs_a_session_that_has_one(self) -> None:
        """Without the bind, ``applied`` can only ever say pending -- so say so loudly."""
        tool = self.tool

        class _NoMember(object):
            pass

        with self.assertRaises(tool.ProbeError):
            tool.bind_renderer(_NoMember(), object())

        class _HasMember(object):
            renderer = None

        holder = _HasMember()
        marker = object()
        tool.bind_renderer(holder, marker)
        self.assertIs(holder.renderer, marker)


class ExitCodeContractTest(unittest.TestCase):
    """The verdict door grew a state; the six codes it already had keep their numbers."""

    def test_the_new_code_extends_the_contract_without_renumbering(self) -> None:
        tool = _load_tool()
        self.assertEqual([tool.EXIT_OK, tool.EXIT_USAGE, tool.EXIT_INTERNAL,
                         tool.EXIT_OVER_CEILING, tool.EXIT_NO_ROOM, tool.EXIT_NO_MATERIALS,
                         tool.EXIT_INVALID_CELLS], [0, 1, 2, 3, 4, 5, 6])
        codes = [tool.EXIT_OK, tool.EXIT_USAGE, tool.EXIT_INTERNAL, tool.EXIT_OVER_CEILING,
                 tool.EXIT_NO_ROOM, tool.EXIT_NO_MATERIALS, tool.EXIT_INVALID_CELLS]
        self.assertEqual(len(set(codes)), len(codes),
                         "a caller reads these numbers, so two states may not share one")

    def test_the_swept_tokens_are_the_grammar_the_product_ships(self) -> None:
        """These two tuples are a claim about the CLI, and a stale copy must be caught here."""
        tool = _load_tool()
        self.assertEqual(tool.BACKEND_TOKENS,
                         tuple(tool.offered_names("voxel_backends", tool.BACKEND_TOKENS)))
        self.assertEqual(tool.GRANULARITY_TOKENS,
                         tuple(tool.offered_names("voxel_granularities",
                                                  tool.GRANULARITY_TOKENS)))
        self.assertNotIn("brick", tool.GRANULARITY_TOKENS)


def _lane(value, accepted=True, applied=True, pending=False):
    """One setting lane in the shape :func:`drive_session_switches` writes."""
    return {"requested": value, "accepted": accepted, "applied": applied, "pending": pending,
            "error": "" if accepted else "the grammar refused that token"}


def _clean_timing(tool, backend, granularity):
    """A timing whose every evidence lane agrees with the cell that asks for it."""
    return {"width": 1280, "height": 720, "gpu_ms_median": 1.5, "gpu_ms_min": 1.4,
            "gpu_ms_max": 1.6, "gpu_ms_p95": 1.55, "cpu_render_ms_median": 2.0,
            "wall_ms_per_frame": 2.0, "pass_ms_median": {},
            "renderer_state": {"available": True, "voxel_backend": backend,
                               "voxel_granularity": granularity},
            "renderer_declines": {"voxel_fallbacks": 0},
            "channel_drawn": {"drawn_as": "base_color"},
            "picture": {"coverage": 0.2, "covered_pixels": 184320,
                        "distinct_rgb_levels": 900, "black_fraction": 0.0,
                        "all_one_colour": False, "transparent_fraction": 0.0,
                        "transparent_pixels": 0, "png": "frame.png"}}



# -----------------------------------------------------------------------------
# the acceptance grid: every way a cell could pass without being the criteria
# -----------------------------------------------------------------------------


class _AuditController(object):
    """A controller whose rows answer the container's questions, with no asset loaded.

    ``representations(node)`` answers in the STORED order, which is the only thing
    :func:`drawn_rep_audit` has to decide whether a row is LOD0. Node 1 stores its voxel levels
    finest first, as ``cli/protocol.py`` says the container does; node 2 stores them the other way
    round, so a pick that read "the first voxel row" off the wrong node is visible.
    """

    ROWS = {0: {"num_tris": 10, "num_voxels": 0, "num_verts": 4, "vox": False},
            1: {"num_tris": 0, "num_voxels": 7, "num_verts": 0, "vox": True},
            4: {"num_tris": 0, "num_voxels": 3, "num_verts": 0, "vox": True},
            7: {"num_tris": 5, "num_voxels": 0, "num_verts": 3, "vox": False},
            9: {"num_tris": 0, "num_voxels": 0, "num_verts": 0, "vox": False}}
    ORDER = {1: [0, 1, 4], 2: [4, 1, 0]}

    class _Resource(object):
        def representation(self, index):
            return _AuditController.ROWS[int(index)]

    resource = _Resource()

    def representations(self, node):
        return [{"representation_index": int(rid),
                 "kind": "voxel" if bool(self.ROWS[int(rid)].get("vox")) else "mesh",
                 "is_voxel": bool(self.ROWS[int(rid)].get("vox"))}
                for rid in self.ORDER.get(int(node), [])]


def _audit_of(arm, triangles, voxels, **over):
    """The audit lane of a clean cell, with the caller's overrides applied."""
    audit = {"items": 146, "nodes": 146, "rows": 3, "complete": True,
             "mesh_items": 146 if arm == "mesh" else 0,
             "voxel_items": 0 if arm == "mesh" else 146,
             "other_items": 0, "zero_store_items": 0,
             "instanced_triangles": triangles, "instanced_voxels": voxels,
             "instanced_vertices": triangles or voxels,
             "lod0_checked_items": 0 if arm == "mesh" else 146,
             "lod0_first_items": 0 if arm == "mesh" else 146,
             "lod0_finest_items": 0 if arm == "mesh" else 146,
             "bad_nodes": []}
    audit.update(over)
    return audit


def _acceptance_cell(tool, arm, backend, granularity, triangles, voxels, **over):
    """A cell that clears every guard, so each test below can break exactly one of them."""
    record = {"arm": arm, "arp": "off", "backend": backend, "granularity": granularity,
              "node_set": "leaves", "nodes_named": 146, "nodes_arm_can_draw": 146,
              "nodes_skipped_by_arm": 0, "items": 146, "items_after_settings": 146,
              "rows": 3, "triangles": triangles, "voxels": voxels, "materials": {},
              "materials_bound": 2, "material_rows": 2, "acceptance_picture": True,
              "draw_verbs": {"how": "cli", "lines": 2, "planned": 146,
                             "lanes": {"pick 1": _lane("rep:0"), "node draw": _lane("1 2")}},
              "draw_audit": _audit_of(arm, triangles, voxels, **(over.get("_audit") or {})),
              "settings": ({"channel": _lane("base_color")} if arm == "mesh" else
                           {"voxel_backend": _lane(backend),
                            "voxel_granularity": _lane(granularity),
                            "channel": _lane("base_color")})}
    timing = _clean_timing(tool, backend, granularity)
    timing.update({"gpu_ms_encoder_mode": "frame-encoder",
                   "gpu_ms_encoders": ["atree-frame"],
                   "submission_span_ms_median": 1.6, "pushed_items": 146,
                   "pushed_nodes": 146, "pushed_rows": 3, "repeat": 1,
                   "frame_encoder_labels": [["atree-frame"], ["atree-frame"]],
                   "acceptance_picture": True,
                   "renderer_state": {"available": True, "voxel_backend": backend,
                                      "voxel_granularity": granularity}})
    record.update({k: v for k, v in over.items()
                   if not str(k).startswith("_") and k != "draw_audit"})
    timing.update(over.get("_timing") or {})
    for key, value in (over.get("_settings") or {}).items():
        record["settings"][key] = value
    return record, timing


def _mesh_cell(tool, **over):
    over.pop("backend", None)
    over.pop("granularity", None)
    return _acceptance_cell(tool, "mesh", "n/a", "n/a", 8074793, 0, **over)


def _voxel_cell(tool, **over):
    backend = over.pop("backend", "hardware")
    granularity = over.pop("granularity", "voxel")
    return _acceptance_cell(tool, "voxel0", backend, granularity, 0, 2336559, **over)


class AcceptanceGridTest(unittest.TestCase):
    """The four cells the owner named, held to the letter of the criteria.

    No GPU: every rule here is a claim about a RECORD, so the holes are shut by hand built cells. The
    shape of each is the same -- the millisecond column is fine and the frame underneath it is not,
    which is twice now how this project reported a pass under 5 ms.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def assert_refused(self, record, timing, want):
        defects = self.tool.cell_defects(record, timing)
        self.assertTrue(any(want in line for line in defects),
                        "no cell_defect named %r in %s" % (want, defects))
        self.assertFalse(self.tool.cell_certified(record, timing, 5.0))
        state, why = self.tool.acceptance_cell_state(record, timing, 5.0)
        self.assertNotEqual(state, "PASS", "the acceptance grid called this a pass")
        self.assertTrue(any(want in line for line in why),
                        "acceptance did not refuse it: %s" % why)

    def test_the_two_clean_cells_pass(self) -> None:
        for maker in (_mesh_cell, _voxel_cell):
            with self.subTest(arm=maker.__name__):
                record, timing = maker(self.tool)
                self.assertEqual(self.tool.cell_defects(record, timing), [])
                state, why = self.tool.acceptance_cell_state(record, timing, 5.0)
                self.assertEqual(state, "PASS", why)

    # ---- the arm label has to describe the rows --------------------------------

    def test_a_mesh_cell_that_drew_voxel_rows_is_refused(self) -> None:
        """The hole the brief named. There is no ``voxel_granularity mesh`` to ask for.

        ``render/channels.py`` offers ``voxel`` and ``voxel_brick`` only, so a mesh-only arm exists
        solely as 146 named representations, and a pick that did not land leaves the node on the row
        the session last held -- a voxel frame, priced like one, labelled mesh.
        """
        record, timing = _mesh_cell(self.tool, _audit={
            "mesh_items": 0, "voxel_items": 146, "instanced_triangles": 0,
            "instanced_voxels": 2336559})
        self.assert_refused(record, timing, "labelled mesh")

    def test_a_voxel_cell_that_drew_mesh_rows_is_refused(self) -> None:
        record, timing = _voxel_cell(self.tool, _audit={
            "mesh_items": 146, "voxel_items": 0, "instanced_triangles": 8074793,
            "instanced_voxels": 0})
        self.assert_refused(record, timing, "labelled voxel0")

    def test_a_voxel_cell_that_drew_a_coarser_level_is_refused(self) -> None:
        """LOD0 is the stored FIRST row and the row holding the most voxels; either half can fail."""
        for over, want in (({"lod0_first_items": 140}, "did not draw LOD0"),
                           ({"lod0_finest_items": 140}, "coarser than the finest")):
            with self.subTest(want=want):
                record, timing = _voxel_cell(self.tool, _audit=over)
                self.assert_refused(record, timing, want)

    def test_a_row_that_stores_nothing_cannot_fill_a_draw_set(self) -> None:
        """146 items is not 146 things drawn when some of them are empty proxy rows."""
        record, timing = _mesh_cell(self.tool, _audit={"zero_store_items": 9,
                                                       "bad_nodes": [3, 7, 11]})
        self.assert_refused(record, timing, "store no vertices")

    def test_a_draw_set_counted_before_the_push_is_refused(self) -> None:
        """The failure the brief was burned by twice: a clean number over a frame of nothing."""
        cases = (({"_timing": {"pushed_items": 0}}, "never reached the renderer"),
                 ({"_timing": {"pushed_items": 140}}, "never reached the renderer"),
                 ({"_timing": {"pushed_nodes": 1}}, "instances collide"),
                 ({"items_after_settings": 0}, "different set"))
        for over, want in cases:
            with self.subTest(want=want, over=sorted(str(k) for k in over)):
                record, timing = _mesh_cell(self.tool, **over)
                self.assert_refused(record, timing, want)

    def test_a_refused_pick_verb_is_a_defect(self) -> None:
        record, timing = _mesh_cell(self.tool)
        record["draw_verbs"]["lanes"]["pick 1"] = _lane("rep:0", accepted=False)
        self.assert_refused(record, timing, "draw verbs through the CLI grammar were refused")

    def test_a_subset_of_the_146_is_refused(self) -> None:
        for over in ({"items": 145}, {"nodes_arm_can_draw": 145}, {"nodes_named": 145}):
            with self.subTest(over=sorted(over)):
                record, timing = _mesh_cell(self.tool, **over)
                self.assertTrue(self.tool.cell_defects(record, timing),
                                "a partial set must not certify: %s" % over)
                self.assertFalse(self.tool.cell_certified(record, timing, 5.0))

    # ---- the number has to be the whole frame, from a device timestamp ---------

    def test_a_fallback_encoder_span_is_not_a_frame_time(self) -> None:
        """``gpu_ms`` falls back to max(one span per encoder), which prices part of a frame."""
        record, timing = _mesh_cell(self.tool, _timing={"gpu_ms_encoder_mode": "fallback"})
        self.assert_refused(record, timing, "slice of the frame")

    def test_a_cell_whose_frames_mix_two_brackets_is_refused(self) -> None:
        record, timing = _mesh_cell(self.tool, _timing={"gpu_ms_encoder_mode": "mixed"})
        self.assert_refused(record, timing, "mixes two pipelines")

    def test_an_unrecorded_bracket_passes_a_sweep_and_fails_the_grid(self) -> None:
        """Unrecorded is not proven -- but an acceptance cell refuses the gap instead of passing it."""
        record, timing = _mesh_cell(self.tool, _timing={"gpu_ms_encoder_mode": "unrecorded"})
        self.assertEqual(self.tool.frame_span_defects(record, timing), [])
        state, why = self.tool.acceptance_cell_state(record, timing, 5.0)
        self.assertEqual(state, "INVALID")
        self.assertTrue(any("device bracket" in line for line in why), why)

    def test_work_outside_the_bracket_voids_the_number(self) -> None:
        record, timing = _mesh_cell(self.tool, _timing={"submission_span_ms_median": 9.0})
        self.assert_refused(record, timing, "whole submission is")

    def test_a_bracket_that_never_moved_is_not_a_measurement(self) -> None:
        record, timing = _mesh_cell(self.tool, _timing={"gpu_ms_median": 0.0,
                                                        "gpu_ms_max": 0.0, "gpu_ms_min": 0.0})
        self.assert_refused(record, timing, "came back as 0.000 ms")

    def test_a_frame_of_three_colours_is_not_a_picture(self) -> None:
        """Coverage can be a fifth of the frame with nothing recognisable in it."""
        record, timing = _mesh_cell(self.tool, _timing={"picture": {
            "coverage": 0.3, "black_fraction": 0.0, "distinct_rgb_levels": 3,
            "all_one_colour": False, "transparent_fraction": 0.0, "png": "f.png"}})
        self.assert_refused(record, timing, "distinct colours")

    def test_the_colour_floor_is_above_one(self) -> None:
        self.assertGreater(self.tool.MIN_DISTINCT_COLOURS, 1)

    # ---- the grid refuses the levers an owner retired -------------------------

    def test_brick_and_compute_are_not_answers_to_the_ceiling(self) -> None:
        for backend, granularity in (("hardware", "voxel_brick"), ("compute", "voxel")):
            with self.subTest(backend=backend, granularity=granularity):
                record, timing = _voxel_cell(self.tool, backend=backend,
                                             granularity=granularity)
                timing["renderer_state"] = {"available": True, "voxel_backend": backend,
                                            "voxel_granularity": granularity}
                self.assertEqual(self.tool.cell_defects(record, timing), [],
                                 "the lever itself was honoured, so only the grid should refuse it")
                state, why = self.tool.acceptance_cell_state(record, timing, 5.0)
                self.assertEqual(state, "INVALID", why)

    def test_repeat_arp_on_and_the_wide_node_set_are_not_the_criteria(self) -> None:
        cases = ({"_timing": {"repeat": 8}}, {"arp": "on"}, {"node_set": "all"},
                 {"_timing": {"acceptance_picture": False}}, {"materials_bound": 0})
        for over in cases:
            with self.subTest(over=sorted(str(k) for k in over)):
                record, timing = _mesh_cell(self.tool, **over)
                state, _why = self.tool.acceptance_cell_state(record, timing, 5.0)
                self.assertEqual(state, "INVALID", "%s is not an acceptance cell" % over)

    def test_a_cell_that_was_never_audited_is_not_a_measurement(self) -> None:
        record, timing = _mesh_cell(self.tool)
        record.pop("draw_audit")
        state, why = self.tool.acceptance_cell_state(record, timing, 5.0)
        self.assertEqual(state, "INVALID")
        self.assertTrue(any("never audited" in line for line in why), why)

    # ---- the grid itself ------------------------------------------------------

    def test_the_grid_is_four_cells_two_arms_two_sizes(self) -> None:
        keys = self.tool.acceptance_required_cells(self.tool.ACCEPTANCE_ARMS,
                                                   [(1280, 720), (1920, 1080)])
        self.assertEqual(keys, ["mesh 1280x720", "mesh 1920x1080",
                                "voxel0 1280x720", "voxel0 1920x1080"])

    def test_the_pins_are_the_criteria_as_written(self) -> None:
        self.assertEqual(self.tool.ACCEPTANCE_CEILING_MS, 5.0)
        self.assertEqual(self.tool.ACCEPTANCE_LEAF_NODES, 146)
        self.assertEqual(self.tool.ACCEPTANCE_NODE_SET, "leaves")
        self.assertEqual(self.tool.ACCEPTANCE_ARP, "off")
        self.assertEqual(self.tool.ACCEPTANCE_ASSET, "D")
        self.assertEqual(self.tool.ACCEPTANCE_GRANULARITY, "voxel")
        self.assertEqual(self.tool.ACCEPTANCE_BACKEND, "hardware")
        self.assertEqual(self.tool.ACCEPTANCE_ARMS, ("mesh", "voxel0"))
        self.assertEqual(self.tool.ACCEPTANCE_ARP_ON_CEILING_MS, 2.5)
        self.assertNotIn("mesh", self.tool.GRANULARITY_TOKENS)

    def test_a_missing_cell_leaves_by_the_invalid_door(self) -> None:
        cells = []
        for width, height in ((1280, 720), (1920, 1080)):
            record, timing = _mesh_cell(self.tool)
            timing["width"], timing["height"] = width, height
            cells.append((record, timing))
        lines, gaps, payload = self.tool.acceptance_report(
            [r for r, _t in cells], [(r, t, []) for r, t in cells], ("mesh", "voxel0"),
            [(1280, 720), (1920, 1080)], 5.0)
        self.assertEqual(payload["pass_count"], 2)
        self.assertFalse(payload["complete"])
        self.assertEqual(self.tool.acceptance_exit(payload), self.tool.EXIT_INVALID_CELLS)
        self.assertEqual(sum(1 for gap in gaps if "never produced" in gap), 2)
        self.assertEqual(sum(1 for line in lines if "MISSING" in line), 2)

    def test_a_full_grid_of_fast_cells_is_the_pass(self) -> None:
        cells = []
        for arm, maker in (("mesh", _mesh_cell), ("voxel0", _voxel_cell)):
            for size in ((1280, 720), (1920, 1080)):
                record, timing = maker(self.tool)
                timing["width"], timing["height"] = size
                cells.append((record, timing, []))
        lines, gaps, payload = self.tool.acceptance_report(
            [r for r, _t, _d in cells], cells, ("mesh", "voxel0"),
            [(1280, 720), (1920, 1080)], 5.0)
        self.assertEqual(payload["pass_count"], 4)
        self.assertTrue(payload["complete"], gaps)
        self.assertIsNone(self.tool.acceptance_exit(payload))
        self.assertEqual(gaps, [])
        self.assertEqual(sum(1 for line in lines if "PASS" in line), 4)

    def test_a_certified_cell_over_the_ceiling_is_a_breach_not_a_defect(self) -> None:
        cells = []
        for arm, maker in (("mesh", _mesh_cell), ("voxel0", _voxel_cell)):
            for size in ((1280, 720), (1920, 1080)):
                record, timing = maker(self.tool)
                timing["width"], timing["height"] = size
                if arm == "voxel0":
                    timing["gpu_ms_median"] = 5.9
                cells.append((record, timing, []))
        _lines, gaps, payload = self.tool.acceptance_report(
            [r for r, _t, _d in cells], cells, ("mesh", "voxel0"),
            [(1280, 720), (1920, 1080)], 5.0)
        self.assertEqual(payload["pass_count"], 2)
        self.assertEqual(self.tool.acceptance_exit(payload), self.tool.EXIT_OVER_CEILING)
        self.assertTrue(any("not under" in gap for gap in gaps), gaps)

    def test_two_cells_on_one_acceptance_key_are_invalid(self) -> None:
        cells = []
        for _ in range(2):
            record, timing = _mesh_cell(self.tool)
            cells.append((record, timing, []))
        for _ in range(2):
            record, timing = _voxel_cell(self.tool)
            cells.append((record, timing, []))
        _lines, gaps, payload = self.tool.acceptance_report(
            [r for r, _t, _d in cells], cells, ("mesh", "voxel0"),
            [(1280, 720)], 5.0)
        self.assertFalse(payload["complete"])
        self.assertEqual(self.tool.acceptance_exit(payload), self.tool.EXIT_INVALID_CELLS)
        self.assertTrue(any("one acceptance key" in gap for gap in gaps), gaps)

    def test_the_acceptance_flag_refuses_a_contradiction_before_touching_the_device(self) -> None:
        """A pinned axis the caller typed is a refusal, never a silent override.

        An explicit ``--arp on`` is NOT on this list any more: it aims the same pinned grid at
        the owner's ARP-on ceiling (see acceptance_grid_target), which is the combination the
        2.5 ms ruling needs answered. What stays refused is anything that would leave the grid
        measuring two states at once, a second pose, or an axis the criteria name explicitly.
        """
        bad = (["--acceptance", "--ceiling", "20"],
               ["--acceptance", "--granularity", "voxel_brick"],
               ["--acceptance", "--backend", "compute"],
               ["--acceptance", "--arp", "auto"],
               ["--acceptance", "--arp", "both"],
               ["--acceptance", "--fill", "0.8"],
               ["--acceptance", "--node-set", "all"],
               ["--acceptance", "--repeat", "8"],
               ["--acceptance", "--sizes", "320x180"],
               ["--acceptance", "--asset", "C"],
               ["--acceptance", "--channel", "vertex_normal"],
               ["--acceptance", "--arm", "mesh"],
               ["--acceptance", "--allow-untextured"],
               ["--acceptance", "--allow-replica"],
               ["--acceptance", "--direct-draw"],
               ["--acceptance", "mesh", "--arm", "voxel0"])
        for argv in bad:
            with self.subTest(argv=" ".join(argv)):
                code, out = _quiet_main(self.tool, argv)
                self.assertEqual(code, self.tool.EXIT_USAGE, out)
                self.assertIn("--acceptance cannot run with", out)

    def test_the_grid_target_travels_with_the_arp_state_it_pins(self) -> None:
        """--acceptance --arp on is the ARP-on grid at 2.5 ms, not a refusal and not 5.0."""
        arp, ceiling, refusal = self.tool.acceptance_grid_target(None, False)
        self.assertEqual((arp, ceiling, refusal), ("off", 5.0, None))
        arp, ceiling, refusal = self.tool.acceptance_grid_target("off", True)
        self.assertEqual((arp, ceiling, refusal), ("off", 5.0, None))
        arp, ceiling, refusal = self.tool.acceptance_grid_target("on", True)
        self.assertEqual((arp, ceiling, refusal), ("on", 2.5, None))
        for auto in ("auto", "both"):
            arp, _ceiling, refusal = self.tool.acceptance_grid_target(auto, True)
            self.assertEqual(arp, "off")
            self.assertIn("pins ONE ARP state per run", refusal)

    def test_the_budget_arithmetic_names_the_workload_not_a_timing(self) -> None:
        record, _timing = _mesh_cell(self.tool)
        other, _other = _voxel_cell(self.tool)
        lines = self.tool.acceptance_budget_lines(
            [record, other], [(1280, 720), (1920, 1080)])
        joined = "\n".join(lines)
        self.assertIn("no timing taken here", joined)
        self.assertIn("8,074,793 triangles", joined)
        self.assertIn("2,336,559 voxels", joined)
        self.assertIn("ns per triangle", joined)
        self.assertIn("ns per voxel", joined)
        self.assertIn("ns per texel", joined)
        self.assertNotIn("median", joined)


class DrawSetDriverTest(unittest.TestCase):
    """The mesh arm is 146 named representations, driven through the verbs a person types."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    class _Session(object):
        def __init__(self, refuse=()):
            self.lines = []
            self.refuse = list(refuse)

        def run_line(self, line):
            self.lines.append(line)
            for token in self.refuse:
                if token in line:
                    return [(False, "cmd", {}, 0.0, "the grammar refused '%s'" % token)]
            return [(True, "cmd", {"applied": True}, 0.0, "")]

    def test_picks_then_one_draw_line_are_the_verb_sequence(self) -> None:
        session = self._Session()
        lanes = self.tool.drive_draw_set(session, {3: 0, 1: 8, 2: 15})
        self.assertEqual(lanes["how"], "cli")
        self.assertEqual(lanes["lines"], 4)
        self.assertEqual(session.lines, ["pick 1 rep:8", "pick 2 rep:15", "pick 3 rep:0",
                                         "node draw 1 2 3"])
        self.assertTrue(all(lane["accepted"] for lane in lanes["lanes"].values()), lanes)

    def test_a_refused_pick_is_recorded_not_raised(self) -> None:
        lanes = self.tool.drive_draw_set(self._Session(refuse=("rep:8",)), {1: 8, 2: 15})
        self.assertFalse(lanes["lanes"]["pick 1"]["accepted"])
        self.assertIn("the grammar refused", lanes["lanes"]["pick 1"]["error"])
        self.assertTrue(lanes["lanes"]["pick 2"]["accepted"],
                        "one refusal must not stop the rest of the set being asked for")

    def test_an_empty_plan_records_no_lines_rather_than_drawing_everything(self) -> None:
        session = self._Session()
        lanes = self.tool.drive_draw_set(session, {})
        self.assertEqual(lanes["lines"], 0)
        self.assertEqual(session.lines, [], "no nodes means no 'node draw' over an empty list")

    def test_the_member_route_records_that_it_was_the_weaker_route(self) -> None:
        calls = []

        class _Member(object):
            def choose(self, node, ref):
                calls.append(("choose", node, ref))

            def draw_nodes(self, nodes):
                calls.append(("draw_nodes", tuple(nodes)))

        lanes = self.tool.drive_draw_set(_Member(), {1: 8}, direct=True)
        self.assertEqual(lanes["how"], "member")
        self.assertEqual(calls, [("choose", 1, {"representation_index": 8}),
                                 ("draw_nodes", (1,))])


class RepAuditTest(unittest.TestCase):
    """:func:`drawn_rep_audit` asks the container what a row IS, never what the row label says."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def _items(self, *pairs):
        return [{"node": int(n), "representation_index": int(r)} for n, r in pairs]

    def test_mesh_rows_are_counted_as_mesh(self) -> None:
        audit = self.tool.drawn_rep_audit(_AuditController(), self._items((1, 0), (2, 0)),
                                          "mesh")
        self.assertEqual((audit["items"], audit["nodes"], audit["rows"],
                          audit["mesh_items"], audit["voxel_items"],
                          audit["instanced_triangles"]), (2, 2, 1, 2, 0, 20))
        self.assertTrue(audit["complete"])

    def test_a_voxel_row_under_a_mesh_label_shows_as_a_voxel_row(self) -> None:
        audit = self.tool.drawn_rep_audit(_AuditController(), self._items((1, 1)), "mesh")
        self.assertEqual((audit["mesh_items"], audit["voxel_items"],
                          audit["instanced_voxels"]), (0, 1, 7))

    def test_lod0_is_the_stored_first_row_of_that_node(self) -> None:
        """Node 1 stores [mesh, fine, coarse]; node 2 stores [coarse, fine, mesh]."""
        right = self.tool.drawn_rep_audit(_AuditController(), self._items((1, 1)), "voxel0")
        self.assertEqual((right["lod0_checked_items"], right["lod0_first_items"],
                          right["lod0_finest_items"]), (1, 1, 1))
        wrong = self.tool.drawn_rep_audit(_AuditController(), self._items((2, 1)), "voxel0")
        self.assertEqual((wrong["lod0_checked_items"], wrong["lod0_first_items"],
                          wrong["lod0_finest_items"]), (1, 0, 1),
                         "node 2's stored first voxel row is the coarse one")
        coarse = self.tool.drawn_rep_audit(_AuditController(), self._items((2, 4)), "voxel0")
        self.assertEqual((coarse["lod0_first_items"], coarse["lod0_finest_items"]), (1, 0),
                         "the stored first row is not the finest here, so LOD0 was not drawn")

    def test_a_row_the_node_does_not_carry_is_not_attributed_to_the_arm(self) -> None:
        """Row 7 exists in the table but no node lists it, so it is neither mesh nor voxel here."""
        audit = self.tool.drawn_rep_audit(_AuditController(), self._items((1, 7)), "voxel0")
        self.assertEqual(audit["other_items"], 1)
        self.assertEqual((audit["mesh_items"], audit["voxel_items"]), (0, 0))
        self.assertEqual(audit["lod0_checked_items"], 0)

    def test_a_row_the_container_cannot_size_is_a_blank_audit_not_a_zero(self) -> None:
        """An unanswerable record makes the whole audit incomplete rather than reading as empty."""
        audit = self.tool.drawn_rep_audit(_AuditController(), self._items((1, 42)), "voxel0")
        self.assertFalse(audit["complete"])
        self.assertEqual((audit["items"], audit["instanced_triangles"]), (1, 0))

    def test_an_empty_proxy_row_is_counted_as_storing_nothing(self) -> None:
        audit = self.tool.drawn_rep_audit(_AuditController(), self._items((1, 9)), "mesh")
        self.assertEqual(audit["zero_store_items"], 1)
        self.assertEqual(audit["bad_nodes"], [1])

    def test_an_item_the_container_cannot_name_makes_the_audit_incomplete(self) -> None:
        audit = self.tool.drawn_rep_audit(_AuditController(), [{"node": 1}], "mesh")
        self.assertFalse(audit["complete"])


class PushedShapeTest(unittest.TestCase):
    """The push reports its own shape, which is the only count the frame can be read against."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def test_nodes_and_rows_are_counted_apart_from_items(self) -> None:
        shape = self.tool._pushed_shape([{"node": 1, "representation_index": 0},
                                         {"node": 1, "representation_index": 0},
                                         {"node": 2, "representation_index": 3}])
        self.assertEqual(shape, {"items": 3, "nodes": 2, "rows": 2})

    def test_a_malformed_item_costs_nothing_but_an_honest_minus_one(self) -> None:
        shape = self.tool._pushed_shape([{"node": "x"}, {}, {"representation_index": 1}])
        self.assertEqual(shape["items"], 3)
        self.assertEqual(shape["nodes"], 1, "only the unparseable nodes collapse together")


class RowValidityTest(unittest.TestCase):
    """A cell that drew nothing, or whose setting was refused, cannot satisfy the ceiling.

    Both false passes this project already produced came out of the same hole: the number was
    real and the frame was not the scene. One sweep forgot ``draw_nodes`` and reported a
    beautiful, consistent 0.2 ms for a draw set that held nothing; another asked for "brick",
    was refused, and read four copies of the ``voxel`` picture as a 2x lever. These tests hold
    the rules that close those two holes on hand built records, so they run with no GPU at all.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def _cell(self, record_over=None, timing_over=None):
        """A clean ``hardware + voxel_brick`` cell, with the caller's overrides applied."""
        record = {"arm": "voxel0", "arp": "off", "backend": "hardware",
                  "granularity": "voxel_brick", "node_set": "leaves", "nodes_named": 146,
                  "nodes_arm_can_draw": 146, "nodes_skipped_by_arm": 0, "items": 146, "rows": 3,
                  "triangles": 0, "voxels": 2336559, "materials": {},
                  "settings": {"voxel_backend": _lane("hardware"),
                               "voxel_granularity": _lane("voxel_brick"),
                               "channel": _lane("base_color")}}
        timing = _clean_timing(self.tool, "hardware", "voxel_brick")
        record.update(record_over or {})
        timing.update(timing_over or {})
        return record, timing

    def test_a_clean_cell_certifies_the_ceiling(self) -> None:
        record, timing = self._cell()
        self.assertEqual(self.tool.cell_defects(record, timing), [])
        self.assertTrue(self.tool.cell_certified(record, timing, 5.0))

    def test_a_slow_clean_cell_is_a_breach_not_a_defect(self) -> None:
        """The two states must stay separate: one is a measured failure, the other no answer."""
        record, timing = self._cell(None, {"gpu_ms_median": 6.8})
        self.assertEqual(self.tool.cell_defects(record, timing), [])
        self.assertFalse(self.tool.cell_certified(record, timing, 5.0))
        table = self.tool.format_table([dict(record, timings=[timing])], 5.0)
        self.assertIn("NO", table)
        self.assertNotIn("invalid", table.split("arm ")[-1])

    def test_an_empty_draw_cannot_certify_however_fast_the_frame_is(self) -> None:
        """The 0.2 ms sweep: fast because nothing was drawn, so the speed means nothing."""
        for over in ({"items": 0}, {"nodes_skipped_by_arm": 150}):
            with self.subTest(over=sorted(over)):
                record, timing = self._cell(over)
                defects = self.tool.cell_defects(record, timing)
                self.assertTrue(defects, "an empty or partial draw set must report a defect")
                self.assertFalse(self.tool.cell_certified(record, timing, 5.0))
                table = self.tool.format_table([dict(record, timings=[timing])], 5.0)
                self.assertNotIn("yes", table,
                                 "the verdict column must not read as a pass: %s" % table)

    def test_a_frame_that_holds_no_geometry_is_a_defect(self) -> None:
        """Coverage is graded against the background model, so an empty frame says so."""
        for picture in ({"coverage": 0.0}, {"coverage": 0.5, "all_one_colour": True},
                        {"error": "readback failed"}):
            with self.subTest(picture=sorted(picture)):
                record, timing = self._cell(None, {"picture": picture})
                self.assertTrue(self.tool.cell_defects(record, timing))
                self.assertFalse(self.tool.cell_certified(record, timing, 5.0))

    def test_a_refused_setting_is_a_defect_and_is_named(self) -> None:
        record, timing = self._cell({"settings": {
            "voxel_backend": _lane("hardware"),
            "voxel_granularity": _lane("voxel_brick", accepted=False, applied=False)}})
        defects = self.tool.cell_defects(record, timing)
        self.assertTrue(any("voxel_granularity was refused" in line for line in defects),
                        "the refusal has to name the verb: %s" % defects)
        self.assertFalse(self.tool.cell_certified(record, timing, 5.0))
        table = self.tool.format_table([dict(record, timings=[timing])], 5.0)
        self.assertIn("REFUSED:voxel_granularity", table)

    def test_the_frame_used_must_be_the_one_the_cell_asked_for(self) -> None:
        """``renderer.stats()`` outranks the CLI reply, which only ever names the session."""
        record, timing = self._cell(None, {"renderer_state": {
            "available": True, "voxel_backend": "hardware", "voxel_granularity": "voxel"}})
        defects = self.tool.cell_defects(record, timing)
        self.assertTrue(any("granularity 'voxel'" in line for line in defects), defects)
        self.assertFalse(self.tool.cell_certified(record, timing, 5.0))
        table = self.tool.format_table([dict(record, timings=[timing])], 5.0)
        self.assertIn("hardware+voxel ", table,
                      "the table prints the granularity the frame used, not the one asked for")
        self.assertNotIn("yes", table)

    def test_declined_voxel_ranges_invalidate_the_voxel_arm_only(self) -> None:
        """A compute frame that refused its ranges is cheap because it did not draw them."""
        record, timing = self._cell(None, {"renderer_declines": {"voxel_fallbacks": 9}})
        self.assertTrue(self.tool.cell_defects(record, timing))
        self.assertFalse(self.tool.cell_certified(record, timing, 5.0))
        mesh, mesh_timing = self._cell({"arm": "mesh", "backend": "n/a",
                                       "granularity": "n/a", "triangles": 400000, "voxels": 0,
                                       "settings": {"channel": _lane("base_color")}},
                                      {"renderer_declines": {"voxel_fallbacks": 9}})
        self.assertEqual(self.tool.cell_defects(mesh, mesh_timing), [],
                         "a mesh frame draws no voxels, so a voxel decline is not its defect")

    def test_a_black_readback_certifies_nothing(self) -> None:
        """An ARP-on frame of this target reads 98% black, and the sky model calls that covered.

        Measured, not theorised: the ARP-on mesh frame came back with ``coverage`` 1.0000 because
        every pixel, including the missing gradient sky, differs from the background model. Only
        opening the PNG showed a near black image with a faint tree in it, so the darkness has to
        be its own rule or the lit pipeline's cells pass on a number that means the opposite.
        """
        tool = self.tool
        self.assertGreaterEqual(tool.MAX_BLACK_FRACTION, 0.9)
        record, timing = self._cell(None, {"picture": {"coverage": 1.0, "black_fraction": 0.98,
                                                      "distinct_rgb_levels": 4000,
                                                      "all_one_colour": False,
                                                      "png": "frame.png"}})
        defects = tool.cell_defects(record, timing)
        self.assertTrue(any("black" in line for line in defects), defects)
        self.assertTrue(any("cannot photograph" in line for line in defects),
                        "the cell has to report an instrument limit, not a scene fact: %s"
                        % defects)
        self.assertFalse(tool.cell_certified(record, timing, 5.0))
        table = tool.format_table([dict(record, timings=[timing])], 5.0)
        self.assertNotIn("yes", table)
        self.assertEqual(tool._black_cell(timing), "98.0%")
        self.assertEqual(tool._black_cell({}), "?")

    def test_a_channel_the_session_did_not_take_is_a_defect(self) -> None:
        """A cell that asked for the albedo view and was drawn in normals is not its own picture."""
        record, timing = self._cell(None, {"channel_drawn": {"drawn_as": "vertex_normal"}})
        defects = self.tool.cell_defects(record, timing)
        self.assertTrue(any("channel 'vertex_normal'" in line for line in defects), defects)
        self.assertFalse(self.tool.cell_certified(record, timing, 5.0))

    def test_an_unreadable_channel_disqualifies_nothing(self) -> None:
        """Only a module that answers with a name can contradict the cell that asked."""
        record, timing = self._cell(None, {"channel_drawn": None})
        self.assertEqual(self.tool.cell_defects(record, timing), [])
        record, timing = self._cell(None, {"channel_drawn": {"drawn_as": None}})
        self.assertEqual(self.tool.cell_defects(record, timing), [])

    def test_a_refused_material_row_is_a_defect(self) -> None:
        record, timing = self._cell({"materials": {"0": {"accepted": False,
                                                        "error": "no such material file"}}})
        self.assertTrue(any("material row 0" in line
                            for line in self.tool.cell_defects(record, timing)))
        self.assertFalse(self.tool.cell_certified(record, timing, 5.0))

    def test_a_cell_that_was_never_read_back_is_not_a_measurement(self) -> None:
        """A renderer that will not report its switches means the sweep proved nothing."""
        record, timing = self._cell(None, {"renderer_state": {"available": False,
                                                             "error": "stats() raised"}})
        defects = self.tool.cell_defects(record, timing)
        self.assertTrue(any("cannot report" in line for line in defects), defects)
        self.assertFalse(self.tool.cell_certified(record, timing, 5.0))

    def test_the_defect_list_is_printed_in_words(self) -> None:
        """A blank a reader skims past is not a verdict; the reason has to be a sentence."""
        tool = self.tool
        record, timing = self._cell({"items": 0})
        text = tool.defect_lines([dict(record, timings=[timing])])
        self.assertIn("draw set held no node", text)
        clean, clean_timing = self._cell()
        quiet = tool.defect_lines([dict(clean, timings=[clean_timing])])
        self.assertIn("no defect", quiet)
        self.assertIn("cell validity", quiet)

    def _arp_frames(self, *label_sets):
        """A ``frames`` list in the shape :func:`time_frames` writes, one entry per label set."""
        return [{"gpu_ms": 1.5, "encoder_ms": {name: 1.5 for name in names},
                 "encoder_labels": sorted(names)} for names in label_sets]

    def test_an_arp_on_cell_that_never_ran_arp_is_void(self) -> None:
        """The recorded baseline's every arp=on frame held ``atree-frame``, and that is no evidence.

        Measured from the record files: all six ``arp=on`` cells of
        ``tools/gpu_frame_time_baseline.json`` held the shipped encoder in every timed frame and
        never once the ``atree-arp-frame`` one, because ``renderer.py`` hands an ARP frame to
        ``_render_arp`` before it creates ``atree-frame``, and ``stats()["arp"]["enabled"]``
        answers True for a session whose frames fell straight back out of ARP.
        ``FrameProbe.collect`` then keys
        ``gpu_ms`` on the widest span it did see, so the run produced a number instead of an error
        and certified it. The cell has to be void, not quietly reinterpreted.
        """
        tool = self.tool
        record, timing = self._cell({"arp": "on"},
                                    {"frames": self._arp_frames(["atree-frame"],
                                                                ["atree-frame"])})
        defects = tool.cell_defects(record, timing)
        self.assertTrue(any("atree-arp-frame" in line for line in defects), defects)
        self.assertTrue(any("no ARP frame was measured here" in line for line in defects), defects)
        self.assertTrue(any("asked for arp on" in line for line in defects),
                        "the sentence has to name what the cell asked for: %s" % defects)
        self.assertTrue(any("'atree-frame' x2" in line for line in defects),
                        "and what the frames actually held: %s" % defects)
        self.assertFalse(tool.cell_certified(record, timing, 5.0))
        table = tool.format_table([dict(record, timings=[timing])], 5.0)
        self.assertNotIn("yes", table)
        self.assertIn("invalid", table)
        text = tool.defect_lines([dict(record, timings=[timing])])
        self.assertIn("fell back to the shipped path", text)
        code, breach, invalid = tool.run_verdict([(record, timing, defects)], 5.0)
        self.assertEqual(code, tool.EXIT_INVALID_CELLS)
        self.assertEqual(breach, [], "a fallback frame has no milliseconds worth calling a breach")
        self.assertIn("arp=on", invalid[0])

    def test_an_arp_on_cell_with_a_real_arp_frame_certifies(self) -> None:
        """The guard voids a claim, not a pipeline: one genuine ARP frame is what it asks for."""
        record, timing = self._cell({"arp": "on"},
                                    {"frames": self._arp_frames(["atree-arp-frame"],
                                                                ["atree-arp-frame"])})
        self.assertEqual(self.tool.cell_defects(record, timing), [])
        self.assertTrue(self.tool.cell_certified(record, timing, 5.0))
        # A frame of the set that fell back is visible in the lane and does not void the cell:
        # the rule is "at least one ARP frame", and the per-frame counts ride in the JSON so a
        # reader can see the mix rather than being told only that the cell passed.
        mixed, mixed_timing = self._cell({"arp": "on"},
                                         {"frames": self._arp_frames(["atree-frame"],
                                                                     ["atree-arp-frame"])})
        self.assertEqual(self.tool.cell_defects(mixed, mixed_timing), [])
        self.assertEqual(self.tool.frame_encoder_labels(mixed_timing),
                         [["atree-frame"], ["atree-arp-frame"]])

    def test_an_arp_off_cell_that_ran_arp_is_void_too(self) -> None:
        """The symmetric half: a row sold as the shipped path that turns out to hold ARP frames."""
        record, timing = self._cell({"arp": "off"},
                                    {"frames": self._arp_frames(["atree-arp-frame"])})
        defects = self.tool.cell_defects(record, timing)
        self.assertTrue(any("asked for arp off" in line for line in defects), defects)
        self.assertTrue(any("atree-arp-frame" in line for line in defects), defects)
        self.assertFalse(self.tool.cell_certified(record, timing, 5.0))

    def test_the_encoder_rule_waits_on_recorded_evidence_it_does_not_invent(self) -> None:
        """A cell with no per-frame lane says "unrecorded"; it is neither proof nor refutation.

        Two shapes are checked here. A hand built timing with no ``frames`` at all cannot claim an
        ARP frame and cannot be accused of missing one -- the same rule the unreadable channel
        follows -- while a record that keeps ``encoder_ms`` but predates the ``encoder_labels`` lane
        is still judged from the keys it does hold, because those keys are what the probe timed.
        """
        tool = self.tool
        record, timing = self._cell({"arp": "on"})
        self.assertIsNone(tool.frame_encoder_labels(timing))
        self.assertEqual(tool.cell_defects(record, timing), [])
        legacy = [{"gpu_ms": 1.5, "encoder_ms": {"atree-frame": 5.59}}]
        record, timing = self._cell({"arp": "on"}, {"frames": legacy})
        self.assertEqual(tool.frame_encoder_labels(timing), [["atree-frame"]])
        self.assertTrue(any("atree-arp-frame" in line
                            for line in tool.cell_defects(record, timing)))
        record, timing = self._cell({"arp": "none"},
                                    {"frames": self._arp_frames(["atree-frame"])})
        self.assertEqual(tool.cell_defects(record, timing), [],
                         "arp none drove no ARP verb, so it makes no pipeline claim either way")


class ArpPictureIdentityTest(unittest.TestCase):
    """An arp=on PNG whose bytes equal its arp=off twin is the mark of a fallback.

    The recorded baseline stated this as a finding -- "for every arm x size pair the off frame and
    the on frame were pixel-identical, and the timing difference is inside the contention spread" --
    for six pairs in which ARP never ran at all. Equality across a pipeline switch cannot separate
    two pipelines, so the pair is void; the sentence is kept distinct from the encoder one because
    "ARP did not run" and "ARP ran and changed nothing" are different facts to hand on. These cases
    build both cells by hand with real temporary files, so they run with no GPU at all.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def _pair(self, on_payload, off_payload, on_labels=("atree-arp-frame",),
              off_labels=("atree-frame",), size=(640, 360)):
        """Two cells of one arm, one node set and one size, differing only in ``arp``."""
        import tempfile

        staging = tempfile.mkdtemp(prefix="atree_gpu_frame_time_identity_")
        cells = []
        for arp, payload, labels in (("on", on_payload, on_labels),
                                     ("off", off_payload, off_labels)):
            path = os.path.join(staging, "mesh_%s_%dx%d.png" % (arp, size[0], size[1]))
            with open(path, "wb") as handle:
                handle.write(payload)
            record = {"arm": "mesh", "arp": arp, "backend": "n/a", "granularity": "n/a",
                      "node_set": "leaves", "nodes_named": 146, "nodes_skipped_by_arm": 0,
                      "items": 146, "rows": 3, "triangles": 400000, "voxels": 0,
                      "materials": {}, "settings": {"channel": _lane("base_color")}}
            timing = _clean_timing(self.tool, "hardware", "voxel")
            timing["width"], timing["height"] = size
            timing["picture"] = {"coverage": 0.2, "black_fraction": 0.0,
                                 "distinct_rgb_levels": 900, "all_one_colour": False,
                                 "png": path.replace("\\", "/")}
            timing["frames"] = [{"gpu_ms": 1.5, "encoder_ms": {n: 1.5 for n in labels},
                                 "encoder_labels": sorted(labels)}]
            record["timings"] = [timing]
            cells.append((record, timing))
        return [cells[0][0], cells[1][0]], cells

    def test_identical_pictures_void_the_on_cell_even_when_arp_ran(self) -> None:
        """The distinct sentence: ARP ran, and the picture says the pair proves nothing."""
        tool = self.tool
        records, cells = self._pair(b"THE SAME BYTES", b"THE SAME BYTES",
                                   on_labels=("atree-arp-frame",))
        on, on_timing = cells[0]
        off, off_timing = cells[1]
        tool.pair_arp_pictures(records)
        self.assertTrue(on_timing["arp_picture_identity"]["identical"])
        self.assertTrue(on_timing["arp_picture_identity"]["compared"])
        defects = tool.cell_defects(on, on_timing)
        self.assertEqual(len(defects), 1, defects)
        self.assertIn("byte-identical", defects[0])
        self.assertIn("ARP ran and changed nothing", defects[0])
        self.assertIn("640x360", defects[0], "the size the pair was compared at")
        self.assertIn("sha256", defects[0], "and the digests that said so")
        self.assertNotIn("fell back", defects[0],
                         "this cell's frames did hold an ARP encoder: %s" % defects[0])
        self.assertFalse(tool.cell_certified(on, on_timing, 5.0))
        self.assertEqual(tool.cell_defects(off, off_timing), [],
                         "the arp=off row is exactly what it claims, so it keeps its measurement")
        code, breach, invalid = tool.run_verdict([(on, on_timing, defects)], 5.0)
        self.assertEqual(code, tool.EXIT_INVALID_CELLS)
        self.assertEqual(breach, [])

    def test_a_fallback_pair_is_told_apart_from_a_null_pair(self) -> None:
        """Two sentences, two facts: the encoder one says ARP never ran, the pixel one agrees."""
        tool = self.tool
        records, cells = self._pair(b"THE SAME BYTES", b"THE SAME BYTES",
                                    on_labels=("atree-frame",))
        on, on_timing = cells[0]
        tool.pair_arp_pictures(records)
        defects = tool.cell_defects(on, on_timing)
        encoder = [line for line in defects if "atree-arp-frame" in line and "timed frames" in line]
        pixels = [line for line in defects if "byte-identical" in line]
        self.assertEqual(len(encoder), 1, defects)
        self.assertEqual(len(pixels), 1, defects)
        self.assertNotEqual(encoder[0], pixels[0])
        self.assertIn("no ARP frame was measured here", encoder[0])
        self.assertIn("signature of a frame that never left the shipped path", pixels[0])
        self.assertIn("ARP ran and changed nothing" in pixels[0], [False],
                      "the pixel sentence must not claim ARP ran here: %s" % pixels[0])
        self.assertFalse(tool.cell_certified(on, on_timing, 5.0))

    def test_a_pair_that_differs_certifies_and_says_so_by_digest(self) -> None:
        """The guard is not a ban on equal timings or similar pictures: different bytes pass."""
        tool = self.tool
        records, cells = self._pair(b"THE ARP PICTURE", b"THE SHIPPED PICTURE")
        on, on_timing = cells[0]
        off, off_timing = cells[1]
        tool.pair_arp_pictures(records)
        lane = on_timing["arp_picture_identity"]
        self.assertTrue(lane["compared"])
        self.assertFalse(lane["identical"])
        self.assertEqual(lane["identical_frames"], 0)
        pair = lane["pairs"][0]
        self.assertFalse(pair["equal"])
        self.assertNotEqual(pair["on_sha256"], pair["off_sha256"])
        self.assertEqual(tool.cell_defects(on, on_timing), [])
        self.assertTrue(tool.cell_certified(on, on_timing, 5.0))
        self.assertTrue(tool.cell_certified(off, off_timing, 5.0))

    def test_only_a_real_partner_of_the_same_cell_gets_compared(self) -> None:
        """No twin, no claim: an unpaired on cell and a size mismatch both leave the lane absent.

        The comparison is only meaningful against the same arm, node set, voxel switches and size,
        which is the pairing the baseline's "arm x size pair" sentence already assumed. A run that
        asked for ``--arp on`` alone has no off picture to compare with, and inventing one would be
        the same kind of overreach as the fallback this whole guard exists to catch.
        """
        tool = self.tool
        records, cells = self._pair(b"BYTES", b"BYTES")
        on, on_timing = cells[0]
        off, off_timing = cells[1]
        self.assertEqual(tool.cell_defects(on, on_timing), [])
        off["arp"] = "none"
        tool.pair_arp_pictures(records)
        self.assertNotIn("arp_picture_identity", on_timing)

        records, cells = self._pair(b"BYTES", b"BYTES")
        on, on_timing = cells[0]
        off, off_timing = cells[1]
        off_timing["width"], off_timing["height"] = 1280, 720
        tool.pair_arp_pictures(records)
        self.assertNotIn("arp_picture_identity", on_timing)
        self.assertNotIn("arp_picture_identity", off_timing)
        self.assertTrue(tool.cell_certified(on, on_timing, 5.0))

    def test_an_ungradable_pair_reports_the_gap_it_cannot_bridge(self) -> None:
        """One cell photographed nothing: the lane says it was never compared, and passes nobody."""
        tool = self.tool
        records, cells = self._pair(b"BYTES", b"BYTES")
        on, on_timing = cells[0]
        off, off_timing = cells[1]
        off_timing["picture"].pop("png")
        tool.pair_arp_pictures(records)
        lane = on_timing["arp_picture_identity"]
        self.assertFalse(lane["compared"])
        self.assertFalse(lane["identical"])
        self.assertIn("never photographed twice", lane["reason"])
        self.assertEqual([line for line in tool.cell_defects(on, on_timing)
                          if "byte-identical" in line], [])


    def _pair_as_record_files(self, on_payloads, off_payloads,
                              on_labels=("atree-arp-frame",), off_labels=("atree-frame",)):
        """Two cells in the shape a record FILE holds: ``pngs`` set, per-frame ``png`` popped.

        :func:`main` flattens ``frames[i]["png"]`` into ``timing["pngs"]`` and deletes the per-frame
        key, so a record read back off disk -- the shape the six baseline cells point at -- has
        nothing else to offer. The helper builds that shape rather than the in-process one.
        """
        import tempfile

        staging = tempfile.mkdtemp(prefix="atree_gpu_frame_time_pngs_")
        cells = []
        for arp, payloads, labels in (("on", on_payloads, on_labels),
                                      ("off", off_payloads, off_labels)):
            paths = []
            for index, payload in enumerate(payloads):
                path = os.path.join(staging, "mesh_%s_640x360_f%02d_640x360.png" % (arp, index))
                with open(path, "wb") as handle:
                    handle.write(payload)
                paths.append(path.replace("\\", "/"))
            record = {"arm": "mesh", "arp": arp, "backend": "n/a", "granularity": "n/a",
                      "node_set": "leaves", "nodes_named": 146, "nodes_skipped_by_arm": 0,
                      "items": 146, "rows": 3, "triangles": 400000, "voxels": 0,
                      "materials": {}, "settings": {"channel": _lane("base_color")}}
            timing = _clean_timing(self.tool, "hardware", "voxel")
            timing["width"], timing["height"] = 640, 360
            timing["frames"] = [{"gpu_ms": 1.5, "encoder_ms": {n: 1.5 for n in labels},
                                 "encoder_labels": sorted(labels)} for _ in payloads]
            timing["pngs"] = sorted(paths)
            timing["picture"] = {"coverage": 0.2, "black_fraction": 0.0,
                                 "distinct_rgb_levels": 900, "all_one_colour": False}
            record["timings"] = [timing]
            cells.append((record, timing))
        return [cells[0][0], cells[1][0]], cells

    def test_record_files_are_compared_frame_by_frame(self) -> None:
        """The disk shape is judged too, and one differing frame is a difference, not a fallback.

        Walking both lists in order is what makes the claim about the same frame of each cell; a set
        match would call two cells identical when they merely photographed the same pictures in
        another order, which is a different fact and not a void one.
        """
        tool = self.tool
        records, cells = self._pair_as_record_files([b"F0 SAME", b"F1 SAME"],
                                                    [b"F0 SAME", b"F1 SAME"])
        on, on_timing = cells[0]
        off, off_timing = cells[1]
        tool.pair_arp_pictures(records)
        lane = on_timing["arp_picture_identity"]
        self.assertEqual(lane["on_frames"], 2)
        self.assertEqual(lane["off_frames"], 2)
        self.assertTrue(lane["compared"])
        self.assertTrue(lane["identical"])
        self.assertEqual(lane["identical_frames"], 2)
        defects = tool.cell_defects(on, on_timing)
        self.assertEqual(len(defects), 1, defects)
        self.assertIn("the 2 arp=on frame PNGs", defects[0])
        self.assertIn("ARP ran and changed nothing", defects[0])
        self.assertTrue(all(pair["equal"] for pair in lane["pairs"]))
        self.assertEqual(tool.cell_defects(off, off_timing), [])

        records, cells = self._pair_as_record_files([b"F0 SAME", b"F1 ARP DREW"],
                                                    [b"F0 SAME", b"F1 SHIPPED"])
        on, on_timing = cells[0]
        off, off_timing = cells[1]
        tool.pair_arp_pictures(records)
        lane = on_timing["arp_picture_identity"]
        self.assertTrue(lane["compared"])
        self.assertFalse(lane["identical"], "one changed frame is a pipeline difference, not a "
                                           "pair that measured nothing")
        self.assertEqual(lane["identical_frames"], 1)
        self.assertEqual(tool.cell_defects(on, on_timing), [])
        self.assertTrue(tool.cell_certified(on, on_timing, 5.0))
        self.assertTrue(tool.cell_certified(off, off_timing, 5.0))


class RendererReadbackTest(unittest.TestCase):
    """The readback lane, which is the only proof a lever moved inside the renderer."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def test_state_reports_names_declines_and_arp(self) -> None:
        class _Renderer(object):
            def stats(self):
                return {"voxel_backend": "compute", "voxel_granularity": "voxel_brick",
                        "voxel_fallbacks": 3, "voxel_refused_ranges": 1,
                        "voxel_witness_ranges": 2, "msaa_samples": 4, "channel": "base_color",
                        "arp": {"enabled": True, "active": True, "reason": ""},
                        "notes": ["a note"], "voxel_compute": {"ranges": 146}}

        state = self.tool.renderer_voxel_state(_Renderer())
        self.assertTrue(state["available"])
        self.assertEqual(state["voxel_backend"], "compute")
        self.assertEqual(state["voxel_granularity"], "voxel_brick")
        self.assertEqual(state["voxel_fallbacks"], 3)
        self.assertEqual(state["raster_ranges"], 146)
        self.assertEqual(state["channel"], "base_color")
        self.assertTrue(state["arp_enabled"])

    def test_a_getter_answers_when_stats_has_no_lane(self) -> None:
        class _Lean(object):
            def stats(self):
                return {}

            def voxel_granularity(self):
                return "voxel_brick"

        state = self.tool.renderer_voxel_state(_Lean())
        self.assertTrue(state["available"])
        self.assertEqual(state["voxel_granularity"], "voxel_brick")
        self.assertIsNone(state["voxel_backend"])

    def test_declines_are_counted_over_one_cell_not_over_the_renderer_life(self) -> None:
        """One renderer serves every cell, so an absolute counter would blame the wrong row."""
        tool = self.tool
        delta = tool._decline_delta({"voxel_fallbacks": 5, "voxel_refused_ranges": 2,
                                    "voxel_witness_ranges": 1},
                                    {"voxel_fallbacks": 8, "voxel_refused_ranges": 2,
                                     "voxel_witness_ranges": 4})
        self.assertEqual(delta, {"voxel_fallbacks": 3, "voxel_refused_ranges": 0,
                                "voxel_witness_ranges": 3})
        self.assertEqual(tool._decline_delta({"voxel_fallbacks": 9}, {})["voxel_fallbacks"], 0,
                         "a reading that went down is a reset, not a negative decline")

    def test_a_renderer_that_cannot_answer_is_reported_as_unavailable(self) -> None:
        class _Blind(object):
            def stats(self):
                raise RuntimeError("no stats here")

        self.assertFalse(self.tool.renderer_voxel_state(_Blind())["available"])

    def test_an_attribute_channel_says_the_picture_cannot_show_a_material(self) -> None:
        """The session opens on ``vertex_normal``, so a look judgement needs ARP, not a PNG.

        A reader who is promised "one graded picture per cell" and then sees a cyan-green tree
        concludes the asset is broken. The channel lane has to turn that into a stated fact.
        """
        tool = self.tool

        def records_for(drawn):
            return [{"arm": "voxel0", "arp": "off", "backend": "hardware",
                     "granularity": "voxel", "node_set": "leaves",
                     "timings": [{"channel_drawn": {"drawn_as": drawn}}]}]

        text = tool.channel_lines(records_for("vertex_normal"))
        self.assertIn("vertex_normal", text)
        self.assertIn("geometry", text, "the notice has to say what the picture can settle")
        self.assertNotIn("yes", text)
        lit = tool.channel_lines(records_for("base_color"))
        self.assertIn("base_color", lit)
        self.assertNotIn("settle geometry questions only", lit)
        blind = tool.channel_lines(records_for(None))
        self.assertIn("unreported", blind)


class RunVerdictTest(unittest.TestCase):
    """The door has three states: a measured breach, a cell that cannot certify, or a pass.

    ``main`` used to derive its exit code from the millisecond column alone, which is how a
    texture-less or empty frame could leave the run with 0. Every case here builds cells by hand and
    reads the code back, so the exit status, the table's verdict column and the defect list cannot
    drift apart without a test noticing.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def _verdict(self, tool, cells, ceiling=5.0):
        """The run code for hand built cells, computed exactly as ``main`` computes it."""
        return tool.run_verdict([(rec, tim, tool.cell_defects(rec, tim))
                                 for rec, tim in cells], ceiling)

    def _voxel_cell(self, tool, median=1.5, items=146):
        record = {"arm": "voxel0", "arp": "off", "backend": "hardware",
                  "granularity": "voxel_brick", "node_set": "leaves", "items": items,
                  "rows": 3, "triangles": 0, "voxels": 2336559, "nodes_named": 146,
                  "nodes_skipped_by_arm": 0, "materials": {},
                  "settings": {"voxel_backend": _lane("hardware"),
                               "voxel_granularity": _lane("voxel_brick"),
                               "channel": _lane("base_color")}}
        timing = _clean_timing(tool, "hardware", "voxel_brick")
        timing["gpu_ms_median"] = median
        return record, timing

    def test_a_certified_fast_cell_is_the_only_way_to_leave_zero(self) -> None:
        tool = _load_tool()
        code, breach, invalid = self._verdict(tool, [self._voxel_cell(tool)])
        self.assertEqual((code, breach, invalid), (tool.EXIT_OK, [], []))

    def test_a_certified_slow_cell_returns_the_ceiling_code(self) -> None:
        tool = _load_tool()
        code, breach, invalid = self._verdict(tool, [self._voxel_cell(tool, median=6.82)])
        self.assertEqual(code, tool.EXIT_OVER_CEILING)
        self.assertEqual(len(breach), 1)
        self.assertIn("6.820 ms", breach[0])
        self.assertIn("voxel_brick", breach[0], "the breach names the cell that broke it")
        self.assertEqual(invalid, [])

    def test_an_empty_cell_is_never_reported_as_a_ceiling_breach(self) -> None:
        """A 0.2 ms frame that drew nothing is an invalid cell, not a fast one and not a failure."""
        tool = _load_tool()
        code, breach, invalid = self._verdict(tool, [self._voxel_cell(tool, median=0.2,
                                                                     items=0)])
        self.assertEqual(code, tool.EXIT_INVALID_CELLS)
        self.assertEqual(breach, [], "an empty draw set has no milliseconds worth quoting")
        self.assertEqual(len(invalid), 1)
        self.assertIn("draw set held no node", invalid[0])

    def test_a_measured_breach_outranks_a_defective_cell(self) -> None:
        """Both states at once: the real failure is the actionable one, and the defect is printed."""
        tool = _load_tool()
        cells = [self._voxel_cell(tool, median=6.0), self._voxel_cell(tool, median=1.0,
                                                                     items=0)]
        code, breach, invalid = self._verdict(tool, cells)
        self.assertEqual(code, tool.EXIT_OVER_CEILING)
        self.assertEqual(len(breach), 1)
        self.assertEqual(len(invalid), 1)

    def test_a_run_that_measured_nothing_cannot_leave_zero(self) -> None:
        tool = _load_tool()
        code, _breach, invalid = self._verdict(tool, [])
        self.assertEqual(code, tool.EXIT_INVALID_CELLS)
        self.assertEqual(invalid, [])

    def test_a_real_run_exits_with_the_breach_it_measured(self) -> None:
        """``main`` once raised a traceback here instead of reporting its over-ceiling cells.

        A ceiling of 0.001 ms makes every certified cell a breach, which is the only way to reach
        that branch of the exit path from a test without waiting on a genuinely slow frame. The
        assertion is on the code, so a crash leaving 1 and a verdict left at 0 both fail it.
        """
        if not FULL:
            raise unittest.SkipTest("needs a device to measure a frame at all")
        path = None
        try:
            if harness.has_asset("D"):
                path = harness.asset_file("D")
        except Exception:
            path = None
        if path is None:
            raise unittest.SkipTest("no shipped tier D checked out")
        import tempfile

        staging = tempfile.mkdtemp(prefix="atree_gpu_frame_time_verdict_")
        code, text = _quiet_main(self.tool, ["--asset", path, "--arm", "mesh",
                                            "--sizes", "320x180", "--samples", "2",
                                            "--warmup", "1", "--no-control",
                                            "--ceiling", "0.001",
                                            "--json", os.path.join(staging, "record.json")])
        if code == self.tool.EXIT_NO_ROOM or "no room left" in text:
            raise unittest.SkipTest("the GPU would not take the frame's buffers")
        self.assertNotIn("Traceback", text, "the exit path itself crashed:\n%s" % text[-600:])
        self.assertEqual(code, self.tool.EXIT_OVER_CEILING,
                         "an over-ceiling cell has to leave the ceiling code:\n%s" % text[-600:])
        self.assertIn("CEILING EXCEEDED", text)
        self.assertIn("mesh arp=off", text, "the breach line names the cell that broke it")


class PicturePairTest(unittest.TestCase):
    """Which two cells get put side by side, and what the tool is allowed to conclude from it.

    The pairing has to be against the UNSET cell, not against whatever label sorted first: the
    question a sweep asks is whether a lever deleted geometry, and a comparison of two levers
    against each other cannot answer that. Stubbed here so the rule is pinned without a GPU; the
    numbers it prints are checked against the real PNGs by opening them.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def _records(self):
        out = []
        for backend in ("hardware", "compute"):
            for granularity in ("voxel", "voxel_brick"):
                out.append({"arm": "voxel0", "arp": "off", "node_set": "leaves",
                            "backend": backend, "granularity": granularity,
                            "timings": [{"width": 640, "height": 360,
                                         "picture": {"png": "%s-%s.png" % (backend, granularity),
                                                     "coverage": 0.03}}]})
        return out

    def test_every_cell_is_measured_against_the_unswitched_default(self) -> None:
        import unittest.mock

        seen = []

        def _fake(left, right, left_camera=None, right_camera=None):
            seen.append((left, right))
            return {"coverage_left": 0.031, "coverage_right": 0.029, "coverage_delta": 0.002,
                    "silhouette_mismatch": 0.003, "centre_mean_abs_diff": 4.0, "max_abs_diff": 226}

        with unittest.mock.patch.object(self.tool.harness, "compare_frames", _fake):
            text = self.tool.picture_pair_lines(self._records())
        self.assertEqual(seen, [("hardware-voxel.png", name) for name in
                               ("compute-voxel.png", "compute-voxel_brick.png",
                                "hardware-voxel_brick.png")],
                         "each lever is compared against hardware+voxel, once, and never "
                         "against another lever")
        self.assertIn("hardware+voxel vs compute+voxel", text)
        self.assertIn("silhouette mismatch 0.00300", text)
        self.assertIn("never a substitute", text)

    def test_a_lone_cell_is_not_paired_with_itself(self) -> None:
        import unittest.mock

        with unittest.mock.patch.object(self.tool.harness, "compare_frames",
                                        lambda *a, **k: {}):
            self.assertEqual(self.tool.picture_pair_lines(self._records()[:1]), "",
                             "one cell says nothing about any lever")

    def test_the_mesh_arm_is_not_paired(self) -> None:
        """A mesh frame has no voxel switches, so it has no pair to draw against."""
        import unittest.mock

        mesh = [{"arm": "mesh", "arp": "off", "node_set": "leaves", "backend": "n/a",
                 "granularity": "n/a", "timings": [{"width": 640, "height": 360,
                                                    "picture": {"png": "m.png"}}]}]
        with unittest.mock.patch.object(self.tool.harness, "compare_frames",
                                        lambda *a, **k: self.fail("mesh was paired")):
            self.assertEqual(self.tool.picture_pair_lines(mesh + self._records()[:1]), "")


# -----------------------------------------------------------------------------
# the picture grading lane, on hand built pixels (no device needed)
# -----------------------------------------------------------------------------


class PictureEvidenceTest(unittest.TestCase):
    """The darkness guard is a rule about pixels, so it is tested against pixels.

    ``MAX_BLACK_FRACTION`` exists because a readback that cleared to black scores FULLY covered
    against a sky-and-ground background model: every pixel differs from the gradient, including the
    gradient that is not there. The rule therefore has to be its own lane, and an unreadable frame
    has to report that rather than a coverage.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def test_a_black_frame_is_measured_as_black(self) -> None:
        import numpy as np

        class _Session(object):
            def camera_matrices(self, width, height):
                eye = np.eye(4)
                return eye, eye, eye

        pixels = np.zeros((8, 8, 4), dtype=np.uint8)
        pic = self.tool.picture_evidence(_Session(), None, 8, 8, pixels=pixels)
        self.assertGreaterEqual(pic["black_fraction"], self.tool.MAX_BLACK_FRACTION)
        self.assertTrue(pic["all_one_colour"])

    def test_a_frame_with_a_tree_in_it_is_not_black(self) -> None:
        import numpy as np

        class _Session(object):
            def camera_matrices(self, width, height):
                eye = np.eye(4)
                return eye, eye, eye

        pixels = np.zeros((8, 8, 4), dtype=np.uint8)
        pixels[:, :, 0] = 120
        pixels[:, :, 1] = 160
        pixels[3:5, 3:5, 2] = 220
        pic = self.tool.picture_evidence(_Session(), None, 8, 8, pixels=pixels)
        self.assertLess(pic["black_fraction"], self.tool.MAX_BLACK_FRACTION)
        self.assertFalse(pic["all_one_colour"])

    def test_a_failed_readback_is_an_error_lane_not_a_zero(self) -> None:
        """A grading that could not run must not read as "the frame was empty"."""
        class _Blind(object):
            def camera_matrices(self, width, height):
                raise RuntimeError("no camera")

        pic = self.tool.picture_evidence(_Blind(), None, 8, 8, pixels=None)
        self.assertIn("error", pic)
        self.assertNotIn("coverage", pic)
        record = {"arm": "voxel0", "arp": "off", "node_set": "leaves", "items": 146,
                  "rows": 3, "triangles": 0, "voxels": 10, "nodes_skipped_by_arm": 0,
                  "materials": {}, "settings": {}, "backend": "hardware",
                  "granularity": "voxel"}
        timing = _clean_timing(self.tool, "hardware", "voxel")
        timing["picture"] = pic
        defects = self.tool.cell_defects(record, timing)
        self.assertTrue(any("could not be graded" in line for line in defects), defects)


# -----------------------------------------------------------------------------
# the unwritten-texel guard, on hand built pixels (no device needed)
# -----------------------------------------------------------------------------


class _FixedCameraSession(object):
    """The one thing :func:`picture_evidence` asks a controller: two matrices to score against."""

    def camera_matrices(self, width, height):
        import numpy as np

        eye = np.eye(4)
        return eye, eye, eye


class TransparentTexelGuardTest(unittest.TestCase):
    """A grown viewport that shaded only its old extent certifies nothing.

    :data:`MAX_TRANSPARENT_FRACTION` is the third picture lane and the only one of the three that can
    see this defect, which is why the sweep printed ``ok`` over it: a 1280x720 frame holding 15 334
    texels no pass ever wrote measures coverage 0.0266 -- above :data:`MIN_COVERAGE_FRACTION`, because
    the tree is still drawn inside the extent the bypass remembered -- and 1.7% black, against a
    darkness ceiling of :data:`MAX_BLACK_FRACTION` 95%, so neither of the two older columns had a
    reason to object. Unwritten texels are ``(0, 0, 0, 0)``: neither dark nor empty, just unpainted.

    Everything here runs on arrays built by hand. The card is shared and a millisecond is worth
    nothing while another process holds it, so no case here quotes a timing: the ceiling passed to
    :func:`run_verdict` is deliberately absurd, which leaves the defect lane as the only thing that
    can move the exit code off zero. Proof against the real device, both directions: with the resize
    re-adoption reverted, ``tools/gpu_frame_time.py --arm voxel0 --arp on --sizes 640x360,1280x720``
    refused all four grown 1280x720 cells (15 212, 17 287, 15 224 and 17 131 alpha-0 texels; 1.65% to
    1.88%) and exited 6; with the fix in place the same sweep prints ``0.00%`` down the whole alpha
    column and exits 0, and the two 640x360 cells -- the size nothing grew FROM -- read 0 in both runs.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def _cell(self, transparent_fraction=0.0165, transparent_pixels=15212, black_fraction=0.0):
        """A cell that is clean on every other lane, with the caller's alpha reading on its frame."""
        record = {"arm": "voxel0", "arp": "off", "backend": "hardware",
                  "granularity": "voxel_brick", "node_set": "leaves", "items": 146,
                  "rows": 3, "triangles": 0, "voxels": 2336559, "nodes_named": 146,
                  "nodes_skipped_by_arm": 0, "materials": {},
                  "settings": {"voxel_backend": _lane("hardware"),
                               "voxel_granularity": _lane("voxel_brick"),
                               "channel": _lane("base_color")}}
        timing = _clean_timing(self.tool, "hardware", "voxel_brick")
        timing["picture"] = dict(timing["picture"], black_fraction=black_fraction,
                                 transparent_fraction=transparent_fraction,
                                 transparent_pixels=transparent_pixels)
        return record, timing

    def test_the_ceiling_is_room_for_a_rounding_and_nothing_else(self) -> None:
        """Pinned to the measured shape of the defect, not to a tolerance an operator may want.

        The failure this exists for measured 1.65% to 1.88% of the frame on the grown cells and 3.9%
        in the 320x240 -> 640x480 lane of ``tools/visual_acceptance.py``, against a ceiling of 0.1%:
        sixteen to thirty nine times over. Every frame that does NOT grow an armed viewport reads
        exactly zero, so the ceiling buys rounding, never a defect allowed to stand.
        """
        self.assertEqual(self.tool.MAX_TRANSPARENT_FRACTION, 0.001)
        self.assertLessEqual(self.tool.MAX_TRANSPARENT_FRACTION,
                             self.tool.MAX_BLACK_FRACTION / 100.0,
                             "an alpha ceiling looser than a hundredth of the darkness one would "
                             "be the loudest number in the file")

    def test_an_unwritten_band_is_counted_from_the_fourth_channel(self) -> None:
        """The measure itself: 40 of 200 texels at alpha 0, and nothing else about them."""
        import numpy as np

        pixels = np.zeros((10, 20, 4), dtype=np.uint8)
        pixels[:, :, 0] = 140
        pixels[:, :, 2] = 200
        pixels[:, :, 1] = np.tile((np.arange(20) * 7 % 240).astype(np.uint8), (10, 1))
        pixels[:, :, 3] = 255
        pixels[4:8, 2:12, 3] = 0
        self.assertEqual(int((pixels[:, :, 3] == 0).sum()), 40,
                         "the fixture: 4 rows x 10 columns left at alpha 0")

        pic = self.tool.picture_evidence(_FixedCameraSession(), None, 20, 10, pixels=pixels)
        self.assertEqual(pic["transparent_pixels"], 40,
                         "the count is of texels, so a band of 4 rows x 10 columns is 40")
        self.assertEqual(pic["transparent_fraction"], 0.2)
        self.assertFalse(pic["all_one_colour"], "this frame is not flat, so the flat lane is busy")
        self.assertLess(pic["black_fraction"], self.tool.MAX_BLACK_FRACTION,
                        "and the dark lane is busy too: only the alpha lane can see this frame")

    def test_a_frame_that_is_painted_all_over_measures_zero(self) -> None:
        """The fixed path's reading, and the reason a pass here is a claim rather than a silence."""
        import numpy as np

        pixels = np.zeros((10, 20, 4), dtype=np.uint8)
        pixels[:, :, :3] = np.random.default_rng(7).integers(30, 250, (10, 20, 3),
                                                             dtype=np.uint8)
        pixels[:, :, 3] = 255
        pic = self.tool.picture_evidence(_FixedCameraSession(), None, 20, 10, pixels=pixels)
        self.assertEqual((pic["transparent_pixels"], pic["transparent_fraction"]), (0, 0.0))
        self.assertFalse(self.tool.cell_defects(*self._cell(0.0, 0)),
                         "a fully painted grown frame has to be the case this guard lets through")

    def test_a_readback_without_alpha_is_an_unmeasured_guard_not_a_clean_one(self) -> None:
        """Three channels means the lane never ran, which prints ``?`` rather than a zero.

        The distinction is the whole point of the column: a ``0.00%`` this instrument could not read
        would be the same false pass it already produced twice with an unquoted ceiling. It is not
        itself a defect -- the cell may be perfectly clean on every lane that DID run -- and it cannot
        happen on a frame this tool measures, because ``ViewerRenderer.read_pixels`` is contracted to
        a contiguous ``(H, W, 4)`` array, so ``alpha`` is never ``?`` for a real cell. The pin here is
        that the column SAYS so out loud instead of reporting a tidy 0.00%.
        """
        import numpy as np

        rgb = np.zeros((6, 6, 3), dtype=np.uint8)
        rgb[:, :, 0] = 150
        rgb[:, :, 1] = np.tile(np.arange(6, dtype=np.uint8) * 9, (6, 1))
        rgb[:, :, 2] = 90
        pic = self.tool.picture_evidence(_FixedCameraSession(), None, 6, 6, pixels=rgb)
        self.assertIsNone(pic["transparent_fraction"])
        self.assertIsNone(pic["transparent_pixels"])
        record, timing = self._cell()
        timing["picture"] = pic
        self.assertEqual(self.tool._alpha_cell(timing), "?")
        self.assertEqual([line for line in self.tool.cell_defects(record, timing)
                          if "alpha 0" in line], [],
                         "an unrunnable lane is not evidence of a defect either: %s"
                         % self.tool.cell_defects(record, timing))

    def test_the_alpha_lane_refuses_at_the_ceiling_and_only_at_it(self) -> None:
        """Both sides of the number, because a gate that cannot pass is as useless as one that
        cannot fail: 0.099% of a frame is rounding, 0.1% of one is a defect named with its count."""
        for fraction, refused in ((0.0, False), (0.0009, False), (0.001, True),
                                  (0.0165, True), (1.0, True)):
            with self.subTest(fraction=fraction):
                defects = self.tool.cell_defects(*self._cell(fraction, int(fraction * 307200)))
                holes = [line for line in defects if "alpha 0" in line]
                self.assertEqual(bool(holes), refused, defects)
                if refused:
                    self.assertIn("%d texels" % int(fraction * 307200), holes[0],
                                  "the refusal has to carry the count, not just the verdict")

    def test_a_frame_that_is_holes_all_the_way_over_is_still_refused(self) -> None:
        """The three picture lanes are an ``elif`` chain, so ordering may not launder a defect.

        A fully unwritten frame trips the darkness lane first and never reaches the alpha wording.
        That is only honest while it still costs the cell its verdict, which is what this asserts:
        whichever branch speaks, the cell is invalid.
        """
        record, timing = self._cell(1.0, 921600, black_fraction=1.0)
        defects = self.tool.cell_defects(record, timing)
        self.assertTrue(defects, "a frame of nothing at all cannot certify anything")
        self.assertFalse(self.tool.cell_certified(record, timing, 1e9))

    def test_a_holey_cell_leaves_the_run_non_zero(self) -> None:
        """The owner's ruling as a test: this is a hard failure, not a line under the table.

        ``main`` returns the code :func:`run_verdict` reads off the defect lists and the module ends
        in ``sys.exit(main())``, so the shell answer for a sweep containing a frame of the previous
        extent is :data:`EXIT_INVALID_CELLS`. The ceiling here is 1e9 ms so that the only thing able
        to move the exit code off zero is the alpha defect under test -- timings are not evidence
        while the card is shared -- and ``breach`` staying empty is the proof of that.
        """
        cells = [self._cell(0.0165, 15212), self._cell(0.0188, 17287)]
        verdicts = [(rec, tim, self.tool.cell_defects(rec, tim)) for rec, tim in cells]
        code, breach, invalid = self.tool.run_verdict(verdicts, 1e9)
        self.assertEqual(code, self.tool.EXIT_INVALID_CELLS)
        self.assertNotEqual(code, self.tool.EXIT_OK)
        self.assertEqual(breach, [], "a defective cell never becomes a ceiling breach")
        self.assertEqual(len(invalid), 2, "both grown cells are reported, not just the first")
        self.assertIn("alpha 0", invalid[0])

    def test_the_alpha_column_prints_beside_the_black_one(self) -> None:
        """The table has to carry the guard, or a run only says it failed at the door."""
        self.assertIn("alpha", self.tool.TABLE_HEADERS)
        self.assertEqual(self.tool.TABLE_HEADERS.index("black") + 1,
                         self.tool.TABLE_HEADERS.index("alpha"),
                         "the two halves of the picture guard read as one pair")
        record, timing = self._cell(0.0165, 15212)
        table = self.tool.format_table([dict(record, timings=[timing])], 5.0)
        self.assertIn("1.65%", table, "the grown frame prints its holes")
        self.assertIn("alpha = share of the readback sitting at alpha 0", table,
                      "the legend says what the column is and what '?' means")
        clean, clean_timing = self._cell(0.0, 0)
        self.assertIn("0.00%", self.tool.format_table(
            [dict(clean, timings=[clean_timing])], 5.0))


# -----------------------------------------------------------------------------
# what a record may claim about itself: provenance, certification, contradiction
# -----------------------------------------------------------------------------


class _NoGraphics(object):
    """Stands in for ``wgpu``: any question asked of it fails the test that asked it.

    Half of what this section pins has to hold on a machine whose card is busy with another agent's
    sweep, so the reader runs with the graphics stack replaced by a refusal. An audit that still
    reached for a device would raise here instead of quietly taking two minutes of a shared GPU.
    """

    def __getattr__(self, name):
        raise AssertionError("a record check asked the graphics stack for %r" % name)


class _Args(object):
    """The slice of :func:`main`'s namespace :func:`build_provenance` reads."""

    def __init__(self, **over):
        self.samples = over.pop("samples", 6)
        self.warmup = over.pop("warmup", 2)
        self.arp = over.pop("arp", "both")
        self.argv_seen = over.pop("argv_seen", ["--acceptance", "--samples", "6"])
        for key, value in over.items():
            setattr(self, key, value)


def _read_bytes(path):
    """A file's whole content, handle closed on the way out.

    Several tests here compare a record's bytes before and after a read to prove the reader never
    wrote to it, which wants the same file opened twice and must not leak either handle.
    """
    with open(path, "rb") as handle:
        return handle.read()


def _record_payload(tool, records, git=None, ceiling=5.0):
    """A whole record in the shape :func:`write_record` demands: provenance, verdicts, cells."""
    provenance = tool.build_provenance(
        _Args(), records, ceiling,
        git=git or {"commit": "abc1234", "dirty": False, "error": ""})
    rows = [(record, record["timings"][0],
             tool.cell_defects(record, record["timings"][0]),
             tool.cell_evidence_gaps(record, record["timings"][0])) for record in records]
    return {"provenance": provenance, "verdict": tool.build_verdict(records, rows, ceiling),
            "arms": records}


def _instrumented(timing, samples=None, utilization=None, shadow_state=None,
                  paint_frames=0, in_frame=None, frames=None):
    """Add the lanes ``time_frames`` writes beside ``gpu_ms_median``.

    A hand built cell used to carry none of them, and that is exactly the shape of the hole this
    section closes: a record of three frames, filed as a measurement of a frame budget, on a card that
    was not free, with nothing saying whether the shadow map was painted inside the bracket or before
    it.
    """
    out = dict(timing)
    if samples is not None:
        out["samples"] = int(samples)
    if utilization is not None:
        out["gpu_load_before"] = {"utilization_percent": int(utilization),
                                  "memory_used_mib": 3400, "sm_clock_mhz": 2400}
        out["gpu_load_after"] = {"utilization_percent": int(utilization),
                                 "memory_used_mib": 3400, "sm_clock_mhz": 2400}
        out["card_utilization_percent"] = int(utilization)
    if shadow_state is not None:
        out["shadow_state"] = shadow_state
        out["shadow_evidence"] = {
            "shadow_in_frame": in_frame or ("painted" if shadow_state == "repainted" else "reused"),
            "frames": int(frames if frames is not None else (samples or 0)),
            "paint_frames": int(paint_frames)}
    return out


class RecordProvenanceTest(unittest.TestCase):
    """A record has to say what it was measured at, and it may not contradict itself to say it.

    Nothing here runs a frame. Every rule is a claim about a FILE, which is the point: the recorded
    baseline is still on disk, still quoted by the harness's own docstring, and still wrong in a way
    that took days of other agents' work to notice. A check that needs a device to run cannot be
    applied to a file that was measured last week.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()
        cls.baseline = os.path.join(ROOT, "tools", "gpu_frame_time_baseline.json")

    def _cell(self, tool, **over):
        """One clean voxel cell with the instrument lanes a real sweep would have written."""
        samples = over.pop("samples", 6)
        record, timing = _voxel_cell(tool)
        timing = _instrumented(timing, samples=samples, utilization=over.pop("utilization", 0),
                               shadow_state=over.pop("shadow_state", "cached"), in_frame="reused")
        return dict(record, timings=[timing], **over), timing

    # -- the block itself -----------------------------------------------------

    def test_the_provenance_block_names_the_code_the_numbers_came_from(self) -> None:
        tool = self.tool
        record, _timing = self._cell(tool, samples=7)
        provenance = tool.build_provenance(
            _Args(samples=7, arp="off", argv_seen=["--arm", "voxel0", "--samples", "7"]),
            [record], 5.0, git={"commit": "1234abc", "dirty": True, "error": ""})
        for key in ("schema", "recorded_utc", "tool", "commit", "dirty", "git_error", "argv",
                    "ceiling_ms", "arms", "node_set", "items_drawn_min", "items_drawn_max",
                    "sizes", "samples_requested", "warmup_requested", "samples_per_cell_min",
                    "samples_per_cell_max", "backend_requested", "granularity_requested",
                    "arp_requested", "arp_modes", "shadow_state", "shadow_states", "cells",
                    "thresholds"):
            self.assertIn(key, provenance, "provenance carries no %r lane" % key)
        self.assertEqual(provenance["schema"], tool.RECORD_SCHEMA)
        self.assertEqual((provenance["commit"], provenance["dirty"]), ("1234abc", True))
        self.assertEqual(provenance["argv"], ["--arm", "voxel0", "--samples", "7"],
                         "the record does not say what it was run with")
        self.assertEqual(provenance["samples_requested"], 7)
        self.assertEqual(provenance["samples_per_cell_min"], 7)
        self.assertEqual(provenance["node_set"], ["leaves"])
        self.assertEqual(provenance["sizes"], ["1280x720"])
        self.assertEqual(provenance["backend_requested"], ["hardware"])
        self.assertEqual(provenance["granularity_requested"], ["voxel"])
        self.assertEqual(provenance["arp_modes"], ["off"])
        self.assertEqual(provenance["items_drawn_min"], 146)
        self.assertEqual(provenance["thresholds"],
                         {"min_samples": tool.MIN_CERTIFY_SAMPLES,
                          "max_utilization_percent": tool.MAX_CERTIFY_UTILIZATION_PERCENT},
                         "a record has to restate the gates its cells were judged against")

    def test_the_command_line_that_produced_the_record_is_recorded(self) -> None:
        """``build_provenance`` reads ``args.argv_seen``, so ``main`` has to set it.

        Pinned against the source because the only way through ``main`` to the writer is a real sweep,
        and this suite does not take a shared card to prove a wiring line is still there.
        """
        import ast
        path = os.path.join(ROOT, "tools", "gpu_frame_time.py")
        with open(path, "r", encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        body = next((node for node in tree.body
                     if isinstance(node, ast.FunctionDef) and node.name == "main"), None)
        self.assertIsNotNone(body, "the tool no longer defines main()")
        setters = [node for node in ast.walk(body)
                   if isinstance(node, ast.Assign)
                   and any(isinstance(target, ast.Attribute) and target.attr == "argv_seen"
                           for target in node.targets)]
        self.assertEqual(len(setters), 1,
                         "main must set args.argv_seen exactly once, not %d times" % len(setters))
        self.assertTrue(any(isinstance(node, ast.Call)
                            and getattr(node.func, "id", "") == "build_provenance"
                            for node in ast.walk(body)),
                        "main no longer builds a provenance block for the record it writes")

    def test_a_repainted_shadow_map_is_named_rather_than_guessed(self) -> None:
        tool = self.tool
        record, timing = self._cell(tool)
        painted = _instrumented(timing, shadow_state="repainted", in_frame="painted",
                                paint_frames=3, samples=6)
        provenance = tool.build_provenance(_Args(), [dict(record, timings=[painted])], 5.0,
                                           git={"commit": "1", "dirty": False, "error": ""})
        self.assertEqual(provenance["shadow_state"], "repainted")
        self.assertEqual(provenance["shadow_states"]["repainted"], 1)
        self.assertIn(provenance["shadow_state"], tool.SHADOW_STATES)
        lines = tool.provenance_lines({"provenance": provenance, "arms": [], "verdict": {}})
        self.assertTrue(any("repainted" in line for line in lines),
                        "nothing printed says a paint happened inside the bracket: %s" % lines)

    def test_the_block_survives_a_machine_that_cannot_answer_git(self) -> None:
        """No commit is a stated state of the record, not a crash and not a silent blank."""
        tool = self.tool
        record, _timing = self._cell(tool)
        provenance = tool.build_provenance(_Args(), [record], 5.0,
                                           git={"commit": None, "dirty": None,
                                                "error": "git: not found"})
        self.assertIsNone(provenance["commit"])
        audit = tool.classify_record({"provenance": provenance, "arms": [record], "verdict": {}},
                                     current={"commit": None, "dirty": None})
        self.assertFalse(audit["attributed"])
        self.assertFalse(audit["quotable"])
        self.assertTrue(any("UNATTRIBUTABLE" in line for line in audit["warnings"]),
                        audit["warnings"])
        self.assertIn("git: not found", " ".join(audit["warnings"]))

    # -- the reader-facing warning --------------------------------------------

    def test_a_record_from_another_commit_warns_and_never_touches_the_gpu(self) -> None:
        tool = self.tool
        payload = _record_payload(tool, [self._cell(tool)[0]])

        def _no_card(*_args, **_kwargs):
            raise AssertionError("the audit sampled the card")

        import unittest.mock
        with unittest.mock.patch.object(tool, "wgpu", _NoGraphics()), \
                unittest.mock.patch.object(tool, "gpu_load", _no_card), \
                unittest.mock.patch.object(tool, "GPU_LOAD_QUERY", ["__nothing__"]):
            audit = tool.classify_record(payload, current={"commit": "ffff000", "dirty": False})
        self.assertTrue(audit["stale"], "a different sha did not register as stale")
        self.assertFalse(audit["quotable"], "stale numbers may not be quoted as this build's")
        self.assertEqual(audit["commit"], "abc1234")
        self.assertEqual(audit["current_commit"], "ffff000")
        stale = [line for line in audit["warnings"] if line.startswith("STALE")]
        self.assertEqual(len(stale), 1, audit["warnings"])
        self.assertIn("abc1234", stale[0])
        self.assertIn("ffff000", stale[0])
        self.assertIn("predate this build", stale[0])
        self.assertIn("re-recorded", stale[0])

    def test_the_same_commit_does_not_warn(self) -> None:
        tool = self.tool
        payload = _record_payload(tool, [self._cell(tool)[0]])
        audit = tool.classify_record(payload, current={"commit": "abc1234", "dirty": False})
        self.assertFalse(audit["stale"])
        self.assertTrue(audit["attributed"])
        self.assertEqual([line for line in audit["warnings"] if line.startswith("STALE")], [],
                         audit["warnings"])
        self.assertTrue(audit["quotable"], audit["warnings"])

    def test_a_dirty_checkout_is_named_beside_the_commit(self) -> None:
        tool = self.tool
        payload = _record_payload(tool, [self._cell(tool)[0]],
                                  git={"commit": "abc1234", "dirty": True, "error": ""})
        audit = tool.classify_record(payload, current={"commit": "abc1234", "dirty": False})
        self.assertFalse(audit["stale"], "the sha matches, so the frames are of this build")
        self.assertIn("DIRTY SOURCE", " ".join(audit["warnings"]), audit["warnings"])

    def test_inspect_settles_a_record_file_without_writing_to_it(self) -> None:
        import tempfile
        tool = self.tool
        path = os.path.join(tempfile.mkdtemp(prefix="atree_gft_inspect_"), "record.json")
        tool.write_record(path, _record_payload(tool, [self._cell(tool)[0]]))
        before = _read_bytes(path)
        code, text = _quiet_main(tool, ["--inspect", path])
        self.assertEqual(before, _read_bytes(path), "--inspect rewrote the file it read")
        self.assertIn("provenance", text)
        self.assertIn("abc1234", text)
        self.assertIn("STALE", text, "the record is of a commit this checkout is not: %s" % text)
        self.assertNotEqual(code, tool.EXIT_OK, "a record of another commit is not quotable here")

    def test_inspect_refuses_a_file_that_is_not_there(self) -> None:
        import tempfile
        tool = self.tool
        missing = os.path.join(tempfile.mkdtemp(prefix="atree_gft_absent_"), "nope.json")
        code, text = _quiet_main(tool, ["--inspect", missing])
        self.assertEqual(code, tool.EXIT_USAGE, text[-400:])
        self.assertIn("could not read", text)

    def test_inspect_answers_a_garbage_file_without_a_traceback(self) -> None:
        import tempfile
        tool = self.tool
        path = os.path.join(tempfile.mkdtemp(prefix="atree_gft_junk_"), "record.json")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("{not json at all")
        code, text = _quiet_main(tool, ["--inspect", path])
        self.assertEqual(code, tool.EXIT_USAGE, text[-400:])
        self.assertIn("not readable JSON", text)

    # -- the legacy file the whole section exists for -------------------------

    def test_the_recorded_baseline_reads_as_unattributable_and_uncertified(self) -> None:
        """``tools/gpu_frame_time_baseline.json``, loaded without writing a byte of it.

        It carries no provenance block, so it cannot be lined up with any checkout, and its own
        ``verdict.arp`` withdraws the ARP mode while ``verdict.voxel_lod0_only_146_leaves`` states an
        OVER-the-ceiling result over cells that include that mode. Both facts have to reach a reader
        from the file alone, on a machine that is not going to re-measure anything.
        """
        tool = self.tool
        before = _read_bytes(self.baseline)
        payload, audit = tool.load_record(self.baseline, current={"commit": "ffff000",
                                                                 "dirty": False})
        self.assertEqual(before, _read_bytes(self.baseline),
                         "the reader wrote to the tracked baseline")
        self.assertTrue(audit["legacy"], "a record with no provenance block was not called legacy")
        self.assertEqual(audit["schema"], tool.LEGACY_SCHEMA)
        self.assertIsNone(audit["commit"])
        self.assertFalse(audit["attributed"], "an unattributed record claimed a commit anyway")
        self.assertFalse(audit["quotable"], "nothing in this file may be quoted against a checkout")
        self.assertTrue(any(line.startswith("UNATTRIBUTABLE") for line in audit["warnings"]),
                        "no warning called the record unattributable: %s" % audit["warnings"])
        self.assertEqual(audit["cells_certified"], 0,
                         "a record that never counted its frames cannot certify a cell")
        self.assertTrue(audit["contradictions"],
                        "the void arp lane and the arm verdict passed unnoticed")
        pair = " ".join(audit["contradictions"])
        self.assertIn("voxel_lod0_only_146_leaves", pair)
        self.assertIn("verdict.arp", pair)
        self.assertTrue(any(line.startswith("CONTRADICTION") for line in audit["warnings"]),
                        audit["warnings"])
        self.assertIn("both ARP modes", pair,
                      "the sentence admitting it counted the voided mode is the one at fault")

    def test_the_legacy_baseline_is_refused_on_write_but_still_reads(self) -> None:
        """Old files stay readable, because destroying the evidence is not the same as fixing it.

        What they may not do is be quoted, and what the writer may not do is make another one.
        """
        tool = self.tool
        payload, _audit = tool.load_record(self.baseline, current={"commit": "ffff000"})
        self.assertRaises(tool.ProvenanceError, tool.assert_record_consistent, payload)
        self.assertTrue(tool.record_completeness_gaps(payload),
                        "the legacy file was found to be complete")
        self.assertFalse(tool.classify_record(payload)["quotable"])

    def test_the_successor_record_on_disk_is_read_as_legacy_too(self) -> None:
        """The file the next sweep leaves behind, when this checkout happens to hold one.

        It is untracked, so this is opportunistic by construction: in a fresh worktree there is nothing
        to read and the case says so. Where it exists it is the record a reader is most likely to quote
        tomorrow, and which questions the reader may ask of it depends on the file itself: a record
        written before this tool kept account of itself is ``legacy`` and unattributable, and one
        written after is attributed and must be audited on its own numbers instead. The shape of the
        file is not a property the tool controls, so the case follows it rather than failing when a
        sweep improves it. ``test_a_record_of_three_frames_says_so_on_load`` pins the legacy reading
        on a file this test can trust to stay legacy.
        """
        tool = self.tool
        path = os.path.join(ROOT, "tools", "gpu_frame_time_last.json")
        if not os.path.exists(path):
            raise unittest.SkipTest("the gitignored last-run record was not written by any sweep here")
        before = _read_bytes(path)
        _payload, audit = tool.load_record(path, current={"commit": "ffff000", "dirty": False})
        self.assertEqual(before, _read_bytes(path), "the reader wrote to the last run's record")
        if not audit["legacy"]:
            self.assertTrue(audit["attributed"],
                            "a record with a provenance block still read as unattributable")
            self.assertGreaterEqual(len(audit["cells"]), 1)
            self.assertEqual(audit["cells_uncertified"] + audit["cells_certified"],
                             len(audit["cells"]),
                             "the reader lost a cell between counting and reporting")
            return
        self.assertTrue(audit["legacy"])
        self.assertFalse(audit["attributed"])
        self.assertFalse(audit["quotable"])
        self.assertGreaterEqual(len(audit["cells"]), 1)
        self.assertEqual(audit["cells_certified"], 0,
                         "a cell of three frames certified itself: %s" % audit["cells"])
        self.assertEqual(audit["cells_uncertified"], len(audit["cells"]))
        for cell in audit["cells"]:
            self.assertIn("only %d timed frame(s)" % int(cell["samples"] or 0),
                          " ".join(cell["gaps"]))
            self.assertIsNone(cell["shadow_state"],
                              "the record never asked, so the reader may not guess")

    def test_a_record_of_three_frames_says_so_on_load(self) -> None:
        """The successor's shape: certified cells, a card that was free, and nobody counted the frames.

        ``tools/gpu_frame_time_last.json`` is untracked, so the same defect is reproduced here rather
        than read out of a file that a later run overwrites.
        """
        import tempfile
        tool = self.tool
        record, timing = self._cell(tool, samples=3)
        timing = dict(timing)
        timing.pop("shadow_state")
        timing.pop("shadow_evidence")
        path = os.path.join(tempfile.mkdtemp(prefix="atree_gft_three_"), "last.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"arms": [dict(record, timings=[timing])], "ceiling_ms": 5.0,
                       "cells_certified": 4, "card_peak_utilization_percent": 5}, handle)
        _payload, audit = tool.load_record(path, current={"commit": "ffff000", "dirty": False})
        self.assertTrue(audit["legacy"])
        self.assertFalse(audit["attributed"])
        self.assertEqual(audit["cells_certified"], 0,
                         "a cell that timed three frames certified itself: %s" % audit["cells"])
        self.assertEqual(audit["cells_uncertified"], 1)
        self.assertIn("only 3 timed frame(s)", audit["cells"][0]["gaps"][0])
        self.assertIsNone(audit["cells"][0]["shadow_state"])
        self.assertTrue(any(line.startswith("UNCERTIFIED") and "only 3 timed frame(s)" in line
                            for line in audit["warnings"]), audit["warnings"])
        code, text = _quiet_main(tool, ["--inspect", path])
        self.assertNotEqual(code, tool.EXIT_OK)
        self.assertIn("legacy (no provenance block)", text)
        self.assertIn("only 3 timed frame(s)", text)
        self.assertIn("UNATTRIBUTABLE", text)

    # -- the two verdicts that may not coexist --------------------------------

    def test_a_void_arp_lane_and_a_pass_or_fail_arm_verdict_are_refused(self) -> None:
        """The exact pair the baseline shipped, written out by hand, refused at the door.

        Every cell of the arm is a cell the void lane withdrew, so the arm sentence has nothing left
        to be about, and a record that says both may not be written.
        """
        import tempfile
        tool = self.tool
        record, timing = self._cell(tool)
        on = dict(record, arp="on", timings=[dict(timing, arp_encoder_frames=6,
                                                  frame_encoder_labels=[["atree-arp-frame"]] * 6)])
        payload = {"provenance": tool.build_provenance(_Args(), [on], 5.0,
                                                       git={"commit": "abc1234", "dirty": False,
                                                            "error": ""}),
                   "verdict": {"arp": "VOID -- this compares the shipped path with itself",
                               "voxel0_only_leaves": "OVER the ceiling on 1 certified cell: "
                                                     "6.820 ms against a 5.000 ms limit"},
                   "arms": [on]}
        bad = tool.verdict_contradictions(payload)
        self.assertEqual(len(bad), 1, bad)
        self.assertIn("arm 'voxel0'", bad[0])
        self.assertIn("withdrawn by verdict.arp", bad[0])
        self.assertRaises(tool.ProvenanceError, tool.assert_record_consistent, payload)
        path = os.path.join(tempfile.mkdtemp(prefix="atree_gft_refuse_"), "contradictory.json")
        self.assertRaises(tool.ProvenanceError, tool.write_record, path, payload)
        self.assertFalse(os.path.exists(path), "a refused record still reached the disk")

    def test_an_arm_verdict_quoting_only_the_withdrawn_mode_is_refused(self) -> None:
        """The subtler shape: one surviving cell, and a sentence about the dead one's milliseconds.

        The baseline did this in prose -- "1.801 ms off / 1.801 ms on" -- so the check reads the
        figures a verdict prints and compares them with what the cells that survived the void measured.
        """
        tool = self.tool
        mesh_off, off_timing = _mesh_cell(tool)
        off_timing = _instrumented(off_timing, samples=6, utilization=0, shadow_state="cached")
        off_record = dict(mesh_off, timings=[dict(off_timing, gpu_ms_median=3.200)])
        mesh_on, on_timing = _mesh_cell(tool)
        on_timing = _instrumented(on_timing, samples=6, utilization=0, shadow_state="repainted",
                                  in_frame="painted", paint_frames=6)
        on_record = dict(mesh_on, arp="on", timings=[dict(on_timing, gpu_ms_median=1.801)])
        self.assertEqual(tool.cell_defects(off_record, off_record["timings"][0]), [],
                         "the surviving cell has to be a sound one or rule 1 answers first")
        payload = {"provenance": tool.build_provenance(_Args(), [off_record, on_record], 5.0,
                                                       git={"commit": "abc1234", "dirty": False,
                                                            "error": ""}),
                   "verdict": {"arp": "VOID -- the on cells never carried the arp encoder",
                               "mesh_only_leaves": "UNDER the ceiling: 1.801 ms best median"},
                   "arms": [off_record, on_record]}
        bad = tool.verdict_contradictions(payload)
        self.assertEqual(len(bad), 1, bad)
        self.assertIn("1.801", bad[0])
        self.assertIn("no surviving cell of arm 'mesh' produces", bad[0])
        self.assertRaises(tool.ProvenanceError, tool.assert_record_consistent, payload)

    def test_the_writer_cannot_produce_the_pair_it_refuses(self) -> None:
        """Run the same sweep through :func:`build_verdict` and the arm lane has no verdict left.

        A void ``arp`` lane takes the ``arp=on`` cells out from under the arm, and with nothing
        standing the lane reads UNSUPPORTED, which is not a result a reader can quote. The fault is not
        merely caught on the way back in: the writer has no path to it.
        """
        tool = self.tool
        record, timing = self._cell(tool)
        # A record/3 arp=on cell has to name the raster its frames drew -- the same door that stops
        # it shipping without a frame count. The fault under test is the void arp lane, so the lane
        # gets filled in and the ENCODER labels stay the lying ones.
        on_timing = dict(timing, arp_encoder_frames=0,
                         frame_encoder_labels=[["atree-frame"]] * 6)
        on_timing["renderer_state"] = dict(on_timing["renderer_state"],
                                           arp_visibility_path="indexed",
                                           arp_visibility_counters={"primitive_index": 1,
                                                                   "indexed_pipelines": 3,
                                                                   "index_slots": 3600})
        on = dict(record, arp="on", timings=[on_timing])
        payload = _record_payload(tool, [on])
        self.assertTrue(payload["verdict"]["arp"].lower().startswith("void"),
                        payload["verdict"]["arp"])
        self.assertTrue(payload["verdict"]["voxel0_only_leaves"].lower().startswith("unsupported"),
                        payload["verdict"]["voxel0_only_leaves"])
        self.assertEqual(tool.verdict_contradictions(payload), [])
        self.assertEqual(tool.record_completeness_gaps(payload), [])
        import tempfile
        path = os.path.join(tempfile.mkdtemp(prefix="atree_gft_written_"), "r.json")
        self.assertEqual(tool.write_record(path, payload), path)
        again, audit = tool.load_record(path, current={"commit": "abc1234", "dirty": False})
        self.assertEqual(again["verdict"]["arp"], payload["verdict"]["arp"])
        self.assertEqual(audit["contradictions"], [])
        self.assertFalse(audit["quotable"],
                         "an arm with no certified cell still read quotable: %s" % audit["cells"])

    def test_a_record_with_no_provenance_block_is_not_written(self) -> None:
        import tempfile
        tool = self.tool
        self.assertRaises(tool.ProvenanceError, tool.assert_record_consistent,
                          {"verdict": {"arp": "MEASURED -- 2 cells"}})
        self.assertRaises(tool.ProvenanceError, tool.assert_record_consistent,
                          {"provenance": {"schema": "gpu-frame-time-record/1"}, "verdict": {}})
        record, _timing = self._cell(tool)
        payload = _record_payload(tool, [record])
        self.assertTrue(os.path.exists(tool.write_record(
            os.path.join(tempfile.mkdtemp(prefix="atree_gft_clean_"), "r.json"), payload)),
            "a consistent record was refused")

    def test_a_written_record_round_trips_as_quotable(self) -> None:
        import tempfile
        tool = self.tool
        path = os.path.join(tempfile.mkdtemp(prefix="atree_gft_round_"), "record.json")
        payload = _record_payload(tool, [self._cell(tool)[0]])
        self.assertEqual(tool.write_record(path, payload), path)
        again, audit = tool.load_record(path, current={"commit": "abc1234", "dirty": False})
        self.assertEqual(again["provenance"]["commit"], "abc1234")
        self.assertTrue(audit["attributed"])
        self.assertFalse(audit["stale"])
        self.assertEqual(audit["cells_certified"], 1, audit["cells"])
        self.assertEqual(audit["cells_uncertified"], 0)
        self.assertTrue(audit["quotable"], audit["warnings"])


class EvidenceCertificationTest(unittest.TestCase):
    """Thin evidence is a third state and has to look like one in every place it appears."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def _cell(self, tool, **over):
        record, timing = _voxel_cell(tool)
        return record, _instrumented(timing, **over)

    def test_the_chosen_thresholds_are_stated_where_a_reader_sees_them(self) -> None:
        """Five frames and a card under a fifth busy: the two numbers, and where each is printed.

        The floor is the recorded grid's own: its five-pass cells still moved 5.803 against 2.207 ms
        between runs, so five is the least evidence that can be called a median while being honest
        about the spread. The contention ceiling is the utilization the tool already warns about, so
        a cell is not certified by a standard the console does not already print.
        """
        tool = self.tool
        self.assertEqual(tool.MIN_CERTIFY_SAMPLES, 5)
        self.assertEqual(tool.MAX_CERTIFY_UTILIZATION_PERCENT, tool.BUSY_UTILIZATION_PERCENT)
        self.assertEqual(sorted(tool.SHADOW_STATES), ["cached", "repainted", "unknown"])
        record, timing = self._cell(tool, samples=6, utilization=0, shadow_state="cached")
        text = tool.certification_lines([dict(record, timings=[timing])], 5.0)
        self.assertIn("%d timed frames" % tool.MIN_CERTIFY_SAMPLES, text)
        self.assertIn("%d%% " % tool.MAX_CERTIFY_UTILIZATION_PERCENT, text)
        table = tool.format_table([dict(record, timings=[timing])], 5.0)
        self.assertIn("at least %d timed frames and a card under %d%% utilization" % (
            tool.MIN_CERTIFY_SAMPLES, tool.MAX_CERTIFY_UTILIZATION_PERCENT), table)
        provenance = tool.build_provenance(_Args(), [dict(record, timings=[timing])], 5.0,
                                           git={"commit": "1", "dirty": False, "error": ""})
        self.assertEqual(provenance["thresholds"]["min_samples"], tool.MIN_CERTIFY_SAMPLES)

    def test_three_frames_do_not_certify_a_cell(self) -> None:
        tool = self.tool
        record, timing = self._cell(tool, samples=3, utilization=0, shadow_state="cached")
        gaps = tool.cell_evidence_gaps(record, timing)
        self.assertEqual(len(gaps), 1, gaps)
        self.assertIn("only 3 timed frame(s)", gaps[0])
        self.assertIn(str(tool.MIN_CERTIFY_SAMPLES), gaps[0])
        self.assertEqual(tool.cell_defects(record, timing), [],
                         "thin evidence is not a defect, and must not be reported as one")
        self.assertFalse(tool.cell_certified(record, timing, 5.0))
        self.assertFalse(tool.cell_certification(record, timing, 5.0)["certified"])
        self.assertTrue(tool.cell_certification(record, timing, 5.0)["defect_free"])
        self.assertEqual(tool._evidence_cell(timing), "thin")
        state, why = tool.acceptance_cell_state(record, timing, 5.0)
        self.assertNotEqual(state, "PASS", "the grid passed a cell of three frames")
        self.assertIn("only 3 timed frame(s)", " ".join(why))
        self.assertEqual(tool.run_verdict([(record, timing, [], gaps)], 5.0)[0],
                         tool.EXIT_INVALID_CELLS)
        self.assertEqual(len(tool.thin_evidence_lines([(record, timing, [], gaps)])), 1)

    def test_the_floor_itself_certifies_a_cell(self) -> None:
        tool = self.tool
        record, timing = self._cell(tool, samples=tool.MIN_CERTIFY_SAMPLES, utilization=19,
                                    shadow_state="cached")
        self.assertEqual(tool.cell_evidence_gaps(record, timing), [])
        self.assertTrue(tool.cell_certified(record, timing, 5.0))
        self.assertEqual(tool._evidence_cell(timing), "certified")
        code, breach, invalid = tool.run_verdict([(record, timing, [], [])], 5.0)
        self.assertEqual((code, breach, invalid), (tool.EXIT_OK, [], []))

    def test_a_busy_card_does_not_certify_a_cell(self) -> None:
        tool = self.tool
        record, timing = self._cell(tool, samples=9, utilization=44, shadow_state="cached")
        gaps = tool.cell_evidence_gaps(record, timing)
        self.assertEqual(len(gaps), 1, gaps)
        self.assertIn("44% utilization", gaps[0])
        self.assertIn("20%", gaps[0], "the gate a cell has to clear is named in its own sentence")
        self.assertFalse(tool.cell_certified(record, timing, 5.0))
        self.assertEqual(tool._evidence_cell(timing), "busy")
        self.assertEqual(tool.cell_certification(record, timing, 5.0)["card_utilization_percent"], 44)

    def test_the_busier_of_the_two_card_readings_governs_the_cell(self) -> None:
        """The sampler reads before and after the bracket; neither reading may be taken alone.

        A cell that started on an idle card and finished on a busy one was contended while it ran.
        """
        tool = self.tool
        record, timing = self._cell(tool, samples=9, utilization=1, shadow_state="cached")
        timing["gpu_load_after"] = {"utilization_percent": 80, "memory_used_mib": 9000,
                                   "sm_clock_mhz": 1900}
        self.assertEqual(tool.card_utilization_percent_of(
            timing["gpu_load_before"], timing["gpu_load_after"]), 80)
        self.assertEqual(tool.card_utilization_percent(timing), 1,
                         "the filed aggregate is what the cell recorded, not a re-read guess")
        # ``time_frames`` files that aggregate off both readings, so a late spike is inside the
        # record by the time a reader has it. Without the aggregate the two lanes alone decide it.
        bare = dict(timing)
        bare.pop("card_utilization_percent")
        self.assertEqual(tool.card_utilization_percent(bare), 80)
        self.assertIn("80% utilization", " ".join(tool.cell_evidence_gaps(record, bare)))

    def test_a_cell_that_recorded_neither_lane_is_unknown_not_clean(self) -> None:
        """The 2026-12 record of three frames looked certified because nothing ever asked.

        A timing with no ``samples`` lane is judged by the record's audit rather than by an invented
        count -- mid-run, the instrument is about to write it -- but it never reads as certified
        evidence in a table or in a file.
        """
        tool = self.tool
        record, timing = _voxel_cell(tool)
        self.assertEqual(tool.cell_evidence_gaps(record, timing), [])
        self.assertEqual(tool._evidence_cell(timing), "frames?+card?")
        audit = tool.classify_record({"provenance": {},
                                      "arms": [dict(record, timings=[timing])],
                                      "verdict": {}}, current={"commit": "ffff000"})
        self.assertEqual(len(audit["cells"]), 1)
        self.assertFalse(audit["cells"][0]["certified"])
        self.assertIn("never stated how many frames", audit["cells"][0]["gaps"][0])
        self.assertEqual(audit["cells_certified"], 0)
        self.assertTrue(any(line.startswith("UNCERTIFIED") for line in audit["warnings"]),
                        audit["warnings"])

    def test_a_thin_cell_still_reports_a_breach_it_measured(self) -> None:
        """Short samples may not HIDE a slow frame; they may only not certify a fast one.

        ``--samples 2 --ceiling 0.001`` has to leave by the ceiling door with the breach marked as
        unfit to quote, or the evidence gate would turn a measured failure into a shrug.
        """
        tool = self.tool
        record, timing = self._cell(tool, samples=2, utilization=0, shadow_state="cached")
        timing["gpu_ms_median"] = 6.82
        code, breach, invalid = tool.run_verdict(
            [(record, timing, [], tool.cell_evidence_gaps(record, timing))], 5.0)
        self.assertEqual(code, tool.EXIT_OVER_CEILING)
        self.assertEqual(len(breach), 1, breach)
        self.assertIn("6.820 ms", breach[0])
        self.assertIn("NOT CERTIFIED", breach[0])
        self.assertEqual(invalid, [])

    def test_the_certification_block_prints_beside_the_milliseconds(self) -> None:
        tool = self.tool
        thin_record, thin = self._cell(tool, samples=2, utilization=0, shadow_state="repainted",
                                       paint_frames=2)
        good_record, good = self._cell(tool, samples=6, utilization=0, shadow_state="cached")
        text = tool.certification_lines(
            [dict(thin_record, timings=[thin]), dict(good_record, timings=[good])], 5.0,
            ["verdict.mesh_only_leaves disagrees with verdict.arp"])
        self.assertIn("NOT CERTIFIED (2 frame(s)", text)
        self.assertIn("certified (6 frame(s)", text)
        self.assertIn("repainted(2/2 frames)", text)
        self.assertIn("VERDICT CONTRADICTION", text)
        self.assertIn("1 of 2 cell(s) certify", text)

    def test_the_table_carries_the_shadow_and_evidence_columns(self) -> None:
        tool = self.tool
        for column in ("shadow", "evid"):
            self.assertIn(column, tool.TABLE_HEADERS)
        record, timing = self._cell(tool, samples=3, utilization=0, shadow_state="repainted",
                                    paint_frames=1, frames=3)
        table = tool.format_table([dict(record, timings=[timing])], 5.0)
        self.assertIn("repainted(1/3 frames)", table)
        self.assertIn("thin", table)
        self.assertIn("evid = can this cell's milliseconds be quoted at all", table,
                      "the legend has to say what the column is, not just print a word")
        self.assertIn("shadow = whether the timed frames painted the shadow map", table)

    def test_the_record_counts_certified_cells_strictly(self) -> None:
        """``cells_certified`` used to count a 3-frame cell on a busy card as certified evidence."""
        import tempfile
        tool = self.tool
        thin_record, thin = self._cell(tool, samples=3, utilization=60, shadow_state="unknown")
        good_record, good = self._cell(tool, samples=8, utilization=0, shadow_state="cached")
        good_record = dict(good_record, timings=[good])
        thin_record = dict(thin_record, timings=[thin])
        records = [thin_record, good_record]
        rows = [(rec, rec["timings"][0], tool.cell_defects(rec, rec["timings"][0]),
                 tool.cell_evidence_gaps(rec, rec["timings"][0])) for rec in records]
        payload = _record_payload(tool, records)
        payload["cells_certified"] = len([row for row in rows if not row[2] and not row[3]])
        payload["cells_thin_evidence"] = len([row for row in rows if row[3] and not row[2]])
        self.assertEqual(payload["cells_certified"], 1)
        self.assertEqual(payload["cells_thin_evidence"], 1)
        self.assertEqual(payload["provenance"]["cells"], 2)
        self.assertEqual(payload["provenance"]["samples_per_cell_min"], 3)
        self.assertEqual(payload["provenance"]["shadow_state"], "unknown")
        path = os.path.join(tempfile.mkdtemp(prefix="atree_gft_counts_"), "r.json")
        tool.write_record(path, payload)
        _again, audit = tool.load_record(path, current={"commit": "abc1234", "dirty": False})
        self.assertEqual(audit["cells_certified"], 1)
        self.assertEqual(audit["cells_uncertified"], 1)
        self.assertTrue(audit["quotable"],
                        "one certified cell is enough to quote that cell: %s" % audit["warnings"])


class ShadowEvidenceTest(unittest.TestCase):
    """Where the shadow lane's answer comes from, and what it is allowed to claim.

    The rule is that the renderer is ASKED, not assumed: ``stats()["arp"]["stages"]["shadow"]`` is the
    shadow stage's own report and it carries SPEC 5.3's ``shadow_paints`` and ``shadow_reused``, and
    the recorded per-frame pass labels are read beside it. All three answers -- painted inside the
    bracket, reused a map painted before it, ran no prepass at all -- are different quantities, and a
    cell that states the wrong one is the difference between an ARP frame and a shipped frame, which
    here is worth milliseconds.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def _state(self, paints=None, reuses=None, reported=True, present=True, available=True):
        """A :func:`renderer_voxel_state` reading, built from the ARP shape ``stats()`` answers with."""
        arp = {"active": True, "enabled": True,
               "stages": {"reported": True,
                          "shadow": ({"reported": reported, "enabled": True,
                                      "shadow_paints": paints, "shadow_reused": reuses,
                                      "encodes": 4} if present else {})}}
        return {"available": available, "voxel_backend": "hardware",
                "voxel_granularity": "voxel",
                "shadow": self.tool.renderer_shadow_lane(arp)}

    def test_the_lane_reads_the_shadow_stages_own_counters(self) -> None:
        tool = self.tool
        lane = tool.renderer_shadow_lane({"active": True, "stages": {"reported": True, "shadow": {
            "reported": True, "enabled": True, "shadow_paints": 11, "shadow_reused": 5,
            "encodes": 16}}})
        self.assertEqual((lane["present"], lane["reported"]), (True, True))
        self.assertEqual((lane["paints"], lane["reuses"], lane["encodes"]), (11, 5, 16))
        self.assertTrue(lane["enabled"])
        self.assertTrue(lane["arp_active"])

    def test_a_stage_that_has_never_reported_is_not_read_as_zero_paints(self) -> None:
        """``reported: false`` means the lane measured nothing, not that the map was not painted."""
        tool = self.tool
        lane = tool.renderer_shadow_lane({"active": False, "stages": {"reported": False}})
        self.assertFalse(lane["present"])
        self.assertIsNone(lane["paints"])
        evidence = tool.shadow_evidence({"available": True, "shadow": lane},
                                        {"available": True, "shadow": lane}, [])
        self.assertEqual(evidence["shadow_in_frame"], "unreadable")
        self.assertEqual(evidence["shadow_state"], "unknown")

    def test_the_counter_deltas_across_the_cell_decide_the_state(self) -> None:
        tool = self.tool
        before = self._state(paints=20, reuses=4)
        painted = tool.shadow_evidence(before, self._state(paints=26, reuses=4),
                                      [{"encoder_labels": ["atree-arp-frame"],
                                        "pass_ms": {"arp-shadow-paint": 0.4}}] * 6)
        self.assertEqual(painted["shadow_state"], "repainted")
        self.assertEqual(painted["shadow_in_frame"], "painted")
        self.assertEqual(painted["paints_delta"], 6)
        self.assertEqual(painted["paint_frames"], 6)
        self.assertIn("painted the shadow map inside the bracket", painted["note"])
        reused = tool.shadow_evidence(before, self._state(paints=20, reuses=10),
                                     [{"encoder_labels": ["atree-arp-frame"],
                                       "pass_ms": {"arp_ao_gtao": 0.5}}] * 6)
        self.assertEqual(reused["shadow_state"], "cached")
        self.assertEqual(reused["shadow_in_frame"], "reused")
        self.assertEqual(reused["reuses_delta"], 6)
        self.assertEqual(reused["paint_frames"], 0)
        self.assertIn("outside the bracket", reused["note"])

    def test_the_shipped_path_answers_no_prepass_rather_than_nothing(self) -> None:
        """A shipped frame has no shadow stage to ask, and that is a read answer, not a missing one."""
        tool = self.tool
        shipped = {"available": True, "shadow": tool.renderer_shadow_lane(None)}
        evidence = tool.shadow_evidence(shipped, shipped,
                                       [{"encoder_labels": ["atree-frame"],
                                         "pass_ms": {"pass_0": 1.5}}] * 6)
        self.assertEqual(evidence["shadow_in_frame"], "none")
        self.assertEqual(evidence["shadow_state"], "cached")
        self.assertIn("the shipped path has none", evidence["note"])
        self.assertEqual(tool._shadow_cell({"shadow_state": "cached",
                                           "shadow_evidence": evidence}), "cached(no prepass)")

    def test_a_recorded_paint_label_outranks_a_silent_counter(self) -> None:
        """A frame that names ``arp-shadow-paint`` in its own bracket was painted, counters or not.

        The counters are cumulative over the renderer's life and can be moved by anything else in the
        process; the label is a fact about the frame that was timed.
        """
        tool = self.tool
        before = self._state(paints=20, reuses=40)
        after = self._state(paints=20, reuses=46)
        rows = ([{"encoder_labels": ["atree-arp-frame"],
                  "pass_ms": {"arp-shadow-paint": 0.31, "pass_0": 3.9}}] * 2 +
                [{"encoder_labels": ["atree-arp-frame"], "pass_ms": {"pass_0": 3.8}}] * 4)
        evidence = tool.shadow_evidence(before, after, rows)
        self.assertEqual(evidence["shadow_state"], "repainted")
        self.assertEqual((evidence["paint_frames"], evidence["frames"]), (2, 6))
        self.assertEqual(evidence["paints_delta"], 0)
        self.assertEqual(tool._shadow_cell({"shadow_state": "repainted",
                                            "shadow_evidence": evidence}), "repainted(2/6 frames)")

    def test_a_renderer_that_could_not_answer_stays_unknown(self) -> None:
        tool = self.tool
        blind = {"available": False}
        evidence = tool.shadow_evidence(blind, blind,
                                       [{"encoder_labels": ["atree-arp-frame"], "pass_ms": {}}])
        self.assertEqual(evidence["shadow_state"], "unknown")
        self.assertFalse(evidence["counters_readable"])
        self.assertEqual(tool._shadow_cell({"shadow_evidence": evidence}), "unrecorded")
        self.assertEqual(tool._shadow_cell({"shadow_state": "cached", "shadow_evidence":
                                           {"shadow_in_frame": "reused"}}), "cached(reused map)")
        self.assertEqual(tool.shadow_state_of({}), "unknown")

    def test_every_timing_the_instrument_writes_carries_the_shadow_lane(self) -> None:
        """A stalled cell answers the shadow question too, because it still gets a row in the table.

        ``stalled_timing`` is the only other producer of a timing dict, and a record whose fast cells
        say ``cached`` while its wedged ones say nothing is a record a reader has to guess at.
        """
        tool = self.tool
        rows = [{"encoder_labels": ["atree-arp-frame"], "pass_ms": {"arp-shadow-paint": 0.4}}]
        timing = tool.stalled_timing(1280, 720, 1, "map readback stalled",
                                     state=self._state(paints=20, reuses=4), rows=rows,
                                     channel="base_color")
        self.assertEqual(timing["samples"], len(rows),
                         "a stalled cell claims frames it never resolved")
        self.assertEqual(timing["shadow_state"], "repainted", timing["shadow_evidence"])
        self.assertEqual(timing["shadow_evidence"]["paint_frames"], 1)
        self.assertIsNone(timing["card_utilization_percent"],
                         "a stalled cell invented a card reading")
        self.assertEqual(tool._evidence_cell(timing), "thin+card?",
                         "a stalled cell invents neither a frame count nor a card reading")
        self.assertTrue(tool.cell_defects({"arm": "voxel0", "arp": "on"}, timing))

    def test_a_fresh_record_may_not_omit_the_lanes_only_the_writer_knows(self) -> None:
        """A record written without ``samples`` or a shadow lane is next week's legacy file.

        Refusing at the writer is the one place both facts are free; by the time a reader holds the
        file, "the cell painted nothing" and "nobody looked" are indistinguishable.
        """
        import tempfile
        tool = self.tool
        record, timing = _voxel_cell(tool)
        bare = _record_payload(tool, [dict(record, timings=[timing])])
        gaps = tool.record_completeness_gaps(bare)
        self.assertIn("states no frame count", " ".join(gaps))
        self.assertIn("states no shadow lane", " ".join(gaps))
        self.assertRaises(tool.ProvenanceError, tool.assert_record_consistent, bare)
        path = os.path.join(tempfile.mkdtemp(prefix="atree_gft_bare_"), "bare.json")
        self.assertRaises(tool.ProvenanceError, tool.write_record, path, bare)
        self.assertFalse(os.path.exists(path))
        half = tool.record_provenance(bare)
        half["thresholds"] = {"min_samples": 1, "max_utilization_percent": 99}
        self.assertIn("does not restate the evidence thresholds",
                      " ".join(tool.record_completeness_gaps(bare)))



class AcceptanceEvidenceTest(unittest.TestCase):
    """The four-cell answer states its evidence too, or it is the old verdict with a new table."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def _cell(self, tool, arm, **over):
        record, timing = (_mesh_cell(tool) if arm == "mesh" else _voxel_cell(tool))
        timing = _instrumented(timing, samples=over.pop("samples", 6), utilization=0,
                               shadow_state="cached")
        return dict(record, timings=[timing]), timing

    def test_a_thin_cell_is_not_a_pass_in_the_acceptance_grid(self) -> None:
        tool = self.tool
        record, timing = self._cell(tool, "voxel0", samples=4)
        state, why = tool.acceptance_cell_state(record, timing, 5.0)
        self.assertEqual(state, "INVALID", "the grid called a 4-frame cell a PASS")
        self.assertIn("only 4 timed frame(s)", " ".join(why))

    def test_the_acceptance_row_carries_the_evidence_it_was_judged_on(self) -> None:
        """A PASS that does not say how many frames it took is the claim this grid exists to avoid."""
        tool = self.tool
        payload, lines = self._grid(tool, samples=6)
        self.assertEqual(payload["evidence_floor"],
                         {"min_samples": tool.MIN_CERTIFY_SAMPLES,
                          "max_utilization_percent": tool.MAX_CERTIFY_UTILIZATION_PERCENT})
        rows = [row for row in payload["cells"].values() if row.get("state") == "PASS"]
        self.assertEqual(len(rows), 2, "the clean grid did not pass both arms: %s" % payload["cells"])
        for row in rows:
            self.assertEqual(row["samples"], 6)
            self.assertEqual(row["card_utilization_percent"], 0)
            self.assertEqual(row["shadow_state"], "cached")
            self.assertTrue(row["certified"])
            self.assertEqual(row["evidence_gaps"], [])
        self.assertIn("frames 6 shadow cached", " ".join(lines))

    def test_a_thin_cell_keeps_its_row_and_loses_its_pass(self) -> None:
        """Two frames is stated as the problem, not quietly left out of the answer."""
        tool = self.tool
        payload, _lines = self._grid(tool, samples=2)
        thin = [row for row in payload["cells"].values() if row.get("samples") == 2]
        self.assertEqual(len(thin), 2, payload["cells"])
        for row in thin:
            self.assertEqual(row["state"], "INVALID")
            self.assertFalse(row["certified"])
            self.assertIn("only 2 timed frame(s)", " ".join(row["evidence_gaps"]))
            self.assertIn("only 2 timed frame(s)", " ".join(row["defects"]))
        self.assertEqual(tool.acceptance_exit(payload), tool.EXIT_INVALID_CELLS)

    def _grid(self, tool, samples):
        """The two 1280x720 cells, reported the way ``--acceptance`` reports them."""
        mesh, _mesh_timing = self._cell(tool, "mesh", samples=samples)
        voxel, _voxel_timing = self._cell(tool, "voxel0", samples=samples)
        verdicts = [(rec, rec["timings"][0], tool.cell_defects(rec, rec["timings"][0]),
                     tool.cell_evidence_gaps(rec, rec["timings"][0]))
                    for rec in (mesh, voxel)]
        lines, _gaps, payload = tool.acceptance_report(
            [mesh, voxel], verdicts, ["mesh", "voxel0"], [(1280, 720), (1920, 1080)], 5.0)
        return payload, lines


# -----------------------------------------------------------------------------
# which visibility raster the timed frame drew
# -----------------------------------------------------------------------------
#
# ``8b4bcba`` put ``primitive-index`` on the shared default device, so from that commit every
# product door builds the ``draw_indexed`` visibility raster while a timing device that never asked
# for the feature keeps bracketing the plain ``draw`` one. The two are four and a half times apart
# at the vertex stage on the tier D bake (``49ddd56``: 84,116,124 ``vertex_slots`` against
# 18,692,472 ``vertex_records``, same triangles, same 292 draws), so "under 5 ms" stopped being one
# claim and became a claim about whichever arm the harness happened to build. These classes pin the
# three things that make the split visible: the ask, which is conditional because a card without the
# feature has exactly one arm to measure; the lane, which is read off the live stage object because
# ``stats()["arp"]["stages"]["visibility"]`` collapses to the same answer either way; and the defect
# rule, which voids the cell that timed the arm the product does not ship.


class _StubStage(object):
    """One ARP stage object that answers ``stats()`` with exactly the counters named here."""

    def __init__(self, report):
        self._report = dict(report or {})

    def stats(self):
        return dict(self._report)


class _StubPair(object):
    """The ``advrender.stages.StagePair`` shape: an ordered ``members`` of ``(label, stage)``."""

    def __init__(self, members):
        self.members = tuple(members)


class _StubArp(object):
    """``renderer._arp``: a slot name to the object that slot holds."""

    def __init__(self, slots):
        self._slots = dict(slots)

    def stage(self, name):
        return self._slots.get(name)


class _StubVisibilityRenderer(object):
    """A renderer whose ``visibility`` slot reports the counters named here, and nothing else.

    ``visibility_members`` is the pair the real slot holds (``ArpVisibilityStage`` first,
    ``ArpGroundStage`` second); ``bare`` stands for a slot wired to a single stage object, which is
    what a stub pipeline hands back.
    """

    def __init__(self, visibility_members=None, bare=None, raises=False):
        if raises:
            class _Boom(object):
                def stage(self, name):
                    raise RuntimeError("the pipeline is gone")
            self._arp = _Boom()
            return
        if bare is not None:
            self._arp = _StubArp({"visibility": _StubStage(bare)})
        elif visibility_members is not None:
            self._arp = _StubArp({"visibility": _StubPair(
                [("arp-visibility", _StubStage(visibility_members[0])),
                 ("arp-ground", _StubStage(visibility_members[1]))])})
        else:
            self._arp = None

    def stats(self):
        return {}


def _arm_cell(tool, path=None, counters=None, delta=None, features=None, arp="on"):
    """A clean arp=on mesh cell carrying the lanes this schema writes beside the milliseconds.

    ``features`` of ``None`` leaves the ``device_features`` lane out entirely, which is the shape of
    a hand built cell and of every record written before this schema; the defect rule reads that
    absence as "not proven", exactly as the encoder guard reads an absent frame label lane.
    """
    record, timing = _mesh_cell(tool)
    timing = _instrumented(timing, samples=6, utilization=0, shadow_state="cached")
    state = dict(timing["renderer_state"])
    if path is not None or counters is not None:
        state["arp_visibility_path"] = path
        state["arp_visibility_counters"] = dict(counters or {})
    timing["renderer_state"] = state
    if delta is not None:
        timing["arp_visibility_delta"] = dict(delta)
    want = tool.ARP_FRAME_ENCODER if str(arp).strip().lower() == "on" else tool.FRAME_ENCODER
    timing = dict(timing, gpu_ms_encoders=[want])
    record = dict(record, arp=arp)
    if features is not None:
        record["device_features"] = sorted(features)
    return record, timing


CAPABLE = ("timestamp-query", "timestamp-query-inside-encoders", "primitive-index")
PLAIN_CARD = ("timestamp-query", "timestamp-query-inside-encoders")
INDEXED_TALLY = {"primitive_index": 1, "indexed_pipelines": 3, "index_slots": 72673137,
                 "vertex_records": 72673137, "primitives": 24224379, "draws": 292, "frames": 34}
PLAIN_TALLY = {"vertex_slots": 823628886, "draws": 292, "frames": 34}


class VisibilityArmLaneTest(unittest.TestCase):
    """What the live stage object says, and the four answers the lane is allowed to give.

    No card: every case here is a stub whose ``stats()`` returns the counters
    ``advrender/raster.py`` writes, so the reader of the lane is pinned without a GPU and without
    the picture being re-rendered three hundred times.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def test_an_indexed_stage_reports_indexed(self) -> None:
        renderer = _StubVisibilityRenderer(bare=dict(INDEXED_TALLY))
        lane = self.tool.arp_visibility_path(renderer)
        self.assertEqual(lane["path"], "indexed", lane)
        self.assertEqual(lane["counters"]["indexed_pipelines"], 3)
        self.assertNotIn("vertex_slots", lane["counters"],
                         "the indexed arm never writes vertex_slots; a reader must not invent one")

    def test_a_plain_draw_stage_reports_non_indexed(self) -> None:
        renderer = _StubVisibilityRenderer(bare=dict(PLAIN_TALLY))
        lane = self.tool.arp_visibility_path(renderer)
        self.assertEqual(lane["path"], "non-indexed", lane)
        self.assertEqual(lane["counters"]["vertex_slots"], 823628886,
                         "the number that hid in the record has to reach the record by name")

    def test_a_stage_that_registered_but_never_drew_says_asked_not_built(self) -> None:
        """``_counters`` is born with frames/draws/draws_skipped, so an empty slot is not silence."""
        renderer = _StubVisibilityRenderer(bare={"frames": 0, "draws": 0, "draws_skipped": 0})
        self.assertEqual(self.tool.arp_visibility_path(renderer)["path"], "asked-not-built")

    def test_the_ground_stage_of_the_same_slot_is_not_read_as_an_answer(self) -> None:
        """``visibility`` is a PAIR, and only the first member knows about rasters.

        ``ArpGroundStage`` reports ``draws`` and ``frames`` and no arm key at all. A reader that took
        the first member with any counters would call an indexed frame ``asked-not-built`` the
        moment the ordering changed, so the arm-bearing member is searched for by its keys.
        """
        renderer = _StubVisibilityRenderer(visibility_members=[dict(INDEXED_TALLY),
                                                              {"draws": 1, "frames": 34}])
        self.assertEqual(self.tool.arp_visibility_path(renderer)["path"], "indexed")
        flipped = _StubVisibilityRenderer(visibility_members=[{"draws": 1, "frames": 34},
                                                             dict(INDEXED_TALLY)])
        self.assertEqual(self.tool.arp_visibility_path(flipped)["path"], "indexed",
                         "the arm answer must not depend on which member of the pair is asked")

    def test_a_renderer_that_cannot_answer_says_nothing(self) -> None:
        for maker in (lambda: _StubVisibilityRenderer(), lambda: _StubVisibilityRenderer(raises=True),
                      lambda: object()):
            with self.subTest(renderer=maker().__class__.__name__):
                lane = self.tool.arp_visibility_path(maker())
                self.assertIsNone(lane["path"], lane)
                self.assertEqual(lane["counters"], {})

    def test_renderer_state_carries_the_lanes_the_verdict_reads(self) -> None:
        renderer = _StubVisibilityRenderer(bare=dict(PLAIN_TALLY))
        state = self.tool.renderer_voxel_state(renderer)
        self.assertTrue(state["available"])
        self.assertEqual(state["arp_visibility_path"], "non-indexed", state)
        self.assertEqual(state["arp_visibility_counters"]["vertex_slots"], 823628886)
        blank = self.tool.renderer_voxel_state(_StubVisibilityRenderer())
        self.assertIsNone(blank["arp_visibility_path"],
                          "a renderer with no ARP slot states that it knows nothing, not that it "
                          "drew the shipped arm")

    def test_the_delta_differences_the_draw_counters_and_never_the_gauges(self) -> None:
        """``indexed_pipelines`` is ``len(dict)``, the same three objects every reading.

        A difference of a gauge is a number that cannot mean anything, and the delta is what decides
        whether this cell drew the shipped raster, so the gauges stay out of it.
        """
        before = {"arp_visibility_counters": {"primitive_index": 1, "indexed_pipelines": 3,
                                            "index_slots": 100, "vertex_slots": 7, "frames": 2}}
        after = {"arp_visibility_counters": {"primitive_index": 1, "indexed_pipelines": 3,
                                           "index_slots": 400, "vertex_slots": 7, "frames": 5}}
        delta = self.tool._visibility_delta(before, after)
        self.assertEqual(delta["index_slots"], 300, delta)
        self.assertEqual(delta["frames"], 3, delta)
        self.assertEqual(delta["vertex_slots"], 0, "the cell drew no plain vertices")
        self.assertNotIn("indexed_pipelines", delta, "a gauge has no delta to report")
        self.assertNotIn("primitive_index", delta)

    def test_the_delta_is_silent_when_a_reading_has_no_lane(self) -> None:
        self.assertEqual(self.tool._visibility_delta({}, {}), {})
        self.assertEqual(self.tool._visibility_delta(
            {"arp_visibility_counters": {"index_slots": 5}}, None), {})


class VisibilityArmDefectTest(unittest.TestCase):
    """The cell that timed the wrong raster answers for nothing -- and the one that could not help
    itself does not.

    Both halves are the point. Asking for ``primitive-index`` unconditionally would turn the explicit
    door into ``RenderDeviceError`` on a card that has no indexed arm, so the harness asks only when
    the adapter offers it; the price of that courtesy is that a non-indexed cell is now ambiguous,
    and the rule has to tell "this card has no indexed arm" from "this card built one and the stage
    refused it".
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def test_a_capable_device_that_drew_plain_vertices_is_invalid(self) -> None:
        tool = self.tool
        record, timing = _arm_cell(tool, path="non-indexed", counters=dict(PLAIN_TALLY),
                                   delta=dict(PLAIN_TALLY), features=CAPABLE)
        defects = tool.visibility_arm_defects(record, timing)
        self.assertTrue(defects, defects)
        self.assertIn("NON indexed", defects[0])
        self.assertIn("primitive-index", defects[0], "the sentence has to name the feature it asked")
        self.assertIn("vertex_slots=823628886", defects[0],
                      "and the counter that proves it: %s" % defects[0])
        self.assertEqual(tool.frame_encoder_labels(timing) is None, True,
                         "this case is about the raster, not the encoder label")

    def test_the_same_cell_on_a_card_without_the_feature_is_not_convicted(self) -> None:
        """The asymmetry the conditional ask buys: a card with no indexed arm measured its only arm.

        Same counters, same stage answer, one feature name missing from the record's device lane.
        Flagging this cell would make the harness fail a machine for what the machine is, which is
        the thing :func:`harness_require_device` refuses to do.
        """
        tool = self.tool
        record, timing = _arm_cell(tool, path="non-indexed", counters=dict(PLAIN_TALLY),
                                   delta=dict(PLAIN_TALLY), features=PLAIN_CARD)
        self.assertEqual(tool.visibility_arm_defects(record, timing), [])
        self.assertEqual(tool.cell_defects(record, timing), [])
        self.assertTrue(tool.cell_certified(record, timing, 5.0),
                        "a degraded card is a slow card, not a defective measurement")

    def test_an_indexed_cell_on_a_capable_device_is_clean(self) -> None:
        tool = self.tool
        record, timing = _arm_cell(tool, path="indexed", counters=dict(INDEXED_TALLY),
                                   delta={"index_slots": 72673137, "vertex_slots": 0,
                                          "vertex_records": 72673137, "frames": 6},
                                   features=CAPABLE)
        self.assertEqual(tool.visibility_arm_defects(record, timing), [])
        self.assertEqual(tool.cell_defects(record, timing), [])
        self.assertTrue(tool.cell_certified(record, timing, 5.0))

    def test_this_cells_own_draws_outrank_the_renderers_life_totals(self) -> None:
        """One renderer times every cell, so an earlier cell's arm is not this cell's crime.

        ``_decline_delta`` exists for exactly this reason on the voxel counters; the stage totals are
        the same shape one door later. Without the delta, the cell after a downgraded frame would be
        voided for vertices it never drew.
        """
        tool = self.tool
        record, timing = _arm_cell(
            tool, path="non-indexed",
            counters={"vertex_slots": 823628886, "index_slots": 72673137, "frames": 40},
            delta={"vertex_slots": 0, "index_slots": 72673137, "vertex_records": 72673137},
            features=CAPABLE)
        self.assertEqual(tool.visibility_arm_defects(record, timing), [],
                         "the cumulative lane blamed this cell for an earlier cell's plain draws")

    def test_a_record_that_never_named_its_device_is_not_judged(self) -> None:
        """"Unrecorded" is neither proof nor refutation, the rule the encoder label already follows."""
        tool = self.tool
        record, timing = _arm_cell(tool, path="non-indexed", counters=dict(PLAIN_TALLY),
                                   delta=dict(PLAIN_TALLY))
        self.assertNotIn("device_features", record)
        self.assertEqual(tool.visibility_arm_defects(record, timing), [])

    def test_a_capable_device_that_reported_no_raster_at_all_says_so(self) -> None:
        tool = self.tool
        record, timing = _arm_cell(tool, features=CAPABLE)
        timing = dict(timing, renderer_state={"available": True})
        defects = tool.visibility_arm_defects(record, timing)
        self.assertTrue(defects, defects)
        self.assertIn("cannot be attributed to the frame the product ships", defects[0])
        unknown = _arm_cell(tool, path="asked-not-built", counters={"draws": 0, "frames": 0},
                            delta={}, features=CAPABLE)
        self.assertTrue(any("never reported which ARP visibility raster" in line
                            for line in tool.visibility_arm_defects(*unknown)),
                        tool.visibility_arm_defects(*unknown))

    def test_the_rule_only_speaks_about_arp_on_cells(self) -> None:
        tool = self.tool
        for arp in ("off", "none", None, ""):
            with self.subTest(arp=arp):
                record, timing = _arm_cell(tool, path="non-indexed", counters=dict(PLAIN_TALLY),
                                           delta=dict(PLAIN_TALLY), features=CAPABLE, arp=arp)
                self.assertEqual(tool.visibility_arm_defects(record, timing), [],
                                 "an arp=off cell draws no ARP raster to be wrong about")

    def test_the_defect_voids_the_cell_and_the_run(self) -> None:
        """The whole point of the rule: a wrong arm must not read as a fast frame.

        Checked at all three places a reader meets it -- the per-cell certification, the table, and
        the exit code -- because the recorded baseline is the proof that a gate which only prints a
        note is a gate that gets walked past.
        """
        tool = self.tool
        record, timing = _arm_cell(tool, path="non-indexed", counters=dict(PLAIN_TALLY),
                                   delta=dict(PLAIN_TALLY), features=CAPABLE)
        defects = tool.cell_defects(record, timing)
        self.assertTrue(any("NON indexed" in line for line in defects), defects)
        cert = tool.cell_certification(record, timing, 5.0)
        self.assertFalse(cert["defect_free"], cert)
        self.assertFalse(cert["certified"], cert)
        self.assertTrue(any("NON indexed" in line for line in cert["defects"]), cert["defects"])
        code, breach, invalid = tool.run_verdict([(record, timing, defects, [])], 5.0)
        self.assertEqual(code, tool.EXIT_INVALID_CELLS, "a wrong-arm cell left by %d" % code)
        self.assertEqual(breach, [], "an invalid cell has no milliseconds worth calling a breach")
        self.assertIn("arp=on", invalid[0])
        table = tool.format_table([dict(record, timings=[timing])], 5.0)
        rows = [line for line in table.splitlines() if line.strip().startswith("mesh")]
        self.assertEqual(len(rows), 1, table)
        fields = [field.strip() for field in rows[0].split("  ") if field.strip()]
        self.assertEqual(fields[-2], "NO(1)", "the valid column read %r" % fields[-2])
        self.assertEqual(fields[-1], "invalid",
                         "a wrong-arm cell under the ceiling must not offer a pass: %s" % rows[0])

    def test_the_evidence_gates_stay_separate_from_the_arm_gate(self) -> None:
        """Thin evidence is a GAP and a wrong arm is a DEFECT; the two must not merge."""
        tool = self.tool
        record, timing = _arm_cell(tool, path="indexed", counters=dict(INDEXED_TALLY),
                                   delta={"index_slots": 100}, features=CAPABLE)
        thin = dict(timing, samples=2)
        self.assertEqual(tool.visibility_arm_defects(record, thin), [])
        self.assertEqual(tool.cell_defects(record, thin), [])
        self.assertTrue(tool.cell_evidence_gaps(record, thin),
                        "2 frames is still too few to certify, arm lane or not")


class HarnessDeviceAskTest(unittest.TestCase):
    """The ask itself, against stand-in adapters. No device is created by this class.

    :func:`harness_require_device` goes through the explicit door, which RAISES for a required
    feature the adapter lacks. That is correct for the two timestamp features -- a device without
    them cannot be timed at all -- and wrong for the arm feature, whose absence should cost a slower
    draw. So the arm name is added only when the adapter advertises it, and these cases prove the
    door can never be handed a name the card cannot grant.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def setUp(self) -> None:
        from atreeviewer.render import device as device_module
        self.device_module = device_module
        self.saved = (device_module.get_device, device_module.pick_adapter)
        self.asked = []

    def tearDown(self) -> None:
        self.device_module.get_device, self.device_module.pick_adapter = self.saved

    def _install(self, offered, adapter_raises=False):
        tool = self.tool
        module = self.device_module

        class _Adapter(object):
            features = set(str(f) for f in offered)
            summary = "stand-in adapter"

            def __init__(self):
                if adapter_raises:
                    raise RuntimeError("no adapter in the room")

        def pick_adapter(*args, **kwargs):
            return _Adapter()

        def get_device(required_features=(), **kwargs):
            """The real door's one relevant rule: a name the adapter lacks is refused, loudly."""
            self.asked.append(tuple(required_features))
            missing = [f for f in required_features if f not in _Adapter.features]
            if missing:
                raise module.RenderDeviceError(
                    "adapter %s lacks required feature(s): %s" % (_Adapter.summary, missing))
            return object(), object(), object()

        self.device_module.pick_adapter = pick_adapter
        self.device_module.get_device = get_device
        return tool

    def test_the_arm_feature_is_asked_for_when_the_adapter_offers_it(self) -> None:
        tool = self._install(PLAIN_CARD + ("primitive-index",))
        adapter, device, queue = tool.harness_require_device()
        self.assertEqual(self.asked, [tuple(tool.TIMESTAMP_FEATURES) + ("primitive-index",)],
                         "the timing device was not asked to carry the shipped arm")
        self.assertTrue(adapter is not None and device is not None and queue is not None)

    def test_the_arm_feature_is_left_alone_when_the_adapter_lacks_it(self) -> None:
        """The stand-in card has no indexed arm: the harness must degrade, not die."""
        tool = self._install(PLAIN_CARD)
        try:
            adapter, device, queue = tool.harness_require_device()
        except Exception as exc:
            self.fail("a card without primitive-index turned the device door into %s: %s"
                      % (type(exc).__name__, exc))
        self.assertEqual(self.asked, [tuple(tool.TIMESTAMP_FEATURES)],
                         "the ask named a feature this adapter cannot grant")
        self.assertNotIn("primitive-index", self.asked[0])

    def test_a_card_that_offers_more_is_still_asked_for_less(self) -> None:
        """The invariant under every shape: nothing is required that the adapter does not offer.

        The real door raises ``RenderDeviceError`` for a required name the adapter lacks, so this is
        the one property that keeps a slow card a measurable card.
        """
        shapes = (PLAIN_CARD,
                  PLAIN_CARD + ("primitive-index",),
                  PLAIN_CARD + ("primitive-index", "depth24plus-stencil8"),
                  tuple(list(PLAIN_CARD) + ["timestamp-query-inside-passes"]))
        for offered in shapes:
            with self.subTest(adapter=sorted(offered)):
                self.asked = []
                tool = self._install(offered)
                try:
                    tool.harness_require_device()
                except Exception as exc:
                    self.fail("harness_require_device raised %s for an adapter offering %s"
                              % (type(exc).__name__, sorted(offered)))
                asked = self.asked[0]
                self.assertTrue(set(tool.TIMESTAMP_FEATURES) <= set(asked),
                                "the timestamp contract was not asked for: %s" % (asked,))
                self.assertTrue(set(asked) <= set(offered),
                                "the ask named %s, the adapter offers %s"
                                % (sorted(asked), sorted(offered)))
                self.assertEqual("primitive-index" in asked, "primitive-index" in offered,
                                 "the arm ask does not track the adapter: asked %s, offered %s"
                                 % (sorted(asked), sorted(offered)))

    def test_an_adapter_that_cannot_be_probed_still_yields_the_timestamp_device(self) -> None:
        """``pick_adapter`` raising is a reason to ask less, not a reason to fail the run.

        The adapter object is the thing that refuses to be built, so the arm feature is never learned
        and never asked for; the door behind it is a normal one that grants this card's timestamp
        pair, which is the whole point: a probe that cannot answer must not cost the measurement.
        """
        tool = self._install(PLAIN_CARD, adapter_raises=True)
        adapter, device, queue = tool.harness_require_device()
        self.assertEqual(self.asked, [tuple(tool.TIMESTAMP_FEATURES)])
        self.assertNotIn("primitive-index", self.asked[0])

    def test_the_arm_tuple_is_not_folded_into_the_timestamp_contract(self) -> None:
        """``FrameProbe`` and ``_FakeDevice`` read ``TIMESTAMP_FEATURES`` as THE timestamp ask.

        Adding the arm name to that tuple would make a probe refuse a card that can be timed
        perfectly well on the non-indexed arm, which is the whole portability argument.
        """
        tool = self.tool
        self.assertEqual(tuple(tool.TIMESTAMP_FEATURES),
                         ("timestamp-query", "timestamp-query-inside-encoders"))
        self.assertEqual(tuple(tool.INDEXED_ARM_FEATURES), ("primitive-index",))
        self.assertFalse(set(tool.INDEXED_ARM_FEATURES) & set(tool.TIMESTAMP_FEATURES))


class VisibilityArmRecordTest(unittest.TestCase):
    """The lane is a schema change: a record that cannot name its raster is no longer a full record."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def test_the_schema_moved_for_the_arm_lanes(self) -> None:
        self.assertEqual(self.tool.RECORD_SCHEMA, "gpu-frame-time-record/3",
                         "the arm lanes changed what a record can answer, so the tag has to say it")

    def test_a_fresh_arp_on_record_may_not_omit_the_visibility_arm(self) -> None:
        tool = self.tool
        import tempfile
        record, timing = _arm_cell(tool, features=CAPABLE)
        payload = _record_payload(tool, [dict(record, timings=[timing])])
        self.assertIn("states no ARP visibility arm", " ".join(tool.record_completeness_gaps(payload)))
        self.assertRaises(tool.ProvenanceError, tool.write_record,
                          os.path.join(tempfile.mkdtemp(prefix="atree_gft_arm_"), "r.json"), payload)
        filled = dict(timing, renderer_state=dict(
            timing["renderer_state"], arp_visibility_path="indexed",
            arp_visibility_counters=dict(INDEXED_TALLY)))
        clean = _record_payload(tool, [dict(record, timings=[filled])])
        self.assertEqual(tool.record_completeness_gaps(clean), [],
                         tool.record_completeness_gaps(clean))

    def test_an_arp_off_cell_still_needs_no_arm_lane(self) -> None:
        """The gate is about the raster an ARP frame chose, so a cell with no ARP frame is exempt."""
        tool = self.tool
        record, timing = _mesh_cell(tool)
        timing = _instrumented(timing, samples=6, utilization=0, shadow_state="cached")
        payload = _record_payload(tool, [dict(record, timings=[timing])])
        self.assertEqual(tool.record_completeness_gaps(payload), [])

    def test_a_record_from_before_the_lane_is_not_quotable_for_arp_on_cells(self) -> None:
        """``/2`` is attributed and on this very commit, and still silent about the raster.

        Commit staleness is the wrong lens: the file is not out of date, it is out of vocabulary.
        Checked on both halves of one sweep, because an arp=off cell of the same run says nothing
        about any raster and must keep its standing.
        """
        tool = self.tool
        on_record, on_timing = _arm_cell(tool, path="indexed", counters=dict(INDEXED_TALLY),
                                         delta={"index_slots": 10}, features=CAPABLE)
        off_record, off_timing = _arm_cell(tool, path="indexed", counters=dict(INDEXED_TALLY),
                                           delta={"index_slots": 10}, features=CAPABLE, arp="off")
        payload = _record_payload(tool, [
            dict(on_record, timings=[on_timing]), dict(off_record, timings=[off_timing])])
        self.assertEqual(tool.classify_record(
            payload, current={"commit": "abc1234", "dirty": False})["cells_certified"], 2)
        payload["provenance"]["schema"] = "gpu-frame-time-record/2"
        for state in (on_timing, off_timing):
            state["renderer_state"] = {k: v for k, v in state["renderer_state"].items()
                                        if not k.startswith("arp_visibility")}
        audit = tool.classify_record(payload, current={"commit": "abc1234", "dirty": False})
        self.assertTrue(audit["prior_schema"], audit["schema"])
        self.assertIn("OLDER SCHEMA", " ".join(audit["warnings"]))
        rows = {str(row["cell"].split()[1]): row for row in audit["cells"]}
        self.assertFalse(rows["arp=on"]["certified"], rows["arp=on"])
        self.assertTrue(any("states no visibility arm" in gap for gap in rows["arp=on"]["gaps"]),
                        rows["arp=on"])
        self.assertTrue(rows["arp=off"]["certified"],
                        "an arp=off cell drew no ARP raster, so the old schema costs it nothing")
        self.assertEqual(audit["cells_certified"], 1, audit["cells"])

    def test_the_provenance_block_names_the_device_and_the_arms(self) -> None:
        tool = self.tool
        record, timing = _arm_cell(tool, path="indexed", counters=dict(INDEXED_TALLY),
                                   delta={"index_slots": 10}, features=CAPABLE)
        provenance = tool.build_provenance(_Args(samples=6, arp="on"), [dict(record, timings=[timing])],
                                           5.0, git={"commit": "abc1234", "dirty": False,
                                                     "error": ""})
        self.assertEqual(provenance["device_features"], sorted(CAPABLE), provenance["device_features"])
        self.assertEqual(provenance["visibility_paths"], ["indexed"],
                         "the run has to say which raster its medians priced")



class ArpFrameEncoderNamingTest(unittest.TestCase):
    """An ARP frame's own bracket is ``atree-arp-frame``, and the probe has to NAME it.

    ``renderer._render`` returns ``_render_arp`` from the top of its ARP branch, before the line
    that creates ``atree-frame``, and ``_render_arp`` records the whole frame in the one encoder it
    opens and makes the one submission of. So an arp=on frame carries ``atree-arp-frame`` and never
    ``atree-frame``, and :meth:`FrameProbe.collect` keying "is this the frame" on the shipped label
    alone called every ARP frame nameless: ``gpu_ms_named`` False, the cell aggregate reading that
    as ``fallback``, and :func:`frame_span_defects` then saying "not one timed frame carried the
    'atree-arp-frame' encoder bracket" of a cell whose recorded ``frame_encoder_labels`` show all of
    them did. That is how an arp=on cell became uncertifiable, and these are the four halves of it.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()

    def setUp(self) -> None:
        self.devices = []

    def tearDown(self) -> None:
        for device in self.devices:
            device.release()

    def _device(self, ticks):
        device = _FakeDevice(self.tool, ticks=ticks)
        self.devices.append(device)
        return device

    def _ticks(self, pairs):
        """A readback whose slot contents are the bracket ticks named here, in pair order."""
        ticks = [0] * self.tool.QUERY_COUNT
        slot = 0
        for begin, end in pairs:
            ticks[slot], ticks[slot + 1] = begin, end
            slot += 2
        return ticks

    def test_the_arp_bracket_names_the_frame_even_when_a_nested_encoder_closes_first(self) -> None:
        """The resize shape from ``QueryLedgerTest``, read for its NAME instead of its ledger.

        ``arp-hiz-clear`` closes inside the still open ``atree-arp-frame`` and is only 0.5 ms of
        it. If the outer label is not honoured the frame is named by nothing and falls back, which
        is exactly the state that voided every arp=on cell.
        """
        tool = self.tool
        device = self._device(self._ticks([(1_000_000, 3_000_000), (1_500_000, 2_000_000)]))
        probe = tool.FrameProbe(device)
        probe.begin()
        outer = probe.create_command_encoder(label=tool.ARP_FRAME_ENCODER)
        inner = probe.create_command_encoder(label="arp-hiz-clear")
        inner.finish()
        outer.finish()
        frame = probe.collect()
        self.assertTrue(frame["gpu_ms_named"],
                        "the frame opened its own ARP bracket and the probe called it nameless")
        self.assertEqual(frame["gpu_ms_encoder"], tool.ARP_FRAME_ENCODER)
        self.assertAlmostEqual(frame["gpu_ms"], 2.0, places=6,
                               msg="gpu_ms must be the ARP frame encoder's own span")

    def test_the_shipped_bracket_still_names_an_arp_off_frame(self) -> None:
        """The fix is a second accepted key, not a replacement: ``atree-frame`` still counts."""
        tool = self.tool
        device = self._device(self._ticks([(1_000_000, 3_000_000), (1_500_000, 2_000_000)]))
        probe = tool.FrameProbe(device)
        probe.begin()
        outer = probe.create_command_encoder(label=tool.FRAME_ENCODER)
        inner = probe.create_command_encoder(label="arp-hiz-clear")
        inner.finish()
        outer.finish()
        frame = probe.collect()
        self.assertTrue(frame["gpu_ms_named"])
        self.assertEqual(frame["gpu_ms_encoder"], tool.FRAME_ENCODER)
        self.assertAlmostEqual(frame["gpu_ms"], 2.0, places=6)

    def test_a_frame_that_is_not_named_by_the_fallback_is_left_unnamed(self) -> None:
        """An encoder set with NO frame label in it is still a slice, and still says so.

        Without this half the guard would be gone: a frame that opened only a post pass would read
        as a named frame time, which is the shape the baseline's void notice exists for.
        """
        tool = self.tool
        device = self._device(self._ticks([(1_000_000, 4_000_000), (1_500_000, 2_000_000)]))
        probe = tool.FrameProbe(device)
        probe.begin()
        post = probe.create_command_encoder(label="arp-post-taa")
        other = probe.create_command_encoder(label="atree-voxel-raster")
        other.finish()
        post.finish()
        frame = probe.collect()
        self.assertFalse(frame["gpu_ms_named"],
                         "neither frame label was opened, so the span is not a frame")
        self.assertEqual(frame["gpu_ms_encoder"], "arp-post-taa")
        self.assertAlmostEqual(frame["gpu_ms"], 3.0, places=6)

    def test_a_frame_split_across_both_brackets_is_nameless_on_purpose(self) -> None:
        """Both frame labels in one submission means NEITHER one is the frame.

        The product cannot make one today -- ``_render`` returns before creating ``atree-frame`` --
        so this is the seam kept honest for the day it can: taking the ARP bracket because it is
        the bigger of two would present half a frame as a whole one, which is the very failure mode
        :func:`frame_span_defects` was written to catch.
        """
        tool = self.tool
        device = self._device(self._ticks([(1_000_000, 2_000_000), (1_500_000, 4_500_000)]))
        probe = tool.FrameProbe(device)
        probe.begin()
        shipped = probe.create_command_encoder(label=tool.FRAME_ENCODER)
        arp = probe.create_command_encoder(label=tool.ARP_FRAME_ENCODER)
        arp.finish()
        shipped.finish()
        frame = probe.collect()
        self.assertFalse(frame["gpu_ms_named"],
                         "two frame encoders in one frame is a split, not a named frame")
        self.assertEqual(frame["gpu_ms_encoder"], tool.ARP_FRAME_ENCODER)
        self.assertAlmostEqual(frame["gpu_ms"], 3.0, places=6)

    def test_the_owed_label_follows_the_cells_own_arp_request(self) -> None:
        self.assertEqual(self.tool.frame_encoder_for("on"), self.tool.ARP_FRAME_ENCODER)
        self.assertEqual(self.tool.frame_encoder_for("ON"), self.tool.ARP_FRAME_ENCODER)
        self.assertEqual(self.tool.frame_encoder_for("off"), self.tool.FRAME_ENCODER)
        self.assertEqual(self.tool.frame_encoder_for(None), self.tool.FRAME_ENCODER)

    def test_an_arp_on_cell_whose_frames_all_carry_the_bracket_is_not_a_slice(self) -> None:
        """The conviction this project lost its arp=on evidence to, asserted at the rule.

        Every timed frame held ``atree-arp-frame``; the cell asked for arp on; the span therefore IS
        the frame and the rule owes the row silence.
        """
        tool = self.tool
        record, timing = _mesh_cell(tool, arp="on", _timing={
            "gpu_ms_encoder_mode": "frame-encoder",
            "gpu_ms_encoders": [tool.ARP_FRAME_ENCODER],
            "frame_encoder_labels": [[tool.ARP_FRAME_ENCODER]] * 2,
        })
        self.assertEqual(tool.frame_span_defects(record, timing), [])
        self.assertEqual(tool.arp_frame_encoder_defects(record, timing), [])

    def test_an_arp_on_cell_still_convicts_a_frame_encoder_that_is_not_the_owed_one(self) -> None:
        """Naming both labels must not retire the label check: the cell's request still decides.

        An arp=on row whose span came from ``atree-frame`` timed the shipped pipeline, and that is a
        defect whatever the probe is willing to call a frame.
        """
        tool = self.tool
        record, timing = _mesh_cell(tool, arp="on", _timing={
            "gpu_ms_encoder_mode": "frame-encoder",
            "gpu_ms_encoders": [tool.FRAME_ENCODER],
            "frame_encoder_labels": [[tool.FRAME_ENCODER]] * 2,
        })
        defects = tool.frame_span_defects(record, timing)
        self.assertEqual(len(defects), 1, defects)
        self.assertIn("which is the 'atree-arp-frame' encoder", defects[0])


if __name__ == "__main__":
    unittest.main()
