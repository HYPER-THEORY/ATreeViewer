# W3 -- the real GPU acceptance gate, and the round-2 blind spots re-graded

Reviewer: dev2-side code review (reviewer: code review seat 2). Round-3 assignment from the team leader.
Baseline reviewed: `33abbc1` ("Merge dev/2-rename: retire the part and cluster vocabulary"), which
`git rev-parse --short HEAD` reports for the live checkout, so every command below ran against that one
tree. This review wrote only inside `docs/review/` (the two documents below) plus throwaway probes under
the gitignored `cache/` directory; `git status --porcelain` after the pass shows nothing else, no
tracked code, test or document outside `docs/review/` was touched, and nothing was committed or pushed.
The shipped `.atree` assets are not tracked at all (`.gitignore:1` is `assets/`), which is a finding,
not a clean-tree claim -- see W3-7.

## 0. How the numbers below were taken, and on what bytes

Every figure is a reply field of the product's own entry point, not an internal call:

```
py -m atreeviewer.cli --json-stdio        # verbs used: load / node draw / render / stats
```

Machine: Windows 10.0.19045 x64, Python 3.13.11 (`py`), wgpu 0.33.0. The device facts the product
reports for itself after one frame are
`adapter = "NVIDIA GeForce RTX 4060 Laptop GPU (DiscreteGPU) via Vulkan"`,
`gpu_backend = "Vulkan"`, `adapter_selection.path = "wgpu global default"`,
`sample_format = "rgba8unorm"`, `srgb_target = false`, `renderer_alpha_clip = 0.333`,
`debug_layers` all false (including `lod_sphere` and `representation_bounds`), and
`voxel_backend = "hardware"` / `voxel_granularity = "voxel"`. Enumerated adapters also include
`vulkan/AMD Radeon 780M Graphics` and `d3d12/AMD Radeon 780M Graphics`.
Default geometry cache ceiling in force: `geometry_max_bytes = 1073741824` (`1 << 30`,
`atreeviewer/render/geometry.py:1114`), no `ATREEVIEWER_*` override unless stated.

One trap in those facts, measured: `metrics.adapter`, `gpu_backend`, `sample_format` and
`adapter_selection` are **null until the first `render` of the session** -- a `stats` call issued
straight after `load` answers `adapter=None, gpu_backend=None` even though the session is healthy.
Any gate that reads the device identity must do it after at least one frame, or it will report a
missing adapter on a working machine.

The shipped assets were rewritten **today, mid-round** (`docs/review/v4_truth.md:27` says so and
the filesystem agrees), so a review number is meaningless without the bytes it came from:

| asset | file bytes | last write | sha256 (first 16) |
| --- | --- | --- | --- |
| A | 56686507 | 2026-12-13 15:51:49 | `20311c3d8aa70546` |
| B | 54330066 | 2026-12-13 15:59:32 | `71ad639df4ecf719` |
| C | 10462304 | 2026-12-13 16:05:36 | `06fea5620e634684` |
| D | 6567570 | 2026-12-13 16:07:40 | `80568f377664f445` |

All four prefixes match the table reviewer1 pinned at `docs/review/v4_truth.md:415-418`, and that
table's own row counts (2361 / 1573 / 1235 / 291) match the header counts below, so this review and the
ground-truth document are on the same bytes and agree on the node column.

Counts read straight out of the header + array table of those bytes
(`atreeviewer.core.container.read_container` then `array_views`; also `cache/tmp_counts.py`):

| asset | nodes | representations | voxel_representation_indices | instances | bricks | payload bytes |
| --- | --- | --- | --- | --- | --- | --- |
| A | 2361 | 1236 | 8888 | 1181 | 299451 | 75679092 |
| B | 1573 | 842 | 5656 | 787 | 253500 | 72576144 |
| C | 1235 | 637 | 4039 | 618 | 89597 | 13755860 |
| D | 291 | 165 | 920 | 146 | 34853 | 8734432 |

The CLI's own `load` reply agrees (A 2361/1236, B 1573/842, C 1235/637, D 291/165 nodes/reps,
`cache/tmp_frames.py`), as does `docs/review/v4_truth.md:27` ("`instances` and `nodes` are
unchanged: 1181/2361, 787/1573, 618/1235, 146/291").

Two more derived columns, because dev5 has to re-pin them and they are not header words
(measured through `container.array_views`, and the two routes agree on every asset):

| asset | voxel rows (flags==1) | mesh rows (flags==0) | voxels (num_voxels sum == brick mask popcount) | mesh triangles (num_tris sum) |
| --- | --- | --- | --- | --- |
| A | 1229 | 7 | 1582185 | 1916371 |
| B | 835 | 7 | 1412957 | 1916371 |
| C | 634 | 3 | 511397 | 213076 |
| D | 162 | 3 | 199227 | 213076 |

**Correction to the number set the leader handed out.** The triples given in the round-3 brief are
right for A and for the reps/vci columns everywhere, but the node counts for B, C and D are not
header counts: measured B = 1573 (not 1656), C = 1235 (not 1228), D = 291 (not 345). Three
independent checks say so, and they are worth recording because they also show how to arbitrate this
class of dispute:

* the header array table is read directly (`cache/tmp_counts.py`, re-run twice in this session) and
  answers 2361 / 1573 / 1235 / 291;
* the CLI's own `load` reply answers the same (`cache/tmp_frames.py`), and
  `docs/review/v4_truth.md:27` states "`instances` and `nodes` are unchanged: 1181/2361, 787/1573,
  618/1235, 146/291";
* the numbers 345, 1656 and 1228 do appear in `docs/review/v4_truth.md`, at lines 806, 1256 and 2331,
  in the **`owner_node` column** of section 14's "one row per instance" appendix (its header is
  `instance owner_node depth mesh_rep levels LOD0 last coarsest_value_rule`), and lines 806/1256/2331
  all fall inside that appendix's asset-A block, which runs from `:459` to `:1647`. A node count and a
  node index are different quantities.
* the decisive check: scanning every appendix row, the largest `owner_node` per asset is A 2360,
  B 1572, C 1234, **D 290**, and the row counts are 1181 / 787 / 618 / 146 -- exactly nodes-1 and
  instances. So an index of 345 cannot be a D node at all, because D's node ids stop at 290.

My own round-2 D row was stale in the other direction (reps 177 / vci 1504 / bricks 51149 were the
previous bake); the correct current D row is `nodes 291, instances 146, reps 165, vci 920,
bricks 34853, payload 8734432, mesh_positions 151558, mesh_indices 639228, triangles 213076,
voxels 199227`.

Where the stale pins came from, which is worth one sentence because it tells dev5 the block is a rename
job and not a re-derivation job: `docs/review/v4_truth.md:27` lists the round-2 bake's history as
"clusters 1263/869/649/**177** ... bricks 442037/395080/105922/**51149**, vci 13549/8803/6511/**1504**".
Those retired-vocabulary numbers are exactly what `tests/test_core_format.py:795-821`, `:966-992` and
`tests/test_cli_end_to_end.py:334-350` still assert under their new names, so the failing pins are the
*previous* bake's cluster counts that survived the rename -- see W3-4.

## 1. M1-M11 re-graded against 33abbc1

Statuses are the leader's three grades, written in ASCII because `tools/check_ascii.py`
rejects any byte above 0x7F in a markdown file: resolved = yuan yi jie jue, still open = reng ran
cun zai, transferred = yi zhuan yi. Evidence is the site that decides the status, not a re-quote
of the round-2 concern.

| id | status | evidence at 33abbc1 | owner now |
| --- | --- | --- | --- |
| M1 `tools/visual_acceptance.py` read retired keys | resolved | retired key literals in that file now measure 0 (`grep -cE '"(cluster|clusters|cluster_summary|parts)"' tools/visual_acceptance.py`), the unpack sites read `representation_index` (`:2973`, `:2996`, `:3105`, `:3108`, `:3131`, `:3140-3143`), and `py -X utf8 tools/_rename.py --gate` answers "gate: no actionable hits remain" | dev7 (closed); residue moved to W3-6 |
| M2 `tests/test_static_rules.py` is the cross-reader drift guard with no owner | still open, and worse | the guard does not run: both cases error with `AttributeError: 'dict' object has no attribute 'is_voxel'` (raised at `atreeviewer/core/model.py:61` through `atreeviewer/cli/controller.py:1289`/`:1293`); `:1116` and `:1126` still freeze the retired coarse-first positions. Meanwhile `controller.py:1286-1287` states as fact that "tests/test_static_rules.py compares this branch against the owner's answer node by node, so the copy cannot drift into a second opinion" -- the comment is the guarantee, and the guarantee is currently unwitnessed. Details W3-2, W3-4 | dev5 edits, dev1 fixes the product side, dev3 notified (leader's M3 assignment does not cover this file) |
| M3 `tests/selftest.py` dotted member probes | resolved | probes renamed to `AtreeResource.node_summary` / `representation_summary` / `default_representation` (`tests/selftest.py:264`), and the member exists (`atreeviewer/core/resource.py:903`); the `:122` / `:276` literals read `representations` / `lod_error` | dev5 + dev2 (leader's assignment stands) |
| M4 `atreeviewer/core/decode.py` docstrings citing a deleted name | resolved | `grep -rni cluster atreeviewer --include=*.py` = 6 hits, none in `core/decode.py`; all six are upstream builder record names (`_fallback.py:89,96,195`, `container.py:889,898,945`), exempt by NAMING section 7 | dev8 (nothing left to word-smith) |
| M5 the positional `(node, representation, kind)` triple across ui -> tools | resolved for the rename, still open as a wording gap | `atreeviewer/ui/viewport_tab.py:208` types it `List[Tuple[int, int, str]]` and `:1239-1240` says only "the outliner's (node, representation, kind) triples"; slot 1's meaning (`representation_index`, not list position) is pinned in NAMING 3.5 and used correctly by `tools/visual_acceptance.py:2973`, but the seam itself does not say so. No test covers the tuple's meaning | dev3 (one docstring line; `viewport_tab.py:1239`) |
| M6 `cluster_bounds` -> `representation_bounds` token spans | resolved | `grep -rn cluster_bounds atreeviewer tests tools --include=*.py` = 0; the user token is `representation_bounds` in `atreeviewer/cli/protocol.py:93`. The six remaining doc hits are the rename contract itself (`docs/NAMING.md:358,390,492,736,1010`) and the gap list (`docs/v4_gaplist.md:526`) | dev7 + dev3 (leader's assignment stands) |
| M7 the P4 "verified untouched" files had no certification | still open (tool-side, low) | `tools/_rename.py` gained the P4 rules (`classify`, `:558-754`) and markers (`KEEP_BEGIN`/`KEEP_END`, `:855-856`), but no artifact lists the files that were inspected and deliberately left alone; `status_text.py`, `theme.py`, `app.py`, `_deps.py` still pass only because the gate's own rule set excludes them | dev2 |
| M8 `_stub_renderer.py:332` argsort needs an exclusion note | still open (low) | the site is unchanged; it is a blit z-order, not a ladder. The numpy budget in `tests/test_static_rules.py:1864-1879` only watches `controller` sites (`MEASURED_SITES`), so the stub's `argsort` is invisible to that guard -- which is correct behaviour but is nowhere stated | dev6 (comment at the site), dev5 (one line in the budget docstring) |
| M9 pinned asset truth stale for all four shipped assets | still open | measured at 33abbc1: `tests/test_core_format.py:795-821` pins 177 reps (actual 165), `:966-992` pins 174 (actual 162 voxel rows), `:2721-2742` pins 177, and `tests/test_cli_end_to_end.py:334-350` `ASSET_D` pins `representations 177, bricks 51149, voxels 288735`, with prose at `:320-328` claiming `payload_size 10138608`, a `7663326` byte file and `3464820 voxel attribute records`. Against the bytes in section 0, the still-correct entries are `instances 146, nodes 291, mesh_vertices 151558, mesh_triangles 213076`; the replacements are **reps 165 (flags==0: 3, flags==1: 162), bricks 34853, voxels 199227, voxel_attribute records 2390724, payload 8734432, file 6567570**. The voxel figure is safe to pin because two routes agree on it: `sum(representations.num_voxels)` over the flags==1 rows and the popcount of every brick `voxel_mask` both give 199227, which is exactly the cross-check `:330-333` claims to rely on. 4 of the 10 quick failures are this block. Owner is dev5 with dev4 for `tests/fixtures/**`, and the block must be regenerated from those bytes, not edited by hand | dev5 (+dev4 for `tests/fixtures/**`) |
| M10 `docs/review/gen_v4_truth.py` is an unowned ground-truth generator | transferred | the generator is now tracked (`git ls-files docs/review/gen_v4_truth.py`), is 111645 B, was rerun today, and its output carries per-file sha256+mtime+size (`docs/review/v4_truth.md:416`) and a hard count equation (its section 11) | reviewer1 (author) owns it; dev5 owns the adoption decision, unchanged |
| M11 no assertion pins the retired-format refusal | still open | no fixture writes `format_version = 3` (`tests/fixtures/synth_atree.py:1981-1983` refuses any other value), and the two refusal tests use 2 and 1 (`tests/test_core_format.py:2666`, `tests/test_cli_end_to_end.py:4073`) with substring checks only. The sentence `format version %d is not supported, this build reads format %s` exists three times (`atreeviewer/core/container.py:328`, `atreeviewer/cli/_fallback.py:671`, `docs/FORMAT.md:1383`) and is asserted zero times | dev4 (fixture) + dev5 (assertions); proposal in section 4; the documents that still claim the two readers word this differently are W3-8 |

## 2. Defects found while re-grading (ordered by impact)

### W3-1 the fallback oracle publishes a ladder order that contradicts the core reader and the CLI grammar

* Where: `atreeviewer/cli/_fallback.py:1241-1258` (`FallbackResource.representations`), against
  `atreeviewer/core/model.py:638-656` and `atreeviewer/cli/protocol.py:52`.
* Trigger: any read of `representations(node)` through the oracle -- `tests/test_cli_end_to_end.py`
  `FallbackParityTest`, and any CLI session that actually runs the fallback reader.
* Problem, measured on the current bytes with product code only (`cache/tmp_fallback2.py`), node 5
  of asset D:

  ```
  core  = [(8, 0.001757, voxel), (9, 0.002573), (10, 0.003767), (11, 0.005515),
           (12, 0.008074), (13, 0.008881), (7, 0.0, mesh)]
  fall  = [(13, 0.008881), (12, 0.008074), (11, 0.005515), (10, 0.003767),
           (9, 0.002573), (8, 0.001757), (7, 0.0, mesh)]      SAME_ORDER=False
  ```

  i.e. the oracle sorts by descending `lod_error` (coarse first) while the shipped reader returns
  stored order (LOD0 finest first), which is what the CLI grammar advertises
  (`protocol.py:52`: "in stored order: voxel levels from LOD0 (finest), then the mesh appended").
  `core/model.py:646-648` states "There is therefore no sort here, and none may be added".
* Root cause: the sort predates ruling D and **both halves of its own justification are now false**.
  The docstring (`_fallback.py:1242-1249`) claims the sort happens "exactly as
  ``core.model.HierarchyIndex.representations`` does" -- that method says the opposite in as many
  words (`model.py:646-648`: "The stored order is non-decreasing in ``lod_error`` ... There is
  therefore no sort here, and none may be added"), and it claims the CLI's degraded copy "reads
  ``reps[0]`` as the coarsest level and ``reps[-1]`` as the finest" -- the degraded copy stopped
  reading positions this round (`controller.py:1279-1296` selects by value through dev1's helpers).
  So the only thing the sort still accomplishes is that the two readers answer differently.
* Consequence if left: `pick <list-index>` and the outliner row order invert between readers
  (`controller.py:1190-1191` says `index` is the row's place in that list and is what
  `pick <number>` resolves first), and the oracle silently stops being an oracle for ordering --
  exactly the class of drift M2 existed to catch. `FallbackParityTest` compares
  `node_voxel_representations` but never `representations`
  (`tests/test_cli_end_to_end.py:4366-4367`), so nothing notices.
* Minimal fix: drop the `order = sorted(..., key=lambda p: -lod_error)` pass
  (`_fallback.py:1255-1259`) and emit `node_voxel_representations` order, then rewrite that
  docstring to the stored-order rule. If dev6 wants to keep the sort for a reason, the reason has
  to be written into `FallbackParityTest` as an explicit, asserted difference -- not left as a
  silent disagreement.
* Owner: dev6 (round-3 container/_fallback). One assertion added by dev5.

### W3-2 the degraded `default_representation` crashes on its own row shape

* Where: raises at `atreeviewer/core/model.py:61` (`if not rep.is_voxel:`), called from
  `atreeviewer/cli/controller.py:1289` and `:1293` via `_coarsest_voxel` / `_finest_voxel`
  (`controller.py:271-288`).
* Trigger: a session that runs the bundled reader (`--fallback-reader`, `cli/repl.py:40-44`, or
  `ATREEVIEWER_FALLBACK_READER=1`, `controller.py:405`) -- that reader's rows are dicts
  (`_fallback.py:1241` returns `List[Dict[...]]`) -- and asks for the default representation of any
  non-leaf node. Reproduced without touching `tests/` (`cache/tmp_fallback2.py`):

  ```
  reader class = FallbackResource
  branch 0 RAISED AttributeError: 'dict' object has no attribute 'is_voxel'
  ```

* Root cause: `_voxel_end_by_error` reads attributes only, while the controller's own row helper is
  mapping-safe (`_rep_attr` accepts dicts, `controller.py:223-225`). The controller's dict-safe
  local copy `_voxel_endpoint` (`:244-268`) runs only when dev1's module is unimportable
  (`:274-278`, `:284-288`), so in the one configuration where the degraded path matters -- core
  model present, core resource absent -- the two halves of the same rule are mutually exclusive.
* Impact, stated honestly: on a normal install this path is unreachable, because `--fallback-reader`
  only *permits* the bundled reader when `atreeviewer.core.resource` is missing (measured: with the
  flag and a healthy install, `stats.backends.resource` stays `"core"`). So this is a latent crash
  in a shipped, opt-in code path plus two dead drift-guard tests, not a live product crash.
* Minimal fix: make `model._voxel_end_by_error` row-shape agnostic (use the same
  attribute-or-mapping read the controller uses), or convert rows in `controller._coarsest_voxel`
  before forwarding. Either way the choice must be one function, not two, or the drift guard has to
  be rewritten to build `RepresentationId` objects.
* Owner: dev1 (controller + model in the round-3 split). dev5 unblocks W3-4 test 2 once it lands.

### W3-3 the CLI's metrics answer null for counters the renderer already measured

* Where: `atreeviewer/cli/controller.py:4040-4090` (`metrics()`) versus
  `atreeviewer/render/renderer.py:1304-1306` and `RenderStats.as_dict` (`:494-502`).
* Trigger: `stats` after a frame. Measured on D (`cache/tmp_verify.py` printed the full key list):
  `renderer.stats()` publishes `draws`, `items`, `vertices`, `indices`, `materials`, `notes`
  (`renderer.py:494-502`, assigned at `:1304-1306` from the frame that was just drawn, e.g.
  `items=64 vertices=1500213` for the D R64 recipe), while `controller.metrics()` returns **28 keys,
  none of them** `items`, `draws`, `vertices`, `indices`, `materials`, `voxel_fallbacks`,
  `voxel_refused_ranges`, `voxel_witness_ranges`, `draw_rebuilds` or any `readback_*`. The keys it
  does publish are the byte and geometry-cache counters plus `voxel_backend` / `voxel_granularity` /
  `adapter` / `gpu_backend`.
* Impact for this round's deliverable: the acceptance tool cannot assert the structural facts
  contract 10.32 calls the assertion material. `grep -rn "voxel_fallbacks|voxel_refused_ranges"
  atreeviewer/cli/controller.py tools/visual_acceptance.py` = 0 hits, so a frame that silently
  switched voxel ranges to the hardware fallback is invisible at every boundary the team uses.
  `tools/visual_acceptance.py:3746-3757` reads only `frames/presented/last_ms/idle/pump/channel/
  overlay` out of `ui/viewport_tab.py:2797-2825`.
* Minimal fix: forward the existing keys in `metrics()` (six lines, no new measurement), and read
  them in `visual_acceptance.frame_counters`. Note for whoever writes the gate:
  `"items"` on every one of these surfaces is the **draw set**, not the drawn count
  (`controller.py:3116` `len(items)`, `renderer.py:1306` `len(self._items)`,
  `viewport_tab.py:2803` `len(self._items)`), so it cannot prove culling behaved -- see 3.2.
* Owner: dev1 (controller), dev7 (frame_counters).

### W3-4 the quick suite's 10 failures and 4 errors decompose into five causes, four of them stale pins

Measured with `py tests/selftest.py --quick` (47.94 s, 1142 cases, `cache/tmp_selftest_quick.txt`):
1128 pass / 10 fail / 4 error / 13 skip, which agrees with the leader's brief. Per suite:
`test_core_format` 9 fail + 2 error, `test_render_voxel` 1 fail, `test_static_rules` 2 error.
The `GuiLinkageTest.test_offscreen_window_starts_loads_and_closes  FAIL` line in that report's
appendix is a **default-tier ledger state**, not a failure of this run
(`test_cli_end_to_end` recorded 113 pass / 0 fail / 0 error / 4 skip, and the case passes standalone
in 3.47 s; under `ATREEVIEWER_SKIP_ASSETS=1` it skips). Causes:

1. retired counts pinned (4 cases): `test_core_format.py:795-821` and `:2721-2742` (177 vs 165),
   `:966-992` (174 vs 162), plus `test_cli_end_to_end.py:2598-2613` reading the `ASSET_D` block --
   dev5, together with M9.
2. error wording moved (2 cases): `test_core_format.py` `ErrorWordingTest.test_array_table_
   contradiction_names_bytes` and `test_the_contract_sentence_is_exact` still expect
   "... does not match the array table, which needs N bytes"; the reader now says
   "payload_size 7764 bytes **at header offset 16** does not match the array table **at offset 120**,
   which needs 527556 bytes". The added offsets are an improvement; the pinned sentence and the
   `docs` sentence it quotes are what moved -- dev2 (message owner) to confirm which text is
   contractual, dev5 to re-pin, dev8 if a doc sentence has to follow.
3. retired positional rule (3 cases): `HierarchyProjectionShapeTest.test_voxels_levels_pick_the_
   representative` (docstring "Coarse first for an interior node", `1 != 2`),
   `SyntheticHierarchyTest.test_default_representation_of_a_built_tree` (`[1, 2] != [2, 1]`),
   `StructureTest.test_mesh_rows_are_shared_by_leaf_nodes` (`[0, 7, 14] != [0, 11, 22]`) and
   `DefaultRepresentationTest.test_every_leaf_of_a_shipped_asset_owns_a_mesh_row`
   (`[0, 10, 19, 28, 36, 43, 50] != [0, 1, 2, 3, 4, 5, 6]`) -- all four assert an index sequence that
   only exists under the old coarse-first bake, i.e. they encode the ruled-away ordering, not a
   regression. Owner dev5, and the expectation must come from `docs/review/v4_truth.md` 10 rather
   than from arithmetic on positions.
4. dead private seam (2 errors): `test_core_format.py:4444` calls `mirror._parse(blob)`; the oracle
   renamed it to `_parse_header` / `_parse_payload` (`_fallback.py:623`, `:739`). One-line test fix
   for dev5; the header-symmetry guard is worth keeping, since it is what stops the oracle's
   validate-order drifting from `container.py:303-333`.
5. unreachable fixture (1 fail): `test_render_voxel.py:2130-2156`
   `test_real_asset_refuses_a_node_outside_the_tree` needs an illegal node->rep reference, and the
   current bake no longer contains one. This is not a stale pin and not a product bug: it needs a
   synthesised case. Owner dev4 (fixture) + dev5 (assertion); until then it should say so in its
   failure text instead of failing the suite silently.

### W3-5 three product comments point at a method that no longer exists

* Where: `atreeviewer/core/container.py:310` ("the oracle's copy in `cli/_fallback.py::_parse`"),
  `atreeviewer/cli/_fallback.py:1388`, `:1744`.
* Impact: a reader following the pointer finds nothing, which is how a symmetry rule gets
  "re-derived" wrongly later. Cosmetic but free to fix.
* Owner: dev6.

### W3-6 four legacy probes still read the retired vocabulary and two still read the archived v3 directory

* Where: `tools/_mip_scan.py:80`, `tools/_order_scan.py:42,157,273`, `tools/_v4survey.py:41,259,334`,
  `tools/_nvab.py:186,199` read `arrays["clusters"]` / `hdr['clusters']` / `r["cluster"]`
  (they account for 7 of the 57 retired-key literals left outside docs, counted per file:
  `_v4survey.py` 2, `_order_scan.py` 2, `_nvab.py` 2, `_mip_scan.py` 1. The other 48 are the rename
  tools themselves, `tools/_rename.py` 33 and `tools/_apply_naming.py` 15, which must keep them, and
  2 are the negative guards at `tests/test_cli_end_to_end.py:4360-4361`).
  `tools/_order_scan.py` and `tools/_v4survey.py` are also the only code outside comments that
  reaches `assets/yoshino_cherry_01/2026.6.5`, and `docs/v4_gaplist.md:14,355` still tells a reader
  to run them against it.
* Impact: the user ruled the archived directory does not participate in automation, so these
  commands either fail or quietly measure a format this build refuses. They are manual probes, not
  imported by tests, so nothing breaks -- but they are the residue that keeps the retired words
  alive in `tools/`.
* Minimal fix: mark each probe with the naming-keep marker
  (`tools/_rename.py:855-856`, `KEEP_BEGIN`/`KEEP_END`), delete or move them to
  `docs/review/`-referenced scratch, and take the two `2026.6.5` command lines out of
  `docs/v4_gaplist.md`. Owner: dev2 (gate tools) with dev8 for the doc lines.

### W3-7 the shipped assets are untracked, so no truth number in any document is checkable after a re-bake

* Where: `.gitignore:1` is `assets/`, so `git check-ignore -v assets/yoshino_cherry_01/Tree_Yoshino_
  Cherry_01_D.atree` confirms every shipped asset is ignored and `git ls-files assets/` is empty;
  `docs/review/v4_truth.md:27` documents four files rewritten at 15:51-16:07 today with the previous
  bytes gone.
* Impact: this round's whole disagreement about D's counts (leader 345 vs measured 291, my round-2
  177 reps vs measured 165) is a direct consequence -- nobody can diff the data. It also means the
  pixel archive and the count pins can drift apart with no red signal, since the only thing that
  records asset identity is reviewer1's own document. The drift reaches the product's own comments:
  `render/geometry.py:1101` still cites "2361 nodes, 1237 representations" as the measured corpus,
  and the current A bake has 1236 rows, so the sentence that justifies the 1 GiB budget is now off by
  one against data no one can check.
* Minimal fix: have `tools/visual_acceptance.py` write `sha256` + header counts into its manifest's
  `asset` block (today it writes `path`, `exists`, `bytes`, `source` only --
  `cache/visual_acceptance/visual_acceptance.json`), and have dev5's pin block carry the same hash
  so a re-bake fails loudly instead of quietly. Owner: dev7 for the manifest, dev5 for the pins.

### W3-8 four documents still report a refusal-wording divergence that the code no longer has

* Where: `docs/FORMAT.md:1382-1387` item 7, "**Two refusal wordings for one condition.** The version
  gate answers ... and the fallback answers 'not supported, expected one of [4]'
  (`atreeviewer/cli/_fallback.py:652-656`). No test pins either string." The same claim is repeated in
  `docs/NAMING.md`, `docs/v4_gaplist.md`, and it is what my own round-2 row for M11
  (`docs/review/w2_checklist.md:283`) quoted as the refusal message.
* Measured state at 33abbc1: the phrase `expected one of [4]` is **gone from the version gate** -- the
  only `expected one of` sites left in the code are unrelated messages
  (`materials.py:261` material model, `channels.py:216` channel name, `renderer.py:1728` voxel
  backend). Both readers now emit one sentence: `container.py:322-333` and `_fallback.py:666-673`
  carry the identical format string `"format version %d is not supported, this build reads format %s"`,
  and the stub probe above shows the two messages matching byte for byte including the file-name
  prefix. The fallback even documents the intent at `_fallback.py:660-661` ("The message quotes both
  numbers the way ``core.container.Header.validate`` does") and `:667-669`.
* Secondary defect in the same passage: the line citations have moved. `container.py:300-306` is
  `voxel_attribute_stride` and the start of `validate()`, not the version raise, which lives at
  `:322-333`; `_fallback.py:652-656` is the `num_materials` coercion plus the comment above the
  container-version check, not the format-version raise at `:670-673`.
* Impact: the divergence is the reason M11 was opened, and 10.82's "one frozen message shape" ask is
  recorded as unmet in four places while the product already meets it. A reader deciding whether to
  spend dev5's time on this therefore starts from a false premise, and anyone who does write the
  assertion against the quoted "expected one of [4]" text writes a test that cannot pass. It is also
  the only case in this list where the *absence* of a pin let a fixed defect keep a defect entry.
* Minimal fix: correct `docs/FORMAT.md` item 7 to "one wording, unpinned", retarget both citations to
  `container.py:322-333` and `_fallback.py:666-673`, and keep the item open only for the missing
  assertion (section 4). Owner: dev8 for the wording, dev2 as message owner to confirm the intent was
  deliberate rather than incidental to this round's rename.

### W3-9 a round-3 review script broke the python 3.10 gate, which the leader reported green

* Where: `py tools/check_py310.py` -> "Python 3.10 check FAILED: 3 finding(s) in 80 file(s)", exit
  status 1. The three findings are `docs/review/w3_census_axis.py:1`, `docs/review/w3_numbers_diff.py:1`,
  `docs/review/w3_numbers_probe.py:1`, each "missing 'from __future__ import annotations'". None of the
  three files is mine; `docs/review/w3_gate.md` and `docs/review/w2_checklist.md` produce no finding, and
  `py tools/check_ascii.py` ("ASCII check ok: 104 file(s) clean", exit 0) and
  `py -X utf8 tools/_rename.py --gate` ("gate: no actionable hits remain", exit 0) are green on the same
  tree.
* Trigger: the round-3 assignment itself. The leader's known state for this round lists "`check_ascii`,
  `check_py310`, `py -X utf8 tools/_rename.py --gate` green", so the gate turned red when these three
  scripts landed. Anyone who re-runs it now gets a failure and could spend the round chasing product
  code that has nothing to do with it.
* Root cause: `tools/check_py310.py` walks every `.py` in the repository, review scratch included, and
  requires the `from __future__ import annotations` header it enforces on shipped code. There is no
  exclusion for `docs/review/`, which is defensible (review tooling then stays shippable) but is stated
  nowhere, so a reviewer adding a probe has no way to know one more header line is required.
* Impact: a merge-blocking static gate is red for a reason unrelated to v4. No frame and no product
  behaviour is affected, but it invalidates the green-gates premise this round was briefed with, and it
  is the cheapest finding in this document to close.
* Minimal fix: add `from __future__ import annotations` as the first line of the three files, or have
  the gate owner scope `docs/review/**` out and record the exclusion in `AGENTS.md` -- not both. Owner:
  the three script authors; dev2 owns `tools/check_py310.py` under the round-3 split if the leader
  prefers the exclusion route.

Two things were checked and are correct, and are worth recording so nobody "fixes" them: the core
reader publishes the ladder fine-to-coarse without sorting
(`atreeviewer/core/model.py:638-656`, with the comment that forbids adding a sort at `:646-648`), and
both refusal paths now emit one identical sentence for a retired format version
(`atreeviewer/core/container.py:322-333`, `atreeviewer/cli/_fallback.py:666-673`) -- which is exactly
the divergence M11 was opened for and the reason W3-8 exists.

## 3. The GPU acceptance gate (final operational definition)

### 3.1 three definitions that cannot be used, each with the measurement that kills it

1. "a non-black frame". An empty draw set is not black. Measured, `node draw none`, D,
   640x480: `ok=True items=0 coverage=0.0 covered_pixels=0 foreground_levels=0
   mean_rgb=[88, 102, 116] max_background_deviation=1` (`cache/tmp_empty.py`). The gradient is
   camera-anchored and analytic (`controller.py:3696-3722`), so luminance says nothing. The correct
   primitives already exist: `covered_pixels`, `foreground_levels`, `pixels.coverage`, and
   `tests/harness.py:839-850` `assert_geometry_drawn(pixels, minimum=0.001)` which requires
   `coverage > minimum` **and** `covered_pixels > 0`.
   Do not hard-code the gradient's RGB either -- it is camera-anchored, so the endpoints differ
   between entry points. Measured: the CLI's default camera reports
   `background_top [115, 128, 139]` / `background_bottom [62, 78, 95]` (`cache/tmp_verify.py`), while
   the acceptance manifest's own `pixel_baseline.gradient_rule` records `top [189, 195, 199]` /
   `bottom [44, 62, 80]` for the CONTRACT 10.35 "level pose" in the GUI. Compare a frame against the
   `pixels` block of the same run, never against a literal from another entry point.
2. "draw items > 0". `items` is the draw set length everywhere it is published
   (`controller.py:3116`, `renderer.py:1306`, `viewport_tab.py:2803`), so it is a statement about
   the request, not about the frame. Measured with the camera pointed at an empty box
   (`camera focus 500 500 500 501 501 501`, 64 nodes drawn, `cache/tmp_cull.py`):
   `reply items=64, renderer items=64, draws=128, coverage=0.0, foreground_levels=0` -- the counters
   stay happy while nothing reaches the screen. The gate must use pixels to prove the frame and
   `items` only to prove the request.
3. "draw the whole asset". Not executable: the geometry cache ceiling is 1 GiB by default
   (`geometry.py:1114`) and the product documents ~10.5 MiB of buffers per node, ~24 GiB for asset A's
   full ladder (`geometry.py:1099-1107`). Measured now: the first 64 nodes of A alone occupy
   `geometry_live_bytes = 573156624` (53 per cent of the ceiling), D's 64 cost 219809596, and the
   full-subtree frame fails on C, B, A with
   `geometry upload failed for representation 7|10|19: GPUValidationError ... wgpuDeviceCreateBuffer,
   label = 'atree-verts-N'`. D's 291 nodes do fit. So "everything on screen" is a memory-budget test
   wearing a rendering test's clothes, and it is already covered deliberately by
   `tests/test_cli_vram_pressure.py` `FullSelectionPressureTest` (`:490-544`), which accepts the
   refusal and demands recovery.

### 3.2 evidence fields, and what each one is allowed to prove

Per frame, from the `render` reply: `ok`, `err` on failure, and in `data`: `backend`, `items`,
`vertices`, `indices`, `gpu_ms`, `ms`, `submit_ms`, `readback_ms`, `pixels.{coverage,
covered_pixels, foreground_levels, max_background_deviation, mean_rgb, signature,
foreground_signature, background_rows, top_row_rgb, background_top, background_bottom}`,
`geometry_notes`, `renderer_notes.{frame, runtime, material, voxel_compute, overlay}`.
From `stats`: `backends.{resource,renderer,python}`, `errors`, `last_error`, `renders`, `loads`,
`metrics.{adapter,adapter_selection,gpu_backend,sample_format,srgb_target,voxel_backend,
voxel_granularity,device_bytes_uploaded,vertex_bytes_uploaded,index_bytes_uploaded,
voxel_record_bytes_uploaded,geometry_live_bytes,geometry_max_bytes,geometry_uploads,
geometry_cache_hits,geometry_cache_stale,geometry_cache_entries,geometry_evictions,
geometry_evicted_bytes,frames,last_frame_ms,last_render_ms,last_submit_ms,debug_layers}` -- that is
the complete list, 28 keys, enumerated from a real run (`cache/tmp_verify.py`).

| claim | field | basis |
| --- | --- | --- |
| a real GPU device answered, not the CPU placeholder | `render.data.backend == "wgpu"`, `stats.metrics.gpu_backend` non-null, `stats.metrics.adapter` non-null, `stats.backends.renderer == "wgpu"` | measured with `--stub-renderer` on D: `ok=True backend='stub'`, `gpu_backend=None`, `adapter=None` **and the R64 frame still passes every pixel floor below** (`coverage 0.02692`, `covered_pixels 8271`, `foreground_levels 691`, `max_background_deviation 181`). Only the backend checks separate the two |
| the core reader answered, not the oracle | `stats.backends.resource == "core"` | contract 9.4; `--fallback-reader` is opt-in |
| geometry reached the screen | `pixels.covered_pixels > 0` and `pixels.coverage` above threshold | 0.0 exactly for an empty draw set; 0.031-0.052 for every recipe below |
| the picture is actually the asset, not one flat quad | `pixels.foreground_levels` | 35-47 for the root only, 77-247 for 64 nodes, 0 for nothing drawn. **Use it as a floor only**: the stub renderer measures 319-744 levels on the same frames because its placeholder quads are dithered, so an upper bound or a "more levels is better" ranking rewards the CPU path |
| the frame is not just the gradient | `pixels.max_background_deviation` | 1 measured on an empty draw set (dither only), 138 / 153 / 162 for D's three recipes, stable across two runs of this session |
| the frame is reproducible | `pixels.signature` equal across two renders at the same camera | measured equal on D, twice, for both `signature` and `foreground_signature`. The undrawn frame has its own constant signature (`366f92d5...`), so a drawn frame can also be checked for differing from it |
| nothing degraded on the way | `geometry_notes == []`, `renderer_notes.{frame, runtime, material} == []` | the note lanes are surfaced precisely for this (`controller.py:3133-3137`). Measured shape on a healthy D frame: `{"frame": [], "runtime": [], "material": [], "voxel_compute": null, "overlay": null}` -- assert the three list lanes are empty and leave the two nullable lanes out of the floor |
| the voxel path kept its backend | `metrics.voxel_backend == "hardware"`, `metrics.voxel_granularity == "voxel"` | measured on D. This is the only substitution fact `metrics()` does publish (W3-3), and it is a session-level value, not a per-frame one |
| the session raised nothing on the way | `stats.errors == 0` and `stats.last_error == ""` | measured `errors=0, last_error=''` after a clean frame; the counter is per session, so run one process per asset recipe set |
| the frame fits the budget it claims | `metrics.geometry_evictions == 0` and `geometry_live_bytes <= 0.75 * geometry_max_bytes` | measured 0 evictions and 573 MB live for the 64-node recipe at the 1 GiB default |

### 3.3 measured matrix (640x480, one CLI process per asset, `cache/tmp_gate3.py`)

Recipe R0 = `node draw all` (every root at its own level; 1 root here).
Recipe R64 = `node draw 0 1 ... 63` (first 64 node ids, each at its own level).
Recipe Rall = `node draw 0 subtree` (whole asset; kept here to show its cost, not as a gate).

| asset | recipe | ok | items | vertices | cold gpu_ms / ms | warm gpu_ms / ms | coverage | levels | maxdev |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| D | R0 | yes | 1 | 4464 | 138.5 / 1558.8 | 0.36 / 67.5 | 0.04326 | 47 | 138 |
| D | R64 | yes | 64 | 1500213 | 1.36 / 514.3 | 1.16 / 49.8 | 0.04760 | 247 | 153 |
| D | Rall | yes | 291 | 6495083 | 5.12 / 1425.8 | - | 0.05167 | 381 | 162 |
| C | R0 | yes | 1 | 6192 | 96.0 / 1571.2 | 0.47 / 54.9 | 0.04693 | 38 | 128 |
| C | R64 | yes | 64 | 1407592 | 1.40 / 450.3 | 1.15 / 52.1 | 0.05143 | 92 | 156 |
| C | Rall | **no** | - | - | - | - | - | - | upload refused, rep 7 |
| B | R0 | yes | 1 | 3816 | 94.6 / 1732.8 | 0.43 / 52.0 | 0.03130 | 35 | 125 |
| B | R64 | yes | 64 | 2916287 | 1.17 / 897.6 | 1.22 / 55.4 | 0.03786 | 94 | 149 |
| B | Rall | **no** | - | - | - | - | - | - | upload refused, rep 10 |
| A | R0 | yes | 1 | 3288 | 95.3 / 1584.6 | 0.34 / 48.3 | 0.03239 | 35 | 125 |
| A | R64 | yes | 64 | 3941414 | 1.16 / 1211.9 | 1.19 / 55.9 | 0.03923 | 77 | 149 |
| A | Rall | **no** | - | - | - | - | - | - | upload refused, rep 19 |

Independence check, and the reason the floors below can be trusted: the driver in section 3.4 was run a
second, separate time over all eight gate frames (`cache/gate_final.txt`, exit 0). Every pixel fact
reproduced the table above **exactly** -- coverage to the fifth decimal, `foreground_levels` and
`max_background_deviation` identically -- in a different process, minutes later, while the warm `ms`
figures moved by up to 20 percent (53.5 against 67.5 for D R0). Pixel evidence from this renderer is
deterministic across processes; timing evidence is not, which is why only the timings get generous
ceilings and the pixel floors are allowed to be tight.

Load wall time per asset through the CLI: D 18 s, C 23 s, B 106 s, A 78 s of `load_ms`
(`cache/tmp_frames_out.txt`), 4-11 s of end-to-end wall for the D-sized runs above. Note the two
counts the table separates: `items` is the request, `covered_pixels`/`levels` are the result.

Column provenance: the `ok`/`items`/`vertices`/timing/`coverage`/`levels` columns come from
`cache/tmp_gate3.py`; the `maxdev` column and the `geometry_live_bytes` figures come from a second
process per asset, `cache/gate_check.py`, whose full output is 3.4. Where the two runs report the
same field they agree exactly (`coverage` and `foreground_levels` matched on all eight
asset-recipe pairs that passed in both).

`cache/gate_check.py` full run, the eight frames this gate is calibrated on:

```
PASS D R0 items=1 coverage=0.04326 levels=47 maxdev=138 warm_ms=71.4 live=219809596
PASS D R64 items=64 coverage=0.04760 levels=247 maxdev=153 warm_ms=73.7 live=219809596
PASS C R0 items=1 coverage=0.04693 levels=38 maxdev=128 warm_ms=52.9 live=206710008
PASS C R64 items=64 coverage=0.05143 levels=92 maxdev=156 warm_ms=59.3 live=206710008
PASS B R0 items=1 coverage=0.03130 levels=35 maxdev=125 warm_ms=58.7 live=424562012
PASS B R64 items=64 coverage=0.03786 levels=94 maxdev=149 warm_ms=67.4 live=424562012
PASS A R0 items=1 coverage=0.03239 levels=35 maxdev=125 warm_ms=60.6 live=573156624
PASS A R64 items=64 coverage=0.03923 levels=77 maxdev=149 warm_ms=66.9 live=573156624
```

Every D row above was re-run in a second process (`cache/tmp_verify.py`) and reproduced exactly on
`coverage`, `covered_pixels`, `foreground_levels` and `max_background_deviation` for both recipes
(0.04326 / 13291 / 47 / 138 and 0.0476 / 14622 / 247 / 153). `signature` was only compared inside one
process (the first probe did not print it), so 3.4 requires cold-vs-warm equality rather than
cross-process equality. Timings did not reproduce (D root cold `gpu_ms` 138.5 then 78.8, warm `ms`
67.5 then 55.4), which is the reason 3.4 gates the warm frame and treats cold frame time as
information only.

### 3.4 the gate, paste-ready

Two recipes per asset. R0 proves "the device drew this asset's root with one item"; R64 proves
"the device drew 64 nodes of it, and the pixel variety scales with the draw set". Both fit the
default cache on every asset, so a pass needs no environment tuning.

```
# one asset, one process, both recipes; ASCII-only output
py -m atreeviewer.cli --json-stdio <<'CMD'
load assets/yoshino_cherry_01/Tree_Yoshino_Cherry_01_D.atree
node draw all
render 640 480 cache/gate_D_R0.png
render 640 480 cache/gate_D_R0_warm.png
node draw 0 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20 21 22 23 24 25 26 27 28 29 30 31 32 33 34 35 36 37 38 39 40 41 42 43 44 45 46 47 48 49 50 51 52 53 54 55 56 57 58 59 60 61 62 63
render 640 480 cache/gate_D_R64.png
render 640 480 cache/gate_D_R64_warm.png
stats
quit
CMD
```

Thresholds (all floors are the worst measured value divided by a stated margin; all are for
640x480 and must not be reused at another size, because coverage is size-relative -- at 64x64 the
same root frame measures 0.05859):

| check | R0 | R64 | margin as measured |
| --- | --- | --- | --- |
| `render.ok` | true | true | exact |
| `data.backend` | `"wgpu"` | `"wgpu"` | exact; `"stub"` is a gate failure (3.2) |
| `stats.backends.resource` / `.renderer` | `"core"` / `"wgpu"` | `"core"` / `"wgpu"` | exact |
| `items` | `== 1` | `== 64` | exact |
| `pixels.coverage` | `>= 0.010` | `>= 0.015` | 3.1x / 2.5x against the **worst asset** (B: 0.0313 / 0.03786); 4.3x / 3.2x against D |
| `pixels.covered_pixels` | `>= 3072` | `>= 4608` | 1 per cent of the 640x480 frame. Printed values: D 13291 / 14622 (`cache/tmp_verify.py`); for A/B/C the range 9.6k-13.3k and 11.6k-15.9k is `coverage x 307200`, derived rather than printed |
| `pixels.foreground_levels` | `>= 16` | `>= 48` | 2.2x / 1.6x against the worst asset (35 at R0 on A and B, 77 at R64 on A) |
| `pixels.max_background_deviation` | `>= 16` | `>= 16` | measured R0 125-138 and R64 149-156 across **all four assets** (`cache/gate_check.py`), against 0-1 undrawn; 7.8x margin at the floor |
| two renders, same camera | `signature` equal | `signature` equal | measured equal on D, twice: `898f4708dea4b47a...` for R0 and `03a28569b5ece8ba...` for R64 |
| `geometry_notes` / `renderer_notes.frame` | both empty lists | both empty lists | measured empty |
| `metrics.geometry_evictions` | `== 0` | `== 0` | measured 0 at the default budget |
| `metrics.geometry_live_bytes` | `<= 805306368` | `<= 805306368` | 75 per cent of the 1 GiB default. Measured at end of session, one process per asset, by the driver below (`cache/gate_final.txt`): D 219809596, C 206710008, B 424562012, A 573156624 -- so A is 53 per cent of the shipped ceiling and the tightest row here, with 1.4x headroom against this floor. Valid **only while `geometry_evictions == 0`**: with a 4 MiB ceiling the counter reads 9190396 live against `geometry_max_bytes` 4194304, so the cache is allowed to sit above its own ceiling and a bare `live <= max` assertion fails a healthy run |
| warm `ms` / warm `gpu_ms` | `<= 250` / `<= 50` | `<= 250` / `<= 50` | measured 46.6-67.5 / 0.34-1.55 over three runs of the eight frames. Gate the warm frame only: the cold `gpu_ms` for the same D root frame measured 138.5 then 78.8 in two runs of this session, so first-frame timings are compile noise |

Environment, stated so a failure is not ambiguous: leave `ATREEVIEWER_BACKEND` unset unless the
point of the run is adapter choice; `ATREEVIEWER_POWER_PREFERENCE` and `ATREEVIEWER_ADAPTER_INDEX`
(`atreeviewer/render/device.py`, selection reported as `metrics.adapter_selection.path`) belong to
the *hardware* gate, not to this one; do not set `ATREEVIEWER_SKIP_ASSETS=1` (it removes the
shipped-asset tier entirely, `tests/selftest.py` prints "shipped assets knowingly excluded");
`ATREEVIEWER_GPU_CACHE_BYTES` stays unset so the run measures the shipped default of 1 GiB
(`geometry.py:1114` for the constant, `:1132-1148` for the precedence argument ->
`ATREEVIEWER_GPU_CACHE_BYTES` -> `DEFAULT_MAX_BYTES`). Never run with `--stub-renderer`.

Three traps the first author will hit, all measured:
* a failed `render` carries its reason under the reply key **`err`**, with `data: {}`; there is no
  `error` key on that reply (`cache/tmp_gate.py` printed `error=None` until corrected).
* the CLI process exit code is non-zero when any command failed, so a driver that only checks
  `returncode` will report the whole run as failed on the intentional Rall refusal. Read `ok` per
  reply.
* `renderer_notes` lanes are not uniformly typed: on a healthy frame `frame`, `runtime` and
  `material` are lists and `voxel_compute` / `overlay` are `null`, but under `--stub-renderer`
  `runtime` came back `null` instead of `[]`. Use `not (notes.get("frame") or [])` rather than
  `notes["frame"] == []`, and never index a lane that may be absent.

Reference driver. The block below is the script that produced the `maxdev` column and the
`geometry_live_bytes` figures in 3.3 and 3.4 (`cache/gate_check.py`, untracked scratch, so this
document is its only durable copy; dev7 should land it under `tools/`). It has now been run twice, in
separate processes, and each time `py cache/gate_check.py D C B A` printed eight PASS lines and exited
0; the second run's output is `cache/gate_final.txt`, and its pixel facts are identical to the table in
3.3. The run above this paragraph was re-executed as the last step of this pass, on the bytes hashed in
section 0.
No new product surface is used: every assertion reads a reply field listed in 3.2.

Two limitations of the script as written, both stated so nobody is surprised later:
* the R0 expectation `items == 1` holds because each shipped asset has exactly one root node
  (`node draw all` draws every root at its own level). A multi-root asset needs the `drawn_count`
  from the `node` reply instead of a literal;
* `live` is read once, after both recipes, and compared against 0.75 GiB. On A that is 573156624 bytes,
  the tightest of the four: 1.4x below the floor, 1.87x below the shipped 1 GiB ceiling. A fifth asset
  twice A's density would exceed both, so the budget has to be stated per asset before the asset set
  grows.

```
"""GPU acceptance gate, as specified in docs/review/w3_gate.md section 3.4.

Run from the repository root:  py cache/gate_check.py D C B A
One CLI process per asset, two recipes each, every assertion on an externally
observable reply field.  Exits non-zero with the (tag, recipe, field) triple that
failed, so a red run says what to look at.
"""

import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
W, H = 640, 480
# recipe -> (draw command, expected items, coverage floor, covered_pixels floor,
#            foreground_levels floor)
RECIPES = (
    ("R0", "node draw all", 1, 0.010, 3072, 16),
    ("R64", "node draw " + " ".join(str(i) for i in range(64)), 64, 0.015, 4608, 48),
)
MAX_LIVE = int(0.75 * 1073741824)


def talk(cmds):
    proc = subprocess.Popen(
        [sys.executable, "-m", "atreeviewer.cli", "--json-stdio"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        cwd=ROOT, text=True, encoding="utf-8")
    out, err = proc.communicate("\n".join(cmds + ["quit"]) + "\n", timeout=1800)
    rows = []
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("{"):
            rows.append(json.loads(line))
    return rows, err


def check(tag):
    path = "assets/yoshino_cherry_01/Tree_Yoshino_Cherry_01_%s.atree" % tag
    cmds = ["load %s" % path]
    for _name, draw, _items, _cov, _pix, _lev in RECIPES:
        cmds.append(draw)
        cmds.append("render %d %d cache/gate_%s_%s.png" % (W, H, tag, _name))
        cmds.append("render %d %d cache/gate_%s_%s_warm.png" % (W, H, tag, _name))
    cmds.append("stats")
    rows, stderr = talk(cmds)
    load = [r for r in rows if r.get("cmd") == "load"]
    assert load and load[0].get("ok"), (tag, "load", load[0].get("err") if load else "no reply")
    renders = [r for r in rows if r.get("cmd") == "render"]
    assert len(renders) == 2 * len(RECIPES), (tag, "reply count", len(renders))
    stats = [r for r in rows if r.get("cmd") == "stats"][-1].get("data") or {}
    backends = stats.get("backends") or {}
    metrics = stats.get("metrics") or {}
    assert backends.get("resource") == "core", (tag, "reader", backends.get("resource"))
    assert backends.get("renderer") == "wgpu", (tag, "renderer", backends.get("renderer"))
    assert metrics.get("gpu_backend") and metrics.get("adapter"), (tag, "adapter", "environment blocker: no device facts after a frame")
    assert (metrics.get("geometry_evictions") or 0) == 0, (tag, "evictions", metrics.get("geometry_evictions"))
    live = metrics.get("geometry_live_bytes") or 0
    assert live <= MAX_LIVE, (tag, "live_bytes", live)
    for (name, _draw, want, cov, pix, lev), pair in zip(RECIPES, [renders[0:2], renders[2:4]]):
        cold, warm = pair
        for frame in (cold, warm):
            data = frame.get("data") or {}
            pixels = data.get("pixels") or {}
            assert frame.get("ok"), (tag, name, frame.get("err"))
            assert data.get("backend") == "wgpu", (tag, name, "backend", data.get("backend"))
            assert data.get("items") == want, (tag, name, "items", data.get("items"))
            assert (pixels.get("coverage") or 0) >= cov, (tag, name, "coverage", pixels.get("coverage"))
            assert (pixels.get("covered_pixels") or 0) >= pix, (tag, name, "covered_pixels", pixels.get("covered_pixels"))
            assert (pixels.get("foreground_levels") or 0) >= lev, (tag, name, "levels", pixels.get("foreground_levels"))
            assert (pixels.get("max_background_deviation") or 0) >= 16, (tag, name, "maxdev", pixels.get("max_background_deviation"))
            assert not (data.get("geometry_notes") or []), (tag, name, "geometry_notes", data.get("geometry_notes"))
            notes = data.get("renderer_notes") or {}
            for lane in ("frame", "runtime", "material"):
                assert not (notes.get(lane) or []), (tag, name, "notes." + lane, notes.get(lane))
        assert (cold["data"]["pixels"].get("signature") ==
                warm["data"]["pixels"].get("signature")), (tag, name, "signature not reproducible")
        assert (warm["data"].get("ms") or 1e9) <= 250, (tag, name, "warm ms", warm["data"].get("ms"))
        assert (warm["data"].get("gpu_ms") or 1e9) <= 50, (tag, name, "warm gpu_ms", warm["data"].get("gpu_ms"))
        print("PASS %s %s items=%s coverage=%.5f levels=%s maxdev=%s warm_ms=%.1f live=%d" % (
            tag, name, warm["data"].get("items"), warm["data"]["pixels"].get("coverage"),
            warm["data"]["pixels"].get("foreground_levels"),
            warm["data"]["pixels"].get("max_background_deviation"),
            warm["data"].get("ms"), live))


def main():
    failed = False
    for tag in (sys.argv[1:] or ["D", "C", "B", "A"]):
        try:
            check(tag)
        except AssertionError as exc:
            failed = True
            print("FAIL %s %s" % (tag, exc.args))
        except Exception as exc:  # noqa: BLE001 -- report, do not mask
            failed = True
            print("ERROR %s %s: %s" % (tag, type(exc).__name__, exc))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
```

### 3.5 the culling basis: the final operational definition

dev7's fragment ("strict sphere cull covers only 81/113, the bounding box 113/113") is a real number
from the right source, and it is not a pixel-coverage number. The source is
`docs/review/v4_truth.md` section 9 and its limits list:

* over every vertex of 113 sampled leaves, **113 of 113** leaves keep their transformed mesh
  vertices inside their own LOD sphere *within a 1e-3 absolute tolerance*, but only **81 of 113**
  do so with no tolerance; worst excess `+0.000824` world units, worst vertex-distance/radius
  `1.001307`;
* the leaf **box** scan held in 113 of 113 with worst shortfall `0.000000` world units;
* a sphere need not contain its own AABB corners at all -- 90 of 5460 node spheres do, worst corner
  distance 1.442 r -- so "sphere vs box corner" is the wrong test;
* reviewer1's own conclusion is "cull with a margin (about 1e-3 relative) and do **not** write an
  assertion that a node sphere contains all of its geometry", repeated at section 11's limits list.

Operational definition, and this is the ruling the gate should encode:

1. The gate counts **pixels against the camera-anchored background model**
   (`controller._frame_stats`, `controller.py:3691-3765`; `BACKGROUND_TOLERANCE = 6` at
   `controller.py:52`). No object-space set is part of the pass/fail rule.
2. The culling basis question is settled by what the product does, not by which volume is tighter:
   the renderer culls **world AABBs with an explicit margin** -- `world_aabb` / `world_aabbs`
   (`renderer.py:290-320`), `voxel_cull_bounds` (`:385-438`), `frustum_planes_for` (`:457-482`),
   applied at `:1867` (`drawn=hull`) and `:1875-1882`. `lod_sphere` is a debug overlay layer only
   (`protocol.py:93`). So the answer to "bounding box or strict culling sphere" is: **box, because
   the sphere is not a geometry bound on this bake** -- the 81/113 measurement is the proof that a
   strict-sphere cull would clip, and the 113/113 box result is the proof that the shipped basis is
   safe.
3. If an object-space expectation is wanted anyway (e.g. "these node boxes project onto the frame"),
   use node boxes with a >= 1e-3 relative margin and never `bounding_sphere` containment; the
   instance transform is not exactly a similarity (`v4_truth.md` section 9, residual shear ~1e-3),
   so an exact containment assertion fails on valid data.
4. The gate must not conclude "culling is broken" from a coverage drop while
   `renderer_notes.frame` carries the product's own half-cell-margin note ("voxel cull fell back to a
   half cell margin on a brick draw, whose boxes reach past it, so a representation may be culled
   while still on screen", `renderer.py:1870-1874`) -- that note is the documented approximation,
   and its presence means the frame said what it did.
5. Because no surface publishes a post-cull count (see W3-3), the only culling assertion available
   today is a pixel one: `camera focus 500 500 500 501 501 501` then render must give
   `covered_pixels == 0` / `foreground_levels == 0` (measured: `coverage=0.0, lev=0`), and `harness.
   assert_undrawn` (`tests/harness.py:853-855`) is the existing expression of it.

### 3.6 telling a product defect from an environment blocker

| observed | reading | evidence |
| --- | --- | --- |
| `render.ok=False`, `err` contains `no wgpu device (a missing driver or adapter is a failure, not a skip)` and `RenderDeviceError: no adapter for backend '<x>', available: vulkan/..., d3d12/...`, with `metrics.adapter` and `metrics.gpu_backend` null | **environment blocker** (driver/adapter), and per contract 9.4 it is a failure to report, not a skip to hide. Fix the machine or the env var; do not file a product bug | measured with `ATREEVIEWER_BACKEND=nope` (`cache/tmp_envcases.py`) |
| `err` contains `geometry upload failed for representation N: GPUValidationError ... wgpuDeviceCreateBuffer, label = 'atree-verts-N'` | **expected capacity refusal for that recipe**, documented at `geometry.py:36-39` and `:1099-1107`, and already an asserted behaviour in `tests/test_cli_vram_pressure.py:490-544`. Only a defect if it appears at a recipe this document measured as passing (R0/R64) | measured on C/B/A at Rall |
| `metrics.geometry_evictions > 0` and warm `ms` an order of magnitude above the table | **budget/pressure**, not a render bug. Measured: `ATREEVIEWER_GPU_CACHE_BYTES=4194304` on the R64 recipe still renders the identical frame (`coverage 0.0476`, `signature 03a28569b5ece8ba...` unchanged) but reports 127 evictions, 430428796 evicted bytes, `geometry_live_bytes 9190396` against that 4 MiB ceiling, and warm `ms 363.118` against 46.8 at the default. Because live can exceed max under pressure, the live-bytes floor is only meaningful when evictions are 0 | `cache/tmp_verify.py` |
| `render.data.backend == 'stub'`, or `stats.backends.renderer == 'stub'`, with `gpu_backend` and `adapter` null | **the run was mis-launched** with `--stub-renderer`; it is a harness bug. It is also invisible to pixels: the stub's D frames measure `coverage 0.0068 / 0.02692 / 0.04909` and `foreground_levels 319 / 691 / 744` for R0 / R64 / Rall, so at R64 it clears every pixel floor in 3.4. This is why the backend checks come first | `cache/tmp_stubcheck.py` |
| `items > 0`, `ok=True`, but `covered_pixels == 0` and `foreground_levels == 0` | **product defect or wrong camera**: the draw set resolved, nothing landed. This is the signal the gate exists for | measured with the far `camera focus` |
| `geometry_notes` non-empty, or `renderer_notes.frame` / `.runtime` non-empty | **product defect or silent substitution**: these lanes are the renderer's own admissions (refused voxel ranges, stale geometry, approximated cull) | `controller.py:3133-3137`, `renderer.py:1870-1874` |
| warm `gpu_ms` ~95-138 ms instead of ~0.3-1.5 ms on the *second* frame | shader/pipe compile did not finish or the device changed between frames; suspect the environment first, then a compile-cache regression | cold vs warm columns in 3.3 |
| `stats.backends.resource == 'core'` absent, or a `no asset loaded` answer after a `load` that looked fine | **load-layer defect**, everything downstream is void | `stats` verb, `backends` block |
| `selftest` reports a load witness stall above 1.60x | timings in any gate run from that window are not comparable; the pixel facts still are | `cache/tmp_selftest_quick.txt` TOTAL line: 1.73x stall at the end of the run |

## 4. M11 -- proposal for the retired-format ruling

Decision this encodes: format 3 is retired, the old directory
(`assets/yoshino_cherry_01/2026.6.5`) must not be read by automation, so a refusal test may not use
an archived file. The behaviour to pin is the one measured today, and it is already correct:

Two probes, both re-run in this pass:

```
# 1. a copy of asset D with bytes 8:12 = 3, through the CLI (cache/tmp_v3refusal.py)
load ok=False err='AtreeFormatError: <name>.atree: format version 3 is not supported, this build reads format 4'
info ok=False err="no asset loaded, run 'load <path>' first"

# 2. a header-only stub: 168 bytes, magic ATRE, cver=2 at 4, fmt=3 at 8, zeros elsewhere
core     AtreeFormatError | probe.atree: format version 3 is not supported, this build reads format 4
fallback AtreeFormatError | probe.atree: format version 3 is not supported, this build reads format 4
```

Guard order is magic -> container_version -> format_version, `container.py:312-333`.

Two properties make the fixture cheap, both measured with `cache/tmp_v3stub.py`:

* the refusal is **header-only**: a file of exactly `HEADER_SIZE` = 168 bytes whose payload_size is
  0 still answers with the format-version sentence, not with a "too short" or an lz4 error -- which
  is itself the assertion that the reader refuses before touching the payload;
* **both readers agree byte for byte**: `core.container.read_container` and
  `cli/_fallback.FallbackResource.load` produce the identical message
  (`container.py:328` and `_fallback.py:671`), and a file truncated below the header produces
  `file is too short to hold a 168 byte ATRE header (16 bytes)` instead, so the two failure modes
  are distinguishable.

Proposal, split as the leader asked:

1. dev4 -- fixture builder in `tests/fixtures/synth_atree.py`: a `write_v3_stub(path, *,
   container_version=2, format_version=3, header_size=168)` that writes magic `ATRE`, the version
   words at offsets 4 and 8 and zeros elsewhere, and nothing else. It must not import the v4 writer's
   version guard (`synth_atree.py:1981-1983` refuses any format but 4, and that refusal should stay).
   A 168-byte artifact is small enough to keep as a checked-in fixture too, if dev5 prefers a file
   over a generator; either way no path under `assets/` may be opened.
2. dev5 -- assertions, at both boundaries, pinning **text and exception type together**. The exact
   strings differ by entry point, measured:
   * header layer: `container.parse_header(stub_bytes)` raises `AtreeFormatError` with
     `str(exc) == "format version 3 is not supported, this build reads format 4"` -- **no path
     prefix**, because `parse_header(raw)` cannot know a file name;
   * reader layer: `container.read_container(path)` raises the same type with the name prefixed:
     `"probe.atree: format version 3 is not supported, this build reads format 4"`
     (`read_container` adds `"%s: %s" % (path.name, exc)`, verified in `container.py`), so an
     assertion written against one form fails on the other. Pin both forms explicitly rather than
     using `assertIn`, and assert the *arity*: the sentence must contain both `3` and `4`, since the
     comment at `container.py:323-326` makes naming both numbers the reason it exists;
   * CLI: `load ok=False`, `err` ==
     `"AtreeFormatError: <name>.atree: format version 3 is not supported, this build reads format 4"`,
     `data == {}`, and a following `info` and `node drawn` both answering
     `"no asset loaded, run 'load <path>' first"` with `data == {}` -- measured, on a **4096-byte
     truncation** of asset D, which is itself the proof that the version check precedes any payload
     read. `stats` after that session answers top-level `loaded=""`, `loads=0`, `renders=0`,
     `tabs=0`, `errors=3`, `last_error=""`, and `state.drawn_count=0` with `state.drawn=[]` (note the
     path: `drawn_count` is inside `data.state`, not on `data`), so
     a refusal leaves the session structurally empty rather than half-loaded. Do **not** assert on
     `last_error` here: it stays `""` even though `errors` counts 3, because the refusal is answered on
     the reply itself and never reaches the session's last-error slot -- measured;
   * parity: the same stub through `_fallback.FallbackResource.load` (a classmethod at
     `_fallback.py:617-619` that forwards to `__init__`, so either call form raises) must raise
     `AtreeFormatError` with the same prefixed sentence -- re-measured byte for byte against the core
     reader in this pass: both answer
     `"probe.atree: format version 3 is not supported, this build reads format 4"`, so the oracle
     cannot drift from the reader it exists to check;
   * ordering: one case with `container_version` set to a wrong value **and** `format_version = 3`,
     asserting the container-version message wins, which is what pins `validate()`'s order rather
     than the wording alone.
3. Also for dev5: today's `assertIn("1", err)` (`tests/test_cli_end_to_end.py:4075`) is a weak pin
   -- any digit in the file name satisfies it. Replacing it with the exact sentence is part of this
   item, not new scope.
4. dev8: `docs/FORMAT.md:1383` already quotes the sentence, so the doc side needs no change; what it
   should gain is one line saying the archived directory is deliberately not a test input (the ruling
   is currently only in `docs/ARCHITECTURE.md:166` and in `docs/NAMING.md:1260` as an open question
   that the user has since answered).
5. dev5, and this is the part that makes the ruling enforceable rather than aspirational: a static
   case asserting that **no file under `tests/` contains the literal `2026.6.5`**. Measured today that
   holds (`grep -rn "2026.6.5" tests --include=*.py` is empty; the only two code hits are the
   explanatory comments at `atreeviewer/cli/_fallback.py:49` and `:657`, which name the directory to
   say it must not be read). Without such a case, the next person who needs a format-3 file adds
   `assets/yoshino_cherry_01/2026.6.5/...` to a test and the suite goes green while the user's ruling
   is silently inverted -- which is the same failure shape as M1, and the reason M11 is worth a test
   rather than a comment.

## 5. Pixel baseline rebuild: what must be rebuilt, and when

The archive is `tools/pixel_baseline/*.png`, five ids recorded and three of them compared
(`BASELINE_SUBSET`, `tools/visual_acceptance.py:272`), all written 2026-12-12 12:40-12:41, with
`BASELINE_WITHDRAWN` (`:350`) holding the other two -- so the gate is three ids today.

Facts that decide the timing, read out of the last green run's own manifest
(`cache/visual_acceptance/visual_acceptance.json`, `ok=true`, `generated_utc 2026-12-12T06:00:30Z`):

* `pixel_baseline` recorded `compared 5`, `failed 0`, `missing 0`, `archived 0`, `masked 3`,
  `update false`, `withdrawn {}`, `retired {"02_hierarchy_tab": "the hierarchy graph was deleted by
  ruling 10.36"}`, and `results` = ok for all five ids. That is the state the team currently believes
  is a passing reference.
* the same manifest's `asset` block is `{"path": ".../Tree_Yoshino_Cherry_01_D.atree", "exists":
  true, "bytes": 6561763, "source": "facade.assets_dir()"}`. The D in the workspace is **6567570**
  bytes, sha256 `80568f377664f445`, written 2026-12-13 16:07:40. The archive and the asset are
  provably not the same data.
* the manifest contains the string `sha256` **zero times** (counted over the whole file), so the tool
  cannot tell a re-bake from a regression: it compares pixels and reports drift (W3-7).
* `environment` does carry `python 3.13.11`, `qt_version 6.11.2`, `qt_qpa_platform "(unset)"`,
  `visible_desktop true`, `screens [{name TL140ADXP02-0, geometry [0,0,1463,914], device_pixel_ratio
  1.75}]` -- so the machine half of attribution already exists, and the asset hash is the only
  missing piece, fingerprinted in-tree at `docs/review/bake_manifest.md` (the tool checks none).
* `DEFAULT_ASSET_NAME` is `Tree_Yoshino_Cherry_01_D.atree` (`tools/visual_acceptance.py:232`), so a re-bake of D moves
  `02_viewport_after_load`, `03_selection_single_viewport`, `02_hierarchy_outliner` and
  `09_material_editor` together; `01_empty_viewport` is asset-independent (it is the gradient, and
  `BASELINE_WITHDRAWN`'s comment records why it came back).
* `02_hierarchy_outliner` is the id whose badge text depends on NAMING Q10, and the outliner's
  representation ordering depends on ruling D plus W3-1 -- an outliner rebuilt while the two readers
  disagree about ladder order is a baseline of a state nobody can reproduce.
* tolerances are calibrated, not invented, and they are far tighter than this round's GPU gate:
  `BASELINE_MAX_SHIFT_RATIO = 0.002` (`:225`) was set from "two desktop runs of one build on this
  machine differ by at most 0.015 per cent of pixels (02_viewport_after_load, 385 of 2 555 840)",
  thirteen times headroom, and `BASELINE_MAX_MEAN_ABS = 0.5` (`:231`) from a measured worst case of
  0.012, forty times headroom. `BASELINE_CHANNEL_SPAN = 32` (`:218`) is font hinting and the live HUD
  row. The consequence for this document: the pixel archive is a **"did anything at all change"**
  instrument at roughly 0.02 per cent, while section 3's gate is a **"did the GPU really draw this
  asset"** instrument at 1-5 per cent coverage. They are not substitutes, and passing one says nothing
  about the other -- which is why section 5 insists the GPU gate land first and the archive be
  rebuilt after the naming settles, not instead of it.
* the archive currently holds exactly the five subset PNGs and no `02_hierarchy_tab.png`
  (`ls tools/pixel_baseline`), which matches `BASELINE_RETIRED`'s note that the retired graph's
  picture is kept out of the directory on purpose.

Prerequisite order, and why rebuilding earlier is wrong:

1. W3-1 (oracle ladder order) and W3-2 (degraded rule) land, so `representations` means one thing.
   Rebuilding before this freezes a frame whose outliner row order depends on which reader answered.
2. dev5/dev4 land the count pins regenerated from the bytes in section 0 (M9), so the suite and the
   archive agree about what asset they are describing. Rebuilding before this produces a green
   archive plus a red suite, and the team then has to choose which one it trusts.
3. naming copy settles: Q10 badge text, the D02/D03 LOD0-is-finest strings, and D13's overlay note
   wording (`docs/NAMING.md:492`). `02_hierarchy_outliner` and `09_material_editor` are text
   baselines; a name change after re-archiving costs a second rebuild and, worse, teaches the team to
   treat `--update-baseline` as a reset button.
4. the acceptance run's environment is written down (adapter, `visible_desktop`, Qt version,
   window size, and now the asset sha256) into the manifest, per W3-7 -- otherwise the archive is
   once again unattributable. `cache/visual_acceptance/visual_acceptance.json` shows the fields the
   tool already captures (`environment.qt_version`, `screens`, `visible_desktop`); the asset hash is
   the missing one.
5. only then: `py tools/visual_acceptance.py --update-baseline` for the four asset-dependent ids,
   on the same machine and window size as the tolerance calibration above, and a note in the commit
   naming the asset hashes the archive belongs to. `--allow-offscreen` stays a debug flag: it never
   signs off (`tools/visual_acceptance.py:621`, and the `--update-baseline` mode is the only writer of
   the archive).

Why not now, in one line each: the bytes under the archive are gone; the naming is still moving;
the two readers still disagree about ladder order; and the tool cannot tell any of that apart from a
rendering regression, which is precisely the false alarm the round-2 checklist predicted for M1.

## 6. What this pass did and did not verify

Re-verified inside this pass, more than once where it mattered:

* the asset identity table, every count in section 0, and the derived voxels/triangles columns --
  header read twice (`cache/tmp_counts.py`) and cross-checked against the CLI `load` reply and
  `v4_truth.md:27`;
* the gate itself: `py cache/gate_check.py D C B A` passed all eight frames on the first try, and D's
  frames were then run a third time (`cache/tmp_verify.py`) with identical pixel facts;
* the four environment cases that section 3.6 relies on: `ATREEVIEWER_BACKEND=nope` (error text
  quoted verbatim), `--stub-renderer` (all three recipes, `cache/tmp_stubcheck.py`),
  `ATREEVIEWER_GPU_CACHE_BYTES=4194304`, and the far-camera empty frame;
* the static gates, re-run after every edit to these two documents: `py tools/check_ascii.py` ->
  "ASCII check ok: 104 file(s) clean", exit 0; `py -X utf8 tools/_rename.py --gate` -> "gate: no
  actionable hits remain", exit 0; `py tools/check_py310.py` -> exit 1 with three findings, none of them
  in this reviewer's files, recorded as W3-9;
* the appendix arbitration in section 0 (max `owner_node` per asset, row counts per block).

Not verified, deliberately or because this reviewer cannot:

* **no product code was changed**, so W3-1..W3-9 are proposals with measured trigger conditions, not
  fixes, and nothing here was submitted for anyone's approval.
* the probe scripts that produced these numbers live under the gitignored `cache/`
  (`gate_check.py`, `tmp_gate3.py`, `tmp_verify.py`, `tmp_stubcheck.py`, `tmp_cull.py`, `tmp_empty.py`,
  `tmp_v3refusal.py`, `tmp_v3stub.py`). They are reviewer scratch, not shipped tooling: they will vanish with the directory,
  and the only copy of the gate driver that survives review is the full text quoted in section 3.4.
  Whoever owns the gate (dev2 per the leader's split) should move it to a tracked path.
* `py tools/visual_acceptance.py` was never run: it needs a visible desktop session and a real run
  would write into `cache/visual_acceptance` and could touch `tools/pixel_baseline` with
  `--update-baseline`. Everything in section 5 is read from its source constants and from the
  archived manifests, not from a fresh run.
* the gate floors are from **one machine, one adapter, 640x480, one build**. Coverage is
  size-relative -- the same D root frame measures 0.05859 at 64x64 -- so the numbers must be
  recalibrated if the gate ever runs at another resolution, and `ATREEVIEWER_ADAPTER_INDEX` /
  `ATREEVIEWER_POWER_PREFERENCE` were left unset throughout, meaning an iGPU-only machine may land
  elsewhere on the timing rows (the pixel floors should hold; the warm `ms` ceiling is the fragile
  one).
* the R64 recipe's node ids are the **first 64 of a preorder walk**, chosen because it is stable and
  cheap, not because those nodes are semantically interesting. On a tree with a different shape the
  same prefix could cover more or less of the frame; the floors carry 2.5-3.2x headroom against
  exactly that risk, and the `items == 64` check is about the request, not the geometry.
* no cold-frame timing is published as a threshold, because the same D root frame measured
  `gpu_ms` 138.5 then 78.8 in two runs. The warm figures (46.8-73.7 ms) were stable enough to gate.
* whether `docs/CONTRACT.md` 2/9.5 still matches the array-table error wording (W3-4 cause 2) is not
  adjudicated here -- that is dev2's call as message owner, and I am deliberately not choosing which
  of the two sentences becomes the pinned one.
* `tests/test_render_voxel.py:2130-2156` (W3-4 cause 5) is reported as "no legal data exercises it"
  from the current D bake only; A/B/C were not scanned for an illegal node->representation reference.
* the 113/81 sphere and 113/113 box figures in section 3.5 are reviewer1's measurements on these
  bytes, quoted from `docs/review/v4_truth.md` section 9; this pass did not re-derive them.
* the M11 refusal text was measured on a **temporary** copy of D with bytes 8:12 rewritten
  (`cache/tmp_v3refusal.py`, `cache/tmp_v3stub.py`). No checked-in fixture produces a format-3 file
  today -- that is precisely what the proposal asks dev4 to add, so section 4's expected strings are
  the behaviour of the current readers, not yet an assertion anyone can run.
* W3-2's reachability claim ("only when `atreeviewer.core.resource` is absent") was established by
  reading `controller.py:405` and `repl.py:40-44` and by measuring that a healthy install keeps
  `backends.resource == "core"` even with `--fallback-reader`. It was not tested against an
  environment where the module is genuinely missing, so the crash is demonstrated at the helper level
  rather than end to end.
