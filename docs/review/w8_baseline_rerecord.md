# Round 7 / S7-Q2 - is a pixel-baseline re-record safe right now?  No, and here is the gate

The brief for this round was a judgement plus an executable list, not an opinion: *judge whether
re-recording the pixel baselines is safe now, and if it is not, write down the conditions under which it
becomes safe.*  The answer is **not safe**, and the reason is not the one the round-6 close-out gave.
`docs/review/w7_leader_findings.md` section 5 said a re-record is unsafe "because the UI-tier failures
make it so", which is true but shallow: 17 red assertions are not what would corrupt a re-cut.  What
would corrupt it is that the frames would be frozen *while the widgets that paint them are being edited
by two other members of this team*, and that the tool doing the freezing cannot yet tell a re-record of
a correct build from a re-record of a build whose eye glyph has no pupil.  Sections 2 and 3 are the
evidence for that, and section 4 is the checklist a re-record has to pass first, one command per row.

Nothing in this round wrote to `tools/pixel_baseline/`.  Section 6 proves it five ways, and section 2.1
adds the measured reason the freeze needs waiting for.

## 1. The state of the archive, and what "pending" actually means here

| id | state | graded against | what it can fail |
| --- | --- | --- | --- |
| `01_empty_viewport` | in `BASELINE_SUBSET` | the archive PNG (`b6e513b`, 2026-12-12) | a moved picture, up to `mean_abs` 0.5 / 0.200 % |
| `02_viewport_after_load` | in `BASELINE_SUBSET` | the archive PNG (`0b2dc9c`, 2026-12-12) | same |
| `09_material_editor` | in `BASELINE_SUBSET` | the archive PNG (`0b2dc9c`, 2026-12-12) | same |
| `02_hierarchy_outliner` | in `BASELINE_PENDING_RERECORD` | nothing (measured, not compared) | the row proof of step 02, not pixels |
| `03_selection_single_viewport` | in `BASELINE_PENDING_RERECORD` | nothing (measured, not compared) | the geometry share and the item agreement of step 03, not pixels |

`BASELINE_SUBSET` is `tools/visual_acceptance.py:336`, the pending table its `:473`, and the archive
belongs to one asset by name: `BASELINE_ARCHIVE_ASSET = "Tree_Yoshino_Cherry_01_D"` (`:370`).  A
re-record therefore means *re-cut those two PNGs from tier D and move both ids into the subset in the
same commit*, which is the recipe `docs/review/w5_baseline.md` section 8 left and this round keeps.

## 2. Why the pictures are not the thing at risk

The two pending ids are pending because their archives photograph a bake this build cannot reproduce -
row identity text that reads `#121, #248, #249, #260` where the same rows now read `#59, #206, #207,
#244`, and a node silhouette tessellated at a different representation set.  That is an *old* mismatch,
bracketed and explained, and the deltas it produces are stable: 0.749 / 0.613 / 0.432 / 0.308
`mean_abs` across A/B/C/D in round 6 and the same four numbers to four decimals in this round's first
batch (`docs/review/w8_signoff.md` section 2).  Re-cutting those two frames would remove a stale
comparison.  It would not grade a single one of the 17 open failures, and that is the trap: a re-record
feels like closing a debt, and it would instead make the debt invisible.

Because the frames are byte-comparable to their pre-regression archives (`docs/review/w8_signoff.md`
section 3: zero commits touched `tools/pixel_baseline/` in `2e39fa7..4082ce3`, and the three subset ids
sit at `0.0 / 0.000000 / 0`), the 17 failures are not changes in the pictures.  They are mismatches
between a number a widget *reports* and the ink it *draws*, plus properties of surfaces the five archived
frames do not contain at all.  If both pending ids were re-cut today, the lane would gain two graded
frames, still grade zero geometry claims, and print a greener `90 pixel baseline compared` line over the
same 17 red assertions.  A gate that gets greener without getting stronger is the wrong direction.

### 2.1 The three graded ids are not as frozen as that sentence sounds

Twenty desktop sittings across five sets (`cache/w7_gpu`, `cache/w8_gpu`, `cache/w8b_gpu`,
`cache/w8c_gpu`, `cache/w8d_gpu`) put 60 archive compares and 40 re-grab pairs on the record.  Six of
the compares were nonzero and none of the pairs were, and the six are two different kinds of event, both
of which the lane could count and neither of which it could locate until this round:

| id | nonzero compares | what moved | why |
| --- | --- | --- | --- |
| `01_empty_viewport` | 5 of 20 sittings across the five sets of this round, and 7 of the 78 compares of the older population (`gen_gpu_evidence.py --stats`) | 551 px in `[2020, 53, 2217, 93]`, 6.8 % of its box, worst channel 50, ~4 px in each of 41 rows - measured in the one of the five that recorded a box (`cache/w8d_gpu/B`), because the field is new; the identical `0.0056 / 0.019900 % / 50` of the other four says the same region moved | the accent text of the HUD card's `Hardware` row, one line under the masked frame-time row: the archive holds it at `(0,179,125)`, the wobble runs hold it at `(0,229,160)`.  Not a moved widget and not a cold frame either: of the 44 tier sittings, 12 wobbled, and the 7 of them that recorded a frame time ran their first warm frame at 49.42-81.73 ms and 0.350-1.033 ms of GPU while the quiet sittings ran 45.82-102.14 ms and 0.314-0.696 ms - overlapping on both axes, so nothing in the manifest explains it |
| `09_material_editor` | 1 of 20 (w8c D) | 1 764 px, 100 % of its 42x42 box `[289, 338, 330, 379]`, worst channel 85 - so the whole chip, not a border | the normal-map thumbnail did not paint: the chip is blank white in *both* frames of that sitting (`48_09_material_editor`, `49_09_materials_window`), while the same manifest's `materials.maps.normal_map` reads `ok: true` with the stored path and no editor error |

Both are the same underlying fact, and it is the fact that decides this document's judgement: **a frame
this lane freezes can contain content that arrives on a worker or depends on a HUD state, and the
archive does not know which variant it caught.**  `09_material_editor` is in `BASELINE_SUBSET` today, so
the team has already frozen one such frame; the round-7 fix (`THUMB_WAIT_MS`, and the wait recorded as
`materials.thumbs` in every manifest) makes the *material* frame a picture of a settled state, and the
four sittings of `cache/w8d_gpu` are the first evidence of what "settled" costs: `waited_ms 0.0` with
both chips at `64x64` in all four, and `09_material_editor` `bytes_equal: true` against the archive in
all four.  Those four are the only sittings that can say so - the file digest went into the tool after
`cache/w8c_gpu` was recorded, so the sixteen earlier compares have `mean_abs` and no `bytes_equal`, and
the honest statement about them is that 19 of the 20 reproduce that frame to the *pixel ceiling* and the
one that does not is the blank chip above.  The wait has not been *observed* rescuing a frame, because
the frame it would have rescued has not come back; what it buys is that the next occurrence is
attributable from the manifest.  `01_empty_viewport` and `02_viewport_after_load` are `bytes_equal: false`
in every one of those four sittings including the ones at `mean_abs 0.0`, which is the same distinction
in the other direction: those two frames carry the HUD frame-time row, the mask sets it aside, and a
digest test would fail a stable picture.  So the honest statement about a re-record is not "the pictures
are stable and the claims are not".  It is: *the pictures are stable enough to compare, and not stable
enough to freeze without first proving which state each frame is a photograph of.*  That is what rows 7
and 8 of the checklist below now require, and it is why the checklist grew a row rather than staying at
nine.


## 3. What the two pending frames *would* freeze, measured this round

The outliner frame is the one that shows the eye, the fold marks and the row-width squeeze; the selection
frame is the one that shows the drawn node and the material/HUD chrome.  These are exactly the surfaces
`dev3` and `dev6` are editing, and this round measured what the drawing currently does:

```
00 the eye's two states are two shapes, not one fill  PASS
  open 'ink 51, box 15x11 at 1,4' closed 'ink 24, box 15x4 at 1,9': weight above its seam 10/0 solid
  (29/2 at any alpha), centre 3x3 4/3
00 the two fold states are one glyph turned a quarter  PASS
  right 'ink 51, box 9x11 at 5,4' vs down 'ink 51, box 11x9 at 4,5'
00 an eye leaves the row its name needs               PASS  open inks 15 of an 18 wide zone
00 the glyph factory inks theme colours and nothing else  PASS  colours seen ['#000000', '#00e5a0']
```

Those four are green *now*, and they are green for a reason that matters for this judgement: they are
invariants (a closed eye carries no solid weight above its seam; the two fold states are one triangle
turned a quarter), so they hold across the geometry wave - which is precisely why they are not what a
re-record should be used to freeze.  The things that *are* in motion are the claimed sizes, and this
round records them without asserting them:

| probe | the factory reports | the ink measures | open failure it belongs to |
| --- | --- | --- | --- |
| titlebar `close` asked 14 | 24x24 at dpr 1.68 | 102 px, box 20x18 at 2,4 | `TestThemedIcons` (dock close reports 102 where the drawn glyph is 36) |
| titlebar `float` asked 12 | 21x21 at dpr 1.75 | centre 3x3 ink 0 | `TestThemedIcons` (an unarmed dock keeps the platform glyph) |
| combo `arrow` asked 12 | 21x21 at dpr 1.75 | inks three colours off-theme (`#00e49f`, `#00e59f`, `#00e6a1`) | `TestThemedIcons` (the arrow spans its whole strip) |

Re-cutting `02_hierarchy_outliner` over a build where a reported 24 px pixmap inks a 20x18 cross and an
unarmed float glyph inks nothing in its centre would freeze a picture that the team is actively arguing
about.  Whose number is right - the tests' 9-pixel pupil, the drawn 7, the reported 102 - is `dev3` and
`dev6`'s call to make in `tests/test_ui_docks.py`; this lane records the measurements so the next round
can see whether a fix moved the ink or only the report.  That asymmetry is why the freeze has to wait for
the argument, not for the archive.

## 4. The executable precondition checklist

Every row is a command from the repository root of the tree that is about to be re-recorded, plus the
answer it has to give.  A re-record is safe exactly when all ten rows pass on the *same* sha, in one
sitting, and the write is a single commit.  Rows 1-8 are gates; 9 is the write; 10 is the proof after it.

| # | precondition | command | must print |
| --- | --- | --- | --- |
| 1 | the UI tier is green, and the run *completed* | `py tests/selftest.py --quiet --budget 150 --suite ui_docks` | `0 fail`, and a `TOTAL` line whose pass count is the full suite count (not the truncated 4-suite headline of finding A2) |
| 2 | the delivered tier is green with the same build | `py tests/selftest.py --quiet --budget 150` | `0 fail`, `budget.exceeded` false; the per-suite table and the headline agree |
| 3 | the 17 named classes are gone, not re-pinned | `py tests/selftest.py --quiet --budget 150 --suite ui_docks --verbose` (or read the log) | no FAIL in `TestThemedIcons`, `TestHierarchyOutline`, `TestMenuCheckBoxInset`, `TestMaterialEditorGrid`, `TestHudControlAlignment`, `TestEmptyViewportResize` |
| 4 | no UI edit lands between that green and the write | `git log --oneline <green-sha>..HEAD -- atreeviewer/ui/` | empty.  Any row here means rows 1-3 describe a different build than the pictures would |
| 5 | the shipped copy has not moved | `py tools/_rename.py --gate` | exit 0 and `fingerprint 2a5bbe44ca8133ce`; a re-record under a new outward fingerprint freezes pictures of a UI whose text also changed |
| 6 | the lane can grade the geometry it is about to freeze | `py -X utf8 tools/visual_acceptance.py --asset ../../assets/yoshino_cherry_01/Tree_Yoshino_Cherry_01_D.atree --desktop-signoff --budget 180 --out cache/wX_gate` | the four `00` glyph checks green *and* `90 the pixel lane states which ids it can fail on` green, with `geometry_claims_graded` still 0 read as "the claims are graded elsewhere, on purpose" |
| 7 | the two frames reproduce themselves before being frozen | same manifest, `pixel_baseline.regrab` | `mean_abs 0.0` and `shifted 0.0` on both ids, `0 over ceiling`, and `bytes_equal` yes - an unstable frame must not become a requirement |
| 8 | and no frame photographs content that was still arriving | same manifest: `materials.thumbs`, plus `pixel_baseline.shots[].region` of every compare | `blank_after_wait: []` and `waited_ms` printed, and no compare whose `region.fill` is above 0.5.  Row 7 cannot catch this class: the round-7 blank thumbnail was blank in *both* grabs of its sitting, so a pair passes a frame whose content never arrived.  Only the box and the chip record separate "reproduced" from "settled" |
| 9 | the write, narrowed to the two ids | `py -X utf8 tools/visual_acceptance.py --asset ../../assets/yoshino_cherry_01/Tree_Yoshino_Cherry_01_D.atree --update-baseline --baseline-subset 02_hierarchy_outliner,03_selection_single_viewport --desktop-signoff --budget 240 --out cache/wX_rerecord` | exit 0, and `git status --porcelain tools/pixel_baseline/` lists exactly those two PNGs as modified - not five.  `--baseline-subset` is what keeps the three already-compared archives out of the write |
| 10 | the same commit moves the tables, and the tool agrees | `py -X utf8 docs/review/gen_gpu_evidence.py --manifests cache/wX_rerecord` | renders with five ids in section 4 and *no* section 8 rows; `BASELINE_SUBSET`/`SUBSET_IDS` in `tools/visual_acceptance.py:336` and `docs/review/gen_gpu_evidence.py` both name five ids, both `BASELINE_PENDING_RERECORD` rows deleted, and `90 a pending re-record shot is still taken, reasoned and measured` is no longer emitted because the table is empty |

Row 10 is a real coupling, not a courtesy: the generator compares each manifest's recorded subset against
its own `SUBSET_IDS` and exits non-zero on a difference ("`BASELINE_SUBSET is %r, this document
describes %r`").  A re-record that edits `tools/visual_acceptance.py` without editing
`docs/review/gen_gpu_evidence.py` does not silently pass - it refuses to render.  That is the property
this wave wanted from its gates, and it is the reason the checklist can be executed rather than admired.

## 5. The moment it becomes safe, named

A re-record is safe at the first sha on `main` where rows 1-8 pass together, and the honest expectation
is that this is *after* the round-7 UI fixes merge, not during them.  Three things have to land first:

1. **The 17 UI failures are fixed and green in a completed run** (rows 1-3).  Until then the frames
   would freeze a build whose own acceptance suite disagrees with it.
2. **No further `atreeviewer/ui/` commit is queued for that window** (row 4).  `dev3`'s provenance work
   and `dev6`'s refusal-surface work are merged for round 6, but the failing classes live in
   `atreeviewer/ui/icons.py`, `hierarchy_outline.py`, `material_editor.py`, `status_overlay.py` and
   `theme.py`, and the fixes will touch them.  A re-record is a freeze, so it belongs after the last
   edit, not between two of them.
3. **`dev/8-w7` merges** (its budget section restated to the measured range, per
   `docs/review/w7_leader_findings.md` section 4), because `docs/CONTRACT.md` is the document that says
   which geometry claims are requirements, and re-cutting pictures against a contract that is still
   arguing its own numbers makes the pictures the authority by accident.

When those three hold, the re-record is one commit: `--update-baseline` narrowed to the two ids, both
rows deleted from `BASELINE_PENDING_RERECORD`, both ids added to `BASELINE_SUBSET`, `SUBSET_IDS` in the
generator updated, and `docs/review/w8_gpu_evidence.md`'s section 8 replaced by a section-4 row.  It is
done **once**: a second write of the same id means the build is not stable enough to be a requirement,
and the correct response is to un-freeze it and say why, which is what
`BASELINE_PENDING_RERECORD`'s own comment asks ("moving an id out of here is a re-record and nothing
else, and the row is deleted in the same edit that cuts the new picture").

## 6. What this round did instead, and the proof it wrote nothing

This round kept both ids pending, added the checks that grade geometry properties without an archive
(section 3 above), put the lane's own coverage into the artifact
(`pixel_baseline.sensitivity`), and recorded the claimed-vs-drawn icon sizes as measurements.  Three
independent proofs that no baseline was written:

```
$ git status --porcelain tools/pixel_baseline/ | wc -l
0
$ git log --oneline 4082ce3..dev/7-w8 -- tools/pixel_baseline/ | wc -l
0
$ git diff --name-only 4082ce3..dev/7-w8 | grep -c pixel_baseline
0
```

and the fourth is `docs/review/w8_gpu_evidence.md` section 9, which re-hashes all five PNGs in this
checkout against the `gpu_gate.archive_before` / `archive_after` digest pair each sitting recorded, and
exits non-zero on any mismatch - so the table exists only because four sittings, five files and one
directory agreed.  The fifth is the same property as one command, run over every desktop sitting of the
five sets rather than one, and tested against two planted lies:

```
$ py -X utf8 docs/review/gen_gpu_evidence.py --archives cache/w7_gpu cache/w8_gpu cache/w8b_gpu cache/w8c_gpu cache/w8d_gpu
20 sittings checked against 5 archive files
RESULT archive untouched in every sitting                                                                exit 0
```

| file | sha256 (12) before this round's sittings | sha256 (12) after them |
| --- | --- | --- |
| `01_empty_viewport.png` | `ac771b717d86` | `ac771b717d86` |
| `02_viewport_after_load.png` | `1a14b385ebe4` | `1a14b385ebe4` |
| `02_hierarchy_outliner.png` | `e83298ff7e71` | `e83298ff7e71` |
| `03_selection_single_viewport.png` | `525cb090371b` | `525cb090371b` |
| `09_material_editor.png` | `0f531eec0321` | `0f531eec0321` |

Still owed by the round that does re-record: the same ten rows run on its own sha, a one-line note in
`docs/review/` naming the commit that froze them, and a re-render of the evidence document so section 8
becomes empty by construction rather than by omission.
