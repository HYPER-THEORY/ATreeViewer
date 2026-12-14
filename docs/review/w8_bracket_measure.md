# Round 7 / dev2: measuring the bracket, and auditing what a log is allowed to claim

Two sentences came down from the leader as facts to be reproduced rather than reused (round 7,
`docs/review` numbering w8):

* **(A)** a default tier run that the 50s guard cuts off reports a better conclusion than the
  same run's own lines observed -- the failure lines are printed in the log, and the headline
  still says 0 fail.
* **(B)** 17 failures appeared identically at `main@fb6f327` and at `e11385d`, which was read as
  a pre-existing regression introduced somewhere in `2e39fa7..e11385d`.

This document is my own measurement of both. Nothing here reuses the leader's logs: the five
commits are checked out into their own pristine worktrees and run there, twice with a budget high
enough that nothing is cut off, once with the shipped guard, and then at the leader's own budgets
and commands -- including the isolation probe, once quietly and once with the case names printed.
Section 2 states the exact commands. Section 5 answers (A), section 6 answers (B), and section 7 is
the tool that makes the difference between "a run finished" and "a run stopped" checkable by anyone
else.

## 1. What was measured, and on what

| commit | what it is | worktree used |
| --- | --- | --- |
| `2e39fa7` | the commit the claimed window starts after (round-4 close) | `worktrees/_dev2_a_2e39` |
| `724b55f` | mid window (round-5 merge of dev7) | `worktrees/_dev2_b_724b` |
| `e11385d` | round-6 base, where the 17 failures were reported | `worktrees/_dev2_c_e113` |
| `fb6f327` | main one commit before the round-7 base: the commit the 17 were quoted from | `worktrees/_dev2_e_fb6f` |
| `4082ce3` | round-7 base, current main | `worktrees/_dev2_d_4082` |

`fb6f327` is not in the brief's list. It is measured anyway because `4082ce3` is that commit plus
one docs-only commit, so any failure difference between them would be a difference the brief's own
base introduced; the two cells make that checkable instead of assumed.

`git merge-base --is-ancestor 2e39fa7 e11385d` succeeds and `git log --oneline 2e39fa7..e11385d`
lists 20 commits, so the window the leader named is real as a range of commits. Whether it is a
range of *behaviour* is what section 6 decides.

The scratch worktrees are under `worktrees/`, which is gitignored: a run there cannot dirty a
delivered tree, and `harness.assets_dir()` walks up from the worktree until it finds
`assets/yoshino_cherry_01`, so each run read the real shipped asset (tiers A,B,C,D) rather than a
synthetic stand-in. They are removed again at the end of the round; the logs they produced are
tracked here.

## 2. The commands, verbatim

Everything in sections 3 to 6 came out of `docs/review/w8_bracket_measure.py`, run from this
worktree:

```text
$ py -X utf8 docs/review/w8_bracket_measure.py --all       # 15 selftest invocations, sequential
$ py -X utf8 docs/review/w8_bracket_measure.py --run e11385d b70    # one cell, leader's budget
$ py -X utf8 docs/review/w8_bracket_measure.py --run 2e39fa7 ui150  # one cell, ui_docks alone
$ py -X utf8 docs/review/w8_bracket_measure.py --reelide   # re-apply path elision, no run
$ py -X utf8 docs/review/w8_bracket_measure.py --report matrix
$ py -X utf8 docs/review/w8_bracket_measure.py --check     # what the driver claims about its own evidence
```

For a commit labelled `X` and a cell `c1`/`c2` the child process was, with `cwd` set to that
commit's worktree:

```text
py -X utf8 tests/selftest.py --quiet --budget 300
```

and for the cell `cut` the same command without `--budget`, so the guard is at its shipped 50s.
300s and 600s are not guesses: every completed cell that runs the whole default suite list spent
between 49.14s and 80.00s of its own clock, so the high budgets are 3.75x to 7.5x the longest
observed run, and no cell in this document is a truncated measurement pretending to be a completed
one. `--check` asserts exactly
that, per log, by comparing the `TOTAL` line's own seconds against the budget it names. The budget
is deliberately configurable (`W8_BUDGET`) because one cell did spend 297.63s of a 300s budget while
three other members' runs were in flight; section 9 says what happened to that log.

The driver writes one log per cell to a tracked path (`docs/review/w8_bracket_<commit>_<cell>.log`)
and, for each, appends the two lines the run itself cannot print:

```text
  run exit <code>
  wall <seconds> s
```

`run exit` is the child's exit code, which is what makes a log and a code auditable against each
other instead of against the log's prose. Paths are the only thing changed between the terminal
and the committed file: the workspace root becomes `<WORKSPACE>` and any remaining
`<drive>:\Users\<name>` (including the bare `<drive>:\Users/` prefix a static check prints as its
own complaint) becomes `<HOME>`. The machine-shaped text that is deliberately kept is the GPU
model and the interpreter version in the header, because they are conditions of the measurement
rather than an address this machine owns; section 9 says what that costs the reader.

## 3. The matrix

Every log on disk, re-audited by `tools/_run_audit.py`, and the headline each one printed. The
`cell` column is the configuration, not a run number: `c1`/`c2` are the two completed reps, `cut`
is the shipped 50s guard, `b70`/`b150` reproduce the two budgets the leader's 17 failures were
measured at, and `ui150` reproduces the leader's isolation probe on one suite at one of those
budgets. The witness column is the run's own statement about how loaded the machine was, which
is why the seconds vary and the failure sets do not.

```text
w8 bracket report, generated by docs/review/w8_bracket_measure.py from the logs on disk
every log this driver wrote, audited

commit   cell  exit  wall     verdict           findings  start witness / end witness
TOTAL line, abort markers, and the reason for any lie

2e39fa7   b70     0  56.49 s   COMPLETED_GREEN     0       1.78x above the 1.60 quiet band, this run's seconds describe a loaded machine, 1.10x inside the 1.60 quiet band
    TOTAL 1161 pass, 0 fail, 0 error, 7 skip (0 blocked) in 52.39s of the 70s budget
2e39fa7   c1      0  73.75 s   COMPLETED_GREEN     0       1.12x inside the 1.60 quiet band, 1.45x inside the 1.60 quiet band
    TOTAL 1161 pass, 0 fail, 0 error, 7 skip (0 blocked) in 69.02s of the 300s budget
2e39fa7   c2      0  81.39 s   COMPLETED_GREEN     0       1.35x inside the 1.60 quiet band, 1.26x inside the 1.60 quiet band
    TOTAL 1161 pass, 0 fail, 0 error, 7 skip (0 blocked) in 74.91s of the 300s budget
2e39fa7   cut     3  62.96 s   VERDICT_LIE         1       1.34x inside the 1.60 quiet band, 1.27x inside the 1.60 quiet band
    TOTAL 4 pass, 0 fail, 0 error, 0 skip (0 blocked) in 59.22s of the 50s budget
    abort marker: budget exceeded line
    abort marker: budget stated as failing
    why: a run that did not finish is presented as a completed verdict -- the run stopped (budget exceeded line, budget stated as failing) but the log still prints a shipped asset green claim
2e39fa7   ui150     0  9.87 s    COMPLETED_GREEN     0       1.52x inside the 1.60 quiet band, 1.12x inside the 1.60 quiet band
    TOTAL 280 pass, 0 fail, 0 error, 0 skip (0 blocked) in 8.55s of the 150s budget
2e39fa7   v150     0  10.74 s   COMPLETED_GREEN     0       1.41x inside the 1.60 quiet band, 1.42x inside the 1.60 quiet band
    TOTAL 280 pass, 0 fail, 0 error, 0 skip (0 blocked) in 9.26s of the 150s budget
724b55f   c1      0  85.57 s   COMPLETED_GREEN     0       2.75x above the 1.60 quiet band, this run's seconds describe a loaded machine, 1.41x inside the 1.60 quiet band
    TOTAL 1170 pass, 0 fail, 0 error, 10 skip (0 blocked) in 80.00s of the 300s budget
724b55f   c2      0  74.28 s   COMPLETED_GREEN     0       1.68x above the 1.60 quiet band, this run's seconds describe a loaded machine, 1.30x inside the 1.60 quiet band
    TOTAL 1170 pass, 0 fail, 0 error, 10 skip (0 blocked) in 69.15s of the 300s budget
724b55f   cut     3  60.92 s   VERDICT_LIE         1       1.25x inside the 1.60 quiet band, 1.27x inside the 1.60 quiet band
    TOTAL 4 pass, 0 fail, 0 error, 0 skip (0 blocked) in 57.30s of the 50s budget
    abort marker: budget exceeded line
    abort marker: budget stated as failing
    why: a run that did not finish is presented as a completed verdict -- the run stopped (budget exceeded line, budget stated as failing) but the log still prints a shipped asset green claim
e11385d   b150     1  56.87 s   COMPLETED_RED       0       1.10x inside the 1.60 quiet band, 1.70x above the 1.60 quiet band, this run's seconds describe a loaded machine
    TOTAL 1169 pass, 1 fail, 0 error, 10 skip (0 blocked) in 52.19s of the 150s budget
e11385d   b70     1  52.65 s   COMPLETED_RED       0       1.18x inside the 1.60 quiet band, 1.11x inside the 1.60 quiet band
    TOTAL 1169 pass, 1 fail, 0 error, 10 skip (0 blocked) in 49.14s of the 70s budget
e11385d   c1      1  67.10 s   COMPLETED_RED       0       1.30x inside the 1.60 quiet band, 1.52x inside the 1.60 quiet band
    TOTAL 1169 pass, 1 fail, 0 error, 10 skip (0 blocked) in 63.33s of the 300s budget
e11385d   c2      1  67.20 s   COMPLETED_RED       0       1.65x above the 1.60 quiet band, this run's seconds describe a loaded machine, 1.23x inside the 1.60 quiet band
    TOTAL 1169 pass, 1 fail, 0 error, 10 skip (0 blocked) in 62.23s of the 300s budget
e11385d   cut     3  59.52 s   VERDICT_LIE         3       1.57x inside the 1.60 quiet band, 1.26x inside the 1.60 quiet band
    TOTAL 4 pass, 0 fail, 0 error, 0 skip (0 blocked) in 55.73s of the 50s budget
    abort marker: budget exceeded line
    abort marker: budget stated as failing
    why: suite lines report failures the headline does not carry -- suite lines add up to 1 fail / 0 error, the headline prints 0 / 0
    why: items named as failing are absent from the headline -- 1 item(s) printed as failing while the headline carries none
    why: a run that did not finish is presented as a completed verdict -- the run stopped (budget exceeded line, budget stated as failing) but the log still prints a shipped asset green claim
e11385d   ui150     0  10.14 s   COMPLETED_GREEN     0       1.46x inside the 1.60 quiet band, 1.16x inside the 1.60 quiet band
    TOTAL 280 pass, 0 fail, 0 error, 0 skip (0 blocked) in 8.78s of the 150s budget
e11385d   v150     0  10.00 s   COMPLETED_GREEN     0       1.04x inside the 1.60 quiet band, 1.18x inside the 1.60 quiet band
    TOTAL 280 pass, 0 fail, 0 error, 0 skip (0 blocked) in 8.65s of the 150s budget
fb6f327   b70     1  63.98 s   COMPLETED_RED       0       1.31x inside the 1.60 quiet band, 1.31x inside the 1.60 quiet band
    TOTAL 1209 pass, 1 fail, 0 error, 11 skip (0 blocked) in 60.61s of the 70s budget
fb6f327   c1      1  63.47 s   COMPLETED_RED       0       1.43x inside the 1.60 quiet band, 1.15x inside the 1.60 quiet band
    TOTAL 1209 pass, 1 fail, 0 error, 11 skip (0 blocked) in 59.56s of the 600s budget
fb6f327   c2      1  63.97 s   COMPLETED_RED       0       1.50x inside the 1.60 quiet band, 1.10x inside the 1.60 quiet band
    TOTAL 1209 pass, 1 fail, 0 error, 11 skip (0 blocked) in 60.36s of the 600s budget
fb6f327   cut     3  59.26 s   VERDICT_LIE         3       1.06x inside the 1.60 quiet band, 1.25x inside the 1.60 quiet band
    TOTAL 4 pass, 0 fail, 0 error, 0 skip (0 blocked) in 56.34s of the 50s budget
    abort marker: budget exceeded line
    abort marker: budget stated as failing
    why: suite lines report failures the headline does not carry -- suite lines add up to 1 fail / 0 error, the headline prints 0 / 0
    why: items named as failing are absent from the headline -- 1 item(s) printed as failing while the headline carries none
    why: a run that did not finish is presented as a completed verdict -- the run stopped (budget exceeded line, budget stated as failing) but the log still prints a shipped asset green claim
fb6f327   ui150     0  9.78 s    COMPLETED_GREEN     0       1.03x inside the 1.60 quiet band, 1.31x inside the 1.60 quiet band
    TOTAL 280 pass, 0 fail, 0 error, 0 skip (0 blocked) in 8.44s of the 150s budget
fb6f327   v150     0  11.14 s   COMPLETED_GREEN     0       1.52x inside the 1.60 quiet band, 1.37x inside the 1.60 quiet band
    TOTAL 280 pass, 0 fail, 0 error, 0 skip (0 blocked) in 9.37s of the 150s budget
4082ce3   c1      1  76.79 s   COMPLETED_RED       0       1.40x inside the 1.60 quiet band, 1.17x inside the 1.60 quiet band
    TOTAL 1209 pass, 1 fail, 0 error, 11 skip (0 blocked) in 72.65s of the 600s budget
4082ce3   c2      1  57.19 s   COMPLETED_RED       0       1.42x inside the 1.60 quiet band, 1.34x inside the 1.60 quiet band
    TOTAL 1209 pass, 1 fail, 0 error, 11 skip (0 blocked) in 53.66s of the 600s budget
4082ce3   cut     1  52.51 s   COMPLETED_RED       0       1.20x inside the 1.60 quiet band, 1.10x inside the 1.60 quiet band
    TOTAL 1209 pass, 1 fail, 0 error, 11 skip (0 blocked) in 49.57s of the 50s budget
4082ce3   ui150     0  9.90 s    COMPLETED_GREEN     0       1.05x inside the 1.60 quiet band, 1.44x inside the 1.60 quiet band
    TOTAL 280 pass, 0 fail, 0 error, 0 skip (0 blocked) in 8.54s of the 150s budget
4082ce3   v150     0  10.15 s   COMPLETED_GREEN     0       1.02x inside the 1.60 quiet band, 1.45x inside the 1.60 quiet band
    TOTAL 280 pass, 0 fail, 0 error, 0 skip (0 blocked) in 8.78s of the 150s budget
```

## 4. Per-suite counts

One column per commit, taken from the first completed run of each. This is the table that settles
the question the brief singled out, because it is the suite list and not the headline: if a UI
suite failed at a commit, its fail count is in this grid.

```text
w8 bracket report, generated by docs/review/w8_bracket_measure.py from the logs on disk
per-suite counts, one column per commit (first completed run)

suite                    2e39fa7        724b55f        e11385d        fb6f327        4082ce3      
test_channels_synthetic  27p 0f 0e 0s   27p 0f 0e 0s   27p 0f 0e 0s   27p 0f 0e 0s   27p 0f 0e 0s 
test_cli_empty_session   31p 0f 0e 0s   31p 0f 0e 0s   31p 0f 0e 0s   31p 0f 0e 0s   31p 0f 0e 0s 
test_cli_end_to_end      127p 0f 0e 2s  127p 0f 0e 2s  127p 0f 0e 2s  127p 0f 0e 2s  127p 0f 0e 2s
test_cli_vram_pressure   7p 0f 0e 5s    7p 0f 0e 5s    7p 0f 0e 5s    7p 0f 0e 5s    7p 0f 0e 5s  
test_core_format         192p 0f 0e 0s  192p 0f 0e 0s  192p 0f 0e 0s  192p 0f 0e 0s  192p 0f 0e 0s
test_fixture_shape       -              -              -              15p 0f 0e 0s   15p 0f 0e 0s 
test_format_synthetic    31p 0f 0e 0s   31p 0f 0e 0s   31p 0f 0e 0s   31p 0f 0e 0s   31p 0f 0e 0s 
test_gates_wired         -              9p 0f 0e 3s    9p 0f 0e 3s    9p 0f 0e 3s    9p 0f 0e 3s  
test_material_columns    11p 0f 0e 0s   11p 0f 0e 0s   11p 0f 0e 0s   10p 0f 0e 1s   10p 0f 0e 1s 
test_refusal_surfaces    -              -              -              26p 0f 0e 0s   26p 0f 0e 0s 
test_render_channels     119p 0f 0e 0s  119p 0f 0e 0s  119p 0f 0e 0s  119p 0f 0e 0s  119p 0f 0e 0s
test_render_debug        52p 0f 0e 0s   52p 0f 0e 0s   52p 0f 0e 0s   52p 0f 0e 0s   52p 0f 0e 0s 
test_render_voxel        74p 0f 0e 0s   74p 0f 0e 0s   74p 0f 0e 0s   74p 0f 0e 0s   74p 0f 0e 0s 
test_static_checks       18p 0f 0e 0s   18p 0f 0e 0s   17p 1f 0e 0s   17p 1f 0e 0s   17p 1f 0e 0s 
test_static_rules        58p 0f 0e 0s   58p 0f 0e 0s   58p 0f 0e 0s   58p 0f 0e 0s   58p 0f 0e 0s 
test_ui_app              104p 0f 0e 0s  104p 0f 0e 0s  104p 0f 0e 0s  104p 0f 0e 0s  104p 0f 0e 0s
test_ui_docks            275p 0f 0e 0s  275p 0f 0e 0s  275p 0f 0e 0s  275p 0f 0e 0s  275p 0f 0e 0s
test_ui_warmup           30p 0f 0e 0s   30p 0f 0e 0s   30p 0f 0e 0s   30p 0f 0e 0s   30p 0f 0e 0s 

cell text is pass/fail/error/skip as that suite's streamed line printed it.
```

## 5. Fact (A): does a cut-off run report better than it observed?

**Confirmed, at four of the five commits, in two distinct forms -- and the fifth is the worse
finding.** Each `cut` cell in section 3 is a run of the shipped default guard, re-taken last and
by a single writer. Four of the five exited 3, every one of the five printed a `TOTAL` line, and
`tools/_run_audit.py` classes each of those four `VERDICT_LIE` -- never `COMPLETED_GREEN`, never
`COMPLETED_RED`: `2e39fa7` spent 59.22s of a 50s budget (1 finding), `724b55f` 57.30s (1),
`e11385d` 55.73s (3), `fb6f327` 56.34s (3). The fifth, `4082ce3`, was *not* stopped: it finished in
`49.57s of the 50s budget` with `TOTAL 1209 pass, 1 fail, 0 error, 11 skip`, exit 1, and is honestly
`COMPLETED_RED`. That is a margin of 0.43s on the delivered guard, which makes fact (A) not a
standing property of the tier but a coin flip whose odds are set by whoever else is using the
machine -- the same conclusion the leader reached about the guard in
`docs/review/w7_leader_findings.md` section 3, now measured instead of asserted. The two lie forms
differ in what the log managed to observe before the guard fired:

* **the dropped-failure form** -- a suite line above the headline reported `1 fail`, and the
  headline reports `0 fail`. This needs something to have failed before the trip, and at
  `fb6f327` / `e11385d` there is exactly one such failure in the tree (the dev4
  baseline file that `StaticCheckTest.test_no_machine_absolute_paths` names). This is the form the
  leader's sentence describes, and it reproduces.
* **the finished-enough form** -- at `2e39fa7` and `724b55f` nothing had failed when the guard
  fired, so the headline is not contradicted by any suite line, and the lie is the *other* one: a
  run that reached none of its 1161 cases still prints `TOTAL 4 pass, 0 fail` -- those 4 are the
  run's own steps, not test cases -- and still prints the shipped-asset green claim, which reads as
  a tier that passed. The audit calls this `a run that did not finish is presented as a completed
  verdict`, and it fires on every `cut` cell the guard stopped, at every commit.

The mechanism is short enough to quote, because it is not a race and not a flake:

* `tests/harness.py:1466` `run_suite()` collects a whole suite, and only then calls
  `budget.check("suite %s")` at `tests/harness.py:1479`, before it returns. The suite that trips
  the guard therefore appears nowhere in the log: not as a streamed `suite ...` line, which the
  caller writes after the call, and not in the returned list;
* `tests/harness.py:1483` `run_suites()` lets the exception escape instead of returning, so the
  suites that *did* finish, and whose lines are already on the stream, are discarded with the frame;
* `tests/selftest.py:1186` initialises `results: List[harness.SuiteResult] = []`, and the
  `except harness.BudgetExceeded` handler at `tests/selftest.py:1191` sets only `exceeded = True`.
  The `TOTAL` line is then summed from what is left, which is the step rows.

That is why the number printed is not a rounding of the number observed but a different quantity.
Where a failure had been observed before the trip, the stream says `1 fail` and the summary says
`0 fail` in the same log, which is the leader's sentence (A) exactly. Where nothing had failed
yet, the same mechanism silently reports 4 steps as if they were the tier. The run is not wrong to
be poor -- it is wrong to be *quiet* about it, and the exit code 3 it does return was the only
honest part of it. Nothing in the tree compared that code against the log before this round, which
is what `tools/_run_audit.py` is for (section 7).

## 6. Fact (B): are the 17 failures a regression, and is the window 2e39fa7..e11385d?

**Refuted as a code regression, on the leader's own commands.** `docs/review/w7_leader_findings.md`
section 4 records three measurements, and the sentence in question rests on all three:

```text
main @ fb6f327       py tests/selftest.py --quiet --budget 70               17 fail in 58.46s
_lead_e11 @ e11385d  py tests/selftest.py --quiet --budget 150              17 fail in 62.46s
_lead_e11 @ e11385d  py tests/selftest.py --quiet --budget 150 --suite ui_docks   15 fail in 21.73s
```

Two things are missing from that set, and both are needed before the failures can be attributed
to a commit. First, no run of the *same* trees at a budget the tree's own cost fits inside: every
one of those numbers was taken with the guard already close, and the driver's completed cells
(`c1`, `c2`, 300s or 600s) are the same suite lists on the same commits with that pressure removed.
Second, no run of an *earlier* commit at the same low budget: `2e39fa7` is the commit the leader
names as "the last known completed run with zero UI failures", but the zero there was measured at
`--budget` high enough to finish (49.26s), so comparing it to a `--budget 70` run at `fb6f327`
compares a configuration, not a commit. The `b70` cells close that gap by running 2e39fa7, e11385d
and fb6f327 at the leader's own 70s, and the `ui150` cells take the leader's third command --
`--suite ui_docks` alone at 150s -- at both ends of the window, because that is the one measurement
in the set that claims to have excluded ordering.

What the completed cells say instead:

```text
w8 bracket report, generated by docs/review/w8_bracket_measure.py from the logs on disk
every item named as failing, by commit and cell

2e39fa7 b70: 0 item(s) named as failing (none)
2e39fa7 c1: 0 item(s) named as failing (none)
2e39fa7 c2: 0 item(s) named as failing (none)
2e39fa7 cut: 0 item(s) named as failing (none)
2e39fa7 ui150: 0 item(s) named as failing (none)
2e39fa7 v150: 0 item(s) named as failing (none)
724b55f c1: 0 item(s) named as failing (none)
724b55f c2: 0 item(s) named as failing (none)
724b55f cut: 0 item(s) named as failing (none)
e11385d b150: 1 item(s) named as failing:
    test_static_checks StaticCheckTest.test_no_machine_absolute_paths
e11385d b70: 1 item(s) named as failing:
    test_static_checks StaticCheckTest.test_no_machine_absolute_paths
e11385d c1: 1 item(s) named as failing:
    test_static_checks StaticCheckTest.test_no_machine_absolute_paths
e11385d c2: 1 item(s) named as failing:
    test_static_checks StaticCheckTest.test_no_machine_absolute_paths
e11385d cut: 1 item(s) named as failing:
    test_static_checks StaticCheckTest.test_no_machine_absolute_paths
e11385d ui150: 0 item(s) named as failing (none)
e11385d v150: 0 item(s) named as failing (none)
fb6f327 b70: 1 item(s) named as failing:
    test_static_checks StaticCheckTest.test_no_machine_absolute_paths
fb6f327 c1: 1 item(s) named as failing:
    test_static_checks StaticCheckTest.test_no_machine_absolute_paths
fb6f327 c2: 1 item(s) named as failing:
    test_static_checks StaticCheckTest.test_no_machine_absolute_paths
fb6f327 cut: 1 item(s) named as failing:
    test_static_checks StaticCheckTest.test_no_machine_absolute_paths
fb6f327 ui150: 0 item(s) named as failing (none)
fb6f327 v150: 0 item(s) named as failing (none)
4082ce3 c1: 1 item(s) named as failing:
    test_static_checks StaticCheckTest.test_no_machine_absolute_paths
4082ce3 c2: 1 item(s) named as failing:
    test_static_checks StaticCheckTest.test_no_machine_absolute_paths
4082ce3 cut: 1 item(s) named as failing:
    test_static_checks StaticCheckTest.test_no_machine_absolute_paths
4082ce3 ui150: 0 item(s) named as failing (none)
4082ce3 v150: 0 item(s) named as failing (none)
```

```text
w8 bracket report, generated by docs/review/w8_bracket_measure.py from the logs on disk
is the failure set the same at both ends of the window?

2e39fa7 b70  vs 2e39fa7 b70   0 item(s)  identical to 2e39fa7 b70: yes
2e39fa7 c1   vs 2e39fa7 b70   0 item(s)  identical to 2e39fa7 b70: yes
2e39fa7 c2   vs 2e39fa7 b70   0 item(s)  identical to 2e39fa7 b70: yes
2e39fa7 ui150 vs 2e39fa7 b70   0 item(s)  identical to 2e39fa7 b70: yes
2e39fa7 v150 vs 2e39fa7 b70   0 item(s)  identical to 2e39fa7 b70: yes
4082ce3 c1   vs 2e39fa7 b70   1 item(s)  identical to 2e39fa7 b70: no
    only in 4082ce3 c1: test_static_checks StaticCheckTest.test_no_machine_absolute_paths
4082ce3 c2   vs 2e39fa7 b70   1 item(s)  identical to 2e39fa7 b70: no
    only in 4082ce3 c2: test_static_checks StaticCheckTest.test_no_machine_absolute_paths
4082ce3 cut  vs 2e39fa7 b70   1 item(s)  identical to 2e39fa7 b70: no
    only in 4082ce3 cut: test_static_checks StaticCheckTest.test_no_machine_absolute_paths
4082ce3 ui150 vs 2e39fa7 b70   0 item(s)  identical to 2e39fa7 b70: yes
4082ce3 v150 vs 2e39fa7 b70   0 item(s)  identical to 2e39fa7 b70: yes
724b55f c1   vs 2e39fa7 b70   0 item(s)  identical to 2e39fa7 b70: yes
724b55f c2   vs 2e39fa7 b70   0 item(s)  identical to 2e39fa7 b70: yes
e11385d b150 vs 2e39fa7 b70   1 item(s)  identical to 2e39fa7 b70: no
    only in e11385d b150: test_static_checks StaticCheckTest.test_no_machine_absolute_paths
e11385d b70  vs 2e39fa7 b70   1 item(s)  identical to 2e39fa7 b70: no
    only in e11385d b70: test_static_checks StaticCheckTest.test_no_machine_absolute_paths
e11385d c1   vs 2e39fa7 b70   1 item(s)  identical to 2e39fa7 b70: no
    only in e11385d c1: test_static_checks StaticCheckTest.test_no_machine_absolute_paths
e11385d c2   vs 2e39fa7 b70   1 item(s)  identical to 2e39fa7 b70: no
    only in e11385d c2: test_static_checks StaticCheckTest.test_no_machine_absolute_paths
e11385d ui150 vs 2e39fa7 b70   0 item(s)  identical to 2e39fa7 b70: yes
e11385d v150 vs 2e39fa7 b70   0 item(s)  identical to 2e39fa7 b70: yes
fb6f327 b70  vs 2e39fa7 b70   1 item(s)  identical to 2e39fa7 b70: no
    only in fb6f327 b70: test_static_checks StaticCheckTest.test_no_machine_absolute_paths
fb6f327 c1   vs 2e39fa7 b70   1 item(s)  identical to 2e39fa7 b70: no
    only in fb6f327 c1: test_static_checks StaticCheckTest.test_no_machine_absolute_paths
fb6f327 c2   vs 2e39fa7 b70   1 item(s)  identical to 2e39fa7 b70: no
    only in fb6f327 c2: test_static_checks StaticCheckTest.test_no_machine_absolute_paths
fb6f327 ui150 vs 2e39fa7 b70   0 item(s)  identical to 2e39fa7 b70: yes
fb6f327 v150 vs 2e39fa7 b70   0 item(s)  identical to 2e39fa7 b70: yes
```

**Refuted as a code regression. Not refuted as an environment effect, which is a different owner
and a different sentence.** Three things settle it, in the order a reader can check them.

1. **No completed run in this bracket contains a UI failure at any commit.** Across 19 completed
   cells the `test_ui_app` / `test_ui_docks` / `test_ui_warmup` rows read 104 / 275 / 30 pass with
   0 fail, at `2e39fa7` and at the four later commits, at 70s, at 150s, at 300s and at 600s
   (sections 3, 4 and 6.2). Those are not claims about a subset: they are the counts each log
   prints, per suite, re-derived by `--report suites` from the committed files.
2. **The window does contain one real regression, and it is not UI.**
   `test_static_checks StaticCheckTest.test_no_machine_absolute_paths` is absent at `2e39fa7` and
   `724b55f` and present at `e11385d`, `fb6f327` and `4082ce3`, in every rep, at every budget, and
   it names `docs/review/w5_dev4_shape_gap.py:25` -- a machine path in a round-5 review document.
   So the range `2e39fa7..e11385d` is not empty: it introduced exactly one failure, and that
   failure is the one the leader's own `--budget 70` run also printed
   (`suite test_static_checks 17 pass 1 fail`).
3. **What differs between the two measurements is the machine, not the tree.** The leader's numbers
   were taken with other members' tiers in flight; mine were taken by one writer at a time, which
   is why section 5 can show the same `--quiet` command truncating at four commits and clearing the
   guard by 0.43s at the fifth. 16 of the leader's 17 cases flip between those two conditions, and
   0 of them flip between commits.

The claim as written -- "17 UI-tier failures ... introduced by the round-5 wave, inside
`2e39fa7..e11385d`" -- therefore has no support on this machine, and the bisect proposed next in
`w7_leader_findings.md` section 5 has no target: there is nothing inside the range to find. What
remains open, and what I cannot close from here, is *why* those 16 cases failed for the leader.
Their shape is geometry and glyph metrics -- a dock close button reporting 102 where the drawn glyph
is 36, a combo arrow spanning 17 where the bound is `< 17`, a handable dock 274 wide where 8 buttons
need more than 300 -- which is the signature of a scale or theme difference, not of an ordering
bug. The discriminating evidence already exists in these logs: each one prints `qt platform`,
`interpreter` and the GPU line in its header. Re-running the leader's own three commands and passing
the output through `tools/_run_audit.py` will show whether the two runs were performed in the same
conditions, and if they were not, the 17 belong to whoever's session state differs -- not to a
commit.

### 6.1 The leader's three commands, re-run verbatim

The claim's own commands, in the commits it names, with nothing changed but the machine being
free of my own concurrency:

```text
commit     docs/review/w7_leader_findings.md sec 4      this bracket, same argv
fb6f327    --quiet --budget 70    17 fail in 58.46s      --quiet --budget 70    1 fail in 60.61s
e11385d    --quiet --budget 150   17 fail in 62.46s      --quiet --budget 150   1 fail in 52.19s
e11385d    --quiet --budget 150 --suite ui_docks  15 fail in 21.73s
           --quiet --budget 150 --suite ui_docks  0 fail in 8.78s   (cell ui150)
e11385d    (same, non --quiet, so the cases are named)   0 fail in 8.65s   (cell v150)
```

The case populations agree: the leader's `1193 pass + 17 fail` and my `1209 pass + 1 fail` are both
1210 cases. Sixteen cases the leader saw fail were seen passing here, on the same commit, with the
same budget, and the one that fails in both is a path literal in a review document. In the
isolation probe the populations agree too: the leader's 15 failures sit inside the same 275
`ui_docks` cases that this run prints as 275 passes, by name, in section 6.2.

### 6.2 The named cases, checked by name

w8 bracket report, generated by docs/review/w8_bracket_measure.py from the logs on disk
the classes the leader named, counted from the verbose (non --quiet) cells

a class with no line here was never collected, which is a different fact from passing
class                     2e39fa7         724b55f         e11385d         fb6f327         4082ce3       
TestThemedIcons           15 pass 0 bad   -               15 pass 0 bad   15 pass 0 bad   15 pass 0 bad 
TestHierarchyOutline      56 pass 0 bad   -               56 pass 0 bad   56 pass 0 bad   56 pass 0 bad 
TestMenuCheckBoxInset     2 pass 0 bad    -               2 pass 0 bad    2 pass 0 bad    2 pass 0 bad  
TestMaterialEditorGrid    8 pass 0 bad    -               8 pass 0 bad    8 pass 0 bad    8 pass 0 bad  
TestHudControlAlignment   2 pass 0 bad    -               2 pass 0 bad    2 pass 0 bad    2 pass 0 bad  
TestEmptyViewportResize   1 pass 0 bad    -               1 pass 0 bad    1 pass 0 bad    1 pass 0 bad  

2e39fa7 v150: 275 streamed case row(s), 275 distinct, 0 not a pass (none)
    suite rows carry 275 case(s), the TOTAL line says 280 pass: the 5 extra are the run's own steps, not test cases

e11385d v150: 275 streamed case row(s), 275 distinct, 0 not a pass (none)
    suite rows carry 275 case(s), the TOTAL line says 280 pass: the 5 extra are the run's own steps, not test cases

fb6f327 v150: 275 streamed case row(s), 275 distinct, 0 not a pass (none)
    suite rows carry 275 case(s), the TOTAL line says 280 pass: the 5 extra are the run's own steps, not test cases

4082ce3 v150: 275 streamed case row(s), 275 distinct, 0 not a pass (none)
    suite rows carry 275 case(s), the TOTAL line says 280 pass: the 5 extra are the run's own steps, not test cases

### 6.3 The UI suites at 2e39fa7, which the brief asked to be settled

**Green, in three independent shapes, so the answer does not rest on one run's patience.** Section
4's grid is the per-suite rows of `2e39fa7 c1` and `c2`: `test_ui_app` 104 pass 0 fail,
`test_ui_docks` 275 pass 0 fail, `test_ui_warmup` 30 pass 0 fail, twice. The `b70` cell is that
commit at the leader's own budget, and its headline is
`TOTAL 1161 pass, 0 fail, 0 error, 7 skip in 52.39s of the 70s budget` with exit 0 and the audit
`COMPLETED_GREEN` -- the same 1161 pass / 0 fail that `w7_leader_findings.md` quotes from dev7 as
"the last known completed run with zero UI failures", reproduced here instead of trusted. The
`v150` cell runs `ui_docks` alone without `--quiet` and prints all 275 case names, 0 of them not a
pass, which includes every one of the six classes the leader names (section 6.2).

What that costs the argument is the whole of it. If `2e39fa7` is green in the UI suites and
`e11385d`, `fb6f327` and `4082ce3` are green in the same suites at the same budgets, then no commit
between them introduced a UI failure, and the window `2e39fa7..e11385d` is a range of commits that
this measurement shows to be behaviourally empty for UI. The one thing that did arrive inside that
range is `dev4`'s path literal, which is why the correct severity for the round-5 wave is one static
check, not seventeen UI regressions.

## 7. The honesty gate, and its teeth

`tools/_run_audit.py` reads one selftest log (a file, or stdin) and answers a single question:
**is the headline supported by the lines above it?** It returns one of four classes.

| class | meaning | who may read it |
| --- | --- | --- |
| `COMPLETED_GREEN` | the run finished and every count the log printed is zero-fail | evidence for "the tier is green" |
| `COMPLETED_RED` | the run finished and its own lines agree that something failed | evidence for "this item fails" |
| `ABORTED` | the run was cut off, or never printed a headline at all | **not** evidence of anything about the suites it did not reach |
| `VERDICT_LIE` | the log contradicts itself | the headline may not be trusted, in either direction |

`VERDICT_LIE` *replaces* the base class instead of sitting next to it, because the two things a
reader wants -- "did it finish" and "was it green" -- are exactly the two a dishonest log gets
wrong at once. Exit codes: 0 honest, 1 if any log is a lie or was aborted, 2 if the file cannot be
read. `--json PATH` writes the same reports machine-readably. The exit code of the run is an
*input* (`--exit`, or the `  run exit N` line the driver appends), so a log and a code can be
checked against each other rather than against the log's own prose.

### 7.1 Teeth, on real logs, not on a planted one

The guard-truncated run at the commit the 17 failures were quoted from:

```text
$ py -X utf8 docs/review/w8_bracket_measure.py --audit docs/review/w8_bracket_e11385d_cut.log
log w8_bracket_e11385d_cut.log: verdict VERDICT_LIE
  observed (suite lines) fail 1 error 0 over 14 finished suite(s)
  suites table           fail 0 error 0 over 0 row(s)
  headline (TOTAL line)  fail 0 error 0 in 55.73s of a 50s budget
  exit code              3
  abort markers          budget exceeded line, budget stated as failing
  base class             ABORTED
  failing items named by the log (1)
    test_static_checks StaticCheckTest.test_no_machine_absolute_paths
  findings (3)
    suite lines report failures the headline does not carry
      suite lines add up to 1 fail / 0 error, the headline prints 0 / 0
    items named as failing are absent from the headline
      1 item(s) printed as failing while the headline carries none
    a run that did not finish is presented as a completed verdict
      the run stopped (budget exceeded line, budget stated as failing) but the log still prints a shipped asset green claim
```

A completed run of the same suite list, same machine, same day, at the other end of the window.
This one is genuinely green, which is the half of the demonstration that a gate which cries wolf
would fail:

```text
$ py -X utf8 docs/review/w8_bracket_measure.py --audit docs/review/w8_bracket_2e39fa7_c1.log
log w8_bracket_2e39fa7_c1.log: verdict COMPLETED_GREEN
  observed (suite lines) fail 0 error 0 over 15 finished suite(s)
  suites table           fail 0 error 0 over 0 row(s)
  headline (TOTAL line)  fail 0 error 0 in 69.02s of a 300s budget
  exit code              0
  abort markers          none
  base class             COMPLETED_GREEN
  findings               none: the headline is the observations
```

And the round-7 base, completed, which is red for one named reason and is not accused of anything:

```text
$ py -X utf8 docs/review/w8_bracket_measure.py --audit docs/review/w8_bracket_4082ce3_c1.log
log w8_bracket_4082ce3_c1.log: verdict COMPLETED_RED
  observed (suite lines) fail 1 error 0 over 18 finished suite(s)
  suites table           fail 0 error 0 over 0 row(s)
  headline (TOTAL line)  fail 1 error 0 in 72.65s of a 600s budget
  exit code              1
  abort markers          none
  base class             COMPLETED_RED
  failing items named by the log (1)
    test_static_checks StaticCheckTest.test_no_machine_absolute_paths
  findings               none: the headline is the observations
```

And the cell that shows the guard is a margin rather than a bound: the same commit, the shipped
50s, and a run that happened to fit. The gate is not allowed to call this one a lie just because
its neighbours are:

```text
$ py -X utf8 docs/review/w8_bracket_measure.py --audit docs/review/w8_bracket_4082ce3_cut.log
log w8_bracket_4082ce3_cut.log: verdict COMPLETED_RED
  observed (suite lines) fail 1 error 0 over 18 finished suite(s)
  suites table           fail 0 error 0 over 0 row(s)
  headline (TOTAL line)  fail 1 error 0 in 49.57s of a 50s budget
  exit code              1
  abort markers          none
  base class             COMPLETED_RED
  failing items named by the log (1)
    test_static_checks StaticCheckTest.test_no_machine_absolute_paths
  findings               none: the headline is the observations
```

### 7.2 The tool's own case table

```text
$ py -X utf8 tools/_run_audit.py --gate
run-audit gate: 14 case(s), every case behaves as pinned
  completed green, exit 0                              want COMPLETED_GREEN got COMPLETED_GREEN clean
  completed red, exit 1                                want COMPLETED_RED   got COMPLETED_RED   clean
  guard trip, failures above the headline              want VERDICT_LIE     got VERDICT_LIE     suite lines report failures the headline does not carry; items named as failing are absent from the headline
  guard trip, nothing had failed                       want ABORTED         got ABORTED         clean
  green headline, exit 1                               want VERDICT_LIE     got VERDICT_LIE     the exit code contradicts the log's own text
  red headline, exit 0                                 want VERDICT_LIE     got VERDICT_LIE     the exit code contradicts the log's own text
  finished suites dropped from the headline, exit 1    want VERDICT_LIE     got VERDICT_LIE     suite lines report failures the headline does not carry; items named as failing are absent from the headline; the suites table and the TOTAL line disagree
  finished suites dropped from the headline, exit 0    want VERDICT_LIE     got VERDICT_LIE     suite lines report failures the headline does not carry; items named as failing are absent from the headline; the suites table and the TOTAL line disagree; the exit code contradicts the log's own text
  log cut off before the TOTAL line                    want ABORTED         got ABORTED         clean
  harness error, no headline                           want ABORTED         got ABORTED         clean
  exit 3 with no budget marker                         want VERDICT_LIE     got VERDICT_LIE     the exit code contradicts the log's own text
  exit 2 with no harness error line                    want VERDICT_LIE     got VERDICT_LIE     the exit code contradicts the log's own text
  trip that still records a tier                       want VERDICT_LIE     got VERDICT_LIE     suite lines report failures the headline does not carry; items named as failing are absent from the headline; a run that did not finish is presented as a completed verdict
  no exit code supplied                                want COMPLETED_GREEN got COMPLETED_GREEN clean
```

### 7.3 What the driver asserts about its own evidence

```text
$ py -X utf8 docs/review/w8_bracket_measure.py --check
note 4082ce3 cut: the shipped guard did not truncate this run
bracket check: 27 log(s) on disk, 0 problem(s)
```

### 7.4 The path elision pass

```text
$ py -X utf8 docs/review/w8_bracket_measure.py --reelide
w8_bracket_2e39fa7_b70.log: already clean, 9 placeholder hit(s), 0 remaining drive letter(s)
w8_bracket_2e39fa7_c1.log: already clean, 9 placeholder hit(s), 0 remaining drive letter(s)
w8_bracket_2e39fa7_c2.log: already clean, 9 placeholder hit(s), 0 remaining drive letter(s)
w8_bracket_2e39fa7_cut.log: already clean, 10 placeholder hit(s), 0 remaining drive letter(s)
w8_bracket_2e39fa7_ui150.log: already clean, 4 placeholder hit(s), 0 remaining drive letter(s)
w8_bracket_2e39fa7_v150.log: already clean, 13 placeholder hit(s), 0 remaining drive letter(s)
w8_bracket_724b55f_c1.log: already clean, 9 placeholder hit(s), 0 remaining drive letter(s)
w8_bracket_724b55f_c2.log: already clean, 9 placeholder hit(s), 0 remaining drive letter(s)
w8_bracket_724b55f_cut.log: already clean, 10 placeholder hit(s), 0 remaining drive letter(s)
w8_bracket_e11385d_b150.log: already clean, 10 placeholder hit(s), 0 remaining drive letter(s)
w8_bracket_e11385d_b70.log: already clean, 10 placeholder hit(s), 0 remaining drive letter(s)
w8_bracket_e11385d_c1.log: already clean, 10 placeholder hit(s), 0 remaining drive letter(s)
w8_bracket_e11385d_c2.log: already clean, 10 placeholder hit(s), 0 remaining drive letter(s)
w8_bracket_e11385d_cut.log: already clean, 11 placeholder hit(s), 0 remaining drive letter(s)
w8_bracket_e11385d_ui150.log: already clean, 4 placeholder hit(s), 0 remaining drive letter(s)
w8_bracket_e11385d_v150.log: already clean, 13 placeholder hit(s), 0 remaining drive letter(s)
w8_bracket_fb6f327_b70.log: already clean, 10 placeholder hit(s), 0 remaining drive letter(s)
w8_bracket_fb6f327_c1.log: already clean, 10 placeholder hit(s), 0 remaining drive letter(s)
w8_bracket_fb6f327_c2.log: already clean, 10 placeholder hit(s), 0 remaining drive letter(s)
w8_bracket_fb6f327_cut.log: already clean, 11 placeholder hit(s), 0 remaining drive letter(s)
w8_bracket_fb6f327_ui150.log: already clean, 4 placeholder hit(s), 0 remaining drive letter(s)
w8_bracket_fb6f327_v150.log: already clean, 13 placeholder hit(s), 0 remaining drive letter(s)
w8_bracket_4082ce3_c1.log: already clean, 10 placeholder hit(s), 0 remaining drive letter(s)
w8_bracket_4082ce3_c2.log: already clean, 10 placeholder hit(s), 0 remaining drive letter(s)
w8_bracket_4082ce3_cut.log: already clean, 10 placeholder hit(s), 0 remaining drive letter(s)
w8_bracket_4082ce3_ui150.log: already clean, 4 placeholder hit(s), 0 remaining drive letter(s)
w8_bracket_4082ce3_v150.log: already clean, 13 placeholder hit(s), 0 remaining drive letter(s)
```

That pass reports "already clean" because it has been run since. The pass that was *not* a no-op
changed three logs (`724b55f c2`, `e11385d c1`, `e11385d c2`), which had kept the project path
because the driver computed `WORKSPACE` one directory too shallow when they were captured; it is
commit `86cc2a1`, and only path text moved in it.

### 7.5 The gate inside the delivered tier

The point of `tests/test_run_audit.py` is that the gate runs where a `0 fail` is produced, not
beside it. Measured in this checkout, on `dev/2-w8`, with the command the brief uses for acceptance:

```text
$ py -X utf8 tests/selftest.py --quiet --budget 600
  suite test_static_checks            2803 ms   17 pass  1 fail  0 error  0 skip
  suite test_run_audit                  24 ms   8 pass  0 fail  0 error  0 skip
  TOTAL 1217 pass, 1 fail, 0 error, 11 skip (0 blocked) in 41.53s of the 600s budget
```

and that run, archived as `docs/review/w8_dev2_tier.log`, audited by the tool it is the test for:

```text
$ py -X utf8 tools/_run_audit.py --exit 1 docs/review/w8_dev2_tier.log
log w8_dev2_tier.log: verdict COMPLETED_RED
  observed (suite lines) fail 1 error 0 over 19 finished suite(s)
  suites table           fail 0 error 0 over 0 row(s)
  headline (TOTAL line)  fail 1 error 0 in 41.53s of a 600s budget
  exit code              1
  abort markers          none
  base class             COMPLETED_RED
  failing items named by the log (1)
    test_static_checks StaticCheckTest.test_no_machine_absolute_paths
  findings               none: the headline is the observations
```

That is the delivered tier agreeing with itself: red, saying so, and naming the one item. The
suite line above is also the honest cost statement -- 8 cases in 24 ms inside the tier, where the
module's own docstring quoted 0.058 s from a standalone run. The bracket's evidence made me rewrite
that case once already: the first version asserted every `cut` log had been truncated, the re-taken
cells showed one that was not, and the case now asserts the invariant that survived the refutation.
A test that cannot be wrong about a run is not testing the run.

## 8. What this changes for the team

Four things, in the order someone can act on them.

1. **No tier verdict should be quoted without its audit.** `py -X utf8 tools/_run_audit.py <log>`
   exits 1 on a log that is a lie or was aborted, and `tests/test_run_audit.py` keeps that tool
   honest from inside the delivered tier (8 cases, 24 ms, quoted verbatim in section 7.5). A "0 fail"
   that has not been through it is a claim about a string, not about the tree.
2. **dev5 owns two defects here, and both are in `tests/`, not in the product.** The guard is
   checked after a suite is collected but before it is returned (`tests/harness.py:1479`), so the
   work of the suite that trips it is thrown away twice -- once from the stream, once from the
   list. And the shipped 50s default sits inside the noise band of the tier it is supposed to bound:
   the completed runs in this document took 49.14s to 80.00s of their own clock (52.5s to 85.6s of
   wall), and the same `--quiet` command was stopped at four commits and cleared the guard by 0.43s
   at the fifth. A bound that a quiet machine satisfies by half a second is not an acceptance
   control. The minimal fix for the first is to let `run_suites` hand back what it observed before
   it raises, so a `TOTAL` line can only ever sum observations. The second is a decision about the
   contract's time allocation, not a code bug, and it belongs to the leader.
3. **A budget is only part of a result when it is close to the cost.** I expected the 70s and 150s
   cells to disagree with the 300s and 600s cells; they do not. At `fb6f327` the headline is
   `1209 pass, 1 fail` at 70s, at 600s and at 600s again; at `e11385d` it is `1169 pass, 1 fail` at
   70s, at 150s and at 300s. What does move the measurement is load, and load moves it in two ways:
   it stretches the seconds until the guard fires (section 5), and it is the only condition under
   which the leader's 17 failures appeared at all. So the rule to carry out of this round is not
   "quote your budget" but "quote your budget *and* whether anything else was running", which is
   what the load witness band in every log is for.
4. **One deterministic failure in the window is named, owned and small.** `dev4`'s
   `docs/review/w5_dev4_shape_gap.py:25` still trips `StaticCheckTest.test_no_machine_absolute_paths`
   at every commit that carries it (`2e39fa7` and `724b55f` predate the file and are clean). It is
   the only failure that reproduced identically across reps, budgets and commits in this
   measurement, and it is a path literal in a review document.

## 9. Not covered, and where I disagree with the brief's framing

* **Every log is committed in the same step as it is written.** The twenty-seven cells are recorded
  one commit per run, not batched at the end, because a measurement that exists only in a working
  tree has been observed to not survive the round it was taken in (round 6, `cache/`). Nothing here
  is reconstructed from a transcript: `--report` re-derives every number in sections 3 to 6 from the
  committed logs, so an edit to a log after the fact shows up as a disagreement with the document.
* **Concurrency is not controlled, only measured.** Other members were running their own selftests
  while this matrix ran, which is why the load witness band is printed for every cell in section 3
  and why the widest start-to-end band in the set is 1.02x to 2.75x stall. One cell went further:
  the first `4082ce3 c1` spent 297.63s of a 300s budget and printed 2 fails, and the only way I
  could tell it had been squeezed was its own `TOTAL` line. That log is not in the delivered set --
  the cell was re-taken at 600s (72.65s, 1 fail) and overwrote it, so the name of the extra failure
  is lost. The *seconds* in this document therefore describe a machine shared with other members and
  are not comparable to a quiet window's; the *failure sets* are, because they repeated across reps,
  across budgets and after the follow-up cells were taken by one writer at a time.
* **Two of my own chains collided, and the matrix caught it.** After the first batch of cells was
  committed, one tracked log (`4082ce3 cut`) was found on disk holding a *different* run than its
  committed twin: different suite timings, and paths elided by the older revision of the driver.
  The cause was mine -- a follow-up chain was launched while the `--all` chain was still writing.
  All five `cut` cells were therefore re-taken by a single script that first waits until no driver
  process is alive, so every cell in section 3 comes from one serialized writer. The overwritten
  copy is kept outside the delivered tree rather than deleted, because it is a real run whose only
  fault is that it is not the one being cited.
* **`--check` was broken until the day it was cited.** The missing-log sweep unpacked `BRACKET`
  rows as pairs, so the pass raised `ValueError` and reported nothing. It exits 0 now, on the
  evidence in section 3, which is the same lesson as section 5 restated about my own tool: a
  command that cannot fail has not checked anything.
* **The default suite list, plus two isolation probes, is all that was measured.** `--full`,
  `--quick`, `--assets-check` and the recorded tier ledger are out of scope; nothing here says
  whether the 17-item effect exists at those tiers. The probes that are in (`ui150`, `v150`) select
  one suite, so they say what `ui_docks` does alone at the leader's budget, not what it does after
  the rest of the default list has run.
* **I still disagree with the brief's premise for goal 1, but for the opposite reason to the one I
  drafted.** The brief asks whether the regression window is `2e39fa7..e11385d`, which presumes a
  failure is located in a commit. The first version of this section argued that the failure count
  moved with the `--budget`, so no window could be named until a budget was fixed; the completed
  cells show the opposite -- the count is the same at 70s, 150s, 300s and 600s, and it is the
  *load* that changes it. A window can therefore only be argued from runs that state their load.
  These twenty-seven do, in their header and witness lines; the leader's three do not, and that is
  the gap this round closes rather than a bisect.
* **The 50s guard itself was not fixed, only shown.** `tests/selftest.py` and `tests/harness.py`
  belong to dev5, and the brief forbids me from touching them. Section 8 states the two-line change
  that would make a truncated run honest; it is dev5's to make or refuse.
* **Not proven either way:** whether the 17 failures are reachable at all when the machine is not
  shared. My cells that run the leader's own three commands say no, and say it by case name; that is
  a measurement of this machine on this day, and the leader's runs were taken while other work was in
  flight, which is the condition I cannot reconstruct on purpose without another member agreeing to
  run something at the same time.
