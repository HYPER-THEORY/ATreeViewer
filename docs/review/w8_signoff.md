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

**The round-7 artifact, and the three ways the writer refuses to damage one.**  Every committed
rendering before this round was produced by a shell redirect, and a redirect truncates its target
*before* the generator knows whether it will succeed - which is how a generator that is supposed to
keep evidence honest can be the thing that destroys it.  `--out` now never opens the target: it writes a
sibling temporary file and moves it into place with `os.replace` only after the whole document has been
emitted, and it keeps three distinct behaviours, each of which was run against a real file rather than
reasoned about:

```
$ py -X utf8 docs/review/gen_gpu_evidence.py --manifests cache/w8d_gpu --title "Round 7 / S7-Q1 - the desktop sign-off lane on the merged trunk, with teeth" --out docs/review/w8_gpu_evidence.md
note: docs/review/w8_gpu_evidence.md is untracked, so this write replaces generated output rather than
committed work (it is empty: a shell redirect truncated it)
wrote docs/review/w8_gpu_evidence.md (501 lines)                                                        exit 0
$ py -X utf8 docs/review/gen_gpu_evidence.py --manifests cache/w8d_gpu --title "..." --out docs/review/w8_gpu_evidence.md
docs/review/w8_gpu_evidence.md already carries these bytes                                              exit 0
$ py -X utf8 docs/review/gen_gpu_evidence.py --manifests cache/w8d_gpu --out docs/review/w8_signoff.md
docs/review/w8_signoff.md has uncommitted changes to tracked content (' M'); this generator will not
overwrite work in progress -- render to cache/ and compare, or commit the file first                    exit 1
$ py -X utf8 docs/review/gen_gpu_evidence.py --manifests cache/w8d_gpu --out docs/review/w8_gpu_evidence.md > docs/review/w8_gpu_evidence.md
--out docs/review/w8_gpu_evidence.md refuses because stdout is that very file: the shell already
truncated it, so nothing can be written that a refusal has not already destroyed.  Drop the '>' or
drop '--out.'                                                                                           exit 1
$ py -X utf8 docs/review/gen_gpu_evidence.py --manifests cache/w8d_gpu > cache/w8d_again.md
$ cmp cache/w8d_again.md docs/review/w8_gpu_evidence.md                                                 identical bytes
```

The fourth invocation is the one that was earned: it is the old failure mode, run on purpose, and the
file it destroyed is the reason the writer no longer writes through stdout - the empty
`docs/review/w8_gpu_evidence.md` it left behind is what the first invocation above rebuilt, byte for
byte the same as the redirect render of the same manifests.  An untracked target is rewritten with a
note rather than refused, because the only way to produce the artifact is to write it; a target with
uncommitted changes to *tracked* content is refused, because that is somebody else's work in progress.
Section 10 of the generated document still quotes the round-6 commands, and `cmp` against
`docs/review/w6_gpu_evidence.md` is still clean after every edit this round made to the generator:

```
$ py -X utf8 docs/review/gen_gpu_evidence.py --manifests cache/w7_gpu > cache/w8_render_r6b.md
$ cmp cache/w8_render_r6b.md docs/review/w6_gpu_evidence.md                                             identical
```

`docs/review/w8_gpu_evidence.md` is the tracked round-7 rendering, and it is the first version of this
document that carries two new subsections: section 4.1 prints every archive compare that shifted a
pixel with its box, its fill and whether the file itself changed, and section 4.2 prints what the
material panel had to wait for before it was photographed (both are empty-by-design in the round-6
document, which is why they are conditional rather than unconditional - the generator refuses to render
a set whose manifests carry some of the new fields and not others, so a document cannot be half-new and
half-inferred).

## 5. Is a re-record safe now?  No.

See `docs/review/w8_baseline_rerecord.md` for the precondition list and the moment it becomes safe.
Short version: the two pending ids are the two frames whose pixels *do* describe the UI geometry
that `dev3`/`dev6` are changing, and round 7's rule is that `tools/pixel_baseline/` gets no write.
Nothing in this round wrote to it, which section 7 of this document proves from the manifests.

## 6. What the channel was blind to, and the six things this round gave it

The acceptance brief asks for more than a green line: it asks the lane to be *about something*.
Seventeen desktop sittings of the merged trunk were run for this answer - one alone, then four each in
`cache/w8_gpu`, `cache/w8b_gpu`, `cache/w8c_gpu` and `cache/w8d_gpu` - plus two isolated step-9 probes,
and the four round-6 sittings of `cache/w7_gpu` that the same read-only commands re-measure.  They
turned up five separate blindnesses, and the sixth is the one this round had to go looking for.  Each
entry below is a defect, the field or check that closes it, and the sitting that proves it.  Nothing here
changed an exit code: `EXIT_OK 0`, `EXIT_USAGE 2`, `EXIT_NO_ENVIRONMENT 3`, `EXIT_NO_ASSET 4`,
`EXIT_BUDGET 5`, `EXIT_CAPTURE_FAILED 6`, `EXIT_BASELINE_DRIFT 7` are the same numbers and the same
meanings as in round 6, and the new checks were added inside the groups that already existed.

**6.1  a pending measurement was counted as a comparison, and four healthy tiers went red on it.**
The first run of the new coverage check failed all four tiers of `cache/w8b_gpu`:

```
[RED] 90 the pixel lane states which ids it can fail on :: 3 ids can fail against the reference
  ['01_empty_viewport', '02_viewport_after_load', '09_material_editor'], 2 are photographed and
  measured against nothing [...], 2 reproduce themselves only [...], 0 grade a geometry claim,
  0 popup frames are in the reference set, ids compared outside the declared subset
  ['02_hierarchy_outliner', '03_selection_single_viewport']
```

There is no contradiction in the sentence, only in the predicate behind it: `pixel_baseline.results`
holds an entry for every id the lane photographs, and the two pending ids are in it with the outcome
`pending re-record`, so a test of "which ids did I compare that the declared subset does not name"
was really testing "which ids are pending".  The fix restricts that question to outcomes that *are*
comparisons (`ok`, `drift`, `error`) and says the rest in words instead of failing on them
(`cef41b0`).  The same check on the same build is now green and reads, verbatim from
`cache/w8d_gpu/A`:

```
3 ids can fail against the reference [...], 2 are photographed and measured against nothing [...],
2 reproduce themselves only [...], so 5 ids in total have a pixel ceiling that can fail this run
['01_empty_viewport', '02_hierarchy_outliner', '02_viewport_after_load',
 '03_selection_single_viewport', '09_material_editor'] and 0 crossed it now []; 0 grade a geometry
claim, 0 popup frames are in the reference set
```

The added `gradable_ids` / `over_ceiling_now` fields are the point: the lane states which ids it can
fail on, which of them it failed just now, and - unchanged from round 6 - that the number is *five*,
not three, because the pending ids are still measured against their own re-grab pair.

**6.2  a drift said "the picture moved" and not where.**  Both round-7 drifts - the tier D
`09_material_editor` drift of section 3 and the long-standing `01_empty_viewport` wobble - arrived as
three scalars (`mean_abs`, `shift_ratio`, `max_abs`) and a filename.  `compare_images` now returns a
`region` (bounding box, pixel count, and the fraction of that box the change fills) on *both* of its
paths, and `record_baseline` compares now records `shot_sha256` / `reference_sha256` / `bytes_equal`
next to the delta.  The two facts are different, and the manifest can finally tell them apart: in the
final set, `01_empty_viewport` reports `mean_abs 0.0 / shift 0.0 / max 0` *and* `bytes_equal: false`
in three of four tiers, because the HUD frame-time row changed bytes inside the rectangle the mask
excludes.  A digest equality test would have failed a picture the ceilings call identical; a pixel
delta alone would have hidden the blank thumbnail.  The numbers for the tier B wobble, which is the
only sitting that had the region field when it drifted:

```
90 pixel baseline 01_empty_viewport  FAIL  mean_abs 0.0056 of 0.5, shifted 0.01990% of 0.200%,
  worst channel 50, 2767374 px, numpy full, moved region [2020, 53, 2217, 93]: 551 px filling
  6.8% of a 197x41 box, bytes_equal False
```

Those five numbers are exactly the wobble of round 5 (`0.0056 / 0.019900 % / 50`), now localised: the
box is the HUD card's `Hardware` row, one line under the masked frame-time row, and the archive holds
that text at `(0,179,125)` where the wobble runs hold it at `(0,229,160)`.  It is a repaint of accent
text, not a moved widget, and it is *not* a cold frame: the five sittings that wobbled ran their first
warm frame at 50.18, 56.49, 70.47, 80.12 and 81.73 ms while the seven that sat at `0.0` ran at 55.20,
55.72, 59.80, 66.30, 75.06, 84.21 and 102.14 ms - overlapping ranges, so nothing in the manifest
explains it.  `01_empty_viewport` is a graded id, so this round learned what freezing a frame whose
content arrives asynchronously actually costs; see section 2.1 of
`docs/review/w8_baseline_rerecord.md`.

**6.3  the lane could photograph a panel before its worker had painted it.**  Tier D of
`cache/w8c_gpu` drifted `09_material_editor` by `0.1239 / 0.252000 % / 85` - the first nonzero
material compare in sixteen sittings - and the cache-only differ (`cache/w8_pngdiff.py`, reads two
PNGs with zlib, writes nothing) located it at `x 289..330, y 338..379`, `1 764 px`, 100 % of a
`42x42` box, which is the normal-map thumbnail chip.  The crop (`cache/w8_pngcrop.py`) shows the chip
*blank white in both frames of that sitting*, while `materials.maps.normal_map` in the same manifest
reads `ok: true` with the stored path and no editor error.  That is the product's asynchronous
`QThreadPool` decode (`_request_thumb` / `_on_thumb_ready` in `atreeviewer/ui/material_editor.py`)
losing a race with the grab, and until this round the lane could not tell that from a repaint.  Step 09
now gives the worker its window before the photograph and records what it spent, as `THUMB_WAIT_MS =
FRAME_WAIT_MS` (1 500 ms, the ceiling the step already uses for the model) and `materials.thumbs`:

```
$ py -X utf8 - <<'EOF'   # the record of the four final sittings
cache/w8d_gpu/A  waited_ms 0.0  blank_before_wait []  blank_after_wait []  both chips 64x64
cache/w8d_gpu/B  waited_ms 0.0  blank_before_wait []  blank_after_wait []  both chips 64x64
cache/w8d_gpu/C  waited_ms 0.0  blank_before_wait []  blank_after_wait []  both chips 64x64
cache/w8d_gpu/D  waited_ms 0.0  blank_before_wait []  blank_after_wait []  both chips 64x64
EOF
```

The wait cost nothing where the decode had already landed, and it is the first version of this gate
that can distinguish "the thumbnail is blank" from "the thumbnail is blank and the tool waited 1 500 ms
for it" - which is the difference between a product bug and a harness race.  The blank chip did not
reproduce in the five desktop sittings that followed it, so the honest claim is *attributable*, not
*fixed*.

**6.4  a popup refusal could not be told from a popup bug.**  `open_menu` retries, and round 6 could
only print the retry count.  Each step-04 read now carries an `activation` block - the OS foreground
window and its title before the read, the app's own winId, and the same pair after one
`ask_foreground()` - which turns "the desktop refused" into a measurement.  Across the twelve sittings
of `cache/w8b_gpu`, `cache/w8c_gpu` and `cache/w8d_gpu` that is 48 menu reads: 27 already had the
foreground, and 21 did not.  Of those 21, **15 belonged to this very process** (the title was
`ATreeViewer`, i.e. the main window was foreground and only the popup was not - a Qt detail, not a
desktop fight), and **6 were foreign**: four reads saw a browser tab (`BMBrain and 81 more pages -
Personal - Microsoft ...`, stored escaped because the repository is ASCII-only) and two saw an IME
candidate window.  Every one of the 21 recovered after exactly one ask, and the not-ours count per set
falls with the machine settling down: 11 (`w8b`) / 6 (`w8c`) / 4 (`w8d`).  What this buys is the tier A
failure of `cache/w8_gpu`: `hidden when grabbed: ['File'], popup attempts {'File': 3, ...}` with *no*
attribution, versus `hidden when grabbed: []` in all twelve attributed sittings.  A future red on that
check can be read as either the product or the desktop from the manifest, which is the most this round
can honestly do about a race it does not own.

**6.5  the geometry the UI tier argues about was not measured by anything at all.**  Four new checks,
in the `00` theme group, need no archive and no baseline write - they ink the shipped glyph factory
and count pixels.  Recorded in `cache/w8d_gpu/A`, re-wrapped here and with two elisions - each glyph
cell also prints `1 colour(s)`, and the eye and fold lines end with the `docs/CONTRACT.md` ruling they
come from (10.44 and 10.47).  `docs/review/w8_gpu_evidence.md` section 8.1 carries the untrimmed text:

```
00 the eye's two states are two shapes, not one fill      open 'ink 51, box 15x11 at 1,4' closed
   'ink 24, box 15x4 at 1,9': weight above its seam 10/0 (any alpha 29/2), centre 3x3 4/3   PASS
00 an eye leaves the row its name needs                   open inks 15 of a 18 wide zone, closed
   inks 15 of 18                                          PASS
00 the two fold states are one glyph turned a quarter      right 'ink 51, box 9x11 at 5,4' vs down
   'ink 51, box 11x9 at 4,5'                              PASS
00 the glyph factory inks theme colours and nothing else   4 glyphs painted, colours seen
   ['#000000', '#00e5a0'], anything off-theme {}           PASS
```

These are the invariants of the eye and the fold mark - the two things `TestHierarchyOutline` fails on
and the two things `02_hierarchy_outliner` photographs without grading.  They also record the icon
sizes that `TestThemedIcons` disputes as *measurements* rather than requirements, which is why
`pixel_baseline.regrab` and the new `glyphs` block are information, and the ceiling for a claimed
24 px pixmap is still `dev3`'s and `dev6`'s call in `tests/test_ui_docks.py`.  The check count moves
123 -> 128, all five additions named in the artifact rather than hidden in a total: the four above plus
the coverage line of 6.1.  `docs/review/gen_gpu_evidence.py` now prints that difference as added /
removed / moved instead of asserting a frozen count, and it *refuses* to render a set whose manifests
carry some of the new fields and not others, so a document cannot be half-new and half-inferred.

**6.6  a run that never reached the budget could still report a green manifest.**  The exit-code
contract was written from the full-run path, and the isolated probe exposed the gap: `--only 09` (the
first probe, `cache/w8d_only09`) skipped step 09 with "the controller reports no materials" because
step 02 is what loads the material editor, yet the manifest reported no error for a run that produced
no sign-off pair.  The manifest field and the process exit code are now the same decision, and both
isolated runs agree with the shell:

```
$ py -X utf8 tools/visual_acceptance.py --asset <D> --only 09 --desktop-signoff --budget 120 --out cache/w8d_only09    -> exit 6
   manifest: exit_code 6, ok false, 1 red: "90 the desktop sign-off lane measured a re-grab pair ::
             this run measured no re-grab pair, so the desktop ceiling was not exercised"
$ py -X utf8 tools/visual_acceptance.py --asset <D> --only 02,09 --desktop-signoff --budget 120 --out cache/w8d_only09b -> exit 6
   manifest: exit_code 6, ok false, red: "90 pixel baseline 09_material_editor :: size 828x1174 vs 565x1239"
```

The second line is worth as much as the first: a narrowed run changes the window geometry, so its
pixels are not comparable to the archive, and the lane says so instead of grading it.  That is why the
re-record checklist in `docs/review/w8_baseline_rerecord.md` is written against full four-tier sittings
only.

**6.7  the final set, and what the population looks like with the new fields in it.**  Four tiers, one
command shape, everything above measured on it (`cache/w8d_gpu`, the round's last word):

| sitting | exit | checks | failed | errors | shots | re-grab pairs | sign-off over ceiling | wall |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `cache/w8d_gpu/A` | 0 | 128 | 0 | 0 | 66/0/0 | 2 | [] | 52.17 s |
| `cache/w8d_gpu/B` | 0 | 128 | 0 | 0 | 66/0/0 | 2 | [] | 52.94 s |
| `cache/w8d_gpu/C` | 0 | 128 | 0 | 0 | 66/0/0 | 2 | [] | 47.53 s |
| `cache/w8d_gpu/D` | 0 | 128 | 0 | 0 | 66/0/0 | 2 | [] | 51.76 s |

The population of the five desktop sets this round and last one ran through (`w7_gpu`, `w8_gpu`,
`w8b_gpu`, `w8c_gpu`, `w8d_gpu`) is the calibration row the checklist needs, and it is re-derivable:

```
$ py -X utf8 docs/review/gen_gpu_evidence.py --stats cache/w7_gpu cache/w8_gpu cache/w8b_gpu cache/w8c_gpu cache/w8d_gpu
re-grab pairs (desktop sign-off lane): 40 pairs, 0 above zero at all
   byte-identical file pairs: 40 of 40
archive compares (subset ids): 60 pairs, 6 above zero at all
   worst mean_abs  0.123900  (cache/w8c_gpu/D 09_material_editor)
   nonzero cache/w8c_gpu/D 09_material_editor         mean_abs 0.123900 shift 0.252000% max 85
   nonzero cache/w8b_gpu/A 01_empty_viewport          mean_abs 0.005600 shift 0.019900% max 50
   nonzero cache/w8b_gpu/B 01_empty_viewport          mean_abs 0.005600 shift 0.019900% max 50
   nonzero cache/w8c_gpu/A 01_empty_viewport          mean_abs 0.005600 shift 0.019900% max 50
   nonzero cache/w8c_gpu/D 01_empty_viewport          mean_abs 0.005600 shift 0.019900% max 50
   nonzero cache/w8d_gpu/B 01_empty_viewport          mean_abs 0.005600 shift 0.019900% max 50
```

Forty re-grab pairs at exactly zero, and 54 of 60 archive compares at exactly zero: the ceiling is not
the problem, the *coverage* is, which is what section 5 says and what the 6.1 line now prints instead of
leaving to the reader.

## 7. The archive was not written, in five independent ways

```
$ git status --porcelain tools/pixel_baseline/ | wc -l
0
$ git log --oneline 4082ce3..HEAD -- tools/pixel_baseline/ | wc -l
0
$ git diff --name-only 4082ce3..HEAD | grep -c pixel_baseline
0
$ git diff --name-only 4082ce3..HEAD
docs/review/gen_gpu_evidence.py
docs/review/w8_baseline_rerecord.md
docs/review/w8_gpu_evidence.md
docs/review/w8_signoff.md
tools/visual_acceptance.py
```

The fourth is the strongest: the branch touches five files, all of them in the ownership this round was
given, and `tools/pixel_baseline/` is not one of them - so no `--update-baseline` was ever committed from
this branch.  The fifth is from the manifests themselves, and it is now one command rather than a table
somebody typed: every desktop sitting hashed the directory before its first shot and after its last, and
`--archives` compares those two digests against the directory as it stands, exiting non-zero on any
disagreement.

```
$ py -X utf8 docs/review/gen_gpu_evidence.py --archives cache/w7_gpu cache/w8_gpu cache/w8b_gpu cache/w8c_gpu cache/w8d_gpu
tools/pixel_baseline on disk: 01_empty_viewport=ac771b717d86 02_viewport_after_load=1a14b385ebe4
  02_hierarchy_outliner=e83298ff7e71 03_selection_single_viewport=525cb090371b 09_material_editor=0f531eec0321
   w7_gpu/A         before==after yes, disk yes, untouched True
   ... (twenty sittings, all four columns identical) ...
   w8d_gpu/D        before==after yes, disk yes, untouched True
20 sittings checked against 5 archive files
RESULT archive untouched in every sitting                                                       exit 0
```

Two controls, both on a throwaway copy of a manifest under `cache/`, both removed afterwards: mangling
one `archive_before` digest prints `MISMATCH w8_arch_bad/D: 01_empty_viewport.png changed during the
sitting (000000000000 -> ac771b717d86)` plus the disk line and exits 1; planting a *consistent* wrong
pair (before == after, neither on disk) prints only `was ffffffffffff in that sitting and is 0f531eec0321
now` and exits 1.  The check therefore distinguishes a sitting that rewrote a file from a document that
describes a different archive than the tree has, which are the two ways a "no new baseline" promise can
be false.

| file | sha256 (12) |
| --- | --- |
| `01_empty_viewport.png` | `ac771b717d86` |
| `02_viewport_after_load.png` | `1a14b385ebe4` |
| `02_hierarchy_outliner.png` | `e83298ff7e71` |
| `03_selection_single_viewport.png` | `525cb090371b` |
| `09_material_editor.png` | `0f531eec0321` |

Both tables are re-derivable: section 9 of `docs/review/w8_gpu_evidence.md` re-hashes all five PNGs in
whichever checkout renders it against the `archive_before` / `archive_after` pair of each sitting, and
exits non-zero on any mismatch, so the document cannot be rendered from a tree whose archive moved.
