"""Single entry point for the whole ATreeViewer self test (owner dev4, contract section 7).

Run it from the worktree root::

    python tests/selftest.py              # synthetic assets, asset D, every CLI command
    python tests/selftest.py --full       # also decode assets A, B and C, guard 120 s
    python tests/selftest.py --suite cli  # only the test_cli_end_to_end suite
    python tests/selftest.py --budget 90  # raise the wall clock guard
    python tests/selftest.py --list       # show what would run, run nothing
    python tests/selftest.py --quiet      # per suite summary only, no per item table
    python tests/selftest.py --assets-check  # only the shipped asset verdict

The default time budget is 50 seconds (contract section 10.8), measured from the first
step to the last. Exceeding it is a failure, not a warning. --full is a wider case set
than the delivered run, so its guard is 120 seconds unless --budget names another, and a
run that stops at its budget measured a prefix of its tier rather than the tier, so it is
never recorded in the tier ledger. The exit codes are:

    0  clean run, and the shipped asset evidence was actually read
    1  at least one item failed or errored
    2  the harness, or the command line itself, broke
    3  the wall clock budget was exceeded
    4  the shipped assets are missing, or an item that reads one was skipped

That last one is deliberate: a run that never opened a real asset proves far less than a
run that did, so it may not report green. Check out assets/yoshino_cherry_01 to fix it,
or pass --quick (equivalently ATREEVIEWER_SKIP_ASSETS=1) to state that you know the
shipped asset evidence is not part of this run.

The default suite runs on the real reader, the real wgpu device and the real Qt
widgets: an unavailable driver or adapter is a failure, never a skip, and the frames
are measured pixel by pixel. Pass --quick to leave the shipped assets out of it.

The default run is the delivered number: the summary prints the measured wall clock of
each tier it has recorded, names the cases the default tier does not measure and says
what --full adds over it. Those seconds come from cache/selftest/tier_ledger.json, which
every unfiltered run rewrites; a case with no recorded measurement prints as unmeasured
rather than as a friendly zero (contract 9.5).

Every one of those seconds arrives with the machine condition that produced it (contract
10.30). Before the suites start, the run times a fixed train of identical bounded workloads
and reports the slowest burst against the median: a CPU speed scales both the same way and
cancels out of the ratio, so the number describes scheduling irregularity rather than which
machine ran. It is stored in the ledger beside ``total_s`` and printed on every tier line.
The witness explains a measurement and never changes one -- the 50 s guard, the exit codes
and the case bodies are untouched -- and a run that could not measure one records no tier,
because a missing witness silently read as 1.0 would be a claim that the machine was quiet.

Nothing here imports pytest (contract section 7 forbids it), nothing writes outside
this worktree and every line of this file is ASCII.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import threading
import time
import traceback
from typing import Any, Dict, List, Optional, Sequence, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FIXTURES = os.path.join(HERE, "fixtures")
for _entry in (ROOT, HERE, FIXTURES):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import harness  # noqa: E402

#: The Qt platform a tier runs on is the runner's decision, not the shell's.  Every UI suite
#: opens real widgets and asks them for geometry, and each of them only *defaults* the platform
#: to ``offscreen`` with ``os.environ.setdefault`` -- so one ``export QT_QPA_PLATFORM=windows``
#: in the environment turns a test run into dozens of top-level windows mapped on the primary
#: screen, which is exactly what contract 10.114 forbids.  A suite that genuinely needs the
#: native plugin says so itself (``tools/arp_ui_shot.py`` sets the variable before it imports
#: Qt); nothing needs it for a tier.  ``ATREEVIEWER_WINDOWED_QT=1`` restores the old behaviour
#: for the rare interactive session that wants to watch the windows appear.
if os.environ.get("ATREEVIEWER_WINDOWED_QT") != "1":
    os.environ["QT_QPA_PLATFORM"] = "offscreen"

EXIT_OK = 0
EXIT_FAILURES = 1
EXIT_HARNESS = 2
EXIT_BUDGET = 3
EXIT_ASSETS = 4

#: The item row a suite gets when the guard stopped the run before its first case, and the status
#: that row carries. The status is deliberately not spelled ``SKIP``: a placeholder counted as a
#: case would turn the skip number into a number no test ever produced, which is the same class of
#: claim as a ``0 fail`` headline that hides a failure the same log printed earlier. Nothing that
#: decides a tier reads this status -- ``harness.count_blocked``, ``tier_report`` and the record all
#: key on ``SKIP`` -- and a truncated run is refused a record before any of them can disagree.
UNRUN_ROW = "<suite not run>"
UNRUN_STATUS = "UNRUN"

#: Contract 10.8 budgets the delivered (default) tier at 50 s of a 60 s hard cap. The
#: full tier runs strictly more cases (assets A, B and C plus the select all eviction
#: pressure), so it gets its own guard instead of failing a budget it was never given.
#: ``--budget`` overrides either number.
FULL_BUDGET_S = 120.0

#: The shipped tiers the default acceptance path is built on.
ASSET_TIERS = ("A", "B", "C", "D")

#: Skip notes that mean "a shipped asset was missing, or reading it was turned off".
#: Deliberately narrower than any skip: the --full tier breadth note ("only asset D is
#: loaded by default") narrows this run on purpose and must stay green.
ASSET_BLOCKED_NOTES = (
    "in this checkout",
    "is not under",
    "are not read",
    "not checked out",
    "no asset",
)

#: Where the shipped asset evidence actually lives, so a run that loses it can be told
#: what it lost. Kept as prose because the gate itself is decided by the two signals in
#: asset_verdict, not by this list.
ASSET_ASSERTION_SITES: Tuple[Tuple[str, str], ...] = (
    ("test_cli_end_to_end.FallbackParityTest", "fallback reader parity on a real container"),
    ("test_cli_end_to_end.GuiLinkageTest", "offscreen window over asset D, plus its 1024 px frame"),
    ("test_cli_end_to_end.RealAssetTest", "channel availability, drawn nodes, stored order, pixels"),
    ("test_render_debug.RealAssetOverlayTest", "debug layers drawn on the reference tree"),
    ("test_cli_vram_pressure.TightBudgetPressureTest", "geometry cache bound in force on tier D"),
    ("test_cli_vram_pressure.FullSelectionPressureTest", "every node of tier A under the shipped budget (--full tier)"),
    ("test_cli_end_to_end.TierSweepTest", "all four tiers loaded, counted and framed through the CLI (--full tier)"),
)

#: The acceptance demo. {asset} and {png} are substituted at run time.  Ruling 10.42 keeps
#: the frame empty until someone writes it, so the demo asks for node 0 by name: a ``select``
#: alone would leave the two pixel frames below blank, and a blank frame is not the evidence
#: this step exists to give.
DEMO_LINES: Tuple[str, ...] = (
    "load {asset}",
    "select 0",
    "node draw 0",
    "representations 0",
    "pick",
    "channel vertex_normal",
    "render 64 64 {png}",
    "stats",
)

#: Appended to the same child process so the demo also proves what it drew: a second
#: channel has to recolour the geometry, not just answer ok. The material channel is
#: only offered once a base colour map is bound (a resource with no map has no albedo
#: to show), so the demo binds one, draws, and releases it again.
DEMO_PIXEL_LINES: Tuple[str, ...] = (
    "render 64 64 {png_normal}",
    "material 0 map bc {map}",
    "channel base_color",
    "render 64 64 {png_base}",
    "material 0 clear_map bc",
)

#: The first frame of a fresh child pays real device initialisation: 1.15 s measured for
#: the first ``render`` of a new process and 2-85 ms for every frame after it, which is
#: the same split ``tests/test_cli_empty_session.py`` reports for its own child.  The demo
#: child therefore waits on its own clock instead of the tier's remaining seconds: a
#: per line timeout squeezed by what the tier has left turns a slow run into a false
#: ``no reply to 'render 64 64 ...'`` failure, and requirement 8.2 forbids reporting a
#: result that was never measured.  The private budget still bounds the session.
DEMO_CHILD_BUDGET_S = 20.0
DEMO_LINE_TIMEOUT_S = 8.0

#: Members this checkout's default path actually uses. Every row probes the exact
#: attribute name, so a change in a sibling module shows up here as a state that is
#: not PRESENT rather than as a guessed word in a note. Dotted member names walk one
#: level deeper, which is how a method on a class is checked.
SUBSYSTEMS: Tuple[Tuple[str, str, Tuple[str, ...], str, str], ...] = (
    (
        "resource loader",
        "atreeviewer.core.resource",
        ("AtreeResource", "AtreeResource.load", "AtreeResource.geometry", "AtreeResource.representations"),
        "dev1",
        "load, describe and render read the asset through this class",
    ),
    (
        "container reader",
        "atreeviewer.core.container",
        ("read_container", "ContainerHeader"),
        "dev1",
        "header, array table and lz4 frame",
    ),
    (
        "camera",
        "atreeviewer.core.camera",
        ("OrbitCamera", "OrbitCamera.view_matrix", "OrbitCamera.fit"),
        "dev1",
        "camera_state composes target, distance, yaw, pitch and up from it",
    ),
    (
        "materials",
        "atreeviewer.core.materials",
        ("MaterialTable", "MaterialTable.set_map", "MAP_BASE_COLOR", "MAP_NORMAL", "DEFAULT_ALPHA_CLIP"),
        "dev1",
        "the material verb edits this table and the bind groups read it",
    ),
    (
        "channel provider",
        "atreeviewer.render.channels",
        ("available_channels", "DEBUG_LAYER_NAMES", "VOXEL_BACKEND_NAMES", "COLOR_MODES"),
        "dev2",
        "channel, vertex_color and debug ask this module what the asset can show",
    ),
    (
        "camera utilities",
        "atreeviewer.render.camera_util",
        ("perspective", "fit_view", "look_at"),
        "dev2",
        "the view and projection matrices handed to the renderer come from here",
    ),
    (
        "device",
        "atreeviewer.render.device",
        ("get_device", "describe"),
        "dev2",
        "the process wide adapter, device and queue singleton",
    ),
    (
        "geometry",
        "atreeviewer.render.geometry",
        ("RenderItem", "GeometryCache", "build_vertex_block"),
        "dev2",
        "vertex and index buffers the CLI uploads",
    ),
    (
        "gpu renderer",
        "atreeviewer.render.renderer",
        ("ViewerRenderer", "ViewerRenderer.set_items", "ViewerRenderer.read_pixels"),
        "dev2",
        "the default render path, pixels come back through read_pixels",
    ),
    (
        "offscreen png",
        "atreeviewer.render.offscreen",
        ("save_png",),
        "dev2",
        "render <w> <h> <png> writes through this module",
    ),
    (
        "viewer facade",
        "atreeviewer.ui.facade",
        ("ViewerFacade",),
        "dev3",
        "HeadlessController is required to satisfy this interface",
    ),
    (
        "gui",
        "atreeviewer.ui.main_window",
        ("MainWindow",),
        "dev3",
        "the offscreen smoke test drives this window with the headless controller",
    ),
    (
        "cli facade",
        "atreeviewer.cli.controller",
        ("HeadlessController",),
        "dev4",
        "the one controller the REPL and the GUI share",
    ),
    (
        "cli protocol",
        "atreeviewer.cli.protocol",
        ("COMMANDS", "DEBUG_LAYERS", "VOXEL_BACKENDS", "COLOR_MODES", "CHANNELS"),
        "dev4",
        "the grammar the README documents",
    ),
)

#: Contract members the CLI is ready to use but a sibling module does not expose
#: yet. The table is probed live: a row flips to RESOLVED the moment the member
#: lands, and the matching BLOCKED skip in tests/test_cli_end_to_end.py turns into a
#: real assertion. Nothing here is a failure, and nothing here is a hardcoded claim.
PENDING_CAPABILITIES: Tuple[Tuple[str, str, Tuple[str, ...], str, str], ...] = (
    (
        "node and representation summaries",
        "atreeviewer.core.resource",
        ("AtreeResource.node_summary", "AtreeResource.representation_summary", "AtreeResource.default_representation"),
        "dev1",
        "9.5",
    ),
    (
        "per material double sided flag",
        "atreeviewer.core.materials",
        ("MaterialTable.set_double_sided",),
        "dev1",
        "9.5",
    ),
    (
        "representation lod_error",
        "atreeviewer.core.model",
        ("RepresentationId.lod_error",),
        "dev1",
        "9.5",
    ),
    (
        "six debug layer names",
        "atreeviewer.render.channels",
        ("len(DEBUG_LAYER_NAMES)==6",),
        "dev2",
        "9.2",
    ),
    (
        "renderer debug overlay",
        "atreeviewer.render.renderer",
        ("ViewerRenderer.set_debug_layers",),
        "dev2",
        "9.2",
    ),
    (
        "compute voxel backend",
        "atreeviewer.render.renderer",
        ("ViewerRenderer.set_voxel_backend",),
        "dev2",
        "9.2",
    ),
    (
        "render target attach",
        "atreeviewer.render.renderer",
        ("ViewerRenderer.attach_target", "ViewerRenderer.detach_target"),
        "dev2",
        "9.2",
    ),
    (
        "gui application shell",
        "atreeviewer.app",
        ("main",),
        "dev3",
        "9.6",
    ),
)


# -----------------------------------------------------------------------------
# command line
# -----------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="selftest",
        description="ATreeViewer self test: format, generator, CLI and packaging checks in one run.",
    )
    parser.add_argument(
        "--suite",
        action="append",
        default=[],
        metavar="NAME",
        help="only run suites whose module name contains NAME (repeatable)",
    )
    parser.add_argument(
        "--budget",
        type=float,
        default=None,
        help="wall clock limit in seconds (default 50 for the delivered default and quick "
        "tiers, %.0f for --full, which is a wider case set and not the delivered number)"
        % FULL_BUDGET_S,
    )
    parser.add_argument("--full", action="store_true", help="also decode assets A, B and C and run the cases the delivered default tier leaves out")
    parser.add_argument("--quick", action="store_true", help="skip the shipped assets entirely")
    parser.add_argument("--refresh", action="store_true", help="rewrite the synthetic assets instead of reusing them")
    parser.add_argument("--no-demo", dest="demo", action="store_false", help="skip the end to end JSON demo step")
    parser.add_argument("--quiet", action="store_true", help="do not print the per item timing table")
    parser.add_argument("--list", action="store_true", dest="list_only", help="list suites and exit")
    parser.add_argument(
        "--assets-check",
        action="store_true",
        dest="assets_check",
        help="print only the shipped asset verdict and return its exit code (4 when it blocks a green run)",
    )
    parser.add_argument("--json", metavar="PATH", help="also write a machine readable summary to PATH")
    parser.set_defaults(demo=True)
    return parser


# -----------------------------------------------------------------------------
# reporting helpers
# -----------------------------------------------------------------------------


def asset_verdict(item_rows: Sequence[Sequence[Any]], opted_out: bool = False) -> Dict[str, Any]:
    """Whether this run may claim green on shipped asset evidence.

    Two independent signals, both read here rather than remembered: whether the four
    shipped tiers are on disk, and whether any item of this very run was skipped because
    an asset was absent or reading it was turned off. ``--quick`` is the only way to say
    "knowingly", and it is reported as such instead of silently passing.
    """
    try:
        directory = harness.assets_dir().replace("\\", "/")
    except Exception as exc:  # pragma: no cover - only on a broken checkout
        directory = "not found (%s)" % exc
    present = [name for name in ASSET_TIERS if harness.has_asset(name)]
    missing = [name for name in ASSET_TIERS if name not in present]
    blocked: List[List[str]] = []
    for row in item_rows:
        if row[2] != "SKIP":
            continue
        note = str(row[4] or "")
        if any(marker in note for marker in ASSET_BLOCKED_NOTES):
            blocked.append([str(row[0]), str(row[1]), note[:140]])
    return {
        "dir": directory,
        "present": present,
        "missing": missing,
        "blocked": blocked,
        "opted_out": bool(opted_out),
        "blocks_green": bool(not opted_out and (missing or blocked)),
    }


def asset_report(verdict: Dict[str, Any], stream) -> None:
    """Print what the shipped asset evidence says about this run, and what to do about it."""
    if verdict["blocks_green"]:
        stream.write("\n  NOT GREEN: no shipped asset evidence in this run (exit code %d)\n" % EXIT_ASSETS)
    elif verdict["opted_out"]:
        stream.write("\n  shipped assets knowingly excluded (--quick), this run is not real asset evidence\n")
    else:
        stream.write("\n  shipped asset evidence: tiers %s read from %s\n" % (",".join(verdict["present"]), verdict["dir"]))
    if verdict["missing"]:
        stream.write("    missing tiers  %s (looked in %s)\n" % (",".join(verdict["missing"]), verdict["dir"]))
    if verdict["blocked"]:
        stream.write("    items that wanted a shipped asset (%d)\n" % len(verdict["blocked"]))
        harness.table(verdict["blocked"], ["suite", "item", "why"], stream)
    if verdict["blocks_green"]:
        stream.write(
            "    to get a green run: check out assets/yoshino_cherry_01 (or point ATREEVIEWER_ASSETS at it), "
            "or pass --quick to state that this run knowingly has no real asset evidence\n"
        )


#: Measured per tier seconds, kept between runs so the summary can print exactly which
#: cases the delivered default run leaves out and what each of them costs. ``cache/`` is
#: scratch, so on a fresh checkout the case names still come from this run's own skip
#: notes and the seconds print as ``unmeasured``: contract 9.5 forbids a friendly zero
#: where nothing was measured, and requirement 8.2 forbids a green that was not run.
TIER_LEDGER = os.path.join(ROOT, "cache", "selftest", "tier_ledger.json")
TIER_ORDER = ("quick", "default", "full")

#: The tier each report compares against, and the heading it prints. A case is counted
#: as "left out by this tier" only when the other tier really measures it, which is read
#: from the ledger rather than guessed from the wording of a skip note.
TIER_OTHER = {"quick": "default", "default": "full", "full": "default"}
TIER_LABELS = {
    "quick": "cases --quick does not measure (the shipped asset tier)",
    "default": "cases the delivered default run does not measure",
    "full": "cases --full does not measure",
}
#: The pair whose measured distance the summary prints, as (baseline, wider tier).
TIER_PAIRS = {"quick": ("quick", "default"), "default": ("default", "full"), "full": ("default", "full")}


def tier_name(args) -> str:
    """The tier this run belongs to, read the way the suites read it."""
    if args.quick or os.environ.get("ATREEVIEWER_SKIP_ASSETS", "") == "1":
        return "quick"
    if args.full or os.environ.get("ATREEVIEWER_FULL", "") == "1":
        return "full"
    return "default"


def load_ledger() -> Dict[str, Any]:
    try:
        with open(TIER_LEDGER, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (IOError, OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def record_tier(
    ledger: Dict[str, Any],
    tier: str,
    total_s: float,
    rows: Sequence[Sequence[Any]],
    stream,
    witness: Optional[Dict[str, Any]] = None,
    witness_end: Optional[Dict[str, Any]] = None,
    budget_s: Optional[float] = None,
) -> bool:
    """Store the measured cases of this run; a failed write is said, never hidden.

    Contract 10.30: a tier second without the condition it was measured under is not a number
    anybody can compare, so a run that carries no load witness is **refused** -- the tier entry
    is not written and the refusal is printed.  Contract 10.31 made that a pair: the record needs
    the sample taken before the first case and the sample taken when the run ended (on the guard
    trip path, when the guard stopped it).  Neither side is ever defaulted to a clean 1.0, because
    that would turn a missing measurement into a claim that the machine was quiet.
    """
    absent = []
    if not isinstance(witness, dict):
        absent.append("start")
    if not isinstance(witness_end, dict):
        absent.append("end")
    if absent:
        if len(absent) == 2:
            clause = "no load witness at the start of the run and none when the run ended"
        elif absent[0] == "start":
            clause = "no load witness at the start of the run"
        else:
            clause = "no load witness when the run ended"
        stream.write(
            "\n  tiers: %s not recorded, this run measured %s, so its %.2fs has no stated condition\n"
            % (tier, clause, float(total_s))
        )
        stream.write(
            "    harness.load_witness() returned nothing for the %s sample; the guard and the exit code are unchanged\n"
            % " and ".join(absent)
        )
        return False
    ledger[tier] = {
        "total_s": round(float(total_s), 2),
        "when": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "python": ".".join(str(piece) for piece in sys.version_info[:3]),
        "budget_s": round(float(budget_s), 2) if budget_s else None,
        "witness": witness,
        "witness_end": witness_end,
        "cases": {
            "%s.%s" % (row[0], row[1]): {"ms": round(float(row[3]), 1), "status": str(row[2])}
            for row in rows
            if str(row[2]) != "SKIP"
        },
    }
    try:
        directory = os.path.dirname(TIER_LEDGER)
        if directory and not os.path.isdir(directory):
            os.makedirs(directory)
        with open(TIER_LEDGER, "w", encoding="utf-8") as handle:
            json.dump(ledger, handle, indent=1, sort_keys=True, ensure_ascii=True)
    except (IOError, OSError) as exc:
        stream.write("  tier ledger not written (%s: %s)\n" % (type(exc).__name__, exc))
    return True


def _tier_gap(ledger: Dict[str, Any], base: str, wider: str):
    """(only in wider, only in base, wider's seconds for them, wall clock difference)."""
    left = ledger.get(base)
    right = ledger.get(wider)
    if not isinstance(left, dict) or not isinstance(right, dict):
        return None
    left_cases = left.get("cases", {})
    right_cases = right.get("cases", {})
    added = sorted(set(right_cases) - set(left_cases))
    lost = sorted(set(left_cases) - set(right_cases))
    seconds = sum(float(right_cases[case]["ms"]) for case in added) / 1000.0
    wall = float(right.get("total_s", 0.0)) - float(left.get("total_s", 0.0))
    return added, lost, seconds, wall


def witness_note(entry: Dict[str, Any]) -> str:
    """The clause every tier line ends with: the machine conditions its seconds came from.

    Contract 10.31 put an end sample beside the start sample, so a tier line states both and
    says which way the machine moved while the run was going.  An entry from before that ruling
    has only the start reading and says the end one is unmeasured; neither side is ever filled
    in with a quiet 1.0.
    """
    witness = entry.get("witness")
    if not isinstance(witness, dict):
        return ", load witness not recorded with this run (it predates contract 10.30)"
    band = float(witness.get("quiet_stall", 0.0))
    start = float(witness.get("stall", 0.0))
    end = entry.get("witness_end")
    if not isinstance(end, dict):
        return (
            ", load witness %.2fx stall at the start (%s of %.2f, %d bursts, median %.3f ms), "
            "end sample unmeasured (it predates contract 10.31)"
            % (
                start,
                "inside the quiet band" if witness.get("quiet") else "above the quiet band, a loaded machine",
                band,
                int(witness.get("bursts", 0)),
                float(witness.get("median_ms", 0.0)),
            )
        )
    if witness.get("quiet") and end.get("quiet"):
        side = "the machine stayed inside the band"
    elif witness.get("quiet"):
        side = "the machine got busier while it ran"
    elif end.get("quiet"):
        side = "the machine got quieter while it ran"
    else:
        side = "both readings describe a loaded machine"
    return (
        ", load witness %.2fx stall at the start and %.2fx when the run ended (band %.2f: %s), "
        "%d/%d bursts, median %.3f/%.3f ms"
        % (
            start,
            float(end.get("stall", 0.0)),
            band,
            side,
            int(witness.get("bursts", 0)),
            int(end.get("bursts", 0)),
            float(witness.get("median_ms", 0.0)),
            float(end.get("median_ms", 0.0)),
        )
    )


def guard_note(entry: Dict[str, Any], tier: str) -> str:
    """Name it when a recorded run finished under a guard other than its tier default."""
    recorded = entry.get("budget_s")
    if recorded is None:
        return ""
    natural = FULL_BUDGET_S if tier == "full" else harness.DEFAULT_BUDGET_S
    measured = float(recorded)
    if abs(measured - natural) < 0.01:
        return ""
    #: A record taken before contract 10.8 moved the guard sits below the current number.
    #: Calling that "raised" would report the re-cut as someone buying time, so the
    #: direction is stated from the two figures rather than assumed from one word.
    word = "raised" if measured > natural else "lower"
    return ", under a %s --budget %.2f rather than the tier guard %.0f" % (word, measured, natural)


def tier_report(tier: str, ledger: Dict[str, Any], rows: Sequence[Sequence[Any]], stream, recorded: bool = True) -> None:
    """Print the delivered number and the honest measured distance between the tiers."""
    ledger_path = TIER_LEDGER.replace("\\", "/")
    stream.write("\n  tiers (the delivered number is the default run: python tests/selftest.py)\n")
    for name in TIER_ORDER:
        entry = ledger.get(name)
        if not isinstance(entry, dict):
            stream.write("    %-8s unmeasured (no recorded run of this tier in %s)\n" % (name, ledger_path))
            continue
        if name != tier:
            marker = ""
        elif recorded:
            marker = " <- this run"
        else:
            marker = " <- an earlier complete %s run, not this one" % name
        stream.write(
            "    %-8s %6.2f s wall, %d case%s measured, recorded %s on python %s%s%s%s\n"
            % (
                name,
                float(entry.get("total_s", 0.0)),
                len(entry.get("cases", {})),
                "" if len(entry.get("cases", {})) == 1 else "s",
                entry.get("when", "?"),
                entry.get("python", "?"),
                witness_note(entry),
                guard_note(entry, name),
                marker,
            )
        )

    other_tier = TIER_OTHER[tier]
    other = ledger.get(other_tier) if isinstance(ledger.get(other_tier), dict) else {}
    cases = other.get("cases", {})
    blocked = {"%s.%s" % (row[0], row[1]) for row in harness.count_blocked(rows)}
    measured: List[List[Any]] = []
    unknown: List[List[Any]] = []
    seconds = 0.0
    for row in sorted(rows, key=lambda item: "%s.%s" % (item[0], item[1])):
        if str(row[2]) != "SKIP":
            continue
        case = "%s.%s" % (row[0], row[1])
        if case in blocked:
            continue  # a sibling's debt, already listed under blocked tests
        entry = cases.get(case)
        if isinstance(entry, dict) and float(entry.get("ms", 0.0)) > 0.0:
            value = float(entry["ms"]) / 1000.0
            seconds += value
            measured.append([case, "%.2f s" % value, str(entry.get("status", "?"))])
        else:
            unknown.append([case, "no recorded %s run measures it either" % other_tier, "-"])
    stream.write(
        "    %s: %d, and they cost %.2f s of measured case time in the %s tier\n"
        % (TIER_LABELS[tier], len(measured) + len(unknown), seconds, other_tier)
    )
    print_table(measured + unknown, ["case", "seconds in the %s tier" % other_tier, "state"], stream, limit=16)

    base, wider = TIER_PAIRS[tier]
    gap = _tier_gap(ledger, base, wider)
    if gap is None:
        stream.write(
            "    the %s to %s distance is unmeasured until a run of both tiers is recorded in %s\n"
            % (base, wider, ledger_path)
        )
    else:
        added, lost, case_seconds, wall = gap
        stream.write(
            "    %s over %s: %d extra cases, %.2f s of case time, %.2f s of wall clock\n"
            % (wider, base, len(added), case_seconds, wall)
        )
        if lost:
            stream.write("    and it no longer measures %d: %s\n" % (len(lost), ", ".join(lost[:6])))
        if not added:
            stream.write("    stated plainly: %s buys nothing over %s on this machine\n" % (wider, base))
        elif len(added) <= 3 and case_seconds < 5.0:
            stream.write(
                "    stated plainly: %s already measures all but %d cases, so %s is %.2f s of cost rather than "
                "new coverage\n" % (base, len(added), wider, case_seconds)
            )
        else:
            stream.write(
                "    %s is the only tier that measures these %d cases: %s\n"
                % (wider, len(added), ", ".join(added[:8]) + (", ..." if len(added) > 8 else ""))
            )


def header(stream, probe_gpu: bool = True) -> None:
    stream.write("ATreeViewer self test\n")
    stream.write("  worktree   %s\n" % ROOT.replace("\\", "/"))
    stream.write("  interpreter %s (%s)\n" % (os.path.basename(harness.python_exe()), sys.version.split()[0]))
    stream.write("  qt platform %s\n" % os.environ.get("QT_QPA_PLATFORM", "<unset>"))
    if not probe_gpu:
        stream.write("  gpu         not probed for this mode\n")
    else:
        ready, info = harness.gpu_state()
        if ready:
            stream.write("  gpu         %s [%s]\n" % (info.get("summary", "?") or "?", info.get("backend", "?")))
        else:
            stream.write("  gpu         UNAVAILABLE (%s) - contract 9.4 makes this a failure\n" % info.get("error", "?"))
    try:
        assets = harness.assets_dir()
        present = [name for name in ASSET_TIERS if harness.has_asset(name)]
        missing = [name for name in ASSET_TIERS if name not in present]
        stream.write(
            "  assets     %s [%s]%s\n"
            % (assets.replace("\\", "/"), ",".join(present) or "none", " missing:" + ",".join(missing) if missing else "")
        )
    except Exception as exc:  # pragma: no cover - only on a broken checkout
        stream.write("  assets     not found (%s)\n" % exc)


def _resolve(dotted: str, member: str):
    """Probe one contract member; the walk itself lives in the harness (10.5).

    Presence is decided by identity, never by truthiness, so a frozen dataclass
    field defaulting to ``0.0`` counts as resolved instead of being read as the
    ``False`` it is equal to.  A member of the form ``len(NAME)==N`` compares the
    length of a module level sequence instead, which is how "exactly six debug
    layers" is probed without trusting that the name exists at all.
    """
    return harness.resolve_member(dotted, member)


def _member_state(dotted: str, members) -> Tuple[str, str]:
    """PRESENT, MISSING (no module) or INCOMPLETE (a named member is absent).

    The same identity rule as contract 10.5: a member that exists with a falsy
    value, ``RepresentationId.lod_error = 0.0`` for instance, is PRESENT.  Only a
    ``len(NAME)==N`` condition that comes back false counts as unmet.
    """
    for member in members:
        _value, stopped = _resolve(dotted, member)
        if stopped == "module":
            return "MISSING", "%s cannot be imported" % dotted
    gaps = harness.member_gap(dotted, members)
    if not gaps:
        return "PRESENT", ""
    length = [member for member in gaps if member.startswith("len(")]
    names = [member for member in gaps if not member.startswith("len(")]
    parts = []
    if names:
        parts.append("%s %s not exposed" % (", ".join(names), "is" if len(names) == 1 else "are"))
    if length:
        parts.append("%s %s not satisfied" % (", ".join(length), "is" if len(length) == 1 else "are"))
    return "INCOMPLETE", ", ".join(parts)


def subsystem_rows() -> List[List[str]]:
    rows: List[List[str]] = []
    for label, dotted, members, owner, note in SUBSYSTEMS:
        state, detail = _member_state(dotted, members)
        rows.append([label, dotted, state, "%s [%s] %s" % (note, owner, detail)])
    return rows


def pending_rows() -> List[List[str]]:
    """Contract members that are still owed, probed now rather than remembered.

    Contract 10.5: the test is ``is None or is False``, not ``in (None, False)``.
    ``in`` compares by equality, so a frozen dataclass field defaulting to ``0.0``
    matched ``False`` and the row was reported BLOCKED forever.
    """
    rows: List[List[str]] = []
    for label, dotted, members, owner, section in PENDING_CAPABILITIES:
        missing = harness.member_gap(dotted, members)
        state = "RESOLVED" if not missing else "BLOCKED"
        detail = "" if not missing else "needs %s" % ", ".join(missing)
        rows.append([label, "%s:%s" % (dotted, ",".join(members)), state, "owner %s, contract %s %s" % (owner, section, detail)])
    return rows


def print_table(rows: Sequence[Sequence[Any]], headers: Sequence[str], stream, limit: int = 0) -> None:
    """One block per table, written once.

    ``harness.table`` formats line by line, and the delivered run prints the per item timing of
    every case -- 1180 rows, plus the slowest, blocked, subsystem and matrix tables. Measured on
    this box the whole per item table costs 6 ms of the guard against a file and 2 ms written as
    one block, so this is not a claimed second and it is reported as nothing in the before/after
    table. It is here because ``sys.stdout`` is line buffered in a terminal, where every row
    would be its own console flush and the tier would be billed for the desktop's text path
    instead of for its own work; one write per table removes that dependency. Same bytes.
    """
    shown = list(rows)[:limit] if limit else list(rows)
    buffer = io.StringIO()
    harness.table(shown, headers, buffer)
    if limit and len(rows) > limit:
        buffer.write("  ... %d more\n" % (len(rows) - limit))
    stream.write(buffer.getvalue())


# -----------------------------------------------------------------------------
# steps
# -----------------------------------------------------------------------------


def step_assets(budget: harness.Budget, refresh: bool, stream) -> Tuple[List[List[Any]], Dict[str, str]]:
    """Generate the synthetic assets and check they stay in the few kilobyte range."""
    rows: List[List[Any]] = []
    started = time.perf_counter()
    try:
        paths = harness.synthetic_assets(refresh=refresh)
    except Exception as exc:
        ms = (time.perf_counter() - started) * 1000.0
        rows.append(["steps", "generator", "FAIL", round(ms, 1), "%s: %s" % (type(exc).__name__, exc)])
        return rows, {}
    ms = (time.perf_counter() - started) * 1000.0
    for name in sorted(paths):
        size = os.path.getsize(paths[name])
        ok = 512 <= size <= 262144
        rows.append(
            [
                "steps",
                "asset %s" % name,
                "PASS" if ok else "FAIL",
                round(ms / max(1, len(paths)), 1),
                "%d bytes" % size if ok else "%d bytes is outside 512..262144" % size,
            ]
        )
    stream.write("  synthetic assets ready in %.0f ms: %s\n" % (ms, ", ".join(sorted(paths))))
    return rows, paths


#: Contract 10.8 gives the delivered tier 50 s, and every run of it writes scratch frames,
#: maps and broken containers under ``cache/selftest``.  Nothing retired them, so the
#: directories grew for ever: once ``png`` held 2325 ``measure`` files a single free-name
#: probe cost 42 ms, and the whole checkout walk the ascii rule does reads the same tree.
#: A run therefore keeps the newest ``ARTIFACT_KEEP`` files under each name and retires the
#: rest, so the cache holds the last few runs of evidence rather than every run since the
#: branch opened.  It is bounded to the three scratch directories the suites write, never
#: touches an asset, the tier ledger or the ``synth`` fixtures ``step_assets`` reuses, and it
#: happens before the budget clock starts -- beside the gpu probe in ``header``, which the
#: contract already treats as setup rather than as a tier second.
ARTIFACT_KEEP = 24
ARTIFACT_SUBDIRS = ("png", "maps", "broken")

#: ``frame.png``, ``frame_7.png`` and ``frame-31208-4.png`` are one name with one suffix.
_ARTIFACT_STEM = re.compile(r"([-_]\d+)+(\.[A-Za-z0-9]+)$")


def artifact_stem(name: str) -> str:
    """The name a scratch artifact was written under, without its uniqueness suffix."""
    return _ARTIFACT_STEM.sub(r"\2", name)


def prune_artifacts(keep: int = ARTIFACT_KEEP) -> Tuple[int, int]:
    """Retire the oldest scratch artifact per name.  Returns (files removed, bytes freed)."""
    removed = 0
    freed = 0
    for sub in ARTIFACT_SUBDIRS:
        base = os.path.join(harness.TEST_CACHE, sub)
        groups: Dict[str, List[str]] = {}
        try:
            entries = os.listdir(base)
        except OSError:
            continue
        for entry in entries:
            full = os.path.join(base, entry)
            if os.path.isfile(full):
                groups.setdefault(artifact_stem(entry), []).append(full)
        for paths in groups.values():
            dated = []
            for full in paths:
                try:
                    dated.append((os.path.getmtime(full), full))
                except OSError:
                    continue
            dated.sort(key=lambda pair: (-pair[0], pair[1]))
            for _mtime, full in dated[keep:]:
                try:
                    size = os.path.getsize(full)
                    os.remove(full)
                except OSError:
                    continue
                removed += 1
                freed += size
    return removed, freed


def _demo_map() -> str:
    """A 4x4 two tone base colour map the demo binds to material 0.

    The material channel is only offered while a map is bound, so the documented
    session needs a real image file. PIL is already a test time dependency (the pixel
    checks decode rendered pngs with it) and no production code imports it.
    """
    from PIL import Image

    path = harness.unique_path("demo_base_color.png", "maps")
    image = Image.new("RGBA", (4, 4), (0, 0, 0, 255))
    for row in range(4):
        for column in range(4):
            colour = (222, 96, 58, 255) if (row + column) % 2 else (58, 176, 122, 255)
            image.putpixel((column, row), colour)
    image.save(path)
    return path.replace("\\", "/")


#: The demo child is one cold process: 1.79 s measured on this box, of which the first
#: ``render`` alone is 1.15 s of device initialisation the parent is not doing.  Started here
#: it runs while the suites run and ``step_demo`` joins the finished conversation, so what the
#: tier pays at the end is the reply read rather than the wait.  Overlapped, never weakened:
#: the same lines go to the same child and every assertion below reads the replies it read
#: before (CONTRACT.md 10.8 bills the child process, not the claim; 10.30 forbids turning a
#: step into a conditional skip, so a child that was started and cannot be joined is a FAIL).
_DEMO_SESSION: Dict[str, Any] = {}
_DEMO_LINES: Optional[Tuple[Optional[List[str]], Optional[str]]] = None


def _demo_lines(paths: Dict[str, str]):
    """``(lines, reason, fields)`` for the documented session.

    ``lines`` is ``None`` when the fixtures cannot be built, and ``reason`` then says why.

    Memoised because both the fire and the join need the same lines, and the base colour map
    is written into a fresh cache name every time it is built -- two calls would build two
    sessions and the join would find neither.
    """
    global _DEMO_LINES
    if _DEMO_LINES is not None:
        return _DEMO_LINES
    _DEMO_LINES = _build_demo_lines(paths)
    return _DEMO_LINES


def _build_demo_lines(paths: Dict[str, str]):
    """One build of the session lines and the fixtures they name."""
    asset = paths.get("default_lz4") or next(iter(paths.values()), "")
    if not asset or not os.path.isfile(asset):
        return None, "no synthetic asset to load", {}
    png = harness.unique_path("demo.png", "png").replace("\\", "/")
    normal = harness.unique_path("demo_normal.png", "png").replace("\\", "/")
    base = harness.unique_path("demo_base.png", "png").replace("\\", "/")
    try:
        map_path = _demo_map()
    except Exception as exc:
        return None, "no base colour map for the material channel: %s" % exc, {}
    fields = {
        "asset": asset.replace("\\", "/"),
        "png": png,
        "png_normal": normal,
        "png_base": base,
        "map": map_path,
    }
    return [line.format(**fields) for line in DEMO_LINES + DEMO_PIXEL_LINES] + ["quit"], None, fields


def _start_demo_session(lines: Sequence[str]) -> None:
    """Run the demo conversation on a worker thread so its cold start overlaps the suites."""
    if _DEMO_SESSION or not lines:
        return

    def work() -> None:
        started = time.perf_counter()
        try:
            result = harness.run_cli(
                lines,
                budget=harness.Budget(DEMO_CHILD_BUDGET_S, "demo session"),
                timeout=DEMO_LINE_TIMEOUT_S,
            )
        except BaseException as exc:  # pragma: no cover - the join below reports it
            _DEMO_SESSION["error"] = exc
        else:
            _DEMO_SESSION["result"] = result
        _DEMO_SESSION["lifetime_ms"] = round((time.perf_counter() - started) * 1000.0, 1)

    thread = threading.Thread(target=work, name="atreeviewer-demo-child", daemon=True)
    _DEMO_SESSION["thread"] = thread
    _DEMO_SESSION["lines"] = list(lines)
    thread.start()


def _join_demo_session(lines: Sequence[str], budget: Optional[harness.Budget], grace_s: float = DEMO_CHILD_BUDGET_S):
    """The demo child's finished ``((replies, code, stderr), lifetime_ms)``.

    A session nobody started is run here the slow way, with the tier's remaining seconds as
    its ceiling as before, so this step still works when it is reached on its own.  A thread
    alive past the child's own ceiling is a failure rather than a quiet skip, and the reported
    ``ms`` is the child's lifetime instead of the join because the lifetime is what this step
    brought to the run.
    """
    if not _DEMO_SESSION or _DEMO_SESSION.get("lines") != list(lines):
        remaining = budget.remaining() if budget is not None else DEMO_CHILD_BUDGET_S
        started = time.perf_counter()
        result = harness.run_cli(
            lines,
            budget=harness.Budget(max(DEMO_CHILD_BUDGET_S, remaining), "demo session"),
            timeout=DEMO_LINE_TIMEOUT_S,
        )
        return result, round((time.perf_counter() - started) * 1000.0, 1)
    thread = _DEMO_SESSION["thread"]
    thread.join(timeout=max(0.0, grace_s))
    if thread.is_alive():
        raise RuntimeError(
            "the overlapped demo child was still running %.1f s after the suites ended "
            "(its own ceiling is %.1f s)" % (grace_s, DEMO_CHILD_BUDGET_S)
        )
    error = _DEMO_SESSION.pop("error", None)
    if error is not None:
        raise error
    result = _DEMO_SESSION.pop("result", None)
    if result is None:  # pragma: no cover - the worker recorded neither outcome
        raise RuntimeError("the overlapped demo child recorded no result")
    return result, _DEMO_SESSION.get("lifetime_ms", 0.0)


def step_demo(budget: harness.Budget, paths: Dict[str, str], stream, quiet: bool) -> List[List[Any]]:
    """The documented end to end session on the real reader and the real GPU.

    Contract section 9.4: the default path may not use the bundled fallback reader or
    the stub renderer, and a frame is only accepted when the downloaded pixels say so.
    The pixel lines run in the same child process as the documented chain, so the
    evidence costs one device initialisation and nothing is skipped.  That first frame is
    what the child waits for, so it waits on DEMO_CHILD_BUDGET_S rather than on the
    seconds the tier happens to have left.
    """
    rows: List[List[Any]] = []
    lines, reason, fields = _demo_lines(paths)
    if lines is None:
        rows.append(["steps", "demo", "FAIL", 0.0, reason])
        return rows
    png = fields["png"]
    try:
        (replies, code, stderr), ms = _join_demo_session(lines, budget)
    except Exception as exc:
        rows.append(["steps", "demo", "FAIL", 0.0, "%s: %s" % (type(exc).__name__, exc)])
        return rows
    if not quiet:
        stream.write("  demo session (python -m atreeviewer.cli --json-stdio, real device):\n")
        for line, reply in zip(lines, replies):
            stream.write("    -> %s\n" % line)
            stream.write("    <- %s\n" % json.dumps(reply, sort_keys=True)[:200])
    problems: List[str] = []
    notes: List[str] = []
    if _DEMO_SESSION.get("thread") is not None:
        notes.append("child fired at the start of the run, row ms is its lifetime (contract 10.8)")
    if code != 0:
        problems.append("exit code %d" % code)
    if stderr:
        problems.append("wrote to stderr: %s" % stderr.strip()[:80])
    if len(replies) != len(lines):
        problems.append("%d replies for %d commands" % (len(replies), len(lines)))
    for line, reply in zip(lines, replies):
        if not reply.get("ok"):
            problems.append("%s -> %s" % (line, reply.get("err")))
    if not os.path.isfile(png):
        problems.append("render did not write a png")
    loaded = next((reply for reply in replies if reply.get("cmd") == "load"), None)
    if loaded is not None:
        backend = (loaded.get("data") or {}).get("backend")
        notes.append("reader %s" % backend)
        if backend != "core":
            problems.append("the default load used the %s reader, contract 9.4 wants the real one" % backend)
    channel_reply = next(
        (
            reply
            for reply in replies
            if reply.get("cmd") == "channel" and (reply.get("data") or {}).get("channel") == "base_color"
        ),
        None,
    )
    if channel_reply is None:
        problems.append("the demo never asked for the material channel")
    elif "base_color" not in ((channel_reply.get("data") or {}).get("available") or []):
        problems.append("base_color was not listed as available while its map was bound")
    else:
        notes.append("base_color offered with a bound map")
    frames = [(reply, reply.get("data") or {}) for reply, line in zip(replies, lines) if line.startswith("render ")]
    for index, (_reply, frame) in enumerate(frames):
        if frame.get("backend") != "wgpu":
            problems.append("render %d used the %s renderer, contract 9.4 wants the real device" % (index, frame.get("backend")))
        try:
            pixels = harness.pixels_of(_reply, "demo render %d" % index)
            harness.assert_background_gradient(pixels)
            coverage = harness.assert_geometry_drawn(pixels, 0.0, "demo render %d" % index)
            notes.append("frame %d %s coverage %.4f" % (index, frame.get("channel"), coverage))
        except Exception as exc:
            problems.append("render %d pixels: %s" % (index, exc))
    measured = [frame["pixels"] for _reply, frame in frames if isinstance(frame.get("pixels"), dict)]
    if len(measured) >= 2:
        try:
            harness.assert_frames_match(measured[0], measured[1], "the demo re-render")
            notes.append("re-render identical")
        except Exception as exc:
            problems.append(str(exc))
    if len(measured) >= 3:
        try:
            harness.assert_foreground_differs(measured[0], measured[2], "the two demo channels")
            notes.append("channels differ")
        except Exception as exc:
            problems.append(str(exc))
    rows.append(["steps", "demo", "PASS" if not problems else "FAIL", round(ms, 1), "; ".join(problems + notes)[:200]])
    return rows


# -----------------------------------------------------------------------------
# the suite loop, and the conclusion it owes
# -----------------------------------------------------------------------------


def strand(results: List[harness.SuiteResult], names: Sequence[str]) -> None:
    """Record the suites this run never started, as themselves.

    They are appended, not substituted: a caller that only sees the suites which ran cannot tell
    "nothing failed" from "nothing ran", and that is exactly the confusion this loop exists to end.
    """
    for name in names:
        outcome = harness.SuiteResult(name)
        #: ``harness.SuiteResult`` is an open object, and the mark belongs to this runner's report
        #: rather than to the harness's result type, so it is set here instead of in harness.py.
        outcome.unrun = True
        outcome.notes.append("suite %s never started, the guard had already been spent" % name)
        outcome.rows = [[UNRUN_ROW, UNRUN_STATUS, 0.0, "the guard stopped the run before its first case"]]
        results.append(outcome)


def run_suites(
    suites: Sequence[Tuple[str, Any]],
    budget: harness.Budget,
    stream,
    results: List[harness.SuiteResult],
) -> bool:
    """Run every suite into ``results``, and keep what was seen when the guard stops the run.

    ``harness.run_suites`` cannot do this, and the reason is the shape of its loop rather than a
    missing flag: ``run_suite`` collects a suite in full and only *then* asks the budget whether it
    survived, so the ``BudgetExceeded`` it raises unwinds a frame holding a finished ``results``
    list. The caller started from an empty list and caught into it, so every suite the run had
    already printed vanished from the aggregates, and the headline below them could say "0 fail"
    about failures the same log had shown tens of lines earlier. Measured on ``4082ce3`` with
    ``--budget 24`` (``cache/w8/repro_prefix.log``): ``test_static_checks 17 pass 1 fail`` and
    ``test_cli_empty_session 13 pass 2 error`` on screen, headline
    ``TOTAL 4 pass, 0 fail, 0 error, 0 skip in 28.76s of the 24s budget``, exit 3.

    So the accumulator is passed in, and each outcome is appended *before* the clock is consulted.
    Where the run stops is unchanged: the guard still ends it in the same iteration it trips, so a
    truncated run's seconds stay comparable with the ones this loop replaced. The raise is
    re-raised on purpose -- the caller keeps its exit code 3, its trip-time witness sample and its
    refusal to record a tier it did not finish; all that changes is that it catches into a list
    that is no longer empty.
    """
    ok = True
    names = [name for name, _suite in suites]
    for index, (name, suite) in enumerate(suites):
        if budget.exceeded():
            strand(results, names[index:])
            raise harness.BudgetExceeded(
                "%s budget %.1fs exceeded before suite %s" % (budget.label, budget.limit, name)
            )
        #: No budget argument, deliberately: ``harness.run_suite`` uses it for nothing but the
        #: trailing check that raises away the outcome it has just built. The check belongs here,
        #: after the outcome is safe in ``results``. Child processes are unaffected -- the budget
        #: is never threaded through the collector, ``CliProcess`` takes its own argument.
        outcome = harness.run_suite(name, suite)
        results.append(outcome)
        ok = ok and outcome.ok
        stream.write(
            "  suite %-26s %7.0f ms   %d pass  %d fail  %d error  %d skip\n"
            % (name, outcome.elapsed, outcome.passed, outcome.failed, outcome.errored, outcome.skipped)
        )
        for note in outcome.notes:
            stream.write("      %s\n" % note)
        #: A suite that edited the shared process is named here and then edited back by
        #: :func:`harness.run_suite`.  Nothing reads this line to decide a tier: it exists so the
        #: next instrument that advertises a gitignored ``assets/`` directory on import costs one
        #: printed sentence instead of two failing cases in an unrelated file.
        if getattr(outcome, "leaks", None):
            stream.write(
                "      suite %s changed the process (%s) and the harness restored it\n"
                % (name, ", ".join(outcome.leaks))
            )
        if budget.exceeded():
            strand(results, names[index + 1:])
            raise harness.BudgetExceeded(
                "%s budget %.1fs exceeded while running suite %s" % (budget.label, budget.limit, name)
            )
    return ok


def verdict_lines(
    counts: Dict[str, int],
    blocked_count: int,
    results: Sequence[harness.SuiteResult],
    budget: harness.Budget,
    total_ms: float,
    stopped: str = "",
) -> List[str]:
    """The lines that close a run, worded no better than the rows that earned them.

    A run that got through every suite prints the delivered number. A run that was stopped prints
    a refusal first -- how it stopped, which suites never started, and the observed counts labelled
    as observations -- because a pass count from a prefix of the tier is not a verdict about the
    tier, and it certainly is not one when the same run already saw a failure.
    """
    ran = [outcome for outcome in results if not getattr(outcome, "unrun", False)]
    unrun = [outcome.name for outcome in results if getattr(outcome, "unrun", False)]
    total = (
        "\n  TOTAL %d pass, %d fail, %d error, %d skip (%d blocked) in %.2fs of the %.0fs budget\n"
        % (
            counts.get("PASS", 0),
            counts.get("FAIL", 0),
            counts.get("ERROR", 0),
            counts.get("SKIP", 0),
            blocked_count,
            total_ms / 1000.0,
            budget.limit,
        )
    )
    if not stopped:
        return [total]
    observed = counts.get("FAIL", 0) + counts.get("ERROR", 0)
    lines = [
        "\n  NOT A VERDICT: this run was stopped, so it does not answer for the tier (%s)\n" % stopped,
        "    it ran %d of %d suites; %d never started%s\n"
        % (
            len(ran),
            len(results),
            len(unrun),
            ": " + ", ".join(unrun) if unrun else " (the stop happened inside the last suite)",
        ),
    ]
    if observed:
        lines.append(
            "    and it observed %d failure%s and %d error%s before it stopped, which are facts of this "
            "tree and not of the truncation\n"
            % (counts.get("FAIL", 0), "" if counts.get("FAIL", 0) == 1 else "s", counts.get("ERROR", 0),
               "" if counts.get("ERROR", 0) == 1 else "s")
        )
    lines.append(total.replace("  TOTAL ", "  TOTAL (observed, not a verdict) ", 1))
    return lines


# -----------------------------------------------------------------------------
# main
# -----------------------------------------------------------------------------

def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    stream = sys.stdout

    if args.quick:
        os.environ["ATREEVIEWER_SKIP_ASSETS"] = "1"
    if args.full:
        os.environ["ATREEVIEWER_FULL"] = "1"

    #: The guard follows the tier unless the caller named one: 50 s is the contract 10.8
    #: allocation for the delivered default run (and quick is that run minus the assets),
    #: while --full adds cases and needs the wider number to be a measurement at all.
    budget_limit = args.budget
    if budget_limit is None:
        budget_limit = FULL_BUDGET_S if tier_name(args) == "full" else harness.DEFAULT_BUDGET_S

    header(stream, probe_gpu=not args.list_only and not args.assets_check)
    if not args.list_only and not args.assets_check:
        #: Bounded before the clock starts, so the tier is billed for the work it does and not
        #: for the housekeeping that keeps that work from growing run over run.
        pruned, prune_bytes = prune_artifacts()
        if pruned:
            stream.write(
                "  scratch artifacts retired: %d files, %.1f MiB (the newest %d per name are kept)\n"
                % (pruned, prune_bytes / 1048576.0, ARTIFACT_KEEP)
            )
    budget = harness.Budget(budget_limit, "selftest")

    if args.assets_check:
        opted_out = args.quick or os.environ.get("ATREEVIEWER_SKIP_ASSETS", "") == "1"
        verdict = asset_verdict([], opted_out=opted_out)
        stream.write("\n  what this run would have lost\n")
        harness.table([list(row) for row in ASSET_ASSERTION_SITES], ["suite", "what it proves"], stream)
        asset_report(verdict, stream)
        return EXIT_ASSETS if verdict["blocks_green"] else EXIT_OK

    if args.list_only:
        suites = harness.discover(args.suite or None)
        stream.write("\n  suites\n")
        harness.table(
            [[name, str(suite.countTestCases())] for name, suite in suites],
            ["suite", "tests"],
            stream,
        )
        stream.write("\n  subsystems\n")
        print_table(subsystem_rows(), ["role", "module", "state", "note"], stream)
        stream.write("\n  contract members still owed\n")
        print_table(pending_rows(), ["capability", "probe", "state", "owner"], stream)
        return EXIT_OK

    #: Contract 10.30: sample the machine before any child of this run exists, so the witness
    #: and the tier seconds see the same desktop the suites are about to contend with.
    #: Contract 10.31 pairs it with an end sample; label it, because a bare reading in a log no
    #: longer says when it was taken.
    witness = harness.load_witness()
    witness_end: Optional[Dict[str, Any]] = None
    end_label = "when the run ended"
    stream.write("\n  %s\n" % harness.describe_witness(witness, label="at the start of the run, before the first case"))

    step_rows: List[List[Any]] = []
    #: The steps row has to be comparable with the contract 10.8 allocation, so it
    #: times only the asset generation and the demo.  Measuring across run_suites
    #: made it the sum of every suite and hid where the wall clock actually went.
    steps_ms = 0.0
    assets_started = time.perf_counter()
    asset_rows, paths = step_assets(budget, args.refresh, stream)
    steps_ms += (time.perf_counter() - assets_started) * 1000.0
    step_rows.extend(asset_rows)

    #: Started before discovery so the child's device initialisation overlaps the whole run
    #: instead of sitting at the tail of it.  ``--suite`` runs keep it too: the step is part of
    #: the delivered path whatever was selected, and a filtered run is not recorded as a tier.
    if paths and args.demo:
        demo_lines, _reason, _fields = _demo_lines(paths)
        if demo_lines:
            _start_demo_session(demo_lines)

    suites = harness.discover(args.suite or None)
    if not suites:
        stream.write("\n  no suite matched --suite %s\n" % ", ".join(args.suite))
        return EXIT_HARNESS

    stream.write("\n  running %d suite(s) with a %.0fs budget\n" % (len(suites), budget.limit))
    results: List[harness.SuiteResult] = []
    ok = True
    exceeded = False
    stopped = ""
    try:
        ok = run_suites(suites, budget, stream, results)
    except harness.BudgetExceeded as exc:
        exceeded = True
        stopped = str(exc)
        stream.write("\n  BUDGET EXCEEDED: %s\n" % exc)
        #: Contract 10.31: the trip is the moment a second reading matters most, because it says
        #: what the desktop was doing when the guard stopped the work.  It is sampled here, at
        #: the trip, and printed with the run total below; it decides nothing.
        witness_end = harness.load_witness()
        end_label = "when the guard stopped the run"
    except Exception as exc:  # pragma: no cover - harness itself broke
        stream.write("\n  HARNESS ERROR: %s: %s\n" % (type(exc).__name__, exc))
        traceback.print_exc(file=stream)
        #: The same rule as the guard path, and for the same reason: an abort may not leave a
        #: better story than the rows already collected. This run observed whatever it observed,
        #: and the suites it never reached have to be named before exit code 2 is returned.
        broken_rows = harness.summary_rows(results) + step_rows
        for line in verdict_lines(
            harness.count_statuses(broken_rows),
            len(harness.count_blocked(broken_rows)),
            results,
            budget,
            budget.elapsed() * 1000.0,
            "the harness raised %s: %s" % (type(exc).__name__, exc),
        ):
            stream.write(line)
        return EXIT_HARNESS

    if paths and args.demo and not exceeded:
        demo_started = time.perf_counter()
        demo_rows = step_demo(budget, paths, stream, args.quiet)
        steps_ms += (time.perf_counter() - demo_started) * 1000.0
        step_rows.extend(demo_rows)
        ok = ok and all(row[2] == "PASS" for row in demo_rows)

    item_rows = harness.summary_rows(results) + step_rows
    counts = harness.count_statuses(item_rows)
    if not args.quiet:
        stream.write("\n  per item timing\n")
        print_table(item_rows, ["suite", "item", "status", "ms", "note"], stream)

    slowest = sorted(item_rows, key=lambda row: -float(row[3]))[:8]
    stream.write("\n  slowest items\n")
    print_table(slowest, ["suite", "item", "status", "ms", "note"], stream)

    stream.write("\n  suites\n")
    harness.table(
        [
            [
                outcome.name,
                "%d" % outcome.passed,
                "%d" % outcome.failed,
                "%d" % outcome.errored,
                "%d" % outcome.skipped,
                "%.0f" % outcome.elapsed,
                #: "ok" for a suite that never ran would be the same lie as "0 fail", one table
                #: earlier, so an empty suite is named as empty instead of counted as clean.
                "not run" if getattr(outcome, "unrun", False) else ("ok" if outcome.ok else "FAILED"),
            ]
            for outcome in results
        ]
        + [["steps", str(sum(1 for row in step_rows if row[2] == "PASS")), str(sum(1 for row in step_rows if row[2] == "FAIL")), str(sum(1 for row in step_rows if row[2] == "ERROR")), "0", "%.0f" % steps_ms, "see above"]],
        ["suite", "pass", "fail", "error", "skip", "ms", "state"],
        stream,
    )

    stream.write("\n  subsystems (the members the default path really uses)\n")
    print_table(subsystem_rows(), ["role", "module", "state", "note"], stream)

    pending = pending_rows()
    stream.write("\n  contract members still owed (probed live, RESOLVED means the sibling landed)\n")
    print_table(pending, ["capability", "probe", "state", "owner"], stream)

    blocked = harness.count_blocked(item_rows)
    stream.write(
        "\n  blocked tests (%d, each one is a full assertion waiting on a sibling module)\n" % len(blocked)
    )
    print_table(blocked, ["suite", "item", "owner", "contract", "waiting for"], stream)

    total_ms = budget.elapsed() * 1000.0
    #: The guard verdict is taken from the same snapshot as the seconds that print above, so the
    #: end sample below (about 0.07 s of its own work) can neither add a second to this run's
    #: total nor turn a run that finished inside the guard into one that missed it.
    over_guard = budget.exceeded()
    if witness_end is None:
        #: Contract 10.31: the pair is two readings of one workload, taken before the first case
        #: and after the last one.  A run stopped by the guard already sampled at the trip.
        witness_end = harness.load_witness()
    #: The conclusion, and on an abort it is a refusal rather than a count. See ``verdict_lines``.
    for line in verdict_lines(counts, len(blocked), results, budget, total_ms, stopped):
        stream.write(line)
    stream.write("  %s\n" % harness.describe_witness(witness_end, label=end_label))
    stream.write("  %s\n" % harness.witness_pair_note(witness, witness_end))
    if over_guard:
        stream.write("  the budget was exceeded, this run fails\n")
        exceeded = True

    #: Tier honesty (contract 10.16 and requirement 8.1): the default run is the number
    #: that ships, so print what it does not measure and what the missing cases cost.
    tier = tier_name(args)
    ledger = load_ledger()
    if args.suite:
        stream.write(
            "\n  tiers: not recorded, this run was filtered by --suite %s, so it is not a tier\n"
            % ",".join(args.suite)
        )
    elif exceeded:
        #: A run the budget stopped early measured a prefix of the tier, not the tier.
        #: Recording it would later print that prefix as the tier and turn the comparison
        #: into arithmetic on a truncated case list, so it is refused out loud.
        ledger.pop(tier, None)
        stream.write(
            "\n  tiers: %s not recorded, this run stopped at the %.0fs budget, so its case list is a "
            "prefix of the tier rather than the tier\n" % (tier, budget.limit)
        )
        stream.write("    raise the guard with --budget %.0f or run the narrower tier\n" % (budget.limit + 60.0))
        #: Contract 10.31: a stopped run states the machine twice as well -- what it was at the
        #: start, and what it was when the guard fired -- because that pair is the whole
        #: explanation of why this run did not finish.
        stream.write("    %s\n" % harness.witness_pair_note(witness, witness_end))
        tier_report(tier, ledger, item_rows, stream, recorded=False)
    else:
        #: A refused record still leaves the honest distance report to print, marked as the
        #: earlier run it is: contract 10.30 forbids letting a witnessless run pose as a tier.
        stored = record_tier(
            ledger,
            tier,
            total_ms / 1000.0,
            item_rows,
            stream,
            witness=witness,
            witness_end=witness_end,
            budget_s=budget.limit,
        )
        tier_report(tier, ledger, item_rows, stream, recorded=stored)

    #: Green needs the shipped asset evidence, not just green rows. Read after the run so
    #: the skip notes of this very run are what decides it.
    verdict = asset_verdict(
        item_rows,
        opted_out=args.quick or os.environ.get("ATREEVIEWER_SKIP_ASSETS", "") == "1",
    )
    asset_report(verdict, stream)

    if args.json:
        payload = {
            "ok": bool(ok and not exceeded and not verdict["blocks_green"]),
            #: A consumer that reads the json instead of the text gets the same refusal: the run
            #: that was stopped is not a verdict, and which suites are missing is stated, not left
            #: to be inferred from a shorter list.
            "stopped": stopped,
            "verdict": "not a verdict" if stopped else "verdict",
            "unrun_suites": [outcome.name for outcome in results if getattr(outcome, "unrun", False)],
            "total_ms": round(total_ms, 1),
            "budget_s": budget.limit,
            "witness": witness,
            "witness_end": witness_end,
            "counts": counts,
            "assets": {
                "dir": verdict["dir"],
                "present": verdict["present"],
                "missing": verdict["missing"],
                "blocked": verdict["blocked"],
                "opted_out": verdict["opted_out"],
                "blocks_green": verdict["blocks_green"],
            },
            "suites": [
                {
                    "name": outcome.name,
                    "ms": round(outcome.elapsed, 1),
                    "passed": outcome.passed,
                    "failed": outcome.failed,
                    "errored": outcome.errored,
                    "skipped": outcome.skipped,
                    "unrun": bool(getattr(outcome, "unrun", False)),
                    "notes": outcome.notes,
                }
                for outcome in results
            ],
            "items": [
                {"suite": row[0], "item": row[1], "status": row[2], "ms": row[3], "note": row[4]} for row in item_rows
            ],
            "subsystems": [
                {"role": row[0], "module": row[1], "state": row[2], "note": row[3]} for row in subsystem_rows()
            ],
            "pending": [
                {"capability": row[0], "probe": row[1], "state": row[2], "owner": row[3]} for row in pending
            ],
            "blocked": [
                {"suite": row[0], "item": row[1], "owner": row[2], "contract": row[3], "waiting_for": row[4]}
                for row in blocked
            ],
            "gpu": dict(harness.gpu_state()[1]),
            "python": ".".join(str(piece) for piece in sys.version_info[:3]),
            "tier": tier,
            "tiers": {
                name: ledger[name] for name in TIER_ORDER if isinstance(ledger.get(name), dict)
            },
        }
        target = os.path.abspath(args.json)
        with open(target, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=1, sort_keys=True, ensure_ascii=True)
        stream.write("  json summary: %s\n" % target.replace("\\", "/"))

    if exceeded:
        return EXIT_BUDGET
    if not ok:
        return EXIT_FAILURES
    if verdict["blocks_green"]:
        stream.write("  exit %d: the run is green on rows but has no shipped asset evidence\n" % EXIT_ASSETS)
        return EXIT_ASSETS
    return EXIT_OK


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
