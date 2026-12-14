# Round 6 / dev-4-w7 -- the shipped material range law in the synthetic bake

Owner: dev4. Branch `dev/4-w7` from `e11385d`. Every number below is measured by a command in
this file, on the same checkout, by the same reading code for a shipped asset and for a replica.
Nothing under `assets/` was opened for writing (sizes and mtimes re-read at the end of the run
are unchanged from round 5: 56686507 / 54330066 / 10462304 / 6567570 bytes, 2026-12-13 mtimes).

## 1. The law

`docs/FORMAT.md` 5, `PackedMaterialRange` (12 bytes), quoting `AssemblyTreeResources.h:106-112`:
`first_element` is "relative to the representation's first triangle, or first brick for a voxel
one", then `num_elements`, then `material_index` into the material table; "the ranges of a
representation are contiguous and cover every element exactly once". The representation record
names its group at offset 12 (`first_material_range`) and 16 (`num_material_ranges`)
(`docs/FORMAT.md` table at `:399-400`).

Counted on the four shipped files, that rule has a fixed size:

* `num_material_ranges` is **2 on every representation row** -- 1236 / 842 / 637 / 165 rows;
* the two `material_index` values are always the ordered pair `(0, 1)`, in that order;
* no range is empty, and the two halves tile the row's triangles or bricks with no gap;
* therefore `counts[material_ranges] == 2 * counts[representations]`, i.e. 2472 / 1684 / 1274 / 330,
  which is the "tile without a gap" sentence of `docs/FORMAT.md:431-439` expressed as a count;
* the same files state `num_materials == 2` and `voxel_materials_mask == 0x3`, so the split is once
  per material and the two entries are "the elements that draw material 0" and "the elements that
  draw material 1", the first run starting at element 0 and the second starting where it stopped.

## 2. Before

Verbatim from `docs/review/w5_dev4_range_law.txt` (the round 5 census, run against the fixture as
it then was):

```
A real    rows=1236  hist={2: 1236}                  sum(num)=2472     table=2472     contiguous=yes
A replica rows=1236  hist={1: 1206, 2: 30}           sum(num)=1266     table=1266     contiguous=yes
B real    rows=842   hist={2: 842}                   sum(num)=1684     table=1684     contiguous=yes
B replica rows=842   hist={1: 812, 2: 30}            sum(num)=872      table=872      contiguous=yes
C real    rows=637   hist={2: 637}                   sum(num)=1274     table=1274     contiguous=yes
C replica rows=637   hist={1: 626, 2: 11}            sum(num)=648      table=648      contiguous=yes
D real    rows=165   hist={2: 165}                   sum(num)=330      table=330      contiguous=yes
D replica rows=165   hist={1: 154, 2: 11}            sum(num)=176      table=176      contiguous=yes
```

1206 of 1236 rows in tier A took a one range path. The same census line for tier C and D says
98.3 and 93.3 per cent. The writer cycled materials down a row (`pattern_bricks`), so a row of one
element collapsed to one range and a row of three alternating materials split into three.

## 3. After

Command:

```
py -X utf8 tests/test_fixture_shape.py --print
```

Raw output:

```
A real    rows=1236  hist={2: 1236}                  sum(num)=2472     table=2472     contiguous=yes
A replica rows=1236  hist={2: 1236}                  sum(num)=2472     table=2472     contiguous=yes
A node shape   real vci_hist={1: 1180, 5: 251, 6: 509, 7: 63, 8: 264, 9: 94} replica vci_hist={1: 1180, 5: 251, 6: 509, 7: 63, 8: 264, 9: 94} indices=8888/8888
B real    rows=842   hist={2: 842}                   sum(num)=1684     table=1684     contiguous=yes
B replica rows=842   hist={2: 842}                   sum(num)=1684     table=1684     contiguous=yes
B node shape   real vci_hist={1: 786, 5: 200, 6: 413, 7: 1, 8: 172, 9: 1} replica vci_hist={1: 786, 5: 200, 6: 413, 7: 1, 8: 172, 9: 1} indices=5656/5656
C real    rows=637   hist={2: 637}                   sum(num)=1274     table=1274     contiguous=yes
C replica rows=637   hist={2: 637}                   sum(num)=1274     table=1274     contiguous=yes
C node shape   real vci_hist={1: 617, 5: 286, 6: 332}                   replica vci_hist={1: 617, 5: 286, 6: 332}                   indices=4039/4039
D real    rows=165   hist={2: 165}                   sum(num)=330      table=330      contiguous=yes
D replica rows=165   hist={2: 165}                   sum(num)=330      table=330      contiguous=yes
D node shape   real vci_hist={1: 145, 5: 101, 6: 45}                    replica vci_hist={1: 145, 5: 101, 6: 45}                    indices=920/920
```

`hist` is `num_material_ranges` per representation row, `sum(num)` is the table length that follows
from it, `table` is `counts[material_ranges]` from the header, and `contiguous` says whether the
per row groups are back to back with no gap or overlap. Real and replica now agree on all four
tiers, on both sides of the arithmetic.

## 4. The other law, which is not 2

The round 6 brief read the histogram above as "every node of every shipped bake stores exactly two
voxel representation indices". That is a different field, and it is not what the files say.
`voxel_index_count` is the ladder length (`docs/FORMAT.md:321`, "ordered fine to coarse: LOD0 is the
finest"), the `node shape` line above counts it per node, and no tier has a 2 in it: a leaf stores
**one** index (1180 nodes in tier A, 786 in B, 617 in C, 145 in D) and an internal node stores its
ladder, 5 to 9 in tier A and 5 to 6 in tiers C and D.

That count was already right before this change, which is why the round 5 census reported
`voxel_representation_indices` as `same` on all four tiers (8888 / 5656 / 4039 / 920 above). Had the
fixture been edited to force two entries per node it would have broken the one column that matched,
and it would have contradicted `docs/FORMAT.md:321` at the same time. `tests/test_fixture_shape.py`
therefore pins both readings: the range law as the change, and the ladder length histogram as the
thing that must not move.

## 5. What changed in the fixture

`tests/fixtures/synth_assets.py`:

* `SHIPPED_RANGE_COUNT = 2`, `shipped_range_bricks(count, start)` and
  `shipped_range_materials(total, start)`: two non empty runs, material 0 then material 1, with the
  split position moving with `start` so two rows of one ladder do not share an element count by
  accident. Both refuse a row shorter than two elements, because such a row cannot carry the law --
  a shipped file has no such row.
* The five bake row sites use them: `_bake_mesh_spec` (the cube's 12 triangles), the ladder rows,
  the proxy rows, the shared rows and the orphan rows. Previously the mesh split was
  `[archetype % 2] * 8 + [(archetype + 1) % 2] * 4`, which yields `(1, 0)` for an odd archetype, and
  the voxel rows cycled materials over one or two bricks.
* `_check_bake_manifest` now measures `num_material_ranges`, the material tuples, the empty range
  count and the per row tiling from the arrays it wrote, and refuses the asset (`RuntimeError: bake
  asset does not match its plan: ...`) when the histogram is not `{2: rows}`. The gate is a gate: a
  test patches `shipped_range_materials` back to one material and asserts the writer refuses.
* The measurement is published as `bake_case["material_range_law"]` (rows, histogram, material
  tuples, empty ranges, tiling breaks, range table length, the law), so a test and this note read
  the numbers the writer enforced instead of a copy in prose.
* Untouched, on purpose: `write_default_asset`, `write_torture_asset` (their multi segment material
  sample needs three materials and `tests/test_format_synthetic.py` counts it), `write_tie_asset`
  and `write_shape_asset` (dev1's tie census is load bearing), and every byte of `assets/`.

## 6. Commands and results

```
py -X utf8 tests/test_fixture_shape.py                 # delivered tier  -> 15 tests, 0.296 s, OK
ATREEVIEWER_FULL=1 py -X utf8 tests/test_fixture_shape.py   # four tiers -> 15 tests, 6.380 s, OK
ATREEVIEWER_SKIP_ASSETS=1 py -X utf8 tests/test_fixture_shape.py  # 15 tests, 0.019 s, OK (4 skips)
py -X utf8 tests/fixtures/synth_assets.py cache/selftest/dev4_w7_sc   # SELF CHECK PASSED (88 assets, 0 problems)
py -X utf8 tools/_ladder_scan.py --gate                # 10.79 check: 5476 nodes, 5476 ladders, 0 findings, exit 0
py -X utf8 tools/_rename.py --gate                     # exit 1, see below: the same 1 at the branch base
py -X utf8 tools/check_ascii.py .                      # ASCII check ok: 135 file(s) clean, exit 0
py -X utf8 tools/check_py310.py                        # Python 3.10 check ok: 101 file(s) clean, exit 0
QT_QPA_PLATFORM=offscreen py -X utf8 tests/selftest.py --quick --quiet
    suite test_fixture_shape              20 ms   11 pass  0 fail  0 error  4 skip
    TOTAL 1163 pass, 1 fail, 0 error, 21 skip (0 blocked) in 44.56s of the 50s budget
```

The suite costs 20 ms of that tier: 11 of its 15 cases run in quick, and the four that rebuild a
shipped replica are the ones that skip there, which is the <300 ms condition the round set.

`tools/_rename.py --gate` exits 1 on this branch and on its base for the same reason: four
allowlist rows that tolerate nothing.

```
gate: 4 allowlist rows tolerate nothing: W-POLICY-A42, W-NAMING-PRODUCT, W-HISTORY-CORE, W-HISTORY-UI
```

Measured by putting the tree back to `e11385d` content (both dev4 files removed, `synth_assets.py`
checked out from the base) and running the identical command: `BASE rename exit=1`, same four rows,
`hits total 2721 in 71 files` against `2729 in 73 files` with this round's work present. All 8 new
hits are in the two dev4 files and all of them land on an explained row: `needing an action 0`,
`residue 0`, `unexplained 0`, and the outward copy fingerprint stays at the frozen
`2a5bbe44ca8133ce` with 1343 strings. The rows themselves are dev3 and dev5 owed work
(`gate: 4 deferred sites in 6 rows, each owed to a named merge`), so the fix is theirs, and the tool
prints the command for whoever owns it.

The single quick tier failure is not this suite and not this branch's fixture. It is
`StaticCheckTest.test_no_machine_absolute_paths`, which names three files added by the branch base
`e11385d`:

```
['docs/review/w5_dev4_range_law.py:24 <drive letter>/Users/<name>/',
 'docs/review/w5_dev4_replica_stability.txt:13 <drive letter>/Users/<name>/',
 'docs/review/w5_dev4_shape_gap.py:25 <drive letter>/Users/<name>/'] is not false
```

(The rule's own marker is spelled out in `tests/test_static_checks.py` as a concatenation, and this
note redacts the paths the same way so it does not become a fourth violation of the rule it reports.)

Each hardcodes an absolute assets path in a single line; `git show e11385d` proves they arrived in
that commit and `git diff --stat e11385d..dev/4-w7` proves dev4 changed only
`tests/fixtures/synth_assets.py` and added `tests/test_fixture_shape.py`. `docs/review/**` is
outside dev4's write scope this round, so the fix belongs to whoever owns that directory: pass the
assets dir as an argument, or resolve it the way `tests/fixtures/synth_atree.assets_dir` does.

The same four recovered files also no longer run where they now live:

```
py -X utf8 docs/review/w5_dev4_census.py            exit=1 ModuleNotFoundError: No module named 'synth_atree'
py -X utf8 docs/review/w5_dev4_range_law.py         exit=1 ModuleNotFoundError: No module named 'dev4_w6_census'
py -X utf8 docs/review/w5_dev4_shape_gap.py         exit=1 ModuleNotFoundError: No module named 'dev4_w6_census'
py -X utf8 docs/review/w5_dev4_replica_stability.py exit=1 ModuleNotFoundError: No module named 'synth_assets'
```

They were probes that imported a sibling probe and a fixture package through `sys.path` entries
pointed at `worktrees/dev4`. `tests/test_fixture_shape.py --print` is the tracked, runnable
replacement for the range census, and it emits the same columns as section 3.

## 7. What this change does not claim

The replica is still a small stand in for a shipped bake, and two gaps stay open:

* **Geometry volume.** After the change tier A holds `voxels` 29500 against a shipped 1582185 and
  `sum_num_bricks` 2481 against 299451 (round 5 measured 3191 and 1252: the change moved these
  toward the shipped shape, it did not close them). The fixture writes one 8 triangle cube per
  archetype; a shipped archetype carries 586 triangles and a ladder of up to nine voxel rows over
  tens of thousands of bricks. Closing that needs real mesh content, which is a bake data question,
  not a range law question.
* **Archetype first leaf ordering.** Round 5 reported the replica's first leaf per archetype in
  creation order, not the shipped DFS order. Not touched here.
* Byte equality was never the target and is not claimed: `docs/review/w5_dev4_replica_stability.txt`
  shows the writer is deterministic run to run (both compress modes, `run1 == run2`,
  `manifest_equal True`), and a replica of tier A is 1106660 bytes against a shipped 56686507.

## 8. Not verified

* `AssemblyTreeResources.h` itself. The path in the brief (`GitHub/ARP/Source/AssemblyTree/Builder/`)
  does not exist on this machine, so what the two entries mean is stated from `docs/FORMAT.md`
  `:399-400` and `:431-439`, which quote `AssemblyTreeResources.h:106-112` and
  `Encode/AssemblyTreeEncode.cpp:158-168`. The claim "(0, 1) is material table order" is measured on
  the bytes and consistent with those quotations, but it is not read off the header directly.
* Whether any `atreeviewer/**` consumer takes a materially different path on a two range row. The
  reader side of this (`render.geometry.element_ranges`, `core.model` element material, the material
  mask check) was exercised through the existing suites in the quick tier, which passed; no new
  product code path was opened by this change, and none was audited for it.
* The full tier. It needs the shipped assets and a raised budget; dev5 owns the tier timing.

## 9. Delivery record

```
git log --oneline e11385d..dev/4-w7
<tip>   docs(review): name the commit shas the delivery record had left as a placeholder
e2c4aba docs(review): state the shipped material range law the fixture now reproduces
0601627 tests: pin the shipped material range law on the synthetic bake
6dfe446 fixtures(wip): make a synthetic bake carry the shipped material range law
```

A note cannot contain the hash of the commit that carries it, so the line above stays a placeholder
on purpose: `git log --oneline e11385d..dev/4-w7` prints the tip, and the three hashes below it are
fixed. The generator half, the suite half and this note are separate commits, so `git show --stat`
names one concern per commit: `6dfe446` touches `tests/fixtures/synth_assets.py` (130 insertions,
7 deletions), `0601627` adds `tests/test_fixture_shape.py` (540 lines) and `e2c4aba` adds this file.
Nothing is pushed, `main` is untouched, and no commit contains a file outside those three paths.
