# v4 gap list and blast surface (dev5 forensics)

Status: evidence only. No product code in this document was changed.
Baseline measured: `c04c55f` on `dev/5`, main plus the test-cache gate fix; sections 2
to 5 are the record of that **pre-v4 baseline**, and the container work they call a
blocker has merged. Section 1's v4 rows are the **pre-dedup** bake, not the shipped one.

Produced by: dev5, the full-stack engineer, wave 1, 2026-12-13.
Companion tool: `tools/_v4survey.py` (read only, imports nothing from `atreeviewer`, so it
measures the bytes rather than what the current reader is able to see).

```
py tools/_v4survey.py --order --json                       # the v4 assets at the top level
py tools/_v4survey.py --dir <checkout>/assets/yoshino_cherry_01/2026.6.5 --order --json
```

Raw output of those two runs is kept, unedited, at `cache/tmp/dev5_v4_final.json` and
`cache/tmp/dev5_v3_final.json`, and the two selftest runs at `cache/tmp/dev5_st_v4.json` /
`dev5_st_v3.json` (plus their `.txt` transcripts). `cache/` is gitignored, so those files are
this worktree's scratch, not part of the deliverable; every number in section 1 and 2 is
reproducible from the tool in a checkout that has the assets.

Reference for the target layout:
`ARP/Source/AssemblyTree/Builder/AssemblyTreeResources.h:32-67,155-167` and
`AssemblyTreeResources.cpp:28,59-108` (`static_assert(sizeof(FileHeader) == 168)`,
`static_assert(sizeof(PackedInstance) == 52)`, `constexpr uint32_t kContainerVersion = 2`,
`FormatVersion = 4` in `AssemblyTreeDefinitions.h:78`).

---

## 1. Measured truth: the four shipped assets, both versions

### 1.1 Container and header

| fact | v3 measured | v4 measured | source |
| --- | --- | --- | --- |
| magic | `ATRE` | `ATRE` | bytes 0..3 |
| `container_version` | 2 | **2** (unchanged) | byte 4 |
| `format_version` | 3 | **4** | byte 8 |
| `flags` | 1 (lz4 frame) | 1 (lz4 frame) | byte 12 |
| `payload_size` | sum(counts * v3 sizes), exact | sum(counts * v4 sizes), exact | byte 16 |
| head length | 240 | **168** | `static_assert` |
| lz4 frame magic | at byte 240 | at byte **168** | decompress succeeds both ways |
| `builder_version` | `"ARP AssemblyTree Builder 2.0.0"` @32 | **field gone**; @32 reads `"@"` = 0x40 = `num_rays` 64 | `read_head`/`v3_head` |
| `max_cluster_bricks` | 128 @116 | **field gone** | |
| tail pad | 4 bytes @236 | **field gone** (168 is the last field end) | |
| counts table | @188 | **@120** | |

Measured field ranges in the 168 byte head, from `FileHeader`: magic 0..4,
`container_version` 4..8, `format_version` 8..12, `flags` 12..16, `payload_size` 16..24,
`voxel_materials_mask` 24..32, build settings 32..56 (`num_rays` 32, `ray_back_up` 36,
`separable` 40, `voxel_ndf` 44, `voxel_opacity` 48, `normal_precision` 52), attribute
quantization 56..76 (`normal_bits` 56, `uv_bits` 60, `num_tex_coords` 64, `has_tangents`
68, `bHasVertexColors` 72), bounds 76..116 (`meshBoundsMin` 76, `meshBoundsMax` 88,
`meshSphereBounds` 100), `num_materials` 116..120, `counts[12]` 120..168. There is no
padding and no reserved tail.

### 1.2 Element sizes and the array table

| # | array | v3 size | v4 size | changed |
| --- | --- | --- | --- | --- |
| 0 | material_names | 1 | 1 | no |
| 1 | instances | **56** | **52** | yes: `part_index` deleted |
| 2 | nodes | 76 | 76 | no (field meanings moved, see 1.4) |
| 3 | voxel_cluster_indices | 4 | 4 | no |
| 4 | clusters | 64 | 64 | no |
| 5 | material_ranges | 12 | 12 | no |
| 6 | decode_infos | 64 | 64 | no |
| 7 | mesh_positions | 12 | 12 | no |
| 8 | mesh_indices | 4 | 4 | no |
| 9 | mesh_attributes | 1 | 1 | no |
| 10 | bricks | 20 | 20 | no |
| 11 | voxel_attributes | 1 | 1 | no |

Reading v4 counts with the v3 size tuple overshoots by exactly `4 * instances`, and it is
the only overshoot: A +4724, B +3148, C +2472, D +584 bytes. So a v4 asset cannot be
"sliced" by the old table even approximately; `payload_size` stops matching and
`array_views` would run off the end.

### 1.3 Counts, per asset (measured; the v4 rows are the retired pre-dedup bake, not the shipped 1236 / 842 / 637 / 165 of `cache/w3_numbers/constants.json`)

```
array order (current names): material_names instances nodes voxel_representation_indices
             representations material_ranges decode_infos mesh_positions mesh_indices
             mesh_attributes bricks voxel_attributes

A v3 [108, 1181, 2361,  8827, 1237, 2474, 1237, 1362151, 5749020, 10897208, 299797, 18891972]
A v4 [108, 1181, 2361, 13549, 1263, 2526, 1263, 1362151, 5749113, 10897208, 442037, 28589604]
B v3 [108,  787, 1573,  5657,  843, 1686,  843, 1362151, 5749020, 10897208, 253705, 16888980]
B v4 [108,  787, 1573,  8803,  869, 1738,  869, 1362151, 5749113, 10897208, 395080, 26547816]
C v3 [108,  618, 1235,  4041,  639, 1278,  639,  151558,  639195,  1212464,  89441,  6079656]
C v4 [108,  618, 1235,  6511,  649, 1298,  649,  151558,  639228,  1212464, 105922,  7164348]
D v3 [108,  146,  291,   922,  167,  334,  167,  151558,  639195,  1212464,  34897,  2384040]
D v4 [108,  146,  291,  1504,  177,  354,  177,  151558,  639228,  1212464,  51149,  3464820]
```

What did **not** change between the two bakes, per tier: `instances`, `nodes`,
`leaf_nodes`, `material_names` bytes (108), `num_materials` (2),
`voxel_materials_mask` (0x3), `num_tex_coords` (1), `has_tangents`/`has_vertex_colors`
(0), `normal_bits` (8), mesh attribute stride (8), voxel attribute stride (12),
`mesh_positions` count, `mesh_attributes` bytes, `decode_infos == clusters`,
`material_ranges == 2 * clusters`, root `parent_lod_error` (1e10), `meshBoundsMin` and
`meshBoundsMax` identical to the last float bit (the LOD sphere **radius** is not, see 5.5).

What changed on that pre-dedup bake, and by how much (retired words kept):

| tier | file MiB | payload MiB | clusters | voxel clusters | voxel_cluster_indices | bricks | voxels | voxel bytes | max mip | levels per part |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| A | 53.98 -> 63.32 | 72.09 -> 84.07 | 1237 -> **1263** | 1230 -> 1256 | 8827 -> 13549 | 299797 -> 442037 | 1574331 -> **2382467** | 18.0 -> 27.3 MiB | 11 -> **15** | [5,6,6,6,8,8,9] -> [9,10,10,10,12,12,13] |
| B | 51.76 -> 61.05 | 69.16 -> 81.08 | 843 -> **869** | 836 -> 862 | 5657 -> 8803 | 253705 -> 395080 | 1407415 -> 2212318 | 16.1 -> 25.3 MiB | 10 -> **17** | [5,6,6,6,8,8,9] -> [9,10,10,10,12,12,13] |
| C | 9.93 -> 10.99 | 13.06 -> 14.42 | 639 -> **649** | 636 -> 646 | 4041 -> 6511 | 89441 -> 105922 | 506638 -> 597029 | 5.8 -> 6.8 MiB | 10 -> **15** | [5,6,6] -> [9,10,10] |
| D | 6.26 -> 7.31 | 8.32 -> 9.67 | 167 -> **177** | 164 -> 174 | 922 -> 1504 | 34897 -> 51149 | 198670 -> **288735** | 2.3 -> 3.3 MiB | 8 -> **10** | [5,6,6] -> [9,10,10] |

Two facts the wave-2 plan has not accounted for:

* **The pre-dedup bake gained four levels per representation**, not one: a ladder that
  was 5 to 9 rows deep read 9 to 13 there. The 2026-12-13 bake is back to 5 to 9 (keys
  `max_span`, `span_census`) and the band ceiling is 17 (`mip_max` 16 on A and B, 13 on
  C, 10 on D), so any ceiling, band count or label width derived from a ladder needs
  the re-bake. `ui/hierarchy_outline.py:109-117` still names mip 17 and a 13 level ladder.
* `mesh_indices` grew (A +93, C/D +33), so the mesh is no longer byte-identical either.
  `mesh_positions` and `mesh_attributes` counts are unchanged, so only the index stream
  moved: 1916340 -> 1916371 triangles on A/B, 213065 -> 213076 on C/D.

### 1.4 PackedNode: same bytes, moved meaning

Offsets are identical, so nothing in the reader breaks structurally. The meanings that
moved, from the header comments:

| field | offset | v3 meaning in `docs/FORMAT.md` | v4 meaning in `AssemblyTreeResources.h` |
| --- | --- | --- | --- |
| `lod_error` | 40 | "error of the node's coarsest voxel level" | "Error of the node's coarsest representation" |
| `parent_lod_error` | 44 | parent's coarsest | `parentMinError`: "Finest error of the parent's representations" |
| `mip_level` | 48 | depth-ish band | "Distance to the finest level below: 0 for a leaf, max over the children plus one" |
| `voxel_index_count` | 72 | "how many, ordered **coarse to fine**" | "Number of voxel clusters, ordered **fine to coarse**: LOD0 is the finest" |

`parent_lod_error` is the one that changes behaviour rather than prose. Re-measured on
the 2026-12-13 bake through `core/container.py`, it equals the parent's single stored
span entry on every non-root row -- 2360/2360 on A, 1572/1572 on B, 1234/1234 on C,
290/290 on D -- and the root reads 1e10. Wave 1 called that the span **maximum** and set
it against the builder comment `parentMinError`, but these bytes hold no contradiction:
every parent owns exactly one level (key `internal_census`), so its maximum is its
minimum. Open question Q1 below; the viewer's reading is ruled by 10.89, not by guessing.

### 1.5 The LOD span order, proven on the bytes

For every node with a voxel span, the sequence of `clusters[voxel_cluster_indices[...]].lod_error`.
Only spans with two or more levels are counted, because a one level span is vacuously both
monotone and tie free; `spans` is every node that owns a voxel cluster. v4 rows: the 2026-12-13 bake, keys `order`.

```
                                          A          B         C         D
v3 spans (nodes with >=1 level)          2361       1573      1235       291
v3 multi level spans                     1182        788       619       147
v3   strictly descending (coarse first)  1182        788       619       147   (all)
v3   strictly ascending / ties / neither     0          0         0         0

v4 spans (nodes with >=1 level)          2361       1573      1235       291
v4 multi level spans                     1181        787       618       146
v4   strictly ascending (fine first)      1087        786       618       146
v4   one tie, always the last pair            94          1         0         0
v4   tie anywhere else / triple / decrease     0          0         0         0
v4   first entry is the span minimum     1181        787       618       146   (all)
v4   last entry is the span minimum         0          0         0         0
```

Reading: the flip is total and clean, and it survives the re-bake. **In v3 every multi
level span is strictly descending; in v4 every multi level span ascends, and 8 per cent
of them (94 of 1181 on A, 1 of 787 on B, none on C or D) end in a tied pair.** v3 has no ties at all.

Tie example, A node 55, representation ids 1..9 (key `tied_spans_first20`):

```
0.001795 0.002628 0.003848 0.005634 0.008249 0.012078 0.017683 0.025890 0.025890
   LOD0    LOD1     LOD2     LOD3     LOD4     LOD5     LOD6     LOD7     LOD8
```

Span length distribution on the shipped bake, which also proves the internal node claim:

```
v3 A {1:1179, 3:1, 5:251, 6:572, 8:264, 9:94}   v4 A {1:1180, 5:251, 6:509, 7:63, 8:264, 9:94}
v3 D {1:144, 3:1, 5:101, 6:45}                   v4 D {1:145, 5:101, 6:45}
```

The 1 length spans are exactly the internal nodes (1180 = 2361 - 1181 on A, 145 =
291 - 146 on D) and every internal node owns exactly one voxel cluster in v4, while v3
had one odd node with a 3 length span. The multi length spans are exactly the leaves.

### 1.6 `part_index` is derivable, so its deletion is lossless

`AssemblyTreeResources.h` keeps `PackedInstance = {float transform[3][4]; float maxScale;}`.
The viewer's `part_of_mesh_cluster` and `resource.parts()` read `instances["part_index"]`.
Measured on the v3 assets, where both the field and the cluster order still exist:

```
A: part_index distinct 7, values [0..6]; mesh clusters [0, 10, 19, 28, 35, 42, 49]
   rank of node.mesh_cluster_index among mesh clusters == instances[instance].part_index
   for 1181/1181 leaves, 0 disagreements
D: part_index distinct 3, values [0, 1, 2]; mesh clusters [0, 7, 14]; 146/146 agreement
```

And on the pre-dedup bake the v4 run structure was unchanged in kind, in retired words:

```
A v4 cluster runs (14 runs, 7 mesh runs, 7 voxel runs, mesh runs wider than one 0,
                   adjacent mesh runs 0):
   [mesh 0][vox 1..13][mesh 14][vox 15..26][mesh 27][vox 28..39][mesh 40][vox 41..50]
   [mesh 51][vox 52..61][mesh 62][vox 63..72][mesh 73][vox 74..1262]
   mesh ids [0, 14, 27, 40, 51, 62, 73]; 7 parts, same count as v3's part_index 0..6
D v4 cluster runs (6 runs, 3 mesh runs, 0 wide, 0 adjacent):
   [mesh 0][vox 1..10][mesh 11][vox 12..21][mesh 22][vox 23..176]
   the leaf claimable block is indices 0..31 (3 mesh + 29 part levels = 32 clusters,
   18.1 percent); indices 32..176 (145) are the internal node proxies
C v4 cluster runs: [mesh 0][vox 1..10][mesh 11][vox 12..21][mesh 22][vox 23..648]
   the last voxel run was 626 wide because part 2's 9 levels were contiguous with the
   617 internal proxies, so run walking could not separate them
```

So `instances` stays in DFS leaf order (1181 distinct `instance_index` over 1181 leaves,
146/146 on D), each leaf's span is exactly `arange(owner row + 1, owner row + count)`, and
a block is named by its mesh row alone -- 0,10,19,28,36,43,50 on A and B, 0,7,14 on C and
D on the shipped bake (key `mesh_row_ids`). Retiring `part` as a stored concept was safe
and the word rename landed with it: wave 1 counted 1354 hits in the package (1222
`cluster` substrings, 132 standalone `part`), 26 shader lines and 1870 more in `tests/`
and `tools/`, counted with a case-insensitive `re.findall` of each word over the whole
files, so comments and docstrings are included; the per-file counts are in 4.x.

### 1.7 The BVH was rebuilt, so node ids are not stable identifiers

This is the finding that decides how much of the test corpus can be patched by number
substitution. Same tier, same instance set, same node **count**, different tree:

```
                     A            B           C           D
nodes              2361 = 2361  1573 = 1573  1235 = 1235  291 = 291      (count only)
instances          1181 = 1181   787 =  787   618 =  618  146 = 146
instance set         identical (1181/787/618/146 values, no additions, no removals)
leaf order, positional agreement of instance_index over leaves in node order
                     4/1181      0/787       5/618       0/146         (0.0 - 0.8 %)
child0 equal at the same node id       52.2 %  50.7 %     50.9 %        51.9 %
child1 equal                           34.8 %  32.7 %     33.3 %        35.7 %
mip_level equal                        33.1 %  32.1 %     32.1 %        35.1 %
voxel_index_count equal                26.5 %  25.2 %     25.3 %        25.4 %
voxel_index_offset equal                1/2361  1/1573     1/1235        1/291   (node 0 only, which is 0)
per node bounds_min max abs delta       8.5523  5.8429     2.7369        1.7396
per node bounds_max max abs delta       9.7092  5.9208     2.8066        1.8930
root child1                          1462->1248 976->1138  750->312     248->138
root lod_error (coarsest)          0.615686->0.353970 ... 0.141160->0.072558   (all halved or less)
mesh_cluster_index values          A v3 [0,10,19,28,35,42,49]  ->  v4 [0,14,27,40,51,62,73]
```

Reading: about half the `child0` agreements are leaves naming `K_INVALID`, not structure. The
leaf sequence agreement is effectively zero. Node 4 in v4 is a different twig than node 4 in
v3, and every cluster id moved as well (the mesh clusters are further apart now because four
levels were inserted per part). The root's coarsest error dropped, which is the same fact as
the deeper ladder: the tree got taller and its coarsest level got finer.

Consequences, in the order they bite:

* Any hierarchy derived number is re-derived from the new asset, not scaled: depth per node,
  node bounds, `node_summary`, `representations(node)`, the outliner row order, the debug
  overlay geometry.
* The four deprecated v3 assets and the four shipped v4 assets are **not** two views of one
  tree. A v3 recorded id means nothing in v4. There is no compatibility path to write.
* Saved state keyed by material name is safe (`materials.py:979-995` writes
  `{"format_version": 2, "materials": ...}` keyed by the USD material paths, and the material
  table is unchanged: 108 bytes, 2 names, mask 0x3). Nothing in the archive path keys on a
  node id, so presets carry no migration problem.
* Dock layout (`ui/dock_manager.py`, `LAYOUT_VERSION = 5`) keys on panel names, also safe.

Every row above was re-measured a second time with a throwaway probe after the document was
written, and reproduced: the leaf `instance_index` agreement is 4/0/5/0 out of 1181/787/618/146,
the child0/child1/mip/voxel_index_count percentages are as printed, `voxel_index_offset` agrees
on exactly one node per asset (node 0), and the instance **set** is identical in all four tiers.

---

## 2. Format gate behaviour on the untouched baseline

All of this is the current reader meeting the new assets. The gate is the first thing to
fail and it hides everything behind it.

### 2.1 Collection count

The brief asked for `py -m pytest tests -x -q --co`. **That command cannot run and the
project forbids it deliberately**: `tests/test_static_checks.py::StaticCheckTest.test_no_pytest`
asserts pytest is absent from the tree and `tests/selftest.py` is the only entry point.

```
$ py -m pytest tests -x -q --co
No module named pytest

$ py -c "import unittest; ... unittest.TestLoader().discover('tests')"
1153 tests collected across 15 suites
```

`py tests/selftest.py --list` does **not** print a case count - it prints the subsystem role
table (14 modules with owners) and the contract members still owed, all `RESOLVED`. The
cross-check that does work:

```
$ py -c "direct count of ^\s*def test_ in tests/test_*.py"
1153 methods in 15 files            # matches the loader exactly

$ py -c "unittest.TestLoader().discover('tests', pattern='test_*.py')"
1153 cases, 15 modules
```

The tier ledger `selftest` wrote from the run below holds 1151 entries, 5 of which are
harness steps (`steps.asset default_lz4`, `default_raw`, `torture_lz4`, `torture_raw`,
`steps.demo`) rather than unittest cases, i.e. 1146 executed cases; `selftest` does not run
every method in every tier, so do not budget against the total, budget against wall time.

### 2.2 Loading asset D, real error chains -- a 2026-12-12 transcript, superseded

```
$ py -m atreeviewer.cli --load <assets>/yoshino_cherry_01/Tree_Yoshino_Cherry_01_D.atree --command info
{"ok": false, "cmd": "load", "data": {}, "ms": 5.0936,
 "err": "AtreeFormatError: Tree_Yoshino_Cherry_01_D.atree: format version 4 is not supported, expected one of [3]"}
{"ok": false, "cmd": "info", "data": {}, "ms": 0.0145,
 "err": "no asset loaded, run 'load <path>' first"}

$ py -m atreeviewer.cli --fallback-reader --load <same path> --command status
{"ok": false, "cmd": "load", "data": {}, "ms": 5.2541,
 "err": "AtreeFormatError: ... format version 4 is not supported, expected one of [3]"}   <- still the core message

$ py -c "from atreeviewer.cli import _fallback; _fallback.FallbackReader(open(path,'rb').read(), path)"
atreeviewer.cli._fallback.AtreeFormatError: unsupported format version 4, only 3 is readable
```

The transcript above is the 2026-12-12 pre-gate state, kept as history. Both readers now
accept `(4,)` (`container.py:37`, `_fallback.py:54`) and refuse a format 3 file with the
same frozen sentence (`container.py:322-333`, `_fallback.py:668-675`), before any size check.

`--fallback-reader` does **not** force the fallback: `_resource_loader` prefers the core
reader whenever `atreeviewer.core.resource` imports (`controller.py:600-611`, docstring at
:504), so the fallback runs only when the core module is absent. That makes
`_fallback.py`'s second copy of the layout unreachable in any environment that has numpy -
which is every test environment here. It stays visible only because
`FallbackParityTest` and `FallbackHeaderSymmetryTest` call it directly (order_impact R7).

The retired tier D file under `assets/yoshino_cherry_01/2026.6.5/` no longer loads either.
Before the gate it answered `nodes 291, clusters 167, ... format_version 3`, in retired
words. Measured 2026-12-13 through `core.resource.load`:
```
AtreeFormatError: Tree_Yoshino_Cherry_01_D.atree: format version 3 is not supported, this build reads format 4
```

### 2.3 Selftest totals

```
$ ATREEVIEWER_ASSETS=<checkout>/assets/yoshino_cherry_01 py tests/selftest.py --budget 600
TOTAL 1036 pass, 20 fail, 92 error, 7 skip (0 blocked) in 33.62s        (exit 1)

$ ATREEVIEWER_ASSETS=<checkout>/assets/yoshino_cherry_01/2026.6.5 py tests/selftest.py --budget 600
TOTAL 1150 pass, 1 fail, 0 error, 7 skip (0 blocked) in 41.15s          (exit 1)
```

Both runs were repeated once more, to check that the totals are stable and not an artifact of
the tier ledger state. The ledger is rewritten by every run, so the pre-measurement copy is
kept at `cache/tmp/dev5_tier_ledger.bak.json`:

```
v4 assets  TOTAL 1036 pass, 20 fail, 92 error, 7 skip   in 35.09s   (json cache/tmp/dev5_st_v4.json)
v3 assets  TOTAL 1150 pass, 1 fail, 0 error, 7 skip      in 43.40s   (json cache/tmp/dev5_st_v3.json)
```

Same counts as the first pair. Diffing this worktree's ledger before (`cache/tmp/dev5_tier_ledger.bak.json`,
written 2026-12-12T10:21:11Z, 1085 cases, 83.99 s) and after my runs: 66 cases gained their first
recorded timing, 963 of the 1085 previously recorded timings moved (the two v3/v4 runs finished in
41.15 s and 43.40 s, so this session ran about twice as fast as the stored record), nothing was
dropped, and exactly one status changed - the `ATREEVIEWER_ASSETS` artifact below, which is now
recorded as FAIL in this worktree's ledger and should be ignored there.

The v4 run is *faster* than the v3 run despite carrying 51 % more voxels, because 92 of its
cases die in `setUpClass` before they load anything. That is why the timings in section 6 must
be re-measured after the gate is fixed, not scaled from these numbers.

The single v3 baseline failure is `test_core_format.DepsTest.test_assets_dir_is_discovered_not_hardcoded`
(asserts the discovered path endswith `assets/yoshino_cherry_01`, `tests/test_core_format.py:4160`).
It is an artifact of my `ATREEVIEWER_ASSETS` override pointing at a subdirectory, not a
regression. The worktree has no `assets/` (gitignored), so the override was the only way
to measure without copying 143 MB into the worktree.

Split of the 112 bad rows in the v4 run:

* **Gate failures, one root cause** (92 errors + most of the 20 fails). Every case that
  loads a real asset dies in `setUp`/`setUpClass` on the version message. Concentrated in
  `test_core_format` (70 of the 92 errors), plus `test_cli_end_to_end.RealAssetTest`,
  `test_cli_vram_pressure.TightBudgetPressureTest` (whole class errors in `setUpClass`,
  which is why the suite shows only 2 pass), and `test_ui_app` load cases.
* **Collateral failures that are NOT the gate** and will survive a container fix:
  * `ContainerHeaderMagicTest.test_a_normal_bit_count_the_record_cannot_store_is_refused`
    -> `AssertionError: 146 != 8`. `tests/test_core_format.py:3889` pokes raw header bytes
    `124:128` to corrupt `normal_bits`. In v4 offset 124 is `counts[1]` (instances = 146).
    The test silently changed meaning instead of failing loudly. `normal_bits` is at 56.
  * `FailurePathTest.test_corrupt_lz4_stream` -> `AssertionError: b'e6\x00\xf2' != b'\x04"M\x18'`.
    Assumes the lz4 frame magic sits at byte 240; in v4 it sits at 168.
  * `FailurePathTest.test_array_table_contradicts_payload_size` and
    `test_short_payload` -> the payload error the case wants to observe is unreachable
    because the version gate answers first. These are masked, not fixed.
  * `GuiLinkageTest.test_offscreen_window_starts_loads_and_closes` -> `'' != 'tree_yoshino_cherry_01_d.atree'`,
    downstream of the failed load.
* **Paired sites**: `FallbackParityTest.*`, `FallbackHeaderSymmetryTest.*`,
  `FallbackVoxelFieldTest.*` fail with both readers, so container.py (dev3) and
  `cli/_fallback.py` (dev6) must change in the same commit or parity tests stay red.

### 2.4 What a v4 head looks like through the v3 dtype

The gate is what saves us. Read the same head through the retired 240 byte `HEADER_DTYPE`
as if the gate were absent (measured 2026-12-13 on the shipped tier A file):

```
field                 v3 offset   what v4 really keeps there        read result (tier A)
magic                 0           magic                             "ATRE"  (survives)
container_version     4           container_version                 2       (survives)
format_version        8           format_version                    4       (survives)
flags                 12          flags                             1       (survives)
payload_size          16          payload_size                      75679092(survives)
voxel_materials_mask  24          voxel_materials_mask              3       (survives)
builder_version       32          num_rays                          b"@"    (0x40 = 64, the string
                                                                             ends on num_rays' own
                                                                             zero high byte)
num_rays              96          meshBoundsMax[2], integer view    1088311772 (= 6.947f bit pattern)
max_cluster_bricks    116         num_materials                     2
normal_bits           124         counts[1] = instances             1181  (146 on D)
num_tex_coords        132         counts[3] = voxel indices         8888
mesh_bounds_min       144         counts[6], counts[7], counts[8]   three denormal floats, print 0.0
num_materials         184         payload: material name text       1499424101 = "ee_Y"
counts                188         payload: material name text       1768452975, 1130327918, ...
tail_pad              236         payload: material name text       1818386789 = "eabl"
```

The first 32 bytes are byte compatible, so a reader that skipped the gate would still get a
correct `payload_size` and compression flag, would decode `builder_version` as a one byte
string, and would get an array table full of 1.7e9 sized material name text. `array_views`
would ask for gigabytes; the payload sum check at `container.py:374-391` and the range bound
at `:648-652` turn that into an error instead of an allocation stall. Those two plus the version
gate are all that stands between a v4 asset and a silently wrong `Resource`.

Two details that make a mis-parse look healthy rather than broken: eleven of the twelve
aliased `counts` slots read the same material name text in all four assets, and the fifth
moves by exactly 256 per tier (1294942559, 1294942815, 1294943071, 1294943327 for A to D,
measured 2026-12-13). `max_cluster_bricks` also reads as 2 on every asset because that is
v4's real `num_materials`, so an obviously sane number appears where a retired field is.

---

## 3. Top ten gaps, severity ordered

1. **The version gate rejected every shipped asset** (older tree: `core/container.py:25`
   `SUPPORTED_FORMAT_VERSIONS = (3,)`, gate at `:290-293`; `cli/_fallback.py:423-424`).
   Nothing else in this list is reachable until it is. Blocking, trivially findable.
2. **`HEADER_SIZE = 240` plus the whole `HEADER_DTYPE`** (`core/container.py:23,60-91`,
   `DOCUMENTED_OFFSETS` `:103-129`, `parse_header` `:405-412`, tail slice `:455-461`).
   Six fields move, three disappear. Risk: silent mis-parse rather than a crash for any
   code that skips the gate, because the shared 32 byte prefix decodes identically.
   Coupled: `cli/_fallback.py:29,61,413-492`, `tests/fixtures/synth_atree.py:45,822-841`.
3. **The voxel span order is reversed, 35 % of leaf spans tie, and the position arithmetic
   that reads "coarsest" from an index is duplicated** (evidence 1.5). Four independent
   places decided by stored position at the snapshot: `core/model.py:479-519` (`argsort(-errors)`
   plus the docstring that claims the container stores descending), `core/model.py:917-967`
   (`_build_representatives`, scans stored positions with strict `>` / `<=` tie breaks), and
   the `default_representation` copies (`core/resource.py:329-348`, `:344` `reps[0]`, `:348`
   `reps[-1]`, `cli/controller.py:1215-1251`, `ui/facade.py:2394-2413`,
   `cli/_fallback.py:640-650`). Risk class: **silently wrong LOD**. Each one is a one line fix
   and each one keeps running and keeps returning a legal cluster id if left alone.
4. **The re-bake rebuilt the BVH, so node and cluster ids are not stable across versions**
   (evidence 1.7). The counts match, the tree does not: leaf `instance_index` positional
   agreement 4/1181, 0/787, 5/618, 0/146; every mesh cluster id moved; per node bounds differ
   by up to 9.71 units. 41 test call sites pass a literal node or cluster id into a real asset
   path and will keep passing while measuring a different subtree (5.3). No cached id survives;
   the pixel baselines and the outliner row order are consequences of this, not of the header.
5. **`instances["part_index"]` no longer exists** (the 7 v3 reads are gone, so a
   reader that kept one reads a field the file does not store. The retirement is
   named at `core/model.py:373`, `core/resource.py:399,805`, `cli/_fallback.py:29`,
   and `container.py:984` defines the v4 record. A missing structured
   field raises `KeyError` on first use, so this is a crash, not a wrong answer. Measured in
   1.6 the value was derivable anyway, which is what makes the retirement safe.
6. **LOD ladder depth changed by +4 levels per part and mip max 11 -> 17** (evidence 1.3,
   1.5). Breaks `ui/hierarchy_outline.py:109-111`, `MAX_MIPS = 32` headroom is now genuinely
   used, band label formatting, and every synthetic fixture that writes a 5/6/8/9 level ladder.
7. **Every "measured truth" constant in the tests is now wrong** (section 5). The
   containers of these numbers are `test_core_format.py:147-150`,
   `test_cli_end_to_end.py:139-154,2572-2576`, `test_cli_vram_pressure.py:4-6,11-12`,
   `test_render_voxel.py:1642-1643,1980`, plus README and CONTRACT prose. Patching them by
   scaling is not enough because of gap 4.
8. **Pixel baselines and the on-disk caches are bound to the v3 tree**
   (`tools/pixel_baseline/` 5 tracked PNGs, `tools/visual_acceptance.py:232,272,350`,
   `docs/review/bake_manifest.md` recording the shipped D bytes 6567570 and
   `docs/review/v4_truth.md:444` the v3 6561763). Three of the five baselines are
   the geometry moved, not only the label text.
9. **VRAM and time ceilings were calibrated on the retired bake.** The growth quoted here
   (voxels +51 %, bricks +47 %, lz4 +17 %) was the pre-dedup artifact; the shipped bake is
   within 1 % of the old volume (section 6.2). `tests/test_core_format.py:428` still holds
   `SUITE_BUDGET_SECONDS = 10.0`, `tests/selftest.py` a 50 s default guard against a
   measured 41.15 / 43.40 s, and `test_cli_end_to_end.py:1082` `CLI_TIMEOUT = 240.0`.
10. **Terminology retirement is a 1354 + 26 + 1870 hit rename with no back compatibility**
    (`part`/`cluster` -> `representation` in CLI command names, JSON keys, archive keys, UI
    copy). Biggest blast surface, lowest per-hit risk, highest conflict risk with other
    members, so it must be sequenced last and owned by one person.

---

## 4. Blast surface, file by file

Every `what pinned v3` cell in 4.1 to 4.7 is the 2026-12-12 snapshot: the site has since
landed in most files, and those cells say `landed`. Risk: blocker / high / medium / low.

### 4.1 core

| file | what pinned v3 at the 2026-12-12 snapshot | lines | status 2026-12-13 |
| --- | --- | --- | --- |
| `core/container.py` | landed (dev3): `HEADER_SIZE = 168` :34, `SUPPORTED_FORMAT_VERSIONS = (4,)` :37, `ARRAY_NAMES` :60, `ARRAY_ELEMENT_SIZES` (1, 52, 76, ...) :84, version gate in `ContainerHeader.validate` (def :303) :322-333, ladder gate in `validate_tree` stage 4 :747-776, `array_views` :911; `builder_version`, `max_cluster_bricks` and `tail_pad` are out of `HEADER_DTYPE` | 34, 37, 60, 84, 322-331, 747-776, 911 | closed for the layout |
| `core/model.py` | landed (dev2): `SPACE_LOCAL` / `SPACE_ASSEMBLY` :26-27 replace `SPACE_PART`, `space_name` (def :636) refuses a row no node references, `HierarchyIndex.representations` :689-707 returns the stored order and forbids a sort at :697-698; `part_index` survives only in prose at :373 | 26-27, 636, 689-707, 373 | closed; retired words remain in comments |
| `core/resource.py` | landed (dev2): no `builder_version` property (the only mention, :802, explains that the 168 byte header dropped it), `format_version` :167, `default_representation` no longer reads `reps[0]` as the coarsest, `cluster_space` and `part_of_mesh_cluster` are gone, and the summary publishes representation counts | 167, 802 | closed (dev2); `coarsest_voxel` / `finest_voxel` are the helpers |
| `core/decode.py` | landed: re-grepped 2026-12-13, zero `cluster` or `part` hits; brick and voxel decode were always layout clean | (naming) | closed |
| `core/materials.py` | `PRESET_FORMAT_VERSION = 2`, independent of the asset format | 74 | low |

### 4.2 cli

| file | what pinned v3 at the 2026-12-12 snapshot | lines | status 2026-12-13 |
| --- | --- | --- | --- |
| `cli/_fallback.py` | landed (dev6): `HEADER_SIZE = 168` :48, `SUPPORTED_FORMAT_VERSIONS = (4,)` :54, `ARRAY_NAMES` :76, `ELEMENT_SIZES` :94, `_RECORD_DTYPES` :251, version gate in `_parse_header` :743-749, span refusals in `_check_voxel_spans` :1092-1111. **Closed here (dev8 round 5):** `representations` (`:1357`) walks the stored span, its docstrings at `:31-35` and `:1358-1371` state that order, and the file's only `sorted(` is :611, an error message's key list | 48, 54, 76, 94, 251, 611, 743-749, 1092-1111, 1357 | closed (dev6 layout, dev4 sort, dev8 recheck) |
| `cli/controller.py` | landed: no `builder_version` and no `parts` output key anywhere; `_derive_summary` publishes `representations`, `voxel_representations`, `mesh_representations` :1269-1271, `_adopt` copies them :1046-1048, and the degraded reader is imported lazily by `_resource_loader` :771 and `_camera_module` :783 | 771, 783, 1046-1048, 1269-1271 | medium: a CLI reply still carries no `lod_index` (order_impact R1, Q9) |
| `cli/protocol.py` | landed: re-grepped 2026-12-13, zero `cluster` hits and the `coarse voxel to mesh` command prose is gone | - | closed |

### 4.3 ui

| file | what pinned v3 at the 2026-12-12 snapshot | lines | status 2026-12-13 |
| --- | --- | --- | --- |
| `ui/facade.py` | landed: `REPRESENTATION_KEYS` :634, one `default_representation` helper at :773 that answers `None` instead of a stand-in (:785-794), and the fake tree follows 10.79 (:2427-2451) | 634, 773-794, 2427-2451 | low: the facade publishes a rank, the CLI does not (Q9) |
| `ui/hierarchy_outline.py` | landed: `MAX_MIPS = 32` :117, the ladder badges :391-394, and row text that says `representation` twice (:425). **Open:** the `MAX_MIPS` comment :109-117 still quotes the retired census (mip 17, a 13 level ladder) where the shipped bake reads `mip_max` 16 and `max_span` 9 | 109-117, 391-394, 425 | low: prose inside a code comment, dev-owned file |
| `ui/main_window.py` | `SUPPORTED_SUFFIXES = (".atree",)`, `QFileDialog` rooted at `assets_dir()`; no `part`/`cluster` objectNames | - | low |
| `ui/dock_manager.py` | `LAYOUT_VERSION = 5`; QSettings keys are opaque (`dock/state`, `dock/layout_mode`, ...); widget objectNames carry no retired word | - | low; saved layouts survive the rename |
| `ui/material_editor.py` | `_start_dir` prefers `assets_dir()/Material`, which exists in the new layout | - | low |

### 4.4 render (python + wgsl)

| file | what pinned v3 at the 2026-12-12 snapshot | lines | status 2026-12-13 |
| --- | --- | --- | --- |
| `render/_fake.py` | landed: re-grepped 2026-12-13, zero `cluster` or `part` hits; the module mirrors `NODE_DTYPE` and its own comment carries the ordering | - | low: check its ladder direction against 10.79 before trusting a fake frame |
| `render/geometry.py` | landed (10.86): `DRAW_SPACE_*` :91-93, `normalize_draw_space` :842-858 raises `GeometryUploadError`, `draw_space_lane` :861-863, default `DRAW_SPACE_LOCAL` :870, and a size disagreement raises instead of flattening (:778-788) | 91-93, 778-788, 842-870 | closed |
| `render/shaders/common.wgsl` | landed: re-grepped 2026-12-13, zero `cluster` or `part` hits, so the `space` comment and the `Draw` field name are clean | - | closed |
| `render/shaders/voxel.wgsl`, `voxel_compute.wgsl` | landed: the 21 `cluster` occurrences are gone from both files (re-grepped 2026-12-13); neither ever carried ordering logic | - | closed |

`background.wgsl`, `debug.wgsl`, `mesh.wgsl` and `voxel_resolve.wgsl` carry **zero** hits of
either word, so the shader side of the rename is three files, not seven. The GPU `Draw`
struct field `cluster: i32` and `space: u32` carry no format version and no ordering, so the
v4 change does not touch the buffer contract; only the word does.

### 4.5 tests

Suite size at this read (2026-12-13, counted on the merged tree at `93b3663`): 1159 `def
test_` methods in 15 files - `test_ui_docks` 275, `test_core_format` 192, `test_cli_end_to_end`
128, `test_render_channels` 119, `test_ui_app` 104, `test_render_voxel` 72, `test_render_debug`
52, `test_static_rules` 57, the rest under 35 each. Only `test_core_format` (5) and
`test_ui_docks` (7) use `subTest`, so the loader and executed counts agree on every one.

| file | what pinned v3 at the 2026-12-12 snapshot | lines | status 2026-12-13 |
| --- | --- | --- | --- |
| `tests/fixtures/synth_atree.py` | landed (dev4): `FORMAT_VERSION = 4` :126, `HEADER_SIZE = 168` :128 with the extent assert at :287, no `part_index` lane (:290 says so in words), `add_group(mesh_representation, voxel_representations)` :2194, and the writer fixes each voxel span by `(lod_error, index)` at :683-700 so the bytes carry fine to coarse (order_impact R12) | 126, 128, 287, 290, 683-700, 2194 | closed for the layout |
| `tests/test_core_format.py` | layout asserts inverted; see 5.1 for what is still pinned | 405-414, 660-680, 2499-2560, 2961-2981, 3657-3671, 3835 | closed: `TRUTH` sits at :415-420 and pins 1236 / 842 / 637 / 165, with :405-414 filing 1263 / 869 / 649 / 177 as the pre-dedup bake; `docs/review/bake_manifest.md` and `v4_truth.md:58-61` agree. `ErrorWordingTest` (`:2554`) passes 4 of 4 at `93b3663` against the landed text, so the two that failed on 2026-12-12 (2535, 2553) closed; what is open is the ordering self-contradiction at :3657-3658 with the assert at :3671, which is dev1's |
| `tests/test_cli_end_to_end.py` | `ASSET_D` truth dict, tier sweep tuples, reply `format_version`, `test_wrong_format_version`, `ELEMENT_SIZES` parity | 334-350, 2394, 2572-2576, 4051-4052, 3747 | high: `ASSET_D` at :334-350 now declares itself format 4 (:336) and pins 177 rows / 51149 bricks / 288735 voxels, with the v3 numbers commented as "was" (:345-347); `v4_truth.md:61` measures the shipped tier D at 165 rows / 34853 bricks. This worktree carries no `assets/`, so dev8 records the two spellings rather than re-running the comparison |
| `tests/test_format_synthetic.py` | landed: the parity assert now reads the shipped table `(1, 52, 76, 4, 64, 12, 64, 12, 4, 1, 20, 1)` at :110, and the raw-offset cases follow `HEADER_SIZE` | 110, 147, 157 | closed |
| `tests/test_static_rules.py` | `assertEqual(errors, sorted(errors, reverse=True), "representations must arrive coarse to fine")`; the batch-vs-owner comparison the rule depends on | 1126, 1048-1075, 1099-1127 | high, and measured: :1126 passes at `93b3663` because the `resource` it reads is the **fallback** one (the test hides the strict role at :1086, and `FallbackResource.representations` hands coarse-first dicts), so the rule pins the order 10.79 retires and cannot see the strict reader's rows. It moves in dev4's commit, not before it |
| `tests/test_cli_vram_pressure.py` | the module docstring :3-17 now reads the format 4 container (2361 nodes, 1236 rows, 299451 bricks, 1582185 voxels, 1916371 triangles at `:5-6`) and files the retired bake (1263/442037/2382467, 25.9 GB) at `:11-12` as past, so "quotes the retired bake as current" is no longer the defect | 4-6, 11-12, 81, 251 | closed: the docstring reads 1236 / 1582185 (`:5-6`); `bake_manifest.md` carries 56686507, which the test does not restate; 4 MiB ceilings are dev4's call. |
| `tests/test_render_voxel.py` | :1650-1651 still repeat the v3 flattening ratios (17804 of 198670, 221460 of 1574331); :1988 says 145 of 177 tree-referenced representations are assembly space, self-consistent (145 + 32) but built on the pre-rebake count | 1650-1651, 1988 | closed on the split: `:1993` and `:2168` assert 145 assembly / 20 local over the shipped 165 rows, and `:1650-1651` now label their ratios as the previous containers |
| `tests/test_channels_synthetic.py`, `tests/fixtures/synth_assets.py` | landed: the fixture takes the coarsest with `max(...)` at :223 and again at :326-327, no fixture adds a `part` ladder, and `synth_atree.py:order_voxel_chain` (`:683-700`) is where the span order is fixed; the tie machinery is new at synth_assets :446, :544, :560 | 223, 326-327 (synth_atree 683-700) | low (order_impact R12) |
| `tests/harness.py` | `assets_dir()` walk-up and `asset_file()` non-recursive matching already tolerate the layout; `DEFAULT_BUDGET_S` | 111-154 | low |
| `tests/selftest.py` | 50 s default guard, 120 s `--full`, ledger | 13-15, 79-83 | medium (see 6.3) |

### 4.6 docs

| file | what pinned v3 at the 2026-12-12 snapshot | lines | status 2026-12-13 |
| --- | --- | --- | --- |
| `docs/FORMAT.md` | was: a 240 byte head, `format_version` "currently 3", `builder_version` @32, `max_cluster_bricks` @116, `part_index` @0, `voxel_index_count` "ordered coarse to fine" @113, "strictly coarse to fine" @447, `cluster_space` "part"/"assembly" @372-378 | 17, 34, 38, 44, 86, 105-113, 372-383, 447-460 | closed by dev8 on 2026-12-13; the line numbers survive because the pass was line-neutral |
| `docs/CONTRACT.md` | was: the header offset table, "coarse to fine is the stored order" @720, `part_of_mesh_cluster` @182-183, `RepresentationId.space` @202, `instances["part_index"]` @1584 and the asset truth numbers @1054-1055, 1611, 2856, 3421-3422 | many (7063 lines at this read; grep, do not read) | closed by dev8 on 2026-12-13: section 2 and the appendix carry the shipped bake, 10.79 to 10.89 the ordering contract |
| `docs/v4_findings.md` | dev1's file, not mine | - | conflict risk |
| `README.md` | was: v3 measured numbers plus the asset path in usage examples | 83, 690, 1480, 1840-1876, 1926 | low: refreshed by dev8 on 2026-12-13; the requirement-to-CLI coverage cells stay because the suites pin their wording |

### 4.7 tools

| file | what pinned v3 at the 2026-12-12 snapshot | lines | status 2026-12-13 |
| --- | --- | --- | --- |
| `tools/visual_acceptance.py` | asset path built from `REPO_ROOT/assets/yoshino_cherry_01` (still correct), baseline subset ids at `BASELINE_SUBSET` (`:314`) and `BASELINE_RETIRED` `:350` | 186, 210-212, 652 | medium |
| `tools/_nvab.py`, `tools/_nvdata.py` | **closed:** both read `representation_index` now (`_nvab.py:192-197`, `_nvdata.py:74-85`), so the retired word is gone from the two files | 186, 199, 65-80 | low (order_impact R13; measurement tools, not product code) |
| `tools/_v4survey.py` | new, read only, holds both size tables deliberately | - | none |

---

## 5. Tests that pin bake numbers as constants

### 5.1 Exact list with the shipped format 4 replacement value

| file:line at the 2026-12-12 snapshot | assertion | shipped format 4 value (`cache/w3_numbers/constants.json`; the suites moved under dev4, so re-grep the site before editing it) |
| --- | --- | --- |
| `test_core_format.py:393-396` | `test_header_is_exactly_240_bytes`, `HEADER_SIZE == 240` | inverted already at `:665-677`, which asserts 168 |
| `test_core_format.py:399` | `SUPPORTED_FORMAT_VERSIONS == (3,)` | inverted at `:677`, which asserts `(4,)` |
| `test_core_format.py:405` | `HEADER_FIELD_OFFSETS["tail_pad"] == 236` | inverted at `:686`, which asserts the key is absent |
| `test_core_format.py:409-418` | `ARRAY_ELEMENT_SIZES[1] == INSTANCE_DTYPE.itemsize` etc. | index 1 is 52 |
| `test_core_format.py:483` | `file_bytes[240:244] == LZ4_FRAME_MAGIC` | `[168:172]` (at `:769`) |
| `test_core_format.py:522` | `d.format_version == 3` | 4 |
| `test_core_format.py:533-535, 517, 2243` | counts 1181 / 2361 / 1237, D clusters 167 | the shipped files read 1181 / 2361 / **1236** on A and 146 / 291 / **165** on D (keys `order`, `nodes`, `representations`) |
| `test_core_format.py:147-150` | `TRUTH = {A:1237, B:843, C:639, D:167}` | the dict sits at `:415-420` and pins 1236 / 842 / 637 / 165, which is the retired pre-dedup bake; the shipped files read 1236 / 842 / 637 / 165 |
| `test_core_format.py:2215-2285` | raw pokes at `0:4`, `4:8=(3)`, `8:12=(2)`, `16:24`, `132:136`, `12:16`, `240:244=b"NOTLZ4"` | every offset moves |
| `test_core_format.py:3889-3892` | poke `raw[124:128]`, expect `normal_bits == 8` | `normal_bits` is @56; @124 is `counts[1]` |
| `test_core_format.py:2455, 4036` | `raw[240:...]`, `HEADER_SIZE + sum(...)` | 168 |
| `test_core_format.py:2522` | `test_builder_version_is_normalized_the_same_way` | inverted at `:2961-2974`, which asserts the field is absent from `HEADER_DTYPE`, the parsed header and the summary |
| `test_core_format.py:241, 294, 692, 719-726, 1369` | `part_index=0` fixtures, `part_of_mesh_cluster`, `instances["part_index"]` | API changes meaning |
| `test_core_format.py:598-616` | `test_representations_are_coarse_to_fine_with_mesh_last` | direction inverts |
| `test_core_format.py:1848-1859` | `test_stored_voxel_order_is_coarse_to_fine`, "strictly coarse to fine" | v4 is non-ascending **with ties**, so both the direction and the word "strictly" are wrong |
| `test_core_format.py:3146-3180` | interior node "gets its coarsest", "equal errors keep the stored order, so the first is coarsest" | the first stored is now the **finest** |
| `test_core_format.py:3358` | "Tier A is 2361 nodes deep 11" | the sentence is at `:3835`; `hierarchy_projection.depth` maxima on the shipped files are A 16, B 16, C 13, D 10 |
| `test_cli_end_to_end.py:139-154` | `ASSET_D = {format_version 3, clusters 167, bricks 34897, voxels 198670, mesh_triangles 213065, ...}` | the dict is at `:334-350` and pins 177 rows / 51149 bricks / 288735 voxels / 3464820 attribute records; the shipped tier D counts word reads 165 / 34853 / 199227 / 2390724, mask 0x3 unchanged |
| `test_cli_end_to_end.py:2412, 3747` | `data["format_version"] == ASSET_D[...]`, `test_wrong_format_version` | gate target changes |
| `test_cli_end_to_end.py:2590-2594` | `expected = {C:(618,1235,639), B:(787,1573,843), A:(1181,2361,1237)}` | last element per tier changes |
| `test_cli_end_to_end.py:1135, 2432-2446` | "voxel levels must be listed coarse to fine" | gone at `93b3663`: neither anchor carries the sentence (:1135 is blank, :2432-2446 is the backend-switch silhouette), and no "coarse to fine" string survives in the file |
| `test_format_synthetic.py:72, 87, 90, 98` | `ELEMENT_SIZES == (1,56,...)`, `unpack_from("<I",header,132) == 4`, `header[236:240] == NUL`, `unpack_from("<12I",header,188)` | inverted at `:110`, which asserts the shipped table `(1, 52, 76, 4, 64, 12, 64, 12, 4, 1, 20, 1)` |
| `test_static_rules.py:1126` | "representations must arrive coarse to fine" | **closed.** `core/model.py:689-707` returns the stored order and forbids the sort at `:697-698`; the descending pin is gone and `:1183-1186` asserts the stored span (R11) |
| `test_cli_vram_pressure.py:4-5, 393` | 2361/1237/1574331/1916340/25.9 GB, "167 clusters over 291 nodes" | the header is at `:4-17` and quotes 1236 / 1582185 (`:5-6`); 56686507 is the file size `docs/review/bake_manifest.md` re-derives from the bytes (see 6.3) |
| `test_render_voxel.py:1642-1643, 1980` | flattening ratios, "147 of 167 clusters, 88 percent assembly" | sites moved to `test_render_voxel.py:1650-1651` and `:1988`; the shipped tier D has 165 representations and `representation_space` answers 145 assembly / 20 local, so 145 survives and 177 does not |
| `test_core_format.py:4160, 4727` | asset path endswith `assets/yoshino_cherry_01`, needle `yoshino_cherry_01` | still true; keep |

### 5.2 Pixel baselines and cache artifacts

* `tools/pixel_baseline/` is **git-tracked**, 5 PNGs, and the contract treats them as the
   visual acceptance oracle. The `BASELINE_SUBSET` ids are three today
   (`tools/visual_acceptance.py:272`), and `:350-376` withdrew the other two:
   * Of the three compared ids only `09_material_editor` shows asset-derived content
     (per-representation rows, mip bands, LOD labels), so it is the one that needs
     `--update-baseline` once the reader and the label text settle. Re-archiving before the
     label wording is final wastes the run.
   * The reason is stronger than "the text changed", and the tool now says so in-tree:
     `BASELINE_WITHDRAWN` (`:350-376`) records that the archive of `02_hierarchy_outliner`
     and `03_selection_single_viewport` photographs a bake this build cannot reproduce --
     the BVH was rebuilt, so row order and the selected subtree name different geometry --
     and gates those two by row proof instead of a pixel diff. Re-record, never nudge.
  * `01_empty_viewport` is asset independent, and `02_viewport_after_load` is an
    intentionally empty gradient under ruling 10.42. Keep both.
   * `cache/visual_acceptance/visual_acceptance.json` (gitignored, regenerable) still
     records the old D size 6 561 763; `docs/review/bake_manifest.md` has 6567570.
* `cache/selftest/tier_ledger.json` was keyed to v3 asset timings. The copy that existed
  before I measured carried `budget_s 240.0` against a default tier of 83.99 s, i.e. it
  predated the 50 s tightening. My two runs (2.3) rewrote it to `budget_s 600.0` / 43.40 s,
  and one of its rows is now the `ATREEVIEWER_ASSETS` artifact. Either way the ledger needs
  re-recording by a real run after the format work, never by hand: `selftest.guard_note`
  reads these fields to decide whether a case is trusted or unmeasured.
* Everything else under `cache/` (`material_probe` 65 MB, `shots`, `ui_selftest`,
  `debug_font_atlas.png`, `resize_gradient_*.png`) is regenerable and version agnostic.

### 5.3 Hardcoded node ids, and why they are the worst category

41 call sites pass a literal node or cluster id into a real-asset code path: 25 in
`test_cli_end_to_end.py`, 8 in `test_ui_app.py`, 7 in `test_ui_docks.py`, 1 in
`test_core_format.py`. Measured in 1.7, the re-bake **rebuilt the BVH**: the node and instance
counts are unchanged but the tree shape is not - the leaf `instance_index` sequence agrees
positionally on 4/1181, 0/787, 5/618, 0/146 rows, and `voxel_index_offset` agrees only where it
is zero. Node 4 names a different subtree, and every mesh cluster id moved too.

That makes these 41 sites the most dangerous kind: they do not fail, they silently assert a
different object. A site like `set_selection([2, 3, 4]); draw_nodes([2, 3, 4])` still returns
three valid nodes and a non-empty frame, so the assertion still passes while the thing it
measured (coverage of "the twig") is now some other twig. Nothing in the numeric re-derivation
of 5.1 catches it.

What to do about it, in priority order:
* sites whose *intent* is "a leaf", "a branch", "the deepest node" should be re-expressed as a
  query on the loaded resource rather than a literal, so the test survives the next re-bake as
  well;
* sites that genuinely need one specific node must record how the id was chosen (and the
  comment must carry the asset's `payload_size` or the counts, so a future re-bake is visible);
* `test_ui_docks` and `test_ui_app` compare outliner row text and selection highlights, so they
  also feed the pixel baselines in 5.2.

I counted them but did not classify them one by one; that is a wave-2 job for whoever owns the
suite, and it is why W2-g is one owner rather than three.

### 5.4 Bounds that did and did not survive

| header value | v3 -> v4 | consequence |
| --- | --- | --- |
| `meshBoundsMin` / `meshBoundsMax` | identical to the last float bit on all four tiers | box derived framing stays valid |
| `meshSphereBounds` center | identical | - |
| `meshSphereBounds` radius | A 8.887115 -> 7.975171 (-10.3 %), B 5.818552 -> 5.591578 (-3.9 %), C 2.846931 -> 3.041619 (+6.8 %), D 1.947217 -> 1.828602 (-6.1 %) | anything that reads the LOD sphere changes: the `lod_sphere` debug layer, LOD error thresholds scaled by it. `test_format_synthetic.py:119-129` is the closest shape guard - it asserts the header bounds equal the manifest bounds and that the sphere **center** sits inside the box (line 129 checks indices 0..2 only, never the radius), so a changed radius passes it silently |

No test asserts a real asset's radius as a constant today (the synthetic fixtures use 1.2 and
4.0), so this is a behaviour change rather than a red test. It belongs in the same re-derivation
pass as 6.2.

### 5.5 Asset discovery: the deprecated directory

The user's ruling is "scan only the top level". Already true, verified:

* `core/resource.py:44` `ASSET_GLOB = "*.atree"` and `:935-940` `find_assets` uses
  `Path(directory).glob(ASSET_GLOB)`, which is non-recursive.
* `tests/harness.py:140-154` `asset_file()` tries exact names, then `%s*.atree`, then a
  non-recursive `os.listdir` suffix match. It cannot reach `2026.6.5/`.
* `ui/main_window.py` `SUPPORTED_SUFFIXES = (".atree",)` with `QFileDialog` rooted at
  `assets_dir()`.

Residual risk: any future `rglob`/`os.walk` "convenience" resurrects 4 deprecated v3 files
and the loader will report them as the same asset tier. Worth one assertion in the
container work: `find_assets` returns exactly 4 paths for the shipped directory. That
guard belongs with dev3's container change, not in a separate file.

---

## 6. Re-estimation of budgets

### 6.1 Measured cost of touching the data

lz4 frame decode plus the zero-copy array slicing, both versions measured back to back in
one process, same machine:

| tier | v3 lz4 ms | v4 lz4 ms | delta |
| --- | --- | --- | --- |
| A | 44.2 | 51.7 | +17 % |
| B | 43.2 | 51.6 | +19 % |
| C | 8.0 | 9.1 | +14 % |
| D | 5.3 | 6.3 | +19 % |
| all four | 100.6 | 118.7 | +18 % |

These timings are historical evidence for the retired pre-dedup bake, not a current fact:
an earlier separate run put A at 38.1 -> 52.5 ms, so the per-asset delta is roughly +20 %
and noisy rather than precise. Slicing itself is 0.03 to 0.08 ms in both versions: offsets
come from the counts table, so the array table cost is unchanged in any bake.

### 6.2 The volume that actually drives the expensive cases (shipped bake)

Decode and upload cost scales with bricks and voxels, not with file size:

| tier | bricks | voxels | consequence |
| --- | --- | --- | --- |
| A | 299797 -> 299451 (-0.1 %) | 1574331 -> 1582185 (+0.5 %) | every `--full` case and the VRAM ceilings |
| B | 253705 -> 253500 (-0.1 %) | 1407415 -> 1412957 (+0.4 %) | no tier grows; the +56 % was the pre-dedup artifact |
| C | 89441 -> 89597 (+0.2 %) | 506638 -> 511397 (+0.9 %) | the leader's voxel bytes figure is 6136764 now, not 7164348 (key `voxel_attribute_bytes`) |
| D | 34897 -> 34853 (-0.1 %) | 198670 -> 199227 (+0.3 %) | **the default tier asset**, and it barely moved |

### 6.3 What I would change, and what I would not touch yet

| budget | current | status after the format fix |
| --- | --- | --- |
| `tests/selftest.py` default guard | 50 s (contract 10.8), measured 41.15 s and 43.40 s on v3 | D grew 0.3 % in voxels and its lz4 stream is 6567570 bytes on disk (`file_bytes`), so **the 6.6 to 8.85 s of slack holds**: the +45 % fear was the retired bake. Measure once after the container checks land rather than raising the guard on a guess. |
| `tests/selftest.py --full` guard | 120 s | This is where the risk was claimed to be. It is not: A and B are within 0.5 % of the v3 voxel volume (6.2), so re-measure once and expect a figure near the v3 one. |
| `test_core_format.py:428` `SUITE_BUDGET_SECONDS` | 10.0 s wall for the whole suite; 2.149 s used on v3 | The suite is dominated by real-asset decode, which did not grow (6.2). 7.85 s of slack stays comfortable. |
| `test_cli_end_to_end.py:883` `CLI_TIMEOUT` | 240.0 s | Fine. |
| `test_cli_vram_pressure` ceilings | 4 MiB caps calibrated on "1237 clusters / 1574331 voxels / ~25.9 GB" | Must be re-derived from the shipped counts, not scaled by a guess: `representations` 1236, `voxels_from_rows` 1582185, `bricks` 299451. The docstring at :4-9 states them, so the claim is recorded. |
| `tools/visual_acceptance.py --budget` | 300 s, last run 52.19 s | Fine. |

---

## 7. Recommended wave-2 split (non-conflicting ownership)

Prerequisite: waves must be sequential at the core, because 2 through 6 all depend on the
container landing first.

| stage | owner | files | why this grouping |
| --- | --- | --- | --- |
| W2-a | dev3 | `atreeviewer/core/container.py` only | single source of the layout. Ship `HEADER_SIZE 168`, v4 dtype, `SUPPORTED_FORMAT_VERSIONS = (4,)`, v4 offsets, and **drop the v3 path entirely** per the user ruling. Include the `find_assets` returns-4-paths guard. |
| W2-b | dev4 | `tests/fixtures/synth_atree.py` (+ `synth_assets.py`) | every synthetic test and the fallback parity tests are frozen until the fixture writes v4. Depends only on W2-a's offset table. |
| W2-c | dev6 | `atreeviewer/cli/_fallback.py` | second reader copy; must land in the **same merge** as W2-a or `FallbackParityTest`/`FallbackHeaderSymmetryTest` stay red. Give dev6 the W2-a diff as input. |
| W2-d | dev5 (me) or dev3 | `atreeviewer/core/model.py`, `atreeviewer/core/resource.py` | the ordering semantics and the `part_index` removal live in exactly these two files; splitting them across owners is how the three copies of the rule drift apart again. Needs a decision first: see Q1/Q2 below. |
| W2-e | dev7 | `docs/order_impact.md` + every `default_representation` copy that is **not** in core: `cli/controller.py:1215-1251`, `ui/facade.py:2394-2413`, `cli/_fallback.py:640-650` | one person fixes all three copies against the agreed rule; each copy is currently a private restatement of the same sentence. |
| W2-f | dev8 + dev2 | `docs/FORMAT.md`, `docs/CONTRACT.md`, `docs/NAMING.md` | docs only, no code; must follow W2-d so the prose describes shipped behaviour. |
| W2-g | dev1 | `tests/test_core_format.py`, `test_format_synthetic.py`, `test_static_rules.py`, `test_cli_end_to_end.py` truth tables | one owner for all the numeric constants so nobody "fixes" a test by relaxing the assertion. Explicit instruction: re-derive from 5.1, do not widen tolerances. Same owner takes the 41 hardcoded node/cluster ids in 5.3, because both jobs need the same rule ("re-derive from the tree, never keep the old number") and the ids sit in the same files. |
| W2-h | dev5 (me) | `render/_fake.py`, `render/geometry.py`, `ui/hierarchy_outline.py`, `cli/protocol.py` mip/label/`MAX_MIPS`/`space` wording | the display layer that shows the ladder the new format defines. |
| W2-i | one owner, last | the `part`/`cluster` -> `representation` rename across CLI command names, JSON keys, archive keys, UI copy | 1354 package occurrences + 26 shader lines + 1870 in `tests/` and `tools/`, zero back compatibility. It must be last and singular, because it touches every file the other stages own. Doing it concurrently with anyone else guarantees conflicts. |
| W2-j | dev5 (me) | `tools/pixel_baseline/*` re-archive + `tools/visual_acceptance.py` manifest | must be the **final** stage, after the label text from W2-h is frozen, or the baselines archive the wrong thing. |

Rules that keep these disjoint: W2-a/b/c/d/e/f/g/h touch disjoint files; W2-i and W2-j are
serial barriers where everyone else is done. `docs/CONTRACT.md` appears in both f and g's
conversation, so g should not edit it at all (it only reads it).

---

## 8. Open questions the evidence raises

Most of what wave 1 left open has since been ruled or re-measured; each row below says what is
closed, which half still waits on code, and what is genuinely left for the user to decide:

* **Q1 `parent_lod_error` meaning, re-measured on the current bake.** Wave 1 read the field
  as the parent's span maximum against the builder comment `parentMinError`; the shipped bytes
  cannot decide it, because every parent owns exactly one level (key `internal_census`), so its
  maximum is its minimum on 2360/1572/1234/290 rows. 10.89 reads offset 44 as the parent's finest.
* **Q2 What is "the coarsest level" when two levels tie?** 94 of A's 1181 multi-level spans end
  with two rows at the same `lod_error`, and 1 of B's 787 does; C and D have none (keys
  `ties_coarse_end`, `tied_spans_first20`). The shared value is 0.0258899592, not the 0.008521
  wave 1 quoted. The hazard shape survives the re-bake: always exactly one adjacent pair in the
  last two positions, never deeper, never a triple, never with a decreasing step --
  `repeat_error_in_span` equals `ties_coarse_end` and `decreasing_spans` is 0 on all four. 10.79
  and 10.82 took the decision: stored order wins, the tie-break is the earliest stored entry, so
  `default_representation` needs no second key, and a decreasing step is refused outright. Only
  `coarsest_voxel` and `finest_voxel` reach an end of the ladder by value, never by position.
* **Q3 Does `representations()` stay coarse-to-fine, or become stored order?** Decided by 10.79
  against wave 1's recommendation: stored order, and the descending sort is retired.
  `core/model.py:representations` at `:689-707` returns the stored order and forbids a sort
  at `:697-698`; `cli/_fallback.py:representations` at `:1357` is the degraded half, landed,
  and the errata line wave 1 pointed at is now `docs/CONTRACT.md` 9.3's stored-order bullet.
  A reader that re-orders cannot report a disorder it repaired, so the mirror had to land
  before the CLI could claim the core guarantee; the sort protects none of gap 3's six now.
* **Q4 LOD numbering in user-visible strings, answered with Q3.** `voxel_label` prints the stored
  rank, so "voxel LOD 0" is the **finest** level and agrees with the builder's own numbering
  (`core/model.py:1304-1312`); `docs/FORMAT.md` 8.1 states the rule once for both readers. The
  coarse-to-fine rank wave 1 described is the retired spelling, so no renumbering question is
  closed -- the degraded reader named in Q3 walks the stored span now.
* **Q5 C tier anomaly is not an anomaly, and it is a ruling now.** Wave 1 measured C's part
  blocks as [9,10,10] with a last voxel run 626 wide; the shipped bake has 5 and 6 level ladders
  (key `span_census`), so those widths belong to the retired pre-dedup file. Ownership resolved
  either way because leaves carry `mesh_representation_index`, but run walking is not a valid
  ownership algorithm: 10.85 and 10.87 read the node table, as the oracle's span pass does.

* **Q6 Which stage list is the contract's?**  `atreeviewer/core/container.py:validate_tree` opens at
  `:612`, says "Six stages, in this order" at `:616` and lists them at `:620-656`; the disagreement
  sits in the fallback oracle, whose own sentence is the one to read: `cli/_fallback.py`
  `_check_hierarchy` lists five at `:1121-1130` and says at `:1132` that all five are the core's
  too.  The two sentences cannot both hold: the rules are the same set and the grouping is not.
  The oracle's item 5 is the whole reference pass -- the decode info scan at `:1161-1167` and the
  one node walk over instance ids, mesh ids, span entry bounds and shared claims -- which is
  `container.py:validate_tree` `:778` stage 5 and `:791` stage 6.  No asset, test or message
  depends on the count and the shared texts match word for word, so this is a docstring fix
  for dev6 rather than a behavioural gap; `docs/CONTRACT.md` 10.82 now states both counts
  instead of repeating either sentence.
