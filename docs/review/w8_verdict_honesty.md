# Wave 8 / round 7: a truncated run can no longer report better than it saw

Owner: dev5. Question from PM: the 50 s guard used to end a run with an all-green headline while
the same log had already printed failures; fix the verdict semantics, prove it with a falsifiable
test in an existing file, and re-measure the default tier on the fixed tree. Base `4082ce3`, branch
`dev/5-w8`, worktree `worktrees/dev5`, `py` = 3.13.11, Windows 10, RTX 4060. Every number below is
something this branch printed on this box; nothing is modelled and no run that was truncated is
quoted as a timing.

## 1. The defect, reproduced on the base before any edit

```
py tests/selftest.py --quiet --budget 24          # 4082ce3, cache/w8/repro_prefix.log

  line 16: suite test_cli_end_to_end          12900 ms   127 pass  0 fail  0 error  2 skip
  line 18: suite test_static_checks            3069 ms    17 pass  1 fail  0 error  0 skip
  line 21: suite test_cli_empty_session           23 ms    13 pass  0 fail  2 error  0 skip
  ... 8 more suites on screen ...
  line 50: BUDGET EXCEEDED: selftest budget 24.0s exceeded while running suite test_render_channels
  line 99: TOTAL 4 pass, 0 fail, 0 error, 0 skip (0 blocked) in 28.76s of the 24s budget   exit 3
```

263 completed cases, one failure and two errors were on the screen above that line. The headline
reported 4 pass / 0 fail / 0 error, which is the count of the four *step* rows and nothing else.
That is the shape PM quoted from merged main (17 failures hidden for two rounds): a consumer that
reads only the conclusion line was told the tree was clean.

## 2. Cause, in the two files

`harness.run_suite(name, suite, budget)` collects the whole suite and only *then* calls
`budget.check("suite %s")` (`tests/harness.py:1466-1480`), so the `BudgetExceeded` it raises happens
after the finished `SuiteResult` exists. `harness.run_suites` builds its `results` list in its own
frame (`tests/harness.py:1483-1508`) and `main()` did `results, ok = harness.run_suites(...)` while
starting from a fresh empty list. The raise unwinds the frame that held the results, the assignment
never happens, and `main()` goes on to aggregate an empty list. Nothing was wrong with the guard or
the exit code; the accumulator simply lived on the wrong side of the raise.

The strand branch at the top of `harness.run_suites`'s loop (the between-suites check) was already
harmless: it appends `<suite not run>` rows and keeps going. So the fix had to target the check that
follows a finished suite, not the one that precedes the next one. That distinction is what the first
draft of the test got wrong and what commit `5765ba1` corrected.

## 3. What changed

Three commits, each verified before moving on:

```
cd6bcbd tests(w8): a run the guard stops can no longer report better than it saw
525af30 tests(w8): three cases that make the runner answer for its own truncation
5765ba1 tests(w8): trip the synthetic guard at the check that actually lost the results
```

`tests/selftest.py` owns its loop now (`strand`, `run_suites`, `verdict_lines`, all new, and
`main()` rewired to call them):

* the accumulator is passed **in** by `main()`, and every outcome is appended *before* the clock is
  consulted, so an abort can no longer take a completed suite with it;
* `harness.run_suite` is called without a budget argument on purpose -- that argument was used for
  nothing but the trailing check that raised the outcome away. Child processes are unaffected: the
  budget is never threaded through the collector and `CliProcess` takes its own explicit argument,
  which no test passes;
* suites the guard stopped before their first case get a placeholder row with a status that is
  deliberately **not** `SKIP` (`UNRUN_ROW` / `UNRUN_STATUS`): a placeholder counted as a case would
  turn the skip number into a figure no test ever produced, which is the same class of lie as the
  `0 fail` headline;
* where the run stops is unchanged -- same iteration, same `--budget` semantics, same exit 3, same
  trip-time witness sample, same refusal to record a tier it did not finish -- so truncated seconds
  stay comparable with the runs this loop replaced;
* the conclusion for a stopped run is a refusal, and the green path is byte-identical to the old one.

A stopped run now prints (`cache/w8/V_r30.log`, the delivered tier, `--budget 30`, exit 3):

```
  NOT A VERDICT: this run was stopped, so it does not answer for the tier (selftest budget 30.0s
      exceeded while running suite test_render_channels)
    it ran 12 of 18 suites; 6 never started: test_render_debug, test_render_voxel, test_static_rules,
      test_ui_app, test_ui_docks, test_ui_warmup
    and it observed 1 failure and 0 errors before it stopped, which are facts of this tree and not
      of the truncation

  TOTAL (observed, not a verdict) 618 pass, 1 fail, 0 error, 11 skip (0 blocked) in 31.57s of the 30s budget
```

The failure it names is the one on screen 100 lines earlier: `suite test_static_checks 5050 ms
17 pass 1 fail`, whose detail is `StaticCheckTest.test_no_machine_absolute_paths:
docs/review/w5_dev4_shape_gap.py:25 C:/Users/` -- dev4's tracked file, not this branch's.

Downstream consumers that only read the conclusion line now get three signals instead of one: the
`NOT A VERDICT` line, a `TOTAL` line relabelled `TOTAL (observed, not a verdict)`, and the suite
count. `--json` additionally carries `stopped`, `verdict` (`"not a verdict"` / `"verdict"`),
`unrun_suites`, and a per-suite `unrun` flag; the suites table prints the state `not run` for a
suite that never started. Measured on a 12 s truncation: 18 suites in the payload, 17 flagged unrun.

A run that gets through every suite prints exactly what it printed before, with no extra word --
pinned as a byte-for-byte assertion, because every log parser in this repo reads that line.

## 4. The falsifiable test, and its red states

`tests/test_gates_wired.py` gained `TruncatedRunVerdictTest` (no new file). One suite fails, the
next passes, a third must never be reached, and the guard is a `harness.Budget` subclass that counts
readings of `exceeded()` instead of watching a wall clock, so the trip lands deterministically on the
first trailing check -- the exact moment that discarded everything at `4082ce3`. Three cases: the
observed failure survives the abort and the two later suites are named as never started; the
conclusion refuses the verdict, contains `1 fail`, never contains `0 fail`, and keeps exit code 3; a
run that finishes prints the delivered headline byte for byte.

Green, on the committed runner:

```
py -B -c "... loadTestsFromTestCase(TruncatedRunVerdictTest) ..."
test_a_failure_observed_before_the_trip_survives_it ... ok
test_a_run_that_finished_keeps_the_delivered_headline_byte_for_byte ... ok
test_the_conclusion_refuses_the_verdict_and_states_what_it_saw ... ok
Ran 3 tests in 0.021s
OK
GREEN=0
```

Red 1 -- same test file, `tests/selftest.py` replaced by `git show 4082ce3:tests/selftest.py`, then
restored (verified byte-identical against a saved copy, `git status` clean):

```
ERROR: test_a_run_that_finished_keeps_the_delivered_headline_byte_for_byte (...TruncatedRunVerdictTest)
  AttributeError: module 'selftest' has no attribute 'run_suites'
ERROR: test_the_conclusion_refuses_the_verdict_and_states_what_it_saw (...TruncatedRunVerdictTest)
  AttributeError: module 'selftest' has no attribute 'run_suites'
Ran 3 tests in 0.012s
FAILED (errors=3)
RED_EXIT=1
```

Red 2 (mutation, and the stronger of the two proofs) -- the **naive fix**: move only the append of the
in-flight outcome back after the budget check, so a run that finishes is untouched and a truncated run
loses the suite that overran. Exactly the two truncation cases go red and the green-path case stays
green, so each assertion is doing its own work:

```
MUTB=1
FAIL: test_a_failure_observed_before_the_trip_survives_it
  AssertionError: 0 != 1 : the abort discarded the failure this run had already observed:
  rows [['probe_clean', '<suite not run>', 'UNRUN', 0.0, ...], ['probe_never_reached', ...]]
FAIL: test_the_conclusion_refuses_the_verdict_and_states_what_it_saw
  AssertionError: '1 fail' not found in '... it ran 0 of 2 suites; 2 never started: probe_clean,
  probe_never_reached ... TOTAL (observed, not a verdict) 0 pass, 0 fail, ...'
Ran 3 tests in 0.023s
FAILED (failures=2)
source restored byte-identical: True
```

`cache/w8/verdict_red.py` (scratch, gitignored) renders the same synthetic trip through the old path
and the new one side by side, with the old conclusion string emitted in the `4082ce3` format: old
`TOTAL 0 pass, 0 fail, 0 error, 0 skip` under a line that says a failure was observed, new
`NOT A VERDICT ... it observed 1 failure`.

One method note worth recording, because it produced a false alarm: an in-place mutation of
`tests/selftest.py` that keeps the file the same length and lands in the same second leaves
`tests/__pycache__/selftest.cpython-313.pyc` valid by mtime+size, so the *restored* source is still
executed as the mutated bytecode. The first mutation run made `test_gates_wired` report `10 pass
2 fail` inside the tier; deleting the cached `selftest*.pyc` cleared it (the committed tree runs 12
pass 0 fail). Any mutation demo on this runner must drop the bytecode cache before and after.

## 5. The default tier on the fixed tree

The verdict fix changes when a run *stops*, not how long the work takes, so the timing question from
round 6 stands on its own. The tier is red at the base (`StaticCheckTest.test_no_machine_absolute_paths`,
dev4's file), so no run of it is green; a "complete" run therefore means exit 1 with every suite
answered, which needs the guard raised on the command line via the existing `--budget` flag. The
delivered default is untouched: `DEFAULT_BUDGET_S` is still 50.0 and `py tests/selftest.py` still
carries the 50 s guard.

Complete runs of the delivered tier (every suite reached, `--quiet`, same box, same session family):

```
run      TOTAL                                                     wall      exit  load witness start/end
V_full1  1212 pass, 1 fail, 0 error, 11 skip (0 blocked)          58.61 s    1    1.68x / 1.54x  (start outside the 1.60 band)
V_full2  1212 pass, 1 fail, 0 error, 11 skip (0 blocked)          72.08 s    1    1.56x / 1.13x  (both inside)
V_full3  1212 pass, 1 fail, 0 error, 11 skip (0 blocked)          69.66 s    1    1.65x / 1.52x  (start outside)
V_full4  1212 pass, 1 fail, 0 error, 11 skip (0 blocked)          76.60 s    1    4.00x / 1.45x  (start far outside)
```

1212 + 1 + 11 = 1224 items, identical in all four runs. Delivered command, its own 50 s guard, both
runs truncated and both honest about it:

```
D_r50_1  TOTAL (observed, not a verdict) 906 pass, 1 fail, 0 error, 11 skip in 52.54s  exit 3
         stopped while running suite test_ui_app,     witness 1.20x / 1.29x (both inside the band)
D_r50_2  TOTAL (observed, not a verdict) 1181 pass, 1 fail, 0 error, 11 skip in 62.55s  exit 3
         stopped while running suite test_ui_docks,   witness 1.33x / 1.23x (both inside the band)
```

`W_tip_full` / `W_tip_50` are the same two commands on the committed tip (`32b2276`, i.e. with this
document in `docs/review/`), so the numbers are attached to a named tree and not to a working state,
and the gates were re-run against that tree:

```
W_tip_full  1212 pass, 1 fail, 0 error, 11 skip (0 blocked)  75.50 s  exit 1  witness 1.15x / 1.23x (both inside)
W_tip_50    TOTAL (observed, not a verdict) 906 pass, 1 fail, 0 error, 11 skip in 57.13s  exit 3
            stopped while running suite test_ui_app; 16 of 18 suites ran; 2 never started:
            test_ui_docks, test_ui_warmup                        witness inside the 1.60 band

py tools/_rename.py --gate                                        exit 0
py tools/_ladder_scan.py --gate                                   exit 0
py tests/selftest.py --suite static_checks --suite static_rules --suite gates_wired --quiet
  test_static_checks   17 pass  1 fail   (dev4's file, the pre-existing one)
  test_static_rules    58 pass  0 fail   (the witness wiring pins hold against the new runner)
  test_gates_wired     12 pass  0 fail   tier exit 1, from the single failure above
```

Per suite, the four complete runs (`ms`, suite rows as printed):

```
suite                    V_full1 V_full2 V_full3 V_full4   items
test_cli_end_to_end        12572   17362   19807   22361   127+0f+2s
test_format_synthetic        128     146     167     165    31
test_static_checks          4375    5646    6273    6084    17+1f
test_channels_synthetic      180     237     197     203    27
test_cli_empty_session        17      32      21      19    31
test_cli_vram_pressure      2165    4080    2897    3135     7+5s
test_core_format            2321    4909    4308    4428   192
test_fixture_shape           222     549     549     521    15
test_gates_wired            1320    2185    1839    1771    12+3s
test_material_columns        232     294     292     277    10+1s
test_refusal_surfaces         82      85      91      93    26
test_render_channels        5747    6283    5920    6422   119
test_render_debug           1753    1927    1957    2060    52
test_render_voxel            897     960     877     983    74
test_static_rules           1044    1128     963    1215    58
test_ui_app                 8709   10393    8799    9420   104
test_ui_docks              15921   14910   13818   16242   275
test_ui_warmup               477     455     464     458    30
--------------------------- ------  ------  ------  ------
suite sum                  58162   71581   69239   75857
```

Grouped the same way as round 6, from the fastest complete run, against the CONTRACT.md 10.8 slices:

```
group    slice   V_full1   over     who owns the seconds
core       4 s    2.90 s     -      dev1/dev5
render     4 s    8.66 s   4.7 s    dev6: channels 5.75 s, debug 1.75 s, voxel 0.90 s
ui        11 s   25.11 s  14.1 s    dev3: docks 15.92 s (275 cases), app 8.71 s (104), warmup 0.48 s
cli       20 s   14.75 s     -      dev4, fits
static     3 s    6.74 s   3.7 s    dev2/dev5: checks 4.38 s, rules 1.04 s, gates 1.32 s
          ----   ------
          45 s   58.16 s            plus 0.45 s of runner = 58.61 s printed
```

What this round costs: the three new cases are 6.2 ms of case work (measured: cold import of
`test_gates_wired` 36.1 ms, the three case bodies 6.2 ms, one fresh `import selftest` 0.9 ms). The
tier itself is 44 items bigger than the 1180 of round 6 (other members' merges), and this box is
running much slower than it did last round: `test_ui_docks` is 13.8-16.2 s for the same 275 cases it
measured at 8.4 s, and `V_full4`'s start witness was 4.00x. Best observed complete run today is
58.61 s against a 50 s guard, so on this box the delivered command still does not fit, and no edit of
mine can make it fit: 14.1 s of the overrun is in dev3's ui fixtures and 4.7 s in dev6's render
suites, which are exactly the paths this round is forbidden to touch.

## 5.1 Do the round-7 optimizations still hold on this base

PM asked for the optimizations to be re-measured on a run whose verdict semantics are fixed, and not
in a truncated run. All four are in the base (`2f86908`, `a553ada`, `af37432`, `c08c112` are ancestors
of `4082ce3`) and each was answered with a measurement on this tree:

```
2f86908 shipped tier A decodes only under --full
        py tests/selftest.py --suite material_columns --quiet                 286 ms  10 pass 1 skip  exit 0
        ATREEVIEWER_FULL=1 py tests/selftest.py --suite material_columns --quiet
                                                                             1444 ms  11 pass 0 skip  exit 0
        the 1.16 s difference is the asset A decode, still outside the delivered run.
af37432 one parse per file for the rule suites
        test_static_rules 482 ms (round 6, quiet box) to 871-1215 ms here, against the 1722 ms the
        change replaced. Still under the pre-fix figure on a box that is running every suite 1.6x
        to 2x slower; the borrow itself is proven by test_static_rules 58 pass 0 fail.
c08c112 bounded scratch artifact names
        a run prints "scratch artifacts retired: 87 files, 0.2 MiB (the newest 24 per name are kept)",
        so the directory is still bounded; test_cli_end_to_end still builds its names from
        _ARTIFACT_SEQ = itertools.count(1) (tests/test_cli_end_to_end.py:750-760) and probes the
        filesystem once, not once per existing artifact.
a553ada one write per report table  unchanged, and the report is 0.44 s of a run either way.
```

`py tests/selftest.py --quick --quiet` on this tree: 1160 pass, 1 fail, 22 skip in 52.61 s of the 50 s
guard, exit 3, witness 1.55x / 1.38x (both inside the band) -- the shipped-asset-free tier does not fit
today either, and it too prints the refusal rather than a pass count. Round 6 measured the same tier at
40.14 s exit 0 on a quieter moment of this box.

## 6. Checks run on this branch

Exit codes measured by writing the output to a file, not through a pipe, because `cmd | tail` reports
the exit status of `tail`.

```
py tools/check_ascii.py .           ASCII check ok: 145 file(s) clean                        exit 0
py tools/check_py310.py             Python 3.10 check ok: 104 file(s) clean                  exit 0
py tools/_rename.py --gate          gate: no actionable hits remain / residue 0 / unexplained 0
                                    / cross-references resolve / outward copy matches the frozen
                                    point (2a5bbe44ca8133ce), 1343 strings                   exit 0
py tools/_rename.py --freeze        verdict: outward copy matches the frozen point
                                    2a5bbe44ca8133ce                                         exit 0
py tools/_ladder_scan.py --gate     10.79 check: 5476 nodes, 5476 ladders, 0 findings        exit 0
py tests/selftest.py --suite gates_wired --quiet
                                    12 pass, 0 fail, 0 error, 3 skip                         exit 0
```

The user-visible outward copy is untouched: fingerprint still `2a5bbe44ca8133ce`, 1343 strings. The
`--gate` failure reported in round 6 is gone; it was fixed on main by the owning branch, not here.
`atreeviewer/**`, `tools/**`, `docs/CONTRACT.md` and `tests/fixtures/synth_assets.py` were not
modified: `git diff --name-only 4082ce3..HEAD` prints `tests/selftest.py` and
`tests/test_gates_wired.py` and nothing else.

## 7. Uncovered, and what is owed

* **The tier is still red at the base.** One real failure: `StaticCheckTest.test_no_machine_absolute_paths`
  on `docs/review/w5_dev4_shape_gap.py:25`. `docs/**` belongs to dev8/dev4 this round, so the fix is
  theirs; what this round guarantees is that the failure now reaches the conclusion line whether or
  not the guard cuts the run short.
* **The 50 s guard still does not fit the delivered tier on this box** (58.61 s best of four, witness
  in band). Round 6 proposed three remedies -- re-cutting the 10.8 slices, a parallel tier inside
  `tests/selftest.py`, and child pooling for the cli GUI cases -- and none of them is executable from
  this branch while the ui and render suites are being changed under dev3/dev6.
* **Truncation cannot be interrupted mid-suite.** `harness.run_suite` collects a suite in full, so a
  suite that itself outlasts the guard still runs to completion before the refusal is printed
  (`cache/w8/T_r50_1.log`, a contended run: `test_cli_end_to_end` 169317 ms against a 50 s guard).
  The old code had the same property; the difference is only that it then lied about it. Making the
  collector observe the clock per case is a `tests/harness.py` change, and that file is not in this
  round's ownership.
* **`UNRUN` rows are excluded from `SKIP` on purpose**, so anything that sums the four classical
  statuses over a truncated run now sees fewer items than 18 suites x cases. That is the honest
  reading: those cases did not happen. The suites table and the JSON payload name them individually.
