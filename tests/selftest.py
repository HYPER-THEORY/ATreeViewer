"""Single entry point for the whole ATreeViewer self test (owner dev4, contract section 7).

Run it from the worktree root::

    python tests/selftest.py              # synthetic assets, asset D, every CLI command
    python tests/selftest.py --full       # also decode assets A, B and C
    python tests/selftest.py --suite cli  # only the test_cli_end_to_end suite
    python tests/selftest.py --budget 90  # raise the wall clock guard
    python tests/selftest.py --list       # show what would run, run nothing
    python tests/selftest.py --quiet      # per suite summary only, no per item table

The default time budget is 45 seconds (contract section 9.4), measured from the first
step to the last. Exceeding it is a failure, not a warning: the exit code is 3. A
failing test gives 1, a harness or usage problem gives 2 and a clean run gives 0.

The default suite runs on the real reader, the real wgpu device and the real Qt
widgets: an unavailable driver or adapter is a failure, never a skip, and the frames
are measured pixel by pixel. Pass --quick to leave the shipped assets out of it.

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

#: Appended to the same child process so the demo also proves what it drew: a second
#: channel has to recolour the geometry, not just answer ok.
DEMO_PIXEL_LINES: Tuple[str, ...] = (
    "render 64 64 {png_normal}",
    "channel base_color",
    "render 64 64 {png_base}",
)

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
        "node and cluster summaries",
        "atreeviewer.core.resource",
        ("AtreeResource.node_summary", "AtreeResource.cluster_summary", "AtreeResource.default_representation"),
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


def header(stream, probe_gpu: bool = True) -> None:
    stream.write("ATreeViewer self test\n")
    stream.write("  worktree   %s\n" % ROOT.replace("\\", "/"))
    stream.write("  interpreter %s (%s)\n" % (os.path.basename(harness.python_exe()), sys.version.split()[0]))
    stream.write("  qt platform %s\n" % os.environ.get("QT_QPA_PLATFORM", "<unset>"))
    if not probe_gpu:
        stream.write("  gpu         not probed (--list)\n")
    else:
        ready, info = harness.gpu_state()
        if ready:
            stream.write("  gpu         %s [%s]\n" % (info.get("summary", "?") or "?", info.get("backend", "?")))
        else:
            stream.write("  gpu         UNAVAILABLE (%s) - contract 9.4 makes this a failure\n" % info.get("error", "?"))
    try:
        assets = harness.assets_dir()
        present = [name for name in ("A", "B", "C", "D") if harness.has_asset(name)]
        stream.write("  assets     %s [%s]\n" % (assets.replace("\\", "/"), ",".join(present) or "none"))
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
    """The documented end to end session on the real reader and the real GPU.

    Contract section 9.4: the default path may not use the bundled fallback reader or
    the stub renderer, and a frame is only accepted when the downloaded pixels say so.
    The pixel lines run in the same child process as the documented chain, so the
    evidence costs one device initialisation and nothing is skipped.
    """
    rows: List[List[Any]] = []
    asset = paths.get("default_lz4") or next(iter(paths.values()), "")
    if not asset or not os.path.isfile(asset):
        rows.append(["steps", "demo", "FAIL", 0.0, "no synthetic asset to load"])
        return rows
    png = harness.unique_path("demo.png", "png").replace("\\", "/")
    normal = harness.unique_path("demo_normal.png", "png").replace("\\", "/")
    base = harness.unique_path("demo_base.png", "png").replace("\\", "/")
    fields = {
        "asset": asset.replace("\\", "/"),
        "png": png,
        "png_normal": normal,
        "png_base": base,
    }
    lines = [line.format(**fields) for line in DEMO_LINES + DEMO_PIXEL_LINES] + ["quit"]
    started = time.perf_counter()
    try:
        replies, code, stderr = harness.run_cli(lines, budget=budget, timeout=30.0)
    except Exception as exc:
        ms = (time.perf_counter() - started) * 1000.0
        rows.append(["steps", "demo", "FAIL", round(ms, 1), "%s: %s" % (type(exc).__name__, exc)])
        return rows
    ms = (time.perf_counter() - started) * 1000.0
    if not quiet:
        stream.write("  demo session (python -m atreeviewer.cli --json-stdio, real device):\n")
        for line, reply in zip(lines, replies):
            stream.write("    -> %s\n" % line)
            stream.write("    <- %s\n" % json.dumps(reply, sort_keys=True)[:200])
    problems: List[str] = []
    notes: List[str] = []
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

    header(stream, probe_gpu=not args.list_only)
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
        stream.write("\n  contract members still owed\n")
        print_table(pending_rows(), ["capability", "probe", "state", "owner"], stream)
        return EXIT_OK

    step_rows: List[List[Any]] = []
    #: The steps row has to be comparable with the contract 10.8 allocation, so it
    #: times only the asset generation and the demo.  Measuring across run_suites
    #: made it the sum of every suite and hid where the wall clock actually went.
    steps_ms = 0.0
    assets_started = time.perf_counter()
    asset_rows, paths = step_assets(budget, args.refresh, stream)
    steps_ms += (time.perf_counter() - assets_started) * 1000.0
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
                "ok" if outcome.ok else "FAILED",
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
    stream.write(
        "\n  TOTAL %d pass, %d fail, %d error, %d skip (%d blocked) in %.2fs of the %.0fs budget\n"
        % (
            counts.get("PASS", 0),
            counts.get("FAIL", 0),
            counts.get("ERROR", 0),
            counts.get("SKIP", 0),
            len(blocked),
            total_ms / 1000.0,
            budget.limit,
        )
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
            "pending": [
                {"capability": row[0], "probe": row[1], "state": row[2], "owner": row[3]} for row in pending
            ],
            "blocked": [
                {"suite": row[0], "item": row[1], "owner": row[2], "contract": row[3], "waiting_for": row[4]}
                for row in blocked
            ],
            "gpu": dict(harness.gpu_state()[1]),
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
