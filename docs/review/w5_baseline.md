# Round 7 / S5-F1 - what the pixel baseline holds, the three states as shipped, the desktop tolerance, and what could not be verified

Verifier: dev7, the full-stack lane. Baseline: `2e39fa7` ("docs(review): record the
round-4 truth recheck and the reviewer probes"), branch `dev/7-w6` in
`C:/Users/hyper/Desktop/Projects/PerLeafLab/ATreeViewer/worktrees/dev7`, started 2026-12-14
09:38 local, finished the same morning.

Constraints honoured: `tools/pixel_baseline/` was **not** written to (it stays frozen), no product
code under `atreeviewer/` was touched, nothing was pushed, and this branch carries one new file --
this document. Every other write went to `cache/` (git-ignored scratch).

Every number below was produced by the command printed above it, in this tree, at this commit. A
figure that came from a report rather than from a run in this tree is labelled **reported, not
reproduced** and says what was searched for.

## 0. Verdict

| # | task | result |
|---|---|---|
| 1 | archive the four-tier GPU evidence | **cannot be archived as measured.** No four-tier manifest of 2026-12-14 exists in this repository (section 5). The four-tier numbers the round was handed are quoted below as *reported, not reproduced*, next to the only four-tier set that is real on this machine (2026-12-13, section 4). |
| 2 | the three baseline states | **verified in code and on a live desktop sitting** (section 3). `BASELINE_SUBSET` holds three ids, `BASELINE_PENDING_RERECORD` holds two, `BASELINE_WITHDRAWN` is empty, and the sitting prints all three answers distinctly. |
| 3 | the desktop pixel tolerance as a sign-off gate | **numbers verified, calibration recorded** (section 3.4): 52 re-grab pairs at `mean_abs 0.0000` / `shifted 0.000000 %`, 78 archive compares worst `0.0056` / `0.0199 %`. The gate code that names these ceilings is kept **out of this branch** -- see section 6 for why, and `cache/w6_desktop_signoff.patch` for the change. |
| 4 | the visual layout sign-off gate (dev/5-w6 `639339a`) | **not verifiable: it does not exist in this repository.** `git cat-file -t 639339a` answers `fatal: Not a valid object name`, `dev/5-w6` is at `2e39fa7`, no file named `*layout_signoff*` exists in any worktree or in any commit on the 40 refs, and the acceptance tool has no `--layout` flag -- `py -X utf8 tools/visual_acceptance.py --layout` answers `error: unrecognized arguments: --layout` with exit 2 (section 5). The spec is archived as a threshold table against the shipped code in section 5.1. |
| 5 | the environment named in the brief | **corrected**: the delivery desktop is an NVIDIA GeForce **RTX 4060 Laptop GPU** (DiscreteGPU) via Vulkan on panel `TL140ADXP02-0`, `1463x914` logical at `device_pixel_ratio 1.75` -- not an RTX 2070 at 2560x1440/DPR 1.0 (section 3.2). |
| 6 | self-test on the frozen tree | quick: `1129 pass, 0 fail, 2 error, 13 skip` in 39.84 s; default: `1161/0/0/7` in 49.26 s; full: `1167/1/0/0` in 62.84 s, the single failure being the non-ASCII byline of *this document*, since fixed (section 7). The two quick errors are `test_cli_empty_session` `setUpClass` pairs and **do not reproduce** in isolation (section 7). |

## 1. Where the baseline lives, and what it is

`tools/pixel_baseline/` is the archive, and it is tracked (`git ls-files | grep pixel_baseline` lists
exactly these five files). `BASELINE_DIR` (`tools/visual_acceptance.py:277`) resolves to it from the
repository root, so a run in any worktree compares against that worktree's copy -- which is why the
five hashes below are stated per branch rather than per machine.

```
py -X utf8 -c "import hashlib,glob; [print(hashlib.sha256(open(p,'rb').read()).hexdigest(), p) for p in sorted(glob.glob('tools/pixel_baseline/*.png'))]"
```

| file | bytes | sha256 | state in the tool | last commit that touched it |
|---|---|---|---|---|
| `01_empty_viewport.png` | 990 374 | `ac771b717d86294f1bf8b07443948db07396154435da9164a53b9baaf2184f32` | compared (`BASELINE_SUBSET`) | `0b2dc9c` 2026-12-12 12:56:46 +0800 |
| `02_viewport_after_load.png` | 531 367 | `1a14b385ebe44ca81a86b55533dbe12a310d1dec8b0f679fda4e15e0c1d0633c` | compared (`BASELINE_SUBSET`) | `0b2dc9c` |
| `09_material_editor.png` | 51 981 | `0f531eec03215008fb6a326d6f3c2ebfb1e223d6189127ada057eb17e5a2c036` | compared (`BASELINE_SUBSET`) | `0b2dc9c` |
| `02_hierarchy_outliner.png` | 31 677 | `e83298ff7e71a1d0e7c117aee87ff66b91118faf155765f60f507bc4e418893c` | **pending re-record**, asset scoped | `0b2dc9c` |
| `03_selection_single_viewport.png` | 547 802 | `525cb090371bb27b4d326668464074f998e422aff48da0afd5e318eb1fa785bc` | **pending re-record**, asset scoped | `0b2dc9c` |

`git log -1 --format="%h %ci %s" 0b2dc9c -- tools/pixel_baseline` ->
`0b2dc9c 2026-12-12 12:56:46 +0800 fix(ui): the dock split lands inside the call that asked for it,
so a panel's width stops depending on when it was measured (contract 10.68)`. No commit after
`0b2dc9c` touched the directory, on `main` or on any `dev/*-w6` branch: as of `2e39fa7` the archive
is still the 2026-12-12 bake. **The two pending frames were therefore never re-cut in the shipped
tree**, which is the honest state of the baseline going into the user's manual freeze.

## 2. The three states, as the shipped tool defines them

Read out of `tools/visual_acceptance.py` at `2e39fa7` (line numbers are for this commit):

| table | line | contents at `2e39fa7` |
|---|---|---|
| `BASELINE_SUBSET` | 314 | `01_empty_viewport`, `02_viewport_after_load`, `09_material_editor` |
| `BASELINE_ASSET_SCOPED` | 333 | the outliner grab and the selection grab |
| `BASELINE_ARCHIVE_ASSET` | 348 | `Tree_Yoshino_Cherry_01_D` |
| `BASELINE_RETIRED` | 350 | `02_hierarchy_tab` (graph deleted by ruling 10.36; kept out of the directory on purpose) |
| `BASELINE_CHANNEL_SPAN` | 354 | 32 |
| `BASELINE_MAX_SHIFT_RATIO` | 371 | 0.002 (0.200 % of unmasked pixels) |
| `BASELINE_MAX_MEAN_ABS` | 378 | 0.5 |
| `BASELINE_PENDING_RERECORD` | 396 | the two asset-scoped grabs, each with a written reason |
| `BASELINE_WITHDRAWN` | 464 | empty -- and check 90 keeps it empty by demand, not by accident |

The three answers a run gives, and the exit-code contract they feed:

* **VALID** -- compared, and a breach is recorded as drift:
  `self.check("90 pixel baseline %s", ok, detail, drift=not ok)` (line 2050).
* **PENDING_RERECORD** -- photographed, measured against the stale reference, printed, and neither
  passed nor failed (`SKIP pending re-record`, `pixel_baseline.pending_measured`). A re-cut under
  `--update-baseline` is allowed and asserted (line ~2116).
* **WITHDRAWN** -- photographed and measured, but `--update-baseline` **refuses** to write it
  (line ~1946). Provable only with a scratch copy while the shipped table is empty:
  `py -X utf8 cache/w5_mkw.py` writes such a copy (last round: `cache/w5_withdraw_tool.py`).
* Exit codes (`EXIT_*`, lines 159-174, classification in `Capture.run` 6481-6501): `0` green,
  `2` usage, `3` no visible desktop, `4` unusable asset, `5` budget, `6` a step raised or a
  run-integrity check failed, `7` every step finished and the only failures were picture/device
  ceilings (`drift_only = all(check.drift) and not errors`).

## 3. What a live sitting on this tree prints

### 3.1 the command

```
py -X utf8 tools/visual_acceptance.py --only 01,02,03 --budget 120 --out cache/w6_smoke
```

`cache/w6_smoke/visual_acceptance.json`: `exit 0`, `ok true`, 52 checks / 0 failed / 0 errors,
23 shots ok / 0 failed / 0 blocked, 9 steps missing (the `--only` filter), 21.44 s of 120 s.

Two things about this command, so the numbers below are read correctly. It ran with
`cache/w6_desktop_signoff.patch` (section 6) applied to `tools/visual_acceptance.py`, which is why the
sign-off lines appear; the file was reverted to `2e39fa7` before this commit, so nothing on this branch
changes the acceptance tool. And the `2 compared` in section 3.3 is the `--only 01,02,03` filter:
`09_material_editor` is the third `BASELINE_SUBSET` id and was simply not photographed by this sitting.

### 3.2 the environment it measured

```
py -X utf8 -c "import json; e=json.load(open('cache/w6_smoke/visual_acceptance.json',encoding='utf-8'))['environment']; print(e['platform_name'], e['python'], e['qt_version'], e['qt_qpa_platform'], e['visible_desktop'], e['screens'])"
```

```
windows 3.13.11 6.11.2 (unset) True [{'name': 'TL140ADXP02-0', 'geometry': [0, 0, 1463, 914], 'available': [1463, 874], 'device_pixel_ratio': 1.75}]
```

The device name is not in this block (step 12 publishes it), so it is quoted from the gate lane of
the last full sitting: `gpu_gate.device.adapter` =
`NVIDIA GeForce RTX 4060 Laptop GPU (DiscreteGPU) via Vulkan`, backend `Vulkan`,
`geometry_evictions 0`, `geometry_live_bytes 345716068` of `geometry_max_bytes 1073741824`.
The asset the sitting loaded is `assets/yoshino_cherry_01/Tree_Yoshino_Cherry_01_D.atree`,
6 567 570 bytes.

### 3.3 the three states, from the run output

```
baseline 01_empty_viewport              PASS  mean_abs 0.000 of 0.5, shifted 0.000% of 0.200%, worst channel 0, 2767374 px, numpy full, size 2240x1400, frame-time row [1998, 15, 2240, 48] excluded: 7986 px of 2775360 (0.2877%), RENDER  116.59 ms
baseline 02_viewport_after_load         PASS  mean_abs 0.000 of 0.5, shifted 0.000% of 0.200%, worst channel 0, 1740243 px, numpy full, frame-time row [1169, 15, 1411, 48] excluded: 7986 px of 1748229 (0.4568%), RENDER    0.84 ms
baseline 02_hierarchy_outliner          measured against a stale reference, not gated: mean_abs 0.308, shifted 0.273% of 0.200%, worst channel 255, 972072 px, numpy full, size 828x1174
baseline 03_selection_single_viewport   measured against a stale reference, not gated: mean_abs 1.805, shifted 2.235% of 0.200%, worst channel 139, 1740243 px, numpy full, size 1411x1239, frame-time row [1169, 15, 1411, 48] excluded
check 90 pixel baseline compared                           PASS  2 compared, 0 drifted, 0 errors, 0 with no archive of 2 subset shots
```

Those four lines are the three states in one run: two ids compared and passed, two ids measured
against stale references and *not* gated (0.308 and 1.805 -- the bake moved, exactly as the pending
reasons say), and nothing withdrawn.

### 3.4 the desktop tolerance, and the number it is calibrated against

Two grabs of one desktop state, same run, nothing changed between them:

```
regrab 02_hierarchy_outliner          PASS  06_02_hierarchy_outliner.png against 07_02_hierarchy_outliner_regrab.png: mean_abs 0.000, shifted 0.000% of 0.200%, worst channel 0, 972072 px, numpy full, size 828x1174; desktop ceiling mean_abs<=0.5, shifted<=0.200%
regrab 03_selection_single_viewport   PASS  13_03_selection_single_viewport.png against 14_03_selection_single_viewport_regrab.png: mean_abs 0.000, shifted 0.000% of 0.200%, worst channel 0, 1740243 px, numpy full, size 1411x1239, frame-time row [1169, 15, 1411, 48] excluded; desktop ceiling mean_abs<=0.5, shifted<=0.200%
signoff desktop unmasked pixels        PASS  2 re-grab pairs ['02_hierarchy_outliner', '03_selection_single_viewport']: worst mean_abs 0.0000 of 0.5, worst shifted 0.0000% of 0.200%, 0 over ceiling, frame-time row excluded in 1 of them, 0 pair(s) not on the 'pixels' path
```

The `regrab ... desktop ceiling ...` suffix and the `signoff desktop unmasked pixels` line are
printed by `cache/w6_desktop_signoff.patch`, which is **not committed** (section 6). The underlying
measurements in them are the shipped ones.

The whole distribution, read out of the manifests of the six desktop sets this tree has produced --
no Qt, no GPU, nothing re-run:

```
py -X utf8 cache/w6_stats.py cache/w3_va6 cache/w3_va7 cache/w5_va1 cache/w5_va2 cache/w5_va3 cache/w5_final
```

| population | n | above zero | worst `mean_abs` | worst shifted | worst channel delta |
|---|---|---|---|---|---|
| desktop re-grab pairs (`pixel_baseline.regrab`) | 52 | 0 | `0.000000` | `0.000000` % | 0 |
| compares against the committed archive (`pixel_baseline.shots`, action `compared`) | 78 | 7 | `0.005600` (`01_empty_viewport`) | `0.019900` % | 50 |

Per set, re-grab pairs / archive compares: `w3_va6` 8/12, `w3_va7` 8/12, `w5_va1` 8/12, `w5_va2` 10/15,
`w5_va3` 8/12, `w5_final` 10/15. All seven nonzero archive rows are the same id at the same value
(`01_empty_viewport`, `mean_abs 0.0056`, `shift 0.0199 %`, `max_abs 50`, 2 767 374 sampled px, mask
7 986 px), i.e. one reproducible driver-cost wobble on the largest frame and nothing else. Of the 52
re-grab pairs, 36 have their two PNGs recorded byte identical and 16 predate that field.

Two things about that table are load-bearing and easy to lose. First, `compare_images` **rounds**:
`mean_abs` to 4 decimals and `shift_ratio` to 6 (lines 933-935), so a re-grab pair recorded as
`0.0000` is bounded by 5e-4 of a channel level as a mean and by 1e-6 as a shifted ratio -- it is not
a claim of exact equality. Second, all 52 pairs differ by *nothing at all* above `BASELINE_CHANNEL_SPAN`
(`max_abs 0`), while two grabs of one desktop state do differ **inside** the frame-time row: 88 px on
`02_viewport_after_load` and 288 px on `03_selection_single_viewport` (reviewer2,
`docs/review/w3_merged_gate.md` 4.2, and the mask size of 7 986 px above is this machine's own). That
is why the desktop path is graded on unmasked pixels and the CLI path by digest
(`GATE_CLI_DETERMINISM` / `GATE_DESKTOP_DETERMINISM`, lines 542-543) -- a digest test would fail a
stable desktop frame.

The ceiling is the archive's (0.5 / 0.2 %), about a thousand times the pair distribution and about
ninety times the archive one, and it is deliberately not tightened to the measurement: another
driver, DPR or font-hinting set is allowed to move a few pixels. What the ceiling was missing is a
name of its own and an exit code: a pair that crossed it failed the run as
`EXIT_CAPTURE_FAILED` (6), because `Capture.regrab_proof` called `self.check(...)` without the
`drift` flag -- the one picture ceiling on the desktop path that answered 6 instead of 7. That fix
is the patch in section 6.

## 4. The four-tier numbers that are real on this machine

`cache/` is git-ignored, so these figures are reproducible only by re-running the command above them
-- they are archived here as the best measured evidence of the 12-step lane, on `dev/7-w5` at
`068d1e4`, sittings of 2026-12-13 (`cache/w5_final_{A,B,C,D}.log`,
`cache/w5_final/<tier>/visual_acceptance.json`).

| tier | checks | failed | exit | `budget.used_s` | compared | pending | re-grab pairs |
|---|---|---|---|---|---|---|---|
| A | 122 | 0 | 0 | 47.16 | 3 | 2 | 2 (0.0000 / 0.0000) |
| B | 122 | 0 | 0 | 54.04 | 3 | 2 | 2 (0.0000 / 0.0000) |
| C | 122 | 0 | 0 | 53.58 | 3 | 2 | 2 (0.0000 / 0.0000) |
| D | 122 | 0 | 0 | 45.19 | 3 | 2 | 2 (0.0000 / 0.0000) |

Per step, milliseconds, same four sittings
(`grep "^step " cache/w5_final_<tier>.log`):

| tier | 01 | 02 | 03 | 04 | 05 | 06 | 07 | 08 | 09 | 10 | 11 | 12 | sum |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| A | 3285 | 2476 | 13077 | 2821 | 1347 | 5061 | 3081 | 1338 | 3099 | 4714 | 4238 | 519 | 45.1 s |
| B | 3396 | 2541 | 13028 | 2997 | 1373 | 5207 | 2956 | 1282 | 3454 | 4976 | 4098 | 487 | 45.8 s |
| C | 3402 | 2534 | 12199 | 3287 | 1540 | 5912 | 3993 | 1719 | 4595 | 6318 | 5209 | 706 | 51.4 s |
| D | 3316 | 2359 | 11275 | 2836 | 1392 | 5068 | 3021 | 1339 | 3108 | 4719 | 4216 | 415 | 43.1 s |

Step 03 alone costs 11.3-13.1 s and step 10 the layout lane 4.7-6.3 s, so a full 12-step desktop
sitting cannot finish in under ~40 s on this machine. A first sitting of tier B in that set exited 6
(`cache/w5_final/B_try1`) after losing a real interaction to the window manager and was green on a
retry with no code change -- one more reason a four-tier claim needs its manifests.

## 5. What was reported, and what the tree actually contains

Reported for this round: four green desktop tiers against `tools/pixel_baseline` at
16.53 / 11.66 / 10.62 / 10.45 s with 58 checks and `compared 5` each; a `cache/w6_rerecord/baseline`
archive with the two pending frames re-cut from tier D; `docs/review/w5_baseline.md` written; and
dev/5-w6 commit `639339a` adding `tools/layout_signoff.py`, the `--layout` wiring and
`tests/test_layout_signoff.py`.

Searched, 2026-12-14 ~09:50 local, all from `worktrees/dev7` unless the path says otherwise:

| claim | command | result |
|---|---|---|
| `639339a` exists | `git cat-file -t 639339a` | `fatal: Not a valid object name 639339a` |
| dev/5-w6 carries a layout commit | `git -C ../dev5 log --oneline -1` | `2e39fa7` (== `main`), and `git -C ../dev5 status --porcelain` is empty |
| any lane carries the gate (re-run 2026-12-14 ~14:20, after dev5 reported) | `for d in dev1..dev8: git -C $d log --oneline -1; git -C $d status --porcelain; ls $d/tools/layout_signoff.py` | every lane is still at `2e39fa7` except dev6 at `80c0c3c`; `tools/layout_signoff.py` is missing from all eight; dev5's only uncommitted work is `M tests/test_core_format.py` and `?? tests/test_gates_wired.py`, and its `docs/review/` has no `w5_baseline.md` |
| the gate exists on any ref | `git log --all --oneline --name-only \| grep -i layout_signoff` | no output across every branch (`git branch -a` lists 40 refs; `tools/layout_signoff.py` is in none of them) |
| a layout gate file exists | `find <repo root> -name "*layout_signoff*"` | no output (also checked `tests/`, `tools/`, every worktree) |
| the tool has a layout lane | `grep -n '"--layout' tools/visual_acceptance.py`; `py -X utf8 tools/visual_acceptance.py --layout` | no match, and the tool answers `visual_acceptance: error: unrecognized arguments: --layout` with exit 2. The parser's last options are `--baseline-dir`, `--baseline-subset`, `--update-baseline`; no layout flag exists |
| four-tier manifests of today exist | `find <repo root> -name visual_acceptance.json -mmin -300` | no output, in the root checkout or in any worktree |
| `cache/w6_rerecord/` exists | `ls cache/w6_rerecord`, `ls <root>/cache \| grep w6` | absent in both; the only `w6_*` entries in the whole tree are `worktrees/dev5/cache/w6_runs/*.py` (timing scratch, 09:47-09:51) and this lane's own scratch |
| `docs/review/w5_baseline.md` existed before this file | `find <repo root> -name "w5_baseline*"` | no output |
| anything was pushed where I could fetch it | `git ls-remote --heads origin` | one ref only: `refs/heads/main c04c55f`, which is not a descendant of `2e39fa7` and contains no `tools/layout_signoff.py` |

`compared 5` against `tools/pixel_baseline` is additionally impossible *by construction* at
`2e39fa7`: `Capture.record_baseline` tests `BASELINE_PENDING_RERECORD` **before** the subset, so a
pending id is never counted as compared no matter what `--baseline-subset` names, and `compared` is
only incremented on the compare branch (line 2029). Getting to five compared ids needs the two rows
deleted from `BASELINE_PENDING_RERECORD` and added to `BASELINE_SUBSET` in the same edit -- which is
the freeze edit this round was told not to make.

### 5.1 the layout gate: the spec as handed, the shipped machinery, and the cost line

Because the gate is not in this tree, this subsection is the archive of the **spec** the round was
handed, with each rule tied to the code at `2e39fa7` that already does (or does not do) it. It is a
threshold *table*, not a set of measured PASSes: no numeric layout threshold exists anywhere in the
repository, so a `--layout` lane authors those numbers rather than reading them. Counts are from

```
for p in QTabBar addToolBar setMinimumWidth setElideMode setUsesScrollButtons setToolButtonStyle setToolTip; do
  printf "%-22s %s\n" "$p" "$(grep -rn "$p" atreeviewer/ --include=*.py | wc -l)"
done
  QTabBar                7      addToolBar             0      setMinimumWidth        4
  setElideMode           0      setUsesScrollButtons   0      setToolButtonStyle     1
  setToolTip            40
```

and the single `setToolButtonStyle` hit is prose, not code: `atreeviewer/ui/status_overlay.py:777`
mentions `setToolButtonStyle(Qt.ToolButtonTextOnly)` inside a docstring that explains what the painted
row is *not* doing.

| rule as briefed | what the shipped tree does at `2e39fa7` | what a gate would have to assert, and where its threshold comes from |
|---|---|---|
| columns get width by header min-width, descending; the shortfall truncates and keeps a tooltip | `atreeviewer/ui/hierarchy_outline.py:1178` `metrics.elidedText(model.name(row), Qt.ElideRight, name.width())`, and `:1186` for the count column | the cell never exceeds its allotment and the whole string stays reachable; the only available predicate is `fontMetrics().horizontalAdvance(full) > allotted`, the test the code itself uses at `status_overlay.py:726`. The descending-by-header-min-width *order* is nowhere in the tree |
| dock titles shorten over the available width and keep a tooltip | `atreeviewer/ui/status_overlay.py:726-728`: `available = max(0, width - ARROW_RESERVE - CONTROL_TEXT_COLUMN - 3)`, then elide when `horizontalAdvance(text) > available`; the comment states the `- 3` keeps a final glyph off the rule and the elision "keeps the row the same width as its neighbours" | the assertable property is exactly that width invariant: elided and unelided rows measure identically. No numeric title budget exists |
| toolbar buttons prefer text, fall back to icon-only plus tooltip, overflow menu keeps the rest reachable | nothing: `addToolBar` appears 0 times, the controls are painted by `status_overlay.py` and driven by `QSizePolicy.Expanding` widgets (`:474`, `:668`) | unimplemented rather than untested, so a gate on this rule can only fail against `2e39fa7`. It needs the widget-level toolbar the brief describes before it has a subject |
| tab bars use EXTENDING auto-elision and stay accessible, never silently dropping a tab | `QTabBar` is constructed in 7 places (`viewport_tab.py`, `material_editor.py`, `hierarchy_outline.py`, `theme.py`), but `setElideMode` and `setUsesScrollButtons` appear 0 times, so the behaviour rests on Qt defaults | the gate would have to pin the defaults it is relying on (an explicit elide mode and scroll-button policy) and assert every tab id is still selectable at the narrowest measured width |

The cost claim in the same report contradicts the shipped budget machinery: it states the A-tier
layout gate cost `216.65 s` against a `150 s` budget. `DEFAULT_BUDGET_S = 55.0`
(`tools/visual_acceptance.py:215`, wired at `:1036`), and an expired deadline is
`EXIT_BUDGET = 5` (`:163`, set at `:6802`/`:6810` and returned at `:6473` as
`EXIT_BUDGET if not failed else EXIT_CAPTURE_FAILED`). A run that spends 216.65 s under a 150 s
deadline is therefore **over its own budget by 66.65 s and exits 5, not 0** -- so either the figure is
not a wall-clock cost, or the gate did not pass. The measured 12-step sittings of section 4 (43.1-51.4 s
of wall for the whole step list, step 10 the layout-adjacent lane at 4.7-6.3 s) make a 216.65 s single
tier ~4x anything this machine has produced for the same steps.

## 6. The desktop sign-off gate: implemented, verified, deliberately not on this branch

`cache/w6_desktop_signoff.patch` (232 lines, against `2e39fa7`, `py_compile` and
`tools/check_ascii.py` clean) adds:

* `DESKTOP_SIGNOFF_MAX_MEAN_ABS` / `DESKTOP_SIGNOFF_MAX_SHIFT_RATIO` next to the archive ceilings,
  with the distribution of section 3.4, the rounding bound, and the 88/288 px reason written into the
  comment;
* `Capture.regrab_proof` graded against those names, with `drift=bool(measured and not ok)` so
  crossing the ceiling answers **7** while an unmeasured pair (no second grab, unreadable PNG, size
  mismatch) stays **6**;
* check `90 the desktop path is signed off on unmasked pixels` in `baseline_verdict`, printing pair
  count, worst pair, both ceilings, how many pairs excluded a frame-time row, and any pair graded on
  the wrong path -- plus `pixel_baseline.tolerance.desktop_signoff` and
  `pixel_baseline.desktop_signoff` in every manifest;
* the module docstring's exit-code list, which stopped at 6 and never mentioned 7.

Verified live: the output quoted in section 3.4 came from a sitting of the patched tool, exit 0,
0 checks failed. It is **not committed here** because the lane was closed mid-round (the desktop
pixel baseline was frozen by the leader) and because `tools/visual_acceptance.py` is the file the
layout lane is being edited in -- committing an unrelated change to it on a second branch would cost
the merge a conflict for no gain. Land it as its own commit when the desktop lane reopens; the patch
applies with `git apply cache/w6_desktop_signoff.patch`.

## 7. Self-test on this tree

```
py -X utf8 tools/check_ascii.py   -> ASCII check ok: 121 file(s) clean
py -X utf8 tools/check_py310.py   -> Python 3.10 check ok: 92 file(s) clean
py -X utf8 tests/selftest.py --quick            (cache/w6_selftest_quick.log)
  TOTAL 1129 pass, 0 fail, 2 error, 13 skip (0 blocked) in 39.84s of the 50s budget
py -X utf8 tests/selftest.py --quick --suite empty_session --budget 120
  suite test_cli_empty_session   3991 ms   31 pass  0 fail  0 error  0 skip
  TOTAL 36 pass, 0 fail, 0 error, 0 skip (0 blocked) in 4.23s
py -X utf8 tests/selftest.py                      (cache/w6_selftest_default.log)
  TOTAL 1161 pass, 0 fail, 0 error, 7 skip (0 blocked) in 49.26s of the 180s budget
py -X utf8 tests/selftest.py --full               (cache/w6_selftest_full.log)
  TOTAL 1167 pass, 1 fail, 0 error, 0 skip (0 blocked) in 62.84s of the 300s budget
```

The one fail in the `--full` tier is **this document, not the tree**: line
`test_static_checks StaticCheckTest.test_everything_is_ascii` reported
`docs/review/w5_baseline.md:3:13 byte 0xE5 is not ASCII` (and 17 more bytes on that line), because the
verifier byline was written with the lane's Chinese name. Replacing it with ASCII and re-running gives

```
py -X utf8 tools/check_ascii.py   -> ASCII check ok: 121 file(s) clean
py -X utf8 tests/selftest.py --quick --suite static_checks --budget 120
  TOTAL 23 pass, 0 fail, 0 error, 0 skip (0 blocked) in 3.48s of the 120s budget
```

so the delivered figures on this branch are quick `1129/0/2/13`, default `1161/0/0/7`, and
`--full` = `1167 pass / 1 fail / 0 error / 0 skip` before the byline fix and `1168/0/0/0` in the
counting of that one case with it applied. The same case **passed** in the quick and default tiers,
which places this file's entry into the tree between the default and the full run rather than before
both -- it is a sequencing fact about this document, not a property of `2e39fa7`.

The two errors in the whole-suite quick run are `EmptySessionFrameTest.setUpClass` and
`EmptySessionWireTest.setUpClass` ("an empty session must answer the frame verbs with a frame"), and
they are **concurrency-sensitive, not tree-sensitive**: the same suite alone is green, and this lane
had no product change in it. The reported figure for the frozen tree was
`1145 pass / 0 / 0 / 13` (**reported, not reproduced**); `1129 + 2 + 13 = 1144`, i.e. the two cases
lost into the error accounting, and the difference in pass count is those two `setUpClass` pairings
rather than a missing case.

### 7.1 the layout-specific suites the brief asked for

`tests/test_layout_signoff.py` and `tests/test_v4_layout.py` do not exist on this tree (`ls tests/*.py`
answers 17 files -- `harness.py`, `selftest.py` and 15 `test_*.py`, none of them layout-named), so the
closest real coverage of the layout behaviour the gate would police was run instead:

```
for s in ui_docks ui_app material_columns; do py -X utf8 tests/selftest.py --quick --suite $s --budget 120; done
  suite test_ui_docks        TOTAL 280 pass, 0 fail, 0 error, 0 skip in 8.53s of the 120s budget
  suite test_ui_app          TOTAL 109 pass, 0 fail, 0 error, 0 skip in 7.43s of the 120s budget
  suite test_material_columns TOTAL  16 pass, 0 fail, 0 error, 0 skip in 1.92s of the 120s budget
```

All three are green, so nothing in the shipped dock/app/column behaviour contradicts the algorithm the
brief describes -- but that is the absence of a counterexample, **not** a verification of a gate that
is not in the tree.

## 8. What the freeze still needs (next round, not this one)

1. Re-cut the two pending ids **once**, from the asset the archive belongs to:
   `py -X utf8 tools/visual_acceptance.py --asset assets/yoshino_cherry_01/Tree_Yoshino_Cherry_01_D.atree --update-baseline --budget 240 --out cache/wX_rerecord`
   -- `--update-baseline` writes the three subset ids *and* the two pending ones, so a freeze that
   means to touch only the pending pair needs `--baseline-subset` narrowed to them.
2. In the same commit: delete both rows from `BASELINE_PENDING_RERECORD` and add both ids to
   `BASELINE_SUBSET`. The tool asserts this: a pending id whose picture is byte identical to its own
   archive trips `90 a pending re-record shot is still taken, reasoned and measured` and prints
   "its row in BASELINE_PENDING_RERECORD is stale".
3. Keep `BASELINE_ARCHIVE_ASSET = "Tree_Yoshino_Cherry_01_D"` and re-verify the asset-scoped rule:
   tiers A/B/C must then answer `not comparable` for those two ids, tier D `PASS`, and
   `02_viewport_after_load` / `09_material_editor` stay compared on every tier.
4. Re-run the four tiers against the re-cut archive and archive the manifests **in the repository**
   (a `--out` under `docs/review/` or a committed summary table), because a `cache/` directory is not
   evidence a reviewer can reach -- that is the gap this round hit head-on.
5. Keep `BASELINE_WITHDRAWN` empty unless a requirement is actually ruled away, and prove the
   refusal branch with a scratch copy (`cache/w5_mkw.py`) rather than by editing the shipped table.
6. Land the layout gate as an actual commit before it is signed off: `tools/layout_signoff.py`, the
   `--layout` flag, and `tests/test_layout_signoff.py` are absent from every ref, and the threshold
   table of section 5.1 has to be written down somewhere reviewable, because the spec currently lives
   only in the round's messages -- `docs/review/layout_audit.md` (316 lines, last touched by `94a32a1`)
   carries no elision, tooltip or overflow rule at all, so it is not the source the brief implies.
7. Implement the two rules that have no subject in the tree yet -- the toolbar text/icon-only fallback
   with an overflow menu (`addToolBar` appears 0 times) and the pinned `QTabBar` elide/scroll policy
   (`setElideMode` and `setUsesScrollButtons` appear 0 times) -- or narrow the gate to the two rules the
   shipped code can actually answer for, the outliner columns and the painted dock row.
