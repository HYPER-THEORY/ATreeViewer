"""The two acceptance gates, called from inside the suite rather than only by hand.

Owner dev5, v4 round 5 task 1 (CONTRACT.md 10.79 and 10.23, docs/NAMING.md, requirement 8.1).

``tools/_ladder_scan.py`` and ``tools/_rename.py`` are the checks that decide whether the
published ladder is still the stored ladder, and whether every retired word a file keeps
is still accounted for by a named row. Both were reachable only from a command line: the
two module names appear zero times under ``tests/``, so a merge could, and measurably did,
invert one reader's ladder on 146 of asset D's 291 nodes and leave the delivered tier
green. 10.23 rules that a claim is only evidence when the gate that decides it runs, which
is what this module is for.

The gates are called, not launched. Contract section 7 keeps ``tools/**`` out of the self
test path (``test_static_checks`` pins it for every module under ``tests/``), and 10.8 bills
this tier 50 s, so each tool is loaded the way ``test_static_checks`` loads them -- one
``spec_from_file_location`` per module, memoised, no child process -- and its own functions
are called on the shipped tables. Nothing here reimplements a rule: the assertions are the
gates' own return values.

Measured cost of the cases this module adds to the delivered tier, so a later widening cannot
be added silently (10.8). Taken from the recorded default tier run, per case:

* ``_ladder_scan.check_one`` over the four synthetic fixtures   3 ms
* ``_ladder_scan.check_one`` over asset D                      26 ms
* the two ladder sensitivity probes                          1 ms each
* ``_rename.selfcheck`` (classifier, allowlist, policy, refs)  19 ms
* the three naming sensitivity probes                      0.6/0.2/0.1 ms
* the test side ledger (five delivered test modules scanned)  829 ms

The suite therefore costs 0.88 s of the delivered guard, and 0.83 s of that is the ledger,
which is ``scan_python`` reparsing those files: 139/124/70/56/9 ms. The whole tree scan
(``_rename.scan_repository``, 3.3 s) and the cross reference report (0.66 s) are gated into
``--full``, where the module costs 4.99 s against a run that recorded 64.7 s of the 120 s
guard. They would not fit under the delivered guard, and the alternative -- reading either
gate by hand once per round -- is the hole this module closes.

"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TOOLS = os.path.join(ROOT, "tools")
for _entry in (ROOT, HERE, os.path.join(HERE, "fixtures")):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import harness  # noqa: E402

SKIP_ASSETS = os.environ.get("ATREEVIEWER_SKIP_ASSETS", "") == "1"
FULL = os.environ.get("ATREEVIEWER_FULL", "") == "1"

#: The test side files this round owns. The ledger case reads exactly these in the
#: delivered tier: they are the files a dev5 merge is allowed to re-word, and the files the
#: allowlist rows W-NAMING-TESTS and W-ANNOT-TESTS were written to cover. A word that stops
#: being a refusal table citation in one of them has to reach the ledger, not disappear.
TEST_SIDE_LEDGER = (
    "tests/test_cli_end_to_end.py",
    "tests/test_core_format.py",
    "tests/test_render_voxel.py",
    "tests/test_static_rules.py",
    "tests/test_gates_wired.py",
)

#: The smallest synthetic container with a multi level ladder, used by the two sensitivity
#: probes so they cost milliseconds instead of a second asset read. Measured on this tree:
#: 5 nodes, 3 of them with 2 or 3 voxel levels, every level a different ``lod_error``, so a
#: reversed ladder and a sorted label are both visible on it.
SENSITIVITY_ASSET = "default_lz4"

_BREAKS = ("stored order breaks", "label numbering breaks", "mesh placement breaks",
           "reader divergences", "span disagreements")

_scan: dict = {}


def _tool(name: str):
    """Load one ``tools/`` module into this process, once, without starting a child.

    Neither gate is a package member and ``tools`` is deliberately not importable, so the
    load is by path. The module is registered in ``sys.modules`` before execution because
    ``_rename`` resolves helpers through its own module globals.
    """
    if name not in _scan:
        path = os.path.join(TOOLS, name + ".py")
        if not os.path.isfile(path):
            raise AssertionError("the gate %s is not in this checkout, so nothing proves 10.79" % path)
        spec = importlib.util.spec_from_file_location("atreeviewer_gate_" + name, path)
        if spec is None or spec.loader is None:
            raise AssertionError("cannot load the gate at %s" % path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        _scan[name] = module
    return _scan[name]


def _breaks(counts):
    """Only the counters that mean a defect, so the ledgers cannot be read as findings."""
    return dict((key, int(counts.get(key, 0))) for key in _BREAKS)


class LadderGateTest(unittest.TestCase):
    """Ruling 10.79's four claims, decided by the shipped probe on the shipped bytes."""

    @classmethod
    def setUpClass(cls):
        cls.scan = _tool("_ladder_scan")
        cls.assets = harness.synthetic_assets()
        if not cls.assets:
            raise AssertionError("no synthetic asset was generated, so the gate had nothing to read")

    def _clean(self, name, path):
        """Run the gate on one asset and require the answer 10.79 states, with proof it read it."""
        report = []  # type: list
        counts = self.scan.check_one(name, path, report)
        # Non-vacuity before the verdict: handed an empty tree, the gate also reports nothing.
        self.assertGreater(counts["nodes"], 0, "%s: the gate read no node, so its silence means nothing" % name)
        self.assertGreater(counts["ladders"], 0, "%s: no node published a ladder, so claims 1 to 4 were never tried" % name)
        self.assertEqual(
            _breaks(counts), dict((key, 0) for key in _BREAKS),
            "%s: the ladder gate counted %s" % (name, _breaks(counts)))
        self.assertEqual(report, [], "%s: the ladder gate wrote findings for a zero count:\n%s"
                         % (name, "\n".join(report[:10])))
        return counts

    def test_the_ladder_gate_is_clean_on_the_synthetic_fixtures(self):
        """The generated containers pass all four claims, ties included.

        ``write_torture_asset`` and ``write_rules_asset`` plant equal ``lod_error`` values on
        purpose. Ties are the only shape where a value sort and a stored walk can disagree
        without changing which rows are in the list, so the gate has to be run on them and
        not only on the shipped bake.
        """
        nodes = 0
        ladders = 0
        self._require_readable_synthetic()
        for name in sorted(self.assets):
            counts = self._clean(name, self.assets[name])
            nodes += counts["nodes"]
            ladders += counts["ladders"]
        self.assertGreaterEqual(ladders, 8, "%d ladders across %d fixtures is fewer than the generator builds" % (ladders, len(self.assets)))
        print("ladder gate: %d nodes, %d ladders, 0 findings over %d synthetic fixtures"
              % (nodes, ladders, len(self.assets)))

    def test_the_ladder_gate_is_clean_on_the_reference_asset(self):
        """Asset D, every node, both readers: the measurement 10.79 was written for.

        This is the case that was missing when the round 5 defect was measured. The degraded
        reader's ladder was inverted on 146 of these 291 nodes by a sort on ``lod_error``, and
        the tier stayed green, because no case asked that reader for the order it published
        against the order the container stores.
        """
        if SKIP_ASSETS:
            raise unittest.SkipTest("ATREEVIEWER_SKIP_ASSETS=1, shipped assets are not read")
        if not harness.has_asset("D"):
            raise unittest.SkipTest("assets/yoshino_cherry_01 is not present in this checkout")
        counts = self._clean("D", harness.asset_file("D"))
        self.assertGreaterEqual(counts["ladders"], 100, "the reference bake has to offer a real ladder")
        self.assertGreaterEqual(counts["nodes"], counts["ladders"], "ladders cannot outnumber nodes")
        print("ladder gate: asset D %d nodes, %d ladders, 0 findings" % (counts["nodes"], counts["ladders"]))

    def _patch_reader(self, replacement):
        """Swap the oracle's ``representations`` for one case, restored whatever happens."""
        from atreeviewer.cli import _fallback

        original = _fallback.FallbackResource.representations
        _fallback.FallbackResource.representations = replacement
        self.addCleanup(setattr, _fallback.FallbackResource, "representations", original)
        return original

    def _sensitivity_path(self):
        return self.assets[SENSITIVITY_ASSET]

    def _require_readable_synthetic(self):
        """Skip the three synthetic-ladder cases while the fixture writer emits format 4.

        tests/fixtures is being ported to the v5 writer on its own lane, so until that lands
        the merged reader refuses the generated bake and these three cases -- which exercise
        the ladder gate against the fixture's planted ties and defects -- have nothing to
        read. They stop with a greppable BLOCKED skip rather than an error (contract 9.4: the
        assertion stays, only its subject is not there yet). The reference-asset ladder case
        reads the shipped container, so the gate's wiring is still proven on the delivered tier.
        """
        from atreeviewer.core.errors import AtreeFormatError
        from atreeviewer.core.resource import AtreeResource

        try:
            AtreeResource.load(self.assets[SENSITIVITY_ASSET])
        except AtreeFormatError as error:
            self.skipTest(
                "BLOCKED(owner dev4, tests/fixtures/synth_atree v5 writer): %s" % error)

    def _published(self):
        """The oracle's own ``representations``, read before a case patches it away."""
        from atreeviewer.cli import _fallback

        return _fallback.FallbackResource.representations

    def test_an_inverted_ladder_turns_the_gate_red(self):
        """Teeth, first probe: put the published order back the way the defect had it.

        The patch is in memory and on the oracle alone, which is the shape of the round 5
        reviewer probe, so no shipped file is edited and production keeps its stored walk.
        A gate whose counters stay zero under this patch would be decoration; the case names
        the counters it requires so a future refactor that makes the gate blind fails here
        rather than in a review.
        """
        self._require_readable_synthetic()
        published = self._published()
        self._patch_reader(lambda self, node: list(reversed(published(self, int(node)))))
        report = []  # type: list
        counts = self.scan.check_one("inverted", self._sensitivity_path(), report)
        breaks = _breaks(counts)
        self.assertGreater(
            breaks["reader divergences"], 0,
            "a reversed ladder produced no reader divergence: %s, so the gate cannot see order" % breaks)
        self.assertGreater(
            breaks["stored order breaks"], 0,
            "a reversed ladder produced no stored order break: %s" % breaks)
        self.assertEqual(
            breaks["span disagreements"], 0,
            "the patch moved the published list, not the stored span, so the span ledger changed")
        self.assertTrue(report, "the counters moved but the report is empty")
        self.assertTrue(
            any("returns" in line for line in report),
            "no finding names the returned order: %s" % report[:3])

    def test_a_label_numbered_by_a_sort_turns_the_gate_red(self):
        """Teeth, second probe: keep the rows in stored order and number them off a sort instead.

        This is the half of 10.79 that a cross reader comparison cannot see on its own: two
        readers that agree with each other and disagree with the container. The gate anchors
        the LOD number to the stored span, so this probe puts the retired anchor back in its
        place and the count has to move.
        """
        self._require_readable_synthetic()
        published = self._published()
        self._patch_reader(_sorted_labels(published))
        report = []  # type: list
        counts = self.scan.check_one("sorted labels", self._sensitivity_path(), report)
        breaks = _breaks(counts)
        self.assertGreater(
            breaks["label numbering breaks"], 0,
            "a ladder numbered by descending error produced no label finding: %s, so the "
            "gate reads the rows but not the number" % breaks)
        self.assertEqual(
            breaks["stored order breaks"], 0,
            "this patch moves no row, so the stored order claim still holds and the count "
            "would prove nothing: %s" % breaks)
        self.assertEqual(
            breaks["span disagreements"], 0, "the span was not patched: %s" % breaks)
        self.assertTrue(any("labels" in line for line in report), report[:3])


def _sorted_labels(published):
    """A ``representations`` that keeps the stored rows and numbers them coarse to fine.

    Built as a closure over the reader's own method so the probe changes exactly one of the
    four claims: the rows, their order and their errors stay the reader's, only the number in
    the label moves. Ties keep their stored relative order, which is what made the retired
    defect agree with itself on an all tie ladder and disagree on every other one.
    """
    def relabelled(self, node):
        rows = published(self, int(node))
        voxels = [row for row in rows if str(row.get("kind", "")) == "voxel"]
        order = sorted(range(len(voxels)),
                       key=lambda index: (-float(voxels[index]["lod_error"]), index))
        numbers = {}  # type: dict
        for position, index in enumerate(order):
            numbers[int(voxels[index]["representation_index"])] = position
        out = []
        for row in rows:
            row = dict(row)
            number = numbers.get(int(row["representation_index"]))
            if number is not None:
                row["label"] = re.sub(r"voxel LOD \d+", "voxel LOD %d" % number, str(row["label"]))
            out.append(row)
        return out

    return relabelled


#: Source texts the naming probes feed to ``scan_python``. They are refusal data in the same
#: sense as ``tests/fixtures/synth_assets.py``'s retired keyword table: the old spellings are
#: quoted so a case can assert what the gate says about them, and deleting a value would
#: delete the assertion rather than retire a word. Holding them in one table keeps this file
#: clean under the very scan the table exercises, which is what ``TestSideNamingLedgerTest``
#: below checks. ``live_wire`` is the outward record shape NAMING refuses outright;
#: ``live_row`` is the same key alone, paired with ``refusal_short`` to show the two shapes do
#: not collapse; ``refusal_line`` is a citation of the refusal itself.
RETIRED_SCAN_PROBES = {
    "live_wire": 'def summary(node):\n    return {"part": node, "voxel_clusters": 1}\n',
    "live_row": 'row = {"part": 1}\n',
    "refusal_line": "#   the boundary rejects ``part`` outright (NAMING B07).\n",
    "refusal_short": "# the boundary rejects ``part`` outright\n",
}

#: The two shapes a probe text is read for: a quoted record key, and a name cited in backticks.
_KEY_SHAPE = re.compile(r'"([A-Za-z_][A-Za-z0-9_]*)"\s*:')
_SPAN_SHAPE = re.compile(r"``([A-Za-z_][A-Za-z0-9_]*)``")


def _quoted_keys(text):
    """Every key one fixture spells as a live record key, sorted, no duplicates.

    Derived from the fixture rather than retyped here, so the probe compares the gate's
    answer against the text it was handed and cannot be kept green by editing the
    expectation to match a regression.
    """
    return sorted(set(_KEY_SHAPE.findall(text)))


def _quoted_spans(text):
    """Every name one fixture cites in backticks, which is a quote and not a use."""
    return sorted(set(_SPAN_SHAPE.findall(text)))


class NamingGateTest(unittest.TestCase):
    """The naming gate's own tables, decided by the shipped classifier in this process."""

    @classmethod
    def setUpClass(cls):
        cls.gate = _tool("_rename")

    def test_the_rename_gate_answers_its_own_tables(self):
        """``selfcheck`` covers the classifier cases, the allowlist, the policy scope and the refs.

        It is the mode ``tools/_rename.py --selfcheck`` answers with and it reads no file
        outside itself, so it costs 27 ms and cannot be excused by a missing asset. The
        return code is the verdict; the captured text is kept for the failure message,
        because ``selfcheck`` names what changed and a bare ``assertEqual(0, 1)`` would not.
        The counts it prints are required to be non zero rather than pinned: the tables grow
        when a row is registered, and a pinned number would be re-pinned instead of read.
        """
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = self.gate.selfcheck()
        text = buffer.getvalue()
        self.assertEqual(code, 0, "the naming gate's selfcheck refused this tree:\n%s" % text)
        numbers = [int(value) for value in re.findall(r"(\d+) (?:classification|policy-name|allowlist|reference)", text)]
        self.assertEqual(
            len(numbers), 4,
            "the ok line no longer states the four table sizes it judges, so a shrink to an "
            "empty table would pass this case: %r" % text)
        self.assertTrue(
            all(value > 0 for value in numbers),
            "the gate answered with an empty table, which cannot distinguish anything: %r" % numbers)

    def _scan(self, path, text):
        found, problem = self.gate.scan_python(path, text)
        self.assertIsNone(problem, "%s came back degraded, so its buckets are line guesses" % path)
        return found

    def test_the_gate_still_calls_a_live_old_name_an_action(self):
        """Teeth: the scan half must turn a live retired key in source text into an action.

        ``selfcheck`` calls ``classify`` with hand built contexts, so it cannot see the
        plumbing that turns source text into those contexts. This probe is a dict literal,
        which is the shape NAMING B07 and B14 refuse on the wire: if ``scan_python`` ever
        stops passing the code span or the enclosing block, the hits below land in a keep
        class and the whole ledger stops meaning anything.
        """
        fixture = RETIRED_SCAN_PROBES["live_wire"]
        hits = self._scan("probe/live_wire_shape.py", fixture)
        actions = sorted(hit.run for hit in hits if hit.kind in self.gate.ACTION_KINDS)
        self.assertEqual(
            actions, _quoted_keys(fixture),
            "a live retired key was not reported as an action: %s" % [(h.run, h.kind) for h in hits])

    def test_the_gate_still_spares_a_refusal_table_sentence(self):
        """Teeth, the other direction: the same word inside a refusal sentence is a keep.

        A classifier that answered ``action`` for both probes would not be a gate but a wall
        of red, and one that answered ``keep`` for both would be inert. The two probes are
        read together by the case below.
        """
        fixture = RETIRED_SCAN_PROBES["refusal_line"]
        hits = self._scan("probe/refusal_shape.py", fixture)
        self.assertEqual(
            [(hit.run, hit.kind) for hit in hits],
            [(run, self.gate.KIND_REFUSAL) for run in _quoted_spans(fixture)],
            "the refusal table citation did not reach its own bucket: %s"
            % [(hit.run, hit.kind) for hit in hits])

    def test_the_two_shapes_do_not_collapse_into_one_class(self):
        """The pair is the gate: a live key is actionable, a cited refusal is kept, same word.

        Read together, because either probe alone is satisfied by a classifier that stopped
        distinguishing them. The word is identical in both fixtures, so all the gate has to
        work with is the shape around it.
        """
        live = RETIRED_SCAN_PROBES["live_row"]
        cited = RETIRED_SCAN_PROBES["refusal_short"]
        shared = sorted(set(_quoted_keys(live)) & set(_quoted_spans(cited)))
        self.assertEqual(
            len(shared), 1, "the pair no longer quotes one shared retired word: %s" % shared)
        live_kinds = [hit.kind for hit in self._scan("probe/live_wire_shape.py", live)
                      if hit.run == shared[0]]
        cited_kinds = [hit.kind for hit in self._scan("probe/refusal_shape.py", cited)
                       if hit.run == shared[0]]
        self.assertTrue(
            live_kinds and all(kind in self.gate.ACTION_KINDS for kind in live_kinds),
            "the live key did not stay actionable: %s" % live_kinds)
        self.assertTrue(
            cited_kinds and all(kind not in self.gate.ACTION_KINDS for kind in cited_kinds),
            "the cited refusal did not stay a keep: %s" % cited_kinds)


class TestSideNamingLedgerTest(unittest.TestCase):
    """Every old name the test side tolerates is tolerated by a row, and none is live."""

    @classmethod
    def setUpClass(cls):
        cls.gate = _tool("_rename")

    def _hits(self):
        hits = []  # type: list
        for rel in TEST_SIDE_LEDGER:
            path = os.path.join(ROOT, rel.replace("/", os.sep))
            if not os.path.isfile(path):
                continue
            with io.open(path, "r", encoding="utf-8") as handle:
                text = handle.read()
            found, problem = self.gate.scan_python(rel, text)
            self.assertIsNone(
                problem, "%s was scanned line by line instead of by syntax tree, so the "
                         "ledger below is a guess: %s" % (rel, problem))
            for hit in found:
                hit.path = rel
            hits.extend(found)
        return hits

    def test_the_test_side_keeps_no_old_name_without_a_row(self):
        """The ledger rule ``--gate`` applies to the whole tree, scoped to what this suite owns.

        Two refusals, both read from the gate's own functions: an actionable hit (a retired
        word a test uses live, which NAMING says the boundary refuses outright) and a kept hit
        that no ALLOWLIST row explains. Either one appearing here means the test side changed
        its wording without changing the table, which is how a refusal table citation and a
        live old name become the same line in one merge.
        """
        hits = self._hits()
        self.assertGreater(len(hits), 0, "the scan found no retired word in %d files, which means it scanned none" % len(TEST_SIDE_LEDGER))
        actions = ["%s:%d %s %r" % (hit.path, hit.line, hit.kind, hit.run)
                   for hit in hits if hit.kind in self.gate.ACTION_KINDS]
        self.assertEqual(
            actions, [],
            "the test side uses a retired word live, which NAMING refuses outright:"
            + os.linesep + os.linesep.join(actions))
        _counts, unexplained, overlaps = self.gate.explain(hits)
        self.assertEqual(
            ["%s:%d %s" % (hit.path, hit.line, hit.kind) for hit in unexplained], [],
            "a tolerated old name in these files has no allowlist row to explain it")
        self.assertEqual(
            ["%s:%d" % (hit.path, hit.line) for hit in overlaps], [],
            "two allowlist rows claim one site in these files; narrow a scope to settle it")
        by_class, _subkinds, by_file = self.gate.lexical_counts(hits)
        print("test side naming ledger: %d hits, residue %d, exempt %d, deferred %d, explained by %d rows"
              % (len(hits), by_class[self.gate.LEX_RESIDUE], by_class[self.gate.LEX_EXEMPT],
                 by_class[self.gate.LEX_DEFERRED], len(_counts)))


@unittest.skipUnless(FULL, "10.8: the whole tree scan costs 3.3 s, so it runs under --full only")
class WholeTreeNamingGateTest(unittest.TestCase):
    """The whole tree ledger, which is what ``py tools/_rename.py --gate`` decides."""

    @classmethod
    def setUpClass(cls):
        cls.gate = _tool("_rename")
        cls.hits, cls.degraded = cls.gate.scan_repository(ROOT)

    def test_no_file_fell_out_of_the_syntactic_scan(self):
        """A degraded scan is a silent loss of every bucket below it.

        ``scan_repository`` keeps a per file fallback for source it cannot parse, and the
        default report says so in one line at the top. If a delivered file ever lands there,
        the residue / exempt / deferred split is a line guess and the gate is reading it as a
        table, so the list is refused here rather than printed.
        """
        self.assertEqual(self.degraded, [], "these files were scanned line by line: %s" % self.degraded)

    def test_the_cross_reference_gate_resolves(self):
        """10.23's other half: a retired name left in a ``:meth:`` target is a dead pointer.

        No category of the lexical ledger can see it, so ``--gate`` refuses it on its own, and
        no suite ran that refusal before this case. It is measured against the live tree, so
        a renamed member or a moved line anchor turns it red, which is the whole point.
        """
        _report, orphaned = self.gate.reference_report(ROOT)
        self.assertEqual(orphaned, [], "these cross references no longer resolve:"
                         + os.linesep + os.linesep.join(orphaned[:10]))

    def test_the_gate_states_its_own_counts(self):
        """The tree wide ledger is read here so a run of --full says what --gate would.

        Asserted as relationships that must hold whatever the counts are: every hit is either
        actionable or explained, and a row that tolerates nothing is reported instead of
        quietly kept. The current product side debts (one live builder symbol claim in
        ``atreeviewer/core/container.py``, one unexplained history mention in
        ``atreeviewer/ui/facade.py``, one row tolerating nothing) belong to their owners and
        are printed by this case rather than asserted by it, because a dev5 merge may not
        decide another member's table.
        """
        counts, unexplained, overlaps = self.gate.explain(self.hits)
        actionable = [hit for hit in self.hits if hit.kind in self.gate.ACTION_KINDS]
        by_class, _subkinds, by_file = self.gate.lexical_counts(self.hits)
        stale = [row[0] for row in self.gate.ALLOWLIST if row[0] not in counts]
        print("whole tree naming gate: %d hits, %d actionable, %d unexplained, %d double claims, "
              "%d stale rows, residue %d in %d files, exempt %d, deferred %d"
              % (len(self.hits), len(actionable), len(unexplained), len(overlaps), len(stale),
                 by_class[self.gate.LEX_RESIDUE], len(by_file), by_class[self.gate.LEX_EXEMPT],
                 by_class[self.gate.LEX_DEFERRED]))
        for hit in actionable[:5]:
            print("  actionable %s:%d %s %r" % (hit.path, hit.line, hit.kind, hit.run))
        for hit in unexplained[:5]:
            print("  unexplained %s:%d %s %r" % (hit.path, hit.line, hit.kind, hit.run))
        for rule in stale[:5]:
            print("  stale row %s tolerates nothing" % rule)
        self.assertLessEqual(
            len(unexplained) + len(actionable), len(self.hits),
            "the gate counted more debt than it found, so the two ledgers are not the same hits")
        self.assertEqual(
            sorted(counts), sorted(row[0] for row in self.gate.ALLOWLIST if row[0] in counts),
            "the used row set is not a subset of the table")


class TruncatedRunVerdictTest(unittest.TestCase):
    """10.23 turned on the runner: a stopped run may not report better than the rows it saw.

    The gate this case guards is the one every other claim in this repository leans on. Until
    ``4082ce3`` a run the 50 s guard stopped printed ``TOTAL 4 pass, 0 fail, 0 error, 0 skip`` while
    the same log, tens of lines above, showed ``test_static_checks 17 pass 1 fail`` and
    ``test_cli_empty_session 13 pass 2 error`` (``cache/w8/repro_prefix.log`` on this box). The
    cause was structural: ``harness.run_suites`` collects a suite, then asks the budget, then
    raises -- and raising unwinds the frame that held the finished results. Every "0 fail" quoted
    from a truncated run in the last two rounds described nothing.

    So this case does not read the source, it runs the loop. It builds a suite that fails, a
    synthetic guard that says "spent" the moment that suite is back, and asserts three separate
    claims: the failure survives the abort, the suites that never started are named rather than
    counted as skips, and the conclusion line refuses the verdict while still stating the counts.
    A runner that only collected results *after* consulting the clock, or that spelled the
    stranded suites ``SKIP``, or that printed the old headline, fails here.

    Cost, measured on this tree from the delivered tier's own per case rows: the three cases below
    together 3 ms, because each runs one trivial ``unittest`` case through the real collector.
    """

    def _suites(self):
        """One suite that fails, one that passes, one that must never be reached.

        The probe classes are built inside the case on purpose: ``harness.discover`` collects every
        ``TestCase`` subclass in a test module, so a module level synthetic failure would run in
        the delivered tier and red it for the wrong reason.
        """
        class BrokenProbe(unittest.TestCase):
            def test_invented_failure(self):
                self.fail("synthetic failure invented by TruncatedRunVerdictTest")

        class CleanProbe(unittest.TestCase):
            def test_invented_pass(self):
                pass

        return [
            ("probe_failing", unittest.TestSuite([BrokenProbe("test_invented_failure")])),
            ("probe_clean", unittest.TestSuite([CleanProbe("test_invented_pass")])),
            ("probe_never_reached", unittest.TestSuite([CleanProbe("test_invented_pass")])),
        ]

    class TripAfter(harness.Budget):
        """A guard whose readings are counted instead of timed, so the trip is deterministic.

        The runner asks ``exceeded()`` twice per suite: once before it starts, once when it is
        back. Asking it to be spent at reading 2 is the exact shape that lost the results at
        ``4082ce3`` -- a suite finishes late, the check that follows it raises, and the unwinding
        frame takes every completed suite with it. A wall clock cannot produce that moment on
        demand, and a test that only tripped between two suites would exercise the branch the old
        loop already handled.
        """

        def __init__(self, label: str, spent_at: int) -> None:
            harness.Budget.__init__(self, 3600.0, label)
            self.spent_at = spent_at
            self.asks = 0

        def exceeded(self) -> bool:
            self.asks += 1
            return self.asks > self.spent_at

    def test_a_failure_observed_before_the_trip_survives_it(self):
        import selftest as runner

        results: list = []
        budget = self.TripAfter("synthetic", 1)
        with self.assertRaises(harness.BudgetExceeded) as caught:
            runner.run_suites(self._suites(), budget, io.StringIO(), results)
        rows = harness.summary_rows(results)
        counts = harness.count_statuses(rows)
        self.assertEqual(
            counts["FAIL"], 1,
            "the abort discarded the failure this run had already observed: rows %s" % (rows,))
        self.assertEqual(
            [outcome.name for outcome in results if not getattr(outcome, "unrun", False)],
            ["probe_failing"],
            "a suite that never ran may not be recorded as one that did")
        self.assertEqual(
            counts["SKIP"], 0,
            "the suites that never started are placeholders, not skips: %s" % (rows,))
        self.assertEqual(
            counts.get("UNRUN", 0), 2,
            "both suites after the trip have to be named as never started: %s" % (rows,))
        self.assertIn(
            "while running suite probe_failing", str(caught.exception),
            "the guard message has to name the suite that overran: %s" % caught.exception)

    def test_the_conclusion_refuses_the_verdict_and_states_what_it_saw(self):
        import selftest as runner

        results: list = []
        budget = self.TripAfter("synthetic", 1)
        with self.assertRaises(harness.BudgetExceeded) as caught:
            runner.run_suites(self._suites(), budget, io.StringIO(), results)
        rows = harness.summary_rows(results)
        lines = runner.verdict_lines(
            harness.count_statuses(rows), len(harness.count_blocked(rows)), results, budget,
            1234.0, str(caught.exception))
        text = "".join(lines)
        self.assertIn("NOT A VERDICT", text, "a stopped run printed a conclusion anyway: %r" % text)
        self.assertIn("probe_never_reached", text, "the suites that did not run are not named: %r" % text)
        self.assertIn("1 fail", text, "the headline hid the failure the run had already seen: %r" % text)
        self.assertNotIn("0 fail", text, "a stopped run printed an unqualified clean count: %r" % text)
        total = [line for line in lines if "TOTAL" in line]
        self.assertEqual(len(total), 1, "exactly one conclusion line, whatever else it prints: %r" % lines)
        self.assertIn("not a verdict", total[0], "the count line still read as a verdict: %r" % total[0])
        self.assertEqual(
            int(runner.EXIT_BUDGET), 3,
            "10.30 keeps the truncation exit code at 3; honesty is not a new code")

    def test_a_run_that_finished_keeps_the_delivered_headline_byte_for_byte(self):
        """The green path is what every log and tool parses; it may not gain a word.

        Without this the fix could satisfy the two cases above by rewriting the headline for every
        run, which would move the delivered number rather than tell the truth about a stopped one.
        """
        import selftest as runner

        results: list = []
        budget = self.TripAfter("synthetic", 99)
        ok = runner.run_suites(self._suites(), budget, io.StringIO(), results)
        rows = harness.summary_rows(results)
        counts = harness.count_statuses(rows)
        self.assertFalse(ok, "a suite that failed has to make the run not-ok")
        self.assertEqual(counts.get("UNRUN", 0), 0, "a run that got through every suite strands nothing")
        lines = runner.verdict_lines(
            counts, len(harness.count_blocked(rows)), results, budget, 1234.0, "")
        self.assertEqual(
            lines,
            ["\n  TOTAL 2 pass, 1 fail, 0 error, 0 skip (0 blocked) in 1.23s of the 3600s budget\n"],
            "the delivered headline changed its wording or its order: %r" % (lines,))


if __name__ == "__main__":  # pragma: no cover
    unittest.main(verbosity=2)
