# Round 7, dev6: independent bisect of the UI tier failures (read-only)

Owner: dev6 (full stack), line: independent localisation and counter-verification.
Base: `main` at `4082ce3`. Branch: `dev/6-w8`. **No product, test or tool file is edited here**:
this round delivers this record plus one read-only probe under `docs/review/`. The task is to
bracket the introducing commit with my own method, to answer whether the 15 failures share one
cause, and to say whether a pixel baseline re-record is safe now.

## 0. Environment of every number below

Leader's conditions, not mine to choose: `QT_QPA_PLATFORM=windows`, the real desktop (DPR 1.75,
1463x914 logical, RTX 4060 Laptop via Vulkan), and
`ATREEVIEWER_ASSETS` pointed at the shipped asset folder. Offscreen is not a valid environment for
these cases, so nothing here was measured offscreen.

```
ATreeViewer self test
  worktree   <this worktree>
  interpreter python.exe (3.13.11)
  qt platform windows
  gpu         NVIDIA GeForce RTX 4060 Laptop GPU (DiscreteGPU) via Vulkan [Vulkan]
```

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

That is 15 in this suite. The leader's tier figure of 17 is the same 15 plus two cases in other
suites, which this round does not own (`test_static_checks` carries the known machine path case).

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

## 3. Bisect (to be completed in the next commit)

Range from the leader's bracket: last known clean `2e39fa7`, known bad `e11385d`.

    git bisect start e11385d 2e39fa7
    # at each step:
    QT_QPA_PLATFORM=windows ATREEVIEWER_ASSETS=<assets> py -X utf8 -m unittest tests.test_ui_docks

## 4. Single cause or fifteen (to be completed)

## 5. Is a pixel baseline re-record safe now (to be completed)
