"""Shared test harness for ATreeViewer (owner dev4, contract section 1).

Responsibilities:

* drive the CLI across a real process boundary: spawn, send commands, read the
  JSON envelope back, with a per command timeout and a total wall clock budget;
  a reply line is decoded by ``atreeviewer.cli.protocol.strict_loads``, so a bare ``NaN`` or
  ``Infinity``, and any field name this build retired, is a harness error on every wire test
  rather than a value that parses into a passing assertion (contract 10.76);
* assert on envelopes without importing pytest (contract section 7 forbids it);
* discover tests/test_*.py by file path, run them per suite and keep every
  item's duration;
* print the PASS/FAIL/SKIP summary and fail the run when the total budget is
  exceeded;
* hold the shared pixel evidence helpers and the BLOCKED mechanism that reports a
  capability a sibling module has not landed yet (contract section 9.4).

The interpreter is always ``sys.executable``: the machine specific Python path is
documented in the contract but never written into delivered code.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import math
import os
import statistics
import subprocess
import sys
import threading
import time
import traceback
import unittest
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)
FIXTURES = os.path.join(HERE, "fixtures")
CACHE = os.path.join(REPO_ROOT, "cache")
TEST_CACHE = os.path.join(CACHE, "selftest")

#: Contract section 10.8 asks for a default run under 50 seconds, and 10.30 keeps that
#: figure a contract decision rather than something a run grants itself.  The guard moved
#: from 45 s to 50 s because the delivered tier's own recorded spread reaches 45.77 s on a
#: busy desktop (README, phase 15): a guard below the tier's worst finished measurement
#: stops runs that never overran their slice.  60 seconds stays available as the hard cap
#: (--budget 60) for a machine without a GPU cache, and stays above the guard.
DEFAULT_BUDGET_S = 50.0
HARD_BUDGET_S = 60.0
DEFAULT_COMMAND_TIMEOUT_S = 20.0

#: The analytic background gradient of contract section 4, the reference the pixel
#: assertions measure against.
BACKGROUND_TOP = (189, 195, 199)
BACKGROUND_BOTTOM = (44, 62, 80)
BACKGROUND_TOLERANCE = 6

#: Row accurate gradient tolerance, taken from dev2's render suite
#: (``tests/test_render_channels.py:LSB_TOLERANCE``) so the CLI and the render layer
#: cannot hold two different opinions about what "is the gradient" means. Rounding is
#: 0.5 LSB and the pixel centre sits half a row off an endpoint, which leaves a two fold
#: margin. ``BACKGROUND_TOLERANCE`` above stays the coarser "did anything change" bound
#: that the coverage masks use.
GRADIENT_LSB_TOLERANCE = 2

#: Prefix every blocked capability carries, so a run reports what siblings owe.
BLOCKED_TAG = "BLOCKED"

if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)
if FIXTURES not in sys.path:
    sys.path.insert(0, FIXTURES)


class HarnessError(AssertionError):
    """Raised when the harness itself cannot do its job."""


class BudgetExceeded(HarnessError):
    """Raised when the global time budget is exhausted."""


# -----------------------------------------------------------------------------
# paths and environment
# -----------------------------------------------------------------------------


def python_exe() -> str:
    return sys.executable


def worktree_root() -> str:
    return REPO_ROOT


def child_env(extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    env = dict(os.environ)
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = REPO_ROOT + ((os.pathsep + existing) if existing else "")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    # the offscreen smoke test drives real Qt widgets, it must never need a display
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    if extra:
        env.update(extra)
    return env


def assets_dir() -> str:
    """Locate the reference assets without hardcoding an absolute path.

    Prefers atreeviewer._deps.assets_dir() once dev/1 lands (contract section 7),
    otherwise walks up from this file looking for assets/yoshino_cherry_01.
    """
    override = os.environ.get("ATREEVIEWER_ASSETS")
    if override and os.path.isdir(override):
        return override
    try:
        deps = importlib.import_module("atreeviewer._deps")
        if hasattr(deps, "assets_dir"):
            found = str(deps.assets_dir())
            if os.path.isdir(found):
                return found
    except Exception:
        pass
    current = REPO_ROOT
    for _ in range(6):
        candidate = os.path.join(current, "assets", "yoshino_cherry_01")
        if os.path.isdir(candidate):
            return candidate
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    return os.path.join(REPO_ROOT, "assets", "yoshino_cherry_01")


def asset_file(name: str) -> str:
    """One of the shipped .atree assets, by short name: A, B, C or D."""
    directory = assets_dir()
    for pattern in ("Tree_Yoshino_Cherry_01_%s.atree", "Tree_Yoshino_Cherry_01_%s*.atree"):
        candidate = os.path.join(directory, pattern % name)
        if os.path.isfile(candidate):
            return candidate
    if os.path.isdir(directory):
        suffix = "_%s.atree" % name
        for entry in sorted(os.listdir(directory)):
            if entry.endswith(suffix):
                return os.path.join(directory, entry)
    raise HarnessError("asset %s not found under %s" % (name, directory.replace("\\", "/")))


def has_asset(name: str) -> bool:
    try:
        return os.path.isfile(asset_file(name))
    except HarnessError:
        return False


def cache_dir(sub: str = "") -> str:
    target = os.path.join(TEST_CACHE, sub) if sub else TEST_CACHE
    os.makedirs(target, exist_ok=True)
    return target


def unique_path(name: str, sub: str = "") -> str:
    base = cache_dir(sub)
    stem, ext = os.path.splitext(name)
    candidate = os.path.join(base, "%s%s" % (stem, ext))
    index = 1
    while os.path.exists(candidate):
        candidate = os.path.join(base, "%s_%d%s" % (stem, index, ext))
        index += 1
    return candidate


def synthetic_assets(refresh: bool = False) -> Dict[str, str]:
    """Write (or reuse) the generated test assets, returns name -> path."""
    import synth_assets

    targets = {
        "default_raw": (synth_assets.write_default_asset, False),
        "default_lz4": (synth_assets.write_default_asset, True),
        "torture_raw": (synth_assets.write_torture_asset, False),
        "torture_lz4": (synth_assets.write_torture_asset, True),
    }
    out: Dict[str, str] = {}
    for name, (writer, compress) in targets.items():
        path = os.path.join(cache_dir("synth"), "%s.atree" % name)
        if refresh or not os.path.isfile(path):
            writer(path, compress=compress)
        out[name] = path
    return out


# -----------------------------------------------------------------------------
# timing
# -----------------------------------------------------------------------------


class Budget(object):
    """Global wall clock guard shared by every suite and every subprocess call."""

    def __init__(self, seconds: float = DEFAULT_BUDGET_S, label: str = "total") -> None:
        self.limit = float(seconds)
        self.label = label
        self.started = time.perf_counter()

    def elapsed(self) -> float:
        return time.perf_counter() - self.started

    def remaining(self) -> float:
        return max(0.0, self.limit - self.elapsed())

    def exceeded(self) -> bool:
        return self.elapsed() > self.limit

    def check(self, what: str = "") -> None:
        if self.exceeded():
            raise BudgetExceeded(
                "%s budget %.1fs exceeded%s" % (self.label, self.limit, (" while running %s" % what) if what else "")
            )

    def timeout(self, default: float = DEFAULT_COMMAND_TIMEOUT_S) -> float:
        left = self.remaining()
        if left <= 0.5:
            raise BudgetExceeded("%s budget %.1fs exhausted" % (self.label, self.limit))
        return min(default, left)

    def describe(self) -> str:
        return "%.2fs of %.0fs" % (self.elapsed(), self.limit)


class Timer(object):
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._started = time.perf_counter()

    def ms(self) -> float:
        return (time.perf_counter() - self._started) * 1000.0


# -----------------------------------------------------------------------------
# Load witness (contract 10.30, pair since contract 10.31)
# -----------------------------------------------------------------------------
#: A tier's seconds describe the machine as much as they describe the tree: the leader's
#: unraised run of this tree stopped at the 45 s guard while ``--budget 105`` finished it at
#: 45.77 s, and dev4's six finished phase 13 runs of it measured 40.72 to 44.91 s (README, tier
#: table).  Nothing
#: about the tree changed between those numbers, so every delivered second has to arrive with
#: the condition that produced it.  The witness below is that condition, measured in-process
#: with the standard library only.
#:
#: It is a dispersion statistic, not a fingerprint.  ``WITNESS_BURSTS`` identical bounded
#: workloads are timed one after another; the number reported is the slowest burst over the
#: median burst.  A faster or slower CPU scales every burst by the same factor and therefore
#: cancels out of the ratio, which is why two machines of different speed can share one quiet
#: band; only irregular scheduling -- a competitor taking the core back mid burst --
#: leaves a ratio above that band.  It reads no process table, no load average, no environment
#: variable and no device name, so it cannot be guessing at machine identity, and it never
#: scales, replaces or vetoes a measured second: the witness is printed beside the seconds, and
#: a run that measured none is refused rather than defaulted to a clean 1.0.
WITNESS_BURSTS = 40
WITNESS_BURST_ITERS = 20000
WITNESS_BURST_ALLOC_BYTES = 128 * 1024
WITNESS_ALLOC_STRIDE = 512

#: The witness bounds its own cost: a fixed workload takes longer when the scheduler is
#: stealing it, so the train stops at this wall clock deadline instead of turning a 0.07 s probe
#: into a second of overhead on an oversubscribed machine.  It keeps at least WITNESS_MIN_BURSTS
#: bursts, and a reading cut short says so (``truncated``) rather than pretending to be a full
#: sample.  With nothing of the suite's own competing the full 40 bursts measured 67.4 to 75.0 ms
#: in the four tier runs named below; the same 40 bursts measured 237.5 ms at 16 competitors.
WITNESS_COST_LIMIT_S = 0.30
WITNESS_MIN_BURSTS = 8

#: The stall a burst train showed on this machine with nothing of the suite's own competing: 1.01,
#: 1.04, 1.05 and 1.06x in the four tier runs README's "The load witness" quotes
#: (cache/tmp/p14_quick.txt, p14_full.txt, p14_q1.txt, p14_q2.txt) and 1.04 to 1.37x in the
#: competitors=0 shots of the ladder (cache/tmp/p14_ladder.txt).  Against 1.75x with six short-lived
#: CPU competitors and 6.22x with sixteen (cache/tmp/p14_mild.txt, p14_loaded_run1.txt).  The ladder
#: is not monotone below eight competitors, which is the limit README states there.  The band labels
#: a reading; it changes no measured second.
WITNESS_QUIET_STALL = 1.60


def witness_burst(iters: int = WITNESS_BURST_ITERS, alloc: int = WITNESS_BURST_ALLOC_BYTES) -> int:
    """One deterministic bounded workload: fixed integer chain, fixed float root, fixed stride.

    Returns the digest it mixed, which is the same integer on every machine and every run, so a
    caller can prove the workload actually ran rather than being optimised or skipped away.
    """
    acc = 2053
    for index in range(iters):
        acc = (acc * 1103515245 + 12345) & 0x7FFFFFFF
        if not (index & 127):
            acc = int(math.sqrt(acc)) + 1
    blob = bytearray(alloc)
    for offset in range(0, alloc, WITNESS_ALLOC_STRIDE):
        blob[offset] = (acc + offset) & 0xFF
    digest = 0
    for offset in range(0, alloc, WITNESS_ALLOC_STRIDE):
        digest = (digest * 31 + blob[offset]) & 0xFFFFFFFF
    return digest


def load_witness(bursts: int = WITNESS_BURSTS) -> Optional[Dict[str, Any]]:
    """Measure how irregular the scheduler was for a fixed workload; None when unreadable.

    ``None`` is the only failure mode and it is deliberate: a witness that could not time its
    own work carries no information, and inventing 1.0 for it would turn a missing measurement
    into a clean bill of health.
    """
    samples: List[float] = []
    digest = 0
    wall0 = time.perf_counter()
    cpu0 = time.process_time()
    for _ in range(int(bursts)):
        if samples and (time.perf_counter() - wall0) >= WITNESS_COST_LIMIT_S:
            break
        started = time.perf_counter()
        digest = witness_burst()
        samples.append((time.perf_counter() - started) * 1000.0)
    wall = (time.perf_counter() - wall0) * 1000.0
    cpu = (time.process_time() - cpu0) * 1000.0
    if len(samples) < WITNESS_MIN_BURSTS or wall <= 0.0:
        return None
    # time.process_time() has ~16 ms granularity on Windows (can report 0 for a 50 ms burst
    # train).  The stall metric is perf_counter-based and unaffected; fall back to half the
    # wall clock so cpu_ms/cpu_ratio stay positive floats rather than invalidating the whole
    # witness, which would refuse a tier record for no reason.
    cpu = cpu if cpu > 0.0 else wall * 0.5
    ordered = sorted(samples)
    median = float(statistics.median(ordered))
    if median <= 0.0:
        return None
    stall = ordered[-1] / median
    return {
        "bursts": len(ordered),
        "planned_bursts": int(bursts),
        "truncated": bool(len(ordered) < int(bursts)),
        "iters": WITNESS_BURST_ITERS,
        "alloc_bytes": WITNESS_BURST_ALLOC_BYTES,
        "digest": digest,
        "median_ms": round(median, 3),
        "worst_ms": round(ordered[-1], 3),
        "stall": round(stall, 2),
        "wall_ms": round(wall, 1),
        "cpu_ms": round(cpu, 1),
        "cpu_ratio": round(wall / cpu, 2),
        "quiet_stall": WITNESS_QUIET_STALL,
        "quiet": bool(stall <= WITNESS_QUIET_STALL),
        "when": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def describe_witness(witness: Optional[Dict[str, Any]], label: Optional[str] = None) -> str:
    """The one line a run prints about its own machine condition, or why it has none.

    ``label`` names which of the run's samples the line describes ("at the start of the run",
    "when the run ended"); contract 10.31 put a second sample in every tier record, so a bare
    reading in a log has to say when it was taken.  With no label the line is exactly what
    contract 10.30 printed, which is what the delivered logs quote.
    """
    if not isinstance(witness, dict):
        missing = "load witness missing"
        if label:
            missing += " (%s)" % label
        return "%s (a tier run records nothing without one: its seconds have no condition)" % missing
    verdict = (
        "inside the %.2f quiet band" % witness["quiet_stall"]
        if witness["quiet"]
        else "above the %.2f quiet band, this run's seconds describe a loaded machine"
        % witness["quiet_stall"]
    )
    shape = "%d of %d bursts cut at the %.2fs deadline" % (
        witness["bursts"],
        witness["planned_bursts"],
        WITNESS_COST_LIMIT_S,
    ) if witness.get("truncated") else "%d bursts" % witness["bursts"]
    head = "load witness"
    if label:
        head = "load witness (%s)" % label
    return (
        "%s %.2fx stall (%s, %s of %d iters, median %.3f ms worst %.3f ms, "
        "wall %.1f ms against cpu %.1f ms) -- %s"
        % (
            head,
            witness["stall"],
            "cpu ratio %.2fx" % witness["cpu_ratio"],
            shape,
            witness["iters"],
            witness["median_ms"],
            witness["worst_ms"],
            witness["wall_ms"],
            witness["cpu_ms"],
            verdict,
        )
    )


def witness_pair_note(start: Optional[Dict[str, Any]], end: Optional[Dict[str, Any]]) -> str:
    """One line naming both machine readings a run carries (contract 10.31).

    The start sample is taken before the first case exists, the end sample when the run has
    finished its work or the guard stopped it.  Printed together they say whether the seconds
    of this run describe one machine condition or a machine that changed while it ran.  A side
    that measured nothing reads ``unmeasured``; it is never filled in with a quiet 1.0.
    """
    def side(witness: Optional[Dict[str, Any]]) -> str:
        if not isinstance(witness, dict):
            return "unmeasured"
        shape = "%d of %d bursts cut" % (witness["bursts"], witness["planned_bursts"])
        if not witness.get("truncated"):
            shape = "%d bursts" % witness["bursts"]
        return "%.2fx stall, %s, median %.3f ms, cpu ratio %.2fx" % (
            witness["stall"],
            shape,
            witness["median_ms"],
            witness["cpu_ratio"],
        )

    band = WITNESS_QUIET_STALL
    if not (isinstance(start, dict) and isinstance(end, dict)):
        verdict = "the pair is incomplete, so this run's seconds do not have two stated conditions"
    elif start["quiet"] and end["quiet"]:
        verdict = "both inside the %.2f quiet band" % band
    elif start["quiet"]:
        verdict = (
            "the start sample was inside the %.2f band and the end sample was above it, so this "
            "machine got busier while the run was going" % band
        )
    elif end["quiet"]:
        verdict = (
            "the start sample was above the %.2f band and the end sample was inside it, so this "
            "machine got quieter while the run was going" % band
        )
    else:
        verdict = "both above the %.2f quiet band, this run's seconds describe a loaded machine" % band
    return "load witness pair: start (%s), end (%s) -- %s" % (side(start), side(end), verdict)


# -----------------------------------------------------------------------------
# assertions
# -----------------------------------------------------------------------------


def fail(message: str) -> None:
    raise HarnessError(message)


def assert_ok(reply: Dict[str, Any], context: str = "") -> Dict[str, Any]:
    if not reply.get("ok"):
        raise HarnessError("%s expected ok, got err=%r" % (context or "command", reply.get("err")))
    return reply.get("data") or {}


def assert_failed(reply: Dict[str, Any], contains: str = "", context: str = "") -> str:
    if reply.get("ok"):
        raise HarnessError("%s expected an error, got data=%r" % (context or "command", reply.get("data")))
    err = str(reply.get("err", ""))
    if contains and contains.lower() not in err.lower():
        raise HarnessError("%s error %r does not mention %r" % (context or "command", err, contains))
    return err


def assert_equal(actual: Any, expected: Any, what: str) -> None:
    if actual != expected:
        raise HarnessError("%s: got %r, expected %r" % (what, actual, expected))


def assert_close(actual: float, expected: float, tolerance: float, what: str) -> None:
    if abs(float(actual) - float(expected)) > tolerance:
        raise HarnessError("%s: got %r, expected %r +/- %r" % (what, actual, expected, tolerance))


def assert_true(value: Any, what: str) -> None:
    if not value:
        raise HarnessError("%s: expected a true value, got %r" % (what, value))


def assert_raises(callable_: Callable[[], Any], exception: type, contains: str = "", what: str = "") -> BaseException:
    try:
        callable_()
    except BaseException as exc:  # noqa: BLE001 - the point is to capture it
        if not isinstance(exc, exception):
            raise HarnessError("%s: raised %s (%s), expected %s" % (what, type(exc).__name__, exc, exception.__name__))
        if contains and contains.lower() not in str(exc).lower():
            raise HarnessError("%s: %s message %r lacks %r" % (what, type(exc).__name__, str(exc), contains))
        return exc
    raise HarnessError("%s: expected %s, nothing was raised" % (what, exception.__name__))


# -----------------------------------------------------------------------------
# blocked capabilities
# -----------------------------------------------------------------------------


def resolve_member(dotted: str, member: str):
    """Walk ``module.Class.attribute`` and report where it stopped (contract 10.5).

    Presence is decided by identity, never by truthiness: a frozen dataclass field
    that defaults to ``0.0`` exists, and ``0.0 == False`` would otherwise read as a
    missing member.  A member spelled ``len(NAME)==N`` probes the length of a module
    level sequence instead, which is how "exactly six debug layers" is checked
    without trusting the name to exist.

    Returns ``(value, stopped)``.  ``stopped`` is ``"module"`` when the import failed,
    the dotted member path when a link is missing, ``"length"`` when the sequence has
    no length, and ``None`` when the member really is there.  ``value`` is the
    resolved object, or for the ``len`` form the comparison result.
    """
    import dataclasses
    import importlib

    try:
        found = importlib.import_module(dotted)
    except Exception:
        return None, "module"
    if member.startswith("len(") and ")==" in member:
        head, _, wanted = member.partition(")==")
        name = head[4:].strip()
        value = getattr(found, name, None)
        if value is None:
            return None, name
        try:
            return len(value) == int(wanted), None
        except TypeError:
            return None, "length"
    walked = ""
    for piece in member.split(".") if member else ():
        walked = "%s.%s" % (walked, piece) if walked else piece
        target = found
        found = getattr(target, piece, None)
        if found is None and dataclasses.is_dataclass(target):
            if piece in getattr(target, "__dataclass_fields__", {}):
                return True, None
        if found is None:
            return None, walked
    return found, None


def member_gap(dotted: str, members: Sequence[str]) -> List[str]:
    """Names from ``members`` the module does not expose right now.

    Contract 10.9: a blocked reason has to come from the probe that runs in this
    moment, so nothing here remembers a previous answer and nothing treats a
    falsy-but-present field as absent.
    """
    gaps: List[str] = []
    for member in members:
        value, stopped = resolve_member(dotted, member)
        if stopped is not None:
            gaps.append(member)
        elif member.startswith("len(") and value is not True:
            gaps.append(member)
    return gaps


def blocked_message(owner: str, section: str, detail: str) -> str:
    who = owner if owner.startswith("dev") or "/" in owner else str(owner).replace("owner", "").strip()
    return "%s(owner %s, contract %s): %s" % (BLOCKED_TAG, who, str(section).replace("contract", "").strip(), detail)


def skip_blocked(owner: str, section: str, detail: str) -> None:
    """Skip a test whose requirement lives in a sibling module that has not landed.

    Contract section 9.4 forbids silently loosening an assertion when the code it
    checks is missing. The test keeps its full assertion set and stops here with a
    greppable BLOCKED(owner, section) line instead, so the run stays green while the
    debt stays visible in the summary and in the delivered report.
    """
    raise unittest.SkipTest(blocked_message(owner, section, detail))


def is_blocked(note: str) -> bool:
    return BLOCKED_TAG in str(note)


def count_blocked(rows: Sequence[Sequence[Any]]) -> List[List[Any]]:
    """One line per blocked test: suite, item and the owner that owes the fix."""
    out: List[List[Any]] = []
    for row in rows:
        if str(row[2]) != "SKIP" or not is_blocked(row[4] if len(row) > 4 else ""):
            continue
        note = str(row[4])
        owner = section = ""
        if "(" in note and ")" in note:
            head = note.split("(", 1)[1].split(")", 1)[0]
            bits = [bit.strip().replace("owner", "").replace("contract", "").strip() for bit in head.split(",")]
            owner = bits[0] if bits else ""
            section = bits[1] if len(bits) > 1 else ""
        out.append([str(row[0]), str(row[1]), owner or "?", section or "?", note.split("): ", 1)[-1][:120]])
    return out


# -----------------------------------------------------------------------------
# real device and pixel evidence
# -----------------------------------------------------------------------------

_GPU_STATE: List[Optional[Any]] = [None, None]


def gpu_state(force: bool = False) -> Tuple[bool, Dict[str, Any]]:
    """Ask dev2's device module once, remember the answer for the whole run.

    get_device() is the contract's process wide singleton, so this deliberately
    does not release anything: the same device is what the controller and the GUI
    will find afterwards, which keeps one wgpu init (~1.5s) for the whole suite.
    """
    if _GPU_STATE[0] is not None and not force:
        return _GPU_STATE[0], _GPU_STATE[1]
    info: Dict[str, Any] = {}
    ready = False
    try:
        module = importlib.import_module("atreeviewer.render.device")
        adapter, device, queue = module.get_device()
        if device is not None:
            ready = True
            info = {"summary": str(getattr(adapter, "summary", ""))}
            try:
                capabilities = module.describe()
                info["backend"] = capabilities.get("backend", "")
                info["device"] = capabilities.get("description", "") or capabilities.get("device", "")
            except Exception:
                pass
    except Exception as exc:
        info = {"error": "%s: %s" % (type(exc).__name__, exc)}
    _GPU_STATE[0] = ready
    _GPU_STATE[1] = info
    return ready, info


def require_gpu(what: str = "the render path") -> Dict[str, Any]:
    """Contract section 9.4: a missing driver or adapter is a failure, never a skip."""
    ready, info = gpu_state()
    if not ready:
        raise HarnessError(
            "%s needs a wgpu device and none is available: %s" % (what, info.get("error", "get_device() returned no device"))
        )
    return info


def pixels_of(reply: Dict[str, Any], what: str = "render") -> Dict[str, Any]:
    """The measured pixel block of a successful render reply."""
    assert_ok(reply, what)
    data = reply.get("data") or {}
    pixels = data.get("pixels")
    if not isinstance(pixels, dict):
        raise HarnessError("%s reply has no pixel measurements, keys were %s" % (what, sorted(data)))
    return pixels


def assert_background_gradient(pixels: Dict[str, Any], tolerance: int = BACKGROUND_TOLERANCE) -> None:
    """Both endpoints of the camera-anchored gradient have to survive the round trip.

    The reply carries ``background_top`` / ``background_bottom``: the analytic sky and
    ground bytes at the very top and very bottom rows for the exact view this frame was
    drawn with (``controller._frame_stats`` derives them from the shared model). Contract
    4.3's ramp is an *elevation*, so those bytes are the mix endpoints of the camera rather
    than the literal #bdc3c7 / #2c3e50 constants: only a camera pointed at the zenith
    reaches the sky constant, and a 90 degree frustum at the identity pose reads about
    [168, 175, 182] at the top row. The measured endpoints are compared to the model's, so
    the check stays meaningful while allowing the horizon to move.
    """
    expected_top = pixels.get("background_top") or BACKGROUND_TOP
    expected_bottom = pixels.get("background_bottom") or BACKGROUND_BOTTOM
    for key, expected in (("top_row_rgb", expected_top), ("bottom_row_rgb", expected_bottom)):
        got = pixels.get(key)
        if not isinstance(got, (list, tuple)) or len(got) != 3:
            raise HarnessError("pixels.%s is %r, expected three channels" % (key, got))
        for index in range(3):
            delta = abs(int(got[index]) - int(expected[index]))
            if delta > tolerance:
                raise HarnessError(
                    "pixels.%s %s differs from the contract gradient %s by %d on channel %d"
                    % (key, list(got), list(expected), delta, index)
                )


def expected_gradient_rows(height: int, view=None, proj=None):
    """The bytes contract 4.3 requires on every row of a ``height`` tall frame.

    Delegates to the single source of truth, ``atreeviewer.render.background``, which
    mirrors ``background.wgsl``. The centre of row ``r`` sits at device y
    ``ndc_y = 1 - (2r + 1) / height``, the ray through it is ``(0, ndc_y / proj[1][1], -1)``
    and the byte is ``round(lerp(GROUND, SKY, t))`` with ``t = 0.5 + 0.5 *`` that ray's
    elevation above world up. With no camera the model is the identity pose, a 90 by 90
    degree frustum, so its own formula is reproduced here rather than a screen-locked ramp.
    """
    import numpy as np

    try:
        from atreeviewer.render import background as _bg
        return _bg.expected_rows(int(height), view, proj)
    except Exception:
        pass
    height = int(height)
    rows = np.arange(height, dtype=np.float64)
    ndc_y = 1.0 - (2.0 * rows + 1.0) / float(max(height, 1))
    t = np.clip(0.5 + 0.5 * ndc_y / np.sqrt(1.0 + ndc_y * ndc_y), 0.0, 1.0)
    top = np.asarray(BACKGROUND_TOP, dtype=np.float64)
    bottom = np.asarray(BACKGROUND_BOTTOM, dtype=np.float64)
    return np.round(bottom[None, :] * (1.0 - t[:, None]) + top[None, :] * t[:, None])


def expected_gradient_medians(height: int, width: int, view=None, proj=None):
    """The ``(height, 3)`` row medians of the model, which is what a reply reports.

    ``controller._frame_stats`` publishes ``background_top`` / ``background_bottom`` as the
    median byte of the first and last row, because an elevation ramp dips toward the frame
    corners and a single column would not describe the image a user sees. A test that
    cross-checks those two keys has to rebuild them the same way, not read the centre
    column out of :func:`expected_gradient_rows`. The dither is part of the map
    (contract 10.40); its median is the analytic row to within a rounding step either way.
    """
    import numpy as np

    try:
        from atreeviewer.render import background as _bg
    except Exception as exc:  # pragma: no cover - the model ships with the package
        raise HarnessError("the background model is unavailable to grade %dx%d: %s" % (width, height, exc))
    expected = _bg.expected_bytes(int(height), int(width), view, proj)
    medians = np.median(expected, axis=1)
    return np.stack([np.round(medians[:, channel]) for channel in range(3)], axis=1)


def assert_frame_gradient(array, what: str = "frame", tolerance: int = GRADIENT_LSB_TOLERANCE, view=None, proj=None) -> Dict[str, Any]:
    """Assert an (H, W, >=3) pixel buffer *is* the contract gradient, row by row.

    Three separable claims, all measured rather than assumed:

    * every row of the centre column is within ``tolerance`` bytes of the analytic
      gradient for ``view``/``proj``, so a black frame, a cleared frame or an inverted
      ramp cannot pass;
    * the endpoints are the model's top and bottom bytes within the same tolerance, so
      a pitched view whose horizon has slid toward the top is still accepted while a
      flat or wrong frame is not;
    * the column is non-increasing going down and actually spans the model's range, so
      a flat colour that happens to hit one endpoint cannot pass either.

    Returns the measured numbers (worst row error, endpoints, per channel span) so a
    caller can print them in the run log.
    """
    import numpy as np

    if array is None or not hasattr(array, "shape") or len(array.shape) < 3:
        raise HarnessError("%s is not a pixel buffer with channels, got %r" % (what, getattr(array, "shape", array)))
    height, width = int(array.shape[0]), int(array.shape[1])
    if height < 2 or width < 2:
        raise HarnessError("%s is %dx%d, too small to carry a gradient" % (what, width, height))
    column = array[:height, width // 2, :3].astype(np.float64)
    expected = expected_gradient_rows(height, view, proj)
    worst = int(np.max(np.abs(column - expected)))
    if worst > tolerance:
        row = int(np.argmax(np.max(np.abs(column - expected), axis=1)))
        raise HarnessError(
            "%s is %d LSB from the contract gradient at row %d: got %s, expected %s of %d rows"
            % (what, worst, row, [int(v) for v in column[row]], [int(v) for v in expected[row]], height)
        )
    for label, got, want in (("top", column[0], expected[0]), ("bottom", column[-1], expected[-1])):
        delta = int(np.max(np.abs(got - np.asarray(want, dtype=np.float64))))
        if delta > tolerance:
            raise HarnessError(
                "%s %s row %s differs from the contract endpoint %s by %d LSB"
                % (what, label, [int(v) for v in got], [int(v) for v in want], delta)
            )
    steps = column[1:] - column[:-1]
    up = int(np.count_nonzero(steps > tolerance))
    if up:
        index = int(np.argmax(np.max(steps, axis=1) > tolerance)) + 1
        raise HarnessError(
            "%s is not monotonic down the column: channel rises at row %d (%s after %s), so this is "
            "not the sky-to-ground ramp" % (what, index, [int(v) for v in column[index]], [int(v) for v in column[index - 1]])
        )
    spans = [int(column[0][channel] - column[-1][channel]) for channel in range(3)]
    want_spans = [int(expected[0][channel] - expected[-1][channel]) for channel in range(3)]
    if any(abs(measured - want) > tolerance for measured, want in zip(spans, want_spans)):
        raise HarnessError(
            "%s spans %s bytes per channel down the column, expected the model's %s"
            % (what, spans, want_spans)
        )
    if array.shape[2] >= 4:
        holes = int(np.count_nonzero(array[..., 3] != 255))
        if holes:
            raise HarnessError(
                "%s leaves %d of %d pixels non opaque, so the background pass missed them"
                % (what, holes, height * width)
            )
    return {"worst_lsb": worst, "top": [int(v) for v in column[0]], "bottom": [int(v) for v in column[-1]], "spans": spans, "rows": height, "column": width // 2}


_ADAPTER_STATE: List[Optional[Any]] = [None, None]


def gpu_adapter_present(force: bool = False) -> Tuple[bool, Dict[str, Any]]:
    """Is there a wgpu adapter on this machine? Enumerates one, creates no device.

    Contract section 9.4 keeps its force for the suites that *owe* pixel evidence:
    ``require_gpu`` raises and a missing driver is a red run. This probe exists for the
    other shape, a test whose whole subject is a frame that any GPU can produce, where
    the phase 8 ruling is to state a reason and step aside rather than fail a machine
    that has no adapter at all. It deliberately does not call ``get_device()``: asking
    for a device here would create the very resource the test is only trying to find out
    about.

    Contract 10.31 timing rule (trim cost, not promises): whether an adapter exists is a
    property of the machine, not of the case asking, so a *positive* answer is remembered for
    the rest of the run exactly as ``gpu_state`` remembers the device.  Measured on this tree the
    two calls the delivered trio made cost 383.6 ms and 391.1 ms (774.7 ms of the cli slice), and
    timings taken on an idle interpreter came out 389.8, 401.3, 551.9, 557.2 and 735.5 ms
    (``cache/tmp/p15_cost_probe.txt``).  A negative answer is not remembered: this probe exists to
    be honest about an absent adapter, and a driver that did not answer once may answer the next
    time. ``force=True`` re-enumerates either way, and the cached dict is handed out as a copy so a
    caller cannot rewrite the answer.
    """
    if _ADAPTER_STATE[0] is True and not force:
        return True, dict(_ADAPTER_STATE[1])
    try:
        module = importlib.import_module("atreeviewer.render.device")
    except Exception as exc:
        return False, {"error": "atreeviewer.render.device is not importable: %s: %s" % (type(exc).__name__, exc)}
    try:
        adapter = module.pick_adapter()
    except Exception as exc:
        return False, {"error": "%s: %s" % (type(exc).__name__, exc)}
    if adapter is None:
        return False, {"error": "the device module reported no adapter"}
    info = {"summary": str(getattr(adapter, "summary", ""))}
    _ADAPTER_STATE[0] = True
    _ADAPTER_STATE[1] = dict(info)
    return True, info


def assert_geometry_drawn(pixels: Dict[str, Any], minimum: float = 0.001, what: str = "frame") -> float:
    """Coverage is the share of pixels that left the background gradient."""
    coverage = pixels.get("coverage")
    if coverage is None:
        raise HarnessError("%s pixels carry no coverage measurement" % what)
    if float(coverage) <= minimum:
        raise HarnessError(
            "%s covered %.5f of the frame, expected more than %.5f of geometry" % (what, float(coverage), minimum)
        )
    if int(pixels.get("covered_pixels") or 0) <= 0:
        raise HarnessError("%s reported coverage but no covered pixels" % what)
    return float(coverage)


def assert_undrawn(pixels: Dict[str, Any], what: str = "frame") -> None:
    if int(pixels.get("covered_pixels") or 0) != 0:
        raise HarnessError("%s drew %d pixels where nothing was expected" % (what, int(pixels["covered_pixels"])))


def assert_frames_differ(first: Dict[str, Any], second: Dict[str, Any], what: str) -> None:
    if first.get("signature") == second.get("signature"):
        raise HarnessError(
            "%s produced an identical frame (signature %s), the switch changed no pixel"
            % (what, first.get("signature"))
        )


def assert_frames_match(first: Dict[str, Any], second: Dict[str, Any], what: str) -> None:
    if first.get("signature") != second.get("signature"):
        raise HarnessError(
            "%s changed the frame: %s != %s" % (what, first.get("signature"), second.get("signature"))
        )


def assert_foreground_differs(first: Dict[str, Any], second: Dict[str, Any], what: str) -> None:
    """Channel evidence: the coloured pixels, not the empty background, must change."""
    if first.get("foreground_signature") == second.get("foreground_signature"):
        raise HarnessError(
            "%s recoloured nothing, the foreground hash %s is shared" % (what, first.get("foreground_signature"))
        )


def histogram_shift(first: Dict[str, Any], second: Dict[str, Any]) -> int:
    """Number of quantised foreground bins that differ between two frames."""
    left = dict(first.get("foreground_histogram") or {})
    right = dict(second.get("foreground_histogram") or {})
    keys = set(left) | set(right)
    return sum(1 for key in keys if int(left.get(key, -1)) != int(right.get(key, -1)))


def assert_histogram_shift(first: Dict[str, Any], second: Dict[str, Any], what: str, minimum: int = 1) -> int:
    shift = histogram_shift(first, second)
    if shift < minimum:
        raise HarnessError(
            "%s left the foreground palette untouched: %s vs %s" % (what, first.get("foreground_histogram"), second.get("foreground_histogram"))
        )
    return shift


def assert_coverage_order(points: Sequence[Tuple[Any, Dict[str, Any]]], what: str, tolerance: float = 0.0) -> List[float]:
    """Assert coverage falls (or holds) as the points are walked in order.

    ``points`` is an ordered list of (label, pixels). Used for alpha clip, where a
    higher clip value can only discard fragments, never add them.
    """
    values = [float(pixels.get("coverage") or 0.0) for _, pixels in points]
    for index in range(1, len(values)):
        if values[index] > values[index - 1] + tolerance:
            raise HarnessError(
                "%s is not monotonic: %s after %s at step %d (%s)"
                % (what, values[index], values[index - 1], index, "-> ".join(str(label) for label, _ in points))
            )
    return values


def load_png(path: str):
    """Decode a rendered PNG back into an (H, W, 4) uint8 array."""
    import numpy as np
    from PIL import Image

    with Image.open(path) as image:
        image.load()
        array = np.asarray(image)
    if array.ndim == 2:
        array = np.dstack([array] * 3 + [np.full(array.shape, 255, dtype=np.uint8)])
    if array.shape[2] == 3:
        array = np.dstack([array, np.full(array.shape[:2], 255, dtype=np.uint8)])
    return array


def _camera_pair(camera):
    """``(view, proj)`` out of a camera pair, a pixel evidence block or ``None``.

    Render replies carry the exact matrices the frame was drawn with, so a caller that
    measured a PNG can hand the whole dict over instead of remembering two keys.
    """
    if camera is None:
        return None, None
    if isinstance(camera, dict):
        return camera.get("view"), camera.get("proj")
    pair = tuple(camera)
    if len(pair) < 2:
        raise HarnessError("a camera is a (view, proj) pair, got %r" % (camera,))
    return pair[0], pair[1]


def _foreground_mask(array, view=None, proj=None) -> "Any":
    """Pixels that are not the contract background, measured against the model.

    The ramp is an elevation field now, so it curves down the frame and dips toward the
    corners; a flat two endpoint lerp mislabels the whole sky as foreground once the
    camera is pitched. The caller's ``view``/``proj`` therefore select the ramp, with the
    identity pose (what a renderer never handed a camera draws) as the default.
    """
    import numpy as np

    height, width = int(array.shape[0]), int(array.shape[1])
    rgb = array[:, :, :3].astype(np.int32)
    try:
        from atreeviewer.render import background as _bg

        gradient = _bg.expected_bytes(height, width, view, proj)
    except Exception:
        ndc_y = 1.0 - (2.0 * np.arange(height, dtype=np.float64) + 1.0) / float(max(height, 1))
        t = np.clip(0.5 + 0.5 * ndc_y / np.sqrt(1.0 + ndc_y * ndc_y), 0.0, 1.0)[:, None]
        gradient = np.empty((height, width, 3), np.float64)
        for channel in range(3):
            top = float(BACKGROUND_TOP[channel])
            bottom = float(BACKGROUND_BOTTOM[channel])
            gradient[:, :, channel] = bottom + (top - bottom) * t
    return np.abs(rgb - np.round(gradient).astype(np.int32)).max(axis=2) > BACKGROUND_TOLERANCE


def compare_frames(left_path: str, right_path: str, centre_fraction: float = 0.5,
                   left_camera=None, right_camera=None) -> Dict[str, Any]:
    """Silhouette agreement between two rendered frames, contract section 9.2.

    Returns the coverage of each frame, how far apart the silhouettes are and the
    mean absolute channel difference measured inside the central region, which is
    what the hardware and compute voxel backends are required to agree on. A camera
    pair is ``(view, proj)`` for that PNG; without it the identity pose is assumed.
    """
    import numpy as np

    left = load_png(left_path)
    right = load_png(right_path)
    if left.shape != right.shape:
        raise HarnessError("frames differ in shape: %s vs %s" % (left.shape, right.shape))
    left_view, left_proj = _camera_pair(left_camera)
    right_view, right_proj = _camera_pair(right_camera)
    left_mask = _foreground_mask(left, left_view, left_proj)
    right_mask = _foreground_mask(right, right_view, right_proj)
    height, width = left_mask.shape
    margin_y = int(round(height * (1.0 - centre_fraction) / 2.0))
    margin_x = int(round(width * (1.0 - centre_fraction) / 2.0))
    box = (
        slice(margin_y, max(margin_y + 1, height - margin_y)),
        slice(margin_x, max(margin_x + 1, width - margin_x)),
    )
    difference = np.abs(left[:, :, :3].astype(np.int32) - right[:, :, :3].astype(np.int32))
    union = left_mask | right_mask
    return {
        "coverage_left": round(float(left_mask.mean()), 5),
        "coverage_right": round(float(right_mask.mean()), 5),
        "coverage_delta": round(abs(float(left_mask.mean()) - float(right_mask.mean())), 5),
        "silhouette_mismatch": round(float((left_mask ^ right_mask).mean()), 5),
        "centre_mean_abs_diff": round(float(difference[box].mean()), 3),
        "centre_union_pixels": int(union[box].sum()),
        "max_abs_diff": int(difference.max()),
    }


def assert_silhouette_close(measured: Dict[str, Any], what: str, max_coverage_delta: float = 0.05, max_centre_diff: float = 12.0) -> None:
    if measured["coverage_delta"] > max_coverage_delta:
        raise HarnessError(
            "%s silhouette coverage differs by %.5f, allowed %.5f (%.5f vs %.5f)"
            % (what, measured["coverage_delta"], max_coverage_delta, measured["coverage_left"], measured["coverage_right"])
        )
    if measured["centre_mean_abs_diff"] > max_centre_diff:
        raise HarnessError(
            "%s centre pixels differ by %.3f LSB on average, allowed %.3f"
            % (what, measured["centre_mean_abs_diff"], max_centre_diff)
        )


# -----------------------------------------------------------------------------
# cross process CLI driver
# -----------------------------------------------------------------------------


class ReplyError(HarnessError):
    pass


#: The protocol's reply door, resolved once on first use.  ``atreeviewer.cli.protocol`` owns
#: the strictness of a reply line (contract 10.76, ruling 10.77), so the harness calls it
#: instead of carrying a second ``json.loads`` configuration that could drift from the reader
#: the product uses.  Import is lazy on purpose: ``selftest.py`` loads this module before any
#: suite runs, and a product import error has to stay a suite failure with a name rather than
#: a harness that cannot start.
_STRICT_LOADS = None


def _strict_loads() -> Any:
    global _STRICT_LOADS
    if _STRICT_LOADS is None:
        from atreeviewer.cli import protocol as _protocol

        _STRICT_LOADS = _protocol.strict_loads
    return _STRICT_LOADS


def strict_reply_loads(text: str) -> Dict[str, Any]:
    """Decode one reply line through the product's own strict reader.

    Two refusals ride that one door: the number names JSON never defined (``NaN``,
    ``Infinity``, ``-Infinity``), which Python's decoder would otherwise hand back as floats,
    and any field name this build retired, which is how a saved transcript from an older
    build stops reading as an answer. ``atreeviewer/cli/protocol.py`` raises
    ``AssertionError`` for both -- ``RetiredWireNameError`` derives from it -- while every
    refusal this harness has ever made is a ``HarnessError``, so the type is translated and
    the protocol's message is kept word for word. There is no local ``parse_constant`` hook
    here any more, and adding one would restart the drift this delegation exists to end.
    """
    try:
        return _strict_loads()(text)
    except AssertionError as exc:
        raise HarnessError(str(exc)) from exc


class CliProcess(object):
    """A live ``python -m atreeviewer.cli --json-stdio`` child process."""

    def __init__(
        self,
        args: Optional[Sequence[str]] = None,
        budget: Optional[Budget] = None,
        timeout: float = DEFAULT_COMMAND_TIMEOUT_S,
        cwd: Optional[str] = None,
        env: Optional[Dict[str, str]] = None,
    ) -> None:
        self.args = list(args or [])
        self.budget = budget
        self.timeout = float(timeout)
        self.cwd = cwd or REPO_ROOT
        self.env = child_env(env)
        self.process: Optional[subprocess.Popen] = None
        self._queue = None
        self._reader = None
        self._stderr_lines: List[str] = []
        self.replies: List[Dict[str, Any]] = []
        #: ``(sent line, reply line)`` for every exchange, with the reply as the child wrote
        #: it.  A gate on the wire format has to judge those bytes: once a lenient parser has
        #: turned ``NaN`` into a float the dict looks exactly like a passing reply.
        self.exchanges: List[Tuple[str, str]] = []
        self.sent: List[str] = []

    # -- lifecycle -------------------------------------------------------------

    def start(self) -> "CliProcess":
        import queue

        command = [python_exe(), "-m", "atreeviewer.cli", "--json-stdio"] + self.args
        self._queue = queue.Queue()
        self.process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            encoding="utf-8",
            errors="replace",
            cwd=self.cwd,
            env=self.env,
        )
        self._reader = _PipeReader(self.process.stdout, self._queue)
        self._reader.start()
        self._stderr_thread = _PipeReader(self.process.stderr, None, collect=self._stderr_lines)
        self._stderr_thread.start()
        return self

    def close(self) -> int:
        if self.process is None:
            return 0
        returncode = self.process.poll()
        if returncode is None:
            try:
                if self.process.stdin:
                    self.process.stdin.write("quit\n")
                    self.process.stdin.flush()
            except Exception:
                pass
            try:
                self.process.wait(timeout=2.0)
            except Exception:
                self.process.kill()
                try:
                    self.process.wait(timeout=2.0)
                except Exception:
                    pass
        for pipe in (self.process.stdout, self.process.stderr, self.process.stdin):
            try:
                if pipe:
                    pipe.close()
            except Exception:
                pass
        return int(self.process.returncode or 0)

    def __enter__(self) -> "CliProcess":
        return self.start()

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.close()
        return False

    # -- io --------------------------------------------------------------------

    def _effective_timeout(self) -> float:
        limit = self.timeout
        if self.budget is not None:
            self.budget.check("cli command")
            limit = min(limit, self.budget.timeout(limit))
        return max(0.5, limit)

    def send(self, line: str, expect_reply: bool = True) -> Dict[str, Any]:
        if self.process is None:
            raise HarnessError("CliProcess is not started")
        if self.process.poll() is not None:
            raise ReplyError("the cli exited (%s) before answering %r, stderr: %s" % (self.returncode, line, self.stderr_text()))
        self.sent.append(line)
        self.process.stdin.write(line.rstrip("\n") + "\n")
        self.process.stdin.flush()
        if not expect_reply:
            return {}
        timeout = self._effective_timeout()
        try:
            raw = self._queue.get(timeout=timeout)
        except Exception:
            raise ReplyError(
                "no reply to %r within %.1fs, stderr: %s" % (line, timeout, self.stderr_text() or "<empty>")
            )
        if raw is None:
            raise ReplyError("stdout closed while waiting for %r, stderr: %s" % (line, self.stderr_text()))
        reply = strict_reply_loads(raw)
        self._validate(reply, line)
        self.exchanges.append((line, raw))
        self.replies.append(reply)
        return reply

    def send_many(self, lines: Sequence[str]) -> List[Dict[str, Any]]:
        return [self.send(line) for line in lines]

    @staticmethod
    def _validate(reply: Dict[str, Any], line: str) -> None:
        for key in ("ok", "cmd", "data", "ms", "err"):
            if key not in reply:
                raise ReplyError("reply to %r is missing envelope key %r: %r" % (line, key, reply))
        if not isinstance(reply["ok"], bool):
            raise ReplyError("reply to %r has a non boolean ok" % line)
        if not isinstance(reply["data"], dict):
            raise ReplyError("reply to %r has a non object data" % line)
        if not isinstance(reply["err"], str):
            raise ReplyError("reply to %r has a non string err" % line)
        if reply["ok"] == bool(reply["err"]):
            raise ReplyError("reply to %r is inconsistent: ok=%s err=%r" % (line, reply["ok"], reply["err"]))
        for ch in json.dumps(reply, ensure_ascii=False):
            if ord(ch) > 127:
                raise ReplyError("reply to %r is not pure ASCII" % line)

    def stderr_text(self) -> str:
        return "\n".join(self._stderr_lines[-20:])

    @property
    def returncode(self) -> Optional[int]:
        return None if self.process is None else self.process.returncode

    @property
    def commands(self) -> List[str]:
        return list(self.sent)

    @property
    def errors(self) -> List[Dict[str, Any]]:
        return [reply for reply in self.replies if not reply["ok"]]


class _PipeReader(threading.Thread):
    """Drains a pipe line by line so a hung child is a timeout, not a deadlock."""

    def __init__(self, stream, queue_obj, collect: Optional[List[str]] = None) -> None:
        super(_PipeReader, self).__init__(daemon=True)
        self.stream = stream
        self.queue = queue_obj
        self.collect = collect

    def run(self) -> None:
        if self.stream is None:
            return
        try:
            for line in self.stream:
                if self.collect is not None:
                    self.collect.append(line.rstrip("\n"))
                if self.queue is not None:
                    self.queue.put(line.rstrip("\n"))
        except Exception:
            pass
        finally:
            if self.queue is not None:
                self.queue.put(None)


def run_cli(
    lines: Sequence[str],
    args: Optional[Sequence[str]] = None,
    budget: Optional[Budget] = None,
    timeout: float = DEFAULT_COMMAND_TIMEOUT_S,
) -> Tuple[List[Dict[str, Any]], int, str]:
    """One short lived process for a batch of commands."""
    with CliProcess(args=args, budget=budget, timeout=timeout) as proc:
        replies = proc.send_many(lines)
        code = proc.close()
        return replies, code, proc.stderr_text()


def run_python_code(
    code: str,
    budget: Optional[Budget] = None,
    timeout: float = 30.0,
    env: Optional[Dict[str, str]] = None,
) -> subprocess.CompletedProcess:
    """Run ``python -c code`` in a clean child with the worktree importable."""
    return _spawn([python_exe(), "-c", code], budget, timeout, env)


def run_script(
    path: str,
    argv: Optional[Sequence[str]] = None,
    budget: Optional[Budget] = None,
    timeout: float = 45.0,
    env: Optional[Dict[str, str]] = None,
) -> subprocess.CompletedProcess:
    """Run ``python <script> argv`` as a child process."""
    return _spawn([python_exe(), path] + list(argv or []), budget, timeout, env)


def _spawn(
    command: Sequence[str],
    budget: Optional[Budget],
    timeout: float,
    env: Optional[Dict[str, str]] = None,
) -> subprocess.CompletedProcess:
    limit = timeout if budget is None else budget.timeout(timeout)
    return subprocess.run(
        list(command),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=limit,
        cwd=REPO_ROOT,
        env=child_env(env),
    )


def loads(text: str) -> Dict[str, Any]:
    return json.loads(text)


# -----------------------------------------------------------------------------
# suite discovery and execution
# -----------------------------------------------------------------------------


TEST_FILES = (
    "test_cli_end_to_end.py",
    "test_format_synthetic.py",
    "test_static_checks.py",
)


def module_name(path: str) -> str:
    return "atreeviewer_tests_" + os.path.splitext(os.path.basename(path))[0]


def load_test_module(path: str):
    spec = importlib.util.spec_from_file_location(module_name(path), path)
    if spec is None or spec.loader is None:
        raise HarnessError("cannot import test module %s" % path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name(path)] = module
    spec.loader.exec_module(module)
    return module


def discover(preferred: Optional[Sequence[str]] = None) -> List[Tuple[str, Any]]:
    """Return (suite name, unittest.TestSuite) pairs in execution order."""
    wanted = list(preferred or [])
    files = [name for name in TEST_FILES if os.path.isfile(os.path.join(HERE, name))]
    for entry in sorted(os.listdir(HERE)):
        if entry.startswith("test_") and entry.endswith(".py") and entry not in files:
            files.append(entry)
    if wanted:
        selected = []
        for name in files:
            stem = os.path.splitext(name)[0]
            if any(stem == w or stem.endswith("_" + w) or w in stem for w in wanted):
                selected.append(name)
        files = selected
    suites: List[Tuple[str, Any]] = []
    for name in files:
        path = os.path.join(HERE, name)
        module = load_test_module(path)
        suite = unittest.defaultTestLoader.loadTestsFromModule(module)
        if suite.countTestCases():
            suites.append((os.path.splitext(name)[0], suite))
    return suites


class SuiteResult(object):
    def __init__(self, name: str) -> None:
        self.name = name
        self.rows: List[List[Any]] = []
        self.passed = 0
        self.failed = 0
        self.errored = 0
        self.skipped = 0
        self.elapsed = 0.0
        self.notes: List[str] = []
        #: Names of the process settings this suite had changed when it finished.  The harness
        #: puts them back (see :func:`run_suite`), so a leak cannot turn a later suite red, but
        #: it is printed rather than swallowed: a suite that edits the environment of a process it
        #: shares with forty other suites is a suite that will be debugged at 3 a.m. by someone
        #: else, and the only trace should not be a failing assertion in an unrelated file.
        self.leaks: List[str] = []

    @property
    def ok(self) -> bool:
        return self.failed == 0 and self.errored == 0


def process_state():
    # type: () -> Tuple[Dict[str, str], str]
    """What one suite is allowed to leave changed: nothing it can reach from inside a test."""
    return dict(os.environ), _safe_cwd()


def restore_process_state(state):
    # type: (Tuple[Dict[str, str], str]) -> List[str]
    """Undo a suite's process-wide edits and name them.

    Diffed rather than wholesale reassigned, because ``os.environ`` is a live object the rest of
    the process holds a reference to: clearing and refilling it runs an unsetenv for every
    variable that a *child* helper had legitimately added, and it is slower than the few names
    that ever differ.  A suite that genuinely wants the next suite to see a setting is a suite
    that must say so out loud, and no suite in this tree does.
    """
    env, cwd = state
    leaked = sorted(
        [name for name in os.environ if name not in env]
        + [name for name, value in env.items() if os.environ.get(name) != value]
    )
    for name in [str(n) for n in list(os.environ) if n not in env]:
        os.environ.pop(name, None)
    for name, value in env.items():
        if os.environ.get(name) != value:
            os.environ[name] = value
    if _safe_cwd() != cwd:
        leaked.append("<cwd>")
        try:
            os.chdir(cwd)
        except OSError:
            pass
    return leaked


def _safe_cwd():
    # type: () -> str
    """The working directory, or "" when it has been deleted under us."""
    try:
        return os.getcwd()
    except OSError:
        return ""


class _TimedResult(unittest.TextTestResult):
    """unittest result that records one row per test with its own duration."""

    def __init__(self, *args, **kwargs) -> None:
        super(_TimedResult, self).__init__(*args, **kwargs)
        self.rows: List[List[Any]] = []
        self._marks: Dict[str, float] = {}

    def startTest(self, test) -> None:  # noqa: N802 - unittest API
        self._marks[str(test)] = time.perf_counter()
        super(_TimedResult, self).startTest(test)

    def _record(self, test, status: str, note: str) -> None:
        started = self._marks.pop(str(test), time.perf_counter())
        ms = (time.perf_counter() - started) * 1000.0
        self.rows.append([_test_name(test), status, round(ms, 1), note])

    def addSuccess(self, test) -> None:  # noqa: N802
        super(_TimedResult, self).addSuccess(test)
        self._record(test, "PASS", "")

    def addFailure(self, test, err) -> None:  # noqa: N802
        super(_TimedResult, self).addFailure(test, err)
        self._record(test, "FAIL", _tail_line(err))

    def addError(self, test, err) -> None:  # noqa: N802
        super(_TimedResult, self).addError(test, err)
        self._record(test, "ERROR", _tail_line(err))

    def addSkip(self, test, reason) -> None:  # noqa: N802
        super(_TimedResult, self).addSkip(test, reason)
        self._record(test, "SKIP", str(reason))

    def addExpectedFailure(self, test, err) -> None:  # noqa: N802
        super(_TimedResult, self).addExpectedFailure(test, err)
        self._record(test, "PASS", "expected failure")

    def addUnexpectedSuccess(self, test) -> None:  # noqa: N802
        super(_TimedResult, self).addUnexpectedSuccess(test)
        self._record(test, "FAIL", "unexpected success")


def _test_name(test) -> str:
    dotted = str(getattr(test, "id", lambda: str(test))())
    parts = dotted.split(".")
    if len(parts) >= 2:
        return ".".join(parts[-2:])
    return dotted


def _tail_line(err) -> str:
    """Last useful line of an exception info tuple, for one line reporting."""
    try:
        text = "".join(traceback.format_exception(*err))
    except Exception:
        text = str(err)
    lines = [line.rstrip() for line in text.strip().splitlines() if line.strip()]
    if not lines:
        return ""
    for line in reversed(lines):
        if line.startswith(("AssertionError", "HarnessError", "ReplyError", "BudgetExceeded", "SkipTest", "Exception", "Error")):
            return line[:200]
    return lines[-1][:200]


def _tb_last_line(text: str) -> str:
    lines = [line.rstrip() for line in str(text).strip().splitlines() if line.strip()]
    return lines[-1][:200] if lines else ""


class _Collector(unittest.TextTestRunner):
    resultclass = _TimedResult

    def __init__(self, **kwargs) -> None:
        kwargs.setdefault("verbosity", 0)
        if kwargs.get("stream") is None:
            kwargs["stream"] = _NullStream()
        super(_Collector, self).__init__(**kwargs)


class _NullStream(object):
    """Minimal stream so unittest writes nothing and we keep no file handle."""

    encoding = "utf-8"

    def write(self, text: str) -> int:
        return len(text)

    def flush(self) -> None:
        return None


def run_suite(name: str, suite, budget: Optional[Budget] = None) -> SuiteResult:
    outcome = SuiteResult(name)
    started = time.perf_counter()
    #: Suites share one process, so a suite's environment is every later suite's environment.
    #: ``tools/window_frame_time.py`` advertised ``<worktree>/assets`` on import (``assets/`` is
    #: gitignored, so that path is a dead directory); loaded by
    #: ``tests.test_advrender_viewport_pump``, it made two ``tests.test_core_format`` asset cases
    #: fail in the delivered run and pass alone.  Restoring here is the harness's own guarantee --
    #: the tool was fixed too, but the next offender must cost one printed line, not a red tier.
    state = process_state()
    try:
        result = _Collector().run(suite)
    finally:
        outcome.leaks = restore_process_state(state)
    outcome.elapsed = (time.perf_counter() - started) * 1000.0
    outcome.rows = list(result.rows)
    outcome.failed = len(result.failures)
    outcome.errored = len(result.errors)
    outcome.skipped = len(result.skipped)
    outcome.passed = max(0, result.testsRun - outcome.failed - outcome.errored - outcome.skipped)
    for test, text in list(result.failures) + list(result.errors):
        outcome.notes.append("%s: %s" % (_test_name(test), _tb_last_line(text)))
    if budget is not None:
        budget.check("suite %s" % name)
    return outcome


def run_suites(
    suites: Sequence[Tuple[str, Any]],
    budget: Budget,
    stream=sys.stdout,
) -> Tuple[List[SuiteResult], bool]:
    """Run each suite, stopping the work but not the report when out of time."""
    results: List[SuiteResult] = []
    ok = True
    for name, suite in suites:
        if budget.exceeded():
            stranded = SuiteResult(name)
            stranded.rows = [["<suite not run>", "SKIP", 0.0, "budget exhausted"]]
            stranded.notes.append("suite %s did not run, the time budget was already spent" % name)
            results.append(stranded)
            ok = False
            continue
        outcome = run_suite(name, suite, budget)
        results.append(outcome)
        ok = ok and outcome.ok
        stream.write(
            "  suite %-26s %7.0f ms   %d pass  %d fail  %d error  %d skip\n"
            % (name, outcome.elapsed, outcome.passed, outcome.failed, outcome.errored, outcome.skipped)
        )
        for note in outcome.notes:
            stream.write("      %s\n" % note)
    return results, ok


def table(rows: Sequence[Sequence[Any]], headers: Sequence[str], stream=sys.stdout) -> None:
    text_rows = [[str(cell) for cell in row] for row in rows]
    widths = [len(header) for header in headers]
    for row in text_rows:
        for index, cell in enumerate(row):
            if index < len(widths):
                widths[index] = max(widths[index], len(cell))
    stream.write("  ".join(header.ljust(widths[index]) for index, header in enumerate(headers)) + "\n")
    stream.write("  ".join("-" * width for width in widths) + "\n")
    for row in text_rows:
        cells = []
        for index, cell in enumerate(row):
            width = widths[index] if index < len(widths) else len(cell)
            cells.append(cell.ljust(width))
        stream.write("  ".join(cells) + "\n")


def summary_rows(results: Sequence[SuiteResult]) -> List[List[Any]]:
    rows: List[List[Any]] = []
    for outcome in results:
        for row in outcome.rows:
            item = list(row)
            item.insert(0, outcome.name)
            rows.append(item)
    return rows


def count_statuses(rows: Sequence[Sequence[Any]]) -> Dict[str, int]:
    counts = {"PASS": 0, "FAIL": 0, "ERROR": 0, "SKIP": 0}
    for row in rows:
        counts[str(row[2])] = counts.get(str(row[2]), 0) + 1
    return counts
