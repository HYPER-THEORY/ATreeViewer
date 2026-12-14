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

Sections 3 onward record the anchor measurements at `2e39fa7` and `e11385d`, the bisect itself, the
mechanism, and the gate state.
