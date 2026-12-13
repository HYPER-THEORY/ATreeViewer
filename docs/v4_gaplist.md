# v4 gap list and blast surface (dev5 forensics)

Status: evidence only. No product code in this document was changed.
Baseline measured: `c04c55f` on `dev/5`, which is main plus the test-cache gate fix.
dev3's container work is **not** in this baseline, so every number below is what the
shipped reader actually does, not what it will do.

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

### 1.3 Counts, per asset (measured, both versions)

```
array order: material_names instances nodes voxel_cluster_indices clusters
             material_ranges decode_infos mesh_positions mesh_indices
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

What did change, and by how much:

| tier | file MiB | payload MiB | clusters | voxel clusters | voxel_cluster_indices | bricks | voxels | voxel bytes | max mip | levels per part |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| A | 53.98 -> 63.32 | 72.09 -> 84.07 | 1237 -> **1263** | 1230 -> 1256 | 8827 -> 13549 | 299797 -> 442037 | 1574331 -> **2382467** | 18.0 -> 27.3 MiB | 11 -> **15** | [5,6,6,6,8,8,9] -> [9,10,10,10,12,12,13] |
| B | 51.76 -> 61.05 | 69.16 -> 81.08 | 843 -> **869** | 836 -> 862 | 5657 -> 8803 | 253705 -> 395080 | 1407415 -> 2212318 | 16.1 -> 25.3 MiB | 10 -> **17** | [5,6,6,6,8,8,9] -> [9,10,10,10,12,12,13] |
| C | 9.93 -> 10.99 | 13.06 -> 14.42 | 639 -> **649** | 636 -> 646 | 4041 -> 6511 | 89441 -> 105922 | 506638 -> 597029 | 5.8 -> 6.8 MiB | 10 -> **15** | [5,6,6] -> [9,10,10] |
| D | 6.26 -> 7.31 | 8.32 -> 9.67 | 167 -> **177** | 164 -> 174 | 922 -> 1504 | 34897 -> 51149 | 198670 -> **288735** | 2.3 -> 3.3 MiB | 8 -> **10** | [5,6,6] -> [9,10,10] |

Two facts the wave-2 plan has not accounted for:

* **Every part gained four more voxel levels**, not one. A part ladder that was 5 to 9
  clusters deep is now 9 to 13 deep, and the deepest tree band moved from 11 to 17
  (`mip_level` max). Any ceiling, band count, label width or "shipped trees span N bands"
  comment derived from the old ladder is stale. `ui/hierarchy_outline.py:109-111` still
  says "The shipped trees span 9 to 11 bands".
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

`parent_lod_error` is the one that changes behaviour rather than prose. Measured on D,
both versions: `parent_lod_error` equals the **maximum** error of the parent's span for
288/291 non-root rows in v3 and 290/290 in v4. In v4 the maximum error is the **last**
stored entry (coarsest), so the field still carries the parent's coarsest error in the
bytes, while the builder's own comment now calls the field `parentMinError`. Either the
builder comment is wrong or the writer changed meaning; the viewer must not guess.
Recorded as open question Q1 in section 8.

### 1.5 The LOD span order, proven on the bytes

For every node with a voxel span, the sequence of `clusters[voxel_cluster_indices[...]].lod_error`.
Only spans with two or more levels are counted, because a one level span is vacuously both
monotone and tie free; `spans` is every node that owns a voxel cluster.

```
                                          A          B         C         D
v3 spans (nodes with >=1 level)          2361       1573      1235       291
v3 multi level spans                     1182        788       619       147
v3   strictly descending (coarse first)  1182        788       619       147   (all)
v3   strictly ascending / ties / neither     0          0         0         0

v4 spans (nodes with >=1 level)          2361       1573      1235       291
v4 multi level spans                     1181        787       618       146
v4   strictly ascending (fine first)      765        469       354       119
v4   one tie, always the last pair           416        318       264        27
v4   tie anywhere else / triple / decrease     0          0         0         0
v4   first entry is the span minimum     1181        787       618       146   (all)
v4   last entry is the span minimum         0          0         0         0
```

Reading: the flip is total and clean. **In v3 every multi level span is strictly
descending; in v4 every multi level span is ascending, and 35 % of them (416/1181 on A)
end with two entries sharing the same `lod_error`.** v3 has no ties at all.

Tie example, A node 13, span ids 63..72:

```
0.001757 0.002029 0.002343 0.002705 0.003124 0.003607 0.004165 0.00582 0.008521 0.008521
   LOD0    LOD1     LOD2     LOD3     LOD4     LOD5     LOD6     LOD7    LOD8     LOD9
```

Span length distribution, which also proves the internal node claim:

```
v3 A {1:1179, 3:1, 5:251, 6:572, 8:264, 9:94}    v4 A {1:1180, 9:251, 10:572, 12:264, 13:94}
v3 D {1:144, 3:1, 5:101, 6:45}                    v4 D {1:145, 9:101, 10:45}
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

And in v4 the run structure is unchanged in kind:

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
   the last voxel run is 626 wide because part 2's 9 levels are contiguous with the
   617 internal proxies, so run walking cannot separate them
```

So `instances` stays in DFS leaf order (1181 distinct `instance_index` over 1181 leaves,
146/146 on D), each leaf's span is exactly `arange(mesh_cluster_index + 1, ... + count)`,
and a part is identified by nothing more than its mesh cluster index. The retirement of
`part` as a stored concept is safe; the retirement of `part` as a *word* is a rename of
1354 occurrences in `atreeviewer/**/*.py` (1222 `cluster` substring hits, 132 standalone
`part` hits), 26 shader lines carrying either word, and 1870 more hits in `tests/` plus
`tools/`. Counted with `re.findall(r"cluster", s, re.I)` and `re.findall(r"\bpart\b", s,
re.I)` over the whole files, so comments and docstrings are included; per file in 4.x.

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

### 2.2 Loading the new asset D, real error chains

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

Both readers gate on the version alone: the check is made from the 32 byte prefix the two
layouts share (`container.py:290-293`, `_fallback.py:421-422`), so the reader never reaches
the size mismatch, the missing `part_index`, or the reversed spans.

`--fallback-reader` does **not** force the fallback: `_resource_loader` returns the core
reader whenever `atreeviewer.core.resource` imports (`controller.py:387-398`), and only then
falls through to the fallback. That is why the second run above still prints the core
message, and it means `_fallback.py`'s copy of the v3 layout is unreachable in any
environment that has numpy - which is every test environment here. It stays a blocker only
because `FallbackParityTest` and `FallbackHeaderSymmetryTest` exercise it directly.

Old v3 asset D still loads green on the same baseline:

```
nodes 291, clusters 167, voxel_clusters 164, mesh_clusters 3, leaf_nodes 146,
instances 146, format_version 3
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
(asserts the discovered path endswith `assets/yoshino_cherry_01`, `tests/test_core_format.py:4081`).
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
    -> `AssertionError: 146 != 8`. `tests/test_core_format.py:3810` pokes raw header bytes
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

The gate is what saves us. Read the same 240 bytes with `HEADER_DTYPE` as if the gate were
absent (measured, all four assets identical in shape):

```
field                 v3 offset   what v4 really keeps there        read result (tier A)
magic                 0           magic                             "ATRE"  (survives)
container_version     4           container_version                 2       (survives)
format_version        8           format_version                    4       (survives)
flags                 12          flags                             1       (survives)
payload_size          16          payload_size                      88156944(survives)
voxel_materials_mask  24          voxel_materials_mask              3       (survives)
builder_version       32          num_rays                          b"@"    (0x40 = 64, the string
                                                                             ends on num_rays' own
                                                                             zero high byte)
num_rays              96          meshBoundsMax[2], integer view    1088311772 (= 6.572f bit pattern)
max_cluster_bricks    116         num_materials                     2
normal_bits           124         counts[1] = instances             1181  (146 on D)
num_tex_coords        132         counts[3] = voxel indices         13549
mesh_bounds_min       144         counts[6], counts[7], counts[8]   three denormal floats, print 0.0
num_materials         184         payload: material name text       1499424101 = "_MSY"
counts                188         payload: material name text       1768452975, 1130327918, ...
tail_pad              236         payload: material name text       1818386789 = "ecul"
```

The first 32 bytes are byte compatible, so a reader that skipped the gate would still get a
correct `payload_size` and compression flag, would decode `builder_version` as a one byte
string, and would get an array table full of 1.7e9 sized material name text. `array_views`
would ask for gigabytes; the size check at `container.py:209-211` is what turns that into an
error instead of an allocation stall. That check plus the version gate are the only two
things standing between a v4 asset and a silently wrong `Resource`.

Two details that make a mis-parse look healthy rather than broken: eleven of the twelve
aliased `counts` slots are identical across all four assets (they read the shared lz4 frame
prefix and the first material name), the twelfth differs only in its low 9 bits, and
`max_cluster_bricks` reads as 2 on every asset because that is v4's real `num_materials`, so
an obviously sane number appears where a retired field is documented.

---

## 3. Top ten gaps, severity ordered

1. **The version gate rejects every shipped asset** (`core/container.py:25`
   `SUPPORTED_FORMAT_VERSIONS = (3,)`, gate at `:290-293`; `cli/_fallback.py:421-422`).
   Nothing else in this list is reachable until it is. Blocking, trivially findable.
2. **`HEADER_SIZE = 240` plus the whole `HEADER_DTYPE`** (`core/container.py:23,60-91`,
   `DOCUMENTED_OFFSETS` `:103-129`, `parse_header` `:405-412`, tail slice `:455-461`).
   Six fields move, three disappear. Risk: silent mis-parse rather than a crash for any
   code that skips the gate, because the shared 32 byte prefix decodes identically.
   Coupled: `cli/_fallback.py:29,61,413-492`, `tests/fixtures/synth_atree.py:45,822-841`.
3. **The voxel span order is reversed, 35 % of leaf spans tie, and the position arithmetic
   that reads "coarsest" from an index is duplicated** (evidence 1.5). Four independent
   places decide the answer by stored position: `core/model.py:463-503` (`argsort(-errors)`
   plus the docstring that claims the container stores descending), `core/model.py:901-951`
   (`_build_representatives`, scans stored positions with strict `>` / `<=` tie breaks), and
   the `default_representation` copies (`core/resource.py:329-348`, `:344` `reps[0]`, `:348`
   `reps[-1]`, `cli/controller.py:1118-1154`, `ui/facade.py:2251-2270`,
   `cli/_fallback.py:638-648`). Risk class: **silently wrong LOD**. Each one is a one line fix
   and each one keeps running and keeps returning a legal cluster id if left alone.
4. **The re-bake rebuilt the BVH, so node and cluster ids are not stable across versions**
   (evidence 1.7). The counts match, the tree does not: leaf `instance_index` positional
   agreement 4/1181, 0/787, 5/618, 0/146; every mesh cluster id moved; per node bounds differ
   by up to 9.71 units. 41 test call sites pass a literal node or cluster id into a real asset
   path and will keep passing while measuring a different subtree (5.3). No cached id survives;
   the pixel baselines and the outliner row order are consequences of this, not of the header.
5. **`instances["part_index"]` no longer exists** (7 read sites:
   `core/model.py:342`, `core/resource.py:809,911`, `cli/controller.py:871,989`,
   `cli/_fallback.py:620,1021`, plus the dtypes at `core/container.py:610-616`,
   `cli/_fallback.py:64`, `tests/fixtures/synth_atree.py:78,522`). A missing structured
   field raises `KeyError` on first use, so this is a crash, not a wrong answer. Measured in
   1.6 the value was derivable anyway, which is what makes the retirement safe.
6. **LOD ladder depth changed by +4 levels per part and mip max 11 -> 17** (evidence 1.3,
   1.5). Breaks `ui/hierarchy_outline.py:109-111`, `MAX_MIPS = 32` headroom is now genuinely
   used, band label formatting, and every synthetic fixture that writes a 5/6/8/9 level ladder.
7. **Every "measured truth" constant in the tests is now wrong** (section 5). The
   containers of these numbers are `test_core_format.py:147-150`,
   `test_cli_end_to_end.py:139-154,2572-2576`, `test_cli_vram_pressure.py:4-5,393`,
   `test_render_voxel.py:1642-1643,1980`, plus README and CONTRACT prose. Patching them by
   scaling is not enough because of gap 4.
8. **Pixel baselines and the on-disk caches are bound to the v3 tree**
   (`tools/pixel_baseline/` 5 tracked PNGs, `tools/visual_acceptance.py:186,210-212,652`,
   manifest records `bytes: 6561763`, which is the old D file size). Three of the five
   baselines show asset-derived content and must be re-archived for the same reason as gap 4:
   the geometry moved, not only the label text.
9. **VRAM and time ceilings were calibrated on the old volume** (voxels +51 % on A,
   bricks +47 %, lz4 +17 %). `tests/test_core_format.py:159 SUITE_BUDGET_SECONDS = 10.0`
   has 7.85 s of slack today; `tests/selftest.py` default guard is 50 s against a measured
   41.15 / 43.40 s on the v3 assets, i.e. 6.6 to 8.85 s of slack, and the D tier grew
   (section 6); `test_cli_end_to_end.py:870 CLI_TIMEOUT = 240.0`.
10. **Terminology retirement is a 1354 + 26 + 1870 hit rename with no back compatibility**
    (`part`/`cluster` -> `representation` in CLI command names, JSON keys, archive keys, UI
    copy). Biggest blast surface, lowest per-hit risk, highest conflict risk with other
    members, so it must be sequenced last and owned by one person.

---

## 4. Blast surface, file by file

Risk scale: **blocker** (nothing runs) / **high** (wrong answer, no error) /
**medium** (crash or contract break, loudly visible) / **low** (prose, cosmetic).

### 4.1 core

| file | what pins v3 | lines | risk |
| --- | --- | --- | --- |
| `core/container.py` | `HEADER_SIZE = 240`; `SUPPORTED_FORMAT_VERSIONS = (3,)`; `ARRAY_ELEMENT_SIZES` 56; `HEADER_DTYPE` with `builder_version`/`max_cluster_bricks`/`tail_pad`; `DOCUMENTED_OFFSETS`; `INSTANCE_DTYPE` with `part_index`; header summary dict emits the two deleted fields; `parse_header` size assert; tail slice | 23, 25, 58, 60-91, 103-129, 181-191, 209-227, 290-293, 360-371, 390, 405-412, 455-461, 610-616, 711-717 | blocker (owned by dev3) |
| `core/model.py` | `SPACE_PART = "part"`; `instances["part_index"]` read; `representations()` docstring claims descending stored order and rescues it with `argsort(-errors)`; `voxel_label(node, rank, err)` "Coarse to fine rank"; `_build_representatives` stored-position scan with the old tie breaks; `_fill_voxel_space` span validation assumes leaf-first ordering | 25-26, 342, 412-425, 433-461, 463-503 (esp. 465-469, 480), 901-951 (esp. 908-913, 928-937), 1065-1068 | high |
| `core/resource.py` | `format_version`/`builder_version` properties; `default_representation` `reps[0]`/`reps[-1]`; `cluster_space`; `instance_of_cluster`; `part_of_mesh_cluster`; summary keys `voxel_clusters`/`mesh_clusters`; `node_summary` keys `mesh_cluster`/`voxel_clusters`/`voxel_levels`/`mip_level`/`part`; `parts()`; `ASSET_GLOB` | 32, 165-177, 299-306, 329-348, 366-379, 759-760, 781-782, 795, 809-827, 911, 44, 935-940 | high |
| `core/decode.py` | brick/cluster decode is layout clean; 6 `cluster` naming hits only | (naming) | low |
| `core/materials.py` | `PRESET_FORMAT_VERSION = 2`, independent of the asset format | 74 | low |

### 4.2 cli

| file | what pins v3 | lines | risk |
| --- | --- | --- | --- |
| `cli/_fallback.py` | a **second full copy** of the v3 layout with literals instead of names: `HEADER_SIZE = 240`, `ELEMENT_SIZES = (1, 56, ...)`, `INSTANCE_DTYPE` with `part_index`, `if format_version != 3`, `header[32:96]` builder string, `unpack_from` at 96/108/124/132/136/140/144/156/168/184/188, "file is shorter than the 240 byte header", `part_of_mesh_cluster`, summary keys | 29, 61, 64, 352, 413-424, 439, 492, 616-628, 638-648, 1021-1047 | blocker; must move in lockstep with container.py (dev6) |
| `cli/controller.py` | output keys `format_version`/`builder_version`; `out["parts"]`; `instances["part_index"]`; `part_of_mesh_cluster`; node row key `part`; degraded `default_representation` copy with the coarsest comment; `space == "part"` | 674, 828-829, 871, 984-1002, 1090, 1118-1154, 1474-1485 | high |
| `cli/protocol.py` | command doc `"representations", "<node>", "representations of one node, coarse voxel to mesh"`; `DEBUG_LAYERS` name `cluster_bounds`; `KINDS = ("mesh","voxel")` | 43, 78 | medium (contract text shipped to users) |

### 4.3 ui

| file | what pins v3 | lines | risk |
| --- | --- | --- | --- |
| `ui/facade.py` | `REPRESENTATION_KEYS`; third `default_representation` copy with `rows[0]`/`rows[-1]` and the coarse-to-fine comment; fake asset builder that writes a coarse-to-fine ladder; `"part"`/`"space": "part"` keys; `{"format_version": 3, ...}` in headless stats; `chosen_cluster` reply key | 634, 2046-2103, 2236, 2251-2270, 2434, 2554, 2949, 3381 | high |
| `ui/hierarchy_outline.py` | `MAX_MIPS = 32` with "9 to 11 bands" comment; mip band helpers "finest first"; row text `"representation {0}  cluster {1}  {2} owned"`; `bundle["rep_cluster"]` | 109-111, 402, 510, 769-791, 1715 | medium (bands now reach 17) |
| `ui/main_window.py` | `SUPPORTED_SUFFIXES = (".atree",)`, `QFileDialog` rooted at `assets_dir()`; no `part`/`cluster` objectNames | - | low |
| `ui/dock_manager.py` | `LAYOUT_VERSION = 5`; QSettings keys are opaque (`dock/state`, `dock/layout_mode`, ...); widget objectNames carry no retired word | - | low; saved layouts survive the rename |
| `ui/material_editor.py` | `_start_dir` prefers `assets_dir()/Material`, which exists in the new layout | - | low |

### 4.4 render (python + wgsl)

| file | what pins v3 | lines | risk |
| --- | --- | --- | --- |
| `render/_fake.py` | mirrors `NODE_DTYPE`; writes `lod_error = 0.25/(index+1)` ladders and labels in the old direction; `rows["voxel_index_offset"]`/`mesh_cluster_index` spans; `space="part"` | 158-169, 238, 316, 355, 373, 640, 699-715 | medium |
| `render/geometry.py` | `space: str = "part"` default; `FrameUniform` 56 float32 packing (unrelated coincidence but grep-visible); comments quoting v3 measured volumes | 705, 829, 913-916, 1055, 1303 | medium |
| `render/shaders/common.wgsl` | 6 hits: `space: u32, // 0 = part, 1 = assembly (informational only)` @67, `cluster: i32` @75, `lod_error` comment @66, prose @550, @640, **and @623 where "clusters" is an English verb** ("t > 1 clusters the normals on the axis") | 66-67, 75, 550, 623, 640 | low for the GPU, but @623 is the trap for a mechanical rename |
| `render/shaders/voxel.wgsl`, `voxel_compute.wgsl` | 21 `cluster` occurrences over 20 lines (voxel 6 lines, voxel_compute 14), no `part`, no ordering logic | - | low |

`background.wgsl`, `debug.wgsl`, `mesh.wgsl` and `voxel_resolve.wgsl` carry **zero** hits of
either word, so the shader side of the rename is three files, not seven. The GPU `Draw`
struct field `cluster: i32` and `space: u32` carry no format version and no ordering, so the
v4 change does not touch the buffer contract; only the word does.

### 4.5 tests

Suite size, for sizing stage W2-g: 1153 `def test_` methods in 15 files - `test_ui_docks`
275, `test_core_format` 190, `test_cli_end_to_end` 128, `test_render_channels` 119,
`test_ui_app` 104, `test_render_voxel` 68, `test_static_rules` 57, `test_render_debug` 52,
the rest under 35 each. Only `test_core_format` (4), `test_ui_docks` (7) and the fixtures
use `subTest`, so the loader count and the executed case count agree almost exactly.

| file | what pins v3 | lines | risk |
| --- | --- | --- | --- |
| `tests/fixtures/synth_atree.py` | builder writes a 240 head with 56 byte instances and `part_index`; verifier reads the v3 offsets and `header[236:240]` as pad; `FORMAT_VERSION`; `add_part(part_index=...)` | 45, 74, 78, 377-382, 410-419, 442-461, 490-522, 810-841, 1105-1163 | blocker for every synthetic case (dev4) |
| `tests/test_core_format.py` | see 5.1 | 147-150, 393-418, 483, 522-529, 2168-2238, 2402, 2469, 3810, 4036, 4081 | high |
| `tests/test_cli_end_to_end.py` | `ASSET_D` truth dict; tier sweep tuples; `data["format_version"]`; `test_wrong_format_version`; `ELEMENT_SIZES` parity | 139-154, 2394, 2572-2576, 4051-4052, 3747 | high |
| `tests/test_format_synthetic.py` | `assertEqual(ELEMENT_SIZES, (1, 56, ...))`; raw offsets 132, 188; `header[236:240] == NUL` | 72, 87, 90, 94-103 | high |
| `tests/test_static_rules.py` | `assertEqual(errors, sorted(errors, reverse=True), "representations must arrive coarse to fine")`; the batch-vs-owner comparison the rule depends on | 1126, 1048-1065, 1099-1118 | high; passes or fails on the ordering choice, not on the format |
| `tests/test_cli_vram_pressure.py` | header quotes 1237 clusters / 1574331 voxels / 1916340 triangles / 25.9 GB; 4 MiB ceilings; `--full` skip text "the 2361 node sweep" | 4-5, 393, 468 | high |
| `tests/test_render_voxel.py` | 17804/198670 and 221460/1574331 flattening ratios; "147 of its 167 clusters (88 percent) are assembly space" | 1642-1643, 1980 | medium |
| `tests/test_channels_synthetic.py`, `tests/fixtures/synth_assets.py` | fixtures that add parts with `[coarse, fine]` ladders | 144-229, 245-269 | medium |
| `tests/harness.py` | `assets_dir()` walk-up and `asset_file()` non-recursive matching already tolerate the layout; `DEFAULT_BUDGET_S` | 111-154 | low |
| `tests/selftest.py` | 50 s default guard, 120 s `--full`, ledger | 13-15, 79-83 | medium (see 6.3) |

### 4.6 docs

| file | what pins v3 | lines | risk |
| --- | --- | --- | --- |
| `docs/FORMAT.md` | "header 240 bytes", `format_version` "currently 3", `builder_version` @32, `max_cluster_bricks` @116, `part_index` @0 of the instance, `voxel_index_count` "ordered coarse to fine" @113, "strictly coarse to fine" @447, `cluster_space` "part"/"assembly" @372-378 | 17, 34, 38, 44, 86, 105-113, 372-383, 447-460 | high (dev8; it is the reader's spec) |
| `docs/CONTRACT.md` | header offset table @79-89-109-149-163-168, "coarse to fine is the stored order" @720, `part_of_mesh_cluster` @182-183, `RepresentationId.space` @202, measured facts @152-153, `instances["part_index"]` @1584, asset truth numbers @1054-1055, 1611, 2856, 3421-3422 | many (518 KB; grep, do not read) | high |
| `docs/v4_findings.md` | dev1's file, not mine | - | conflict risk |
| `README.md` | v3 measured numbers and the asset path in usage examples | 83, 690, 1480, 1840-1876 | medium |

### 4.7 tools

| file | what pins v3 | lines | risk |
| --- | --- | --- | --- |
| `tools/visual_acceptance.py` | asset path built from `REPO_ROOT/assets/yoshino_cherry_01` (still correct), baseline subset ids, manifest `bytes` record | 186, 210-212, 652 | medium |
| `tools/_nvab.py`, `tools/_nvdata.py` | hardcode `Tree_Yoshino_Cherry_01_A.atree` and read v3 layout through the package | 170, 52 | low |
| `tools/_v4survey.py` | new, read only, holds both size tables deliberately | - | none |

---

## 5. Tests that treat v3 numbers as constants

### 5.1 Exact list with the v4 replacement value

| file:line | assertion | v4 measured |
| --- | --- | --- |
| `test_core_format.py:393-396` | `test_header_is_exactly_240_bytes`, `HEADER_SIZE == 240` | 168 |
| `test_core_format.py:399` | `SUPPORTED_FORMAT_VERSIONS == (3,)` | `(4,)` |
| `test_core_format.py:405` | `HEADER_FIELD_OFFSETS["tail_pad"] == 236` | field gone |
| `test_core_format.py:409-418` | `ARRAY_ELEMENT_SIZES[1] == INSTANCE_DTYPE.itemsize` etc. | index 1 becomes 52 |
| `test_core_format.py:483` | `file_bytes[240:244] == LZ4_FRAME_MAGIC` | `[168:172]` |
| `test_core_format.py:522` | `d.format_version == 3` | 4 |
| `test_core_format.py:527-529, 517, 2243` | counts 1181 / 2361 / 1237, D clusters 167 | clusters 1263 / 177 |
| `test_core_format.py:147-150` | `TRUTH = {A:1237, B:843, C:639, D:167}` | 1263 / 869 / 649 / 177 |
| `test_core_format.py:2168-2238` | raw pokes at `0:4`, `4:8=(3)`, `8:12=(2)`, `16:24`, `132:136`, `12:16`, `240:244=b"NOTLZ4"` | every offset moves |
| `test_core_format.py:3810-3813` | poke `raw[124:128]`, expect `normal_bits == 8` | `normal_bits` is @56; @124 is `counts[1]` |
| `test_core_format.py:2402, 4036` | `raw[240:...]`, `HEADER_SIZE + sum(...)` | 168 |
| `test_core_format.py:2469` | `test_builder_version_is_normalized_the_same_way` | field gone; delete or re-point at a surviving string field |
| `test_core_format.py:241, 294, 692, 719-726, 1369` | `part_index=0` fixtures, `part_of_mesh_cluster`, `instances["part_index"]` | API changes meaning |
| `test_core_format.py:592-610` | `test_representations_are_coarse_to_fine_with_mesh_last` | direction inverts |
| `test_core_format.py:1801-1812` | `test_stored_voxel_order_is_coarse_to_fine`, "strictly coarse to fine" | v4 is non-ascending **with ties**, so both the direction and the word "strictly" are wrong |
| `test_core_format.py:3080-3114` | interior node "gets its coarsest", "equal errors keep the stored order, so the first is coarsest" | the first stored is now the **finest** |
| `test_core_format.py:3292` | "Tier A is 2361 nodes deep 11" | deep 15 (B is 17) |
| `test_cli_end_to_end.py:139-154` | `ASSET_D = {format_version 3, clusters 167, bricks 34897, voxels 198670, mesh_triangles 213065, voxel_materials_mask 0x3, ...}` | 177 / 51149 / 288735 / 213076; mask unchanged |
| `test_cli_end_to_end.py:2394, 3747` | `data["format_version"] == ASSET_D[...]`, `test_wrong_format_version` | gate target changes |
| `test_cli_end_to_end.py:2572-2576` | `expected = {C:(618,1235,639), B:(787,1573,843), A:(1181,2361,1237)}` | last element per tier changes |
| `test_cli_end_to_end.py:1135, 2432-2446` | "voxel levels must be listed coarse to fine" | direction inverts |
| `test_format_synthetic.py:72, 87, 90, 98` | `ELEMENT_SIZES == (1,56,...)`, `unpack_from("<I",header,132) == 4`, `header[236:240] == NUL`, `unpack_from("<12I",header,188)` | 52 / offset moves / gone / 120 |
| `test_static_rules.py:1126` | "representations must arrive coarse to fine" | direction inverts |
| `test_cli_vram_pressure.py:4-5, 393` | 2361/1237/1574331/1916340/25.9 GB, "167 clusters over 291 nodes" | re-derive, see 6.3 |
| `test_render_voxel.py:1642-1643, 1980` | flattening percentages, "147 of 167 clusters, 88 percent assembly" | 145 of 177 clusters are assembly space (81.9 %), the leaf-claimable block is 32 (18.1 %) |
| `test_core_format.py:4081, 4727` | asset path endswith `assets/yoshino_cherry_01`, needle `yoshino_cherry_01` | still true; keep |

### 5.2 Pixel baselines and cache artifacts

* `tools/pixel_baseline/` is **git-tracked**, 5 PNGs, and the contract treats them as the
  visual acceptance oracle. Of the `BASELINE_SUBSET` ids
  (`tools/visual_acceptance.py:210-212`):
  * `02_hierarchy_outliner`, `03_selection_single_viewport`, `09_material_editor` show
    asset-derived content (row text carries cluster ids, mip bands, LOD labels). These
    three must be re-archived with `--update-baseline` after the reader and the label text
    settle. Re-archiving before the label wording is final wastes the run.
  * The reason is stronger than "the text changed". Measured in 1.7 the BVH was rebuilt, so
    the outliner row *order* and the selected subtree in `03_selection_single_viewport` name
    different geometry in v4; `09_material_editor` lists per-representation rows whose cluster
    ids all moved. Do not expect a diff-only change, and do not "fix" a mismatch by nudging the
    camera or the selection id - re-record from the v4 asset once the reader is correct.
  * `01_empty_viewport` is asset independent, and `02_viewport_after_load` is an
    intentionally empty gradient under ruling 10.42. Keep both.
* `cache/visual_acceptance/visual_acceptance.json` records `bytes: 6561763`, which is the
  old D file size. It is regenerable scratch; delete or let it be rewritten.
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

An earlier separate run put A at 38.1 -> 52.5 ms, so treat the per-asset delta as
"roughly +20 %, noisy" rather than a precise figure. Slicing itself is 0.03 to 0.08 ms in
both versions: offsets come from the counts table, so the array table cost is unchanged and
`payload_size == len(decompressed)` in all 8 files.

### 6.2 The volume that actually drives the expensive cases

Decode and upload cost scales with bricks and voxels, not with file size:

| tier | bricks | voxels | consequence |
| --- | --- | --- | --- |
| A | 299797 -> 442037 (+47 %) | 1574331 -> 2382467 (+51 %) | every `--full` case and the VRAM ceilings |
| B | 253705 -> 395080 (+56 %) | 1407415 -> 2212318 (+57 %) | worst growth in the corpus |
| C | 89441 -> 105922 (+18 %) | 506638 -> 597029 (+18 %) | the leader's 6.08M -> 7.16M voxel bytes figure is confirmed exactly (6079656 -> 7164348) |
| D | 34897 -> 51149 (+47 %) | 198670 -> 288735 (+45 %) | **the default tier asset**, so the default guard is affected |

### 6.3 What I would change, and what I would not touch yet

| budget | current | status after the format fix |
| --- | --- | --- |
| `tests/selftest.py` default guard | 50 s (contract 10.8), measured 41.15 s and 43.40 s on v3 | D grew 45 % in voxels and 19 % in lz4. The default tier loads D only. Expect roughly +2 to +4 s of real work on top of the later measurement; **6.6 to 8.85 s of slack probably holds, but it is now inside one bad commit of being breached.** Do not raise the guard pre-emptively: measure after container.py lands. |
| `tests/selftest.py --full` guard | 120 s | This is where the risk actually is: A and B at +47/56 % voxel volume. Re-measure once, then raise to whatever the measurement says. |
| `test_core_format.py:159` `SUITE_BUDGET_SECONDS` | 10.0 s wall for the whole suite; 2.149 s used on v3 | The suite is dominated by real-asset decode, which grew 45-51 %. 7.85 s of slack is no longer comfortable. |
| `test_cli_end_to_end.py:870` `CLI_TIMEOUT` | 240.0 s | Fine. |
| `test_cli_vram_pressure` ceilings | 4 MiB caps calibrated on "1237 clusters / 1574331 voxels / ~25.9 GB" | Must be re-derived from the new counts, not scaled by a guess. The docstring numbers (lines 4-5, 393) are part of the claim and need rewriting with the same commit. |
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
| W2-e | dev7 | `docs/order_impact.md` + every `default_representation` copy that is **not** in core: `cli/controller.py:1118-1154`, `ui/facade.py:2251-2270`, `cli/_fallback.py:638-648` | one person fixes all three copies against the agreed rule; each copy is currently a private restatement of the same sentence. |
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

These are for the user, not for the team to decide by polling, because each one changes
observable behaviour:

* **Q1 `parent_lod_error` meaning.** The builder header says `parentMinError` ("finest
  error of the parent's representations") but the shipped v4 bytes still hold the parent's
  **maximum** span error on 290/290 rows. Either the comment or the writer is wrong. The
  viewer's LOD selection uses this field. Which definition is authoritative?
* **Q2 What is "the coarsest level" when two levels tie?** 416 of 1181 leaf spans on A end
  with two clusters at the same `lod_error` (0.008521, 0.008521), so they are the same
  voxel size with different content. Measured shape of the hazard: the tie is **always
  exactly one adjacent pair in the last two positions** - never deeper in the ladder, never
  a triple, never combined with a decreasing step, in all four assets (416/318/264/27 spans,
  0 other shapes). `default_representation` for an internal node picks "the coarsest", which
  is now ambiguous by one level on 35 % of the tree. Options: keep stored order (last entry
  wins, matches "LOD0 is finest"), or sort and let the tie fall wherever. This decides
  whether `representations()` keeps its `argsort` at all.
* **Q3 Does `representations()` stay coarse-to-fine, or become stored order?** The stable
  descending sort at `model.py:480` is what currently protects ~90 % of the codebase from
  the flip. Dropping it makes the API honest about the new format but turns gap 3 from a
  comment change into a coordinated change across the six files listed there. My
  recommendation: keep the sort (so `docs/CONTRACT.md:720`'s promise survives), fix the tie
  break and the labels, and correct the docstrings that claim the container stores descending
  order.
* **Q4 LOD numbering in user-visible strings.** `voxel_label` prints "voxel LOD %d" using a
  coarse-to-fine rank. The new builder numbers LOD0 as the finest. Whichever way the list
  is ordered, the printed number will contradict the builder's own numbering unless we
  renumber. Do we renumber to match the builder, or keep the viewer's convention and say so
  in `docs/FORMAT.md`?
* **Q5 C tier anomaly is not an anomaly.** C's part blocks are [9,10,10] but its cluster
  runs show the last voxel run as 626 wide, i.e. the internal node proxies are contiguous
  with the last part's levels. Representation ownership still resolves because leaves carry
  `mesh_cluster_index`, but it means "walk runs to find part boundaries" is **not** a valid
  algorithm. Any ownership code must read the node table, not the run table.
