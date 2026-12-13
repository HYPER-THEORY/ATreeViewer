# W3 rename audit 2 - re-test of the fourteen residuals, baseline regeneration, gate coverage, reader parity

Reviewer: reviewer1 (1 hao code reviewer). Round 5 / S3-R1.
Baseline under review: `main` HEAD `93b3663` ("fix(review): give the round-3 probe scripts
the 3.10 future import"), which contains `b543ab1` (my round-4 report), `d78c96c`
(Merge dev/8-w3), dev6's fallback restore and dev1/dev3/dev4's wave-3 stage-2 work.
Scope discipline: this round I wrote or modified only files under `docs/review/`
(`w3_rename_audit2.md`, `w3_reader_parity.py`, `w3_reader_order.py`, `gen_v4_truth.py`, and the
regenerated `v4_truth.md`). No product code, no tests, no other docs, no commit, no push, no
branch switch, no `pytest`. Interpreter `py` (3.13.11). Project guards are re-run after the last
edit and their counts are in the closing section.

## 0. Verdict in one paragraph

Seven of my fourteen residuals are closed - six fixed in code and verifiably so, one closed
by your ruling. Seven are open. Five of those seven are the same class: numeric pins in tests that
describe the *previous* bake. Of the remaining two, one is the inverted docstring you asked me to
re-check, and the other is not one item but three symptoms of a single convention the tree still
writes two ways: the direction of a voxel ladder. Followed from those two failing tests, the
convention turns up in a place this round did not set out to look, and that is the finding I would
put first: on the *legal* shipped bytes the two readers hand the CLI the same representation ids in
the opposite order (146 of 291 nodes on D, 1181 of 2361 on A), with every LOD label mirrored, while
`atreeviewer/cli/_fallback.py:1262` states that it behaves "exactly as" the core reader
(section 5; `docs/FORMAT.md` 9 tracks the divergence as open but nothing measures it).
Task 2 is done: `docs/review/v4_truth.md` was regenerated from the current bytes with the
lexical revision in the generator itself; the document changed 51 of 3223 lines, its
numeric payload is provably untouched, and its sha256 moved from
`6d13373b938c3119edc3cb73d8cf1bf708983f14064f5f6423820524169cafa4` to
`02983516a5c4d74d669bd8b9e9f45c16ca984d0714ac0345b6b42766cb1d753d`. Task 3 found the gate
hole and, next to it, a bigger fact the round-4 plan did not assume: the gate is RED on
`93b3663` with 119 actionable hits, none of them mine. Task 4 measured the two readers on
16 identical illegal containers: they refuse with byte-identical type and message in
16/16 cases, but that parity is *not* what the shipped suite measures under `--quick`,
because `FallbackParityTest` skips when assets are skipped - and, as just said, on legal
input the two readers do not agree at all.

## 1. Re-test of the fourteen residuals

Classes: A = stale numeric pin, B = code that ignores the documented rule, C = wording
disagreement between code and docs, D = test that pins a wrong value, E = fixture/ordering
defect, F = side effect of a rename, G = convention not yet chosen. Column "state" is the
state on `93b3663`, measured, not inferred.

| # | item | state on 93b3663 | evidence |
|---|------|------------------|----------|
| 1 | `container.py` payload mismatch text longer than FORMAT.md allows | **fixed (C)** | `atreeviewer/core/container.py:381` is the short refusal; `atreeviewer/cli/_fallback.py:747` now emits the same string; measured verbatim-equal in section 4 below |
| 2 | `_fallback._parse` had been emptied, so fallback refused everything | **fixed (B)** | `atreeviewer/cli/_fallback.py:610` `load` -> `:615 _parse` -> `:636 _parse_header` / `:752 _parse_payload`; my 16-case probe decodes real headers through it |
| 3 | `ui/facade.py` accepted the retired wire key `cluster` | **fixed (B)** | `atreeviewer/ui/facade.py:630-673`: `REPRESENTATION_KEYS`, `RETIRED_ROW_KEYS`, `RETIRED_ROW_VALUES = {"space": {"part": "local"}}` refuse it; `tests/test_render_voxel.py:2379` pins the refusal |
| 4 | `model.py` raised a bare `TypeError` with no reason string | **fixed (B)** | `atreeviewer/core/model.py:92 raise TypeError(reason)`, the reason coming from `ladder_row_error` at `:49` / `:90` |
| 5 | dock-manager store tokens accepted the retired spellings | **fixed (B)** | `atreeviewer/ui/dock_manager.py:84-88 RETIRED_STORE_TOKENS`, enforced at `:108` and `:119` |
| 6 | retired wire keys and command words were not refused | **fixed (B)** | `atreeviewer/cli/protocol.py:175-189 RETIRED_WIRE_KEYS` (13 entries, `cluster`/`clusters`/`voxel_clusters`/`mesh_cluster`/`voxel_cluster_indices`/`mesh_cluster`/`cluster_count`/`cluster_summary`/`published_cluster`/`voxel_cluster`/`cluster_bounds`/`part`/`parts`), `:248-256 RETIRED_COMMAND_WORDS` (8 entries); enforced at `:210` and `:232` |
| 7-11 | five stale numeric pins: `voxel_rows` 1222/828/631/162 (real 1229/835/634/162), `vci_entries` 13549/8803/6511/1504 (real 8888/5656/4039/920), per-part sums 460903/408701/111334/53778 (real 1582185/1412957/511397/199227), `num_bricks` sums 442037/395080/105922/51149 (real 299451/253500/89597/34853), brick/voxel equality 3/3/2/2 (real 0/0/0/0) | **unfixed (A)** | these are the numbers in the committed `tests/fixtures/synth_assets.py` census and the derived pins; the bytes were re-baked on 2026-12-13 (15:51-16:07) and my baseline records the new values in `docs/review/v4_truth.md` section 2 |
| 12 | fixture ordering: a synthetic asset was written before the header layout was asserted | **unfixed (E)** | `tests/fixtures/synth_assets.py` still builds rows in the old field order; the gate also flags 78 retired-register hits there (section 3.3) |
| 13 | `test_render_voxel.py` docstring contradicts the test it documents | **unfixed (D)** | `tests/test_render_voxel.py:2379-2385`: the function is `test_the_retired_part_token_is_refused` and the loop at `:2386` refuses `("part", "Part", "PART", "world", "assembl", "part ", "", None, 0)`, but the docstring at `:2380` says "``local`` is not a space this layer knows". `local` is a *valid* space - `:2371-2374` selects a transform rule on `space == DRAW_SPACE_LOCAL`. The sentence is mechanically inverted and teaches a future reader to delete the wrong guard |
| 14 | tie convention for equal `lod_error` levels was unstated | **fixed in code, still contradicted in two tests (G -> D)** | `atreeviewer/core/model.py:117` documents "earliest stored wins", `:49 ladder_row_error`; the authoritative statement is in the code, and `docs/NAMING.md` rows 733/749/754 quote `:117`. But `tests/test_core_format.py:3661-3671` and `:2335-2338` assert the opposite end of a ladder, and `atreeviewer/cli/_fallback.py:1258-1274` re-sorts the list to match them - see section 1.2 and section 5 |

### 1.1 The X / Y / Z landing degree, and NAMING A42 / D02

Z (space values `assembly` / `local`, lanes 0/21) has landed and is pinned:
`atreeviewer/core/model.py:26 SPACE_LOCAL = "local"`,
`atreeviewer/cli/controller.py:100-101`, `tests/test_render_voxel.py:2375-2377` asserts the
vocabulary cannot grow silently.

X and Y landed in the product but not in the register, and one specific register item is
still unlanded in code:

* `atreeviewer/core/model.py:147-169` `RepresentationId` fields are
  `node, representation_index, kind, label, lod_error` plus the `is_voxel` property -
  that is the shipped shape and it is what `docs/FORMAT.md` now describes.
* NAMING **A42 / D02** asked for the `rank` parameter of the label helper to become
  `lod_index`. The code still reads, verbatim and without any marker:

  ```python
  atreeviewer/core/model.py:1287  def voxel_label(node, rank, lod_error):
  atreeviewer/core/model.py:1295      return "node %d voxel LOD %d (%.4f)" % (node, rank, lod_error)
  atreeviewer/core/model.py:698       for rank, pos in enumerate(ids):      # call site
  atreeviewer/core/model.py:705       label=voxel_label(node, int(rank), float(errors[rank])),
  ```

  while `docs/NAMING.md:271` says "the `rank` parameter of `voxel_label` becomes
  `lod_index` (Q9)", `docs/NAMING.md:481` (D02) repeats it and cites the helper at
  `model.py:1252-1260` with the call site at `model.py:670`, and `docs/NAMING.md:1222` (Q9)
  and `:1297-1298` state the rule again. **The item is not landed, and two of its own
  citations are stale** (the helper is at `:1287`, the call site at `:698`). Note what the
  landed half is: the docstring at `:1289-1294` and the format string at `:1295` do match
  Q9/D02 - LOD 0 is documented as the finest level and the printed text is byte-identical.
  What did not happen is the rename.

  The reason nobody noticed is worth putting in the plan: the gate cannot see it. The tracked
  vocabulary is `tools/_rename.py:75 TERMS = frozenset(["part", "parts", "cluster",
  "clusters"])`, and the string `rank` occurs **zero times** in `tools/_rename.py`. So NAMING
  rows that rename a word outside those four nouns (A42's `rank`, and by the same argument
  any future one) have no mechanical check at all - they can only be verified by reading the
  file, which is what a register row with a "done" checkbox invites people to skip. This
  needs your ruling: rename `rank` to `lod_index` (a two-line change plus its docstring), or
  amend A42/D02 to say the local parameter keeps the builder word, and fix the two stale line
  references either way.

### 1.2 The selftest delta you measured (1132/10 vs my 1133/9)

Not a code difference: a timing flake in one `test_ui_app` case. My run is recorded in
`r5_selftest.json` (temp dir of this session, i.e.
`C:/Users/hyper/AppData/Local/Temp/atree_audit/r5_selftest.json` - outside the repository, so
`--quick` never wrote into `cache/`; 9 failures, 13 skips, 1133 passes, same 1155 total cases as
your run). The tenth failure in your run is
`test_ui_app.TestAsyncLoad.test_the_event_loop_keeps_answering_through_a_long_load`, which
asserts a wall-clock maximum; mine failed too on a different run and passed on the recorded one.
So "10 vs 9" is that one case, not a lost fix.

All nine, as the harness reported them, with the class from the table above:

| suite | test | note (verbatim, truncated) | class |
|-------|------|----------------------------|-------|
| test_core_format | `ContainerLoadTest.test_measured_truths` | `AssertionError: 165 != 177` | A |
| test_core_format | `FailurePathTest.test_uncompressed_payload_is_accepted` | `AssertionError: 165 != 177` | A |
| test_core_format | `StructureTest.test_brick_masks_and_vertex_offsets` | `AssertionError: 162 != 174` | A |
| test_core_format | `StructureTest.test_mesh_rows_are_shared_by_leaf_nodes` | `Lists differ: [0, 7, 14] != [0, 11, 22]` | A |
| test_core_format | `DefaultRepresentationTest.test_every_leaf_of_a_shipped_asset_owns_a_mesh_row` | `Lists differ: [0, 10, 19, 28, 36, 43, 50] != [0, 1, 2, 3, 4, 5, 6]` | A |
| test_core_format | `HierarchyProjectionShapeTest.test_voxels_levels_pick_the_representative` | `AssertionError: 1 != 2` | D |
| test_core_format | `SyntheticHierarchyTest.test_default_representation_of_a_built_tree` | `Lists differ: [1, 2] != [2, 1]` | D |
| test_render_voxel | `VoxelSpaceRuleTest.test_real_asset_refuses_a_node_outside_the_tree` | `unexpectedly None : asset D answers only spaces this layer accepts, so there is nothing to pin` | D |
| test_ui_app | `TestAsyncLoad.test_the_event_loop_keeps_answering_through_a_long_load` | `97.328 not less than or equal to 97.154` | flake |

The last class-A row is the pin that proves the re-bake, not a decode bug:
`tests/test_core_format.py:805-809` comments "Rows: 3 mesh + 174 voxel = 177" and asserts
`rep_count(d) == 177`; asset D in the repo now has 165 representations, which is exactly what
`docs/review/v4_truth.md` section 2 records for these bytes.

The two class-D rows below it are **not** numeric staleness, and they are the same root cause as
section 5: an assertion written against the v3 coarse-to-fine ladder direction.

* `tests/test_core_format.py:3661-3671`. The tie block builds three voxel rows with equal
  `lod_error` 2.0 and comments "equal errors keep the stored order, so the first is coarsest and
  the last is finest", then asserts `rep_index[1] == 2`. Under v4 the stored direction is the
  other way round (`model.py:677` "Format 4 stores a node's ``voxel_representation_indices``
  span **fine to coarse**", and the byte authority `docs/FORMAT.md` 8.1 as re-measured in
  `docs/review/v4_truth.md` section 3), so "the last is finest" is false on its own terms; the
  shipped value rule takes the earliest member of a tie group (`model.py:116-118`,
  `model.py:1150/1155` strict comparisons), which answers 1. The neighbouring interior-node
  assertion at `:3670` is justified by the same inverted comment but its number coincides with
  the value rule, so it passes for the wrong reason - fixing only `:3671` leaves the comment
  teaching the wrong direction.
* `tests/test_core_format.py:2335-2338`. `node_summary(mesh_leaf)["voxel_representations"]` is
  expected to be `[ids["coarse"], ids["fine"]]`; it is `[fine, coarse]`. The fixture writer,
  which is the closest thing this repository has to a second authority, states the direction
  explicitly: `tests/fixtures/synth_atree.py:684` "A node's voxel representations as v4 stores
  them: **fine to coarse, LOD0 first** ... the fixtures were written against v3, where one source
  mesh's levels ran coarse to fine, and **the bytes must not carry that order any more**". The
  reader returns what the writer wrote; the assertion expects the order the writer was changed to
  refuse.

Both belong with dev1's still-open tie/ordering assignment, and both should be fixed by restating
the expectation in the shipped direction (or by making the fixture tie unambiguous), not by
changing the code. Whoever fixes them should also decide the fallback ordering question of
section 5, because the two are the same convention seen from two files.

`VoxelSpaceRuleTest.test_real_asset_refuses_a_node_outside_the_tree` is a fourth, unrelated
defect, and the only one of the nine that is not about numbers or ordering. The test
(`tests/test_render_voxel.py:2130-2153`) walks *every* node of the real asset looking for a
representation whose space is outside `DRAW_SPACE_LANES`, and asserts that it found one. It
cannot: the reader's space vocabulary is closed at two values (`atreeviewer/core/resource.py:383-386`
"`"local"` or `"assembly"`", and `atreeviewer/render/geometry.py:93`
`DRAW_SPACE_LANES = {DRAW_SPACE_LOCAL: 0, DRAW_SPACE_ASSEMBLY: 1}`), and the sibling test at
`tests/test_render_voxel.py:2379` pins exactly that refusal of every other token. So the
assertion asks a shipped asset to contain a token the shipped reader refuses to produce. Its own
failure message says so ("asset D answers only spaces this layer accepts, so there is nothing to
pin"). The out-of-vocabulary branch is reachable and belongs on a synthetic row, not on an
asset; as written the test is dead weight that turns red whenever the asset is readable, and it
is the only one of the nine whose note is a *skip reason* rather than a value.


## 2. Task 2 - the baseline is regenerated with the lexical fix

The revision lives in the generator, not in the document, so a regeneration cannot lose it.
Four changes in `docs/review/gen_v4_truth.py`:

1. `ARRAYS` (`:59-68`) now carries the shipped names (`voxel_representation_indices`,
   `representations`) with a comment saying the builder's declaration order is quoted
   separately under its own spellings, because there the file's words are the authority.
2. Every structural read that used the old keys was rewired:
   `sp["voxel_cluster_indices"] -> sp["voxel_representation_indices"]`,
   `sp["clusters"] -> sp["representations"]` (10 sites, including the count-table filter at
   the old `:960` and the section-13 archive comparison at the old `:1937/:1940`).
3. A wording pass `lex()` (`:1133`) with three ordered rule tables
   (`LEX_PAIRS` sentences, `LEX_WORDY` qualified words, `LEX_GENERIC` the bare noun) and a
   `LEX_PROTECTED` mask (`:919-932`) for the spellings that must survive verbatim: C++ and
   v3 names (`PackedCluster`, `part_verts`, `part_index`, `CLUSTER_STRIDE`,
   `MAX_PER_PART`, `meshClusterIndex`, `voxelClusterIndices`, `AssetClusterProbe`) and the
   two English idioms ("not part of a trailing", "readable part of the document").
   `%d` inside a pair is matched as digits and the *same* digits are written back, so the
   wording pass cannot move a measurement.
4. The one writer is bound through it: `w = lambda text: L.append(lex(text))` (`:1090`).

Evidence, in the order it was produced:

```
determinism   py -X utf8 docs/review/gen_v4_truth.py "assets/yoshino_cherry_01" > r5_truth_A.md
              (unmodified generator, run on the committed tree)
              -> byte-identical to the committed docs/review/v4_truth.md
                 sha256 6d13373b938c3119edc3cb73d8cf1bf708983f14064f5f6423820524169cafa4
                 279,000 bytes, 3223 lines, wall time 4m07s
revision      py -X utf8 lex_preview.py r5_truth_A.md r5_truth_A_lex.md
              lines changed by lex(): 51 of 3223
              numeric token sequence unchanged: True
              retired words still in the transformed text: survivors 6 (all protected quotes)
regeneration  time py -X utf8 docs/review/gen_v4_truth.py "assets/yoshino_cherry_01" > r5_truth_B.md
              real 3m49.5s, exit 0
guard         py -X utf8 truth_diff_guard.py r5_truth_A.md r5_truth_B.md
              old 279000 bytes sha256 6d13373b...  -> new 279319 bytes sha256 02983516...
              line counts 3223 -> 3223   length drift 0 lines
              lines identical 3172, changed 51 (1.58% of the document)
              numeric tokens 24413 -> 24413, multiset equal: True, sequence equal: False
              retired-word occurrences 129 -> 6
              headings 25 -> 25, two of them renamed with their section
```

The one place where the numeric *sequence* differs is line 26, and it is not a measurement:

```
- The offsets used here are clusters=276508, instances=108, nodes=61520, voxel_cluster_indices=240956
+ The offsets used here are instances=108, nodes=61520, representations=276508, voxel_representation_indices=240956
```

The list is emitted by `sorted(spans.items())`, so renaming two keys re-sorts four numbers.
The four values are unchanged and so is every other number in 279 KB of text; the multiset
of all 24,413 numeric tokens is identical before and after.

The six surviving retired words are deliberate, and I want them read as quotations:

| line | survivor | why it stays |
|------|----------|--------------|
| 26 | `voxel_cluster_indices`, `clusters` | inside the builder declaration-order quote from `AssemblyTreeDefinitions.h`; NAMING Q2 makes the builder's own words the authority there |
| 161 | `not part of a trailing run` | English idiom, not the register word |
| 279, 319 | `` `part_index` `` | the v3 field name, quoted to say it does not exist in v4 (row 1 of NAMING: historical names are kept as quotes) |
| 457 | `the readable part of the document` | English idiom |

Gate status of my own files after the change - `py tools/_rename.py --only "docs/review/*"
--all`: **0 actionable hits**; every hit under `docs/review/` is `keep:review-record`
(`gen_v4_truth.py` 359, `v4_truth.md` 18, `naming_risk.md` 214, `w3_rename_audit.md` 53,
`layout_audit.md` 38, `w3_numbers_probe.py` 21, `w3_numbers_check.md` 10, plus
`keep:annotated` in the checklist). The lexical revision is therefore a readability and
register-consistency fix for the team, not a gate fix - the gate never punished the old
wording, which is exactly the hole in section 3.

## 3. Task 3 - a minimal spelling that walks past the gate, and what else is wrong there

### 3.1 The counterexample, run against the classifier on this tree

`tools/_rename.py` `is_upstream` (source, verbatim):

```python
def is_upstream(run: str) -> bool:
    if run in UPSTREAM_NAMES:
        return True
    # W4: a camelCase run carrying the retired noun is a builder symbol.
    if term_of(run) is None:
        return False
    return bool(re.search(r"[a-z][A-Z]", run)) and "_" not in run
```

`UPSTREAM_NAMES` holds **17** names on `93b3663`. The second branch does not consult it:
mixed case plus a retired noun is enough. `classify` tries `is_upstream` before the
python-names branch (`:485-490`), so the gate reports these tokens as upstream and opens no
work item. Measured by importing `tools/_rename.py` and calling `classify` on ordinary
assignment lines in `atreeviewer/core/model.py` (the probe is six lines; any reviewer can
re-run it):

```
meshPartId            -> keep:upstream-name  "builder symbol, W2/W4 quotation"
partIndex             -> keep:upstream-name  "builder symbol, W2/W4 quotation"
clusterCount          -> keep:upstream-name  "builder symbol, W2/W4 quotation"
voxelClusterIndices   -> keep:upstream-name  "builder symbol, W2/W4 quotation"
partInstanceRanges    -> keep:upstream-name  "builder symbol, W2/W4 quotation"
meshPartRanges        -> keep:upstream-name  "builder symbol, W2/W4 quotation"
------------ for contrast, the same nouns in the register spelling:
mesh_cluster          -> rename-identifier
part_rows             -> rename-identifier
ladder_part_rows      -> rename-identifier
num_parts             -> rename-identifier
```

**None of the six camelCase tokens is in `UPSTREAM_NAMES`** (`mesh_part_id`,
`part_instance_ranges` and `meshPartId` were all checked: `False`). The minimal bypass is
therefore the single token `meshPartId`: a worker or a reviewer adds a field, an attribute,
or a local named that way, the gate classifies it as a builder quotation, and the completion
metric never sees it. The snake_case spellings - which are the ones the product actually
uses - *are* caught, so the hole is exactly the shape a developer reaches for when
"keeping Python snake_case clean" while quoting the C++ side.

A cheap strengthening, and the one I would endorse: `is_upstream` should return True only
for names in a declared upstream vocabulary, and the W4 camelCase rule should be narrowed to
tokens that appear in the builder headers the register cites
(`AssemblyTreeDefinitions.h` / `AssemblyTreeResources.h`). Mixed case alone is not evidence
of upstream provenance - it is also the default spelling of a new Java-style identifier in a
UI class.

### 3.2 What I tried to reproduce as a hole and could not

My round-4 note guessed that a bare quoted retired key would be kept as English prose
(`keep:english`). On `93b3663` that is **not** reproducible; the string branch is stricter
than I assumed. Seven shapes, same probe:

```
if token == "part":                  -> delete-symbol   (P1/P3 grouping)
refused = "part"                     -> delete-symbol
return "part"                        -> delete-symbol
row["part"] = 1                      -> delete-symbol
value = data.get("part")             -> delete-symbol
kind = "cluster"                     -> rename-identifier
self.assertIn("cluster", text)       -> rename-identifier
```

I am reporting this as a negative result on purpose: the only real coverage hole in the
classifier is the camelCase branch, plus the file-selection issue below. If the plan to
strengthen the gate was written against my round-4 wording, that line should be corrected.

### 3.3 The gate cannot see gitignored content, and that is where a stale artifact lives

`iter_files` (`tools/_rename.py:995`) delegates to `tools/_scan.py:137`, which lists
`git ls-files --cached --others --exclude-standard`. `.gitignore:3-4` ignore `cache/` and
`worktrees/`, so those trees are never scanned. Measured on this checkout:

```
grep -oE "part_index|part_local_ranges|part_instance_ranges|\bclusters?\b|\bparts\b" cache/  ->  1429 occurrences
grep -roE "part_index" cache/                                                               ->    39 occurrences
py -X utf8 tools/_rename.py --only "cache/*" --all                                         ->     0 hits
```

`cache/` also holds `worktrees/dev1..dev3` checkouts and the round-3/4 numeric artifacts,
including `cache/w3_numbers/constants.json` - the file whose stale reconciliation block is my
round-4 item 7. So a number or a register word can rot there indefinitely and no gate run
will notice. This is not an argument for scanning `cache/` (it is scratch by design); it is
an argument for the rule "an artifact that a document cites must live in a tracked path",
which is why my round-4 report asked dev5 to re-emit that JSON into `docs/review/` rather
than patch it in place.

### 3.4 The fact that changes the plan: the gate is red right now

```
py tools/_rename.py --all --gate   ->  exit 1
py -X utf8 tools/_rename.py --all  ->  2599 hit lines: 2480 keep:*, 119 actionable
                                       keep:annotated 166, keep:review-record 901,
                                       keep:naming-table 637, keep:upstream-name 225,
                                       keep:english 209, keep:forensic-report 112,
                                       keep:executor-map 103, keep:forensic-probe 77,
                                       keep:byte-authority 50
```

The 119 actionable hits sit in **five** files, and I checked every line:

| file | hits | dispositions | what they actually are |
|------|------|--------------|------------------------|
| `tests/fixtures/synth_assets.py` | 78 | delete-symbol 21, rewrite-comment 19, rename-identifier 16, rewrite-docstring 10, rename-dtype-name 6, rename-json-key 4, rename-message 2 | the synthetic-asset builder still writes the retired register into live identifiers, dtype names, manifest keys and user-visible messages. This is a real register defect |
| `atreeviewer/cli/protocol.py` | 21 | rename-json-key 21 | `RETIRED_WIRE_KEYS` (`:176-188`, 13 entries) and `RETIRED_COMMAND_WORDS` (`:249-256`, 8 entries) - the table whose *purpose* is to name the retired words |
| `atreeviewer/ui/facade.py` | 12 | rename-json-key 9, rewrite-comment 2, rename-space-value 1 | `RETIRED_ROW_KEYS` (`:655-663`, 9 entries), `RETIRED_ROW_VALUES = {"space": {"part": "local"}}` (`:673`), plus two comments |
| `atreeviewer/ui/dock_manager.py` | 4 | rename-json-key 4 | `RETIRED_STORE_TOKENS` (`:85-88`) |
| `tests/fixtures/synth_atree.py` | 4 | rewrite-comment 3, rename-space-value 1 | comments and one retired space value in a fixture |

So **35 of the 119 hits are the refusal tables themselves** (`protocol.py` 21,
`facade.py` 10 including `RETIRED_ROW_VALUES`, `dock_manager.py` 4), and the classifier
cannot tell "this literal refuses a retired word" from "this literal uses a retired word".
They are correct code: the tables must keep their contents or the seam stops refusing
anything. They need a disposition - an allowlist row for `RETIRED_*` tables, or the existing
`# naming:keep` marker on those lines - not a rename. The remaining 84 are 78 genuine
register hits in the synthetic-asset builder and 6 comment/space-value lines in
`tests/fixtures/synth_atree.py`.

Consequences for the plan: `--gate` cannot be a merge check on `93b3663`; the completion
metric cannot reach zero while the refusal tables count as work; and any report that says
"wave 3 is gate-clean" is measuring `keep:annotated` growth rather than register coverage.
None of the 119 is in a file I own: `docs/review/` is 0 actionable (section 2).

## 4. Task 4 - the two readers, measured on the same illegal bytes

New read-only probe, in this directory so anyone can re-run it:

```
py -X utf8 docs/review/w3_reader_parity.py assets/yoshino_cherry_01/Tree_Yoshino_Cherry_01_D.atree
cases=16  type agreement=16  message agreement=16  both loaded=0
verbatim-identical refusals: 16 of 16
```

Method: take asset D, derive 16 illegal containers by byte surgery (empty file, 64-byte
truncation, `ATRX` magic, `container_version = 3`, `format_version = 3`, LZ4 frame magic
zeroed, `payload_size` = 0 / larger than the file / smaller than the payload, all twelve
counts zero, one count at 2^31-1, nodes zeroed with instances intact, payload truncated in
half, payload bytes randomised, `num_materials = 10^6`, material-name blob without
terminators), write each to its own temporary file, and call
`AtreeResource.load` (`atreeviewer/core/resource.py:138`) and
`FallbackResource.load` (`atreeviewer/cli/_fallback.py:610`) on the *same* path. The
comparison is `(type(exc).__name__, str(exc))` for exact equality, not "both raised".

Refusals, identical for both readers, with the message length - this is the evidence that
the short-sentence ruling landed in code, not only in docs:

| case | length | message |
|------|--------|---------|
| empty | 89 | `file is too short to hold a 168 byte ATRE header (0 bytes)` |
| short_header | 97 | `file is too short to hold a 168 byte ATRE header (64 bytes)` |
| bad_magic | 96 | `not an Assembly Tree file: magic is b'ATRX', expected b'ATRE'` |
| container_version / format_version | 103 | `format version 3 is not supported, this build reads format 4` |
| payload_size_zero | 121 | `payload_size 0 bytes does not match the array table, which needs 8734432 bytes` |
| payload_size_bigger_than_file | 140 | same shape, `16567570` declared |
| payload_size_smaller_than_payload | 137 | same shape, `4` declared |
| all_counts_zero | 94 | `num_materials 2 exceeds the 0 byte material name blob` |
| counts_huge | 126 | `payload_size 8734432 bytes does not match the array table, which needs 111677876484 bytes` |
| nodes_zero_instances_nonzero | 138 | `... which needs 8712316 bytes` |
| num_materials_huge | 105 | `num_materials 1000000 exceeds the 108 byte material name blob` |
| lz4_flag_without_frame | 190 | `lz4 payload decode failed for <path>: LZ4F_getFrameInfo failed with code: ERROR_frameType_unknown` |
| truncated_payload | 174 | `lz4 payload decode failed for <path>: Frame incomplete. LZ4F_decompress returned: 45759` |
| payload_garbage | 184 | `lz4 payload decode failed for <path>: LZ4F_getFrameInfo failed with code: ERROR_headerVersion_wrong` |
| name_blob_unterminated | 191 | `lz4 payload decode failed for <path>: LZ4F_decompress failed with code: ERROR_maxBlockSize_invalid` |

Three things the leader should take from this, in order of importance:

1. **Parity holds on the current bytes**, so dev6's restore is consistent in both readers,
   which was the open half of my round-4 item.
2. **The shipped suite does not measure this under `--quick`.**
   `tests/test_cli_end_to_end.py:4324 FallbackParityTest` has a `setUpClass` that returns
   early when `SKIP_ASSETS` is set, and `tests/selftest.py --quick` sets it - your
   1133/9/0/13 run therefore never executed the parity tier. dev6's 148/148 was measured on
   an unmerged tree with assets loaded. The claim is now independently verified on the
   merged tree by this probe, but it is not guarded against regression: nothing in the
   quick tier refuses a future one-sided wording change.
3. **The five LZ4 messages embed an absolute filesystem path** (174-191 characters), while
   the header-layer messages are 89-140 characters and path-free. That is the only
   systematic difference in message *shape* between the two refusal families, and it is
   identical between readers, so it is a wording-policy question for dev8 (does FORMAT
   section 10 intend path-free messages?) rather than a defect.

## 5. The two readers on *legal* bytes - `representations()` hands the CLI two different orders

Task 4 was scoped to illegal input, and on illegal input the readers agree 16/16. I then ran
the same comparison on the shipped, *valid* assets, because that is where the contract the CLI
reads lives. They do not agree, and the disagreement is not wording.

New read-only probe, in this directory:

```
py -X utf8 docs/review/w3_reader_order.py assets/yoshino_cherry_01/Tree_Yoshino_Cherry_01_D.atree
nodes with representations: 291
index order identical     : 145
index order differs       : 146
  voxel run exactly flipped: 146
rows identical verbatim   : 145
nodes where a LOD number moves: 146
node_voxel_representations differs: 0
```

All four assets, same method (the probe prints the first five divergent nodes with `--verbose`;
my captured run is in this session's temp dir as `r5_reader_order.txt`, outside the repository):

| asset | nodes compared | index order differs | voxel run exactly reversed | raw span differs |
|-------|----------------|---------------------|---------------------------|-----------------|
| A | 2361 | 1181 | 1087 (94 are the tie nodes, see below) | 0 |
| B | 1573 | 787 | 786 (1 tie node) | 0 |
| C | 1235 | 618 | 618 | 0 |
| D | 291 | 146 | 146 | 0 |

The two readers return the *same set* of representation ids in *opposite order*: the core
reader returns the container's stored order, the fallback returns the same rows sorted by
descending `lod_error`. Two arithmetic details say the probe is measuring something real rather
than diffing two accidents:

* The divergent-node counts are 1181 / 787 / 618 / 146 - exactly the multi-level-node counts of
  the four assets, confirmed by a direct census through the shipped reader
  (`A nodes=2361 leaves=1181 multi_level=1181 coarse_ties=94`, and the same identity on B/C/D:
  leaves are the only multi-level nodes). Single-level and mesh-only nodes cannot diverge, because
  a one-element list sorts to itself.
* The nodes whose voxel run is *not* an exact reversal are 94 on A, 1 on B, 0 on C, 0 on D. That is
  the coarse-end tie census of `docs/review/v4_truth.md` section 5 (95 tied spans, A 94 / B 1),
  reached by an unrelated measurement: a stable descending sort preserves the relative order
  inside a tied pair, so the tie is the one part of the ladder that does not flip. The same four
  numbers are in `docs/FORMAT.md` 8.1 ("A has 1181 nodes with a range of more than one level, 1087
  strictly increasing and 94 whose two coarsest entries tie"), and my "exactly flipped" column is
  1087 / 786 / 618 / 146 - the strictly-increasing counts, as they must be.

First divergent node of asset D, verbatim from the probe:

```
node 5  core     (8,'voxel',0.0017571,'node 5 voxel LOD 0 (0.0018)')   (9, ...) LOD 1 ... (13, ...) LOD 5 (0.0089) | (7,'mesh')
node 5  fallback (13,'voxel',0.0088814,'node 5 voxel LOD 0 (0.0089)')  (12, ...) LOD 1 ... (8,  ...) LOD 5 (0.0018) | (7,'mesh')
```

Cause, in one line of code. `atreeviewer/cli/_fallback.py:1271-1274`:

```python
order = sorted(
    range(len(levels)),
    key=lambda position: -float(table[int(levels[position])]["lod_error"]),
)
```

against `atreeviewer/core/model.py:681-683`, which is the shipped rule and says the opposite in
terms: "There is therefore **no sort here, and none may be added**: a caller that wants an end
of the ladder takes it by value through `finest_voxel` or `coarsest_voxel`."
`atreeviewer/cli/controller.py:1350` states the CLI-side contract the same way as the core
("One node's representations, in the order the container stores them (ruling C). That order is
voxel levels from LOD0 (the finest) upward and then the mesh row").

The fallback's own docstring at `_fallback.py:1258-1265` is the reason this survived review: it
claims it does this "exactly as ``core.model.HierarchyIndex.representations`` does", and it
justifies the sort by saying the degraded default-representation path "reads ``reps[0]`` as the
coarsest level". Neither half is true on `93b3663`: the core does not sort, and the degraded
path does not read an end of the list - `atreeviewer/cli/controller.py:1466-1471` calls
`_coarsest_voxel` / `_finest_voxel`, which go through
`controller.py:337-354 _representation_endpoint` and ask `model.coarsest_voxel` /
`model.finest_voxel` **by value**. So the sort is a leftover of the v3 coarse-to-fine order, and
its stated justification has been removed from under it.

To be exact about novelty: this divergence is not unknown to the project. `docs/FORMAT.md` 9
("Section status against version 4") carries a row "8.1 representation order | corrected, **core landed, degraded half open** |
fine-to-coarse, non-decreasing with ties, mesh appended last; `core/model.py:638-657` returns the
stored order, `cli/_fallback.py:1255-1259` still sorts the other way", i.e. dev6/dev1 already
track it as open. Three things in that row are worth your attention anyway:

1. Its own line citation is stale - after dev6's restore the sort is at `_fallback.py:1271-1274`,
   not `:1255-1259`, and the model citation is `:673-692`, not `:638-657`. A status table that
   points at moved lines cannot be used to decide whether the item is still open.
2. The file being cited contradicts the table: `_fallback.py:1262` says the two behave "exactly
   as" each other. So one reader of the tree sees a *known open* item and another sees a
   *claimed parity*. That combination is how this stays unfixed.
3. Nothing measures it. `docs/order_impact.md:142-143` says the position shield "is gone in
   `core/` and still active in the CLI copy", and `docs/FORMAT.md` 9's own note under 8.1 says the
   sort is what ruling 10.79 removes. But the only parity test that touches both readers,
   `FallbackParityTest.test_fallback_reader_agrees_with_the_core_reader`
   (`tests/test_cli_end_to_end.py:4339-4369`), compares counts, summary keys, bounds and
   `node_voxel_representations` for nodes 0..29 - **it never calls `representations()`**, which is
   the method that diverges. So the item is documented as open, contradicted by a docstring,
   covered by no test, and skipped entirely under `--quick`.

Trigger and observable impact. The fallback is opt-in (`--fallback-reader`,
`atreeviewer/cli/repl.py:41`, selected at `controller.py:672-675`), and `tests/test_cli_end_to_end.py:4327`
calls it "a test only reference oracle ... not a shipping code path". That makes it a
*reference oracle that answers differently*, which is worse than an unused file, because the
tests that do use it compare counts and shapes, not this order:

* `atreeviewer/cli/protocol.py:64` documents `pick` as "a number is that node's representations
  row first". On the fallback reader, row 0 of node 5 is representation 13 (0.0089); on the
  core reader it is representation 8 (0.0018). This is not a corner case: it is **every leaf of
  every shipped asset** - 1181 / 787 / 618 / 146 nodes, and leaves are exactly the multi-level
  nodes here (`docs/FORMAT.md` 8.1), i.e. half of each tree.
* The `label` string is generated from the rank in that list (`_fallback.py:1285` versus
  `model.py:698-705`), so on those same nodes every `voxel LOD n` name is mirrored, and a label
  copied out of a core session does not resolve in a fallback session.
* The raw spans are identical (last column of the table above, 0 differences on all 5460 nodes),
  so this is not a decode difference and no byte-level or dtype-level parity check can see it -
  which is the shape of blind spot the whole round is about.

What is *not* broken by this, stated so the finding is not overread: the row that gets drawn.
`FallbackResource` has no `default_representation`, so a fallback session reaches
`controller.py:1454-1474`, which asks `_coarsest_voxel` / `_finest_voxel` - both of which name the
end by `lod_error` value, not by position. Because v4's ties sit at the coarse end
(`docs/review/v4_truth.md` section 5: the fine end is unique on all 5460 nodes of this bake), the
value rule and the reversed list happen to select the same representation id, and the two sessions
draw the same row. That is luck, not design, and it is small. I ran the shipped helpers on a
hand-built ladder that ties at the **fine** end instead of the coarse end, once in stored order
and once reversed, which is the only difference between the two readers' input:

```
py -X utf8 -c "... RepresentationId, finest_voxel, coarsest_voxel ..."
stored [8:0.001, 9:0.001, 10:0.005]  finest_voxel -> 8   coarsest_voxel -> 10
reversed (fallback shape)             finest_voxel -> 9   coarsest_voxel -> 10
```

Same three rows, same helper, two different answers, because "earliest member of the tie group"
is a statement about the *caller's list order* (`model.py:116-119`), which is precisely the thing
the two readers disagree about. The writer permits such a ladder - it promises only
non-decreasing errors, not strict ones (`tests/fixtures/synth_atree.py:686-691`) - so a future
bake can turn this from a naming bug into a wrong-row bug without any code changing.

Minimal fix, one hunk, no behaviour change for the core reader: drop the sort in
`_fallback.py:1271-1274` and iterate `levels` directly (which is what `rank` in the label
already assumes), and correct the docstring at `:1258-1265` to name the stored order. Then
`_fallback` and `model` answer the same question the same way, and the degraded
default-representation path is unaffected because it never relied on the order.

### 5.1 The tie count those docstrings quote is from the previous bake

While pinning the above I found the same stale measurement written into four product comments,
all of them quoting the *old* asset A:

| site | text | measured on the bytes in the repo now |
|------|------|---------------------------------------|
| `atreeviewer/core/model.py:117-119` | "416 of the 1181 multi level nodes of asset A repeat their coarsest ``lod_error`` (``docs/FORMAT.md`` 8.1)" | 94 of 1181 |
| `atreeviewer/core/model.py:1134-1136` | "which is 416 of the 1181 multi level nodes of asset A" | 94 of 1181 |
| `atreeviewer/ui/facade.py:956-957` | "416 of tier A's 1181 multi level nodes share one largest ``lod_error`` (``docs/order_impact.md`` section 0, finding 2)" | 94; and finding 2 of that file says 94 |
| `atreeviewer/cli/_fallback.py:978-979` | "the shipped assets hold 416 such ties in the largest tree and none in the smallest" | 94 in A, 1 in B, 0 in C and D |

The 1181 half is still right (multi-level nodes = leaves = 1181 on A, measured through the shipped
reader), so only the tie count moved - it dropped when the ladders were re-baked shallower. The
authoritative documents already carry the new number: `docs/FORMAT.md` 8.1 (`:975-978`) and
appendix C (`:1366`) both say "94 of asset A's 1181 multi-level spans repeat a value and 1 of B's
787 does", and `docs/order_impact.md:48-49` (section 0, the measured fact) says the same. So this
is code quoting a superseded figure while the docs beside it are correct, and the citation in
`model.py:118` points at a FORMAT section that no longer contains that number. Four comment lines,
no logic change, and it matters only because two of them are the *justification* for the tie rule
a reviewer would otherwise be tempted to drop.

## 6. Items that need your ruling

1. **The ladder direction, once and for all.** `docs/FORMAT.md` 9 already tracks this as
   "core landed, degraded half open", so the ruling is not *whether* the fallback should stop
   sorting - it is who closes it and when, and whether the register rows get the same restatement.
   Three places say fine-to-coarse (`model.py:677`, `controller.py:1350`,
   `tests/fixtures/synth_atree.py:684`), two say the opposite (`_fallback.py:1258`, and the two
   class-D tests of section 1.2), and the fallback's docstring claims parity while its own line
   numbers in the status table have moved. Recommendation: keep the core order, delete the
   fallback's sort (section 5), restate the two test expectations, and refresh the citations in
   `FORMAT.md` 9 and `_fallback.py:1258-1265`. That one ruling closes five open things at once.
2. **The four stale `416` comments (section 5.1) and the order-dependence of the tie rule.**
   Either repoint them at the current bake (94 on A, 1 on B) or drop the number and cite
   `docs/review/v4_truth.md` section 5, which is regenerated. Separately: `model.py:116-119`
   defines "earliest member of the tie group" relative to the caller's list, which the two readers
   do not agree on - if you keep the fallback's sort, that sentence needs a precondition, because
   the helper is only an authority when the caller hands it the stored order.
3. `model.py:1287 def voxel_label(node, rank, lod_error)` versus NAMING A42/D02/Q9
   (`rank -> lod_index`): rename it, or amend the rows and say the local keeps the builder
   word. Either way the two stale line references in D02 (`model.py:1252-1260`, `:670`) need
   correcting, and A42 needs a check that is not the gate, because the gate cannot see the
   word `rank` (section 1.1).
4. `tests/test_render_voxel.py:2380` inverted docstring: one-line fix, currently pinned
   nowhere. It belongs to whoever owns the file (dev4).
5. The 119 actionable gate hits (section 3.4). Proposal: an allowlist row or inline markers
   for the four retired-word refusal tables (35 hits: `protocol.py` 21, `facade.py` 10,
   `dock_manager.py` 4), the fixture register rework for the 78 hits in
   `tests/fixtures/synth_assets.py` (dev2), and 6 comment/space-value lines in
   `tests/fixtures/synth_atree.py`. Until then `--gate` exits 1 and cannot be a merge check.
6. Gate strengthening for the camelCase hole: `is_upstream` should require membership in a
   declared upstream vocabulary instead of accepting any mixed-case token (section 3.1).
7. Whether the LZ4 refusal family should stop echoing absolute paths.
8. My round-4 items 4/5/6 (dev2 re-report, dev5 re-run of `cache/w3_numbers/constants.json`
   against `93b3663`) are still open, and item 6 now has a second reason: that JSON is
   gitignored, so no gate run can notice it drifting.

## 7. What I did not verify

* I did not run `pytest` (forbidden this round), so the 9 selftest failures are cited from my
  own `tests/selftest.py --quick --quiet --budget 300` run, saved outside the repository as
  `r5_selftest.json` in this session's temp directory.
* The 16 parity cases are header and LZ4-frame level mutations only. I did not test
  semantic refusals (span out of range, non-DFS node order, two roots), because both
  readers would have to reach the payload walk first, and payload bytes are compressed.
* Section 5 measures the two readers' `representations()` directly. I did **not** run the CLI
  with `--fallback-reader` end to end, so the `pick <number>` consequence is derived from the
  row builder it feeds (`controller.py:1349-1374`, which passes the list through unchanged and
  stamps `index` from its position) and from `atreeviewer/cli/protocol.py:64`, not from a
  captured session transcript. The list divergence itself is measured, not argued.
* I did not decide which ladder direction is correct; I quoted the writer
  (`tests/fixtures/synth_atree.py:684`), the core reader (`model.py:677`), the CLI contract
  (`controller.py:1350`) and my byte baseline, which all say fine-to-coarse, against the two
  sites that say the opposite. Choosing is your call, section 6 item 1.
* The gate findings are static classification; I did not propose or apply any change with
  `--apply`, and I did not edit `tools/_rename.py`.
* The regenerated baseline is pinned to the current asset digests
  (`docs/review/v4_truth.md` section 2). If the assets are baked again, both this report and
  that document become history, exactly as section 1 of my round-4 report says.

## 8. Guards, re-run after the last edit

```
py tools/check_ascii.py .      -> ASCII check ok: 109 file(s) clean
py tools/check_py310.py        -> Python 3.10 check ok: 83 file(s) clean
py tools/_rename.py --only "docs/review/w3_reader_order.py" --all
                              -> todo/actionable 0, kept-but-unexplained 0
git status --porcelain         ->
    M docs/review/gen_v4_truth.py
    M docs/review/v4_truth.md
   ?? docs/review/w3_reader_order.py
   ?? docs/review/w3_reader_parity.py
   ?? docs/review/w3_rename_audit2.md
   ?? docs/review/w3_merged_gate.md        (not mine - pre-existing, untouched by this round)
```

Nothing is staged, nothing is committed, and no file outside `docs/review/` changed.
