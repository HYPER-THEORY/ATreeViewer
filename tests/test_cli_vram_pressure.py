"""VRAM pressure driven through the real CLI (owner: dev4, phase 7 task 2).

Requirement 4.2 hands the user a tree they can select all of at once, and asset A
is the worst case the lab has. The shape the shipped format 5 bytes carry was read
off the headers and the representation tables of the four assets with
``atreeviewer.core.container`` in this session: A has 2367 nodes over 1231
representation rows (7 mesh + 1224 voxel), B 1579 over 837 (7 + 830), C 1240 over
639 (3 + 636) and D 296 over 167 (3 + 164). Those are the container's counts word
(docs/FORMAT.md 2), not remembered bakes. What this file needs from the container
is only the direction: tier A
is the largest selection the lab can build, and per element cost is a property of the
renderer rather than of the header, so the honest statement is the one this file makes: the
exact total has to come back from the ``stats`` counters (dev3 owns that path) rather than
from a hand-written guess here. No assertion below reads a gigabyte total; the guards all
drive the byte budget the environment asks for. Before dev2's byte budget landed, the
CLI path grew the geometry cache until the driver refused new buffers, and the only
thing that came back was a crash. This file is the end to end gate for that failure
mode: it drives ``python -m atreeviewer.cli --json-stdio`` with no reader or renderer
override, so what it measures is what a user does to the shipped renderer.

The format 5 rows change where the pressure lives, and the measured footprints below
are the reason the draw sets are what they are. A leaf's default representation is a
coarse ladder level and the root and branch proxies are cheap; some rows (the coarse
BVH proxies, including the root's in every shipped asset) legitimately store no verts,
voxels or bricks at all and upload as an empty entry at zero bytes. Measured on tier D
through the CLI ``stats`` counters, the first eight nodes (root plus seven proxies) are
eight entries and 928000 bytes live -- they fit inside any budget this file uses and an
unchanged repeat frame is served from the cache (8 hits). Five real leaf rows -- nodes
8, 9, 11, 12, 15 of D -- cost 4386636 bytes each, 21933180 in total; one such row is
already past the 4 MiB ceiling below, so under that ceiling the leaf selection evicts on
every frame (measured: 4 evictions after the first frame, 9 after the second, one entry
resident, zero hits) while unbounded it keeps all five entries and every repeat frame is
a hit. So the cheap proxy set proves the bound is visible, and the leaf rows are what
actually puts pressure on it; the eviction cases draw the leaf rows for exactly that
reason.

Three rules decide every assertion here:

* the cache must be bounded by a real number, not by the size of the GPU,
* the bound has to be *visible* in the ``stats`` reply, because an eviction policy
  nobody can read is an eviction policy nobody can debug,
* pressure may cost a frame but never the session: the refusal has to arrive as one
  JSON line that names what failed, and the next selection has to draw again.

A reply whose pixels prove nothing was drawn is not accepted as "empty frame, pass".
Where the frame is expected to fail, the failure itself is the assertion.

Cost, measured on an NVIDIA GeForce RTX 4060 Laptop GPU (Vulkan) over the current
shipped bytes with the re-pinned draw sets: inside a tier run
``tests/selftest.py`` charged this suite 1.90 s for 7 pass and 5 skip on the default
tier and 15.26 s for 12 pass with ``--full``. Standalone the same module costs 4.6 s
without ``ATREEVIEWER_FULL`` and 15.9 s with it, because the parent then pays for the
module import and the first device touch on top. Per-class seconds are in the class
notes below and the per-case lines the run prints.

The default run therefore keeps the cheap proxy: the same code path, the
same counters,
a budget small enough that a real leaf row cannot be served without eviction, plus the
emptied-scene gradient proof. The three expensive sweeps are gated on
``--full`` (ATREEVIEWER_FULL).
"""

from __future__ import annotations

import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for entry in (ROOT, HERE):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import harness  # noqa: E402

#: The counters the CLI must forward from dev2's cache. Renaming one without
#: updating this list fails the build, which is the point of listing them.
GEOMETRY_METRICS = (
    "geometry_uploads",
    "geometry_cache_hits",
    "geometry_cache_stale",
    "geometry_evictions",
    "geometry_evicted_bytes",
    "geometry_cache_entries",
    "geometry_live_bytes",
    "geometry_max_bytes",
)

#: 4 MiB over asset D: one real leaf row costs 4386636 bytes on the current shipped
#: bytes, so a ceiling below that cannot be served without retiring something, and the
#: eviction cases draw five such rows (21933180 bytes in total) to make the bound bite on
#: every frame. The first eight nodes of D -- root plus seven coarse proxies -- cost
#: 928000 bytes over eight entries, which fits under this ceiling with room to spare;
#: that set stays the cheap visibility control because a budget the working set never
#: crosses proves nothing about eviction. Only the direction is re-derivable from the
#: container: a representation row may legitimately store no verts, voxels or bricks
#: (docs/FORMAT.md 5) and such a row uploads as an empty entry at zero bytes, which is
#: what keeps the proxy set small. No assertion in this file reads a byte estimate: they
#: read the ``stats`` counters, and the figures above were taken from those counters and
#: from the shipped headers in the session that re-pinned this module.
TIGHT_BUDGET_BYTES = 4 << 20

#: The five leaf nodes of tier D whose default representation is a real voxel row, each
#: measured at 4386636 uploaded bytes with the shipped renderer; nodes 10, 13 and 14 of
#: the same file are not in that class, which is why the set skips them. These indices
#: are a property of the shipped bytes, re-checked by the counters this class prints.
LEAF_ROWS_OF_D = (8, 9, 11, 12, 15)

FULL = os.environ.get("ATREEVIEWER_FULL", "") == "1"
SKIP_ASSETS = os.environ.get("ATREEVIEWER_SKIP_ASSETS", "") == "1"


def geometry_counters(proc) -> dict:
    """The geometry block of ``stats``, with the keys proven present rather than assumed.

    Call it after a frame: the cache object is created by the renderer on the first
    draw, and contract 9.5 makes an unmeasured counter ``None`` rather than a friendly
    zero, so reading it before any frame is a real absence of evidence. That is caught
    below instead of being papered over.
    """
    reply = proc.send("stats")
    data = harness.assert_ok(reply, "stats")
    metrics = data.get("metrics")
    if not isinstance(metrics, dict):
        raise harness.HarnessError("stats carried no metrics object, keys were %s" % sorted(data))
    absent = [key for key in GEOMETRY_METRICS if key not in metrics]
    if absent:
        raise harness.HarnessError(
            "stats.metrics is missing the geometry cache counters %s; it reported %s"
            % (absent, sorted(key for key in metrics if key.startswith("geometry")))
        )
    unknown = {key: metrics[key] for key in GEOMETRY_METRICS if metrics[key] is None}
    if unknown:
        raise harness.HarnessError("geometry counters measured as None (contract 9.5): %s" % sorted(unknown))
    return {key: int(metrics[key]) for key in GEOMETRY_METRICS}


def frame(proc, width: int, height: int, what: str) -> dict:
    """One render that has to succeed, returning its measured pixels."""
    reply = proc.send("render %d %d" % (width, height))
    return harness.pixels_of(reply, what)


def _counter_summary(counters: dict) -> str:
    """The whole counter block on one line, so a failure says what the cache did."""
    return " / ".join("%s=%s" % (key.replace("geometry_", ""), counters[key]) for key in GEOMETRY_METRICS)


class VramChildCase(unittest.TestCase):
    """A dedicated CLI child: the cache budget is read once per process, so it cannot
    be varied inside a shared session. Each class owns the child it needs and tears it
    down with the same rules as the pooled CLI suite (clean stderr, exit 0 or 1)."""

    CACHE_BYTES: str = ""
    ASSET = "D"
    CLI_TIMEOUT = 300.0

    @classmethod
    def setUpClass(cls):
        info = harness.require_gpu("the geometry cache pressure probe")
        cls.adapter = str(info.get("summary") or info.get("adapter") or "")
        env = {} if not cls.CACHE_BYTES else {"ATREEVIEWER_GPU_CACHE_BYTES": cls.CACHE_BYTES}
        cls.proc = harness.CliProcess(timeout=cls.CLI_TIMEOUT, env=env).start()
        path = harness.asset_file(cls.ASSET).replace("\\", "/")
        started = time.perf_counter()
        harness.assert_ok(cls.proc.send("load %s" % path), "load asset %s" % cls.ASSET)
        cls.load_ms = (time.perf_counter() - started) * 1000.0
        cls.asset_path = path

    @classmethod
    def tearDownClass(cls):
        proc = getattr(cls, "proc", None)
        if proc is None:
            return
        code = proc.close()
        stderr = proc.stderr_text()
        cls.proc = None
        if stderr:
            raise AssertionError("the pressure session wrote to stderr: %s" % stderr[:400])
        if code not in (0, 1):
            raise AssertionError("the pressure session exited with code %d" % code)

    def node_total(self) -> int:
        """The node count as the loaded container reports it, never as a remembered number."""
        data = harness.assert_ok(self.proc.send("info"), "info")
        for key in ("count", "nodes"):
            block = data.get(key)
            if isinstance(block, dict) and isinstance(block.get("nodes"), int):
                return int(block["nodes"])
        if isinstance(data.get("nodes"), int):
            return int(data["nodes"])
        listed = harness.assert_ok(self.proc.send("nodes 1"), "nodes")
        if isinstance(listed.get("count"), int):
            return int(listed["count"])
        raise harness.HarnessError("no node count found in the info reply, keys were %s" % sorted(data))

    def show(self, count: int) -> int:
        """Put the first ``count`` nodes on the frame, which ruling 10.42 makes two asks."""
        return self.show_nodes(range(count))

    def show_nodes(self, indices) -> int:
        """Put exactly the named nodes on the frame; ruling 10.42 makes this two asks.

        The pressure this module measures comes from buffers that are really uploaded, so a
        case that only selects would prove nothing: selecting moves a cursor, drawing is what
        costs memory.  Both lines run, because the UI runs both.  The draw set is cumulative
        under the same ruling, so the cases of this module name the set they want and the
        helper empties it first -- ``node draw none`` is the documented way back, and the
        churn class clears between windows for the same reason.
        """
        nodes = " ".join(str(i) for i in indices)
        count = len(nodes.split())
        harness.assert_ok(self.proc.send("node draw none"), "empty the frame")
        data = harness.assert_ok(self.proc.send("select " + nodes), "select")
        self.assertEqual(int(data.get("count") or 0), count, "the session kept a different number of nodes")
        drawn = harness.assert_ok(self.proc.send("node draw " + nodes), "draw")
        self.assertEqual(int(drawn.get("drawn_count") or 0), count, "the frame kept a different number of nodes")
        return count

    def clear(self) -> None:
        """Take everything off the frame, which is the only way back under ruling 10.42."""
        harness.assert_ok(self.proc.send("node draw none"), "clear the frame")


class GeometryBudgetContractTest(unittest.TestCase):
    """The bound itself, read from the class that enforces it. No device, no child:
    these three checks cost milliseconds and they are what fails first if the shipped
    default ever becomes unbounded again."""

    def setUp(self):
        from atreeviewer.render import geometry as geometry_module

        self.module = geometry_module
        self.cache = geometry_module.GeometryCache
        self.saved = os.environ.pop("ATREEVIEWER_GPU_CACHE_BYTES", None)

    def tearDown(self):
        if self.saved is None:
            os.environ.pop("ATREEVIEWER_GPU_CACHE_BYTES", None)
        else:
            os.environ["ATREEVIEWER_GPU_CACHE_BYTES"] = self.saved

    def test_the_shipped_default_budget_is_a_finite_number(self):
        default = int(self.cache.DEFAULT_MAX_BYTES)
        self.assertGreater(default, 0, "the shipped cache budget must not be zero")
        self.assertNotIn(
            default, (1 << 40, 1 << 63),
            "the default budget looks like a stand in for unbounded: %d bytes" % default,
        )
        self.assertEqual(self.cache._resolve_max_bytes(None), default, "the default budget is not the one in force")
        print("cache default budget: %.0f MiB" % (default / 1048576.0))

    def test_the_environment_override_is_bytes_and_a_negative_value_unbounds(self):
        os.environ["ATREEVIEWER_GPU_CACHE_BYTES"] = str(TIGHT_BUDGET_BYTES)
        self.assertEqual(self.cache._resolve_max_bytes(None), TIGHT_BUDGET_BYTES, "the byte override was ignored")
        os.environ["ATREEVIEWER_GPU_CACHE_BYTES"] = "-1"
        self.assertIsNone(self.cache._resolve_max_bytes(None), "a negative budget must mean unbounded")
        self.assertEqual(self.cache(None).stats()["max_bytes"], -1, "an unbounded cache must report -1, not 0")

    def test_the_arguments_own_stats_keys_the_cli_forwards(self):
        """The contract between dev2's counter names and cli/controller.py.

        ``controller.metrics()`` maps these keys onto the ``geometry_*`` replies the
        pressure tests read. If a key disappears here the CLI goes blind, so this is
        checked against the object rather than against a copy of the list.
        """
        stats = self.cache(None, TIGHT_BUDGET_BYTES).stats()
        missing = [key for key in ("uploads", "hits", "stale", "evicted", "evicted_bytes", "entries", "live_bytes", "max_bytes") if key not in stats]
        self.assertEqual(missing, [], "the cache stats dict no longer carries %s" % missing)
        self.assertEqual(stats["max_bytes"], TIGHT_BUDGET_BYTES, "the argument budget lost to the environment")
        self.assertEqual((stats["live_bytes"], stats["entries"], stats["evicted"]), (0, 0, 0), "a fresh cache starts empty")


@unittest.skipIf(SKIP_ASSETS, "shipped assets are not read in this run (--quick)")
class TightBudgetPressureTest(VramChildCase):
    """Asset D under a 4 MiB budget: the same code path as the asset A full selection
    sweep the module docstring sizes. The visibility case draws the eight cheap head
    nodes; the pressure cases draw :data:`LEAF_ROWS_OF_D`, five rows of 4386636 bytes
    each, because that is what the shipped bytes put over the ceiling."""

    CACHE_BYTES = str(TIGHT_BUDGET_BYTES)
    ASSET = "D"

    def test_the_budget_in_force_is_the_one_the_environment_asked_for(self):
        self.show(8)
        pixels = frame(self.proc, 96, 96, "tight budget frame")
        coverage = harness.assert_geometry_drawn(pixels, what="tight budget frame")
        after = geometry_counters(self.proc)
        self.assertEqual(after["geometry_max_bytes"], TIGHT_BUDGET_BYTES, "the CLI reports a different bound than the environment set")
        self.assertGreaterEqual(after["geometry_uploads"], 1, "a frame drew without the cache counting a single upload")
        print(
            "budget %.0f MiB: %d uploads, %d hits, %d evictions, %d bytes live, coverage %.5f"
            % (TIGHT_BUDGET_BYTES / 1048576.0, after["geometry_uploads"], after["geometry_cache_hits"], after["geometry_evictions"], after["geometry_live_bytes"], coverage)
        )

    def test_crossing_the_budget_evicts_and_reports_it(self):
        self.show_nodes(LEAF_ROWS_OF_D)
        frame(self.proc, 96, 96, "first eviction frame")
        mid = geometry_counters(self.proc)
        frame(self.proc, 96, 96, "second eviction frame")
        after = geometry_counters(self.proc)
        self.assertGreater(after["geometry_evictions"], mid["geometry_evictions"], "a second frame over the budget evicted nothing, the bound is not enforced")
        self.assertGreater(after["geometry_evicted_bytes"], mid["geometry_evicted_bytes"], "eviction was counted but no byte was retired")
        self.assertGreater(after["geometry_evictions"], 0, "the cache reports no eviction under a 4 MiB budget")
        live, ceiling, entries = after["geometry_live_bytes"], after["geometry_max_bytes"], after["geometry_cache_entries"]
        self.assertTrue(
            live <= ceiling or entries <= 1,
            "the cache holds %d bytes over %d entries against a %d byte budget, so the bound is advisory"
            % (live, entries, ceiling),
        )
        self.assertLess(after["geometry_cache_entries"], after["geometry_uploads"], "nothing was ever retired: entries equals uploads")
        print(
            "evicted %d entries / %.1f MiB, %d entries / %.1f MiB live against a %.0f MiB ceiling"
            % (
                after["geometry_evictions"],
                after["geometry_evicted_bytes"] / 1048576.0,
                entries,
                live / 1048576.0,
                ceiling / 1048576.0,
            )
        )

    def test_eviction_does_not_cost_the_frame(self):
        self.show_nodes(LEAF_ROWS_OF_D)
        shots = [frame(self.proc, 96, 96, "repeat frame %d" % (index + 1)) for index in range(3)]
        first = float(shots[0]["coverage"])
        for index, pixels in enumerate(shots[1:], start=2):
            self.assertAlmostEqual(first, float(pixels["coverage"]), places=6, msg="frame %d covered a different share of the frame" % index)
        for index, pixels in enumerate(shots, start=1):
            harness.assert_geometry_drawn(pixels, what="repeat frame %d" % index)
        counters = geometry_counters(self.proc)
        self.assertEqual(shots[0]["signature"], shots[-1]["signature"], "the frames differ in pixels; signature %s vs %s" % (shots[0]["signature"], shots[-1]["signature"]))
        print(
            "three frames over %d uploads and %d evictions, signature %s, %.5f coverage each"
            % (counters["geometry_uploads"], counters["geometry_evictions"], shots[0]["signature"], first)
        )

    def test_the_session_still_answers_after_the_pressure(self):
        self.show_nodes(LEAF_ROWS_OF_D)
        frame(self.proc, 96, 96, "pressure frame")
        harness.assert_ok(self.proc.send("select"), "clear the selection")
        # Ruling 10.42: an empty selection is not an empty frame.  The gradient these lines
        # then measure only comes back once the draw set is cleared by name.
        self.clear()
        empty = self.proc.send("render 96 96")
        data = harness.assert_ok(empty, "render with an empty draw list")
        self.assertEqual(int(data["items"]), 0, "the CLI reported a non empty draw list after clearing: %r" % (data.get("items"),))
        gradient = harness.pixels_of(empty, "gradient after the pressure")
        harness.assert_background_gradient(gradient)
        self.assertAlmostEqual(float(gradient["coverage"]), 0.0, places=6, msg="something was still drawn after the selection was cleared")
        self.show(3)
        pixels = frame(self.proc, 256, 256, "recovery frame")
        coverage = harness.assert_geometry_drawn(pixels, what="recovery frame")
        ping = harness.assert_ok(self.proc.send("ping"), "ping after pressure")
        self.assertTrue(ping is not None, "ping answered with nothing")
        stats = harness.assert_ok(self.proc.send("stats"), "stats after pressure")
        selected = (stats.get("state") or {}).get("selected")
        self.assertEqual(len(selected or []), 3, "the session kept a different selection: %r" % (selected,))
        print(
            "recovered: empty frame is the gradient (top %s bottom %s), then 3 nodes at %.5f coverage, process alive"
            % (gradient["top_row_rgb"], gradient["bottom_row_rgb"], coverage)
        )


@unittest.skipIf(SKIP_ASSETS, "shipped assets are not read in this run (--quick)")
@unittest.skipUnless(FULL, "the churn control is part of the --full tier, 12 frames under a 256 KiB ceiling")
class EvictionChurnSurvivalTest(VramChildCase):
    """The route that used to end in a dead process: retire buffers while the previous
    submission may still be in flight.

    A rotating selection under a ceiling far below one real entry forces an eviction on
    every upload, which is the worst case for a policy that drops references. If any frame
    here killed the child, ``send`` would raise with the exit code and the collected
    stderr, so the failure names itself; contract 10.16 counts a killed child as a red run,
    never as a skip. Measured on tier D of the current shipped bytes: the twelve frames
    churn in about 2 s over 288 uploads and 287 evictions (665 MiB retired, zero refusals),
    and the class run standalone takes 3.4 to 3.6 s because it pays for the child start and
    the asset read as well.
    """

    CACHE_BYTES = str(256 << 10)
    ASSET = "D"
    FRAMES = 12

    def test_rotating_selections_under_a_256_kib_ceiling_keep_the_child_alive(self):
        total = self.node_total()
        started = time.perf_counter()
        refusals = 0
        for index in range(self.FRAMES):
            window = [(index * 7 + k) % total for k in range(24)]
            nodes = " ".join(str(n) for n in window)
            harness.assert_ok(self.proc.send("select " + nodes), "select window %d" % (index + 1))
            # Ruling 10.42 makes the draw set cumulative, so the churn has to be written rather
            # than assumed: thirteen windows left on the frame would cache, not rotate.
            harness.assert_ok(self.proc.send("node draw none"), "empty the frame %d" % (index + 1))
            harness.assert_ok(self.proc.send("node draw " + nodes), "draw window %d" % (index + 1))
            reply = self.proc.send("render 384 384")
            if not reply.get("ok"):
                refusals += 1
                err = str(reply.get("err") or "")
                self.assertIn("geometry upload failed", err, "a frame refused for a reason other than the upload: %s" % err[:160])
                continue
            pixels = harness.pixels_of(reply, "churn frame %d" % (index + 1))
            harness.assert_geometry_drawn(pixels, what="churn frame %d" % (index + 1))
            self.assertIsNone(self.proc.process.poll(), "the child died during churn frame %d" % (index + 1))
        churn_s = time.perf_counter() - started

        counters = geometry_counters(self.proc)
        self.assertGreaterEqual(counters["geometry_evictions"], self.FRAMES, "twelve frames of rotating selections retired less than one entry per frame: %s" % _counter_summary(counters))
        self.assertGreater(counters["geometry_evicted_bytes"], 0, "evictions were counted but no byte retired: %s" % _counter_summary(counters))
        harness.assert_ok(self.proc.send("select"), "clear the selection")
        # Ruling 10.42: an empty selection is not an empty frame.  The gradient these lines
        # then measure only comes back once the draw set is cleared by name.
        self.clear()
        gradient = harness.pixels_of(self.proc.send("render 128 128"), "gradient after churn")
        harness.assert_background_gradient(gradient)
        self.assertAlmostEqual(float(gradient["coverage"]), 0.0, places=6, msg="the churn left pixels behind")
        harness.assert_ok(self.proc.send("ping"), "ping after churn")
        print(
            "churn survived: %d frames in %.2f s, %d refusals, %d uploads, %d evictions, %.1f MiB retired, "
            "%d entries / %.1f MiB live, empty frame is the gradient"
            % (
                self.FRAMES,
                churn_s,
                refusals,
                counters["geometry_uploads"],
                counters["geometry_evictions"],
                counters["geometry_evicted_bytes"] / 1048576.0,
                counters["geometry_cache_entries"],
                counters["geometry_live_bytes"] / 1048576.0,
            )
        )


@unittest.skipIf(SKIP_ASSETS, "shipped assets are not read in this run (--quick)")
@unittest.skipUnless(FULL, "selecting all 296 nodes of tier D under a 2 MiB ceiling costs about 2.2 s in the tier, see the module docstring")
class FullSelectionEvictionTest(VramChildCase):
    """Every node of a real asset under a ceiling that cannot hold them.

    This is the case phase 7 task 2 asks for: the budget is set below what selecting
    everything needs, so eviction is not a corner of the policy but the whole run. Tier D
    was chosen over tier A because it reaches the same code path for a fraction of the
    wall clock (167 representation rows over 296 nodes instead of 1231 over 2367, the
    counts words of the two shipped headers), and the point here
    is the LRU under load, not the device memory ceiling, which
    ``FullSelectionPressureTest`` covers on tier A.
    """

    CACHE_BYTES = str(2 << 20)
    ASSET = "D"

    def test_every_node_of_the_asset_evicts_and_the_scene_still_clears_to_the_gradient(self):
        total = self.node_total()
        self.assertGreater(total, 100, "tier D should carry enough nodes to cross a 2 MiB ceiling")
        started = time.perf_counter()
        self.show(total)
        select_s = time.perf_counter() - started

        started = time.perf_counter()
        press = self.proc.send("render 128 128")
        press_s = time.perf_counter() - started
        self.assertIsNone(self.proc.process.poll(), "the CLI child died under the eviction sweep (exit %s), which is the failure this case exists to catch" % self.proc.process.poll())

        counters = geometry_counters(self.proc)
        self.assertGreater(counters["geometry_evictions"], 0, "a 2 MiB ceiling over %d nodes evicted nothing: %s" % (total, _counter_summary(counters)))
        self.assertGreater(counters["geometry_evicted_bytes"], 0, "evictions were counted but no byte was retired: %s" % _counter_summary(counters))
        self.assertLess(counters["geometry_cache_entries"], counters["geometry_uploads"], "nothing was retired: entries equal uploads: %s" % _counter_summary(counters))
        live, ceiling, entries = counters["geometry_live_bytes"], counters["geometry_max_bytes"], counters["geometry_cache_entries"]
        self.assertTrue(
            live <= ceiling or entries <= 1,
            "the ceiling is advisory: %d bytes live over %d entries against %d bytes (a single entry "
            "may legitimately exceed the budget, more than one may not): %s" % (live, entries, ceiling, _counter_summary(counters))
        )
        if live > ceiling:
            print(
                "note: the LRU cannot retire the entry the current frame is drawing, so one %d byte entry "
                "sits above the %d byte ceiling (live %d, entries %d)" % (live, ceiling, live, entries)
            )
        if press.get("ok"):
            pixels = harness.pixels_of(press, "full selection under 2 MiB")
            coverage = harness.assert_geometry_drawn(pixels, what="full selection under 2 MiB")
            drew = "drew %.5f of the frame" % coverage
        else:
            err = str(press.get("err") or "")
            self.assertTrue(err, "a failed reply must state why it failed")
            self.assertIn("geometry upload failed", err, "the refusal does not name the upload: %s" % err[:160])
            drew = "refused loudly: %s" % err[:80]

        harness.assert_ok(self.proc.send("select"), "clear the selection")
        # Ruling 10.42: an empty selection is not an empty frame.  The gradient these lines
        # then measure only comes back once the draw set is cleared by name.
        self.clear()
        empty = self.proc.send("render 128 128")
        data = harness.assert_ok(empty, "render the emptied scene")
        self.assertEqual(int(data["items"]), 0, "the emptied scene still reports a draw list: %r" % (data.get("items"),))
        gradient = harness.pixels_of(empty, "gradient after the eviction sweep")
        harness.assert_background_gradient(gradient)
        self.assertAlmostEqual(float(gradient["coverage"]), 0.0, places=6, msg="pixels are left in the frame after the selection was cleared")
        harness.assert_ok(self.proc.send("ping"), "ping after the eviction sweep")
        print(
            "all %d nodes of D under a %.0f MiB ceiling: %s, %d uploads, %d evictions, %.1f MiB retired, "
            "%d entries / %.1f MiB live, empty frame is the gradient (select %.2f s, frame %.2f s)"
            % (
                total,
                counters["geometry_max_bytes"] / 1048576.0,
                drew,
                counters["geometry_uploads"],
                counters["geometry_evictions"],
                counters["geometry_evicted_bytes"] / 1048576.0,
                counters["geometry_cache_entries"],
                counters["geometry_live_bytes"] / 1048576.0,
                select_s,
                press_s,
            )
        )


@unittest.skipIf(SKIP_ASSETS, "shipped assets are not read in this run (--quick)")
@unittest.skipUnless(FULL, "the 2367 node sweep is the --full tier, the tight budget case covers it by proxy")
class FullSelectionPressureTest(VramChildCase):
    """Every node of asset A on the shipped budget. This is the case that used to kill
    the process, so it runs the real selection and reads the real outcome."""

    CACHE_BYTES = ""
    ASSET = "A"

    def test_selecting_every_node_states_its_limit_and_the_session_recovers(self):
        total = self.node_total()
        self.assertGreater(total, 1000, "asset A is supposed to be the large tier, it reported %d nodes" % total)
        started = time.perf_counter()
        self.show(total)
        select_s = time.perf_counter() - started

        started = time.perf_counter()
        press = self.proc.send("render 256 256")
        press_s = time.perf_counter() - started
        counters = geometry_counters(self.proc)
        self.assertEqual(
            counters["geometry_max_bytes"],
            int(self.module_default()),
            "the session did not run the shipped budget: %d bytes" % counters["geometry_max_bytes"],
        )
        if press.get("ok"):
            pixels = harness.pixels_of(press, "full selection frame")
            coverage = harness.assert_geometry_drawn(pixels, what="full selection frame")
            print("every node of A (%d) drew %.5f of the frame in %.2f s" % (total, coverage, press_s))
        else:
            err = str(press.get("err") or "")
            self.assertTrue(err, "a failed reply must state why it failed")
            self.assertNotIn("\n", err.strip(), "the refusal is not a single line")
            self.assertIn("geometry upload failed", err, "the refusal does not name the geometry upload: %s" % err[:200])
            self.assertIn("representation", err, "the refusal does not say which representation failed: %s" % err[:200])
            self.assertGreater(counters["geometry_evictions"], 0, "the frame failed while the cache claims it evicted nothing, the bound is not engaged")
            print(
                "every node of A (%d): refused after %.2f s at %.1f MiB live / %.0f MiB budget with %d evictions: %s"
                % (
                    total,
                    press_s,
                    counters["geometry_live_bytes"] / 1048576.0,
                    counters["geometry_max_bytes"] / 1048576.0,
                    counters["geometry_evictions"],
                    err[:120],
                )
            )

        harness.assert_ok(self.proc.send("select"), "clear the selection")
        # Ruling 10.42: an empty selection is not an empty frame.  The gradient these lines
        # then measure only comes back once the draw set is cleared by name.
        self.clear()
        # The recovery set is the eight head nodes of A, not three: on the shipped v5
        # rows nodes 0..2 of A upload 0 bytes in total and cover nothing, so the old
        # three-node sentence could not pass assert_geometry_drawn at all. Nodes 0..7
        # of A are 8 entries over 56320 live bytes; measured in one session they drew
        # 0.05782 of a 256x256 frame right after the full sweep's refusal, which is what
        # the third rule asks for: the refusal costs one frame, the next selection draws.
        # A real leaf row of A is 13 to 51 MB, and the refused sweep leaves the device
        # tight on top of the ~979 MiB the cache still holds, so a bigger recovery set
        # re-refuses on this machine.
        self.show(8)
        reply = self.proc.send("render 256 256")
        recovered = harness.pixels_of(reply, "frame after the full selection")
        coverage = harness.assert_geometry_drawn(recovered, what="frame after the full selection")
        self.assertEqual(str((reply.get("data") or {}).get("backend") or "wgpu"), "wgpu", "recovery did not draw on the device backend")
        harness.assert_ok(self.proc.send("ping"), "ping after the full selection")
        self.assertGreaterEqual(float(select_s), 0.0, "selection timing was not measured")
        print(
            "survived: select %d nodes in %.2f s, pressure frame %.2f s, recovery %.5f coverage, %d uploads"
            % (total, select_s, press_s, coverage, counters["geometry_uploads"])
        )

    @staticmethod
    def module_default() -> int:
        from atreeviewer.render.geometry import GeometryCache

        return int(GeometryCache.DEFAULT_MAX_BYTES)


@unittest.skipIf(SKIP_ASSETS, "shipped assets are not read in this run (--quick)")
@unittest.skipUnless(FULL, "the negative control is part of the --full tier")
class UnboundedCacheControlTest(VramChildCase):
    """The other side of the bound: a negative budget means no bound.

    This is the behaviour that used to end in the device refusing new buffers, so the
    probe has to be able to tell a real ceiling from one that has gone advisory again.
    If the default ever stops enforcing, the bounded class evicts nothing as well and
    one of the two tests fails.
    """

    CACHE_BYTES = "-1"
    ASSET = "D"

    def test_an_unbounded_budget_grows_and_retires_nothing(self):
        self.show_nodes(LEAF_ROWS_OF_D)
        pixels = frame(self.proc, 96, 96, "unbounded frame")
        coverage = harness.assert_geometry_drawn(pixels, what="unbounded frame")
        counters = geometry_counters(self.proc)
        self.assertEqual(counters["geometry_max_bytes"], -1, "an unbounded cache must report -1, it reported %d" % counters["geometry_max_bytes"])
        self.assertEqual(counters["geometry_evictions"], 0, "the unbounded cache evicted, so the budget is not what the number says")
        self.assertGreater(
            counters["geometry_live_bytes"],
            TIGHT_BUDGET_BYTES,
            "an unbounded cache holding %d bytes never crossed the %d byte ceiling, the pressure case proves nothing"
            % (counters["geometry_live_bytes"], TIGHT_BUDGET_BYTES),
        )
        self.assertEqual(counters["geometry_cache_entries"], counters["geometry_uploads"], "an unbounded cache should keep every entry it made")
        print(
            "unbounded: %d entries, %.1f MiB live, %d evictions, %.5f coverage"
            % (counters["geometry_cache_entries"], counters["geometry_live_bytes"] / 1048576.0, counters["geometry_evictions"], coverage)
        )

    def test_a_repeat_frame_is_served_from_the_cache_when_nothing_is_retired(self):
        """The reuse side, measured where the budget cannot interfere.

        Asset D, the eight head nodes, no ceiling: the first frame makes the entries and
        every later frame is answered from them, so the hit counter climbs while uploads,
        entries and live bytes stay put. Under the 4 MiB ceiling the five real leaf rows
        of :data:`LEAF_ROWS_OF_D` behave the other way: every frame re-uploads all of them
        (measured on this module's own cases: zero hits and one resident entry at the end
        of each frame), because an entry that cannot stay resident takes its source with
        it, and that difference is the part only the cache owner can explain, so it is
        printed rather than asserted.
        """
        self.show(8)
        shots = [frame(self.proc, 96, 96, "unbounded repeat %d" % (index + 1)) for index in range(3)]
        counters = geometry_counters(self.proc)
        self.assertGreater(
            counters["geometry_cache_hits"],
            0,
            "three frames of one unchanged selection with no ceiling produced no cache hit: %s"
            % _counter_summary(counters),
        )
        self.assertEqual(
            counters["geometry_cache_entries"],
            counters["geometry_uploads"],
            "a repeat of an unchanged selection made new entries although nothing was retired: %s"
            % _counter_summary(counters),
        )
        self.assertEqual(shots[0]["signature"], shots[-1]["signature"], "the unbounded frames differ in pixels")
        harness.assert_geometry_drawn(shots[-1], what="unbounded repeat frame")
        print("unbounded reuse: %s" % _counter_summary(counters))


if __name__ == "__main__":
    unittest.main(verbosity=2)
