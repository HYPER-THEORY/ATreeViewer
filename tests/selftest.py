"""Single entry point for the whole ATreeViewer self test (owner dev4, contract section 7).

Run it from the worktree root::

    python tests/selftest.py              # synthetic assets, asset D, every CLI command
    python tests/selftest.py --full       # also decode assets A, B and C
    python tests/selftest.py --suite cli  # only the test_cli_end_to_end suite
    python tests/selftest.py --budget 90  # raise the wall clock guard
    python tests/selftest.py --list       # show what would run, run nothing
    python tests/selftest.py --quiet      # per suite summary only, no per item table

The default time budget is 60 seconds, measured from the first step to the last.
Exceeding it is a failure, not a warning: the exit code is 3. A failing test gives
1, a harness or usage problem gives 2 and a clean run gives 0.

Nothing here imports pytest (contract section 7 forbids it), nothing writes outside
this worktree and every line of this file is ASCII.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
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

EXIT_OK = 0
EXIT_FAILURES = 1
EXIT_HARNESS = 2
EXIT_BUDGET = 3

#: The acceptance demo. {asset} and {png} are substituted at run time.
DEMO_LINES: Tuple[str, ...] = (
    "load {asset}",
    "select 0",
    "representations 0",
    "pick",
    "channel vertex_normal",
    "render 64 64 {png}",
    "stats",
)

#: Sibling modules the contract assigns to dev/1, dev/2 and dev/3. The CLI resolves
#: them lazily, so a missing one is a SKIP with an unlock condition, never a failure.
SUBSYSTEMS: Tuple[Tuple[str, str, str, str], ...] = (
    (
        "resource loader",
        "atreeviewer.core.resource",
        "class AtreeResource",
        "the CLI uses its own reader atreeviewer/cli/_fallback.py until dev/1 lands",
    ),
    (
        "camera",
        "atreeviewer.core.camera",
        "class",
        "the CLI uses atreeviewer/cli/_fallback.py OrbitCamera until dev/1 lands",
    ),
    (
        "channel provider",
        "atreeviewer.render.channels",
        "class or function",
        "the stub renderer colours points itself until dev/2 lands",
    ),
    (
        "gpu renderer",
        "atreeviewer.render.renderer",
        "class",
        "render uses atreeviewer/cli/_stub_renderer.py unless --renderer or dev/3 is present",
    ),
    (
        "device",
        "atreeviewer.render.device",
        "function get_device",
        "no wgpu device is created by the self test",
    ),
    (
        "gui",
        "atreeviewer.ui.main_window",
        "class MainWindow",
        "python -m atreeviewer starts the GUI only once dev/3 lands",
    ),
    (
        "application",
        "atreeviewer.app",
        "function run_gui",
        "python -m atreeviewer --cli works without it",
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
    parser.add_argument("--budget", type=float, default=harness.DEFAULT_BUDGET_S, help="wall clock limit in seconds")
    parser.add_argument("--full", action="store_true", help="also decode assets A, B and C and read every node")
    parser.add_argument("--quick", action="store_true", help="skip the shipped assets entirely")
    parser.add_argument("--refresh", action="store_true", help="rewrite the synthetic assets instead of reusing them")
    parser.add_argument("--no-demo", dest="demo", action="store_false", help="skip the end to end JSON demo step")
    parser.add_argument("--quiet", action="store_true", help="do not print the per item timing table")
    parser.add_argument("--list", action="store_true", dest="list_only", help="list suites and exit")
    parser.add_argument("--json", metavar="PATH", help="also write a machine readable summary to PATH")
    parser.set_defaults(demo=True)
    return parser


# -----------------------------------------------------------------------------
# reporting helpers
# -----------------------------------------------------------------------------


def header(stream) -> None:
    stream.write("ATreeViewer self test\n")
    stream.write("  worktree   %s\n" % ROOT.replace("\\", "/"))
    stream.write("  interpreter %s (%s)\n" % (os.path.basename(harness.python_exe()), sys.version.split()[0]))
    try:
        assets = harness.assets_dir()
        present = [name for name in ("A", "B", "C", "D") if harness.has_asset(name)]
        stream.write("  assets     %s [%s]\n" % (assets.replace("\\", "/"), ",".join(present) or "none"))
    except Exception as exc:  # pragma: no cover - only on a broken checkout
        stream.write("  assets     not found (%s)\n" % exc)


def subsystem_rows() -> List[List[str]]:
    import importlib

    rows: List[List[str]] = []
    for label, dotted, member, note in SUBSYSTEMS:
        status = "ABSENT"
        try:
            module = importlib.import_module(dotted)
        except Exception:
            module = None
        if module is not None:
            found = getattr(module, member.split()[-1], None)
            if found is not None:
                status = "PRESENT"
            else:
                status = "PARTIAL"
                note = "%s is missing from %s" % (member, dotted)
        rows.append([label, dotted, status, note])
    return rows


def print_table(rows: Sequence[Sequence[Any]], headers: Sequence[str], stream, limit: int = 0) -> None:
    shown = list(rows)[:limit] if limit else list(rows)
    harness.table(shown, headers, stream)
    if limit and len(rows) > limit:
        stream.write("  ... %d more\n" % (len(rows) - limit))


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


def step_demo(budget: harness.Budget, paths: Dict[str, str], stream, quiet: bool) -> List[List[Any]]:
    """The documented end to end session, one JSON reply per line."""
    rows: List[List[Any]] = []
    asset = paths.get("default_lz4") or next(iter(paths.values()), "")
    if not asset or not os.path.isfile(asset):
        rows.append(["steps", "demo", "FAIL", 0.0, "no synthetic asset to load"])
        return rows
    png = harness.unique_path("demo.png", "png").replace("\\", "/")
    lines = [line.format(asset=asset.replace("\\", "/"), png=png) for line in DEMO_LINES] + ["quit"]
    started = time.perf_counter()
    try:
        replies, code, stderr = harness.run_cli(lines, args=["--stub-renderer"], budget=budget)
    except Exception as exc:
        ms = (time.perf_counter() - started) * 1000.0
        rows.append(["steps", "demo", "FAIL", round(ms, 1), "%s: %s" % (type(exc).__name__, exc)])
        return rows
    ms = (time.perf_counter() - started) * 1000.0
    if not quiet:
        stream.write("  demo session (python -m atreeviewer.cli --json-stdio):\n")
        for line, reply in zip(lines, replies):
            stream.write("    -> %s\n" % line)
            stream.write("    <- %s\n" % json.dumps(reply, sort_keys=True)[:200])
    problems: List[str] = []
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
    rows.append(["steps", "demo", "PASS" if not problems else "FAIL", round(ms, 1), "; ".join(problems)[:200]])
    return rows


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

    header(stream)
    budget = harness.Budget(args.budget, "selftest")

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
        return EXIT_OK

    step_rows: List[List[Any]] = []
    steps_started = time.perf_counter()
    asset_rows, paths = step_assets(budget, args.refresh, stream)
    step_rows.extend(asset_rows)

    suites = harness.discover(args.suite or None)
    if not suites:
        stream.write("\n  no suite matched --suite %s\n" % ", ".join(args.suite))
        return EXIT_HARNESS

    stream.write("\n  running %d suite(s) with a %.0fs budget\n" % (len(suites), budget.limit))
    results: List[harness.SuiteResult] = []
    ok = True
    exceeded = False
    try:
        results, ok = harness.run_suites(suites, budget, stream)
    except harness.BudgetExceeded as exc:
        exceeded = True
        stream.write("\n  BUDGET EXCEEDED: %s\n" % exc)
    except Exception as exc:  # pragma: no cover - harness itself broke
        stream.write("\n  HARNESS ERROR: %s: %s\n" % (type(exc).__name__, exc))
        traceback.print_exc(file=stream)
        return EXIT_HARNESS

    if paths and args.demo and not exceeded:
        demo_rows = step_demo(budget, paths, stream, args.quiet)
        step_rows.extend(demo_rows)
        ok = ok and all(row[2] == "PASS" for row in demo_rows)

    steps_ms = (time.perf_counter() - steps_started) * 1000.0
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
                "ok" if outcome.ok else "FAILED",
            ]
            for outcome in results
        ]
        + [["steps", str(sum(1 for row in step_rows if row[2] == "PASS")), str(sum(1 for row in step_rows if row[2] == "FAIL")), str(sum(1 for row in step_rows if row[2] == "ERROR")), "0", "%.0f" % steps_ms, "see above"]],
        ["suite", "pass", "fail", "error", "skip", "ms", "state"],
        stream,
    )

    stream.write("\n  subsystems (SKIP means a sibling module has not landed yet)\n")
    print_table(subsystem_rows(), ["role", "module", "state", "note"], stream)

    total_ms = budget.elapsed() * 1000.0
    stream.write(
        "\n  TOTAL %d pass, %d fail, %d error, %d skip in %.2fs of the %.0fs budget\n"
        % (counts.get("PASS", 0), counts.get("FAIL", 0), counts.get("ERROR", 0), counts.get("SKIP", 0), total_ms / 1000.0, budget.limit)
    )
    if budget.exceeded():
        stream.write("  the budget was exceeded, this run fails\n")
        exceeded = True

    if args.json:
        payload = {
            "ok": bool(ok and not exceeded),
            "total_ms": round(total_ms, 1),
            "budget_s": budget.limit,
            "counts": counts,
            "suites": [
                {
                    "name": outcome.name,
                    "ms": round(outcome.elapsed, 1),
                    "passed": outcome.passed,
                    "failed": outcome.failed,
                    "errored": outcome.errored,
                    "skipped": outcome.skipped,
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
            "python": ".".join(str(part) for part in sys.version_info[:3]),
        }
        target = os.path.abspath(args.json)
        with open(target, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=1, sort_keys=True, ensure_ascii=True)
        stream.write("  json summary: %s\n" % target.replace("\\", "/"))

    if exceeded:
        return EXIT_BUDGET
    if not ok:
        return EXIT_FAILURES
    return EXIT_OK


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
