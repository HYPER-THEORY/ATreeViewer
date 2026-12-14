# Round 6 close-out - what the leader measured on the merged tree

Author: the team leader. Date: 2026-12-14, local time 12:20 - 13:40.
Tree: `main`. Base of the round: `2e39fa7` (round-4 tip) -> `724b55f` (round-5 merges) ->
`e11385d` (recovered round-5 evidence) -> `fb6f327` (round-6 merges, this file's tree).
Nothing here was pushed. Every number below was produced by the command printed next to it on
this machine (RTX 4060 Laptop, Vulkan, 1463x914 logical, DPR 1.75, `QT_QPA_PLATFORM=windows`).
A number that came from a member report instead of a leader run is labelled **reported**.

## 0. CORRECTION, written at the round-7 close-out (2026-12-14, later same day)

Finding B below is **withdrawn as to cause**. Its measurements were real; the inference drawn
from them was wrong, and the error was mine.

What I claimed: the 17 UI-tier failures were "introduced by the round-5 wave", bracketed to
`2e39fa7..e11385d`, resting on `2e39fa7` being "the last known completed run with zero UI
failures (1161 pass / 0 fail, dev7, reported)".

What a leader run on this machine says, at that very anchor commit, with the desktop plugin
exported instead of inherited:

```
worktrees/_lead_2e3 @ 2e39fa7
  ATREEVIEWER_ASSETS=... QT_QPA_PLATFORM=windows \
  py -X utf8 tests/selftest.py --quiet --budget 200 --suite ui_docks
  exit 1
  suite test_ui_docks  21402 ms  260 pass  15 fail  0 error  0 skip
  TOTAL 265 pass, 15 fail, 0 error, 0 skip (0 blocked) in 22.14s of the 200s budget
```

`2e39fa7` is **not** green on the delivery desktop; the same 15 dock failures are there. So the
bracket `2e39fa7..e11385d` is empty as a causal window, the bisect premise built on it was false,
and "a round-5 merge introduced them" is unsupported. Two members reached the same conclusion
independently: `dev/3-w8` (docs/review/w8_ui_regression.md sections 4-7) ran the anchor by hand and
recorded that a scripted bisect reports first-bad at the direct child of the declared-good anchor,
which is the signature of a false anchor; `dev/8-w8` (docs/CONTRACT.md 10.94) measured the same
commit red under `QT_QPA_PLATFORM=windows` and green with the variable unset; and `dev/2-w8`
(docs/review/w8_bracket_measure.md section 6) refuted the regression reading on the ground that my
three numbers were taken at budgets the tier did not fit, so they compare a configuration rather
than a commit. Its own completed cells name exactly one commit-attributable failure across the
window, `StaticCheckTest.test_no_machine_absolute_paths`, which is dev4's and is now fixed.

One caveat about that third corroboration: every cell in dev2's bracket table was run with the
platform unnamed, and its logs show `offscreen`. The table is therefore sound evidence about the
offscreen machine and silent about the desktop - the same condition gap described below - so it
corroborates the "not a commit regression" conclusion without measuring the windowed failures.

The actual mechanism is a condition, not a regression: the UI geometry assertions read device
pixels as if the ratio were 1, while the delivery desktop paints at DPR 1.75 (material chip 15 vs
26, close glyph ink 36 vs 102 which is the ratio squared). Those assertions were red the day they
were written. What hid them is that `tests/test_ui_docks.py` and `tests/test_ui_app.py` install the
offscreen plugin themselves when the caller names no platform, so every historical "UI tier 0 fail"
-including dev7's 1161-pass figure that I relayed as evidence- is a statement about a machine with
no high-DPI screen, not about the shipping one.

Finding A1 and A2 stand, with A2 now fixed on `main`: an aborted run prints its observed failures
and refuses to call them a verdict (`tests/selftest.py` on `df2c8f6`+), demonstrated below at the
round-7 merged tip. A1 is still open and is now a decision for the user rather than a patch: the
delivered invocation on the desktop costs 58.96 s against a 50 s guard.

## 1. Merged this round

Seven branches merged with zero conflicts, each `--no-ff` into local `main`:

| branch | commits | scope it owns |
| --- | --- | --- |
| `dev/1-w7` | 4 | `docs/review/w6_model_strings.md` (outward-string reconciliation) |
| `dev/2-w7` | 4 | `tools/_rename.py` + gate-teeth demonstration |
| `dev/3-w7` | 7 | `protocol.py`, `container.py`, `facade.py` provenance verification |
| `dev/4-w7` | 5 | `tests/fixtures/synth_assets.py`, `tests/test_fixture_shape.py` |
| `dev/5-w7` | 5 | `tests/selftest.py` timing, four existing test files |
| `dev/6-w7` | 4 | `model.py`/`_fallback.py`/`facade.py` comments, `tests/test_refusal_surfaces.py` |
| `dev/7-w7` | 4 | `tools/visual_acceptance.py` sign-off lane, `docs/review/gen_gpu_evidence.py` |

`dev/8-w7` (5 commits, `docs/CONTRACT.md`, `README.md`, `docs/NAMING.md`,
`docs/order_impact.md`, `docs/review/w6_budget_position.md`) is **deliberately not merged**.
Reason in section 4.

The round-5 loss is repaired in the same way: `dev1` and `dev4` had committed nothing and left
their audits in gitignored `cache/`, so `e11385d` carries their probes and result tables as
tracked files.

## 2. Gates, re-measured after the merge (all leader runs)

```
py tools/_rename.py --gate        exit 0   policy violation 0 / exempt 15 / ambiguous 0
                                         outward copy 1343 strings in 35 files,
                                         fingerprint 2a5bbe44ca8133ce == the frozen point
py tools/_ladder_scan.py --gate   exit 0   5476 nodes, 5476 ladders, 0 findings
py tools/check_ascii.py .         exit 0   144 file(s) clean
py tools/check_py310.py           exit 0   104 file(s) clean
```

The fingerprint being unchanged is load-bearing: `dev3` and `dev6` both edited
`atreeviewer/ui/facade.py`, and the freeze proves neither moved a user-visible byte.

Three new gate suites are live on the merged tree and pass: `test_fixture_shape` 15 pass,
`test_refusal_surfaces` 26 pass, `test_gates_wired` 9 pass 3 skip. The last one closes the
round-4 hole the reviewers found (the two behavioural gates were invoked by zero tests).

## 3. Finding A - the delivered tier does not fit its guard, and a stopped run reports green

```
py tests/selftest.py --quiet                      exit 3, 60.16s of the 50s budget
py tests/selftest.py --quiet                      exit 3, 58.13s of the 50s budget
  (both print: TOTAL 4 pass, 0 fail, 0 error, 0 skip)
py tests/selftest.py --quiet --budget 70          exit 1, 58.46s
  TOTAL 1193 pass, 17 fail, 0 error, 11 skip
  suite test_static_checks   3229 ms  17 pass 1 fail
```

Two separate defects, both verified rather than inferred.

**A1 - the guard is not currently satisfiable.** Across the same tree family the completed
delivered run measures 34.2 s (dev8, reported), 47.92 s, 49.25 s, 52.38 s, 52.41 s, 55.68 s,
57.73 s, 58.13 s, 58.46 s, 60.16 s, 62.46 s, 64.78 s. A 50 s guard that a quiet machine clears
and a busy one misses by 10 s is not an acceptance control, it is a coin flip. This is the
number the round kept tripping on, and every earlier claim in this wave that "all three tiers
fit" was measured inside the quiet window and did not survive it.

**A2 - a truncated run hides a known failure behind its headline.** The two `--quiet` runs above
printed `TOTAL 4 pass, 0 fail` while the *same* log, eleven lines earlier, printed
`suite test_static_checks 17 pass 1 fail`. The guard aborts before the item table is built, so
the headline is computed from suites that completed, not from failures that were observed. This
is worse than the "silent bogus green" wording the team argued about in round 4: here a failure
that the harness has already seen and printed is absent from the verdict line. Anything that
trusts only the headline - CI, a merge gate, this leader's earlier reports - reads red as green.

Consequence for this wave's history: `dev5`'s timing work, my own four "gates green" statements
and every "0 fail" quoted in rounds 4-6 were produced by runs that stopped at the guard. They
are not evidence about the failing cases.

## 4. Finding B - 17 UI-tier failures predate round 6, and were introduced by the round-5 wave

`dev8`'s contract draft claims the delivered run "now sits 10.8 s inside that guard", i.e. about
34.2 s completed, with one failing case. Two independent leader runs contradict it on the two
relevant trees:

```
main @ fb6f327 (round-6 merged)   py tests/selftest.py --quiet --budget 70    17 fail in 58.46s
worktrees/_lead_e11 @ e11385d     py tests/selftest.py --quiet --budget 150   17 fail in 62.46s
worktrees/_lead_e11 @ e11385d     py tests/selftest.py --quiet --budget 150 --suite ui_docks
                                 15 fail in 21.73s   (and 15 fail in isolation, so not order coupling)
```

Because the *same* 17 failures appear at `e11385d`, they are not from `dev/1..7-w7`. Two further
leader experiments narrow it:

- reverting `dev4`'s `tests/fixtures/synth_assets.py` to its `e11385d` content on the merged tree
  left `ui_docks` at 15 fail - the fixture-shape work is exonerated.
- `dev3` and `dev6` touch no executable UI code at all: `git diff e11385d..dev/3-w7 --
  atreeviewer/ui/facade.py` outside comments and docstrings is one line, and
  `git diff e11385d..dev/6-w7 -- facade.py _fallback.py model.py` is empty outside comments.

The last known completed run with zero UI failures is `2e39fa7` at `1161 pass / 0 fail / 49.26 s`
(dev7, reported). So the introducing change is inside **`2e39fa7..e11385d`**, i.e. the round-5
merge wave, and it hid because the tier then went over the guard and started truncating.

The failures are geometry and theme reads, not data:

- `TestThemedIcons` x5 - dock close button reports 102 where the drawn glyph is 36; an unarmed
  dock keeps the platform glyph; the combo arrow spans its whole strip (17 not < 17).
- `TestHierarchyOutline` x3 - a drawn eye has no pupil (7 != 9); fold marks land on three open
  and four closed rows; a handable dock is 274 wide where 8 buttons need > 300.
- `TestMenuCheckBoxInset` x2 - box inset 11 px left against 14 px top.
- `TestMaterialEditorGrid` - chip 26 wide against a claimed 15.
- `TestHudControlAlignment` - the four control rows start on columns 5/4/12/4.
- `TestEmptyViewportResize` - one repaint owed, two presented.

`dev/8-w7` is held out of `main` until its budget section states the measured range instead of
the single quiet-window number, and until the UI tier is green again; merging it now would put a
figure into the authority document that two completed runs contradict.

## 5. Not covered by this close-out

- The 17 failing cases themselves: no fix attempted here, only bracketed to
  `2e39fa7..e11385d`. A bisect over the seven round-5 merge commits is the next action.
- The headline-vs-table defect in `tests/selftest.py` (A2): fix belongs in the runner, and it
  must change the verdict semantics, which is a contract conversation, not a silent patch.
- Pixel baselines: `02_hierarchy_outliner` and `03_selection_single_viewport` remain
  `BASELINE_PENDING_RERECORD`; `tools/pixel_baseline/` was not written to this round, and the
  UI-tier failures above make a re-record unsafe right now regardless.
- `dev/8-w7` (contract, README, NAMING, order_impact, budget position) is unmerged by design.
- Reviewer sign-off for this wave is still not on the record.
