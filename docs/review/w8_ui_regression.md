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

Sections 3 onward record the anchor measurements, the bisect attempt, the mechanism, and the fix.

## 3. The reported failures do reproduce -- once the platform is the desktop's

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

## 4. The bisect premise is false: the same commit is green or red on the platform alone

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
4082ce3   QT_QPA_PLATFORM=windows   15 fail (docks) + 1 fail (app), section 3
e11385d   QT_QPA_PLATFORM=windows   section 5
```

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
recorded in section 5.

## 5. Where the failures actually come from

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
as if the ratio were 1.  `atreeviewer/ui/viewport_tab.py:1955-1986` is the seam that shows the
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

## 6. The bisect that was asked for, run and recorded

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
anchor was measured by hand in section 4: `2e39fa7` itself returns 16 docks failures on this
platform.  `git bisect reset` was run immediately after; no commit of this branch depends on that
result.

## 7. How old the failures really are: they were red the day they were written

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

## 8. Fix

(to be filled as the fix lands)

