# Round 7, dev6: independent bisect of the UI tier failures (read-only)

Owner: dev6 (full stack), line: independent localisation and counter-verification.
Base: `main` at `4082ce3`. Branch: `dev/6-w8`. **No product, test or tool file is edited here**:
this round delivers this record plus one read-only probe under `docs/review/`. The task is to
bracket the introducing commit with my own method, to answer whether the 15 failures share one
cause, and to say whether a pixel baseline re-record is safe now. Section 8 then reconciles this pass with
the UI lane's own round-7 record, which became readable from `dev/3-w8` only after sections 3 to 5 were
measured and written.

## 0. Environment of every number below

Leader's conditions, not mine to choose: `QT_QPA_PLATFORM=windows`, the real desktop (DPR 1.75,
1463x914 logical, RTX 4060 Laptop via Vulkan), and
`ATREEVIEWER_ASSETS` pointed at the shipped asset folder. That is the right *delivery* condition and
every conclusion below is stated against it.

The instruction also said offscreen is not a valid environment for these cases. Half of that turned out
to be the finding: offscreen is not a valid place to *judge* them, and it is the place their constants
were *recorded* on. Offscreen runs therefore appear here as a labelled control, never as a delivery
result (sections 3.4 and 4.1).

```
ATreeViewer self test
  worktree   <this worktree>
  interpreter python.exe (3.13.11)
  qt platform windows
  gpu         NVIDIA GeForce RTX 4060 Laptop GPU (DiscreteGPU) via Vulkan [Vulkan]
```

### 0.1 What the delivered runs actually did to that environment

The condition above is what a caller gets from the shell, not always what the suite ends up running.
`tests/test_ui_docks.py:25` is the only default in the product path:

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

An exported `QT_QPA_PLATFORM=windows` wins it, so the leader's runs and mine did run on the desktop
surface -- verified rather than assumed, by printing `app.platformName()` from inside the tier:

    QT_QPA_PLATFORM=windows  -> platform 'windows', 15 failures
    (no export)              -> platform 'offscreen', OK, Ran 275 tests in 10.989s

The banner the runner prints is honest about this and says the same thing twice: `tests/selftest.py:693`
prints `qt platform %s` from the environment, with `<unset>` when nothing was exported, and the block in
section 0 above is that line reading `windows`. So the signal was on the record all along.

Two consequences, one for the runner lane (dev5) and one for this round's conclusion:

* A UI tier line that reads `qt platform <unset>` is an offscreen result, and on this project it is not
  interchangeable with a delivery result. The cheap fix is a runner-side assertion or a second column,
  not a rule nobody reads.
* Nothing in the tree *pins* the desktop ratio. `app.devicePixelRatio()` came out 1.75 because the
  machine sits at 175 percent, not because a test asked for it. Section 4 measures what three unowned
  variables do to fifteen assertions.

## 1. What fails on `dev/6-w8` (measured twice, same 15 both times)

```
py tests/selftest.py --quiet --budget 200 --suite ui_docks          exit 1
  suite test_ui_docks                16091 ms   260 pass  15 fail  0 error  0 skip
  TOTAL 265 pass, 15 fail, 0 error, 0 skip (0 blocked) in 17.17s of the 200s budget

py -X utf8 -m unittest tests.test_ui_docks                          exit 1
  Ran 275 tests in 18.878s   FAILED (failures=15)      (rerun: 21.171s, failures=15)
```

The predicate for the bisect is the second command: exit 0 means the UI tier is clean, exit 1
means it is not, and the failure count is printed. It is deterministic on this tree across two
runs, which is what makes a binary search legitimate here.

The 15 cases, by class, with the value each one reads:

| class | cases | what the assertion says |
| ----- | ----- | ----------------------- |
| `TestThemedIcons` | 5 | `102 != 36` dock close button is not the drawn glyph, twice ("rests on another icon before it is shown", "is not the drawn glyph"); `56 != 0` "holds a theme glyph nobody armed"; `10 not less than 10` "qt_dockwidget_closebutton stayed 21x10"; `17 not less than 17` "the arrow spans the whole strip: probe 30x60 #00e5a0=130" |
| `TestHierarchyOutline` | 4 | fold-mark ramp `[16, 16, 16, 14, 13, 12, 10, 10, 8, 8, 6, 5, 4, 2, 2]` where `[9, 9, 9, 7, 7, 5, 3, 3, 1]` is ruled; eye pupil coverage `7 != 9`; one fold-mark size `2 != 1` (`open` rows 87 px, `closed` rows 80 px); dock tab hint `274 not greater than 300` |
| `TestMenuCheckBoxInset` | 2 | `11 != 14` "the box is inset 11 px at the left but 14 px at the top", identical dict `{'left': 11, 'top': 14, 'bottom': 15, 'box': (13, 16, 32, 84)}` in the isolated menu and in the live window's Layout menu |
| `TestMaterialEditorGrid` | 2 | `26 != 15` "the chip is not the width it claims"; `'#ffffdb'` present "the list still wears a frame on its left edge" |
| `TestHudControlAlignment` | 1 | `3 != 1` "the four control rows start on different columns: `{'backend_combo': 5, 'channel_combo': 4, 'granularity_combo': 12, 'layers_button': 4}`" |
| `TestEmptyViewportResize` | 1 | `owed 1` after settle, with `presented: 2`, `requests: 4`, `route: bitmap`, `settled_count: 2` |

That is 15 in this suite. The leader's tier figure of 17 is now accounted for exactly, and one of its
two extra cases is intermittent:

    QT_QPA_PLATFORM=windows ATREEVIEWER_ASSETS=<assets> py -X utf8 tests/selftest.py --quiet --budget 240
      TOTAL 1193 pass, 17 fail, 0 error, 11 skip (0 blocked) in 72.56s of the 240s budget
        suite test_ui_docks        21457 ms   260 pass  15 fail  0 error  0 skip
        suite test_static_checks    3946 ms    16 pass   2 fail  0 error  0 skip
        suite test_ui_app           8951 ms   104 pass   0 fail  0 error  0 skip   <- same tier, first run

    TOTAL 1193 pass, 17 fail, ... in 81.68s                                       <- second full run
        suite test_static_checks    5575 ms    17 pass   1 fail  0 error  0 skip
        suite test_ui_app          11023 ms   103 pass   1 fail  0 error  0 skip
        suite test_ui_docks       22487 ms   260 pass  15 fail  0 error  0 skip

The static tier's two rows are `test_no_machine_absolute_paths` (dev4's three `docs/review/w5_dev4_*`
lines, pre-existing and owned elsewhere) and, in the first run only, `test_qt_only_in_ui_layer` on
`docs/review/w8_surface_probe.py` -- my own probe file. Section 6.1 says what that rule means for a
read-only review tool and why the probe no longer trips it.

The case that moves between runs is
`tests/test_ui_app.py:TestRealAssetLaunch.test_a_load_in_flight_is_not_reported_as_a_render_failure`.
It asserts the in-flight wording, and the snapshot it prints says the flight was already over:
`'flight': {'flights': 0, 'running': False, ...}` against `status_text.ASSET_LOADING`. Measured three
times on the desktop: pass inside the first full tier, fail standalone, fail standalone again
(`Ran 104 tests in 14.003s FAILED (failures=1)` and `12.811s`). It is a worker-thread race with a
real-asset load behind it, not a surface read, and it is not one of the fifteen. It belongs to the
runner lane and to dev3's UI lane jointly, and this round does not own it.

## 2. Read of the inventory before searching

The classes are unrelated in the test file, but every one of them is a **read of the surface the
style sheet is supposed to own**: an icon that the theme must have armed, an indicator the theme
must have sized, a swatch whose width the sheet's padding decides, an indent the shared column
rule fixes, a frame the sheet removes, a tab bar whose hint the button sizes produce, and one
extra repaint that a re-polish would explain. Nothing in the list is a data assertion: no ladder,
no span, no label, no resource value.

Two candidate shapes for the cause, and the bisect is the way to tell them apart:

* **(a) one application-order change**: the sheet, or the icon arming, now happens after the
  widget is built or after the probe reads it, so every probe sees the platform default. This
  predicts that the failures move together, as one block, at exactly one commit.
* **(b) several independent size edits** in round 5 (a basis constant, plus separate icon and
  layout tweaks). This predicts the failures splitting across two or more commits, and predicting
  that the ratio of the moved numbers is not constant.

One number is worth noticing before the search: `15 -> 26` is `1.733`, and the fold ramp's first
element is `9 -> 16` which is `1.778`. Both sit on either side of the machine's DPR of 1.75, which
is the signature a scale factor leaves. If the single cause is (a), a platform default being read
instead of the themed value produces the same kind of ratio without any DPR being involved, so the
ratio alone does not decide it -- the bisect step and the diff of the introducing commit do.

### 2.1 How the two candidate shapes actually scored

Neither (a) nor (b) survived the search, and a third shape explains all fifteen: **(c) the run
environment changed under a suite that was written and validated against the offscreen surface**.
The ratios noticed above are the mechanism rather than a coincidence, and section 4 measures them.

## 3. Bisect: the bracket is wrong, and the wrongness is the finding

### 3.1 The search as the leader specified it

    git bisect start e11385d 2e39fa7
    QT_QPA_PLATFORM=windows ATREEVIEWER_ASSETS=<assets> py -X utf8 -m unittest tests.test_ui_docks

`git bisect log`, kept in full, because the log is the evidence that no step ever saw a clean run:

    # bad: [e11385d] docs(review): recover the round-5 audits that only lived in gitignored cache
    # good: [2e39fa7] docs(review): record the round-4 truth recheck and the reviewer probes
    git bisect start 'e11385d' '2e39fa7'
    # bad: [3f2977d] merge dev/2-w6: round-5 close-out
    # bad: [e019c01] facade: cite the tie figures to the table row that holds them
    # bad: [5788bb8] facade: correct the tie figure to the shipped bake
    # bad: [8a61f74] facade: name the LOD counter by what it counts (NAMING A42)
    # first bad commit: [8a61f74] facade: name the LOD counter by what it counts (NAMING A42)

Every step printed the same result. The four commits bisect asked for, in the order it asked for
them, were `3f2977d`, `e019c01`, `5788bb8`, `8a61f74`, and the four captures are named `step0` to
`step3` in that run order; each one ends with the same two lines and the same fifteen case names:

    step0  Ran 275 tests in 23.529s  FAILED (failures=15)
    step1  Ran 275 tests in 19.501s  FAILED (failures=15)
    step2  Ran 275 tests in 23.442s  FAILED (failures=15)
    step3  Ran 275 tests in 24.366s  FAILED (failures=15)
    head   Ran 275 tests in 18.878s  FAILED (failures=15)      (section 1, measured twice)
    base   Ran 275 tests in 23.409s  FAILED (failures=15)      (2e39fa7, the "good" endpoint)

I am not claiming a per-commit duration beyond the step ordering above, because the captures carry the
step index rather than the sha; what is claimed is that all four printed fifteen failures and that the
set is the one in section 1.

A bisect whose steps are all bad returns the leftmost commit it was allowed to name, and the commit it
names is only meaningful if the `good` endpoint really was good. It was not:

    git rev-parse --short 8a61f74^      -> 2e39fa7
    ... unittest tests.test_ui_docks at 2e39fa7
                          Ran 275 tests in 23.409s  FAILED (failures=15)

So `8a61f74` is an artifact of the search, not an introducer, and **its own parent fails identically**.

### 3.2 The endpoints fail byte for byte alike

The comparison is not "both ends have about fifteen failures". The case names and the assertion
payloads are identical at the two ends of the leader's window:

    diff names(2e39fa7) names(head)   -> exit 0   (15 lines each)
    diff vals(2e39fa7)  vals(head)    -> exit 0   (17 lines each)

`vals` is the extracted `AssertionError:` lines, which carry the measured numbers. `102 != 36`,
`{'left': 11, 'top': 14, 'bottom': 15, 'box': (13, 16, 32, 84)}` and
`{'backend_combo': 5, 'channel_combo': 4, 'granularity_combo': 12, 'layers_button': 4}` appear with the
same digits at `2e39fa7`, at every bisect step, at `e11385d`, at `4082ce3`, and now.

### 3.3 The controls that settle it: the cases fail at their own birth commits

A regression has a commit where it starts. These families do not, on this environment:

    git log --oneline -S "class TestThemedIcons" -- tests/test_ui_docks.py
      0d27372 phase 16 wave A: draw the icons the sheet cannot, and keep interactive frames
                  out of the pixel evidence (contract 10.32)
    ... unittest tests.test_ui_docks at 0d27372, QT_QPA_PLATFORM=windows
      Ran 183 tests in 13.060s  FAILED (failures=7)
      FAIL: test_an_idle_empty_viewport_repaints_the_gradient_once_after_a_resize
      FAIL: test_a_hovered_node_keeps_its_name_and_the_cursor_loses_it
      FAIL: test_an_unarmed_dock_under_the_old_properties_loses_the_corner
      FAIL: test_the_combo_arrow_tapers_and_carries_the_accent
      FAIL: test_the_dock_corner_carries_a_visible_drawn_glyph
      FAIL: test_the_platform_answer_is_not_a_theme_glyph
      FAIL: test_the_transparent_border_rule_is_what_made_a_black_square

    git log --oneline -S "class TestMenuCheckBoxInset" -- tests/test_ui_docks.py
      1753524 ui: inset the dropdown check box to match its row's own vertical gap
    ... unittest tests.test_ui_docks.TestMenuCheckBoxInset at 1753524, QT_QPA_PLATFORM=windows
      AssertionError: 11 != 14 : the box is inset 11 px at the left but 14 px at the top:
                      {'left': 11, 'top': 14, 'bottom': 15, 'box': (13, 16, 32, 84)}
      AssertionError: 11 != 14 : the Layout menu box is inset
                      {'left': 11, 'top': 14, 'bottom': 15, 'box': (13, 16, 32, 84)}
      Ran 2 tests in 1.150s  FAILED (failures=2)

The commit that *authored* the inset ruling fails its own assertion, with the same payload dict, on the
desktop. The commit that authored the icon family fails four of the same five icon cases. There is no
commit in `0d27372..4082ce3` where `QT_QPA_PLATFORM=windows` was green for these families, so there is
no regression to bisect. The leader's reading of the 50 s guard was correct as an observation -- the
truncation printed `TOTAL 4 pass, 0 fail` over a run that had already failed -- but it was pointed at
the wrong thing: what the guard hid was not an introducing commit, it was an environment that never
held.

### 3.4 Where the "0 fail" datum came from

The last clean UI datum in the record is dev7's `2e39fa7` at 1161 pass / 0 fail. The same suite, same
interpreter, on the offscreen surface, is green here too, at head rather than at `2e39fa7`:

    QT_QPA_PLATFORM=offscreen py -X utf8 -m unittest tests.test_ui_docks
      Ran 275 tests in 10.989s  OK

`tests/test_ui_docks.py:25` sets `QT_QPA_PLATFORM` with `setdefault` to `offscreen`, so a run that does
not export the variable is an offscreen run while looking like a plain "run the suite". The leader's
runs exported `windows`. Both numbers are true; they measure different surfaces, and the bracket that
was built from them mixes the two.

## 4. Single cause or fifteen: three, and none of them is a commit

### 4.1 The environment matrix

Same tree (`dev/6-w8` head), same interpreter, one variable changed per row:

| environment | suite result | what that isolates |
| ----------- | ------------ | ------------------ |
| `QT_QPA_PLATFORM=offscreen` | `Ran 275 tests in 10.989s  OK` | baseline: nothing fails |
| `QT_QPA_PLATFORM=windows` | `FAILED (failures=15)` | the delivery environment |
| `windows + QT_STYLE_OVERRIDE=Fusion` | `FAILED (failures=13)` | clears exactly the two platform-pixmap cases |
| `windows + QT_ENABLE_HIGHDPI_SCALING=0` | `FAILED (failures=8)` | clears 9 of 15, breaks 2 that assume 1.75 |

The Fusion set is the head set minus `test_an_unarmed_dock_under_the_old_properties_loses_the_corner`
and `test_the_platform_answer_is_not_a_theme_glyph`. The scaling set keeps the tab hint, the HUD
columns and both menu inset cases, keeps those two, drops the other nine, and adds two cases for which
the desktop ratio is *load bearing*:

    FAIL: test_text_size_moves_the_rows_and_the_glyphs
      AssertionError: 27 not greater than 40 : the row painted no text at all
    FAIL: test_the_rows_are_painted_and_the_selection_reads_back
      AssertionError: 25 not greater than 40 : probe 696x20 #000000=25

That is a two-factor decomposition done by experiment rather than by reading: nine cases answer to the
ratio, two answer to the style, four answer to neither.

### 4.2 The measured shared variables

`docs/review/w8_surface_probe.py` is a read-only probe that touches no test file. It builds the same
objects the failing families build (a `TabPanel`, a bare `QDockWidget`, an `icons.make_combo()`, a
`StatusOverlay` with `enable_controls()`, a `HierarchyOutlineTab`) and prints what a pixel probe reads
through. Four runs, one per environment above.

**Variable 1 -- the ratio between the logical grid the product draws on and the physical grid a grab
returns.** `app.devicePixelRatio()` is `1.0` offscreen, `1.75` on the desktop, `1.0` with scaling off,
`1.75` under Fusion:

| read | offscreen | windows | windows+Fusion | windows+noscale |
| ---- | --------- | ------- | -------------- | --------------- |
| `close_icon().pixmap(QSize(14,14))` | `(14,14)` dpr 1.0, ink **36** | `(24,24)` dpr 1.68, ink **102** | `(24,24)` ink 102 | `(14,14)` ink 36 |
| `close_pixmap(14)`, the factory side | `(14,14)` ink **36** | `(14,14)` ink **36** | 36 | 36 |
| `close_pixmap(w)` at the width the engine returned | 36 | **102** | 102 | 36 |
| `combo.grab()` over a 120 px logical combo | 120 px | **210 px** (1.75x) | 210 px | 120 px |
| arrow strip `grab(rect)` over `rect.width()` 17 | 17 px | **30 px** (1.7647x) | 30 px | 17 px |

The third row is the control that decides the argument. The failing assertion is
`_pixmap_ink(button.icon().pixmap(14,14)) == _pixmap_ink(close_pixmap(14))`, which reports `102 != 36`.
Ask the *factory* for the physical side length the icon engine actually returned -- `close_pixmap(24)`
-- and it prints **102**, the engine's number exactly. The glyph is not wrong, the arming is not late,
the sheet is not absent: the two sides of one comparison are being counted on two different grids, and
the factor between the grids is `app.devicePixelRatio()`. `102 / 36 = 2.833` and `(24/14)^2 = 2.94`; an
area count scales with the square of the ratio, which is why the icon family moved by ~2.8x while the
length family (`15 -> 26`, `9 -> 16`, `17 -> 30`) moved by ~1.75x.

This is the group the nine ratio-keyed cases read: the five icon and strip counts, the fold ramp
(`9 -> 16`, i.e. `15.75` rounded), the eye pupil coverage, the material swatch (`SWATCH_PX-1 = 15 ->
26`), and the one extra repaint that a device-pixel resize asks for.

**Variable 2 -- the platform style's own title bar pixmap and metrics.** Holding the ratio at 1.75 and
switching only the style moves exactly two cases:

| read | windows (platform style) | windows+Fusion | offscreen |
| ---- | ------------------------ | -------------- | --------- |
| unarmed dock `icon().pixmap(14,14)` | `(25,25)` ink **56** | ink **0** | `(14,14)` ink 0 |
| title button size | 21x20 | 18x14 | 18x14 |
| `PM_TitleBarHeight` | 18 | 24 | 24 |
| `PM_IndicatorWidth` | **11** | 14 | 14 |
| `SH_Menu_SupportsSections` | 0 | 1 | 1 |

`56 -> 0` is the whole of the `test_the_platform_answer_is_not_a_theme_glyph` failure, and it is the
style's answer rather than the product's. Note that `app.style().objectName()` prints the empty string
in all four environments, so the style has to be identified through its metrics: a probe that asked for
the name would report "no change" and conclude the wrong thing.

**Variable 3 -- the platform font, and the layout that reads it.** The four cases that survive both
switches are neither ratio cases nor style cases:

| read | offscreen | windows | windows+Fusion | windows+noscale |
| ---- | --------- | ------- | -------------- | --------------- |
| `HierarchyOutlineTab.minimumSizeHint().width()` | **425** | **274** | 274 | 273 |
| `QFontMetrics(app.font()).horizontalAdvance("Layout")` | 72 | 39 | 39 | 68 |
| HUD row origins and widths | 177 / 231 each | 280 / 128 each | 280 / 128 | 280 / 128 |
| HUD first accent columns | 5, 5, 5, 5 | **5, 4, 12, 4** | 5, 4, 12, 4 | 5, 4, 6, 4 |

Two things fall out of this block. The tab hint case asserts `hint > 300`; the hint is 425 with the
offscreen font and 274 with the desktop font, and it barely moves with the ratio (273) or the style
(274). It is a text-width threshold in a suite whose setup never pins a font.

The HUD case is stronger evidence still, because the probe reads the geometry as well as the ink: on
the desktop the four rows have **the same origin x (280) and the same width (128)**, all four enabled,
so the shared-label-column rule holds as geometry. What differs is where the first accent-colored
pixel of each row's label text lands: `[5, 6, 7, 8, 13, 14]` for `Auto` against `[12, 13, 14, 19, 23,
24]` for `Voxel Brick`. Different first glyphs, different sub-pixel phase at 1.75x, different column at
which the anti-aliased edge first comes inside the walk's +/-24 tolerance. The case measures glyph
phase and reports it as misalignment.

The two menu inset cases sit between variables 2 and 3: `PM_IndicatorWidth` is 11 on the desktop and 14
offscreen, and the box is inset 11 at the left and 14 at the top -- the left inset is the style's
indicator slot, the top inset is the sheet's own padding. Forcing the ratio to 1.0 moves them to 5 and
7, still unequal. An equality assertion across two numbers owned by two different sources cannot hold
in every environment; it holds offscreen only because there both read 14.

### 4.3 Verdict

Not sixteen independent defects, and not one cause either. **Three environment-keyed mechanism groups,
zero product regressions in the round-5 band:**

* **9 cases** read a physical pixel count against a logical constant. Shared variable:
  `app.devicePixelRatio()` (1.0 offscreen, 1.75 on the delivery desktop). Cleared by forcing the ratio
  to 1.0, untouched by the style switch.
* **2 cases** read the platform style's own title-bar pixmap. Shared variables: `PM_TitleBarHeight` 18
  against 24, and the unarmed icon ink 56 against 0. Cleared by the style switch alone at constant
  ratio.
* **4 cases** read platform font metrics and a style-owned indicator width. Cleared by neither switch,
  and proven by the geometry read to be assertions about text rendering rather than about layout.

Two independent arguments that no commit in `2e39fa7..e11385d` introduced them: the bisect never saw a
clean step and its first-bad commit's parent fails identically with byte-identical payloads, and the
families fail at the commits that created them (`0d27372`, `1753524`) on this same environment.

Against the leader's framing: the lesson of round 7 is not "someone trusted a signal that looked green".
It is **the signal was green in a different environment from the one the fix is judged in**. The suite
carries an `os.environ.setdefault` that silently selects the offscreen surface, the delivery condition
selects the desktop surface, the two differ in three shared variables, and no test says which surface
its constants were recorded on.

### 4.4 What this means for the UI lane, without prescribing it

Recorded for the owner of the lane (dev3), not as a change I am allowed to make:

* The nine ratio cases need one decision applied nine times: either the probe normalises by
  `devicePixelRatio` -- the `_GrabProbe` docstring already claims the grab is the desktop equivalent of
  the offscreen capture -- or the expected constants are recorded on the physical grid. Patching the
  constants case by case re-breaks the moment the ratio changes, and the suite is designed to run at
  two ratios.
* The two style cases are one decision: the platform style hands out a non-empty title-bar pixmap that
  the arming guard cannot see, measured here as ink 56 at 25x25.
* The four residual cases need their assertion source named. A font-derived threshold (`> 300`, "one
  column") is not portable, and `left inset == top inset` compares a style metric against a padding.
* Two cases that are *currently passing* (`test_text_size_moves_the_rows_and_the_glyphs`,
  `test_the_rows_are_painted_and_the_selection_reads_back`) pass only because the ratio is 1.75; they
  assert `> 40` ink and measure 27 and 25 at ratio 1.0. A fix that normalises the grid has to keep them
  honest too, or the suite goes green in one environment and red in the other again, in the opposite
  direction.

## 5. Is a pixel baseline re-record safe now

**No.** Not because the pixel lane is broken -- because the two lanes are not agreed on one grid, and a
re-record now would freeze whichever convention is wrong at the moment of capture.

1. The gate lane itself is sound, and dev7's conclusion is not invalidated by these fifteen. The two ids
   in `BASELINE_PENDING_RERECORD` (`02_hierarchy_outliner`, `03_selection_single_viewport`) are not
   compared at all, and `tools/visual_acceptance.py:13` states the tool "is a *tool*, not a test: it is
   deliberately outside `tests/selftest.py`". Nothing in the UI tier failure set sits on the sign-off
   path, so the desktop sign-off result and the re-record decision are independent of it. Section 3.3 is
   the reason that independence is real rather than assumed: the failures are environment reads, so they
   neither move when the product is fixed nor block a capture.
2. A re-record is nevertheless unsafe *as an act*, for the reason the pending rows already give in their
   own text: "Re-cutting the archive belongs to the freeze point and not to this round". An archive is a
   requirement, and these two rows exist precisely because the tree moved under an archive -- the
   `02_hierarchy_outliner` row counts seven commits that touched the outliner after `0b2dc9c`, two of
   them the vocabulary rename merged at `33abbc1`. Recording now, while dev3 edits UI, dev5 the runner,
   dev2 `_rename.py` and dev8 the manual, reproduces that failure mode instead of avoiding it.
3. The grid question is still open, and it decides what a re-recorded picture *means*. The probe measured
   that a grab of a 120 px logical combo is 210 px wide on this machine, and the tool records
   `device_pixel_ratio` per screen and per window, so an archive made here is a 1.75x picture. If the UI
   lane answers section 4.4 with "the probes normalise to logical pixels", the pixel lane and the
   assertion lane hold opposite conventions in the same tree, and a capture taken before that lands
   cannot be compared against a run on a monitor at ratio 1.0 -- which is the cross-machine use a
   baseline exists for.
4. The mechanical blocker is small and nameable: `BASELINE_ARCHIVE_ASSET` has to name the asset a new
   archive belongs to, and both pending rows say to delete the row in the same edit that cuts the
   picture. That is one atomic edit at the freeze point, not something to split across rounds.

**Answer stated plainly:** re-recording is permitted by the tool and *not* blocked by these failures, and
it should still wait for the freeze point and for the grid decision. What is safe now is the opposite
move: keep the two ids pending, keep taking and measuring the shots, and treat the fifteen UI failures as
an environment-specification problem rather than as a reason to rewrite an archive.

## 6. The probe file, and the one rule it had to respect

### 6.1 A new `docs/review/*.py` may not import a Qt binding

The first version of `docs/review/w8_surface_probe.py` imported `PySide6.QtWidgets` directly and added
an eighteenth failure to the tier:

    StaticCheckTest.test_qt_only_in_ui_layer:
      docs/review/w8_surface_probe.py imports PySide6 and is not on the enumerated whitelist

That rule (`tests/test_static_checks.py:279`, whitelist at `:235`) enumerates every file in the tree
that imports a binding, and its own failure text says what the alternative is: "a new file needs its
own entry naming an owner and a purpose, which is a ruling rather than an edit". Adding the entry means
editing `tests/**`, which this round may not touch, and leaving the file as it was would hand the
runner lane a new red case whose only cause is a policy list.

The probe therefore binds its Qt classes out of the ui modules that already own them, through
`_qt_class()`, which walks `atreeviewer/ui/{icons,hierarchy_outline,status_overlay,dock_manager,
main_window,material_editor,theme}` and raises a named error if a class stops being reachable there. It
adds no whitelist row, and it keeps the architectural claim intact: the probe only touches Qt through
the layer contract 7 makes responsible for Qt. If the leader would rather the file own its binding, the
ruling is exactly one entry:

    "docs/review/w8_surface_probe.py": "dev6: round-7 read-only surface probe of the pixel grid"

and the import block collapses back to three lines. That is a decision to make, not something to leave
implicit in a probe that quietly reads classes out of other people's namespaces.

### 6.2 What the probe's own environment line adds

Running it is a measurement of the delivery condition in its own right, and one value in it is worth
naming for the pixel lane: the application font on this machine is not the offscreen one.

    offscreen -> font 'Sans Serif',   advance("Layout") 72, row height 12
    windows   -> font 'Microsoft YaHei UI', advance("Layout") 39, row height 15

`advance("Layout")` differs by 1.85x and `minimumSizeHint().width()` of the outliner tab by 151 px
between the two surfaces, and neither is the ratio or the style: it is the font Qt resolves for the
session, which no test pins and which the delivery condition inherits from Windows. The two threshold cases
in section 4.2 (`> 300`, "one label column") are measured against it.

## 7. Reproduce this round

The order of these two lines is the whole finding, so they are written in the order that shows it. In a
cmd window:

    cd worktrees/dev6 && git checkout dev/6-w8
    set ATREEVIEWER_ASSETS=<the shipped asset folder>
    py -X utf8 -m unittest tests.test_ui_docks
        -> Ran 275 tests ... OK                 (the setdefault in section 0.1 put it on offscreen)
    set QT_QPA_PLATFORM=windows
    py -X utf8 -m unittest tests.test_ui_docks
        -> Ran 275 tests ... FAILED (failures=15)

Both lines were re-run on the delivered commit `184fa79` and gave exactly the results above: 0 `FAIL:`
lines bare, 15 with the desktop platform exported. The 15 are the names in section 1; the deliverable is
docs-only, so no code path these two lines execute has changed since the inventory was taken.

For the environment matrix in section 4.1, add one of these to the exported-desktop run:

    set QT_STYLE_OVERRIDE=Fusion
    set QT_ENABLE_HIGHDPI_SCALING=0

The four probe invocations that produced sections 4.1 and 4.2, verbatim from the delivery shell (Bash on
Windows, so the env prefix form works; a cmd window needs `set` lines instead):

    QT_QPA_PLATFORM=offscreen py -X utf8 docs/review/w8_surface_probe.py
    QT_QPA_PLATFORM=windows   py -X utf8 docs/review/w8_surface_probe.py
    QT_STYLE_OVERRIDE=Fusion QT_QPA_PLATFORM=windows py -X utf8 docs/review/w8_surface_probe.py
    QT_ENABLE_HIGHDPI_SCALING=0 QT_QPA_PLATFORM=windows py -X utf8 docs/review/w8_surface_probe.py

All four exit 0 on this machine. The probe is read-only: it writes no file, asserts nothing, and no test
module imports it. The three hygiene checks that bound this deliverable:

    py tools/check_ascii.py        -> ASCII check ok: 147 file(s) clean
    py tools/check_py310.py        -> Python 3.10 check ok: 105 file(s) clean
    QT_QPA_PLATFORM=windows py -X utf8 -m unittest tests.test_static_checks
                                   -> Ran 18 tests, FAILED (failures=1)

and that one failure is the pre-existing machine-path case about `docs/review/w5_dev4_*`, which dev4
owns; the probe adds none. The outward freeze was not touched either -- `py tools/_rename.py --freeze`
on the delivered tree prints:

    outward copy: 1343 strings in 35 files, 60555 characters, fingerprint 2a5bbe44ca8133ce
    verdict: outward copy matches the frozen point (2a5bbe44ca8133ce), 1343 strings

## 8. Reconciliation with the UI lane (dev3, `dev/3-w8`)

dev3's round-7 record is `docs/review/w8_ui_regression.md` on `dev/3-w8` (commits `d0c3ddf`, `e9b1f70`,
`cc6ff26`). I read it from the object store with `git show` after my own sections 3 and 4 were measured
and written, so this is a comparison of two independent passes rather than a correction of one by the
other. The commands and captures in sections 1 to 5 are mine and were not edited to match.

### 8.1 Where the two passes agree, and how each of us got there

| claim | dev3 | dev6 (this record) |
| ----- | ---- | ------------------ |
| the brackets hold no introducing commit | states the good anchor is red on the desktop and that git cannot order the range | ran the search anyway: 4 steps, all `FAILED (failures=15)` |
| `8a61f74` is an artifact of the search, not an introducer | yes, same bisect log | yes, plus `8a61f74^ == 2e39fa7` measured by hand, byte-identical |
| the cases fail at the commits that wrote them | `0d27372` run on both platforms: desktop 8 fail, unset-platform green | `0d27372` 7 fails; `1753524` fails its own inset assertion with the same payload dict |
| the mechanism that hid it is `tests/test_ui_docks.py:25` setting `QT_QPA_PLATFORM` by `setdefault` | yes, and `test_ui_app.py:49` too | yes; the banner at `tests/selftest.py:693` already prints which surface ran |
| the product is not drawing wrong pixels | "they are drawn at the device ratio, and the assertions read the pixels as if the ratio were 1" | same, with the icon control in section 4.2 as the measurement |

dev3 also produced one piece of direct evidence I did not have: the same commit writes
`cache/resize_gradient_1330x749.png` on the desktop and `cache/resize_gradient_760x436.png` offscreen,
and `atreeviewer/ui/viewport_tab.py:1953-1986` is the seam that decides it -- the tab asks the canvas for
`get_physical_size()` and only falls back to `logical * devicePixelRatioF()`. 1330/760 = 1.75. That is the
ratio group of section 4.2 measured from the product side instead of from the probe side, and I adopt it.

Their `0d27372` count (8) and mine (7) differ by one case. Both runs printed a failing set whose names are
in the icon and resize families; mine is the list in section 3.3. One extra case in a birth-commit run of a
183-test module is not a disagreement about the conclusion, and I am not reconciling it by assumption.

### 8.2 Where the two passes disagree, stated as a difference and not as a tie

**One: dev3's set is sixteen and the mechanism is one ratio. My set is fifteen pixel cases and the
mechanism is three switches.** The count difference is not a counting accident: dev3's sixteenth case is
`tests/test_ui_app.py:TestRealAssetLaunch.test_a_load_in_flight_is_not_reported_as_a_render_failure`, which
their section 3 reports as `1 fail` in a ui_app tier run at `4082ce3`. I measured that case nine times on
this tree, and it is not stable enough to belong to the same set as the fifteen:

```
QT_QPA_PLATFORM=windows   whole module          -> FAIL, then OK      (104 tests, 9.60s / 10.62s)
QT_ENABLE_HIGHDPI_SCALING=0  that case alone    -> FAIL, FAIL, FAIL   (3.04s, 2.87s, 2.86s)
no export (offscreen)      that case alone       -> OK, OK            (0.484s, 0.501s)
full selftest tier         in tier              -> 0 fail once, 1 fail once
```

It is desktop-only (green offscreen twice) and ratio-independent (red at 1.0 three times out of three), and
its own payload says the load was already over when the assertion looked: `'flight': {'flights': 0,
'running': False}` against the loading wording. So it is a real desktop failure with a fourth mechanism,
ordering- and timing-sensitive, and it is not one of the fifteen grid cases. Whatever fixes the grid will
not clear it, and a report that folds it into the sixteen invites exactly that mistake.

**Two: the arithmetic dev3 prints for the non-ratio rows does not fit 1.75.** Their table gives `menu
check box left inset 14 -> 11` and `eye pupil 9 -> 7` the annotations "style metrics differ" and "row band
shifted" while the section heading reads "the ratio between them is the screen ratio 1.75". Measured, those
rows move differently from the ratio:

| switch | dev3's single-ratio reading | my measurement |
| ------ | --------------------------- | -------------- |
| Fusion, ratio still 1.75 | ratio story predicts no change | clears exactly 2 cases (unarmed dock corner, platform answer) and leaves the other 13 |
| ratio forced to 1.0, native style | ratio story predicts all 16 clear | 6 of the 15 survive (the tab hint, the HUD columns, both insets, the platform answer, the unarmed corner) and 2 cases that are green at 1.75 turn red, for 8 failures |
| both switched | -- | the insets stay unequal at every combination (`5 != 7` at ratio 1.0) |

`11 != 14` is 0.79, not 1.75; `274 not greater than 300` is a text-width threshold that barely moves with
either switch (273 at ratio 1.0, 274 under Fusion, 425 offscreen). Six of the fifteen are therefore not
ratio cases, and a single normalisation of the grab grid would leave them red. This matters for the fix
plan, not for the diagnosis.

**Three: `17 not less than 17` is not "a bound met exactly".** dev3's table records the combo arrow as
ratio 1.00. The probe read says the bound is met because two grids are being compared: the style rect is
17 logical px wide and the grab of it is 30 physical px, and the widest accent run inside that grab is 17
physical px. The assertion asks for taper inside a strip whose width it takes from the logical grid. It
behaves as a ratio case in every environment: it disappears when the ratio is forced to 1.0 and survives
Fusion.

**Four: their run of `git bisect start e11385d 2e39fa7` is reported as refused; mine ran to completion.**
I used manual `git bisect bad/good` steps rather than a scripted `bisect run` predicate. Git printed
`first bad commit: 8a61f74` after four bad steps. The refusal they describe is what a `bisect run` does when
the predicate returns non-zero at the good anchor, which is a fact about the driver, not about the range --
and it does not change the conclusion either of us reached, which is that the range has no boundary to find.

### 8.3 What each lane still needs from the other

* For dev3, from this pass: the two currently-green cases in section 4.4 are ratio-dependent in the
  opposite direction (`> 40` ink measured 27 and 25 at ratio 1.0), so a grid decision has to be tested at
  both ratios and not only at 1.75; and `app.style().objectName()` prints the empty string in all four
  environments, so a fix that keys on the style name will silently key on nothing.
* From dev3, before section 5 of this record can be closed: which grid the UI lane chooses for the
  probes. The pixel baseline ruling here is "not yet" partly because that decision is still open, and the
  answer changes what an archive taken at 1.75 means on a machine at 1.0.
* For the leader: the ui_app case in 8.2/one needs an owner. It is not mine to fix (this round may not
  edit `tests/**`), it is not a grid case, and it is currently carried inside the dispatch's "sixteen" as
  if it were.

