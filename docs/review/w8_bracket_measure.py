"""Measure the round-7 bracket with runs that were actually completed.

The report is ``docs/review/w8_bracket_measure.md``. This is the machine that
produces the numbers in it, so that nobody has to trust a transcript that was
typed by hand. It exists because the default selftest tier stops at a 50s guard,
and a run that stops is not the same measurement as a run that finishes -- yet
the log of a stopped run prints a TOTAL line that reads like one. Every log this
driver writes is therefore pushed through ``tools/_run_audit.py`` before it is
allowed into the report, and the report says which of the two it is.

Five commits are in scope, each checked out into its own pristine worktree under
``worktrees/`` (gitignored, so the runs cannot dirty a delivered tree):

    2e39fa7  the commit the regression window is said to start after
    724b55f  mid window
    e11385d  the round-6 base, where 17 failures were reported
    fb6f327  main one commit before the round-7 base, the commit the 17 were quoted from
    4082ce3  the round-7 base, current main

For each of them this driver runs the default suite list twice with a budget high
enough that nothing is cut off (``c1``, ``c2``), and once with the guard left at
its shipped 50s (``cut``) so the honesty claim about the default tier is itself
measured rather than asserted.

Usage:
    py -X utf8 docs/review/w8_bracket_measure.py --all
    py -X utf8 docs/review/w8_bracket_measure.py --run e11385d c1
    py -X utf8 docs/review/w8_bracket_measure.py --run e11385d b70
    py -X utf8 docs/review/w8_bracket_measure.py --run 2e39fa7 ui150
    py -X utf8 docs/review/w8_bracket_measure.py --report matrix
    py -X utf8 docs/review/w8_bracket_measure.py --reelide
    py -X utf8 docs/review/w8_bracket_measure.py --check
    py -X utf8 docs/review/w8_bracket_measure.py --audit docs/review/w8_bracket_e11385d_cut.log

Cell names carry the configuration they were taken with, and every log records the budget its
own TOTAL line names: ``c1``/``c2`` are completed reps at ``HIGH_BUDGET``, ``cut`` is the
shipped 50s guard, ``b70``/``b150`` are the leader's budgets over the whole default suite list,
and ``ui150`` is one of those budgets with only the ``ui_docks`` suite selected. ``v150`` is
that same suite without ``--quiet``, the only cell shape that prints case names, so a claim
about named failures can be answered name by name.

``--all`` is the slow path (fifteen selftest invocations, sequential on purpose so
two runs never share the machine and skew each other's seconds). ``--report``,
``--reelide`` and ``--check`` read only the logs that are already on disk, so the
document can be regenerated, and its paths re-scrubbed, without running anything.
"""
from __future__ import annotations

import glob
import importlib.util
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
WORKSPACE = os.path.dirname(os.path.dirname(ROOT))

# commit -> (scratch worktree directory name, why it is in the bracket)
BRACKET = (
    ("2e39fa7", "_dev2_a_2e39", "the commit the window is claimed to start after"),
    ("724b55f", "_dev2_b_724b", "mid window"),
    ("e11385d", "_dev2_c_e113", "round-6 base: the 17 failures were reported here"),
    ("fb6f327", "_dev2_e_fb6f", "main one commit before the round-7 base: the exact commit the "
                                "17 failures were quoted from"),
    ("4082ce3", "_dev2_d_4082", "round-7 base, current main"),
)
CELLS = ("c1", "c2", "cut")
# 300s was enough on a quiet machine (the same tree completes in 66s). It was not enough at
# 22:34 with three other members' runs in flight: that cell spent 297.63s of 300s. The value is
# therefore settable, and every log records the budget its own TOTAL line names, so a raised
# number cannot be mistaken for the shipped guard.
HIGH_BUDGET = os.environ.get("W8_BUDGET", "300")
PREFIX = "w8_bracket_"
NOTE = re.compile(r"^ {6}(\S+): (.*)$")
WITNESS = re.compile(r"^ {2}load witness .*?\) (?P<ratio>\d+\.\d+)x stall .*? -- (?P<band>.*?)\s*$")
TOTALS = re.compile(r"^ {2}TOTAL ")


def log_path(commit, cell):
    return os.path.join(HERE, "%s%s_%s.log" % (PREFIX, commit, cell))


def elide(text):
    """Remove this machine's paths. Deterministic, and stated in the report.

    A selftest log names the worktree it ran in, the asset directory it read and,
    when a static check fires, the absolute path it is complaining about. None of
    that is a measurement, so it becomes a placeholder. The rest of every line is
    left exactly as the run printed it.
    """
    for native in (WORKSPACE.replace("/", os.sep), WORKSPACE):
        text = text.replace(native, "<WORKSPACE>")
    text = re.sub(r"[A-Za-z]:[\\/]{1,2}[Uu]sers[\\/]{1,2}\w*", "<HOME>", text)
    # an earlier capture of this driver elided only the drive-home prefix; re-eliding a log
    # that is already on disk must not leave the project path behind
    return text.replace("<HOME>/Desktop/Projects/PerLeafLab/ATreeViewer", "<WORKSPACE>")


def load_audit():
    """tools/_run_audit.py, without putting tools/** on the import path of anything else."""
    path = os.path.join(ROOT, "tools", "_run_audit.py")
    spec = importlib.util.spec_from_file_location("w8_run_audit", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def build_command(cell):
    """``cut`` = the shipped guard, ``b70`` = that guard at a named budget, else the high budget.

    ``ui150`` is the leader's isolation probe verbatim: one suite at a named budget, which is
    how a run distinguishes "this suite fails" from "the suite before it left something behind".
    """
    argv = [sys.executable, "-X", "utf8", "tests/selftest.py", "--quiet"]
    if cell == "cut":
        return argv
    if cell.startswith("v") and cell[1:].isdigit():
        # verbose, one suite: the only cell shape that prints case names, which is what a claim
        # about 17 named failures has to be checked against
        return [sys.executable, "-X", "utf8", "tests/selftest.py", "--budget", cell[1:],
                "--suite", "ui_docks"]
    if cell.startswith("ui") and cell[2:].isdigit():
        return argv + ["--budget", cell[2:], "--suite", "ui_docks"]
    if cell.startswith("b") and cell[1:].isdigit():
        return argv + ["--budget", cell[1:]]
    return argv + ["--budget", HIGH_BUDGET]


def run_cell(commit, cell):
    worktree = dict((c, w) for c, w, _ in BRACKET)[commit]
    cwd = os.path.join(os.path.dirname(ROOT), worktree)
    if not os.path.isdir(cwd):
        print("no worktree for %s at %s" % (commit, cwd))
        return None
    argv = build_command(cell)
    started = time.time()
    proc = subprocess.run(argv, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, encoding="utf-8")
    wall = time.time() - started
    body = (proc.stdout or "").replace("\r\n", "\n").replace("\r", "\n")
    header = "# command: %s %s\n# cwd: <WORKSPACE>/worktrees/%s\n# captured: a raw run, " \
             "only paths elided; the two indented lines at the end are added by " \
             "docs/review/%s\n" % (
                 os.path.basename(sys.executable), " ".join(argv[1:]), worktree,
                 os.path.basename(__file__))
    trailer = "  run exit %d\n  wall %.2f s\n" % (proc.returncode, wall)
    with open(log_path(commit, cell), "w", encoding="utf-8", newline="\n") as handle:
        handle.write(elide(header + body.rstrip("\n") + "\n\n" + trailer))
    audit = load_audit().audit(open(log_path(commit, cell), "r", encoding="utf-8").read())
    total = next((line.strip() for line in body.splitlines() if TOTALS.match(line)), "no TOTAL line")
    print("[%s %s] exit %d  wall %.1fs  audit %s  findings %d  %s"
          % (commit, cell, proc.returncode, wall, audit["verdict"], len(audit["findings"]), total))
    return proc.returncode


def logs():
    order = dict((commit, at) for at, (commit, _, _) in enumerate(BRACKET))
    found = []
    for path in sorted(glob.glob(os.path.join(HERE, PREFIX + "*.log"))):
        name = os.path.basename(path)[len(PREFIX):-len(".log")]
        commit, _, cell = name.rpartition("_")
        found.append((commit, cell, path))
    # chronological, not alphabetical: the point of the table is the window
    found.sort(key=lambda row: (order.get(row[0], len(order)), row[1]))
    return found


def read(path):
    with open(path, "r", encoding="utf-8", newline="") as handle:
        return handle.read()


def band_lines(text):
    return [(m.group("ratio"), m.group("band")) for m in (WITNESS.match(line) for line in
            text.splitlines()) if m]


def counts(row):
    return "%dp %df %de %ds" % (row["pass"], row["fail"], row["error"], row["skip"])


def total_line(text):
    hit = next((line.strip() for line in text.splitlines() if TOTALS.match(line)), None)
    return hit or "no TOTAL line: the run never printed one"


WALL = re.compile(r"^wall (\d+\.\d+) s$")


def emit_matrix(audit_module):
    print("every log this driver wrote, audited\n")
    print("commit   cell  exit  wall     verdict           findings  start witness / end witness")
    print("TOTAL line, abort markers, and the reason for any lie\n")
    for commit, cell, path in logs():
        text = read(path)
        parsed = audit_module.parse_log(text)
        report = audit_module.audit(text)
        bands = band_lines(text)
        wall = next((match.group(1) for line in text.splitlines()
                     if (match := WALL.match(line.strip()))), "?")
        exit_code = "?" if parsed["exit_code"] is None else parsed["exit_code"]
        print("%-8s  %-3s  %4s  %-8s  %-17s  %2d       %s"
              % (commit, cell, exit_code, wall + " s", report["verdict"],
                 len(report["findings"]),
                 ", ".join("%sx %s" % (ratio, band) for ratio, band in bands) or "no witness line"))
        print("    %s" % total_line(text))
        for marker in report["abort_markers"]:
            print("    abort marker: %s" % marker)
        for finding, detail in zip(report["findings"], report["details"]):
            print("    why: %s -- %s" % (finding, detail))


def emit_suites(audit_module):
    print("per-suite counts, one column per commit (first completed run)\n")
    order = [c for c, _, _ in BRACKET]
    grid = {}
    for commit in order:
        path = log_path(commit, "c1")
        if not os.path.exists(path):
            continue
        first = dict((row["name"], row) for row in audit_module.parse_log(read(path))["suites"])
        for name, row in first.items():
            grid.setdefault(name, {})[commit] = row
        other = log_path(commit, "c2")
        if os.path.exists(other):
            for row in audit_module.parse_log(read(other))["suites"]:
                known = first.get(row["name"])
                if known and (known["pass"], known["fail"], known["error"], known["skip"]) \
                        != (row["pass"], row["fail"], row["error"], row["skip"]):
                    print("# note %s c2 differs from c1 in %s: %s vs %s"
                          % (commit, row["name"], counts(known), counts(row)))
    print("suite                    " + "  ".join("%-13s" % c for c in order))
    for suite in sorted(grid):
        print("%-24s " % suite + "  ".join(
            "%-13s" % (counts(grid[suite][c]) if c in grid[suite] else "-") for c in order))
    print("\ncell text is pass/fail/error/skip as that suite's streamed line printed it.")


def emit_items(audit_module):
    print("every item named as failing, by commit and cell\n")
    for commit, cell, path in logs():
        report = audit_module.audit(read(path))
        names = report["failing_items"]
        print("%s %s: %d item(s) named as failing%s"
              % (commit, cell, len(names), ":" if names else " (none)"))
        for name in names:
            print("    %s" % name)


def finished(report):
    """Decide from the log's own numbers, not its file name, whether it ran to the end."""
    headline = report["headline"]
    if report["abort_markers"] or headline is None:
        return False
    return headline["seconds"] < headline["budget"]


def emit_window(audit_module):
    print("is the failure set the same at both ends of the window?\n")
    sets = {}
    for commit, cell, path in logs():
        report = audit_module.audit(read(path))
        if not finished(report):
            continue
        sets["%s %s" % (commit, cell)] = set(report["failing_items"])
    keys = sorted(sets)
    if not keys:
        print("no completed logs on disk")
        return
    base = keys[0]
    for key in keys:
        added = sorted(sets[key] - sets[base])
        gone = sorted(sets[base] - sets[key])
        print("%-12s vs %-12s  %d item(s)  identical to %s: %s"
              % (key, base, len(sets[key]), base, "yes" if not added and not gone else "no"))
        for name in added:
            print("    only in %s: %s" % (key, name))
        for name in gone:
            print("    only in %s: %s" % (base, name))


# The six classes docs/review/w7_leader_findings.md names as the 17 failures. Quoted from that
# document, not invented here, so the count below is an answer to a stated claim.
NAMED = ("TestThemedIcons", "TestHierarchyOutline", "TestMenuCheckBoxInset",
         "TestMaterialEditorGrid", "TestHudControlAlignment", "TestEmptyViewportResize")
CASE = re.compile(r"^test_\S+\s+(?P<item>[A-Za-z_]\w*\.[A-Za-z_]\w*)\s+"
                  r"(?P<state>PASS|FAIL|ERROR|SKIP)\b")
SLOWEST = re.compile(r"^slowest items\b")


def case_rows(path):
    """The streamed case rows of a verbose log, without the trailing ``slowest items`` table.

    selftest prints a slow case once while it runs and again in that table, so counting both
    would report 282 rows for a suite that ran 275 cases. Only the run's own observations are
    counted here; the table is a re-presentation of them.
    """
    rows = []
    for line in read(path).splitlines():
        stripped = line.strip()
        if SLOWEST.match(stripped):
            break
        match = CASE.match(stripped)
        if match:
            rows.append((match.group("item"), match.group("state")))
    return rows


def emit_names(audit_module):
    """Read the verbose cells back case by case, so a named failure is checked by name."""
    print("the classes the leader named, counted from the verbose (non --quiet) cells\n")
    print("a class with no line here was never collected, which is a different fact from passing")
    print("class                     " + "  ".join("%-14s" % c for c, _, _ in BRACKET))
    seen, verbose = {}, {}
    for commit, cell, path in logs():
        if not (cell.startswith("v") and cell[1:].isdigit()):
            continue
        verbose[commit] = (cell, path)
        tally = {}
        for name, state in case_rows(path):
            cls = name.split(".")[0]
            tally.setdefault(cls, {}).setdefault(state, 0)
            tally[cls][state] += 1
        seen[commit] = tally
    for cls in NAMED:
        cells = []
        for commit, _, _ in BRACKET:
            tally = seen.get(commit, {}).get(cls)
            if tally is None:
                cells.append("-")
                continue
            bad = sum(v for k, v in tally.items() if k != "PASS")
            cells.append("%d pass %d bad" % (tally.get("PASS", 0), bad))
        print("%-25s " % cls + "  ".join("%-14s" % c for c in cells))
    for commit, _, _ in BRACKET:
        if commit not in seen:
            continue
        cell, path = verbose[commit]
        rows = case_rows(path)
        bad = sorted(name for name, state in rows if state != "PASS")
        report = audit_module.audit(read(path))
        parsed = audit_module.parse_log(read(path))
        suite_pass = sum(row["pass"] + row["fail"] + row["error"] + row["skip"]
                         for row in parsed["suites"])
        headline = report["headline"]
        print("\n%s %s: %d streamed case row(s), %d distinct, %d not a pass%s"
              % (commit, cell, len(rows), len(set(name for name, _ in rows)), len(bad),
                 ":" if bad else " (none)"))
        for name in bad:
            print("    NOT PASS %s" % name)
        print("    suite rows carry %d case(s), the TOTAL line says %d pass: the %d extra are the "
              "run's own steps, not test cases"
              % (suite_pass, headline["pass"], headline["pass"] - suite_pass))


SECTIONS = ("matrix", "suites", "items", "window", "names")


def report(section="all"):
    audit_module = load_audit()
    print("w8 bracket report, generated by docs/review/%s from the logs on disk"
          % os.path.basename(__file__))
    if section in ("all", "matrix"):
        emit_matrix(audit_module)
    if section in ("all", "suites"):
        emit_suites(audit_module)
    if section in ("all", "items"):
        emit_items(audit_module)
    if section in ("all", "window"):
        emit_window(audit_module)
    if section in ("all", "names"):
        emit_names(audit_module)


def reelide():
    """Apply the current path elision to logs already on disk, without rerunning anything."""
    for commit, cell, path in logs():
        text = read(path)
        fresh = elide(text)
        if fresh != text:
            with open(path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(fresh)
        print("%s: %s, %d placeholder hit(s), %d remaining drive letter(s)"
              % (os.path.basename(path), "re-elided" if fresh != text else "already clean",
                 fresh.count("<WORKSPACE>") + fresh.count("<HOME>"),
                 len(re.findall(r"[A-Za-z]:[\\/]{1,2}[Uu]sers", fresh))))


def check():
    """The claims this driver makes about its own evidence.

    Judged from each log's numbers, so a cell named ``c1`` that turned out to be cut off cannot
    pass by keeping its name, and a ``b70`` probe is held to the same rule as any other run.
    """
    audit_module = load_audit()
    problems = []
    seen = set()
    for commit, cell, path in logs():
        seen.add((commit, cell))
        report = audit_module.audit(read(path))
        if finished(report):
            if report["verdict"] == audit_module.VERDICT_LIE:
                problems.append("%s %s: a run that finished does not match its own lines"
                                % (commit, cell))
        else:
            if report["base"] == audit_module.VERDICT_GREEN:
                problems.append("%s %s: an unfinished run classed green at the base level"
                                % (commit, cell))
        if cell == "cut" and finished(report):
            print("note %s cut: the shipped guard did not truncate this run" % commit)
    for commit, _, _ in BRACKET:
        for cell in CELLS:
            if (commit, cell) not in seen:
                problems.append("missing log: %s %s" % (commit, cell))
    print("bracket check: %d log(s) on disk, %d problem(s)" % (len(seen), len(problems)))
    for line in problems:
        print("  " + line)
    return 1 if problems else 0


def main(argv):
    if "--run" in argv:
        at = argv.index("--run")
        return 0 if run_cell(argv[at + 1], argv[at + 2]) is not None else 2
    if "--audit" in argv:
        path = argv[argv.index("--audit") + 1]
        audit_module = load_audit()
        for line in audit_module.report_lines(os.path.basename(path),
                                             audit_module.audit(read(path))):
            print(line)
        return 0
    if "--reelide" in argv:
        reelide()
        return 0
    if "--report" in argv:
        at = argv.index("--report")
        section = argv[at + 1] if at + 1 < len(argv) and argv[at + 1] in SECTIONS else "all"
        report(section)
        return 0
    if "--check" in argv:
        return check()
    for commit, _, _ in BRACKET:
        for cell in CELLS:
            if run_cell(commit, cell) is None:
                return 2
    print()
    return check()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
