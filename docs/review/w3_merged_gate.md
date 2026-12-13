# W3 merged gate -- three-layer re-measure, M/W regrade, and the GPU gate spec

Reviewer: code review seat 2. Round-3 second pass (S3-R2), assigned by the team leader.
Baseline reviewed: `93b3663` (`fix(review): give the round-3 probe scripts the 3.10 future import`),
reported by `git log --oneline -1`, the tree the leader merged dev/1-w3, dev/6-w3, dev/3-w2,
dev/2-w3, dev/4-w3 and dev/8-w3 into. Every number below was produced on that checkout.

This pass wrote only `docs/review/w3_merged_gate.md` plus throwaway probes and logs under the
gitignored `cache/` directory (`r3_run.sh`, `r3_{quick,default,full,default_nat}.{json,txt}`,
`r3_rename_gate.txt`, `r3_rename_all.txt`, `r3_va*.json`, `r3_va_*.txt`, `va_a/`, `va_b/`,
`r3_det_*.png`, `r3_proc_x*.png`, `r3_truth_table.json`, `r3_gate_replies.txt`). No product code,
no test, no document outside `docs/review/`, no tool was modified; nothing was committed or pushed.
`git status --porcelain` at the end of the pass has five entries and only one of them is mine,
`?? docs/review/w3_merged_gate.md`; the other four belong to seats working in the same root workspace
(` M docs/review/gen_v4_truth.py`, ` M docs/review/v4_truth.md`, `?? docs/review/w3_reader_parity.py`
and `?? docs/review/w3_rename_audit2.md`), and I neither created nor edited them. The shipped assets
are still untracked:
`.gitignore:1` is `assets/`, so `git check-ignore -v` reports
`.gitignore:1:assets/  assets/yoshino_cherry_01/Tree_Yoshino_Cherry_01_D.atree` -- that is a finding
(W3-7), not a clean-tree claim.

Commands, all with `py` (3.13.11) because `python` on this machine is the Store placeholder that
exits 49, and `pytest` is neither installed nor allowed:

```
py tests/selftest.py --quick --quiet --budget 300 --json cache/r3_quick.json
py tests/selftest.py --quiet --budget 300 --json cache/r3_default.json
py tests/selftest.py --full --quiet --budget 300 --json cache/r3_full.json
py tests/selftest.py --quiet --json cache/r3_default_nat.json          # no --budget: the delivered tier
py tools/check_py310.py ; py tools/check_ascii.py ; py -X utf8 tools/_rename.py --gate
py -X utf8 tools/visual_acceptance.py --only 02,03 --budget 160 --json cache/r3_va_a.json   # twice
py -m atreeviewer.cli --json-stdio                                     # real GPU, evidence below
```

Machine facts the product reports for itself: `adapter = "NVIDIA GeForce RTX 4060 Laptop GPU
(DiscreteGPU) via Vulkan"`, `gpu_backend = "Vulkan"`, `renderer = "ViewerRenderer"`,
`backend = "wgpu"`, `sample_format = "rgba8unorm"`, `python = 3.13.11`.

---

## 1. The three layers, measured

Counts are the `counts` block of the run's own JSON (`--json`), which is the authoritative record;
`items` is the number of entries the run graded.

| layer | command | rc | PASS | FAIL | ERROR | SKIP | items | in-process s | wall s |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| quick | `--quick --budget 300` | 1 | 1134 | 8 | 0 | 13 | 1155 | 65.8 | 71 |
| default | `--budget 300` | 1 | 1146 | 11 | 0 | 7 | 1164 | 83.5 | 88 |
| full | `--full --budget 300` | 1 | 1136 | 12 | 2 | 0 | 1150 | 103.4 | 108 |
| full, second pass | same | 1 | 1151 | 13 | 0 | 0 | 1164 | -- | -- |
| default as delivered | `--quiet` only, no `--budget` | **3** | 4 steps | 0 | 0 | 0 | -- | 62.7 | 67 |

Reading the differences:

* The leader's quick measurement was 1132 / 10 / 0 / 13. My run is 1134 / 8 / 0 / 13, and the two
  reds that are gone are exactly the two probe-script cases the leader fixed and committed in
  `93b3663`; `py tools/check_py310.py` now answers `Python 3.10 check ok: 82 file(s) clean`, exit 0.
  The remaining 8 are the 8 the leader attributes to stale pins. The count of *graded items* moved by
  2 (1153 -> 1155) because a class that previously errored in `setUpClass` now contributes cases.
* quick's 13 SKIPs are all accounted for and all deliberate: 2 `setUpClass` blocks plus 11 cases
  (`ATREEVIEWER_SKIP_ASSETS=1, shipped assets are not read`, and 8 `test_cli_vram_pressure` /
  `TierSweepTest` cases that are the `--full` tier). default's 7 SKIPs are the `--full` tier cases
  only (`only asset D is loaded by default, pass --full for A/B/C` and its 6 siblings).
* full's 2 ERRORs are `setUpClass (test_cli_empty_session.EmptySession...)`, message
  `an empty session must answer the frame verbs with a frame, got AssertionError: 'render 1280 800 ...'`.
  They collapsed 18 cases into 2 entries, which is why the full run graded 1150 items instead of 1164.
  **The second full pass had 0 ERRORs and 13 FAILs.** So this pair is intermittent (1 of 2 passes),
  not deterministic; see section 4.3 and item R-6.
* The last row is the finding the `--budget 300` in the leader's command line hides. Contract 10.8
  budgets the delivered tier at 50 s of a 60 s cap, and `tests/selftest.py` enforces it: run without
  `--budget`, the delivered tier exits **3 (EXIT_BUDGET)** at 62.7 s of work, having graded only 4
  step entries. Nobody can call the delivered tier green while it cannot finish inside its own guard.

## 2. Verdict on "the remaining 8 reds are all stale test pins, not product defects"

**It holds for the quick tier as measured, with one wording correction; it does not hold as a blanket
statement about the tree.** Detail:

| # | red case | failing assert | actual | pinned | what it is |
| --- | --- | --- | --- | --- | --- |
| 1 | `ContainerLoadTest.test_measured_truths` | `tests/test_core_format.py:809` (next stale pins at `:828`, `:837`; stale comment `:407`) | 165 | 177 | stale bake pin |
| 2 | `FailurePathTest.test_uncompressed_payload_is_accepted` | `tests/test_core_format.py:2735` | 165 | 177 | same number, third copy |
| 3 | `StructureTest.test_brick_masks_and_vertex_offsets` | `tests/test_core_format.py:1001` | 162 | 174 | stale bake pin |
| 4 | `StructureTest.test_mesh_rows_are_shared_by_leaf_nodes` | `tests/test_core_format.py:1074` | `[0, 7, 14]` | `[0, 11, 22]` | stale bake pin |
| 5 | `DefaultRepresentationTest.test_every_leaf_of_a_shipped_asset_owns_a_mesh_row` | `tests/test_core_format.py:1767` | `[0, 10, 19, 28, 36, 43, 50]` | `[0, 1, 2, 3, 4, 5, 6]` | stale structural assumption (mesh rows no longer contiguous; the 7/7/3/3 count still agrees) |
| 6 | `SyntheticHierarchyTest.test_default_representation_of_a_built_tree` | `tests/test_core_format.py:2335-2338` | `[fine, coarse]` | `[coarse, fine]` | retired ordering pinned; contradicts the green case at `:2269` in the same file |
| 7 | `HierarchyProjectionShapeTest.test_voxels_levels_pick_the_representative` | `tests/test_core_format.py:3671` | 1 | 2 | retired positional tie-break; contradicts CONTRACT 10.80 (earliest stored entry wins at both ends, `atreeviewer/core/model.py:76-101`) |
| 8 | `VoxelSpaceRuleTest.test_real_asset_refuses_a_node_outside_the_tree` | `tests/test_render_voxel.py:2150-2154` | `picked is None` | "there is nothing to pin" | **not a pin**: an unreachable-premise guard firing correctly |

So: 7 in `test_core_format.py` plus 1 in `test_render_voxel.py` -- the leader's split is exact.
Six are number/order pins over the re-baked bytes, one is a structural assumption, and the eighth is
a test that says "this asset gives me nothing to assert about a refused space" -- that is the test
admitting it lost its fixture premise, not a product bug, and it must be re-authored (synthetic
asset, or a refused-space injection), not re-pinned.

**No product defect is needed to explain any of the 8.** But the claim, read as "the tree is only
held back by test pins", is wrong in three places that the quick tier cannot see:

1. **`FallbackParityTest.test_the_two_readers_agree_on_values_not_just_on_shapes`**
   (`tests/test_cli_end_to_end.py:4371`, compared in the loop at `:4409-4432`, default tier and above).
   The visible note is `representations differs at element 0: reader <bound method
   AtreeResource.representations of AtreeResource(...)>` -- the loop is comparing a **bound method
   object** against the other reader's rows, because the rename wave turned `clusters` (a table
   attribute) into `representations` (a method) on one reader only. Two consequences, both real:
   the element-wise parity check for that array is silently dead (it will fail for the wrong reason
   forever, and a genuine row divergence would be reported as the same message), and the message
   tells a reader a parity bug exists when the parity question was never asked. I measured the
   parity directly: on all four tiers both readers answer the same 12 array row counts, and both
   agree `D = 165`, `C = 637`, `B = 842`, `A = 1236` representations
   (`cache/r3_truth_table.json`). Owner: dev5 for the comparison, dev1/dev6 for the accessor seam
   the comparison is entitled to make.
2. **The ordering divergence the leader asked me to close as W3-1 is real, and it is in product
   code**: `atreeviewer/cli/_fallback.py:1257-1274` sorts the ladder by *descending* `lod_error`
   (`order = sorted(range(len(levels)), key=lambda p: -float(table[...]["lod_error"]))`), so it
   answers **coarse to fine**, while `atreeviewer/core/resource.py:313-315` ->
   `HierarchyIndex.representations` answers **fine to coarse** (the stored order, which the green
   case `tests/test_core_format.py:2269` pins, and which docs/FORMAT.md 4 fixes). Measured on tier D
   node 5: core `[8, 9, 10, 11, 12, 13, 7]`, fallback `[13, 12, 11, 10, 9, 8, 7]` -- same set,
   opposite order. The fallback's own docstring at `:1258-1265` claims it does this "exactly as
   `core.model.HierarchyIndex.representations` does", which the measurement disproves.
   I bounded the impact rather than inflating it: replaying the endpoint rule over **all 5,460 nodes
   of all four tiers** through both readers' orders changes **no** `finest_voxel` and **no**
   `coarsest_voxel` answer (`cache/`, section 5 W3-1 row), because the tie groups in the shipped
   bytes do not straddle a per-node ladder end, and because `atreeviewer/cli/controller.py:320-334`
   (`_ladder_rows`) normalizes and `:337-340` picks by value. The observable exposure is the row
   order of the `representations <node>` reply (`atreeviewer/cli/controller.py:4483-4485`, and the
   `representations` key of `node_row` at `:1313`/`:1329`) on a genuinely degraded session, plus the
   fact that `model.finest_voxel`/`coarsest_voxel` **refuse** fallback rows outright -- measured
   message: `entry 0 of the representation ladder is dict, which states no is_voxel and lod_error;
   ... (atreeviewer/cli/controller.py does it in _ladder_rows)` (`atreeviewer/core/model.py:49-73`).
   That is a product-side statement about the tree that "all 8 are test pins" does not cover.
3. **The delivered tier cannot finish inside its own time guard** (section 1, last row). That is a
   shipped-acceptance problem, not a pin.

### 2.1 Authoritative measured truth table, for whoever re-pins

Measured off the shipped bytes through `AtreeResource.load` and cross-checked with
`cli._fallback.FallbackResource.load`; both readers agree on every number below.

| quantity | A | B | C | D |
| --- | --- | --- | --- | --- |
| file bytes | 56686507 | 54330066 | 10462304 | 6567570 |
| `payload_size` | 75679092 | 72576144 | 13755860 | 8734432 |
| nodes | 2361 | 1573 | 1235 | 291 |
| representations | 1236 | 842 | 637 | 165 |
| instances | 1181 | 787 | 618 | 146 |
| decode_infos | 1236 | 842 | 637 | 165 |
| material_ranges | 2472 | 1684 | 1274 | 330 |
| voxel_representation_indices | 8888 | 5656 | 4039 | 920 |
| bricks | 299451 | 253500 | 89597 | 34853 |
| mesh_positions | 1362151 | 1362151 | 151558 | 151558 |
| mesh_indices | 5749113 | 5749113 | 639228 | 639228 |
| mesh_attributes | 10897208 | 10897208 | 1212464 | 1212464 |
| voxel_attributes | 18986220 | 16955484 | 6136764 | 2390724 |
| header | format 4, container 2, lz4 (all four tiers) | | | |

Pins that are stale against this table (current value -> measured value, with the line):

* `tests/test_core_format.py:809` 177 -> 165; `:828` payload 10138608 -> 8734432; `:837` A 1263 -> 1236;
  `:407` comment `D 3 + 174 = 177` -> `3 + 162 = 165`, and `Format 3 counted 1237/843/639/167` stays a
  history sentence only if it says so.
* `tests/test_core_format.py:1001` 174 -> 162 (voxel rows of D).
* `tests/test_core_format.py:1074` `[0, 11, 22]` -> `[0, 7, 14]`.
* `tests/test_core_format.py:1767` contiguous-id assumption -> measured owner set
  A `[0, 10, 19, 28, 36, 43, 50]`, C/D `[0, 7, 14]`; the count claim (7/7/3/3) at `:1759` still holds.
* `tests/test_core_format.py:2335-2338` coarse-first -> fine-first (and prefer restating it through
  `model.finest_voxel`/`coarsest_voxel` rather than a literal pair).
* `tests/test_core_format.py:3671` tie-break 2 -> 1, and the comment at `:3655-3657`
  ("equal errors keep the stored order, so the first is coarsest and the last is finest") has to go:
  CONTRACT 10.80 rules one tie-break for both ends, earliest entry wins. Keep the sibling assert at
  `:3669` (it pins the branch end at the earliest entry and is the half that is currently correct).
  This is the only in-repo pin of the tie rule, and today it would *pass* if the product regressed to
  "last wins", which is the opposite of what it is for.
* `tests/test_cli_end_to_end.py:320` comment payload 10138608 -> 8734432; `:345` 177 -> 165;
  `:346` bricks 51149 -> 34853 (the `# was 34897` note is a third-hand number); `:2651` and `:2883`
  mesh ids -> `[0, 7, 14]` for C/D and `[0, 10, 19, 28, 36, 43, 50]` for A/B; `:2861-2866` per-tier
  triples -> `C (618, 1235, 637)`, `B (787, 1573, 842)`, `A (1181, 2361, 1236)`; `:348` 151558 is the
  one number that still matches.
* Not currently failing but pinned to the same dead numbers, so they will go red the moment the
  earlier assert is fixed: `tests/test_core_format.py:966-1001` and `tests/test_cli_end_to_end.py:2594`,
  `:2622`, `:2851` (the full-tier `637 != 649 : C` I measured in the full pass is `:2864`).

## 3. M1-M11 and W3-1..W3-9, regraded on `93b3663`

Grades: **closed** (the ruling is enforced and I could point at it), **half** (the mechanism exists,
a named part is missing), **open** (the thing the item asks for is not there). "n/a" only where the
leader's ruling moved the target.

| item | grade on the merged tree | evidence | what is left |
| --- | --- | --- | --- |
| M1 retired words gone from the acceptance lane | **closed** (restated) | `tools/visual_acceptance.py` has no `part`/`cluster` literal needing an action: the gate reports `docs/... tools/...` hits for it as `keep` only, and `py -X utf8 tools/_rename.py --all` lists 0 action hits for that file | none for this file; the vocabulary debt sits in R-1 |
| M2 byte-authority exemption | **closed** | `keep:byte-authority` 50 hits explained, `on-disk array names keep the builder's spelling`; `docs/FORMAT.md` states it | none |
| M3 refusal tables at the seams | **closed** | `atreeviewer/cli/protocol.py:175-189` (`RETIRED_WIRE_KEYS`), `:248-256` (`RETIRED_COMMAND_WORDS`), `atreeviewer/ui/facade.py:655-663` (`RETIRED_ROW_KEYS`), `:673` (`RETIRED_ROW_VALUES`), `atreeviewer/ui/dock_manager.py:84-89` (`RETIRED_STORE_TOKENS`), `tests/fixtures/synth_atree.py:164` (`RETIRED_SPACE_TOKENS`) | these six tables are what R-1's gate cannot tell apart from live vocabulary |
| M4 `cluster` gone from the product register | **closed** (restated) | 39 `cluster` occurrences in `atreeviewer/` are all refusal-table keys or builder/upstream names quoted as such (M3 rows); `mesh_cluster_index` etc. are read under `RETIRED_*` before refusal | none |
| M5 `part` gone from live product vocabulary | **half** | the same survey puts `part` inside the six refusal tables and inside `keep:english` prose (44 core hits, `W-ENGLISH-CORE`) | `atreeviewer/cli/protocol.py` and `facade.py` need ALLOWLIST rows (R-1), not renames |
| M6 `cluster_bounds` | **closed** | 2 occurrences, both refusal-table entries (`protocol.py:187`, `facade.py` comment) | none |
| M7 P4 English-idiom certification | **half** | `py -X utf8 tools/_rename.py --allowlist` prints 19 rows, each with `kind`, `scope`, `owner`, `why`, `expiry`, and reports `rows used / rows in the table 19 / 19`; `W-ENGLISH-*` rows carry the P4 sentences | 46 kept hits are still "kept but unexplained"; two of them are mine (`docs/review/w2_checklist.md:331`, item R-5) |
| M8 rename tool is the authority | **closed** | `tools/_rename.py` dispositions, `--gate`, `--all`, `--allowlist`, `--apply` all run; NAMING G4 is defined at `docs/NAMING.md:1130-1149` | the gate is red and unwired: R-1, R-2 |
| M9 docs follow the register | **half** | `docs/FORMAT.md:1006-1012` states the default rule with "ties broken by the smallest LOD index"; `docs/CONTRACT.md` 10.80/10.81 (`:6535-6600`) are the ruling | `docs/FORMAT.md:1382-1389` (item 7, "One refusal wording, landed") cites `cli/_fallback.py:670-673` and `_fallback.py:1000-1004`, which no longer hold after the merge: the refusal sentence is at `atreeviewer/cli/_fallback.py:684` (block `:679-686`) and the ladder sentence at `:1014-1019` -- R-4 |
| M10 tests follow the register | **half** | the suites carry the new names; 0 action hits in `tests/test_core_format.py`, `tests/test_static_rules.py`, `tests/test_cli_end_to_end.py` per `--all` | `tests/fixtures/synth_assets.py` (78) and `tests/fixtures/synth_atree.py` (4) -- R-1 |
| M11 v3 refuses with one sentence | **half** | refusal sentence exists and is reached: `atreeviewer/cli/_fallback.py:679-686`, restored `_parse` at `:615-634`; format-version universe is `(4,)` | no committed v3 fixture to drive it, so the sentence is unpinned by any case; and 10.81's ban means the *test* cannot be written positionally. Owner: dev4/dev5 |
| W3-1 two readers agree on the ladder | **half** (regressed from "closed-ish") | divergence measured (section 2, item 2): `_fallback.py:1257-1274` vs `resource.py:313-315`; no endpoint change on 5460 nodes | either align the fallback to stored order and delete the false parity claim, or state the reversal as intentional in 10.80's inventory. Blocked by `tests/test_static_rules.py:1116` and `:1126` (R-3) |
| W3-2 degraded LOD rule answers | **closed, cleanly** | `atreeviewer/cli/controller.py:1454-1469`: `reps = list(resource.representations(index))`, then `_coarsest_voxel` for a branch, mesh-or-`_finest_voxel` for a leaf, with the comment at `:1457-1465` naming 10.80 and `docs/order_impact.md`; `tests/test_static_rules.py:1111-1127` runs and passes on the merged tree (it is in the 1146 PASS) | none. Note the guard itself reads `trimmed[-1]` (`:1116`), i.e. it enforces the value rule while pinning a positional read -- that is R-3, not a W3-2 reopen |
| W3-3 metrics publish the frame surface | **half** | `metrics()` is at `atreeviewer/cli/controller.py:4272-4322` and still has no `items`, `draws`, `vertices`, `notes`, `voxel_fallbacks`, `draw_rebuilds`; **but** the frame reply carries them: measured keys `asset, backend, channel, debug_layers, geometry_notes, gpu_ms, height, indices, items, ms, pixel_evidence, pixels, png, readback_ms, renderer, renderer_notes, stats_ms, submit_ms, vertex_color_mode, vertices, voxel_backend, voxel_granularity, width` (`cache/r3_gate_replies.txt`) | the gate must read the frame reply, not `stats.metrics` (section 6). Residue: `voxel_fallbacks` / `voxel_refused_ranges` are only reachable through `renderer_notes` lanes |
| W3-4 ladder ends named by value | **closed** | `atreeviewer/core/model.py:76-101` strict comparisons both directions (first tie member kept), `:104-127` `finest_voxel` ("only legal way to name an end"), `:130-138` `coarsest_voxel`; `controller.py:320-340` normalizes dicts/raw rows | the *test* half is wrong today (`test_core_format.py:3671`), which is why the item stays graded on the product and the pin is filed under section 2 |
| W3-5 `_parse` restored | **closed** | `atreeviewer/cli/_fallback.py:615-634`, and the degraded path is the one the empty-session refusal case exercises (green in this pass) | none |
| W3-6 owed-capability ledger | **closed** | `py tests/selftest.py --list` prints `contract members still owed` with `capability / probe / state / owner`; all 8 rows read `RESOLVED` with an owner and a contract cite (`cache/r3_list.txt`) | the ledger is now a list of resolved members; a new owed member has to be added there or it is invisible |
| W3-7 asset provenance | **open** | `.gitignore:1` = `assets/`; the four `.atree` files are untracked; `tests/selftest.py:102-112` `ASSET_ASSERTION_SITES` names the 9 suites that need them, and `--assets-check` returns `EXIT_ASSETS` 4 when they are missing (guarded by `AssetGateTest`, `tests/test_cli_end_to_end.py:4787-4796`) | no committed hash/size/source manifest, so nothing in git can prove the bytes the 60-plus pins describe. See section 6.7 |
| W3-8 webgpu surface parity | **closed** (unchanged) | `py tools/check_ascii.py` -> `ASCII check ok: 106 file(s) clean`; `tools/check_py310.py` -> `82 file(s) clean`, both exit 0 | none |
| W3-9 probe scripts are 3.10-clean | **closed, cleanly** | the fix is the HEAD commit `93b3663`; `py tools/check_py310.py` answers 82 files clean / exit 0; my three scripts under `docs/review/` (`w3_census_axis.py`, `w3_numbers_diff.py`, `w3_numbers_probe.py`) each carry `from __future__ import annotations`; the quick tier's 2 probe reds are gone from my 8 | nothing left. One caveat, so the closure is honest: the checker counts files, and reviewer 1's `docs/review/w3_reader_parity.py` and `gen_v4_truth.py` are in its 82 too -- if they are still uncommitted when the freeze happens, the count changes but the verdict does not |

## 4. The GPU acceptance gate, as a spec dev7 can implement

### 4.1 Where it lives, and the two boundaries it must not cross

`tools/visual_acceptance.py`, as a new check lane inside `Capture`, wired into the existing baseline
machinery (`BASELINE_SUBSET` at `:210-214`, `BASELINE_WITHDRAWN` at `:242`, `record_baseline` at
`:1246-1345`, manifest block at `:1189-1210`, CLI at `build_parser` `:608-638`, `main` `:4711-4750`).

Two rules already in the tree constrain the design, and the spec obeys them:

* `tests/test_static_checks.py:319-341` -- `atreeviewer/**` may never import or launch `tools/**`.
  So the gate cannot be a product feature; it is a tool that *drives* the product.
* `tests/test_static_checks.py:344-369` -- no module under `tests/` may import from `tools` or spawn
  it, because `py tests/selftest.py` runs `QT_QPA_PLATFORM=offscreen` inside 10.8's budget and the
  tool answers `EXIT_NO_ENVIRONMENT` (3) there. **So the GPU gate must not be wired into the self
  test.** It runs as its own stage, and the self test's only relationship to it is the existing
  static chain: `tests/test_cli_end_to_end.py:373` `REQUIREMENT_MAP` (18 rows, read by
  `tests/test_static_rules.py:531`, guard `test_cited_frames_exist_in_the_acceptance_tool` at
  `:742-765`), which fails if a row cites a frame the tool no longer writes. That chain is the hook:
  a new gate frame becomes a self-test-enforced claim without the self test ever running the GPU.
  `FROZEN_FRAME_GAPS = ("4.5", "6", "7.1", "8.1")` (`tests/test_static_rules.py:69`) is the list that
  has to shrink if a gated row currently states a gap.

### 4.2 Determinism probe -- the primitive the withdrawal ruling needs

Two modes, because I measured that one of them is byte-deterministic and the other is not.

```
def determinism_probe(self, shot_id: str, png_path: str, entry: dict) -> dict
    """Draw the same state twice and say whether the picture is reproducible."""
```

* **CLI mode (no window, no HUD) -- byte-identity is achievable and is the rule.** Measured on this
  tree, three renders of one session in one process and two renders in two separate processes all
  wrote the same 101590 bytes with sha256 prefix `3486b5128945c9e33a16cb28690f2114`, and the product's
  own frame statistics repeated exactly: `signature af4ababce393aa7f`,
  `foreground_signature 64a5a351e19f7d90`, `coverage 0.03604`, `covered_pixels 9227`, `items 1`.
  In this mode the gate may assert **file sha256 equality**, and it is cheap.
* **Desktop mode (a real window) -- byte-identity is false, masked comparison is the rule.** Two runs
  of `--only 02,03` on the same build: `01_02_hierarchy_outliner.png` is byte-identical (0 differing
  pixels), but `04_02_viewport_after_load.png` differs in **88 pixels** and
  `07_03_selection_single_viewport.png` in **288 pixels**, all of them inside the bounding box
  `x 1289..1327, y 25..39`, which is inside the frame-time readout band the tool itself records as
  the mask (`masked={"x0": 1169, "y0": 15, "x1": 1411, "y1": 48, ...}`) and which
  `compare_images` already excludes. Against the archive, `02_viewport_after_load` compared at
  `mean_abs 0.0, shift 0.0`, method `numpy full`, 1740243 sampled.
  In this mode the gate must compare through `compare_images(path_a, path_b, hud=entry["hud_row"])`
  and require `mean_abs == 0.0 and shift_ratio == 0.0` **over the unmasked region**, never a hash.

**This is a correction to the ruling's wording, and the leader should decide it.** "Two renders of the
same build are byte-identical" is true only for a HUD-free CLI frame. If it is written into the gate
as-is, every desktop archive will fail its own determinism precondition, and the failure will look
like a product bug. Recommended wording: *withdrawal is proved by two renders of one build agreeing
byte-for-byte on the CLI path, or pixel-for-pixel on the unmasked region of the desktop path.*

### 4.3 Inputs and outputs of the gate lane

Inputs (all already reachable in `Capture`):

| input | where it comes from |
| --- | --- |
| asset identity | `resolve_asset` (`:641`); add `os.path.getsize` and `hashlib.sha256` of the `.atree` (see 4.7) |
| device facts | `stats` / `metrics()` reply: `adapter`, `gpu_backend`, `adapter_selection.path`, `sample_format`, `srgb_target`, `renderer_alpha_clip` (`controller.py:4272-4322`) |
| frame evidence | the `render` reply keys listed in section 3, W3-3: `items`, `vertices`, `indices`, `pixel_evidence`, `renderer`, `backend`, `channel`, `debug_layers`, `voxel_backend`, `voxel_granularity`, `geometry_notes`, `renderer_notes` |
| disclosure lanes | `renderer_notes` = `{frame, runtime, material, voxel_compute, overlay}`, from `atreeviewer/render/renderer.py:2414-2440`, surfaced by `controller.py:3394-3420`; `None` means the lane does not exist (10.71), `[]` means it answered and found nothing |
| pixels | `read_pixels()` on the GPU path, `read_rgba()` on the placeholder (`atreeviewer/cli/_stub_renderer.py:161`), PNG through `Capture.shot` |
| archive | `tools/pixel_baseline/<shot_id>.png` (`BASELINE_DIR` at `:186`) |

Outputs -- extend the existing `manifest["pixel_baseline"]` block (`:1189-1210`) with one sibling
block, so a reader never has to open the code to know what was tolerated:

```
manifest["gpu_gate"] = {
  "required": bool, "reason": str,          # why this run may or may not sign off
  "device": {"adapter": str, "backend": str, "sample_format": str, "srgb_target": bool,
             "selection_path": str},
  "asset": {"tier": str, "path": str, "bytes": int, "sha256": str,
            "format_version": 4, "container_version": 2},
  "stages": {shot_id: {"reproduced": "bytes"|"pixels"|"drift"|"not-probed",
                       "renderer": "ViewerRenderer", "backend": "wgpu",
                       "items": int, "vertices": int, "indices": int,
                       "pixel_evidence": true,
                       "lanes": {"frame": [], "runtime": [], "material": [],
                                 "voxel_compute": null, "overlay": null},
                       "geometry_notes": [], "determinism": {"kind": str, "delta": ...}}},
  "refusals": [{"stage": str, "code": str, "message": str}],
  "stub_frames": [shot_id],                 # never empty-silent: ATREEVIEWER_RENDERER=stub is visible
  "signed_off": bool,
}
```

Gate conditions, each a separate `check` so one failure names itself:

1. `renderer == "ViewerRenderer"` and `backend == "wgpu"`. A frame drawn by the placeholder may
   never sign off: `atreeviewer/cli/_stub_renderer.py` splats points and, by its own docstring
   (`:17-21`), "cannot prove a right" level selection. If `renderer == "StubRenderer"`, record the
   shot in `stub_frames` and fail the lane.
2. `pixel_evidence is true` (`controller.py:3356`) and the PNG exists with the requested size.
3. `items > 0` for every shot that claims geometry, and `vertices`/`indices` are not `None` -- the
   distinction 10.71 requires: `null` (nobody measured) is not `0` (measured empty).
4. `renderer_notes`: `frame`, `runtime`, `material` present and empty for a clean frame; a
   non-empty list is a **disclosed fallback** and must fail the lane with its own sentence.
   `voxel_compute` and `overlay` are accepted as `None` **only** when the stage never selected the
   compute backend and never enabled a layer -- which is exactly what the shipped frame reports:
   `{"frame": [], "runtime": [], "material": [], "voxel_compute": null, "overlay": null}`.
   Note for the implementer: `renderer.py:2427-2430` says "a clean frame of a loaded asset reports
   five empty lists", which the measured frame contradicts (two lanes are `null`). Either the gate
   asks for the lanes first (select compute, toggle a layer, then require `[]`) or that sentence is
   corrected; the gate must not be written against the sentence as it stands.
5. determinism per 4.2.
6. archive comparison per 4.4.

### 4.4 Coexistence with `BASELINE_WITHDRAWN` -- three states, not two

`BASELINE_WITHDRAWN` is currently `{}` (`tools/visual_acceptance.py:242`), and its docstring at
`:229-241` explains why it is empty: the one entry it had (`01_empty_viewport`) was re-archived from
a visible window, so the id went back into `BASELINE_SUBSET`. The machinery at `:1246-1260` already
does the right three things for a withdrawn id: it records `pixel_baseline.withdrawn[step_id]`,
adds it to `withdrawn_shots`, and **refuses to archive it under `--update-baseline`**
(`withdrawn_refused`).

The gate needs one more state, because two different things are being conflated by "withdrawn":

| state | meaning | archive action | gate result |
| --- | --- | --- | --- |
| compared | the shot shows the requirement and the archive is current | unchanged | PASS/DRIFT from `compare_images` |
| **withdrawn** | the archive pictures a state the product has been **ruled away from** (10.20-style case) | kept out of comparison permanently, reason in `BASELINE_WITHDRAWN` | not counted, printed as `withdrawn: <reason>` |
| **pending re-record** | the archive is stale because the **asset bytes changed** (this merge) | must not be archived until the freeze point; must not be compared either | `SKIP: pending re-record (stage 4)`, not a PASS and not a FAIL |

Today, measured on `93b3663` with `--only 02,03` and no `--update-baseline`, 3 of the 5 subset shots
could be compared and 2 of those 3 **drift beyond tolerance**:

| archive shot | measured against its archive | verdict |
| --- | --- | --- |
| `02_viewport_after_load` | `mean_abs 0.0`, `shift 0.0`, 1740243 sampled, method `numpy full`, mask applied | still valid |
| `02_hierarchy_outliner` | `mean_abs 0.3084` (under 0.5) but `shift_ratio 0.002733` vs ceiling `0.002`, `max_abs 255` | drift |
| `03_selection_single_viewport` | `mean_abs 1.8048` vs ceiling `0.5`, `shift_ratio 0.02235` (11x ceiling), `max_abs 139` | drift |

`01_empty_viewport` and `09_material_editor` were not produced by that limited run (`--only` excluded
their steps), so they are **not** certified either way here; the gate's first full pass must state them.

The two drifting shots are the two that show **asset content** (outliner rows, picked viewport), and
the asset changed under them: D representations 177 -> 165, bricks 51149 -> 34853, mesh rows
`[0,11,22]` -> `[0,7,14]` (section 2.1). `02_hierarchy_outliner` is byte-reproducible between runs, so
its drift is a content change, not flakiness. **Conclusion for the leader: these two are
`pending re-record`, not `withdrawn`.** Putting them in `BASELINE_WITHDRAWN` would be wrong on the
tool's own terms (the machinery refuses to archive a withdrawn id, so the freeze re-record could not
rewrite them without a second edit) and would erase the requirement they carry.

Recommended mechanism, smallest possible: a new module-level table next to `BASELINE_WITHDRAWN`, so
the state is declared where a reviewer can see it and nowhere else:

```
#: Ids whose archive is stale because the shipped bytes were re-baked, not because the requirement
#: was ruled away. Compared for information, never signed off, and --update-baseline may replace them
#: exactly once, at the freeze point (see docs/review/w3_merged_gate.md section 4.5).
BASELINE_PENDING_RERECORD = {
    "02_hierarchy_outliner": "tier D re-baked: 165 representations, mesh rows [0, 7, 14]",
    "03_selection_single_viewport": "tier D re-baked: picked viewport shows the new rows",
}
```

and in `record_baseline`, one branch immediately before the `BASELINE_WITHDRAWN` test at `:1246`:
compare if an archive exists, print the numbers, record `pixel_baseline["pending_rerecord"]`,
`pixel_baseline["pending_measurements"][step_id] = delta`, and **do not** add to
`pixel_baseline["failed"]` -- the drift is explained and the explanation is in the manifest.
`--update-baseline` at the freeze point must be the only thing that can move an id out of this table,
and a successful re-record must delete its row (the same discipline `:229-241` asks of a withdrawn
reason that goes away).

### 4.5 Failure message format

One line per stage, greppable, with the numbers and the ceiling on the same line, and never a
stack trace as the only content (`_trace_tail()` at `:864` stays in the manifest):

```
gate 03_selection_single_viewport FAIL drift   mean_abs 1.805 > 0.5, shift 2.235% > 0.200%, worst 139 of 255, 1740243 px sampled (numpy full), readout row [1169,15,1411,48] excluded 7986 px
gate 03_selection_single_viewport FAIL lane    renderer_notes.runtime says "voxel range declined by the compute pass", which is a fallback, not a frame
gate 03_selection_single_viewport FAIL device  renderer "StubRenderer" is a placeholder and cannot sign off a GPU stage
gate 03_selection_single_viewport FAIL repro   two renders of one state differ at 288 px outside the mask (x 1289..1327, y 25..39), so this archive is not reproducible
gate 02_viewport_after_load         SKIP  pending re-record: tier D re-baked (165 representations, mesh rows [0, 7, 14])
gate 02_hierarchy_tab               SKIP  retired: the hierarchy graph was deleted by ruling 10.36
gate 01_empty_viewport              SKIP  withdrawn: archived from the pre-10.20 viewport that held only #0a0a0a
gate summary FAIL 3 of 5 stages refused sign-off; device "NVIDIA GeForce RTX 4060 Laptop GPU (DiscreteGPU) via Vulkan" via wgpu; asset D 6567570 bytes sha256 3b...; budget 17.4 s of 200.0 s
```

Existing rules the messages must keep: `_ascii()` (`:794`) on everything printed, `check()` at
`:1212-1217` truncates its detail to 90 chars, and the manifest keeps the untruncated text -- so a
long explanation belongs in the manifest block, with the printable line carrying the numbers.

**Exit-code gap the gate must close.** Today `EXIT_OK = 0`, `EXIT_USAGE = 2`, `EXIT_NO_ENVIRONMENT = 3`,
`EXIT_NO_ASSET = 4`, `EXIT_BUDGET = 5`, `EXIT_CAPTURE_FAILED = 6` (`:134-139`), and a run whose only
problem was pixel drift exits **6** -- the same code as a fatal exception (I measured `rc=6` for the
clean `--only 02,03` comparison run, with `errors: []` in the manifest). An operator cannot tell "the
capture broke" from "the picture moved" from the code. Add `EXIT_BASELINE_DRIFT = 7` (or `EXIT_GATE_REFUSED`)
and return it when `errors == []` but `gpu_gate["signed_off"]` is false.

### 4.6 How to run it, and where it belongs in the sequence

```
py -X utf8 tools/visual_acceptance.py --asset <path> --budget 240 --json cache/gate.json
py -X utf8 tools/visual_acceptance.py --only 01,02,03,05,09 --budget 180 --json cache/gate.json
```

It belongs **after** the freeze-stage merges and **before** any archive re-record, i.e. as stage 4
gate 0, run twice: once comparing (read-only, must leave `tools/pixel_baseline` untouched -- assert
that in the manifest, the way `check 90 no archive is kept for a retired shot` already does), and
once, only at the freeze point, with `--update-baseline`.

### 4.7 Asset identity, so a pixel gate has a referent

`BASELINE_*` tolerances are calibrated against *bytes*, but the bytes are untracked (W3-7). Minimal
fix that stays inside this tool and one commit message: record `asset.bytes`, `asset.sha256`,
`format_version`, `container_version` and the four row counts (section 2.1) into the manifest block
of every gate run, and paste the same six lines into the freeze commit message. That is what makes a
future "this baseline was recorded against these bytes" claim checkable without putting 120 MB of
assets into git.

## 5. The minimal set that can be called "done"

Must be green, in this order, all of them cheap except the last two:

1. `py tools/check_ascii.py` -> exit 0 (currently 106 files clean).
2. `py tools/check_py310.py` -> exit 0 (currently 82 files clean).
3. `py tests/selftest.py --quick --quiet` -> exit 0. Today: 8 FAIL, all owned by dev5 per section 2;
   none of them needs a product change, so this is a pure test-side re-pin.
4. `py tests/selftest.py --quiet` -> exit 0 **and inside 10.8's budget**. Today this needs the 11
   re-pins, the `FallbackParityTest` comparison fix, and 12.7 s off the tier (or a ruled budget).
   Until someone decides the budget question, the honest claim is "the delivered tier does not run
   as delivered".
5. `py -X utf8 tools/_rename.py --gate` -> exit 0. Today exit 1 with `needing an action 119` and
   `kept but unexplained 46` (`cache/r3_rename_gate.txt`). 81 of the 119 are real work in
   dev4's fixtures, 38 are refusal-table rows that need ALLOWLIST entries (item R-1).
6. `py tests/selftest.py --full --quiet` -> exit 0, with the two intermittent empty-session
   `setUpClass` errors and the `test_ui_app` timing case explained or fixed (R-6).
7. GPU gate: `visual_acceptance` exits 0 with a `gpu_gate` block that shows `signed_off: true`,
   `renderer "ViewerRenderer"` / `backend "wgpu"`, and either `compared` or a stated
   `pending re-record` for each of the 5 subset shots.

Known limitations that can be *declared* rather than fixed, if the leader rules them:

* the shipped `.atree` files stay untracked; acceptance is reproducible only on a machine that has
  the bake, plus the hash lines recorded in 4.7;
* `docs/review/` keeps old-name vocabulary by design (`keep:review-record` 895 hits, `W-REVIEW` owner
  "reviewers"), and `docs/NAMING.md` 456 + 159 (`W-NAMING-DOC`, `W-NAMING-EXEC`) are tables and
  executor maps, not live vocabulary;
* `02_hierarchy_tab` stays `BASELINE_RETIRED` (`:214`, deleted by 10.36);
* the two `pending re-record` archives are not evidence until the freeze re-record;
* the placeholder renderer path (`--stub-renderer` / `ATREEVIEWER_RENDERER=stub`) stays test-only and
  never signs off a GPU stage.

What must **not** be claimed as done: "the pixel archive is current" (2 of 5 drift), "the two readers
are proved to agree" (the parity case cannot ask the question today), "G4 passes" (it exits 1), and
any statement that the delivered self test tier passes as shipped (it exits 3).

## 6. New items that need the leader's ruling

R-1. **G4 (the rename retirement gate) is red on the merged tree, and nothing runs it.**
`py -X utf8 tools/_rename.py --gate` exits 1: `hits total 2593 in 64 files`, `needing an action 119`,
`kept but unexplained 46`, `lines that change 111`. Decomposition from `--all` (parsed from
`cache/r3_rename_all.txt`, `file:line:disposition` section):
`tests/fixtures/synth_assets.py` 78 (`delete-symbol` 21, `rewrite-comment` 19, `rename-identifier` 16,
`rewrite-docstring` 10, `rename-dtype-name` 6, `rename-json-key` 4, `rename-message` 2 -- live
vocabulary such as `parts=7` at `:794`, `part_rows = cursor` at `:881`, `"parts": parts` at `:908`,
`def _bake_mesh_spec(part)` at `:1029`, and the message `"every part needs at least one voxel level,
got %s"` at `:846`);
`atreeviewer/cli/protocol.py` 21 -- **all** refusal tables (`:176-188` `RETIRED_WIRE_KEYS`,
`:249-256` `RETIRED_COMMAND_WORDS`), which are the ruling being *enforced*, not leaked;
`atreeviewer/ui/facade.py` 12 -- 9 table rows (`:655-663`), the refusal value (`:673`), 2 prose
comments (`:640`); `atreeviewer/ui/dock_manager.py` 4 -- `RETIRED_STORE_TOKENS` rows `:85-88`;
`tests/fixtures/synth_atree.py` 4 -- `RETIRED_SPACE_TOKENS` `:164` and comments `:1072-1074`.
So roughly 38 of the 119 need ALLOWLIST rows (a new `keep:refusal-table` kind, owner dev6/dev8), not
renames, and 81 need dev4's fixture renamed. Decision needed: refusal tables as a tolerated kind, and
whether `docs/NAMING.md`'s delivery claim gets corrected -- `:1149` says "**G4 ... 2039 hits with 0
actions in 60 files**", `:1453` (section 9.6, "the gates re-measured on the delivery") prints
`G4 exit 0, 0 actionable hits, in 60 files`, and `:1461` states "The actionable column stays 0." All
three are false on `93b3663`: 2593 hits in 64 files, 119 actionable, exit 1. The claim was true on
dev2's tree and the merge invalidated it -- the 4 extra files and all 119 actions come in with
dev/4-w3's two fixtures and dev/6-w3 / dev/8-w3's refusal tables.

R-2. **No suite runs G4.** `py tests/selftest.py --list` shows 15 suites and none of them shells out
to `tools/_rename.py`; `test_static_checks.py` forbids `tests/**` from spawning `tools/**` for the
visual tool and the rename gate has the same shape. Either the gate becomes a CI-stage command the
leader runs and pastes, or the allowlist table gets a static guard that *does* live in a suite.
Decision needed: who owns running it, per merge or per stage.

R-3. **W3-1 cannot be fixed without editing `tests/test_static_rules.py:1116`/`:1126`.** That guard
asserts `errors == sorted(errors, reverse=True)` with the message "representations must arrive coarse
to fine", and reads the end positionally (`finest = trimmed[-1]`). Both are the retired convention the
same merge ruled away (CONTRACT 10.80/10.81), and the case only passes because the fixture feeds it
the coarse-first reader. So the tree now contains a **green test that freezes the ordering 10.81
bans**, which is what blocks aligning `_fallback.py:1257`. Decision needed: dev5 edits the guard to a
value-based end (`model.coarsest_voxel`/`finest_voxel` through `_ladder_rows`), then dev1/dev6 align
the fallback; order matters, and it is one item, not two.

R-4. **Stale citations in `docs/FORMAT.md:1382-1389`** (item 7, "One refusal wording, landed") point
at `cli/_fallback.py:670-673` and `_fallback.py:1000-1004`; after the merge the sentences are at
`atreeviewer/cli/_fallback.py:684` (block `:679-686`) and `:1014-1019`. Owner dev8; a one-line fix, but
it is the document that tells the next reader where the refusal lives.

R-5. **Two `keep:annotated` hits in my own `docs/review/w2_checklist.md:331` are "unexplained"**
(`'mesh_owner_part'`, `'owner_part'`) -- `tools/_rename.py:49` says an unexplained keep fails exactly
like an action, so these two lines are part of G4's red and they are mine. I can fix them in a
`docs/review/` edit on request; flagged rather than silently patched because the gate table is
`tools/_rename.py`'s ALLOWLIST, outside my write scope.

R-6. **Two intermittent cases in the delivered tiers.** (a) The full tier's 2 `setUpClass` ERRORs on
`test_cli_empty_session.EmptySession*` -- reproduced in 1 of 2 passes, costing 18 cases; the message is
`an empty session must answer the frame verbs with a frame, got AssertionError: 'render 1280 800 ...'`
from `tests/test_cli_empty_session.py:255-285`, with the import-time warmup at `:1200` and the
`_join_warmup(timeout_s=60.0)` re-raise at `:326-342`. My isolated probes (`cache/r3_empty_probe.py`,
`cache/r3_empty_race.py`) did not reproduce it, and the harness truncates per-case notes to 200 chars
(`tests/harness.py:1416-1422`), which is why the note ends mid-sentence and no further cause is visible
from a JSON. **Treat as unverified risk, not a confirmed defect** -- the fix is to widen the note or
keep the full log, then re-run `--full` a few times. (b) one `test_ui_app` timing case flipped between
passes. Decision needed: is a flaky full tier allowed at the freeze, or does it become must-be-green?

R-7. **`tools/_v4survey.py:334-338` reads the archived v3 directory automatically.** Whenever
`args.dir` is unset it appends `os.path.join(cand, "2026.6.5")/*.atree`, so a survey run reaches the
bytes the user moved out of scope (README.md:74, ARCHITECTURE.md:166 say the old directory does not
participate in automation). `tools/_order_scan.py:272-273` gets this right (it enters `2026.6.5` only
when `layout == "v3"` is asked for). Owner dev2; small, but it is the one place in the tree where the
deprecated format is still read by default.

R-8. **The delivered tier's budget contradicts its own runtime** (62.7 s against 10.8's 50 s guard,
exit 3). Either the tier is allowed to take 62 s (ruling text changes), or work moves out of the
default tier, or the two extra `FallbackParityTest`/`RealAssetTest` cases that only exist because of
the re-bake get their cost cut. This is a scheduling decision, not a bug report, and it is the single
biggest obstacle to "done" in section 5.

## 7. What this pass did not prove

* It is a **measurement of one machine**: one RTX 4060 / Vulkan adapter, one Qt desktop, one copy of
  the untracked assets. The AMD 780M adapters that enumeration also shows were not driven, so no
  cross-adapter claim is made, and the drift numbers in 4.4 are this machine's numbers.
* The GPU gate was **specified, not implemented** -- I changed no product or tool file. Every
  interface name in section 4 is an existing one I read, except `determinism_probe`,
  `BASELINE_PENDING_RERECORD` and `EXIT_BASELINE_DRIFT`, which are proposals.
* `01_empty_viewport` and `09_material_editor` were not compared: `--only 02,03` did not produce them.
  The gate's first full pass must state those two.
* The 2 full-tier `setUpClass` ERRORs were **not reproduced** in isolation (R-6). No cause is claimed.
* I did not verify that the 46 "kept but unexplained" hits are all benign; I read the six refusal
  tables and the two `W-ENGLISH-*`/`W-REVIEW` row families, and 2 of the 46 are named in R-5, but the
  remaining 44 are unexamined rows in files I did not open.
* The re-pin table in section 2.1 is a measurement of row counts and byte sizes. It does **not**
  re-derive the semantic claims of `test_measured_truths` (owner maps, `element_material` spread,
  brick-mask consistency), so re-pinning numbers is not the same as re-proving the asset.
