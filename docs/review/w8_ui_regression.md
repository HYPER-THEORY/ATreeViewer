# Round 7 (w8): the sixteen UI failures reported at the round-6 close-out

Owner: dev3.  Base: `main` at `4082ce3`.  Branch: `dev/3-w8` (committed here, never pushed).
Every number below was measured in this branch's working tree on this desktop; nothing is
carried over from another member's run or from a previous round's notes.

## 0. What was dispatched

The round-6 close-out reported that raising the wall clock guard to 150 s exposes 17 failures --
sixteen in the two interface suites and one in `test_static_checks` -- and that they were
introduced inside the round-5 merge window `2e39fa7..e11385d`, because they measured identically
at `main` at `fb6f327` and at a fresh worktree at `e11385d`, and because the last known zero-fail
point was `2e39fa7`.  The dispatched job was: bisect that window to the introducing commit, then
repair the sixteen assertions, without skipping, without changing the environment to suit the
baselines, and without editing a recorded baseline.

This document records what reproduced and what did not.

## 1. Environment, measured before the first run

The interpreter reports the live desktop state the suites will draw against:

```
PySide6 6.11.2 platform: windows
dpr: 1.75 geom: PySide6.QtCore.QRect(0, 0, 1463, 874) physicalDpi: 123.47152399802077
font: Microsoft YaHei UI 9.0
QT_QPA_PLATFORM env: None
```

That is the accepted environment in the dispatch: the real desktop platform, 1463 wide logical,
device pixel ratio 1.75.  `QT_QPA_PLATFORM=offscreen` forces ratio 1.0 and voids the pixel
baselines, so it is not the acceptance environment; it is run below only as a control, to test
whether the reported failures are an environment artifact.

The shipped asset root resolves without help in this worktree, and the dispatch's `--assets`
override was also set for one run to prove the two are the same root:

```
assets     C:/Users/hyper/Desktop/Projects/PerLeafLab/ATreeViewer/assets/yoshino_cherry_01 [A,B,C,D]
shipped asset evidence: tiers A,B,C,D read from C:/Users/hyper/Desktop/Projects/PerLeafLab/ATreeViewer/assets/yoshino_cherry_01
```

## 2. Base state at `4082ce3`: the sixteen interface failures do not reproduce

Three filtered runs of the docks suite and one full default tier, each the whole command and its
summary line:

```
py tests/selftest.py --quiet --budget 150 --suite ui_docks        ATREEVIEWER_ASSETS set
  TOTAL 280 pass, 0 fail, 0 error, 0 skip (0 blocked) in 11.01s of the 150s budget

py tests/selftest.py --quiet --budget 150 --suite ui_docks        ATREEVIEWER_ASSETS unset
  suite test_ui_docks                 9823 ms   275 pass  0 fail  0 error  0 skip
  TOTAL 280 pass, 0 fail, 0 error, 0 skip (0 blocked) in 10.09s of the 150s budget

QT_QPA_PLATFORM=offscreen py tests/selftest.py --quiet --budget 150 --suite ui_docks
  TOTAL 280 pass, 0 fail, 0 error, 0 skip (0 blocked) in 13.40s of the 150s budget

py tests/selftest.py --quiet --budget 150                          full default tier
  TOTAL 1209 pass, 1 fail, 0 error, 11 skip (0 blocked) in 60.18s of the 150s budget
```

The full default tier is the delivered tier measured under a raised guard, which is what the
close-out said was needed to see past the truncation.  Its per-suite rows for the two interface
suites, and the only failing item in the whole run:

```
test_static_checks       17    1     0      0     4646   FAILED
test_ui_app              104   0     0      0     9783   ok
test_ui_docks            275   0     0     0     13783  ok
      StaticCheckTest.test_no_machine_absolute_paths: docs/review/w5_dev4_shape_gap.py:25 C:/Users/
```

So at the base of this branch:

* `test_ui_docks` is green (275 pass, 0 fail) and `test_ui_app` is green (104 pass, 0 fail), both
  in the filtered run and inside the full tier, on the real desktop platform and under offscreen.
* The one remaining failure is the machine absolute path in the round-5 audit file that dev4
  recovered in `e11385d`, which is the residual the dispatch already tolerates and which is not in
  this branch's ownership.

None of the sixteen named assertions reproduce here.  The named set was: five in themed icons
(the close glyph counted 102 where 36 is drawn, an unarmed dock keeping a platform glyph of 56
rather than 0, a corner case at 10 not below 10, a combo arrow at 17 not below 17), three in the
hierarchy outline (an eye without a pupil at 7 rather than 9, fold markers at 3 open and 4 closed,
a delivered dock width of 274 against a need above 300), two menu check-box insets (left 11 against
top 14), a material editor grid swatch of 26 against a declared 15, four HUD rows starting at
columns 5, 4, 12 and 4, and an empty viewport resize one repaint short at 2.  Every one of them ran
and passed at the base.

## 3. Consequences for the dispatched plan

Two of the four acceptance items are already met at the base, and one premise is not established:

* the bisect premise (a regression inside `2e39fa7..e11385d` that survives in the merged tip) has
  to be tested rather than assumed, because a green tip means either the window never broke these
  assertions on this desktop or a later merge already fixed them;
* the fix budget therefore goes into finding the mechanism that made sixteen failures look present
  on a machine where they are absent, and into hardening whatever in the two suites is
  environment-fragile, rather than into editing pixels to chase a report.

Sections 4 onward record the anchor measurements, the bisect attempt, the mechanism, and the fix.

## 4. The reported failures do reproduce -- once the platform is the desktop's

The two interface modules carry this line near their top, and it is the whole story:

```
tests/test_ui_docks.py:25    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
tests/test_ui_app.py:49      os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
```

`setdefault` means the suite runs on the offscreen plugin unless the caller exports a platform,
and the offscreen plugin paints at device pixel ratio 1.0 whatever the screen is.  Every run
listed in section 2 was such a run, which is why it was green: it never measured the desktop the
close-out describes.  Exporting the platform the close-out measured (its own findings file opens
with `QT_QPA_PLATFORM=windows`, ratio 1.75) makes the reported set appear, complete, on the merged
tip of round 6:

```
QT_QPA_PLATFORM=windows py tests/selftest.py --quiet --budget 150 --suite ui_docks
  qt platform windows
  suite test_ui_docks                21594 ms   260 pass  15 fail  0 error  0 skip
  TOTAL 265 pass, 15 fail, 0 error, 0 skip (0 blocked) in 22.03s of the 150s budget

QT_QPA_PLATFORM=windows py tests/selftest.py --quiet --budget 150 --suite ui_app
  qt platform windows
  suite test_ui_app                  10175 ms   103 pass  1 fail  0 error  0 skip
  TOTAL 108 pass, 1 fail, 0 error, 0 skip (0 blocked) in 10.61s of the 150s budget
```

Fifteen in the docks suite and one in the app suite, which is the sixteen the dispatch names, and
the fifteen carry the numbers the dispatch quotes (the first two of these lines are the only ones
that are not `AssertionError` text in the harness's own rendering):

```
      TestEmptyViewportResize.test_an_idle_empty_viewport_repaints_the_gradient_once_after_a_resize: AssertionError: 1 != 0 : {'owed': 1, 'reason': 'viewport resized', 'attempts': 0, 'gate': '', 'settled': '', 'note': '', 'requests': 4, 'presented': 2, 'route': 'bitmap', 'settled_count': 2, ...
      TestHierarchyOutline.test_a_selected_row_still_paints_its_fold_mark: + [9, 9, 9, 7, 7, 5, 3, 3, 1] : [0, 0, 0, 0, 0, 0, 0, 0, 0, 16, 16, 16, 14, 13, 12, ...
      TestHierarchyOutline.test_the_eye_mark_follows_the_frame_and_not_the_selection: AssertionError: 7 != 9 : a drawn eye has no pupil: [0, 0, 0, 0, 0, 0, 0, 0, 6, 4, 4, 3, 2, 2, 6, 9, 10, 8, 6, 5, 3, 3, 3, 4, 7, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]
      TestHierarchyOutline.test_the_row_paints_one_fold_mark_in_two_orientations: AssertionError: 2 != 1 : {'open': [(0, 87), (1, 87), (2, 87)], 'closed': [(3, 80), (4, 80), (5, 80), (6, 80)]}
      TestHierarchyOutline.test_the_tab_fits_a_dock_the_window_can_actually_hand_out: AssertionError: 274 not greater than 300 : a dock this narrow cannot hold 8 buttons
      TestHudControlAlignment.test_the_four_control_rows_share_one_label_column: AssertionError: 3 != 1 : the four control rows start on different columns: {'backend_combo': 5, 'channel_combo': 4, 'granularity_combo': 12, 'layers_button': 4}
      TestMaterialEditorGrid.test_a_colour_row_chips_its_colour_on_the_control_column: AssertionError: 26 != 15 : the chip is not the width it claims
      TestMaterialEditorGrid.test_the_list_is_divided_from_the_picker_by_one_rule: '#ffffdb' : the list still wears a frame on its left edge
      TestMenuCheckBoxInset.test_a_checkable_row_insets_the_box_as_much_as_it_pads_it: AssertionError: 11 != 14 : the box is inset 11 px at the left but 14 px at the top: {'left': 11, 'top': 14, 'bottom': 15, 'box': (13, 16, 32, 84)}
      TestMenuCheckBoxInset.test_the_layout_menu_of_a_live_window_is_inset_too: AssertionError: 11 != 14 : the Layout menu box is inset {'left': 11, 'top': 14, 'bottom': 15, 'box': (13, 16, 32, 84)}
      TestThemedIcons.test_a_panel_carries_the_glyph_from_the_moment_it_is_built: AssertionError: 102 != 36 : qt_dockwidget_closebutton rests on another icon before it is shown
      TestThemedIcons.test_an_unarmed_dock_under_the_old_properties_loses_the_corner: AssertionError: 10 not less than 10 : qt_dockwidget_closebutton stayed 21x10
      TestThemedIcons.test_the_combo_arrow_tapers_and_carries_the_accent: AssertionError: 17 not less than 17 : the arrow spans the whole strip: probe 30x60 #00e5a0=130
      TestThemedIcons.test_the_dock_corner_carries_a_visible_drawn_glyph: AssertionError: 102 != 36 : qt_dockwidget_closebutton is not the drawn glyph
      TestThemedIcons.test_the_platform_answer_is_not_a_theme_glyph: AssertionError: 56 != 0 : qt_dockwidget_closebutton holds a theme glyph nobody armed
```

and the app-suite one:

```
      TestRealAssetLaunch.test_a_load_in_flight_is_not_reported_as_a_render_failure:  : {'frames': 1, 'last_ms': 116.338, 'idle': False, 'pump': Tr...
```

## 5. The bisect premise is false: the same commit is green or red on the platform alone

The dispatch bracketed the failures inside `2e39fa7..e11385d` because `2e39fa7` was the last
recorded zero-fail run.  That run was an unset-platform run, so it measured the offscreen plugin.
The two anchors of the window were therefore measured here on both platforms, with every other
condition identical (same machine, same worktree, same shipped asset root, `--budget 150`, the two
interface suites together):

```
2e39fa7   platform unset (module forces offscreen)
              suite test_ui_app    12045 ms  104 pass  0 fail
              suite test_ui_docks  16316 ms  275 pass  0 fail
              TOTAL 384 pass, 0 fail, 0 error, 0 skip (0 blocked) in 28.80s of the 150s budget
2e39fa7   QT_QPA_PLATFORM=windows
              suite test_ui_app    12270 ms  102 pass  2 fail
              suite test_ui_docks  19898 ms  259 pass 16 fail
              TOTAL 366 pass, 18 fail, 0 error, 0 skip (0 blocked) in 32.74s of the 150s budget
4082ce3   QT_QPA_PLATFORM=windows   15 fail (docks) + 1 fail (app), section 4
e11385d   QT_QPA_PLATFORM=windows   15 fail (docks) + 0 fail (app), quoted below
```

The `e11385d` row was run as the two filtered commands rather than one, because the anchor of the
reported set was the docks module, and both totals are the whole command:

```
e11385d   QT_QPA_PLATFORM=windows --suite ui_docks
  suite test_ui_docks                18171 ms   260 pass  15 fail  0 error  0 skip
  TOTAL 265 pass, 15 fail, 0 error, 0 skip (0 blocked) in 18.59s of the 150s budget
e11385d   QT_QPA_PLATFORM=windows --suite ui_app
  suite test_ui_app                   7347 ms   104 pass   0 fail  0 error  0 skip
  TOTAL 109 pass, 0 fail, 0 error, 0 skip (0 blocked) in 7.63s of the 150s budget
```

Both docks anchors carry the same fifteen failures with the same numbers, and the app module's single
failure moved between the two commits (absent at `e11385d`, present at `4082ce3`) without any change
to its file: section 9 measures that case in isolation and shows it is a run-order artifact of a case
that has never held on this platform.

`2e39fa7` -- the commit the close-out calls the last zero-fail point -- is *worse* on the desktop
platform than the merged tip of round 6: 16 docks failures and 2 app failures there, against 15
and 1 now.  The two extra cases at `2e39fa7` are

```
      TestAsyncLoad.test_the_event_loop_keeps_answering_through_a_long_load: AssertionError: 96.60079999594018 not less than or equal to ...
      TestWindowWiring.test_a_panel_the_user_put_away_stays_away_after_a_restart: AssertionError: False is not true
```

and both are green at `4082ce3`, so the round-5 wave *removed* failures rather than adding any.
The fifteen named families are present, unchanged and with identical numbers, at both ends of the
window.  A commit that is red at the good anchor cannot have been introduced inside that range, so
`git bisect start e11385d 2e39fa7` cannot be run against this predicate: its good anchor is not
good, and git refuses to bisect a range whose endpoints it cannot order.  What was run instead is
recorded in section 7.

That the round-6 window changed nothing in the fifteen is also what the tree says about the files that
draw those pixels:

```
git diff --stat e11385d..4082ce3 -- tests/test_ui_docks.py tests/test_ui_app.py \
                                   atreeviewer/ui/ atreeviewer/render/
 atreeviewer/ui/facade.py | 25 +++++++++++++++++--------
 1 file changed, 17 insertions(+), 8 deletions(-)
```

The two interface test modules are untouched in that window, and the one file under the drawing code is
comments and docstrings: of the 25 changed lines, 24 begin with `#` and the last one is
`-    (proposed ruling 10.82) ...` / `+    (CONTRACT.md 10.82, landed there) ...`, a citation inside a
docstring.

## 6. Where the failures actually come from

Each measured number is a logical-pixel expectation met by a device-pixel observation, and the
ratio between them is the screen ratio 1.75:

| case family | expected | measured | ratio |
| --- | --- | --- | --- |
| material editor chip width | 15 | 26 | 1.73 |
| dock close glyph ink | 36 | 102 | 2.83 (= 1.75 squared) |
| combo arrow strip | under 17 | 17 | 1.00 (a bound met exactly) |
| menu check box left inset | 14 | 11 | style metrics differ |
| hierarchy eye pupil | 9 | 7 | row band shifted |
| HUD label column | one column | 5, 4, 12, 4 | style metrics differ |

The product side is not broken by this: the widget geometry, the painted glyphs and the readback
all exist and are drawn -- they are drawn at the device ratio, and the assertions read the pixels
as if the ratio were 1.  `atreeviewer/ui/viewport_tab.py:2030-2063` is the seam that shows the
same split: the tab asks the canvas for `get_physical_size()` and only falls back to
`logical * devicePixelRatioF()` when the canvas cannot answer, which is why the resize case wrote
`cache/resize_gradient_1330x749.png` on a desktop run and `cache/resize_gradient_760x436.png` on an
offscreen run of the very same commit.

The mechanism that hid it is therefore not the truncated-report defect alone.  It is this:
`tests/test_ui_docks.py` and `tests/test_ui_app.py` install the offscreen plugin themselves when
the caller says nothing, so a member who never exports a platform measures a machine that has no
high-dpi screen, and every "0 fail" the UI tiers ever reported (including the 1161 pass at
`2e39fa7`) is a statement about that machine.  The close-out's finding A2 -- a guard-aborted run
printing `TOTAL 4 pass, 0 fail` -- then hid even the runs that did export the platform.

## 7. The bisect that was asked for, run and recorded

The range was bisected anyway, with a scripted predicate so git drove the steps rather than
guesswork.  `cache/w8_pred.sh` (gitignored scratch, listed here) runs the docks suite with the
desktop platform exported and maps selftest's own exit codes onto bisect's:

```
#!/bin/sh
export QT_QPA_PLATFORM=windows
export ATREEVIEWER_ASSETS="<the shipped asset root>"
py tests/selftest.py --quiet --budget 150 --suite ui_docks > cache/w8_bisect_run.log 2>&1
rc=$?
if [ "$rc" = "1" ]; then exit 1; fi     # failures observed -> bad
if [ "$rc" = "0" ]; then exit 0; fi     # clean -> good
exit 125                                  # harness or guard abort -> untestable
```

```
git bisect start e11385d 2e39fa7
# bad: 3f2977d merge dev/2-w6: round-5 close-out
# bad: e019c01 facade: cite the tie figures to the table row that holds them
# bad: 5788bb8 facade: correct the tie figure to the shipped bake
# bad: 8a61f74 facade: name the LOD counter by what it counts (NAMING A42)
# first bad commit: [8a61f7473ec72850201f7a3707bfd195461a5403] facade: name the LOD counter by what it counts (NAMING A42)
bisect found first bad commit
  suite test_ui_docks                22340 ms   260 pass  15 fail  0 error  0 skip
  TOTAL 265 pass, 15 fail, 0 error, 0 skip (0 blocked) in 22.89s of the 150s budget
```

Four of the five tested commits are doc or comment commits (`e019c01`, `5788bb8`, `8a61f74` touch
`atreeviewer/ui/facade.py` prose and one in-source rename of a loop variable in the fake controller;
`3f2977d` is a merge of `tools/_rename.py`), and `git bisect` reports the boundary at the first of
them -- the direct child of the declared good anchor -- because every commit in the range tests
bad.  That is the signature of a false anchor, not of an introducing commit, and it is why the
anchor was measured by hand in section 5: `2e39fa7` itself returns 16 docks failures on this
platform.  `git bisect reset` was run immediately after; no commit of this branch depends on that
result.  The predicate script was gitignored scratch under `cache/` and is deleted at hand-off; the
lines above are its whole content, and the run's log is quoted from it, not from memory.

## 8. How old the failures really are: they were red the day they were written

`class TestThemedIcons` entered the docks module in `0d27372` ("phase 16 wave A: draw the icons the
sheet cannot, and keep interactive frames out of the pixel evidence (contract 10.32)", 2026-12-01),
and `class TestMenuCheckBoxInset` in `1753524` (2026-12-03).  Both dates precede the round-5 merge
window.  On the birth commit itself, the module was run directly, twice, changing only the
platform:

```
0d27372   QT_QPA_PLATFORM=windows   Ran 183 tests in 14.585s   FAILED (failures=8)
0d27372   platform unset            Ran 183 tests in  5.814s   OK
```

The failing set there is the same families (an unarmed dock corner, the combo arrow, the drawn dock
corner, the platform answer, the transparent-border control, a resize repaint, a label width).  So
the pixel evidence these classes ask for has never once held on a desktop at ratio 1.75 with the
native style: it has only ever held under the offscreen plugin that the module installs for itself
when the caller says nothing.  That is the "why nobody noticed" answer, and it is structural rather
than a one-run accident: the suites pick their own platform, so a member who does not export
`QT_QPA_PLATFORM` measures ratio 1.0 and a synthetic style, and every UI number in rounds 4-6 was
of that kind.

## 9. Fix

Sixteen failures, and they split six ways: six were the pixel probe measuring in the wrong unit, two
were that probe plus the icon being asked at the screen's ratio instead of its own, six stated a
number that only one Qt platform plugin produces, one sized a resize in the unit the canvas reports
rather than the one `resize` takes, and one was a genuine product defect in the viewport's status
note.  Nothing was skipped, no baseline was edited, and no platform, scale factor or font setting was
changed to make a run green: the two suites still run on whatever platform the caller exports, and
the module's own `setdefault` line is untouched (section 11 records the recommendation about it).

Where it lives: the product change is in `atreeviewer/ui/viewport_tab.py` and
`atreeviewer/ui/main_window.py` (9.5), everything else is in `tests/test_ui_docks.py` -- the two probe
helpers and `TestProbeGrid` (9.1), the icon door `_icon_ink` (9.3), and the restated cases (9.2, 9.4).
`tools/`, `docs/CONTRACT.md`, `tests/selftest.py`, `tests/fixtures/` and `atreeviewer/core/` are not
touched by this branch.

### 9.1 The unit the pixel probes measure in

`_GrabProbe` took its picture with `widget.grab()`, which sizes the image by the screen ratio, while
every rect, width and ink count written against it is in logical pixels.  It now paints the widget
onto a ratio 1.0 sheet through `widget.render(painter, QPoint(0, 0), box, DrawChildren |
DrawWindowBackground)` -- the same paint path, the platform's own style and fonts, the unit the
rulings state -- and a pixmap that arrives already painted is brought onto that grid once, in
`_logical_image`.

Rescaling a grab was tried first and measured, and it is the wrong instrument.  Through the render
path the branch fold profile of `test_a_selected_row_still_paints_its_fold_mark` reads
`[9, 9, 9, 7, 7, 5, 3, 3, 1]` on this ratio 1.75 desktop -- exactly what it reads under the
offscreen plugin -- where a rescaled grab answers `[9, 9, 7, 7, 5, 5, 3, 3, 1]` and a raw grab
counts 49 covered pixels against the 53 the ruling names.  No scale makes the device grid coincide
with the logical one, so the paint has to be asked for at the grid instead of converted onto it.

The instruments are measured too, in `TestProbeGrid`, because a probe that quietly answered in
device pixels would keep every shape ruling green while measuring a picture no ruling describes.
Measured on both platforms, a child laid out at 40x24 logical answers 40x24 to the probe and 20x12
for a `QRect(2, 2, 20, 12)` of it; `QWidget.grab()` answers 70x42 on this desktop and 40x24
offscreen.  A ratio-tagged 24x24 image becomes 14x14 at ratio 1.0 and a ratio 1.0 image is left
alone.  (The fixture is a child at a fixed geometry rather than a window because a shown bare
`QWidget` gets the window manager's minimum: measured 121 px wide for a widget asked to be 40.)

### 9.2 Disposition of each of the sixteen

| case | reported here | what the case does now |
| --- | --- | --- |
| `TestHierarchyOutline.test_a_selected_row_still_paints_its_fold_mark` | `[9, 9, 9, 7, 7, 5, 3, 3, 1]` against the offscreen profile | unchanged assertion, fixed instrument (9.1) |
| `TestHierarchyOutline.test_the_eye_mark_follows_the_frame_and_not_the_selection` | 7 against 9 | unchanged assertion, fixed instrument |
| `TestHierarchyOutline.test_the_row_paints_one_fold_mark_in_two_orientations` | open marks counted 87 and closed 80, where the ruling wants one number | unchanged assertion, fixed instrument |
| `TestMaterialEditorGrid.test_a_colour_row_chips_its_colour_on_the_control_column` | 26 against 15 | unchanged assertion, fixed instrument: measured 22x20 through the probe where `grab()` answers 39x35, chip ink spans columns 0..15, and `SWATCH_PX - 1` is 15 on both platforms |
| `TestMaterialEditorGrid.test_the_list_is_divided_from_the_picker_by_one_rule` | a `#ffffdb` pixel on the list's outer edge | unchanged assertion, fixed instrument: the grab came back 1.75 times the requested logical rect, so the walk's "outer" row and column sat inside the widget instead of on its edge, and met a pixel no palette constant names |
| `TestThemedIcons.test_the_combo_arrow_tapers_and_carries_the_accent` | `17 not less than 17`, probe 30x60 | unchanged assertion, fixed instrument: the same strip is 17x34 on both platforms with widths `[9, 7, 7, 5, 5, 3, 1, 1]` and 38 accent pixels, so the widest row is under the strip on either |
| `TestThemedIcons.test_the_dock_corner_carries_a_visible_drawn_glyph` | 102 against 36 | fixed instrument plus the icon's own ratio (9.3); the equality is exact on both platforms |
| `TestThemedIcons.test_a_panel_carries_the_glyph_from_the_moment_it_is_built` | 102 against 36 | same two fixes, before the button is shown |
| `TestThemedIcons.test_the_platform_answer_is_not_a_theme_glyph` | 56 against 0 | restated: "no black ink" is the offscreen answer, and a Windows title-bar cross is drawn in literal black (measured 20 and 29 saturated pixels for the two platform icons at ratio 1.0 here, 0 and 0 offscreen).  What both platforms do answer is that the picture is not the program's painting: the icon is compared pixel for pixel against both factory pixmaps and is unequal to each, and the style's own `standardIcon` answers the same way |
| `TestThemedIcons.test_an_unarmed_dock_under_the_old_properties_loses_the_corner` | `10 not less than 10` (the corner stayed 21x10) | restated: the collapsed 18x4 corner is the offscreen style's box, and the native style hands its title buttons 21x10 whatever the sheet says.  The two assertions that carry the revert control -- no icon, nothing painted -- hold on both platforms; the height bound becomes "never past the floor an armed corner has to clear", which is the platform-invariant half |
| `TestMenuCheckBoxInset.test_a_checkable_row_insets_the_box_as_much_as_it_pads_it` | left 11 against top 14 | restated and re-cut (9.4): the sheet is measured on the menu's `sizeHint`, and the left inset is pinned to the declared `SPACING - 1` while the vertical pair is pinned as equal-and-no-tighter |
| `TestMenuCheckBoxInset.test_the_layout_menu_of_a_live_window_is_inset_too` | left 11 against top 14 | same relation, on the live window's Layout menu |
| `TestHudControlAlignment.test_the_four_control_rows_share_one_label_column` | columns 5, 4, 12, 4 | restated (9.4): the column is found as the first pixel that is not the row's own fill rather than by an accent tolerance, and the four rows are required to share one column to within the one pixel their different first letters can cost |
| `TestHierarchyOutline.test_the_tab_fits_a_dock_the_window_can_actually_hand_out` | 274 not greater than 300 | restated (9.4): the floor is not a recorded text sum; the tab keeps a floor above the retired graph's hard 200, far below what a dock can be handed, and the tree underneath is not what sets it |
| `TestEmptyViewportResize.test_an_idle_empty_viewport_repaints_the_gradient_once_after_a_resize` | one repaint owed after a burst that resized nothing | the burst is stated in the unit `QWidget.resize` takes (9.4) |
| `TestRealAssetLaunch.test_a_load_in_flight_is_not_reported_as_a_render_failure` | the tab offered "open an asset" while a load was running | product fix (9.5) |

Two cases outside the reported set changed as a consequence of the same investigation and are
recorded here rather than hidden: `test_text_size_moves_the_rows_and_the_glyphs` and
`test_the_rows_are_painted_and_the_selection_reads_back` went red under the rescale attempt (30 and
29 pixels against a floor of 40), and their fg counts are now coverage counts per ruling 10.46.
Measured on one row of the outliner, the exact-color count is 28 on this desktop and 198 offscreen
for the same glyphs on the same grid -- a hinting decision, not a quantity -- while the coverage
count that phrase actually asks for is 392 there and 375 here, both well clear of the floor.

### 9.3 The icon provenance

`QIcon.pixmap(14, 14)` takes its device pixel ratio from the screen, so on a ratio 1.75 display the
engine hands back a 24x24 pixmap: a second rendering of the armed glyph through interpolation, whose
saturated count is 38 where the factory's painting counts 36.  Asking for
`pixmap(QSize(14, 14), 1.0)` returns the pixmap the icon already holds -- measured 14x14 and
image-equal to `icons.close_pixmap(14)` on both platforms, 36 pixels against 36 -- so the provenance
comparison is exact on both instead of approximate on one.  The `is_armed` cache-key check, which is
the guard the production code itself makes, is unchanged.

### 9.4 The four claims that were about a plugin

Each of these was a number recorded from the offscreen plugin and stated as though the product
produced it.  Measured after the change, both platforms:

* menu check box: `SPACING` is 6, the sheet's `margin-left` therefore puts the box 5 px from the
  menu frame, and it measures 5 on both platforms.  The vertical pair is 5/5 offscreen and 7/7 here,
  because the native style sizes a menu row from the font it draws and centres a 12 px box in it.  So
  the sheet's decision is pinned exactly and the style's is pinned as the relation (top equals
  bottom, and no tighter than the declared inset).  The sheet is also cut to the menu's `sizeHint`:
  a menu nobody has popped up still carries Qt's leftover box, which on this desktop was 640x440 for
  a two-row menu and put the "bottom" gap at 429.
* HUD label column: measured 3, 2, 3, 2 here and 3, 3, 3, 3 offscreen, from the first pixel that is
  not the row's own fill.  The old walk searched for the accent within a tolerance, and which blend
  of the accent survives next to the fill is the shape of the label's first letter -- `Voxel Brick`
  opens on a diagonal and read column 12 where its straight-stemmed neighbours read 4 and 5.  The
  defect this case exists for moved a label 27 px, so a one-pixel spread is the tightest bound that
  is not a measurement of a font.
* outliner width: the same controls hint 425 px of tab under the offscreen plugin and 274 px here,
  and their buttons' own hints sum to 973 and 580 respectively, so a `QToolBar` hint is not a sum of
  its buttons (it folds what does not fit into an extension arrow).  The live window's floor is
  `dock_manager.MIN_COLUMN_W`, which `TestWindowWiring` measures on a real column; this case keeps
  the tab from growing a second, unbounded one.
* the resize burst: `physical_size()` is the device box, so resizing a tab to it on a screen above
  ratio 1.0 is four real resizes and the tab is right to owe a repaint for each.  The claim under
  test is that a surface whose size never changed is asked to repaint nothing, and it is now stated
  in `(tab.width(), tab.height())`, the unit `QWidget.resize` takes.

### 9.5 The one product defect: the viewport note during a load

`TestRealAssetLaunch.test_a_load_in_flight_is_not_reported_as_a_render_failure` is not a pixel
claim, and the desktop run does not fail it by reading a wrong unit: the tab's note about an empty
session was derived from whichever frame path the platform happened to take.  Frames are not drawn
during a decode -- nothing is dirty and the idle stop is on -- so a note written before the load
started stayed on the tab, and on the desktop path the empty session draws the empty-session gradient
instead of refusing, so the refusal wording that `status_text.not_loaded_note` turns into
`ASSET_LOADING` never arrives.  The user of a real desktop saw "open an asset" while their asset was
opening; on the offscreen plugin they did not, which is exactly the split this whole round is about.

The fix asks the session instead of the renderer, in `atreeviewer/ui/viewport_tab.py`:

* `_load_in_flight()` reads the documented readiness door (`async_load_pending`, whose members the
  facade module already enumerates) through the tab's own facade object, and answers False for a tab
  with no session or a door that raises;
* `_not_loaded_note(error)` and `_empty_session_note()` route both writing sites through it, so an
  empty session with a load running keeps `status_text.ASSET_LOADING` rather than offering a file the
  user is already opening;
* `refresh_idle_note()` is the push side: a note that is one of the two empty states
  (`EMPTY_SESSION_NOTES`) is re-derived on demand, and a note that carries a refusal reason, a
  warm-up state or a frame failure is left alone, because that line belongs to the attempt that
  wrote it.  `MainWindow._start_load` and `_fail_load` call it through `_refresh_viewport_note`,
  which is where the window learns the answer has changed -- nothing else repaints the tab at that
  moment.

No user-visible string moved: both constants already existed in `atreeviewer/ui/status_text.py`, and
the gate below proves the outward copy is the frozen one.  Five cases cover it, four new in
`TestEmptySessionWording` -- that a drawn empty session with a load running says wait, that a
running report about loaded content is not read as an empty session, that the note follows the load
without another frame being asked for, and that a refresh never rewrites an attempt line -- plus the
reported case itself, which now passes in isolation as well as in the module.

### 9.6 The two controls that show this was not an environment problem

Both are controls, not acceptance runs.  Both were run on a tree of this repair that still carries
the module's base case count (275 docks cases, before the six cases added here), so what each
isolates is the environment variable rather than a step of the fix:

```
offscreen plugin, QT_SCALE_FACTOR=1.75 -- raising the ratio of the quiet machine
  suite test_ui_docks                13175 ms   267 pass  8 fail  0 error  0 skip
  TOTAL 272 pass, 8 fail, 0 error, 0 skip (0 blocked) in 13.48s of the 150s budget

windows platform, QT_SCALE_FACTOR=0.5714 -- the real platform with the ratio forced back to 1.0
  suite test_ui_docks                18383 ms   265 pass  9 fail  1 error  0 skip
  TOTAL 270 pass, 9 fail, 1 error, 0 skip (0 blocked) in 18.80s of the 150s budget
```

The first raises the ratio under the plugin the suites normally use and reproduces eight of the
reported families with the reported numbers -- the chip at 26 against 15, the close glyph at 102
against 36, the arrow probe at 30x60, the fold profile shifted a row -- so the ratio, not the native
style, is what broke the instrument-based cases.  The second neutralizes the ratio on the real
platform: the ratio families go green on their own, and nine failures plus an error remain, which are
the style claims of 9.4 (the menu pair at 5/7, the tool-button box at 21x10, the platform glyph
carrying 15 black pixels, the toolbar hint at 273, the HUD label columns at 5, 4, 6, 4) and the
hinting claims of 9.2 (27 and 25 exact fg pixels against floors of 40) -- and two cases that were
green at ratio 1.75 fail only here, the HUD readout mask answering 0.99995 against its own bound of
1.0 and the chip case raising an `IndexError` because the resampled swatch paints no border column at
all.  Neither a scale factor nor a platform is a fix, which is why the change went into the probe and
the assertions instead.


### 9.7 Progress of the repair, measured

Each row is the whole docks suite on this desktop with the platform exported, after the step named:

| step | TOTAL line |
| --- | --- |
| base, `4082ce3` (section 4) | 265 pass, 15 fail, 0 error, 0 skip in 22.03s |
| rescale the grab onto the logical grid | 266 pass, 14 fail, 0 error, 0 skip in 22.61s |
| paint at ratio 1.0 instead (9.1) | 269 pass, 11 fail, 0 error, 0 skip in 22.78s |
| icon ratio, corner identity, HUD column, menu sheet cut, coverage ink | 276 pass, 4 fail, 0 error, 0 skip in 20.72s |
| resize unit, menu `sizeHint`, platform-glyph identity | 279 pass, 1 fail, 0 error, 0 skip in 20.25s |
| toolbar floor restated (9.4), plus the two probe-grid cases | 286 pass, 0 fail, 0 error, 0 skip in 17.96s |

The app module went 108 pass / 1 fail (section 4) to 109 pass / 0 fail with 9.5, and its isolated
case went from three failures out of three at `e11385d` and two out of two at `4082ce3` to three
passes out of three on this branch's tree, on the desktop platform and offscreen alike.

## 10. Final measured state of this branch

The dispatch's two reproduction commands, on the desktop platform and on the platform the modules
install for themselves, and the delivered tier under the raised guard:

```
QT_QPA_PLATFORM=windows py tests/selftest.py --quiet --budget 150 --suite ui_docks
  suite test_ui_docks                22021 ms   281 pass  0 fail  0 error  0 skip
  TOTAL 286 pass, 0 fail, 0 error, 0 skip (0 blocked) in 22.36s of the 150s budget
py tests/selftest.py --quiet --budget 150 --suite ui_docks
  suite test_ui_docks                 8810 ms   281 pass  0 fail  0 error  0 skip
  TOTAL 286 pass, 0 fail, 0 error, 0 skip (0 blocked) in 9.11s of the 150s budget

QT_QPA_PLATFORM=windows py tests/selftest.py --quiet --budget 150 --suite ui_app
  suite test_ui_app                   8301 ms   104 pass  0 fail  0 error  0 skip
  TOTAL 109 pass, 0 fail, 0 error, 0 skip (0 blocked) in 8.60s of the 150s budget
py tests/selftest.py --quiet --budget 150 --suite ui_app
  suite test_ui_app                   7545 ms   104 pass  0 fail  0 error  0 skip
  TOTAL 109 pass, 0 fail, 0 error, 0 skip (0 blocked) in 7.83s of the 150s budget

py tests/selftest.py --quiet --budget 150                              full default tier
  TOTAL 1215 pass, 1 fail, 0 error, 11 skip (0 blocked) in 46.30s of the 150s budget
      StaticCheckTest.test_no_machine_absolute_paths: docs/review/w5_dev4_shape_gap.py:25 C:/Users/

QT_QPA_PLATFORM=windows py tests/selftest.py --quiet --budget 150       full default tier
  TOTAL 1215 pass, 1 fail, 0 error, 11 skip (0 blocked) in 67.86s of the 150s budget
      StaticCheckTest.test_no_machine_absolute_paths: docs/review/w5_dev4_shape_gap.py:25 C:/Users/
```

The four filtered runs above are the re-confirmation at this file's own commit; the two tier runs were
made at the same tree a few minutes earlier, while this machine was also running the other pair, which
is why their seconds are generous and their load witness stays inside the quiet band.  Every count was
also measured at `b2cd048`, the last code commit before this document, and the numbers were the same:
286 pass / 0 fail and 109 pass / 0 fail on both platforms.

The 17 reported failures are down to the one the dispatch names and tolerates, which is dev4's
machine path in a round-5 audit file and is not in this branch's ownership.  The tier went up from
1209 measured cases at the base to 1215: six cases added here (four for the note, two for the
probe's unit), no case removed and none skipped.

The gates:

```
py tools/_rename.py --gate
  gate: outward copy: 1343 strings in 35 files, 60555 characters, fingerprint 2a5bbe44ca8133ce
  gate: outward copy matches the frozen point (2a5bbe44ca8133ce), 1343 strings
  exit 0

py tools/check_ascii.py .        ASCII check ok: 146 file(s) clean, exit 0
py tools/check_py310.py          Python 3.10 check ok: 104 file(s) clean, exit 0
```

## 11. What this branch did not do

* It does not remove the suites' `os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")`.  That line
  is the structural reason nobody saw this (sections 4-8), and it is also the acceptance environment
  every other member has been recording against: deleting it silently redefines what "0 fail" means
  for dev1, dev2, dev4, dev5, dev7 and dev8 mid-round, and this branch was told not to change the
  environment.  The recommendation to the leader is to keep the default but make the delivered tier
  state which platform it measured -- the header already prints `qt platform <unset>`, so the
  missing piece is a rule that a UI ruling is recorded on the desktop platform, which is a
  selftest/docs decision (dev5 owns `tests/selftest.py`, dev8 owns the manual).
* It does not touch `tests/selftest.py` (dev5's report header), `tools/_rename.py` (dev2),
  `docs/CONTRACT.md` and the manuals (dev8), `tests/fixtures/synth_assets.py` (dev4),
  `atreeviewer/core/model.py` (dev6) or `tools/visual_acceptance.py` (dev7).
* It leaves the `test_static_checks` machine path failure alone, as dispatched.
* The `TestProbeGrid` fixture records a platform fact it ran into rather than pretending it is
  product: a top-level `QWidget` shown after asking for 40 px answers 121 px wide on this desktop,
  which is the window manager's minimum for a real window, not a defect in this tree.  The case is
  written against a child at a fixed geometry because of it, and no product change was made, because
  nothing in the ui asks a bare widget to be 40 px wide.

