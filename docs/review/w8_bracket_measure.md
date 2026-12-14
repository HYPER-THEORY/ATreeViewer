# Round 7 / dev2: measuring the bracket, and auditing what a log is allowed to claim

Two sentences came down from the leader as facts to be reproduced rather than reused (round 7,
`docs/review` numbering w8):

* **(A)** a default tier run that the 50s guard cuts off reports a better conclusion than the
  same run's own lines observed -- the failure lines are printed in the log, and the headline
  still says 0 fail.
* **(B)** 17 failures appeared identically at `main@fb6f327` and at `e11385d`, which was read as
  a pre-existing regression introduced somewhere in `2e39fa7..e11385d`.

This document is my own measurement of both. Nothing here reuses the leader's logs: the four
commits are checked out into their own pristine worktrees and run there, once with the shipped
guard and twice with a budget high enough that nothing is cut off. Section 2 states the exact
commands. Section 5 answers (A), section 6 answers (B), and section 7 is the tool that makes the
difference between "a run finished" and "a run stopped" checkable by anyone else.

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
300s is not a guess: the completed run at `4082ce3` spent 65.96s of it (`c1` below), so the
budget is roughly 4.5x the longest observed run and no cell in this document is a truncated
measurement pretending to be a completed one. `--check` asserts exactly that, per log, by
comparing the `TOTAL` line's own seconds against the budget it names.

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
@@REPORT@@
```

## 4. Per-suite counts

One column per commit, taken from the first completed run of each. This is the table that settles
the question the brief singled out, because it is the suite list and not the headline: if a UI
suite failed at a commit, its fail count is in this grid.

```text
@@SUITES@@
```

## 5. Fact (A): does a cut-off run report better than it observed?

**Confirmed, at every commit in the bracket, and in two distinct forms.** Each `cut` cell in
section 3 is a run of the shipped default guard: every one exited 3, every one printed a `TOTAL`
line, and `tools/_run_audit.py` classes every one of them `VERDICT_LIE` -- never
`COMPLETED_GREEN`, never `COMPLETED_RED`. The two forms differ in what the log managed to observe
before the guard fired:

* **the dropped-failure form** -- a suite line above the headline reported `1 fail`, and the
  headline reports `0 fail`. This needs something to have failed before the trip, and at
  `4082ce3` / `fb6f327` / `e11385d` there is exactly one such failure in the tree (the dev4
  baseline file that `StaticCheckTest.test_no_machine_absolute_paths` names). This is the form the
  leader's sentence describes, and it reproduces.
* **the finished-enough form** -- at `2e39fa7` and `724b55f` nothing had failed when the guard
  fired, so the headline is not contradicted by any suite line, and the lie is the *other* one: a
  run that reached none of its 1161 cases still prints `TOTAL 4 pass, 0 fail` -- those 4 are the
  run's own steps, not test cases -- and still prints the shipped-asset green claim, which reads as
  a tier that passed. The audit calls this `a run that did not finish is presented as a completed
  verdict`, and it fires on every `cut` cell, at every commit.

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
@@ITEMS@@
```

```text
@@WINDOW@@
```

@@BCLAIM@@

## 6.1 The UI suites at 2e39fa7, which the brief asked to be settled

@@UICLAIM@@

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
@@AUDIT_CUT@@
```

A completed run of the same suite list, same machine, same day, at the other end of the window.
This one is genuinely green, which is the half of the demonstration that a gate which cries wolf
would fail:

```text
$ py -X utf8 docs/review/w8_bracket_measure.py --audit docs/review/w8_bracket_2e39fa7_c1.log
@@AUDIT_2E39@@
```

And the round-7 base, completed, which is red for one named reason and is not accused of anything:

```text
$ py -X utf8 docs/review/w8_bracket_measure.py --audit docs/review/w8_bracket_4082ce3_c1.log
@@AUDIT_DONE@@
```

### 7.2 The tool's own case table

```text
$ py -X utf8 tools/_run_audit.py --gate
@@CASEGATE@@
```

### 7.3 What the driver asserts about its own evidence

```text
$ py -X utf8 docs/review/w8_bracket_measure.py --check
@@CHECK@@
```

### 7.4 The path elision pass

```text
$ py -X utf8 docs/review/w8_bracket_measure.py --reelide
@@REELIDE@@
```

## 8. What this changes for the team

Four things, in the order someone can act on them.

1. **No tier verdict should be quoted without its audit.** `py -X utf8 tools/_run_audit.py <log>`
   exits 1 on a log that is a lie or was aborted, and `tests/test_run_audit.py` keeps that tool
   honest from inside the delivered tier (8 cases, measured 0.058 s standalone). A "0 fail"
   that has not been through it is a claim about a string, not about the tree.
2. **dev5 owns two defects here, and both are in `tests/`, not in the product.** The guard is
   checked after a suite is collected but before it is returned (`tests/harness.py:1479`), so the
   work of the suite that trips it is thrown away twice -- once from the stream, once from the
   list. And the shipped 50s default is below the measured cost of the tier it is supposed to
   bound: every completed run in this document, on every commit, needed 67s to 136s of wall time
   on a machine that was not idle. The minimal fix for the first is to let `run_suites` hand back
   what it observed before it raises, so a `TOTAL` line can only ever sum observations. The second
   is a decision about the contract's time allocation, not a code bug, and it belongs to the
   leader.
3. **The budget changes what the run measures, so a budget is part of a result.** The bracket's
   cells at 300s and 600s are not "the same run with more patience": they are a different
   measurement from the 70s and 150s runs, and the numbers they produce differ (section 6). Any
   quoted failure count should carry its `--budget`, and `w7_leader_findings.md` section 4 should
   be read as a statement about three low-budget runs.
4. **One deterministic failure in the window is named, owned and small.** `dev4`'s
   `docs/review/w5_dev4_shape_gap.py:25` still trips `StaticCheckTest.test_no_machine_absolute_paths`
   at every commit that carries it (`2e39fa7` and `724b55f` predate the file and are clean). It is
   the only failure that reproduced identically across reps, budgets and commits in this
   measurement, and it is a path literal in a review document.

## 9. Not covered, and where I disagree with the brief's framing

* **Every log is committed in the same step as it is written.** The fifteen cells are recorded one
  commit per run, not batched at the end, because a measurement that exists only in a working tree
  has been observed to not survive the round it was taken in (round 6, `cache/`). Nothing here is
  reconstructed from a transcript: `--report` re-derives every number in sections 3 to 6 from the
  committed logs, so an edit to a log after the fact shows up as a disagreement with the document.
* **Concurrency is not controlled, only measured.** Other members were running their own selftests
  while this matrix ran, which is why the load witness band is printed for every cell in section 3
  and why one cell spent 297.63s of a 300s budget. The *seconds* in this document therefore
  describe a loaded machine and are not comparable to a quiet window's; the *failure sets* are,
  because they repeated across reps.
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
* **Only the default suite list was measured.** `--full`, `--quick`, `--assets-check` and the
  recorded tier ledger are out of scope; nothing here says whether the 17-item effect exists at
  those tiers.
* **The 50s guard itself was not fixed, only shown.** `tests/selftest.py` and `tests/harness.py`
  belong to dev5, and the brief forbids me from touching them. Section 8 states the two-line change
  that would make a truncated run honest; it is dev5's to make or refuse.
* **I disagree with the brief's premise for goal 1.** The brief asks whether the regression window
  is `2e39fa7..e11385d`, which presumes the failures are located in commits. On this machine the
  same commits produce different failure counts depending on the `--budget` they are given, so a
  window cannot be named until a budget is fixed at which every commit in the bracket completes.
  Section 6 gives that budget for these five commits; a window should be argued from it, not from
  three low-budget runs.
* **Not proven either way:** whether the 17 failures are reachable at all on a quiet machine at a
  high budget. My completed cells say no; that is a measurement of this machine on this day, and
  the leader's runs were taken while other work was in flight.
