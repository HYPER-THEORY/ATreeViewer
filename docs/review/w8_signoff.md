# Round 7 / S7-Q1 - the desktop sign-off channel, run for real on `main` @ 4082ce3

Everything below was measured on this machine (NVIDIA GeForce RTX 4060 Laptop GPU via Vulkan,
panel TL140ADXP02-0, 1463x914 logical, `device_pixel_ratio` 1.75, Python 3.13.11, Qt 6.11.2,
`QT_QPA_PLATFORM` deliberately unset) with `py`, not the Store `python` stub.  Nothing here is
inferred from a report; where a number came from another member's run it is labelled **reported**
and cited.  The tree is `main` at `4082ce3`, which already carries `dev/7-w7`, so this is the
first run of the sign-off lane against the merged product rather than against one branch.

Assets are not tracked, so the sittings read them from the primary checkout:

```
ATREEVIEWER_ASSETS=<repo root>/assets/yoshino_cherry_01
```

## 1. The five sittings, and how each ended

```
py -X utf8 tools/visual_acceptance.py --asset ../../assets/yoshino_cherry_01/Tree_Yoshino_Cherry_01_D.atree --desktop-signoff --out cache/w8_signoff_D --budget 180
py -X utf8 docs/review/gen_gpu_evidence.py --run --manifests cache/w8_gpu
```

The second command is the round-6 driver: it runs A, B, C and D in sequence with the first
command's shape (`--budget 180 --desktop-signoff`, one `--out` folder per tier) and then renders
the evidence document from the four manifests.  Its own stdout carries only the document; each
sitting writes `cache/w8_gpu/<tier>/sitting.log`.

| sitting | exit | checks | passed | failed | errors | shots | sign-off pairs | sign-off over ceiling | wall |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `cache/w8_signoff_D` (D, run alone) | **6** | 123 | 122 | 1 | 0 | 66/0/0 | 2 | [] | 57.7 s |
| `cache/w8_gpu/A` | **6** | 123 | 122 | 1 | 0 | 66/0/0 | 2 | [] | 61.25 s |
| `cache/w8_gpu/B` | 0 | 123 | 123 | 0 | 0 | 66/0/0 | 2 | [] | 54.01 s |
| `cache/w8_gpu/C` | 0 | 123 | 123 | 0 | 0 | 66/0/0 | 2 | [] | 58.24 s |
| `cache/w8_gpu/D` | 0 | 123 | 123 | 0 | 0 | 66/0/0 | 2 | [] | 48.04 s |

So the honest answer to "green, red, or unavailable" is **red, and for a reason that is not one of
the 17 UI failures**: the channel is available (a real window on a real panel at DPR 1.75, so none
of these runs took the `EXIT_NO_ENVIRONMENT` path), the desktop sign-off lane itself passed in all
five sittings (`2 re-grab pairs, 0 over ceiling, worst mean_abs 0.0, worst shifted 0.0000%`), and
two of the five sittings died on one check each:

```
cache/w8_signoff_D  check 04 the menu opens at the row it belongs to    FAIL  menu top left sits [0, 0] px from the row centre (allowed 8), menu [827, 301], row [110, 100, 153, 20], visible False
cache/w8_gpu/A      check 11 every menu that should open was grabbable  FAIL  opened ['Channel', 'File', 'Render', 'View'], hidden when grabbed: ['File'], popup attempts {'File': 3, 'View': 1, 'Render': 1, 'Channel': 1}
```

Both failures are the same thing seen from two steps: a `QMenu` that the tool asked to pop up was
not visible when the record read it.  Three facts say the desktop, not the product, was the one
refusing:

1. The geometry in the failing `04` line is **identical to the passing round-6 line** (menu
   `[827, 301]`, row `[110, 100, 153, 20]`, offset `[0, 0]` of 8 allowed); only `visible` flipped
   from `True` to `False`.  See `docs/review/w6_gpu_evidence.md` section 3 for the round-6 run.
2. `cache/w8_gpu/A` spent all three popup attempts on `File` and nothing else
   (`View`/`Render`/`Channel` each needed one) - a product that never shows a menu does not show
   it for three other menus on the same click path.
3. The same tier D that failed alone passed the identical sequence inside the batch minutes later,
   and tier A of round 6 (`cache/w7_gpu/A`) passed `11` with `popup attempts {'File': 1, ...}`.
   The failures are intermittent on this tree, and they cluster in the *first* sitting that runs.

`open_menu` already knows about this and documents it (the tier-B story in its docstring: a menu
opened, sized itself at `[240, 65, 205, 198]` with its 8 entries intact, and was hidden when the
grab ran), and it retries three times and waits `MENU_HOLD_MS` = 280 ms across the read.  What it
has never done is *ask for the foreground it needs*, or record whether it had it.  That is the
gate defect this round fixes, and it is a real one: a channel that goes red twice in five runs for
a reason it cannot name is not an acceptance control.  See section 6.

## 2. The sign-off lane's own numbers, and what they cannot see

The lane grades the two round-6 pair ids by unmasked pixels, on every tier, identically:

```
signoff desktop unmasked pixels        PASS  2 re-grab pairs ['02_hierarchy_outliner', '03_selection_single_viewport']: worst mean_abs 0.0000 of 0.5, worst shifted 0.0000% of 0.200%, 0 over ceiling, frame-time row excluded in 1 of them, 0 pair(s) not on the 'pixels' path
```

A re-grab pair is the *same build* photographed twice, so the ceiling measures reproducibility and
nothing else.  0.0000 is the expected result on a stable build whether or not the build is correct,
and that is by construction, not by accident: the check is named "the desktop path is signed off on
unmasked pixels", and its whole point in round 6 was to prove the desktop path is not `offscreen`.

The reference-backed half of the pixel lane is the archive compare, and on this tree it is:

| shot id | A / B / C / D `mean_abs / shifted % / channel` | size | sampled px | mask px |
| --- | --- | --- | --- | --- |
| `01_empty_viewport` | 0.0 / 0.000000 / 0 on all four | 2240x1239 | 2,767,374 | 7986 |
| `02_viewport_after_load` | 0.0 / 0.000000 / 0 on all four | 1411x1239 | 1,740,243 | 7986 |
| `09_material_editor` | 0.0 / 0.000000 / 0 on all four | 565x1239 | 700,035 | 0 |

and the two ids that are *not* in that table, because they are in `BASELINE_PENDING_RERECORD` and
therefore measured against their stale archive without being graded by it:

| id | A | B | C | D |
| --- | --- | --- | --- | --- |
| `02_hierarchy_outliner` | 0.749 / 0.711300 / 255 | 0.6131 / 0.612300 / 255 | 0.4323 / 0.454700 / 255 | 0.3084 / 0.273300 / 255 |
| `03_selection_single_viewport` | 2.7236 / 3.498400 / 129 | 2.4421 / 3.144900 / 129 | 2.6936 / 3.375700 / 129 | 1.8048 / 2.235000 / 139 |

## 3. Why the pixel lane is green while `test_ui_docks` is red - measured, not argued

`docs/review/w7_leader_findings.md` section 4 lists 17 failures in the UI tier, bracketed to
`2e39fa7..e11385d`.  Three measurements say why no pixel comparison in section 2 could have seen
them.

**The archive predates the regression window and the pictures did not move.**  Each archive PNG's
last commit:

```
$ git log --oneline -1 --format="%h %ad %s" --date=iso -- tools/pixel_baseline/<file>.png
01_empty_viewport.png           b6e513b 2026-12-12 00:42:13 +0800
02_viewport_after_load.png      0b2dc9c 2026-12-12 12:56:46 +0800
02_hierarchy_outliner.png       0b2dc9c 2026-12-12 12:56:46 +0800
03_selection_single_viewport.png 0b2dc9c 2026-12-12 12:56:46 +0800
09_material_editor.png          0b2dc9c 2026-12-12 12:56:46 +0800

$ git merge-base --is-ancestor b6e513b 2e39fa7 -> yes
$ git merge-base --is-ancestor 0b2dc9c 2e39fa7 -> yes
$ git log --oneline 2e39fa7..4082ce3 -- tools/pixel_baseline/ | wc -l -> 0
```

So the reference is from before the window that introduced the failures, and every one of the five
frames is byte-comparable to it: the three subset ids at `0.0 / 0.000000 / 0`, and the two pending
ids at deltas identical to four decimals to the ones `docs/review/w6_gpu_evidence.md` section 8
printed for the round-6 tree.  The current build draws the same pictures it drew before the
regressions were introduced.  Every one of the 17 failures is therefore a mismatch between a
number the product *reports* and a number it *paints*, or a property of a surface the archived
frames do not contain - not a change in the picture.  That is the answer the leader asked for:
the lane is green and the UI tier is red because they grade different quantities, and the pixel
lane has no way to grade the 17 at all.

**The surfaces are not in the graded frames.**  Mapping each failing class to where it would show:

| failing class (findings section 4) | surface | in an archive-graded frame? | verdict |
| --- | --- | --- | --- |
| `TestThemedIcons` x5 | dock titlebar corner glyph, combo arrow strip | dock frames are graded (`01_empty_viewport`), but the failure is reported-size vs drawn-ink, which the pictures agree on | invisible to pixels |
| `TestHierarchyOutline` x3 | outliner eye pupil, fold marks, handable dock width | only in `02_hierarchy_outliner`, which is `PENDING` and graded against nothing | invisible by the pending rule |
| `TestMenuCheckBoxInset` x2 | popup menu checkbox inset 11 left / 14 top | popups are photographed (`11_menu_*`, `04_representation_menu`) and **no popup is in `BASELINE_SUBSET`** | invisible by omission |
| `TestMaterialEditorGrid` | material chip 26 wide vs claimed 15 | `09_material_editor` is graded and sits at 0.0 | claim-vs-drawn, not pixels |
| `TestHudControlAlignment` | four HUD rows start on columns 5/4/12/4 | the HUD is photographed in window frames, but only the frame-time *row* is masked, the label column is not | claim-vs-drawn |
| `TestEmptyViewportResize` | one repaint owed, two presented | not a picture at all - a repaint counter | structurally ungradeable |

**The lane never claimed otherwise, in words.**  Nothing in the manifest said "the pixel lane
covers 3 of 5 ids, grades 2 of them, and grades no geometry claim", so a reader of a green
`signoff` line reasonably read it as "the desktop UI is signed off".  Silence is the defect, and
section 6 fixes it by making the manifest carry the coverage instead of the prose carrying it.

## 4. The tool chain still works on the new trunk (S7-Q3)

The reviewer-1 failure mode from round 3 is a document generator that reads a field the current
manifest no longer writes and dies with a `KeyError`, or - worse - a generator that keeps printing
and silently describes a build it did not measure.  Four checks, all on `main` @ 4082ce3:

```
$ py -X utf8 docs/review/gen_gpu_evidence.py --manifests cache/w7_gpu > cache/w8_render_check1.md   exit 0
$ cmp cache/w8_render_check1.md docs/review/w6_gpu_evidence.md                                       identical
$ py -X utf8 docs/review/gen_gpu_evidence.py --run --manifests cache/w8_gpu > cache/w8_gpu_render.md exit 0
$ diff docs/review/w6_gpu_evidence.md cache/w8_gpu_render.md                                          one line, section 3 tier A
```

The one-line difference is the whole point:

```
79c79
< | A |  0 | yes | 123 | 123 | 0 | 0 | 00 01 02 02b 03 04 05 06 07 08 09 10 11 12 90 91 | 66/0/0 | 180.0 |
> | A |  6 |  no | 123 | 122 | 1 | 0 | 00 01 02 02b 03 04 05 06 07 08 09 10 11 12 90 91 | 66/0/0 | 180.0 |
```

Same 123 checks (the step groups are unchanged, so nothing fell out of the run), same 66 shots,
same environment table, same asset fingerprints (`20311c3d8aa7`, `71ad639df4ec`, `06fea5620e63`,
`80568f377664`, all three derivations agreeing), and one tier that is now honestly red.  The
document is the measurement, so it moved exactly where the measurement moved and nowhere else.

`py -X utf8 docs/review/gen_gpu_evidence.py --stats` still reproduces the population the ceilings
were named from, unchanged on the new trunk: `re-grab pairs: 52 pairs, 0 above zero at all`,
`byte-identical file pairs: 36 of 52`, `archive compares (subset ids): 78 pairs, 7 above zero`,
worst archive `0.005600 / 0.019900% / 50` at `01_empty_viewport`.

## 5. Is a re-record safe now?  No.

See `docs/review/w8_baseline_rerecord.md` for the precondition list and the moment it becomes safe.
Short version: the two pending ids are the two frames whose pixels *do* describe the UI geometry
that `dev3`/`dev6` are changing, and round 7's rule is that `tools/pixel_baseline/` gets no write.
Nothing in this round wrote to it, which section 7 of this document proves from the manifests.
