# Rounds 6 and 7 -- the budget position of the delivered tier

Written by dev8, 2026-12-14.  Sections 1-10 are the round-6 record: they were cut on `dev/8-w7` from the
base `e11385d`.  Section 11 is the round-7 re-measure on the round-7 base `4082ce3`, run from `dev/8-w8`
at tip `d86ff82`, and it withdraws one conclusion of sections 1-10 and names the condition sections 1-10
left unnamed.  This is a dated measurement record: every number below belongs to the commit it names, and
the commands that print them are printed too.  Round 7's withdrawals are 11.1: the delivered tier is not
"inside" its guard, and the seconds of a run the guard stopped are not the tier's cost.
It changes nothing that enforces a budget.  `tests/selftest.py`, `tests/harness.py`, every budget
constant and every slice figure are dev5's to move, and the decision rule in section 7 is written so
that it works whichever way dev5 lands.

## 1. The question this record answers

Contract 10.8 budgets the delivered (default) tier at a 45 s sum of slices -- core 4 s, render 4 s,
ui 11 s, cli 20 s, static 3 s, steps 3 s -- against a 50 s guard and the user's 60 s hard cap.  The
guard is code: `tests/harness.py:DEFAULT_BUDGET_S` (`:50`) is 50.0 and `:HARD_BUDGET_S` (`:51`) is
60.0, `tests/selftest.py:FULL_BUDGET_S` (`:83`) is 120.0 for `--full`, and
`LoadWitnessWiringTest.test_the_guard_and_the_exit_codes_are_untouched` in
`tests/test_static_rules.py` (`:1539`) pins all three plus the ordering guard < hard.  Two reports
came in against merged main: the delivered command exits 3 at 57.73 s and 64.78 s, and the tier table
prints `default not recorded`.  Both claims needed measuring rather than quoting, because 10.8's own
wave-A paragraph names the failure mode this section is about: "a guard that sits below the tier's own
finished spread reports a clock and a regression cannot be told apart from it".

## 2. The commands

```
py -X utf8 tests/selftest.py                 # the delivered tier, 50 s guard
py -X utf8 tests/selftest.py --full          # the wider tier, 120 s guard
py -X utf8 tests/selftest.py --tier quick    # the narrow tier, 50 s guard
```

All three ran on python 3.13.11, from this worktree, with `QT_QPA_PLATFORM` unset.  Round 6 read that as
"the desktop"; 11.2 shows it is the opposite -- `tests/harness.py` gives every suite child the offscreen
plugin when the caller does not name one, so sections 3-5 measure the offscreen tier and not the tier a
real window costs.  Each run prints its own per-suite table and its load-witness pair, which is what sections 4
and 6 transcribe; the raw output of the three runs quoted below is `cache/tmp/dev8/w7_default_run1.txt`,
`w7_default_run2.txt`, `w7_default_run3.txt` (scratch, gitignored -- the numbers are in this file
precisely so that they do not live only there).

## 3. Measured history of the delivered tier

| commit | when (UTC) | cases | total s | guard s | exit | measured by | load witness pair |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `2e39fa7` | 2026-12-14, round 5 | 1161 | 49.26 | 50 | 0 | dev7, reported | not transcribed |
| `724b55f` | 2026-12-14 04:34 | 1170 pass 10 skip | 47.10 | 50 | 0 | dev8, run 1 | 1.29x start / 1.40x end, both inside 1.60 |
| `724b55f` | 2026-12-14 04:37 | 1170 pass 10 skip | 49.05 | 50 | 0 | dev8, run 2 | 1.27x start / 1.46x end, both inside 1.60 |
| `724b55f` | 2026-12-14 04:41 | 1170 pass 10 skip | 45.93 | 50 | 0 | dev8, run 3 | 1.28x start / **1.84x end, above the 1.60 band** |
| `main @ 724b55f` | round 6 brief | not stated | 57.73 | 50 | 3 | lead, reported | not stated |
| `main @ 724b55f` | round 6 brief | 4 pass 0 fail | 64.78 | 50 | 3 | lead, reported | not stated |
| `e11385d` | 2026-12-14 04:54:00 | aborted: `4 pass 0 fail` | 55.68 | 50 | **3** | dev8 | 1.40x / 1.56x, both inside 1.60 |
| `e11385d` | 2026-12-14 04:54:57 | aborted: `4 pass 0 fail` | 52.41 | 50 | **3** | dev8 | 1.50x / 1.47x, both inside 1.60 |
| `e11385d` | 2026-12-14 04:55:53 | aborted: `4 pass 0 fail` | 52.38 | 50 | **3** | dev8 | 1.38x / 1.57x, both inside 1.60 |
| `e11385d` | 2026-12-14 04:59:40 | 1169 pass **1 fail** 10 skip | 47.92 | 70 (`--budget`) | **1** | dev8 | 1.27x / 1.34x, both inside 1.60 |
| `e11385d` | 2026-12-14 05:00:33 | 1169 pass **1 fail** 10 skip | 49.25 | 70 (`--budget`) | **1** | dev8 | 1.46x / **1.78x end above band** |
| `724b55f` | 2026-12-14 05:01:50 | 1170 pass 0 fail 10 skip | 51.32 | 70 (`--budget`) | 0 | dev8, A/B | **1.66x / 1.79x, both above band** |
| `724b55f` | 2026-12-14 05:02:51 | 1170 pass 0 fail 10 skip | 57.08 | 70 (`--budget`) | 0 | dev8, A/B | **1.64x start above band** / 1.40x |

Read the exit column before the seconds column.  The three `e11385d` rows whose exit is **3** are guard
truncations: their 52.38, 52.41 and 55.68 s say when the clock was stopped, not what the tier costs, and
CONTRACT 10.94 class 3 forbids quoting them as a tier figure.  The rows that exit 0 or 1 are the finished
ones, and they are the only tier costs this file carries; 11.3 adds the round-7 finished rows to them.

Four things in that table are load-bearing.

1. **The delivered tier does not finish green on the round-6 base.**  Under its own 50 s guard it
   aborted all three times (`BUDGET EXCEEDED: selftest budget 50.0s exceeded while running suite
   test_ui_docks`, exit 3), and when the clock is lifted the run still exits **1**: the item row reads
   `StaticCheckTest.test_no_machine_absolute_paths ... ['docs/review/w5_dev4_range_law.py:24 C:/Users/',
   'docs/review/w5_dev4_replica_stability.txt:13 C:/Users/', 'docs/review/w5_dev4_shape_gap.py:25
   C:/Users/'] is not false`.  All three files arrived in `e11385d`, the recovery commit, and the rule
   that refuses them is `tests/test_static_checks.py:test_no_machine_absolute_paths` (`:440`).  The
   budget question is therefore second in line: this tier is red before it is slow, and the fix belongs
   to whoever owns the recovered files, not to dev5.
2. **The guard sits inside the tier's own finished spread.**  Five runs of one command at two adjacent
   commits finished or aborted between 47.92 s and 57.08 s.  Three of the five crossed 50 s while two
   did not, and the ones that crossed were not the ones whose load witness said the machine was busy.
   That is precisely the condition 10.8 cites when it moved the guard from 45 s to 50 s: "a guard that
   sits below the tier's own finished spread reports a clock and not a regression".
3. **The A/B does not attribute the overrun to `e11385d`'s nine files, and it does not clear them
   either.**  The two A/B rows were taken six minutes after the `e11385d` raised-guard runs, on the same
   desktop, and both were slower (51.32 s, 57.08 s) while both were also labelled by their own witness as
   a loaded machine -- so they are not a clean control.  Restricting the comparison to runs whose pair sat
   inside the 1.60 band: `724b55f` finished at 47.10 s and 49.05 s, `e11385d` finished at 47.92 s and
   aborted at 52.38, 52.41 and 55.68 s.  Four in-band observations of the delivered tier at the new base
   and three of them crossed 50 s; two at the old base and neither did.  That is a real signal and a
   sample of four, which is not enough to bill `e11385d` for it: its only mechanism is the file walks in
   `test_static_checks` and `test_gates_wired` over 1202 added lines, and the drift between my own runs
   25 minutes apart at one commit is larger than that.
4. **The quiet band does not resolve this.**  The 52.38 s and 52.41 s aborts both printed a pair inside
   the 1.60 band, and the 47.92 s finish printed a pair inside it too, yet the two measurements differ by
   more than four seconds.  The band says "not overloaded", not "comparable", so a clause that reads
   "both runs were quiet, therefore the tree moved" is not sound at this resolution -- the burst medians
   (1.972 ms to 2.924 ms at the start of the same commit) move more than the ratio does.  Section 7's
   evidence clause therefore asks for the pair *and* the medians *and* the per-suite table.

## 3a. The same decomposition on the round-6 base

From `cache/tmp/dev8/e11385d_raised_run1.txt` (`py -X utf8 tests/selftest.py --budget 70`, 04:59:40Z,
1169 pass / 1 fail / 10 skip, 47.92 s, pair 1.27x -> 1.34x).  The `1 fail` is the absolute-path case of
section 3, not a timing artefact, and it costs 59.3 ms of the 3243 ms `test_static_checks` line.

| group | measured | 10.8 slice | overrun |
| --- | --- | --- | --- |
| core = `test_core_format` 2483 + `test_format_synthetic` 84 + `test_channels_synthetic` 126 + `test_material_columns` 1249 | 3.94 | 4 | -0.06 |
| render = `test_render_channels` 3737 + `test_render_debug` 1040 + `test_render_voxel` 535 | 5.31 | 4 | **+1.31** |
| ui = `test_ui_app` 7418 + `test_ui_docks` 8766 | 16.18 | 11 | **+5.18** |
| ui with `test_ui_warmup` 403 added | 16.59 | 11 | **+5.59** |
| cli = `test_cli_end_to_end` 13375 + `test_cli_empty_session` 18 + `test_cli_vram_pressure` 2235 | 15.63 | 20 | -4.37 |
| static = `test_static_checks` 3243 + `test_static_rules` 1707 | 4.95 | 3 | **+1.95** |
| `test_gates_wired` 1081 | 1.08 | none | **+1.08 unbudgeted** |
| steps, i.e. wall not attributed to a suite | 0.42 | 3 | -2.58 |
| **sum (ui without warmup)** | **47.92** | **45** | **+2.92** |

The shape is unchanged from `724b55f`: ui is over by about 5 s, static by about 2 s, render by about
1.5 s, `test_gates_wired` is unbudgeted at about 1.1 s, and the cli slice carries about 4.4 s of slack it
was never asked to carry.  In other words the delivered tier is not four seconds over a correct budget;
it is a correct total badly distributed over six groups, and the guard happens to fall inside the noise
of that distribution.

## 4. Where the delivered 47-49 s goes, measured per suite

Milliseconds from each run's own suite table on `724b55f`; the group column is 10.8's grouping, and the
slice column is 10.8's binding figure from the `d1c86f9` re-cut.

| suite | run 1 | run 2 | run 3 | group | slice s | worst vs slice |
| --- | --- | --- | --- | --- | --- | --- |
| `test_cli_end_to_end` | 13255 | 13268 | 12660 | cli | -- | -- |
| `test_cli_empty_session` | 20 | 17 | 17 | cli | -- | -- |
| `test_cli_vram_pressure` | 2297 | 2627 | 2074 | cli | -- | -- |
| `test_core_format` | 2517 | 2838 | 2498 | core | -- | -- |
| `test_format_synthetic` | 80 | 82 | 86 | core | -- | -- |
| `test_channels_synthetic` | 130 | 161 | 180 | core | -- | -- |
| `test_material_columns` | 1217 | 1264 | 1334 | core | -- | -- |
| `test_render_channels` | 3781 | 4078 | 3696 | render | -- | -- |
| `test_render_debug` | 1034 | 1028 | 983 | render | -- | -- |
| `test_render_voxel` | 577 | 536 | 551 | render | -- | -- |
| `test_ui_app` | 6880 | 7088 | 7041 | ui | -- | -- |
| `test_ui_docks` | 8533 | 8916 | 8407 | ui | -- | -- |
| `test_ui_warmup` | 396 | 377 | 373 | ungrouped | none | -- |
| `test_static_checks` | 3121 | 3501 | 3017 | static | -- | -- |
| `test_static_rules` | 1627 | 1673 | 1704 | static | -- | -- |
| `test_gates_wired` | 1032 | 1187 | 902 | ungrouped | none | -- |

Grouped, and against the slice figures:

| group | run 1 | run 2 | run 3 | slice s | overrun at the worst run |
| --- | --- | --- | --- | --- | --- |
| core | 3.94 | 4.35 | 4.10 | 4 | **+0.35** |
| render | 5.39 | 5.64 | 5.23 | 4 | **+1.64** |
| ui (app + docks) | 15.41 | 16.00 | 15.45 | 11 | **+5.00** |
| ui + `test_ui_warmup` | 15.81 | 16.38 | 15.82 | 11 | **+5.38** |
| cli | 15.57 | 15.91 | 14.75 | 20 | -4.09 (slack) |
| static | 4.75 | 5.17 | 4.72 | 3 | **+2.17** |
| `test_gates_wired` | 1.03 | 1.19 | 0.90 | none | **+1.19 unbudgeted** |
| steps, i.e. wall not in a suite | 0.61 | 0.41 | 0.41 | 3 | -2.59 (slack) |
| **sum** | **47.10** | **49.05** | **45.93** | **45** | **+4.05** |

The sum row is an identity, not an estimate: 10.8's slices add to 45 s and the worst run's wall clock is
49.05 s, so the tier as delivered finishes 4.05 s above the slice sum and 0.95 s below the guard.  Four
of six groups are over their own figure, and the two groups that pay for it (ui and static) are not the
group 10.8 tells a member to trim.

## 5. What 10.8 no longer describes, stated as facts

1. The slices are stale, not the guard.  `ui 11 s` was cut when `test_ui_app` finished at 5558 ms
   (`d1c86f9`); it now finishes at 6880-7088 ms, and `test_ui_docks` at 8407-8916 ms against the 3231 ms
   that cut recorded.  `static 3 s` was cut at 2.22 s; the two static suites now cost 4.72-5.17 s
   because the syntactic scans they run widened to more files.  10.8 has been re-cut five times for
   smaller movements than this, and the last re-cut (`bfb4261`, "the delivered guard is now 50 s") moved
   the guard without touching the slices -- it says so out loud: "the slices are not re-cut either".
2. `test_gates_wired` is unbudgeted.  It arrived in `13e1feb` ("tests(w6): call the two acceptance
   gates from inside the delivered tier") and costs 902-1187 ms inside the delivered tier.  No slice
   names it.  `test_ui_warmup` (`1a25c62`) is the other suite 10.8's group list never accounted for, and
   it costs 373-396 ms.
3. 10.8 has no figure for the case count, so a tier can grow and stay nominally inside budget.  The
   delivered tier measured 1170 pass / 10 skip here; dev7 recorded 1161 cases at `2e39fa7`.  The
   `--full` tier's own report says the delivered tier does not measure 10 cases costing 18.46 s of case
   time, which is the honest way to state a tier's coverage -- 10.8 states no equivalent.
4. `steps 3 s` has never been the number it looks like.  Unattributed wall clock in the delivered tier
   is 0.41-0.61 s, so the slice that is supposed to cover asset and demo steps is over-provisioned by
   roughly 2.4 s while ui is under-provisioned by 5 s.  The sum of the slices is therefore a
   mis-distributed 45 s, not an unaffordable one.

## 6. What the tier honesty machinery actually refuses, and why it said "not recorded"

The ledger is `cache/selftest/tier_ledger.json` (`tests/selftest.py:TIER_LEDGER`, `:425`), and `cache`
is gitignored and per-worktree.  A fresh checkout therefore has no tier history at all, and that is by
design rather than a defect.  There are four distinct "not recorded" paths, and they mean different
things:

| printed by | condition | consequence |
| --- | --- | --- |
| `tests/selftest.py:main` (`:1286`) | the run was filtered by `--suite` | a filtered run is not a tier, nothing is written |
| `:main` (`:1289-1298`) | the run exceeded the guard | **the tier entry is popped from the ledger**, and the run prints `stopped at the 50s budget` |
| `tests/selftest.py:record_tier` (`:459`, print at `:491`) | a load witness sample is missing | the entry is refused: "its %.2fs has no stated condition" |
| `tests/selftest.py:guard_note` (`:588`) | a recorded entry's `budget_s` differs from today's guard | the entry prints `under a raised/lower --budget N rather than the tier guard 50` |

This is the correction the round-6 brief needs: on a machine whose run exits 3, `default not recorded` is
the *consequence* of the guard trip, printed with the reason "this run stopped at the 50s budget, so its
case list is a prefix of the tier rather than the tier".  It is not independent evidence that the
delivered tier is unmeasured or does not exist.  On this tree the ledger does hold a default entry
(45.93 s against `budget_s` 50.0, recorded 2026-12-14T04:37:36Z), and the same file's `full` entry
records 64.27 s against 120.0.  Any claim of the form "the tier ledger admits there is no delivered
tier" must therefore name which of the four paths printed it, or it is unfalsifiable.

Two more behaviours of the same machinery were measured on this base and both matter to anyone reading a
ledger line rather than a log:

* **A stopped run hides a case failure behind its own headline.**  All three aborts printed
  `TOTAL 4 pass, 0 fail, 0 error, 0 skip (0 blocked)` while the suite table eleven lines earlier printed
  `suite test_static_checks 3243 ms 17 pass 1 fail`.  The guard aborts before the item table is built, so
  the `TOTAL` counts only the `steps` rows -- README's phase-16 section documents the same masking for the
  `4 pass` runs.  Read a stopped tier from its `suite` lines, never from its `TOTAL` line.
* **A raised-guard run writes the default tier anyway, and only the note distinguishes it.**  The
  `--budget 70` run recorded `default 47.92 s ... under a raised --budget 70.00 rather than the tier
  guard 50`, and the ledger entry carries `"budget_s": 70.0` where the honest entry carries `50.0`.  This
  worktree's ledger now ends with `default 57.08 budget_s 70.0 2026-12-14T05:02:51Z` -- a number 7.08 s
  past the guard it never answered to, sitting in the field a later reader treats as the delivered tier.
  That is the printed consequence 10.8's closing paragraph describes, and it is why quoting "the ledger
  says the default tier is X" has to quote `budget_s` with it.

## 7. The decision rule, for both outcomes

dev5 is shrinking the tier under the same 50 s guard and under the same prohibition on editing the
guard.  This round presumes neither outcome; the rule below is what each outcome requires, and it is
written so nobody has to invent a rationale afterwards.

**Case 0, which is the state of the base.**  Before either case is argued, the delivered tier has to
*finish*: `py -X utf8 tests/selftest.py` exits 1 on `e11385d` because three recovered audit files carry a
machine-absolute path (`docs/review/w5_dev4_range_law.py` 24, `docs/review/w5_dev4_replica_stability.txt`
13, `docs/review/w5_dev4_shape_gap.py` 25), which `test_no_machine_absolute_paths` refuses.  A budget
discussion built on a red tier is moot, the fix is a two-line change in dev4's own files, and it is not
dev5's suite to trim.  Until it lands, every "the tier costs N seconds" claim must name whether it came
from the `TOTAL` line (which the abort masks) or from the suite lines.

**Case A -- dev5 brings the delivered tier back under 50 s on a quiet machine.**  Then record it, do
not "fix" the stale prose by deleting it.  10.8 gains a dated re-cut paragraph stating the commit, the
command, the finished spread of at least two runs, the load-witness pair of each with its burst medians,
and a slice table whose every slice is at or above its highest observed group value -- which is 10.8's own
standing rule and the one the current table breaks.  The guard stays 50.0.  The README's present-tense 45 s
sentences are corrected to the 50 s guard and the 60 s ceiling (they are false on merged main today: the
`--full` paragraph, the two sentences in the load-witness paragraph, the `test_the_guard_and_the_exit_codes_are_untouched`
sentence, and the slice paragraph that says the four slices sum "to the 45 s the default tier guards",
while `test_static_rules.py:LoadWitnessWiringTest` pins 50).  No `--budget` default is introduced, per
10.30.

**Case B -- dev5 cannot get the tier under 50 s, and the tier's own quiet-machine spread straddles the
guard.**  This is what the base measures today: of the four in-band observations of `e11385d`, three
crossed 50 s and the fourth finished at 47.92 s.  It is *not yet* grounds to move anything, because a
tier that is red exits 1 before the clock is decided.  Should it become the state of a green tier, the
guard may be re-based only on evidence:

1. at least two runs of `py -X utf8 tests/selftest.py` on the candidate commit whose load-witness *pair*
   is inside the 1.60 quiet band **and whose burst medians agree to within about 10%**, both finishing
   above 50 s -- a single overrun, or an overrun whose end sample is outside the band, is a loaded machine
   and re-bases nothing, and section 3's measurements show the ratio alone cannot separate a 47.92 s run
   from a 52.38 s one;
2. one run of the same commit under a `--budget` high enough to finish, so the evidence quotes a *finished*
   tier rather than a truncated prefix, with its `guard_note` line printed beside it;
3. a per-suite table showing which group moved and by how much, since a re-base that does not name the
   group is a budget increase wearing a measurement's clothes;
4. the slices re-cut to the new observed maxima *before* the guard moves, because 10.8's principle is
   "every slice at or above its highest observed value, so a slice overrun is a signal" -- on today's
   tree that alone accounts for 10.7 s of the 4.05 s overrun, and a slice re-cut may not raise the total
   above the new guard;
5. the user's 60 s ceiling untouched, and the new guard strictly below it, which is what
   `test_the_guard_and_the_exit_codes_are_untouched` pins;
6. the assertion count, the case list and the five exit codes untouched -- the guard moves so the tier
   can keep its assertions, never so it can drop them;
7. **signer: the lead.**  A guard re-base is the one budget act this project has never taken on a
   member's own authority (`bfb4261` was made "on the user's instruction after wave A"), and 10.30
   already put "raising the guard" outside a run's own discretion.  dev8 and dev5 both file the evidence;
   the lead decides, and the decision is recorded in 10.8 the way the 50 s move was.

**Either case, and independent of it.**  `steps 3 s` is trimmed to its measured value and the freed
allowance is stated as freed, not silently spent; `test_gates_wired` and `test_ui_warmup` get named in
the group table because they are inside the delivered tier whether or not 10.8 says so; and the delivered
tier's coverage line (cases measured, cases not measured, what they cost) gains a figure in 10.8, since
that is the only part of the budget a reader can check without a machine.

## 8. Reports I could not reproduce

- **64.78 s exit 3 on merged main, from the round-6 brief.**  The *shape* is reproduced and the magnitude
  is not.  Three runs of `py -X utf8 tests/selftest.py` on the round-6 base `e11385d` from this worktree
  aborted at 55.68, 52.41 and 52.38 s with exit 3 and the same `TOTAL 4 pass, 0 fail` line, so the brief's
  report is not a different tree and not a filtered run -- it is the delivered guard tripping.  64.78 s is
  14 s past my worst abort and I have no observation of it, and the brief's other figure (57.73 s) sits
  just above my worst, so I record the two magnitudes as reported-not-reproduced while treating the exit
  code and the masked summary as measured here.  Three earlier runs of `724b55f`, the commit the previous
  round was cut against, finished at 45.93, 47.10 and 49.05 s exit 0 -- that pair of bases is the reason
  the brief and my measurements disagree by seven seconds and the same exit code is not the same event.
  Anyone who needs the exact magnitude load-bearing should paste the run's load-witness pair, because that
  pair is exactly what distinguishes a slow machine from a slow tier.  Round 7 found the second variable
  the pair cannot see: the same tier run with a real Qt window finished at 78.13 s (11.3), so 57.73 s and
  64.78 s sit inside the cost of that condition while my 52.38-55.68 s aborts sit inside the cost of the
  offscreen one.  The brief and this file were never in conflict about the tree; they measured two plugins
  and neither log said which one it was using.
- **49.26 s / 1161 cases at `2e39fa7`, from dev7's `docs/review/w5_baseline.md`.**  I did not run that
  commit.  Note while quoting it: the same log prints "of the 180s budget" and "of the 300s budget"
  beside commands that are the shipped tiers, and no shipped guard is 180 s or 300 s (50/50/120, pinned)
  -- so those lines transcribe a `--budget` run, and the 49.26 s figure's guard is not stated.  I am
  reporting that to dev7 rather than editing dev7's log.

## 9. Who owes what

| party | owes | gate |
| --- | --- | --- |
| dev5 | the tier back inside 50 s, or the two-run + per-suite evidence of 7.B | `py -X utf8 tests/selftest.py` exit 0 |
| dev8 (round 6) | 10.8's stale prose corrected to measured reality, the README's 45 s sentences, the anchor defects in the manuals it owns, and this record | `py -X utf8 docs/review/check_anchors.py` exit 0 on the files it owns |
| dev8 (round 7) | the withdrawn 10.8 margin sentence, CONTRACT 10.94 (the three-outcome rule and its sample requirement), the 28 live anchor defects the round-7 base carries in the manuals, and section 11 below | `py -X utf8 docs/review/check_anchors.py` exit 0, `py -X utf8 tools/_rename.py --gate` exit 0 on fingerprint `2a5bbe44ca8133ce` |
| dev4 | the three recovered files the base is red on: `docs/review/w5_dev4_range_law.py:24`, `w5_dev4_replica_stability.txt:13`, `w5_dev4_shape_gap.py:25` each carry a `C:/Users/` literal that `StaticCheckTest.test_no_machine_absolute_paths` refuses, and the same scripts import a module (`dev4_w6_census`) that the recovery commit did not deliver | `py -X utf8 tests/selftest.py static` exit 0 |
| lead | the signer for a guard re-base, and the ruling on whether ui or static gets trimmed | -- |

## 10. The 10.x series, re-verified against the merged tree

`docs/CONTRACT.md` carries **92** headed 10.x items on this tree (10.1-10.93 with no 10.28; counted with
`py -X utf8 -c` over the `^## 10.N` headers, not from memory).  Two layers of them are checkable from the
repository: the **cite layer** -- does a named symbol still live at the cited line -- which is mechanical
and covers every item, and the **fact layer** -- is the sentence itself true of the tree -- which is
per-item work.  This round re-measured the fact layer for the items the round is about (10.79-10.82, 10.8
with 10.92, and 10.90-10.93) and settled the rest by the cite layer, because what remains of them is a
ruling, a dispatch record, or a measurement already transcribed with its date and condition elsewhere in
this file.

| item | what it asserts about the tree | status | settled by |
| --- | --- | --- | --- |
| every 10.x item, cite layer | each `.py` anchor in the manuals names a symbol that exists at the cited line | **verified twice; round 7 repaired the 26 live defects the base carries, and 6 more in this log** | round 7: `py -X utf8 docs/review/check_anchors.py` exits **0** on the whole tree (`TOTAL files 28, symbol anchors 181, bare numeric cites 993, in-line locators 950, historical cites 36, scratch cites 57, generic cites 5, live defects 0, log cites 105`), and `--strict` over the eight files this round owns exits **0** (`files 8, symbol anchors 169, bare numeric cites 315, in-line locators 560, historical cites 22, scratch cites 18, generic cites 5, live defects 0`).  Whole-tree `--strict` still exits 1 on 105 dead cites inside *other* rounds' dated logs, which is by design and is not this round's to rewrite.  Round 6's run of the same gate, kept as history: exit 0 with 143 symbol anchors, 305 bare cites, 509 locators, 19 history-labelled, 0 defects over the seven manuals |
| 10.79 | v4 stores a node's span fine to coarse, LOD 0 is the finest, no reader sorts, the mesh row is appended last | **verified** | `model.py:HierarchyIndex.representations` def `:689`; `:696-697` reads "There is therefore no sort here, and none may be added"; mesh-appended-after-every-level `:701`; the same sentence in `resource.py:345-346` and `:857` |
| 10.80 | coarsest and finest are named by value over voxel rows, with one tie-break: smallest LOD number, i.e. earliest stored | **verified in code** | `model.py:_voxel_end_by_error` def `:76` with the mesh skip at `:104` and **strict** comparisons at `:108` and `:110` -- a strict compare keeps the *first* member of a tie group, and every caller passes the stored order -- so a ladder whose errors are all equal answers one entry from both ends (`finest_voxel` `:143`, `coarsest_voxel` `:154`) |
| 10.80 | the external builder witness `AssemblyTreeResources.h:57` | **not verifiable here** | the file is outside this repository.  10.80 keeps it as a reported claim; no number this round wrote depends on it |
| 10.81 | no positional read of a representation list survives outside the stand-ins it names | **verified** | census of `atreeviewer/**` for `(reps\|rep_ids\|ladder\|representations)[0]`/`[-1]`: no end-of-ladder read anywhere outside the tolerated `controller.py:_coarsest_voxel` `:538` (used `:1566`) and `facade.py:pick_voxel` `:972`, `:1012`, `:1020`; `dict_rows[0]` in `facade.py` is a comment (`:864`, `:1030`) and a type message (`:1053`), not a read |
| 10.82 | one ASCII refusal line, byte-identical in both readers; a decrease is refused, a tie is not | **verified** | the literal `"node %d voxel span is not stored fine to coarse: lod_error %g then %g "` at `container.py:766` and `atreeviewer/cli/_fallback.py:1108`; `_check_voxel_spans` def `:1062`; the gate-order cites land on the raises they name: `container.py:validate` container gates `:312-338` and array-table agreement `:371-391`, `model.py:node_voxel_representations` out-of-range span `:682-686` |
| 10.8 / 10.92 | what the delivered tier costs and where the 50 s guard sits in it | **re-measured in round 7; neither the 45 s slice sum nor the 50 s guard holds** | three offscreen runs of the delivered tier finished at 54.19, 60.85 and 61.55 s with exit 1 (1209 pass / 1 fail / 11 skip), and the same command under its own 50 s guard aborted at 61.45 s with exit 3 (11.3).  The round-6 aborts at 52.38, 52.41 and 55.68 s in section 3 are truncations and are not tier costs |
| 10.90 | this round adds, rewords and renames no outward-visible string | **verified on the round-7 base; the round-6 exit-1 finding is superseded** | `py -X utf8 tools/_rename.py --gate` on `dev/8-w8` exits **0** and prints fingerprint `2a5bbe44ca8133ce` (1343 strings, 35 files, 60555 chars), so the four allowlist rows that made round 6 report exit 1 no longer refuse anything on this base.  Round 6's exit 1 was measured at `e11385d` and in a detached worktree of it, and is kept here as the record of that tree |
| 10.91 / 10.93 | the anchor gate's own counts, and that the gate is required | **verified; the gate is unwired** | `tests/selftest.py` and `tests/test_gates_wired.py` never invoke `docs/review/check_anchors.py` (grep of both).  10.93 states the requirement and the smallest honest case that would satisfy it; `tests/**` is outside this round's write set, so it is reported, not fixed |

The census that backs the tie and decrease numbers quoted in 10.80-10.82 and in FORMAT 8.1 was re-run on
this tree, from bytes and without importing `atreeviewer`: `py -X utf8 docs/review/w4_tie_census.py
assets/yoshino_cherry_01` on 2026-12-14 printed A `20311c3d8aa70546` spans 2361 / single 1180 /
coarse_ties 94 / fine_ties 0 / non_nondecreasing 0; B `71ad639df4ecf719` 1573 / 786 / 1 / 0 / 0;
C `06fea5620e634684` 1235 / 617 / 0 / 0 / 0; D `80568f377664f445` 291 / 145 / 0 / 0 / 0; total 5460 spans,
95 coarse-end ties, 0 fine-end, 0 decreasing.  Two reading notes, because they have caused confusion
before: the multi-level denominators in 10.80 ("94 of the 1181", "1 of the 787") are spans minus single
level, and this script's key names are the *renamed* ones -- `docs/review/w3_numbers_diff.py:19-21` maps
`ties_coarse_end` to `coarse_ties` and `ties_fine_end` to `fine_ties`, which is why the manuals print the
canonical names and this table prints the probe's.

Two findings from this pass are not mine to fix, and are reported rather than edited:

- `model.py:138` (the `finest_voxel` docstring) says the argument is in the order
  ":meth:`HierarchyIndex.rep_ids` returns it".  `HierarchyIndex` has no `rep_ids`; the method is
  `representations` (`model.py:689`).  The sentence names the right thing and cites a symbol that does not
  exist.  It is already on record at `docs/NAMING.md:1409-1410`, and `atreeviewer/**` is dev3/dev6's set.
- 10.82's oracle cite read `_fallback.py:_check_voxel_spans`, which is ambiguous: that basename exists only
  under `atreeviewer/cli/`, never under `atreeviewer/core/`.  I pathed it (same line, one edit) so the next
  reader does not go looking in `core/`.

## 11. Round 7: the same tier on base `4082ce3`, measured under both Qt conditions

Round 7 exists because this file and the lead's log disagreed.  The lead reports two *completed* runs of
the delivered tier with **17 failures** apiece; sections 1-10 report **one** failure and a tier that
finishes near 47 s.  Both were measured.  They differ by two commits of base and by one condition that
sections 1-10 never named, which is which Qt plugin the suite children ran under.  Everything below was
run on `dev/8-w8` at tip `d86ff82` (the five round-6 docs commits, cherry-picked onto `4082ce3` at
13:47:07Z), in this worktree, on python 3.13.11, and the raw logs are `cache/tmp/dev8/w8_run_1.txt`,
`w8_run_2.txt`, `w8_run_3.txt`, `w8_default.txt`, `w8_windows_full.txt`, `w8_win_suite.txt`,
`w8_staticcase2.txt` (scratch, gitignored; the numbers are transcribed here so they do not live only there).

### 11.1 What round 7 withdraws

1. **CONTRACT 10.8's "the delivered run now sits 10.8 s inside that guard and 25.8 s inside the user's
   60 s ceiling" is withdrawn, in place.**  Both differences were computed from runs that the guard
   stopped: exit 3, `tiers: default not recorded`, headline `TOTAL 4 pass, 0 fail`.  A stopped run has no
   finished cost, so that sentence was arithmetic on a truncated prefix.  No *completed* run of the
   delivered tier recorded anywhere in this repository costs the 34.2 s the sentence implies (11.6), and
   11.3's three completed runs cost 54.19, 60.85 and 61.55 s under the cheapest of the two conditions.
2. **Aborted seconds are not tier costs, including in this file.**  Section 3's `e11385d` rows
   (52.38, 52.41, 55.68 s, exit 3) and section 8's abort stand as evidence that the 50 s guard trips and
   as nothing else; section 3 now says so directly above its load-bearing list, and CONTRACT 10.94 makes
   it a rule rather than a reading habit.
3. **Section 2's "not under `QT_QPA_PLATFORM=offscreen`" was wrong**, so sections 3-5 measured the
   offscreen tier.  That is the cheaper tier by roughly 14 s and the one that cannot see 16 ui cases.
   Nothing in sections 3-5 is discarded on that account -- the numbers are what they measured -- but they
   are labelled offscreen from here on.

### 11.2 The condition that decides what the ui tier can see

`tests/selftest.py:header` echoes the caller's variable and nothing else (`:693`), so a log line reading
`qt platform <unset>` describes the *parent* process.  The suites do not run in the parent:
`tests/harness.py:child_env` (def `:98`, plugin line `:105`) sets `QT_QPA_PLATFORM` to `offscreen` with
`setdefault` for every child, which a caller can only override by naming a plugin itself.  Four runs of the
delivered command on one commit, three with the variable unset and one with `QT_QPA_PLATFORM=windows`:

| suite | offscreen | windows | what the difference is |
| --- | --- | --- | --- |
| `test_ui_app` | 7314 ms, 104 pass, 0 fail | 9364 ms, 103 pass, **1 fail** | one case needs a real window to be measurable |
| `test_ui_docks` | 12127 ms, 275 pass, 0 fail | 22093 ms, 260 pass, **15 fail** | 15 cases flip colour, and the suite costs 9.9 s more |
| `test_ui_warmup` | 431 ms, 30 pass, 0 fail | 850 ms, 30 pass, 0 fail | cost only, no colour change |
| `test_static_checks` | 3473 ms, 17 pass, 1 fail | 5810 ms, 17 pass, 1 fail | the same one failure, 2.3 s more |

The counts add up in both columns (104 = 103 + 1, 275 = 260 + 15), so no case was skipped or filtered into
the gap: **16 ui cases change colour with the plugin, and the whole tier costs about 14 s more with a
window.**  A claim of the form "the delivered tier costs N seconds" or "the delivered tier is green" is
incomplete until it names the plugin, which is why 10.94 puts the condition inside the sample requirement
instead of in a footnote.

### 11.3 Completed runs, plus the one truncation, all on `d86ff82`

| # | command | condition | printed TOTAL | wall s | guard s | exit | 10.94 class | load witness pair (start / end) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | `py -X utf8 tests/selftest.py --quiet --budget 90` | offscreen | `1209 pass, 1 fail, 0 error, 11 skip (0 blocked)` | 54.19 | 90 | 1 | 2 finished, red | 1.43x / 1.29x, medians 2.611 / 3.013 ms, 13:48:43Z |
| 2 | same | offscreen | same counts | 61.55 | 90 | 1 | 2 | 1.34x / 1.58x, medians 2.362 / 3.081 ms, 13:49:49Z |
| 3 | same | offscreen | same counts | 60.85 | 90 | 1 | 2 | 1.58x / 1.56x, medians 2.592 / 3.350 ms, 13:50:55Z |
| 4 | `py -X utf8 tests/selftest.py --quiet` | offscreen | `4 pass, 0 fail, 0 error, 0 skip` -- over 16 streamed `suite` lines, one of which prints `test_static_checks ... 1 fail` | **61.45** | **50** | **3** | **3 truncated** | 1.23x / 1.56x, medians 2.507 / 2.002 ms, both in band |
| 5 | `QT_QPA_PLATFORM=windows py -X utf8 tests/selftest.py --quiet --budget 200` | windows | `1193 pass, 17 fail, 0 error, 11 skip (0 blocked)` | 78.13 | 200 | 1 | 2 | 1.41x / 1.32x, medians 2.525 / 3.210 ms, 14:07:38Z |
| 6 | `QT_QPA_PLATFORM=windows py -X utf8 tests/selftest.py --quiet --budget 200 --suite ui_docks --suite ui_app --suite ui_warmup` | windows | `398 pass, 16 fail, 0 error, 0 skip` | 31.20 | 200 | 1 | **not a tier** -- the run itself prints `tiers: not recorded, this run was filtered by --suite ui_docks,ui_app,ui_warmup` | in band |

Reading of that table, stated as arithmetic and not as opinion:

* Run 4 is the *delivered* invocation, and it is class 3: `BUDGET EXCEEDED: selftest budget 50.0s exceeded
  while running suite test_ui_docks`, then `the budget was exceeded, this run fails`, then
  `tiers: default not recorded, this run stopped at the 50s budget`.  Its 61.45 s is the moment the guard
  was noticed, not the tier's cost, and its `4 pass` headline is the empty-list artefact 10.92 Fact 3
  describes mechanically.
* The cheapest **finished** run of the delivered tier is 54.19 s (run 1).  The 50 s guard therefore sits
  below the tier's own observed minimum, in the cheaper of the two conditions: the delivered command
  cannot reach class 1 on this tree by waiting for a quieter machine, and runs 1-3 spread 7.36 s while all
  six of their witness samples stayed inside the 1.60 band.
* The real-window condition finishes at 78.13 s (run 5), which is **18.13 s past the user's 60 s ceiling**.
  One finished observation, so the spread of that condition is unmeasured (11.7), but a single 78.13 s
  finish is enough to show that no guard value in `(0, 60]` makes the delivered tier acceptable in it.
* Runs 1-3 and 5 all print `under a raised --budget N rather than the tier guard 50` in the ledger, which
  is the behaviour section 6 documents: a raised-guard run does write the default entry, carrying its own
  `budget_s`.  Quoting one of those seconds figures without `budget_s` misstates the delivered tier.
* The three finished offscreen runs and the finished windows run all exit **1**, never 0.  The tier is red
  before it is slow in both conditions, which is what section 7's Case 0 said about `e11385d` and what
  11.4 shows is still true two commits later.

### 11.4 The 17 failures, and which of them are the same failure

`test_static_checks` costs one case in every run, in both conditions, and it is not a timing artefact:

```
py -X utf8 -m unittest -v tests.test_static_checks.StaticCheckTest.test_no_machine_absolute_paths
AssertionError: ['docs/review/w5_dev4_range_law.py:24 C:/Users/',
'docs/review/w5_dev4_replica_stability.txt:13 C:/Users/',
'docs/review/w5_dev4_shape_gap.py:25 C:/Users/'] is not false : delivered code must not hardcode a
machine path:
Ran 1 test in 0.087s
FAILED (failures=1)          exit 1
```

The three offending files are the recovered round-5 audit files, the guard is
`tests/test_static_checks.py:test_no_machine_absolute_paths` (`:440`), and the files are not in this
round's write set, so dev4's owner fixes them and dev8 does not.

The other 16 appear only under a real window (run 5; the same 16 in run 6, which is why the filtered run
prints `16 fail`):

| suite | case |
| --- | --- |
| `test_ui_app` | `TestRealAssetLaunch.test_a_load_in_flight_is_not_reported_as_a_render_failure` |
| `test_ui_docks` | `TestEmptyViewportResize.test_an_idle_empty_viewport_repaints_the_gradient_once_after_a_resize` |
| `test_ui_docks` | `TestHierarchyOutline.test_a_selected_row_still_paints_its_fold_mark` |
| `test_ui_docks` | `TestHierarchyOutline.test_the_eye_mark_follows_the_frame_and_not_the_selection` |
| `test_ui_docks` | `TestHierarchyOutline.test_the_row_paints_one_fold_mark_in_two_orientations` |
| `test_ui_docks` | `TestHierarchyOutline.test_the_tab_fits_a_dock_the_window_can_actually_hand_out` |
| `test_ui_docks` | `TestHudControlAlignment.test_the_four_control_rows_share_one_label_column` |
| `test_ui_docks` | `TestMaterialEditorGrid.test_a_colour_row_chips_its_colour_on_the_control_column` |
| `test_ui_docks` | `TestMaterialEditorGrid.test_the_list_is_divided_from_the_picker_by_one_rule` |
| `test_ui_docks` | `TestMenuCheckBoxInset.test_a_checkable_row_insets_the_box_as_much_as_it_pads_it` |
| `test_ui_docks` | `TestMenuCheckBoxInset.test_the_layout_menu_of_a_live_window_is_inset_too` |
| `test_ui_docks` | `TestThemedIcons.test_a_panel_carries_the_glyph_from_the_moment_it_is_built` |
| `test_ui_docks` | `TestThemedIcons.test_an_unarmed_dock_under_the_old_properties_loses_the_corner` |
| `test_ui_docks` | `TestThemedIcons.test_the_combo_arrow_tapers_and_carries_the_accent` |
| `test_ui_docks` | `TestThemedIcons.test_the_dock_corner_carries_a_visible_drawn_glyph` |
| `test_ui_docks` | `TestThemedIcons.test_the_platform_answer_is_not_a_theme_glyph` |

Fifteen are geometry, glyph or theme measurements taken from a painted dock, and one is a load-in-flight
reporting case.  They are dev3's and dev6's subject, not dev8's: `atreeviewer/**` and `tests/**` are
outside this round's write set, and this record states the list without predicting what either of them
lands.  The lead's stated regression window for them is `2e39fa7..e11385d`; I did not bisect it, so I
record it as the lead's, and 11.3 is the first measurement of these cases on `4082ce3`.

### 11.5 The sample rule these numbers actually support

CONTRACT 10.94 states the rule; what belongs here is why that shape and not a stricter or looser one.

* **At least three finished runs of one command on one commit.**  Runs 1-3 are three of one command and
  spread 7.36 s, which is larger than every budget decision this project has taken on the tier (the 45 to
  50 s move was 5 s).  Two runs would have shown 54.19 and 61.55 s and invited a guard at 55 s.
* **The plugin must be part of the identity of the run, not an environment detail.**  Runs 1-3 and run 5
  are the same command, same commit, same desktop, and differ by 16.58 s of wall and 16 cases.
* **Both witness samples inside the 1.60 band, plus their burst medians.**  All six samples of runs 1-3 and
  both of run 5 and run 4 are inside the band, and run 4 still cost 13.6 s more than run 1.  Section 3's
  conclusion holds on the round-7 base: the band says "not overloaded", never "comparable", so it cannot
  be the thing that legitimises comparing two seconds figures.  11.3 therefore prints the medians beside
  every ratio.
* **A run is void as evidence of cost when the guard stops it, whatever its headline says.**  Run 4 is the
  delivered invocation and prints the greenest-looking `TOTAL` in this file.
* **A guard is defensible only at or above the worst of three quiet finished runs plus the observed
  spread of those runs.**  On this tree that is 61.55 + 7.36 = 68.91 s offscreen and, in the windowed
  condition, one observation of 78.13 s with an unmeasured spread.  Both exceed the user's 60 s ceiling.
  Stated as a consequence for the lead, not as a pre-emption of dev3 or dev5: no guard value below the
  ceiling fits the delivered tier today in either condition, so the choice is between shrinking the tier,
  re-ruling the ceiling, or ruling which plugin *is* the delivered tier.  Section 7's Case A and Case B
  both presume a finished spread, and neither is reachable from a guard move alone.

### 11.6 Reported to me, and not reproduced here

* 1193 pass / **17 fail** in **58.46 s** at `fb6f327` under `--budget 70`, and 1153 pass / 17 fail in
  **62.46 s** at `e11385d` under `--budget 150`, both from the round-7 brief.  I did not run `fb6f327`, and
  my `e11385d` runs are the round-6 ones in section 3.  Their 17-fail counts agree with run 5's list, and
  their seconds are *below* run 5's, which is what an offscreen-plus-windows mix or a different desktop
  would produce; the brief does not state the plugin, so I record both as reported-not-reproduced and
  quote them only as agreement about the failure count.
* The lead's A1 list in `docs/review/w7_leader_findings.md` names twelve delivered-run seconds figures
  "across the same tree family": 34.2, 47.92, 49.25, 52.38, 52.41, 55.68, 57.73, 58.13, 58.46, 60.16,
  62.46, 64.78 s.  Sorted by 10.94's classes, seven of the twelve are truncations rather than costs: 58.13
  and 60.16 s print exit 3 with `TOTAL 4 pass, 0 fail` in the lead's own block, 52.38, 52.41 and 55.68 s do
  so in section 3 above, and 57.73 and 64.78 s were reported to round 6 as exit 3 on merged main (section 3
  rows 6-7, section 8).  What is left is a finished set of five: 34.2 s (the unreproduced figure above),
  47.92 and 49.25 s from section 3, and 58.46 and 62.46 s from the lead.  Add the three runs of 11.3 and the
  A/B pair of section 3, and nine finished observations of the delivered tier spread **47.92 to 62.46 s with
  seven of them above 50 s.**  They were taken on four adjacent commits under four raised guards, each with
  its own `budget_s` printed beside it, which is what makes them a distribution of the tier rather than of a
  machine.  A1's conclusion therefore survives being stated only with class-2 seconds,
  which is the strongest form of the argument and needs no truncated run in it.  I do not own that file and
  have not edited it; this is the reading I would offer it.
* The **34.2 s** completed run that made 10.8's "10.8 s inside that guard" arithmetic look plausible.  I
  have no log of it and none of my finished runs is within 20 s of it.  It is the number this round cannot
  reproduce, and 11.1 removes its conclusion from 10.8 regardless.
* dev7's 49.26 s / 1161 cases at `2e39fa7` (section 8, unchanged): still unrun by me, still printed beside
  a guard the shipped code does not have.

### 11.7 What this section does not cover

* The windowed condition has **n=1** (run 5).  Its spread, and therefore whether 78.13 s is typical or a
  high sample, is unmeasured.  Run 6 is the only other windowed observation and it is a filtered slice, so
  it constrains the ui group's cost (31.20 s for three suites) and nothing else.
* `--full` and `--tier quick` were not re-run this round.  The quick/full figures in sections 3-6 are
  round-6 ledger lines at earlier commits, and the `full 64.27 s` entry quoted there is already past the
  60 s ceiling under its own 120 s guard, which nobody has re-measured since.
* No attempt was made to attribute the 14 s plugin gap to a mechanism (Qt's own window composition, real
  expose events, or the case that paints and then measures).  Naming a mechanism would be dev3's call.
* The docs edits this round are prose inside `docs/` only; `tests/`, `atreeviewer/` and `tools/` were not
  touched, and every run above printed `test_static_checks 17 pass 1 fail`, which is the suite that reads
  `docs/`, so the prose did not move a case either way.

