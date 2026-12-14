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
* the command line, entered as a function, audits the log it was handed.

The class that used to re-audit the round-7 bracket transcripts is retired with them. It read every
``docs/review/w8_bracket_*.log`` on disk -- 27 committed logs -- and re-derived each verdict from the
headline that log itself printed, so a transcript edited after the fact turned the suite red instead
of quietly keeping some report's sentence true. The documentation prune deleted ``docs/review``, which
left two of its cases skipping on absent evidence and the third passing over an empty list; nothing
in this file names that directory any more. The rule did not go with the transcripts: a cell named
``cut`` is still a claim about the guard rather than a measurement, and ``py tools/_run_audit.py
--gate`` keeps judging pinned log bodies on the numbers they print.

``tools/**`` stays off the import path (contract section 7, pinned by ``test_static_checks``),
so the module is loaded by path exactly the way ``test_gates_wired.py`` loads the naming and
ladder gates: one ``spec_from_file_location``, memoised, no child process.

Measured cost, in the delivered tier: ``suite test_run_audit 5 ms 5 pass 0 fail 0 error 0 skip``,
from ``py tests/selftest.py --quiet`` on 2026-12-14 (a standalone ``py -X utf8
tests/test_run_audit.py`` measures 0.015 s of case bodies inside a 0.119 s process, the difference
being a warm import). The CLI case is the only one that touches a temporary file. No case reads an
asset, starts a child process, or walks the tree, so
the module fits inside a guard it exists to police, which matters: a gate that only runs in ``--full``
is a gate the default tier cannot vouch for.

"""

from __future__ import annotations

import importlib.util
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TOOLS = os.path.join(ROOT, "tools")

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


if __name__ == "__main__":  # pragma: no cover
    unittest.main(verbosity=2)
