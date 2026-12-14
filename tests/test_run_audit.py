"""The run-log honesty gate is called from inside the suite, not only from a command line.

Owner dev2, v4 round 7 task 2. ``tools/_run_audit.py`` decides whether a selftest log is
allowed to claim what its own TOTAL line claims. Until now the only reader of that log was
the person typing at the time, which is how a run cut off by the 50s guard came to be
reported, twice, as a green default tier: ``run_suites`` discards the results it never
returned, so the headline is rebuilt from the steps that survived and prints 0 fail under
suite lines that printed 1.

Three things are asserted here, in increasing order of what they cost:

* the tool's own pinned case table still behaves (``selfcheck``, no file reads);
* two sensitivity probes -- a failure removed from a headline, and selftest rewording its
  TOTAL line -- so the gate is shown to bite on the two ways it could go blind;
* the round-7 bracket evidence: every ``docs/review/w8_bracket_*.log`` present is re-audited
  against the numbers that log itself prints, which makes the committed logs and the report that
  cites them one fact rather than two. A cell named ``cut`` is not promised a truncation -- the
  guard stopped four of the five round-7 cells and missed the fifth by 0.43s -- so the file name is
  read as a configuration and the verdict is read from the headline. The forensic reports under
  ``docs/review`` were retired by the documentation prune, so this class now finds no logs and
  skips; the mechanism stays wired so any future bracket measurement dropped there is audited.

``tools/**`` stays off the import path (contract section 7, pinned by ``test_static_checks``),
so the module is loaded by path exactly the way ``test_gates_wired.py`` loads the naming and
ladder gates: one ``spec_from_file_location``, memoised, no child process.

Measured cost, in the delivered tier: ``suite test_run_audit 24 ms 8 pass 0 fail 0 error 0 skip``,
from ``py -X utf8 tests/selftest.py --quiet --budget 600`` on 2026-12-14 (a standalone run of this
module measures 0.058 s, the difference being a warm import). Most of it was the evidence class,
which used to read the 27 committed ``docs/review/w8_bracket_*.log`` files; the documentation prune
retained no forensic reports, so those two cases now skip and the class costs a directory glob. The
CLI case is the only one that touches a temporary file. No case reads an asset, starts a child
process, or walks the tree, so
the module fits inside a guard it exists to police, which matters: a gate that only runs in ``--full``
is a gate the default tier cannot vouch for.

"""

from __future__ import annotations

import glob
import importlib.util
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TOOLS = os.path.join(ROOT, "tools")
REVIEW = os.path.join(ROOT, "docs", "review")

_LOADED = {}  # type: dict


def _tool(name: str):
    """Load one ``tools/`` module into this process, once, without starting a child."""
    if name not in _LOADED:
        path = os.path.join(TOOLS, name + ".py")
        if not os.path.isfile(path):
            raise AssertionError("the gate %s is not in this checkout, so nothing proves the "
                                 "log was audited" % path)
        spec = importlib.util.spec_from_file_location("atreeviewer_gate_" + name, path)
        if spec is None or spec.loader is None:
            raise AssertionError("cannot load the gate at %s" % path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        _LOADED[name] = module
    return _LOADED[name]


def _read(path: str) -> str:
    with open(path, "r", encoding="utf-8", newline="") as handle:
        return handle.read()


class RunAuditSelfTest(unittest.TestCase):
    """The tool's own case table, called as a function."""

    @classmethod
    def setUpClass(cls):
        cls.audit = _tool("_run_audit")

    def test_the_tools_case_table_passes(self):
        problems = self.audit.selfcheck()
        self.assertEqual(problems, [], "the run audit gate is red: %s" % problems[:4])

    def test_the_case_table_is_not_empty(self):
        """A green verdict from zero cases is the failure mode this whole file is about."""
        self.assertGreaterEqual(len(self.audit.CASES), 8,
                                "the pinned case table shrank to %d, so the gate is asserting "
                                "almost nothing" % len(self.audit.CASES))
        verdicts = set(case["verdict"] for case in self.audit.CASES)
        for cls_name in (self.audit.VERDICT_GREEN, self.audit.VERDICT_RED,
                         self.audit.VERDICT_ABORTED, self.audit.VERDICT_LIE):
            self.assertIn(cls_name, verdicts, "no case pins %s anymore" % cls_name)


class RunAuditSensitivityTest(unittest.TestCase):
    """Two ways the gate could go blind, tried on purpose.

    Both probes start from the measured shape of a real run so the text they mutate is text
    selftest actually printed, not a shape invented here.
    """

    @classmethod
    def setUpClass(cls):
        cls.audit = _tool("_run_audit")

    def _body(self, name: str) -> str:
        case = next(case for case in self.audit.CASES if case["name"] == name)
        return case["log"]

    def test_a_headline_that_drops_a_failure_is_caught(self):
        """If the TOTAL line stops carrying what the suite lines printed, the log is a lie.

        This is the exact defect: the guard truncates, the caller discards the results, and
        the headline is rebuilt from what survived. Removing the bite here would make the
        gate agree with a log that says 0 fail under a line that says 1.
        """
        body = self._body("trip that still records a tier")
        report = self.audit.audit(body, exit_code=self.audit.EXIT_BUDGET)
        self.assertEqual(report["verdict"], self.audit.VERDICT_LIE)
        self.assertIn(self.audit.LIE_ROWS_NOT_HEADLINE, report["findings"])
        self.assertEqual(report["base"], self.audit.VERDICT_ABORTED,
                         "an honest truncation was mislabelled, so the classes are not "
                         "separable any more")

    def test_rewording_the_headline_is_caught_as_truncation(self):
        """If selftest stops printing the TOTAL line this tool knows, silence is ABORTED.

        dev5 owns the printing. A gate that silently stopped parsing it would report a
        completed verdict built out of nothing, which is worse than reporting the trip.
        """
        body = self._body("completed green, exit 0")
        self.assertIn("TOTAL", body)
        blinded = re.sub(r" {2}TOTAL ", "  SUMMARY ", body)
        report = self.audit.audit(blinded, exit_code=self.audit.EXIT_OK)
        self.assertEqual(report["headline"], None, "the old pattern still matches, so the "
                                                 "probe proves nothing")
        self.assertIn(report["verdict"], (self.audit.VERDICT_ABORTED, self.audit.VERDICT_LIE),
                      "a log with no readable headline was accepted as a completed verdict")


class RunAuditCliTest(unittest.TestCase):
    """The command line, entered as a function, because that is how a reader meets this tool.

    Pinned after the fact: the first version of the entry point passed ``sys.argv`` instead of
    ``sys.argv[1:]``, so ``py tools/_run_audit.py <log>`` silently audited the tool's own source
    as if it were a run log and printed a verdict for it. The assertion below is about the name in
    the first line, which is the only place that mistake was visible.
    """

    def test_a_named_log_is_the_log_that_gets_audited(self):
        import contextlib
        import io
        import tempfile

        module = _tool("_run_audit")
        with tempfile.TemporaryDirectory(prefix="w8-audit-") as room:
            path = os.path.join(room, "honest.log")
            with open(path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(module.GREEN_BODY)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = module.main([path])
            printed = out.getvalue()
        self.assertEqual(code, 0, "an honest log made the CLI exit %d: %s" % (code, printed[:200]))
        self.assertIn("log honest.log: verdict %s" % module.VERDICT_GREEN, printed.splitlines()[0],
                      "the CLI audited something other than the file it was handed")
        self.assertNotIn("_run_audit", printed, "the tool audited its own source again")


class RunAuditEvidenceTest(unittest.TestCase):
    """Any bracket log dropped under the evidence directory audits against itself.

    The round-7 logs and ``w8_bracket_measure.md`` were retired with the rest of
    ``docs/review``, so the class currently finds nothing to read and skips. What it holds is
    the rule, not the transcripts: re-derive the verdict from each log on disk, so a log edited
    after the fact turns the suite red instead of quietly keeping some report's sentence true.
    """

    @classmethod
    def setUpClass(cls):
        cls.audit = _tool("_run_audit")
        cls.logs = sorted(glob.glob(os.path.join(REVIEW, "w8_bracket_*.log")))

    def test_no_completed_log_disagrees_with_itself(self):
        completed = [path for path in self.logs
                     if re.search(r"_[ct]\d\.log$", os.path.basename(path))]
        if not completed:
            self.skipTest("no w8 completed log exists under the evidence directory")
        bad = []  # type: list
        for path in completed:
            report = self.audit.audit(_read(path))
            if report["verdict"] == self.audit.VERDICT_LIE:
                bad.append("%s: %s" % (os.path.basename(path), report["findings"]))
        self.assertEqual(bad, [], "a run that finished does not match its own lines: %s" % bad)

    def test_guard_cells_are_judged_on_their_own_numbers(self):
        """A ``cut`` cell is a claim about the guard, and the guard may or may not have fired.

        Four of the five round-7 cells named ``cut`` were stopped at 50s. The fifth printed
        ``49.57s of the 50s budget`` and finished, which is the same fact this whole suite exists
        to keep straight: the file name is not the measurement. So the assertion follows the log.
        A run the guard stopped may never read as a completed green; a run that fits its own
        budget is judged on its content, and the gate is not allowed to cry wolf on it.
        """
        cut = [path for path in self.logs
               if os.path.basename(path).endswith("_cut.log")]
        if not cut:
            self.skipTest("no w8 cut log exists under the evidence directory")
        stopped, fitted = [], []
        for path in cut:
            report = self.audit.audit(_read(path))
            headline = report["headline"]
            self.assertIsNotNone(headline,
                                 "%s: a guard cell that never printed a headline cannot say what "
                                 "budget it was run against" % os.path.basename(path))
            if report["abort_markers"] or headline["seconds"] >= headline["budget"]:
                stopped.append(os.path.basename(path))
                self.assertIn(report["verdict"],
                              (self.audit.VERDICT_LIE, self.audit.VERDICT_ABORTED),
                              "%s: the guard cut this run and the audit still reads it as a "
                              "completed verdict" % os.path.basename(path))
                self.assertNotEqual(report["base"], self.audit.VERDICT_GREEN,
                                    "%s: an unfinished run was classed green at the base level"
                                    % os.path.basename(path))
            else:
                fitted.append(os.path.basename(path))
                self.assertIn(report["verdict"],
                              (self.audit.VERDICT_GREEN, self.audit.VERDICT_RED),
                              "%s: the run spent %.2fs of the %.0fs it names, so calling it "
                              "unfinished would be the same lie in the other direction"
                              % (os.path.basename(path), headline["seconds"],
                                 headline["budget"]))
        if not stopped:
            self.skipTest("the guard stopped none of %s, so the truncation half of this case has "
                          "nothing to assert until a cell is cut off again" % ", ".join(fitted))

    def test_the_logs_record_the_budget_they_were_run_against(self):
        """A completed cell must state a budget it did not exceed, or it is not evidence.

        Reading the numbers back rather than trusting the file name is what keeps ``c1`` and
        ``c2`` meaningful if the driver's budget is ever lowered.
        """
        for path in [p for p in self.logs if re.search(r"_[ct]\d\.log$", os.path.basename(p))]:
            report = self.audit.audit(_read(path))
            headline = report["headline"]
            if headline is None:
                continue
            self.assertLess(headline["seconds"], headline["budget"],
                            "%s: the run spent %.2fs of a %.0fs budget, so it is a truncated "
                            "measurement no matter what its cell name says"
                            % (os.path.basename(path), headline["seconds"], headline["budget"]))


if __name__ == "__main__":  # pragma: no cover
    unittest.main(verbosity=2)
