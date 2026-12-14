# Round 7 close-out - what the leader measured after merging all eight branches

Author: the team leader. Date: 2026-12-14, local time 15:10 - 17:05.
Tree: `main`. Base of the round: `4082ce3` (round-6 tip) -> eight `--no-ff` merges ->
`0ca2d77` (this file's tree). Nothing was pushed. Every number is from a command printed next to
it, run by me on this machine (RTX 4060 Laptop, Vulkan, 1463x914 logical, DPR 1.75).
Figures that came from a member branch instead of my run are labelled **member-run**.

## 1. Merged, zero conflicts, in dependency order

| branch | commits | what it owns on main now |
| --- | --- | --- |
| `dev/3-w8` | 6 | `atreeviewer/ui/viewport_tab.py`, `main_window.py`, `tests/test_ui_docks.py`, `docs/review/w8_ui_regression.md` |
| `dev/4-w8` | 7 | `docs/review/w5_dev4_*` (path cleanup), `tests/fixtures/synth_assets.py`, `tests/test_fixture_shape.py` |
| `dev/5-w8` | 6 | `tests/selftest.py` verdict semantics, `tests/test_gates_wired.py`, `docs/review/w8_verdict_honesty.md` |
| `dev/6-w8` | 6 | `docs/review/w8_bisect_independent.md` + probe |
| `dev/1-w8` | 4 | `tests/test_model_strings.py` (55 cases), `docs/review/w8_string_findings.md`, label probes |
| `dev/2-w8` | 41 | `tools/_run_audit.py`, bracket logs, `docs/review/w8_bracket_measure.md` |
| `dev/7-w8` | 6 | `tools/visual_acceptance.py`, desktop sign-off record, re-record preconditions |
| `dev/8-w8` | 9 | `docs/CONTRACT.md` 10.94, corrected 10.8, `docs/review/w6_budget_position.md` section 11 |

`dev/8-w7` (the branch held out last round) is superseded by `dev/8-w8`: the sentence that
contradicted two completed runs - "the delivered run now sits 10.8 s inside that guard" - was
withdrawn by its author and replaced by a three-outcome rule, so the reason for the hold no
longer exists.

## 2. Gate battery, re-measured on the merged tree (all leader runs)

```
py tools/_rename.py --gate        exit 0   fingerprint 2a5bbe44ca8133ce  (unchanged across all 8)
py tools/_ladder_scan.py --gate   exit 0   5476 nodes, 5476 ladders, 0 findings
py tools/check_ascii.py .         exit 0   192 file(s) clean
py tools/check_py310.py           exit 0   112 file(s) clean
py tools/_run_audit.py --gate     exit 0   new: classifies a log as completed-green / completed-red
                                                / truncated / VERDICT_LIE
py docs/review/check_anchors.py   exit 1   37 files, live defects 8  <- the one red gate, see 5.
```

Per-branch before merging: `py tools/_rename.py --gate` was run in all eight worktrees and printed
`2a5bbe44ca8133ce` in every one, so no branch moved a user-visible byte; dev1's new suite is
`55 pass 0 fail` in 130 ms; dev4's `test_no_machine_absolute_paths` is `OK`; dev4's
`test_fixture_shape` grew from 15 to 24 cases and passes; dev5's `test_gates_wired` passes;
dev2's audit gate passes with its own falsification table (a suite line reporting failures the
headline omits is classified `VERDICT_LIE`).

## 3. The tier, and what round 6 got wrong about it

Round 6 section 4 of `w7_leader_findings.md` is withdrawn as to cause; see section 0 of that file.
Short version: the 15 dock failures are not a round-5 regression. I ran the anchor commit myself
with the desktop plugin exported and got `260 pass 15 fail` at `2e39fa7`, so the bracket I published
was empty and the "introduced by the wave" reading was wrong. The failures are DPR-blind assertions
that were red the day they were written, invisible because the UI test modules install the offscreen
plugin when the caller names no platform.

Measured on the merged tree:

```
QT_QPA_PLATFORM=windows py -X utf8 tests/selftest.py --quiet --budget 220
  exit 0   TOTAL 1291 pass, 0 fail, 0 error, 11 skip (0 blocked) in 58.07s

QT_QPA_PLATFORM=windows py -X utf8 tests/selftest.py --quiet          (the delivered invocation)
  exit 3   TOTAL (observed, not a verdict) 1260 pass, 0 fail, 0 error, 11 skip in 58.96s of the 50s budget
           tiers: default not recorded, this run stopped at the 50s budget, so its case list is a
           prefix of the tier rather than the tier
```

Two things follow. First, the delivered tier is now genuinely green on the desktop - first time in
this wave that a completed windowed run has zero failures, and it is no longer a claim about an
offscreen machine. Second, the shipped invocation of it still cannot finish inside its own guard,
and the number dev8 published for the same condition is worse (78.13 s member-run vs 58.07 s mine,
both completed, same tree family, so the tier's cost is not a stable quantity). A 50 s guard that a
quiet offscreen machine clears and a desktop machine misses is the defect A1 I reported last round,
still unresolved, and fixing it means either trimming the tier or moving the guard. Moving the
guard is the user's decision, not mine or a member's, so I have not touched `tests/selftest.py:79`.

## 4. Finding A2 is fixed and demonstrated

Round 6 recorded a truncated run printing `TOTAL 4 pass, 0 fail` eleven lines after its own table
printed `suite test_static_checks 17 pass 1 fail`. `dev/5-w8` changed the abort path so it can no
longer report a better verdict than it observed; the delivered run above is the demonstration - the
headline is labelled `observed, not a verdict`, the counts are the real ones, and the log states
that the case list is a prefix. `tools/_run_audit.py` now gates that property independently of the
runner, with the red/green cases in its own gate output.

## 5. Open at this close-out

- `py docs/review/check_anchors.py` exits 1 on main: 8 live defects, all in documents I merged
  together (`docs/CONTRACT.md` 4, `docs/NAMING.md` 2, `docs/order_impact.md` 2). They are cross-member
  line drift - dev5 rewrote `tests/selftest.py` so `main:1186` no longer sits inside `main`, dev3 moved
  lines in `tests/test_ui_docks.py` and `main_window.py` so two citations now land on blank lines, dev4
  reshaped `synth_assets.py`, dev7 grew `visual_acceptance.py`. No member caused this alone and no
  behaviour depends on it, but the anchor rule is dev8's and its owner must re-point it.
- dev7's three round-7 documents are tracked, but the raw evidence they cite is not: `w8_signoff.md`
  line 43-44 quotes `cache/w8_signoff_D` and `cache/w8_gpu/A`, and `cache/` is gitignored. That is the
  round-5 loss waiting to repeat, and the anchor checker already counts it (`scratch 60` on the merged
  tree). The sign-off and GPU logs belong beside the documents, as dev2 did with its 26 bracket logs.
- `docs/review/w8_bracket_measure.md`, dev2's four-commit bracket table that round 7 dispatched to
  test the regression claim, is unlabeled as to platform: its logs print `offscreen` in every cell.
  Under dev8's new 10.94 rule a tier figure has to name the plugin, so the table needs either a
  `QT_QPA_PLATFORM=windows` column or an explicit "offscreen only" heading before anyone quotes it as
  the delivered tier's cost. It already refutes my round-6 reading on its own terms (section 6 there),
  which is why the correction in `w7_leader_findings.md` section 0 cites it.
- Closed after this file was first committed: `dev/3-w8` gained `74d42d9` and I merged it (`3ce220b`), so
  the "Fix" section of `docs/review/w8_ui_regression.md` is no longer a stub, and it is the strongest part
  of the round. It separates three things that "the UI tier went green" would otherwise blur: the
  measuring instrument (`widget.grab()` answers in device pixels, so the probes were rebuilt on
  `widget.render()` onto a logical-size sheet, and a new `TestProbeGrid` class pins which unit the
  instrument itself reports, measured on both platforms), the assertion (one case asserted "no black ink",
  which holds only offscreen because the Windows title-bar cross is painted in literal black), and the
  icon's own ratio. It also records what was deliberately *not* changed: dev3 left
  `os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")` in the two UI suites, arguing the harness header
  already prints the platform it measured. That is a design judgement about where the condition belongs,
  not an oversight, and it is the main question the reviewers still have to answer.
- Pixel baselines `02_hierarchy_outliner` and `03_selection_single_viewport` remain
  `BASELINE_PENDING_RERECORD`. The UI tier being green removes the objection dev7 recorded last round,
  but the re-record itself has not been done, and it must be taken under `QT_QPA_PLATFORM=windows`,
  since that is the condition the product ships in.
- Reviewer sign-off for rounds 6 and 7 is still not on the record. My round-8 dispatches - including the
  two audits that were to run against this merged tree - failed at the transport with
  `COLLABORATION_MCP_TEAM_LEADER_REQUIRED` on three attempts, one of them a content-free probe, so
  nothing in section 5 has an owner assigned yet.
- Offscreen versus desktop tier costs are still reported as one number by older documents; dev8's 10.94
  now requires a platform name with any tier figure, but sections written before that rule were not
  retro-annotated.

## 6. Leader-run desktop acceptance on the merged tree

The user's standing requirement is real GPU acceptance with pixel evidence, not unit counts, so I ran
the sign-off lane myself on `main` rather than relying on dev7's branch record:

```
ATREEVIEWER_ASSETS=<shipped asset root> QT_QPA_PLATFORM=windows \
py -X utf8 tools/visual_acceptance.py --desktop-signoff --json cache/lead_signoff.json
exit 0
shots 66 ok / 0 failed / 0 blocked, steps missing 0, checks failed 0, 49.2 s of 55.0 s
baseline compare: 3 compared, 0 drifted or errored, 0 with no archive, 0 archived
  (subset 01_empty_viewport, 02_viewport_after_load, 09_material_editor)
signoff desktop unmasked pixels PASS  2 re-grab pairs [02_hierarchy_outliner, 03_selection_single_viewport]
  worst mean_abs 0.0000 of 0.5, worst shifted 0.0000% of 0.200%, 0 over ceiling
check 91 the run wrote nothing to the product dock store PASS  scratch keys left [], new product keys []
```

Two consequences. dev7's round-7 report records an intermittent desktop failure I had not seen
before - a `QMenu` that does not pop up in the first sitting of a batch (`check 04` menu geometry,
`check 11` File menu not grabbable). In this sitting, on the merged tree, both passed and `checks
failed 0`, so the flakiness is either fixed by dev3's `atreeviewer/ui/` change or is genuinely rare;
it is not closed, and the honest state is "not reproduced once", which is weaker than "fixed". The
re-grab pairs for the two `BASELINE_PENDING_RERECORD` ids measure `0.0000` against themselves, which
means the lane can photograph those frames reproducibly - the freeze dev7 argued for was about what
the frames *claim*, not whether the tool can capture them, and that distinction survives this run.
