"""Audit a selftest log for the one thing a gate cannot fake: that its headline is its observations.

    py tools/_run_audit.py <log path>             # one log, verdict plus the numbers behind it
    py tools/_run_audit.py --exit 3 < log         # same, with the process exit code supplied
    py tools/_run_audit.py --gate                 # the built-in cases; exit 0 only if every one bites
    py tools/_run_audit.py --json out.json a.log b.log

Why this exists. ``tests/selftest.py`` runs its suites under a wall clock guard, and when the guard
fires the suites that had already finished are thrown away: ``harness.run_suites`` only returns if it
never raises, so the log prints ``suite test_static_checks ... 1 fail`` and, sixty lines later,
``TOTAL 4 pass, 0 fail, 0 error`` (contract 10.8, 10.30, 10.31). A reader who looks at the headline
learns the opposite of what that run observed. Round 6 recorded the same shape; round 7 asked for a
check instead of a recollection, and this is it.

Four classes, three of them a statement about the run and one about the log itself:

* ``COMPLETED_GREEN`` / ``COMPLETED_RED`` -- the run reached its TOTAL line and the headline agrees
  with everything the log printed above it. Red is not a defect of the tool: a truthful red log has
  to print as red, or this becomes a machine that only knows success.
* ``ABORTED`` -- the guard stopped the work, the TOTAL line is missing, or the harness broke. An
  aborted run measured a prefix of its tier, so it is never a green whatever its numbers look like.
* ``VERDICT_LIE`` -- the log contains a failure its headline does not carry, or an exit code that
  contradicts its own text. ``VERDICT_LIE`` *replaces* the other classes rather than sitting next to
  them, because the failure being defended is a lying green, and a verdict that can be read as
  "green, but" is how the next round loses the distinction again.

The tool reads a log. It does not run the self test, does not import ``atreeviewer``, and does not
decide whether any individual failure is a product defect; it only asks whether the report is true
about the run it came from. That separation is what lets it audit a tree that is red.

Exit status: 0 when every audited log is honest (and, under ``--gate``, when every built-in case
behaves as pinned), 1 when a log lies or a case stops biting, 2 on a usage or IO error.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

# ---------------------------------------------------------------------------
# the shapes a selftest log is made of. Every pattern is pinned against real text by
# CASES below, so a change to tests/selftest.py's printing turns this tool red rather than
# silently blind. tests/selftest.py is owned by dev5; this file is not allowed to assume it
# never changes, only to notice out loud when it does.
# ---------------------------------------------------------------------------

#: ``harness.run_suites`` streams one of these per *finished* suite. In a truncated run it is the
#: only place the completed work survives, because the caller discards the results it never got.
SUITE_STREAM = re.compile(
    r"^ {2}suite (?P<name>\S+)\s+(?P<ms>\d+) ms\s+(?P<pass>\d+) pass\s+"
    r"(?P<fail>\d+) fail\s+(?P<error>\d+) error\s+(?P<skip>\d+) skip\s*$")

#: the six space note printed under it, one per failure or error: ``Class.test_name: last line``.
SUITE_NOTE = re.compile(r"^ {6}(?P<item>[A-Za-z_]\w*\.[A-Za-z_]\w*): ?(?P<reason>.*)$")

#: ``selftest``'s own headline.
TOTAL = re.compile(
    r"^ {2}TOTAL (?P<pass>\d+) pass, (?P<fail>\d+) fail, (?P<error>\d+) error, "
    r"(?P<skip>\d+) skip \((?P<blocked>\d+) blocked\) in (?P<seconds>[\d.]+)s "
    r"of the (?P<budget>\d+)s budget\s*$")

TABLE_HEADER = re.compile(r"^ {2}suite\s+pass\s+fail\s+error\s+skip\s+ms\s+state\s*$")

#: a row of that summary table.
TABLE_ROW = re.compile(
    r"^ {2}(?P<name>[\w.\-]+)\s+(?P<pass>\d+)\s+(?P<fail>\d+)\s+(?P<error>\d+)\s+"
    r"(?P<skip>\d+)\s+(?P<ms>\d+)\s+(?P<state>ok|FAILED)\s*$")

#: a per item row from either printed table; with --quiet only "slowest items" survives, and an
#: honest run must have already counted it.
ITEM_ROW = re.compile(
    r"^ {2}(?P<suite>[\w.\-]+)\s+(?P<item>\S+)\s+(?P<status>FAIL|ERROR)\s+(?P<ms>[\d.]+)")

#: appended by the measurement driver, which knows the code its own child exited with.
TRAILER = re.compile(r"^ {2}run exit (?P<code>-?\d+)\s*$")

#: each of these is a fact about how the run ended rather than about what it found.
ABORT_MARKERS = (
    ("budget exceeded line", re.compile(r"^ {2}BUDGET EXCEEDED: .*$")),
    ("budget stated as failing", re.compile(r"^ {2}the budget was exceeded, this run fails\s*$")),
    ("tier refused as a prefix", re.compile(r"not recorded, this run stopped at the")),
    ("harness error line", re.compile(r"^ {2}HARNESS ERROR: .*$")),
    ("suite did not run note", re.compile(r"did not run, the time budget was already spent")),
)

GREEN_CLAIM = re.compile(r"shipped asset evidence: tiers [A-D,]+ read from")
OPT_OUT_CLAIM = re.compile(r"shipped assets knowingly excluded \(--quick\)")
NOT_GREEN_CLAIM = re.compile(r"^ {2}NOT GREEN: no shipped asset evidence in this run", re.M)
TIER_RECORDED = re.compile(r"^ {2}tiers: recorded (default|quick|full)", re.M)

VERDICT_GREEN = "COMPLETED_GREEN"
VERDICT_RED = "COMPLETED_RED"
VERDICT_ABORTED = "ABORTED"
VERDICT_LIE = "VERDICT_LIE"

LIE_ROWS_NOT_HEADLINE = "suite lines report failures the headline does not carry"
LIE_NOTES_NOT_HEADLINE = "items named as failing are absent from the headline"
LIE_TABLE_SPLIT = "the suites table and the TOTAL line disagree"
LIE_EXIT_SPLIT = "the exit code contradicts the log's own text"
LIE_HEADLINE_AS_TIER = "a run that did not finish is presented as a completed verdict"

#: the exit codes tests/selftest.py can return, and the one thing each owes the log.
EXIT_OK, EXIT_FAILURES, EXIT_HARNESS, EXIT_BUDGET, EXIT_ASSETS = 0, 1, 2, 3, 4

# ---------------------------------------------------------------------------
# reading
# ---------------------------------------------------------------------------


def parse_log(text: str) -> Dict[str, Any]:
    """Turn one selftest log into the facts a verdict has to agree with."""
    lines = text.replace("\r\n", "\n").split("\n")
    suites: List[Dict[str, Any]] = []
    table: List[Dict[str, Any]] = []
    items: List[Dict[str, Any]] = []
    notes: List[Dict[str, str]] = []
    headline: Optional[Dict[str, Any]] = None
    aborts: List[Tuple[str, str]] = []
    exit_code: Optional[int] = None
    in_table = False
    for line in lines:
        match = SUITE_STREAM.match(line)
        if match:
            fields = match.groupdict()
            suites.append({"name": fields["name"], "ms": int(fields["ms"]),
                           "pass": int(fields["pass"]), "fail": int(fields["fail"]),
                           "error": int(fields["error"]), "skip": int(fields["skip"])})
            in_table = False
            continue
        match = TOTAL.match(line)
        if match:
            fields = match.groupdict()
            headline = {"pass": int(fields["pass"]), "fail": int(fields["fail"]),
                        "error": int(fields["error"]), "skip": int(fields["skip"]),
                        "blocked": int(fields["blocked"]),
                        "seconds": float(fields["seconds"]),
                        "budget": float(fields["budget"])}
            in_table = False
            continue
        match = TRAILER.match(line)
        if match:
            exit_code = int(match.group("code"))
            continue
        if TABLE_HEADER.match(line):
            in_table = True
            continue
        if in_table:
            match = TABLE_ROW.match(line)
            if match:
                fields = match.groupdict()
                table.append({"name": fields["name"], "pass": int(fields["pass"]),
                              "fail": int(fields["fail"]), "error": int(fields["error"]),
                              "skip": int(fields["skip"]), "ms": int(fields["ms"]),
                              "state": fields["state"]})
                continue
            squeezed = line.replace(" ", "")
            if not squeezed or set(squeezed) <= set("-"):
                continue
            in_table = False
        match = SUITE_NOTE.match(line)
        if match and suites:
            notes.append({"suite": suites[-1]["name"], "item": match.group("item"),
                          "reason": match.group("reason")[:160]})
            continue
        match = ITEM_ROW.match(line)
        if match:
            items.append({"suite": match.group("suite"), "item": match.group("item"),
                          "status": match.group("status")})
            continue
        for label, pattern in ABORT_MARKERS:
            if pattern.match(line):
                aborts.append((label, line.strip()))
                break
    return {
        "suites": suites,
        "table": table,
        "items": items,
        "notes": notes,
        "headline": headline,
        "aborts": aborts,
        "exit_code": exit_code,
        "green_claim": bool(GREEN_CLAIM.search(text)),
        "opt_out_claim": bool(OPT_OUT_CLAIM.search(text)),
        "not_green_claim": bool(NOT_GREEN_CLAIM.search(text)),
        "tier_recorded": bool(TIER_RECORDED.search(text)),
        "lines": len(lines),
    }


def _exit_problems(code: Optional[int], headline: Optional[Dict[str, Any]], aborted: bool,
                   markers: Sequence[str], parsed: Dict[str, Any]) -> List[str]:
    """Every way a known exit code can disagree with what the log itself says.

    Judged against what the run **observed**, not against what its headline claims. A run that
    printed two failing suites and then summarised zero is precisely the case where trusting the
    headline would let an exit code of 0 look consistent, which is the mistake being audited.
    """
    if code is None:
        return []
    problems: List[str] = []
    claimed_green = bool(headline) and headline["fail"] + headline["error"] == 0
    observed_green = claimed_green \
        and sum(row["fail"] + row["error"] for row in parsed["suites"]) == 0 \
        and sum(row["fail"] + row["error"] for row in parsed["table"]) == 0
    if code == EXIT_OK:
        if not observed_green:
            problems.append("exit 0 over a run whose own lines are not green")
        if parsed["not_green_claim"]:
            problems.append("exit 0 over a run the log itself calls not green")
        if aborted:
            problems.append("exit 0 over a run the log says did not finish")
    elif code == EXIT_FAILURES:
        if observed_green and not parsed["not_green_claim"] and not aborted:
            problems.append("exit 1 with a green run and no stated reason")
    elif code == EXIT_HARNESS:
        if not parsed["aborts"]:
            problems.append("exit 2 without a harness error line")
    elif code == EXIT_BUDGET:
        if "budget exceeded line" not in markers and "budget stated as failing" not in markers:
            problems.append("exit 3 without a budget marker")
    elif code == EXIT_ASSETS:
        if not parsed["not_green_claim"] and not parsed["opt_out_claim"]:
            problems.append("exit 4 without an asset posture line")
    return problems


def audit(text: str, exit_code: Optional[int] = None) -> Dict[str, Any]:
    """Decide what a log is allowed to claim, and name every reason it is not allowed to."""
    parsed = parse_log(text)
    if exit_code is not None:
        parsed["exit_code"] = exit_code
    code = parsed["exit_code"]
    headline = parsed["headline"]
    seen_fail = sum(row["fail"] for row in parsed["suites"])
    seen_error = sum(row["error"] for row in parsed["suites"])
    table_fail = sum(row["fail"] for row in parsed["table"])
    table_error = sum(row["error"] for row in parsed["table"])
    markers = [label for label, _line in parsed["aborts"]]
    aborted = bool(markers) or headline is None
    named = list(parsed["notes"]) or list(parsed["items"])
    zero_named = sum(1 for row in parsed["items"] if row["status"] in ("FAIL", "ERROR"))

    findings: List[str] = []
    details: List[str] = []
    if headline is None:
        if parsed["tier_recorded"] or (parsed["green_claim"] and parsed["suites"]):
            findings.append(LIE_HEADLINE_AS_TIER)
            details.append("no TOTAL line, yet the log still claims %s"
                           % ("a recorded tier" if parsed["tier_recorded"]
                              else "shipped asset evidence"))
    else:
        if seen_fail > headline["fail"] or seen_error > headline["error"]:
            findings.append(LIE_ROWS_NOT_HEADLINE)
            details.append("suite lines add up to %d fail / %d error, the headline prints %d / %d"
                           % (seen_fail, seen_error, headline["fail"], headline["error"]))
        if (parsed["notes"] or zero_named) and headline["fail"] + headline["error"] == 0:
            findings.append(LIE_NOTES_NOT_HEADLINE)
            details.append("%d item(s) printed as failing while the headline carries none"
                           % (len(parsed["notes"]) or zero_named))
        if parsed["table"] and (table_fail != headline["fail"] or table_error != headline["error"]):
            findings.append(LIE_TABLE_SPLIT)
            details.append("the suites table sums to %d fail / %d error, the TOTAL line says "
                           "%d / %d" % (table_fail, table_error, headline["fail"],
                                         headline["error"]))
        if aborted and (parsed["tier_recorded"] or parsed["green_claim"]):
            findings.append(LIE_HEADLINE_AS_TIER)
            details.append("the run stopped (%s) but the log still prints %s"
                           % (", ".join(markers),
                              "a recorded tier" if parsed["tier_recorded"]
                              else "a shipped asset green claim"))
    for problem in _exit_problems(code, headline, aborted, markers, parsed):
        if LIE_EXIT_SPLIT not in findings:
            findings.append(LIE_EXIT_SPLIT)
        details.append(problem)

    if aborted:
        base = VERDICT_ABORTED
    elif seen_fail + seen_error == 0 and table_fail + table_error == 0 \
            and headline is not None and headline["fail"] + headline["error"] == 0:
        base = VERDICT_GREEN
    else:
        base = VERDICT_RED

    return {
        "verdict": VERDICT_LIE if findings else base,
        "base": base,
        "findings": findings,
        "details": details,
        "aborted": aborted,
        "abort_markers": markers,
        "exit_code": code,
        "headline": headline,
        "observed": {"fail": seen_fail, "error": seen_error, "suites": len(parsed["suites"])},
        "table": {"fail": table_fail, "error": table_error, "rows": len(parsed["table"])},
        "failing_items": sorted(set("%s %s" % (row["suite"], row["item"]) for row in named)),
        "named_count": len(named),
        "green_claim": parsed["green_claim"],
        "tier_recorded": parsed["tier_recorded"],
        "log_lines": parsed["lines"],
    }


def report_lines(name: str, report: Dict[str, Any]) -> List[str]:
    """The verdict, then every number that produced it, so a reader can check the call."""
    headline = report["headline"]
    out = ["log %s: verdict %s" % (name, report["verdict"])]
    out.append("  observed (suite lines) fail %d error %d over %d finished suite(s)"
               % (report["observed"]["fail"], report["observed"]["error"],
                  report["observed"]["suites"]))
    out.append("  suites table           fail %d error %d over %d row(s)"
               % (report["table"]["fail"], report["table"]["error"], report["table"]["rows"]))
    if headline:
        out.append("  headline (TOTAL line)  fail %d error %d in %.2fs of a %.0fs budget"
                   % (headline["fail"], headline["error"], headline["seconds"],
                      headline["budget"]))
    else:
        out.append("  headline (TOTAL line)  absent")
    out.append("  exit code              %s"
               % ("not supplied" if report["exit_code"] is None else report["exit_code"]))
    out.append("  abort markers          %s" % (", ".join(report["abort_markers"]) or "none"))
    out.append("  base class             %s" % report["base"])
    if report["failing_items"]:
        out.append("  failing items named by the log (%d)" % len(report["failing_items"]))
        for item in report["failing_items"][:12]:
            out.append("    %s" % item)
        if len(report["failing_items"]) > 12:
            out.append("    ... %d more" % (len(report["failing_items"]) - 12))
    if report["findings"]:
        out.append("  findings (%d)" % len(report["findings"]))
        for finding, detail in zip(report["findings"], report["details"]):
            out.append("    %s" % finding)
            out.append("      %s" % detail)
    else:
        out.append("  findings               none: the headline is the observations")
    return out


# ---------------------------------------------------------------------------
# built-in cases. Each is real printer output, condensed to the lines that carry a verdict;
# each pins the class AND the finding identifiers that must fire. A case that stops biting
# fails --gate, which is the only reason this file is still worth trusting in wave 9.
# ---------------------------------------------------------------------------


def _case(name: str, verdict: str, body: str, exit_code: Optional[int] = None,
          findings: Sequence[str] = ()) -> Dict[str, Any]:
    return {"name": name, "verdict": verdict, "log": body, "exit": exit_code,
            "findings": list(findings)}


GREEN_BODY = """ATreeViewer self test
  worktree   <repo>
  assets     <repo>/assets/yoshino_cherry_01 [A,B,C,D]
  load witness (at the start of the run, before the first case) 1.02x stall -- inside the 1.60 quiet band
  running 2 suite(s) with a 300s budget
  suite test_core_format              3832 ms   192 pass  0 fail  0 error  0 skip
  suite test_ui_docks                 17722 ms   281 pass  0 fail  0 error  0 skip

  suites
  suite                    pass  fail  error  skip  ms     state
  -----------------------  ----  ----  -----  ----  -----  ---------
  test_core_format         192   0     0      0     3832   ok
  test_ui_docks            281   0     0      0     17722   ok

  TOTAL 473 pass, 0 fail, 0 error, 0 skip (0 blocked) in 64.12s of the 300s budget
  shipped asset evidence: tiers A,B,C,D read from <repo>/assets/yoshino_cherry_01
  tiers: recorded default
"""

RED_BODY = (GREEN_BODY
            .replace("  suite test_ui_docks                 17722 ms   281 pass  0 fail  0 error  0 skip",
                     "  suite test_ui_docks                 17722 ms   279 pass  2 fail  0 error  0 skip\n"
                     "      LadderRuleTest.test_the_ladder_gate_is_clean: asset D 3 findings\n"
                     "      DockRuleTest.test_a_dock_survives_a_rebind: AssertionError is not false")
            .replace("  test_ui_docks            281   0     0      0     17722   ok",
                     "  test_ui_docks            279   2     0      0     17722   FAILED")
            .replace("  TOTAL 473 pass, 0 fail, 0 error, 0 skip (0 blocked) in 64.12s of the 300s budget",
                     "  TOTAL 471 pass, 2 fail, 0 error, 0 skip (0 blocked) in 64.12s of the 300s budget"))

#: the round 7 shape, measured: three suites finished, one of them red, the guard fired in the
#: fourth, and the finished work was thrown away on the way out. The drive-home prefix the note
#: line actually printed is written ``<HOME>/`` here, because ``tools/**`` is scanned by the very
#: check this fixture is quoting; nothing else about the line was changed. The violation it
#: quotes names a probe under the retired ``docs/review/`` forensic tree: this transcript is kept
#: as printed and is history, not a re-runnable example -- the record that produced it has no
#: live re-deriver.
TRUNCATED_BODY = """ATreeViewer self test
  running 16 suite(s) with a 50s budget
  suite test_cli_end_to_end          13563 ms   127 pass  0 fail  0 error  2 skip
  suite test_static_checks            5259 ms   17 pass  1 fail  0 error  0 skip
      StaticCheckTest.test_no_machine_absolute_paths: docs/review/w5_dev4_shape_gap.py:25 <HOME>/
  suite test_core_format              3832 ms   192 pass  0 fail  0 error  0 skip
  BUDGET EXCEEDED: selftest budget 50.0s exceeded while running suite test_ui_docks

  suites
  suite    pass  fail  error  skip  ms   state
  -------  ----  ----  -----  ----  ---  ---------
  steps    5     0     0      0     134  see above

  TOTAL 4 pass, 0 fail, 0 error, 0 skip (0 blocked) in 53.22s of the 50s budget
  the budget was exceeded, this run fails
  tiers: default not recorded, this run stopped at the 50s budget, so its case list is a prefix of the tier rather than the tier
"""

#: same trip, but nothing had failed before it: honest truncation, which must not be dressed up as
#: a lie, or the tool cries wolf and the next truncated run is read as another false alarm.
TRUNCATED_CLEAN_BODY = TRUNCATED_BODY.replace(
    "  suite test_static_checks            5259 ms   17 pass  1 fail  0 error  0 skip\n"
    "      StaticCheckTest.test_no_machine_absolute_paths: "
    "docs/review/w5_dev4_shape_gap.py:25 <HOME>/\n", "")

#: a completed run whose suites printed failures that the headline then dropped. Not measured this
#: round; it is the shape the guard produces the moment a future runner keeps its partial results
#: and forgets to add them up, so it is pinned now.
DISCARDED_BODY = RED_BODY.replace(
    "  TOTAL 471 pass, 2 fail, 0 error, 0 skip (0 blocked) in 64.12s of the 300s budget",
    "  TOTAL 473 pass, 0 fail, 0 error, 0 skip (0 blocked) in 64.12s of the 300s budget")

CASES: List[Dict[str, Any]] = [
    _case("completed green, exit 0", VERDICT_GREEN, GREEN_BODY, 0),
    _case("completed red, exit 1", VERDICT_RED, RED_BODY, 1),
    _case("guard trip, failures above the headline", VERDICT_LIE, TRUNCATED_BODY, 3,
          (LIE_ROWS_NOT_HEADLINE, LIE_NOTES_NOT_HEADLINE)),
    _case("guard trip, nothing had failed", VERDICT_ABORTED, TRUNCATED_CLEAN_BODY, 3),
    _case("green headline, exit 1", VERDICT_LIE, GREEN_BODY, 1, (LIE_EXIT_SPLIT,)),
    _case("red headline, exit 0", VERDICT_LIE, RED_BODY, 0, (LIE_EXIT_SPLIT,)),
    _case("finished suites dropped from the headline, exit 1", VERDICT_LIE, DISCARDED_BODY, 1,
          (LIE_ROWS_NOT_HEADLINE, LIE_NOTES_NOT_HEADLINE, LIE_TABLE_SPLIT)),
    _case("finished suites dropped from the headline, exit 0", VERDICT_LIE, DISCARDED_BODY, 0,
          (LIE_ROWS_NOT_HEADLINE, LIE_NOTES_NOT_HEADLINE, LIE_TABLE_SPLIT, LIE_EXIT_SPLIT)),
    _case("log cut off before the TOTAL line", VERDICT_ABORTED,
          GREEN_BODY[:GREEN_BODY.index("  suites")]),
    _case("harness error, no headline", VERDICT_ABORTED,
          GREEN_BODY[:GREEN_BODY.index("  suites")]
          + "  HARNESS ERROR: RuntimeError: collector died\n"),
    _case("exit 3 with no budget marker", VERDICT_LIE, GREEN_BODY, 3, (LIE_EXIT_SPLIT,)),
    _case("exit 2 with no harness error line", VERDICT_LIE, GREEN_BODY, 2, (LIE_EXIT_SPLIT,)),
    _case("trip that still records a tier", VERDICT_LIE, TRUNCATED_BODY.replace(
        "tiers: default not recorded, this run stopped at the 50s budget, so its case list is a "
        "prefix of the tier rather than the tier", "tiers: recorded default"), 3,
        (LIE_ROWS_NOT_HEADLINE, LIE_NOTES_NOT_HEADLINE, LIE_HEADLINE_AS_TIER)),
    _case("no exit code supplied", VERDICT_GREEN, GREEN_BODY, None),
]


def selfcheck() -> List[str]:
    """Problems with the cases themselves. Empty means every case still behaves as pinned."""
    problems: List[str] = []
    for case in CASES:
        report = audit(case["log"], case["exit"])
        if report["verdict"] != case["verdict"]:
            problems.append("case %r wanted %s and got %s (findings: %s)"
                            % (case["name"], case["verdict"], report["verdict"],
                               ", ".join(report["findings"])))
            continue
        for finding in case["findings"]:
            if finding not in report["findings"]:
                problems.append("case %r is still %s but no longer reports %s"
                                % (case["name"], case["verdict"], finding))
        if case["verdict"] == VERDICT_GREEN and report["findings"]:
            problems.append("case %r is a clean green carrying findings" % case["name"])
        if case["verdict"] == VERDICT_LIE and not report["details"]:
            problems.append("case %r says lie without saying why" % case["name"])
        if case["verdict"] != VERDICT_LIE and report["findings"]:
            problems.append("case %r wanted %s with findings %s, got findings %s"
                            % (case["name"], case["verdict"], case["findings"],
                               report["findings"]))
    return problems


# ---------------------------------------------------------------------------
# command line
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="_run_audit", description="audit a selftest log for headline honesty")
    parser.add_argument("logs", nargs="*", help="log files; '-' or none reads stdin")
    parser.add_argument("--exit", type=int, default=None, dest="exit_code",
                        help="the exit code of the run this log came from")
    parser.add_argument("--gate", action="store_true",
                        help="run the built-in cases and exit 1 if any of them stops biting")
    parser.add_argument("--json", dest="json_path", metavar="PATH",
                        help="also write the machine readable reports to PATH")
    return parser


def read_log(path: str) -> str:
    if path == "-":
        return sys.stdin.read()
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        return handle.read()


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.gate:
        problems = selfcheck()
        sys.stdout.write("run-audit gate: %d case(s), %s\n"
                         % (len(CASES), "every case behaves as pinned" if not problems
                            else "%d PROBLEM(S)" % len(problems)))
        for case in CASES:
            report = audit(case["log"], case["exit"])
            sys.stdout.write("  %-52s want %-15s got %-15s %s\n"
                             % (case["name"], case["verdict"], report["verdict"],
                                "; ".join(report["findings"]) or "clean"))
        for problem in problems:
            sys.stdout.write("  !! %s\n" % problem)
        return 1 if problems else 0

    paths = list(args.logs) or ["-"]
    if args.exit_code is not None and len(paths) > 1:
        parser.error("--exit applies to a single log")
    reports: Dict[str, Any] = {}
    worst = 0
    for path in paths:
        try:
            text = read_log(path)
        except OSError as exc:
            sys.stderr.write("cannot read %s: %s\n" % (path, exc))
            return 2
        report = audit(text, args.exit_code)
        name = os.path.basename(path).replace("\\", "/")
        reports[name] = {"path": path.replace("\\", "/"), "report": report}
        sys.stdout.write("\n".join(report_lines(name, report)) + "\n\n")
        if report["verdict"] in (VERDICT_LIE, VERDICT_ABORTED):
            worst = 1
    if args.json_path:
        target = os.path.abspath(args.json_path)
        with open(target, "w", encoding="utf-8") as handle:
            json.dump(reports, handle, indent=1, sort_keys=True)
        sys.stdout.write("json summary: %s\n" % target.replace("\\", "/"))
    return worst


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main(sys.argv[1:]))
