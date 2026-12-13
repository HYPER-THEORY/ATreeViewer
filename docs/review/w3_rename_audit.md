# W3 rename audit - did the part/cluster retirement actually land

Reviewer: reviewer1. Round 4 / S2-R1, goals 2 and 3.
Baseline reviewed: `main` HEAD `33abbc1` ("Merge dev/2-rename: retire the part and
cluster vocabulary"), with `db99be8` (docs(review) regeneration) already inside it.
I changed nothing except adding files under `docs/review/`. `docs/NAMING.md`,
`docs/FORMAT.md`, `docs/CONTRACT.md`, product code and tests were only read. No commit,
no push, no pytest.

## 0. Verdict in three lines

* The rename **landed in the product**: there is no live identifier, dtype field, JSON
  key, CLI token or WGSL field in `atreeviewer/` that still spells the retired nouns. The
  15 remaining hits in product files are all explanatory comments about the retired v3
  layout, except one broken comment (section 5, item R2).
* dev2's "nothing actionable remains" is **true with respect to the gate**: `--gate`
  reports 0 actionable hits, exit 0, and `--selfcheck` passes 42 classification cases.
* It is **not true that nothing remains to do**. The gate only answers "does this line
  still use a retired spelling", so it is blind to everything the rename *broke* and to
  the planned renames that never happened. Seven concrete actionables follow, two of which
  are hard runtime failures (section 5) and one of which is a product defect that costs
  two tests today (item R1, section 6).

## 1. Commands I ran, and the one that does not exist

```
py -X utf8 tools/_rename.py --report-only
  _rename.py: error: unrecognized arguments: --report-only
  usage: _rename.py [-h] [--root ROOT] [--only ONLY] [--category CATEGORY]
                    [--all] [--gate] [--pairs] [--selfcheck]
```

`--report-only` is not a flag of this tool; the leader's instruction named a mode that
does not exist. The default invocation *is* the dry-run report, so I substituted
`<no args>`, `--gate`, `--all`, `--pairs` and `--selfcheck`. Also: `cache/w3_rename_report.md`,
which the rename round referenced as the report artifact, is not on disk
(`ls: cannot access 'cache/w3_rename_report.md': No such file or directory`), so there is
no dev2 report to compare against; my classification below is built from the tool output
and from reading the tree.

Gate and self-check, run at HEAD:

```
py -X utf8 tools/_rename.py --gate        -> exit 0
  hits total             2278   in 62 files
  needing an action         0   (0.0 %)
  allowlisted (keep)     2278   (100.0 %)
  lines that change         0
  ...
  gate: no actionable hits remain
py -X utf8 tools/_rename.py --selfcheck    -> exit 0, "selfcheck ok: 42 classification cases"
py -X utf8 tools/_rename.py                -> 2257 hits in 61 files, 0 actionable
py -X utf8 tools/_rename.py --all          -> 2278 hits in 62 files, 0 actionable
```

Two notes on those totals. First, the numbers move between my own runs (2245 -> 2257 ->
2278) because the tool counts `docs/review/**` as `keep:review-record`, and I added three
probe scripts there during this round: the residue total of a tree that contains review
records grows while people write review records. It is not evidence of unfinished work.
Second, the disposition mix at my run is `keep:review-record` 720, `keep:naming-table` 616,
`keep:forensic-report` 174, `keep:upstream-name` 213, `keep:annotated` 142,
`keep:english` 149, `keep:executor-map` 103, `keep:forensic-probe` 77, `keep:byte-authority`
51 - which is the same shape as `docs/NAMING.md` 9.7 but not the same totals (section 7).

Vocabulary greps I ran to check the gate rather than trust it:

```
grep -rniE "part_space|partspace|cluster_index|num_clusters|cluster_id" atreeviewer/  -> 0
grep -rnE "\b(cluster|clusters|part|parts)\b" atreeviewer/ --include=*.py --include=*.wgsl -> 27 lines
   (all English "part of", three local lists named parts in theme/geometry/_deps,
    and one deliberate builder quote at model.py:26)
grep -rnE "cluster|part_index|\bclusters\b" tests/ --include=*.py -> 11 lines, all historical
grep -rniE "part_index|mesh_cluster|voxel_cluster|cluster_index|max_cluster|\bcluster(s)\b|\bpart(s)\b" \
     atreeviewer | tests | tools | docs | README  -> 55 / 92 / 180 / 396 / 853 / 7 lines
```

The last command counts *lines*, the gate counts *hits*, so the 1583 total is not
comparable to 2278; I include it only as an independent area split: product 55, tests 92,
tools 180, `docs/review` 396, other docs 853, README 7. The product number is small and
every line in it is prose about the retired layout - listed in section 5, item R2.

## 2. Classification of the residue, by owner

| area | what is left | is it a problem |
|------|--------------|-----------------|
| product `atreeviewer/` | 15 lines, all comments/docstrings that explain what format 3 used to store (`_fallback.py:29,91,96,194,1209,1700`; `container.py:9,83,869,965`; `model.py:322`; `resource.py:399,423,805`; `facade.py:638`) + `model.py:26` "the builder calls it part space" (NAMING `:1091`/`:1434` allow exactly this one W5 quote, and it is the one there is) | 14 of 15 are correct history. `facade.py:638` is damaged (R2). |
| tests | 11 lines of v3 history in `tests/fixtures/synth_atree.py:16,263,1509`, `test_cli_end_to_end.py:307`, `test_core_format.py:516,664,819,1048,1064`, `test_format_synthetic.py:105`, plus `test_render_voxel.py:2379`'s `naming:keep` pin | prose is fine; the pin's *docstring* was inverted by the rewrite (R4). |
| tools | 180 lines, mostly `tools/_rename.py` (its own map) and the four `keep:forensic-probe` files | two probes now crash (R3); two more print retired labels while still running (R7). |
| docs (tracked, non-review) | 853 lines: `NAMING.md` 521, `FORMAT.md` 180, `CONTRACT.md` 89, `v4_gaplist.md` 141, `order_impact.md` 33 | legitimate: the contract quotes both sides. But `FORMAT.md`'s appendix table is stale for another reason (section 6, class D) and `NAMING.md` has drifted from the code (section 7). |
| docs/review | 720 hits incl. my own regenerated `v4_truth.md` (99) and `gen_v4_truth.py` (227) | exempt by design; but my baseline now uses the pre-rename names and needs a lexical revision (section 8). |
| ignored paths | `worktrees/` is in `.gitignore:4`, so the gate never scans the sibling worktrees; `worktrees/dev4/cache/pre_fix/tests/test_cli_end_to_end.py` still defines `test_a_cluster_question_...` and `test_mesh_indices_and_positions_are_cluster_local` | not a defect, but it means "0 actionable" is a statement about the root worktree only, and those two names must not be quoted as evidence about HEAD. |

## 3. The three judgement calls the leader asked for

**X - `RepresentationId.cluster` -> `.representation_index`: landed, correctly.**
`atreeviewer/core/model.py:112-127` declares `node`, `representation_index`, `kind`,
`label`, `lod_error` and the `is_voxel` property; no `.cluster` access survives anywhere
in `atreeviewer/` (grep in section 1 returns 0 identifier hits). The cost is external and
is real: the two forensic probes that read this dataclass are dead at HEAD (R3), so "the
rename is complete inside the product" and "the rename broke everything downstream of the
product" are both true.

**Y - `SPACE_PART` value `"part"` -> `"local"`: landed, and this is the risky one that paid off.**
`model.py:26-27` now reads `SPACE_LOCAL = "local"` / `SPACE_ASSEMBLY = "assembly"`, and the
draw layer agrees: `render/geometry.py:91-93` defines `DRAW_SPACE_LOCAL = "local"`,
`DRAW_SPACE_ASSEMBLY` and `DRAW_SPACE_LANES = {"local": 0, "assembly": 1}`, with
`normalize_draw_space` refusing anything else (`geometry.py:853-858`) and
`pack_draw_params(space=DRAW_SPACE_LOCAL, ...)` as the default (`geometry.py:870`). I
verified behaviourally rather than by name: `pack_draw_params` rejects
`("part", "Part", "PART", "world", "assembl", "part ", "", None, 0)` with the text "is not
one of assembly, local", and it accepts `" LOCAL "` and `" Assembly "` after folding. The
one side effect is a test whose premise the success removed - the failing residual
`VoxelSpaceRuleTest.test_real_asset_refuses_a_node_outside_the_tree` exists precisely
because no asset row can any longer answer a token outside the lane table (class F in
section 6). Verdict: Y is right and needs no revert; it needs one test rewritten.

**Z - the two tests pinned to the old names: one pin is correct, one pin was vandalised.**

* `tests/test_core_format.py:1833` `self.assertNotIn("part", data, "v4 has no part id to
  report")` - correct as written. It asserts the *absence* of the retired key, which is
  the contract, and it needs no change.
* `tests/test_render_voxel.py:2379` `def test_the_retired_part_token_is_refused(self):  #
  naming:keep` - the method name and body are right and the `naming:keep` marker works,
  but the mechanical docstring pass rewrote its first sentence from "``part`` is not a
  space this layer knows" to **"``local`` is not a space this layer knows"**, which is
  false: `local` is the space this layer knows, and the very next lines prove it by
  asserting `normalize_draw_space(" LOCAL ") == DRAW_SPACE_LOCAL`. Verdict: fix the prose,
  keep the test (R4).

## 4. The structural reason the gate says "nothing remains"

Three blind spots, each demonstrated by an item below:

1. **The gate matches retired spellings only.** A planned rename of a token that is not on
   the retired list - NAMING A42's `rank` -> `lod_index` (R6) - can never be reported as
   unfinished, because unfinished is invisible to a tool that looks for the old words.
2. **It reads text, not types.** Renaming a dataclass field or a private method makes
   callers raise, and no spelling check notices (R1, R3).
3. **Rewriting prose by token substitution can create false statements** in comments and
   docstrings that then read as authority (R2, R4, R5) - and `keep:english` /
   `keep:review-record` / `keep:annotated` exempt exactly those lines from review.

If the team wants a merge like this to be checkable, the cheap addition is: run the
affected entry points (`tools/selftest` tiers are already there) and *grep the tree for
references to symbols that no longer exist*, e.g. `:meth:` targets and attribute reads on
renamed dataclasses. That is a one-file tool, not a philosophy.

## 5. Actionables, newest impact first

**R1 (P0, product defect, rename-introduced) - the degraded CLI path hands rows of the
wrong type to the model helpers.** Reproduced without pytest by driving the seam directly:

```
orig = controller._optional
def hidden(role, _o=orig): return None if role == "resource" else _o(role)
controller._optional = hidden
c = controller.HeadlessController(fallback_reader=True); c.load("cache/selftest/synth/default_lz4.atree")
  controller.py:1289  picked = _coarsest_voxel(reps)
  controller.py:277   return owner(reps)
  model.py:103        return _voxel_end_by_error(rep_ids, least=False)
  model.py:61         if not rep.is_voxel:
  AttributeError: 'dict' object has no attribute 'is_voxel'
```

`controller.representations()` builds dicts (keys `node`, `representation_index`, `kind`,
`label`, `lod_error`, `is_voxel`, `space`, plus `index` at `:1203`), and the fallback
reader hands `representation_rows` (`resource.py:117`-equivalent view) straight into
`model.finest_voxel` / `coarsest_voxel`, which require `RepresentationId`. Blame:
`git log -L 274,280:atreeviewer/cli/controller.py` puts `_coarsest_voxel` in `37862c4`
("feat(cli): the command layer speaks representations..."), which is on the renamed branch.
This is the direct cause of the two `test_static_rules.OwnershipBoundaryTest` errors in the
post-merge run, and it agrees with dev5's own `triage.md` (controller.py:271-288 / 1289 /
1322, "need to normalise the row type first (product side)"). Minimal fix: normalise once
at the seam - build `RepresentationId` objects (or a duck-typed shim with `is_voxel` and
`lod_error`) inside `_coarsest_voxel` / `_finest_voxel` before calling the owner, so the
standalone path and the default path give the same answer.

**R2 (P1, product prose, gate-invisible) - an orphaned comment in the facade.**
`atreeviewer/ui/facade.py:638-651` is a truncated `#:` block that ends mid-sentence,
followed by eleven blank lines and then the real comment for `BOUNDARY_NOTE_LIMIT` at
`:652`. As written it claims the space vocabulary is keyed by a `part_index` "column
format 3 stored first in every instance record", and because it is a `#:` block it will be
picked up as documentation for whatever follows it. `git log -L 636,642` shows the
truncation came from `70636a6` ("refactor(ui): rename the outline vocabulary and delete
the retired node key"), which removed the constant and the tail of the sentence and left
the head. Minimal fix: delete `:638-640` and the blank run `:641-651` (the information
already exists correctly in `_fallback.py:91` and `container.py:83`).

**R3 (P1, tools, gate-invisible) - two forensic probes are dead at HEAD.**

```
py -X utf8 tools/_nvdata.py assets/yoshino_cherry_01/Tree_Yoshino_Cherry_01_D.atree 11
  tools/_nvdata.py:65  print(..., "mesh cluster", mesh.cluster)
  AttributeError: 'RepresentationId' object has no attribute 'cluster'
py -X utf8 tools/_nvab.py assets/yoshino_cherry_01/Tree_Yoshino_Cherry_01_D.atree 3
  tools/_nvab.py:186   r["index"], r["kind"], r["cluster"], r["space"], r["lod_error"]
  KeyError: 'cluster'
```

`_nvab.py:199` repeats it (`res.assembly_bounds(node, int(mesh[0]["cluster"]))`). The gate
counts both files as `keep:forensic-probe` (11 and 3 hits, 0 actionable), and NAMING 7
justifies the exemption by saying they "read the retired v3 layout on purpose" - which is
false for these two: they call the current v4 API. Decide one of: fix three lines each, or
delete the files. Leaving them broken is the worst option, because a forensic probe that
raises is how a wrong conclusion gets recorded as a measurement.

**R4 (P2, tests, rename-introduced) - inverted docstring** at
`tests/test_render_voxel.py:2377-2379` (item Z above). One-line prose fix; the assertions
are correct and should not move.

**R5 (P2, tests, rename-introduced) - the comment rewriter broke a sentence across a
line break.** `tests/test_core_format.py:1829-1830` now reads "...are what say which
source / source mesh that row is". `git diff 33abbc1^1 33abbc1` shows the old text was
"which source / part that row is", so `rewrite-comment` substituted the word without
knowing the sentence continued on the next line. My scan for doubled words inside the
merge-touched files found 43 raw matches, most of which are legitimate code, so I am
reporting the one instance I read rather than a class count - but the class is worth one
pass by dev2, because prose that the gate exempts as `keep:english` is exactly prose no
one will re-read.

**R6 (P2, contract not implemented) - NAMING A42 has not landed.**
`docs/NAMING.md:271` (A42) and `:481` (D02) require `voxel_label`'s parameter `rank` to
become `lod_index`, with the call site stopping its sort by error. At HEAD the definition
is still `atreeviewer/core/model.py:1252 def voxel_label(node, rank, lod_error):` and the
call site is still `model.py:670 label=voxel_label(node, int(rank), float(errors[rank]))`,
with the docstring still saying "``rank`` is the position in the container's stored span".
This is not a spelling the gate can see (section 4, blind spot 1). Either land it or record
A42/D02 as open in NAMING, because a reviewer reading 2.A will currently believe it shipped.

**R7 (P3, tools) - two probes still run but print retired labels.**
`tools/_order_scan.py` and `tools/_mip_scan.py` are self-contained (they keep their own
`"clusters"` / `"voxel_cluster_indices"` / `("mesh_cluster_index", "<u4")` dtype tables),
so `py -X utf8 tools/_mip_scan.py <asset>` and `... _order_scan.py <asset>` both exit 0
while naming the old columns. Cosmetic, but these are the outputs people paste into
arguments; one header line saying "v3 spellings, v4 offsets" would remove the confusion.

## 6. The 14 residual failures after the merge, classified

Source of the list: `cache/tmp_selftest_quick.txt`, "TOTAL 1128 pass, 10 fail, 4 error,
13 skip", per-suite detail lines 19-30. I reproduced every one of them, and I checked
whether each also exists at `33abbc1^1` (the pre-merge main) by reading that revision with
`git show`, which needs no branch switch.

| # | class | cases | verdict | evidence |
|---|-------|-------|---------|----------|
| 2 | **A. product defect (rename-introduced)** | `test_static_rules.OwnershipBoundaryTest` x2 ERROR | fix the product (R1) | traceback reproduced in section 5 R1; helper added by `37862c4`; dev5's triage already assigns it to the product side |
| 2 | **B. stale test seam (pre-existing)** | `FallbackHeaderSymmetryTest` x2 ERROR | one-line test fix, not a rename casualty | both revisions call `mirror._parse(blob)` (`33abbc1^1` line 4462, HEAD line 4444) while `_fallback.py` has only `_parse_header` (`:623`) and `_parse_payload` (`:739`); `hasattr(FallbackResource, "_parse")` is False; dev5's branch-run `failures.txt` already lists the same 2 |
| 2 | **C. contract wording, needs a ruling** | `ErrorWordingTest.test_array_table_contradiction_names_bytes`, `test_the_contract_sentence_is_exact` | not caused by the rename; the three sources disagree | product: "payload_size 7764 bytes at header offset 16 does not match the array table at offset 120, which needs 52..." (`container.py:380`, `_fallback.py:733`); the test pins the short sentence (`test_core_format.py:2550`); `docs/FORMAT.md:937` and `docs/CONTRACT.md:641` also state the short sentence. `git merge-base --is-ancestor f6fcb25 33abbc1^1` is true, so the wording change predates the merge and fails on both sides |
| 5 | **D. stale numeric pins; the product agrees with the bytes** | `ContainerLoadTest.test_measured_truths` 165 != 177; `FailurePathTest.test_uncompressed_payload_is_accepted` 165 != 177; `StructureTest.test_brick_masks_and_vertex_offsets` 162 != 174; `StructureTest.test_mesh_rows_are_shared_by_leaf_nodes` `[0, 7, 14]` != `[0, 11, 22]`; `DefaultRepresentationTest.test_every_leaf_of_a_shipped_asset_owns_a_mesh_row` `[0, 10, 19, 28, 36, 43, 50]` != `[0, 1, 2, 3, 4, 5, 6]` | re-measure the pins; the product is right | my byte probe (section 2) says D has **165** representation rows, **162** rows carrying bricks, mesh rows **[0, 7, 14]**, and A's mesh rows are **[0, 10, 19, 28, 36, 43, 50]**. The pins came from `cache/tmp/dev5_own.json` / `docs/FORMAT.md:1281`, which measured the *previous* bake - that row still claims 7,663,326 bytes, 1,504 vci, 177 reps and 51,149 bricks for a file that is now 6,567,570 bytes, 920 vci, 165 reps, 34,853 bricks |
| 1 | **E. fixture semantics (stale expectation, not a product bug)** | `SyntheticHierarchyTest.test_default_representation_of_a_built_tree` `[1, 2]` != `[2, 1]` | the fixture writer, not the reader, decides | the fixture stores `voxel_representations=[coarse, fine]` (`test_core_format.py:597`) but `synth_atree.order_voxel_chain` (`:654-668`) rewrites every chain to fine-to-coarse before `pack()`, and `_chain_to_write` (`:1154-1172`) returns that honest order unless a chain fault is armed; `model.node_voxel_representations` (`:608`, "in stored order") therefore must answer `[fine, coarse]`. Expectation should be the honest order (or read `chain_records` from the manifest). Note the merge did not change the line - the class `setUpClass` errored on the branch, so this assertion only *started running* after the merge |
| 1 | **F. premise removed by Y (needs a rework, and a ruling if it is deleted instead)** | `VoxelSpaceRuleTest.test_real_asset_refuses_a_node_outside_the_tree` | rename side effect, product behaved | reproduced with `py -B -m unittest` on the module: `AssertionError: unexpectedly None : asset D answers only spaces this layer accepts, so there is nothing to pin` at `tests/test_render_voxel.py:2150`. The loop at `:2141-2147` looks for a row whose `representation_space` is outside `DRAW_SPACE_LANES`; after Y every row answers `local` or `assembly`, so the premise is gone. Fix: pin the refusal with a stub resource that answers a bad token (the file already has a `_Stub` used at `:2125`) instead of depending on the asset's vocabulary. Deleting it would silently drop coverage of the `transform_for` refusal branch |
| 1 | **G. tie-convention contradiction; needs a ruling** | `HierarchyProjectionShapeTest.test_voxels_levels_pick_the_representative` `1 != 2` | the product is self-consistent, the test's comment is not | `tests/test_core_format.py:3669` expects, for an all-equal ladder, `rep_index[1] == 2` with the comment "equal errors keep the stored order, so the first is coarsest and the last is finest". The product documents the opposite convention for both ends (`model.py:57-59` "a comparison is strict in both directions, so the *first* member of a tie group is kept" and `:80-84` "on a tie at either end the member with the smallest LOD number wins") and returns 1. The test comment contradicts `model.py:76-79` ("format 4 stores a node's voxel span fine to coarse"), so the *earliest* tie member is the finest, not the coarsest. Impact on the shipped bytes today: none, because fine-end ties are 0 on all four assets (section 5 of my numbers check); impact on the next bake: real |

Totals: 4 errors = A(2) + B(2); 10 failures = C(2) + D(5) + E(1) + F(1) + G(1). Only A and
F are caused by the merge; C, D, E and G predate it or were merely unmasked by it, which
is worth saying plainly before anyone attributes the whole residue list to dev2.

## 7. Where `docs/NAMING.md` disagrees with the code (for dev8; I edited nothing)

Verified true, so dev8 does not need to re-check it: the single surviving builder quote at
`model.py:26` (`NAMING:1091` and `:1434`), `HierarchyIndex.representation_rows` at
`model.py:352` with `__slots__` at `:335` (`:1382`), the 3.1 API list, the 9.3/9.4 claims,
and `selfcheck`'s 42 cases.

Disagreements worth correcting, each with the live location:

1. `:481` (D02) cites `model.py:1065` for `voxel_label` and `model.py:488` for its call
   site. Live: definition at `model.py:1252`, call site at `model.py:670`; `:1065` is now a
   triangle-count error string and `:488` is a range guard. `:1222` (Q9) repeats the stale
   call-site citation.
2. `:985` cites `model.py:342` as the site that "indexes the retired field" so the baseline
   cannot load an asset; `:1189` repeats it as the first fix row. That defect is gone - the
   load path works, and `model.py:342` is now the string `"representation_space"` in
   `__slots__`. The line should be rewritten as history or dropped.
3. `:1267-1268` justifies the `tools/_` probe exemption by saying the probes "read the
   retired v3 layout on purpose". True for `_v4survey.py` and `_order_scan.py`; **false**
   for `_nvdata.py` and `_nvab.py`, which call the v4 API and crash (R3). The exemption
   list itself (`PROBE_PREFIXES`, `tools/_rename.py:207-208`) matches what NAMING lists, so
   only the justification is wrong.
4. `:1421` states the review-record class as "(574 hits, the largest class in the tree)"
   with no commit attached, and the row at `:1491-1492` states "574 ... 2099 hits over 60
   files, 0 of them actionable". At my run the same class is 720 hits and the total is 2278
   over 62 files. The direction is fully explained by the section's own text, which says the
   gross total is unstable *because the doc's own quoted spellings and `docs/review/**` are
   counted* (`:1458-1461`), so this is not an error of measurement - but the neighbours are
   labelled and this row is not, so it reads as current fact. Cheap fix: attach a commit to
   the 574 and the 2099, the way the same section already attaches "42 cases now" (which
   still matches HEAD).
5. `:129-130`'s "321 action hits on `part` runs in 41 files (301 distinct lines)" is
   explicitly labelled `on 4d19774`, so it is a dated snapshot and I leave it alone; I could
   not re-verify it this round without checking out that commit, which the scope forbids.
   Recorded as unverified rather than as a disagreement.
6. Register violation against `:1.4`, which is explicit that **public method names and
   parameters are canonical** and that the short register is "permitted only for
   function-local bindings and for the existing `rep_*` key family". The merge renamed the
   parameters of the public helpers to `rep_ids`: `finest_voxel(rep_ids)` at `model.py:72`
   and `coarsest_voxel(rep_ids)` at `:95` (and `_voxel_end_by_error(rep_ids, ...)` at `:49`).
   `rep_ids` is neither a local binding nor a member of the frozen `rep_*` JSON key family
   (`facade.py:1029` `HIERARCHY_BUNDLE_KEYS`, `controller.py:1240-1248`).
7. Same file, same pass, a dangling cross-reference: `model.py:90` says "the order
   :meth:`HierarchyIndex.rep_ids` returns it", but `HierarchyIndex` has no `rep_ids`; the
   method is `representations(node)` at `model.py:638`. A repo-wide grep for `rep_ids`
   returns only the four parameter uses plus that docstring. This is the kind of breakage
   a `#:`/`:meth:` target check (section 4) would have caught.

## 8. My own baseline needs a lexical revision, and I did not regenerate it

`docs/review/v4_truth.md` and `docs/review/gen_v4_truth.py` are now the only tracked
documents that still call the arrays `voxel_cluster_indices` and `clusters` and the run of
rows a "part ladder". After `33abbc1` the shipped names are
`voxel_representation_indices`, `representations` and `mesh_representation_index`, so a
reader who takes my document as authority and then reads the product will think they are
two different tables. That is a real defect in a reference document, and the leader said
explicitly that revising the baseline is allowed if I can justify it.

I am **not** regenerating this round, on purpose. Regeneration costs a full run, rewrites a
279 kB tracked document that dev1, dev5 and dev7 are citing right now, and would change
nothing numeric - section 2 above proves the numbers still hold against the same bytes. The
minimum correct fix is lexical, so I hand it over as a mapping rather than as a diff:

| in v4_truth.md | shipped name to use | note |
|----------------|---------------------|------|
| `voxel_cluster_indices` | `voxel_representation_indices` | array name (slot 3), `container.py` `ARRAY_NAMES` |
| `clusters` / "cluster table" | `representations` | slot 4; "representation row" reads better than "cluster row" |
| `mesh_cluster_index` (node field) | `mesh_representation_index` | slot 2 field at byte 64 |
| "part ladder" | "part ladder (archetype ladder)" or "representation ladder" | keep the word "part" only where it means the source mesh of an instance, and say so once |
| `part space` | `local` | `SPACE_LOCAL`, `DRAW_SPACE_LOCAL` |

Two other lines in that document should be re-checked when the mapping is applied, both from
my own earlier plan and now resolved: the `MAX_MIPS` axis argument is already consistent
after the round-3 regeneration (`:100`, `:139`, `:199` size it from statistic (a) with the
per-asset maxima 9/9/6/6, and `:274` separates it from tree depth 16/16/13/10), and the
sphere-containment caveat that motivated that plan is in section 9 as intended. So the
revision is names only. Owner should be whoever touches `v4_truth.md` next; if the leader
wants it in this round, say so and I will regenerate and re-verify the section-12 digests.

## 9. Conflicts I need the leader to rule

1. **`docs/FORMAT.md:937` + `docs/CONTRACT.md:641` vs the two readers.** Which sentence is
   the contract: the short "payload_size N bytes does not match the array table, which
   needs M bytes" that the docs and the tests pin, or the offset-naming sentence both
   readers emit since `f6fcb25`? Whichever wins, three places must move together; I have
   not chosen for the team because it changes user-visible error text (contract 9.1/9.5).
2. **Tie convention at the fine end** (class G). `model.py:80-84` says earliest stored wins
   at both ends; `test_core_format.py:3669` says last stored wins at the fine end. One of
   them must be rewritten, and it decides how `HierarchyProjection` names a level when two
   ladder rows share an error.
3. **The two broken probes** (R3): fix, or delete? If the answer is "neither", they should
   lose their `keep:forensic-probe` exemption so the next round is told they are dead.
4. **Ownership of the NAMING corrections** (section 7): dev8 is writing docs, and I was
   told not to touch `NAMING.md`. Confirm that the six items above are routed to dev8
   rather than left in a review file no one reads.
5. **Whether `dev2`'s "nothing remains" report should be re-issued** with the gate's own
   numbers plus the two items the gate cannot see (R6 and the R1 product defect), since the
   current claim is technically true and practically incomplete.
6. **The stale reconciliation block** in `cache/w3_numbers/constants.json` (section 7 of
   `w3_numbers_check.md`): re-run against `db99be8`, or annotate it, so my name is not
   attached to a 13549 that the committed baseline does not contain.

## 10. Working tree as I left it

```
git rev-parse --short HEAD        -> 33abbc1   (unchanged; no commit, no push by me)
git status --porcelain
   M docs/review/w2_checklist.md            <- not mine (53 added lines, mtime 19:23:04)
  ?? docs/review/w3_gate.md                 <- not mine (mtime 19:23:04)
  ?? docs/review/w3_numbers_check.md        <- mine
  ?? docs/review/w3_rename_audit.md         <- mine (this file)
  ?? docs/review/w3_numbers_probe.py        <- mine
  ?? docs/review/w3_numbers_diff.py         <- mine
  ?? docs/review/w3_census_axis.py          <- mine
```

I did not open, revert or extend the two files that appeared under me while I worked;
whoever owns `w3_gate.md` and the `w2_checklist.md` addition should expect `git status` to
show them as part of the same round. All five of my files are pure ASCII
(`py tools/check_ascii.py .` -> "ASCII check ok: 104 file(s) clean"), and none of the
tracked product, test or document files was modified by me.

