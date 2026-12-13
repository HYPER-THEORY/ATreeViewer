# v4 ground truth, measured from `.atree` bytes

Produced by `docs/review/gen_v4_truth.py`. Reproduce with

```
py docs/review/gen_v4_truth.py "assets\yoshino_cherry_01" > docs/review/v4_truth.md
py docs/review/gen_v4_truth.py "assets\yoshino_cherry_01" --csv nodes.csv   # full per-node rows
```

The run is roughly three minutes on these four assets: the cost is the exhaustive per-vertex passes behind section 9, not the structural decode. Everything except that pass is fast enough to run on every commit.

Run on Python 3.13.11 (`C:\Users\hyper\AppData\Local\Programs\Python\Python313\python.exe`). Inputs: the four `*.atree` files in that directory plus the builder layout constants. Nothing was read from `atreeviewer/` - no `model.py`, `resource.py`, `decode.py`, `container.py`, renderer, UI or controller - because that code is being rewritten in parallel and this baseline must be able to say the viewer is wrong.

Where this document and the viewer disagree, one of them is wrong and this document is the byte-level witness. Claims that are *policy* (what a node should show) are marked as such; everything else is a measurement.

## 0. Guards against the round-1 probe defects

* `rev32` matches a 32-character string reversal on 10 probes, preserves popcount, and is involutive.
* the guard is load-bearing: the round-1 unmasked expression popcounts 0xDEADBEEF's reversal to 35 bits where the true value is 24, which is how brick `num_voxels` stopped matching.
* `rev32(0) == 0` and `rev32(1) == 0x80000000`, so the mask words are bit-reversed wholesale, not byte-reversed.
* `sigma_max` (closed-form eigenvalues of the Gram matrix) reproduces 5 hand-checked singular values, including a shear and a rotation, to 1e-9, so the non-uniform-scale measurements below are not an artefact of the eigensolver.
* Two defects were found in **this** script while writing it and are recorded here so the numbers are not read as if they had always been right. (a) The mesh-row fields at `PackedCluster` +20 are `num_verts, pos_off, num_tris, idx_off`, and an earlier draft unpacked three ints from +24, silently using `num_tris` as the vertex count; per source mesh the sums then exceeded `counts[mesh_positions]` (asset D: 213076 against 151558) and the scans ran past their own arrays, inventing 'leaf box clips the geometry 1181/1181'. `part_verts` now reads all four words and asserts `pos_off + num_verts <= counts[mesh_positions]`. (b) 'unreferenced rows' was computed against mesh reps and internal singletons only, ignoring the leaf ladders, and reported a phantom 76 per asset; the definition now walks every span of every node.
* Records are keyed by `str(Path.resolve())`, not `Path.name`: the round-1 probe's v4 directory and its `2026.6.5/` v3 archive held the same four file names, and a name-keyed dict mixed the v3 payload into the v4 pass without raising anything. The archive is still on disk one level down (section 13 measures it), and this script's `glob("*.atree")` is deliberately non-recursive so it never sees it; `load` also asserts `format == 4`, so a v3 file cannot be decoded with v4 offsets at all.
* `NormalBytes` is the constant 4; `normal_bits // 8` is 1 for these assets and would shift every attribute offset.
* Slicing returns `(offset, count, byte_length)`; the round-1 probe divided a count by 12 twice and reported phantom out-of-range errors.
* Array offsets are **cumulative**, not `index * element_size`: the name table is element 0 and 108 bytes of names sit before `instances`. A probe that computed `nbase = instances * 52` reads node records 108 bytes late and returns noise that still looks like a census. The offsets used here are instances=108, nodes=61520, representations=276508, voxel_representation_indices=240956 for the first asset, and the array order is the declaration order in `AssemblyTreeDefinitions.h`: material_names, instances, nodes, voxel_cluster_indices, clusters, material_ranges, decode, mesh_positions, mesh_triangles, mesh_material_indices, bricks, part_instance_ranges.
* **The round-2 baseline describes a different bake of these files, and this run does not reproduce its numbers.** The bytes under the same four paths were replaced between the two runs, and the filesystem dates say so: the last writes here are Tree_Yoshino_Cherry_01_A.atree 2026-12-13 15:51:49, Tree_Yoshino_Cherry_01_B.atree 2026-12-13 15:59:32, Tree_Yoshino_Cherry_01_C.atree 2026-12-13 16:05:36, Tree_Yoshino_Cherry_01_D.atree 2026-12-13 16:07:40, the round-2 document recorded file sizes 66397859, 64016143, 11518886, 7663326 for those same paths, and no `.atree` in the workspace has any of those sizes now (the only other set is the `2026.6.5/` v3 archive of section 13, which is a different format and a different size again). A run made after those writes could only have recorded the current sizes, so the round-2 run read the files before them; round 2 branched from `4d19774`, committed 14:35:50, so its read window is 14:35:50 to before the first of the times above, and the bytes it measured are gone from this workspace and cannot be re-checked. The tree is the same (`instances` and `nodes` are unchanged: 1181/2361, 787/1573, 618/1235, 146/291), the *ladders* are not: every source mesh baked shallower, so the `voxel_representation_indices` table, the representation count and the brick count all moved together. Section 4a counts entries in that table, and `MAX_MIPS` follows from it. The round-2 figure 13549 summed consistently against *its* header `vci`, which no file here has; on the bytes in the repo now the equation holds with the values in the table. Nothing about the old run was a mis-parse - it was stale, and the old document carried no file hash, so nothing could prove it. Section 2 now pins the exact bytes with a per-file sha256, mtime and size, and section 11 turns the equation into a hard guard. The old numbers are quoted here once, as history: file bytes 66397859/64016143/11518886/7663326, vci 13549/8803/6511/1504, reps 1263/869/649/177, bricks 442037/395080/105922/51149, census max 13/13/10/10, coarse-end ties 416/318/264/27. The example rows in the old section 5 (rows 71/72 at error 0.008521 with 732/568 voxels, identical on all four assets) describe rows that do not exist in this file: row 71 is 0.013901 and row 72 is 0.011553 here. Anyone holding a number from the round-2 document must re-read it from this run.
* Each asset is re-read here and independently asserted: `magic == ATRE`, `container == 2`, `format == 4`, LZ4 frame magic at `168`, and `sum(counts * element_size) == payload_size == len(decompressed)`. A run that prints this document passed all of those.
* Vertex/bounds checks are interval-filtered (section 9): an instance is 'clean' only when the exact affine image of its source mesh's bounding box is inside the header box, otherwise every one of its vertices is tested. So a zero is a proof, not a sample. The same filtering is applied to the LOD-sphere check, and `sigma_max` is validated against a direct grid maximisation before any asset is opened.

## 1. Offsets this document reads

| structure | field | byte offset |
|---|---|---|
| `FileHeader` (168) | magic char[4]; container, format, flags u32 | 0; 4, 8, 12 |
| | payload_size, voxel_materials_mask u64 | 16, 24 |
| | num_rays u32, ray_backup f32, separable, voxel_ndf, voxel_opacity u32 | 32, 36, 40, 44, 48 |
| | normal_precision **i32**, normal_bits, uv_bits, num_tex_coords, has_tangents, has_vertex_colors | 52, 56, 60, 64, 68, 72 |
| | mesh_bounds_min f32[3], mesh_bounds_max f32[3], mesh_sphere f32[4] | 76, 88, 100 |
| | num_materials u32, counts u32[12] | 116, 120 |
| `PackedNode` (76) | bounds_min f32[3], bounds_max f32[3], sphere f32[4] | 0, 12, 24 |
| | lod_error f32, parent_min_error f32, mip_level u32 | 40, 44, 48 |
| | child0, child1, instance_index, mesh_index u32 | 52, 56, 60, 64 |
| | voxel_index_offset, voxel_index_count u32 | 68, 72 |
| `PackedCluster` (64) | flags, lod_error f32, decode_info, first/num material_range | 0, 4, 8, 12, 16 |
| | num_verts, pos_off, num_tris, idx_off, attr_off, attr_stride | 20, 24, 28, 32, 36, 40 |
| | num_voxels, brick_off, num_bricks, vattr_off, vattr_stride | 44, 48, 52, 56, 60 |
| `PackedInstance` (52) | transform f32[3][4] row-major (translation in column 3), max_scale f32 | 0, 48 |
| `PackedBrick` (20) | voxel_mask u32[2], position_and_max u32[2], vertex_offset u32 | 0, 8, 16 |
| `PackedMaterialRange` (12) | first_element, num_elements, material_index | 0, 4, 8 |

`normal_precision` is the only signed header field; it reads -1 in all four assets, which is only observable if the field is decoded as `i32` (as `u32` it would read 4294967295).

## 2. Header facts

| asset | cont | fmt | flags | file bytes | payload_size | names | instances | nodes | vci | reps | mat_rng | decode | bricks | nmat | mask | nrm_bits/prec | uv/tex | tan/col | rays/ndf/op |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Tree_Yoshino_Cherry_01_A.atree | 2 | 4 | 1 | 56686507 | 75679092 | 108B | 1181 | 2361 | 8888 | 1236 | 2472 | 1236 | 299451 | 2 | 0x3 | 8/-1 | 16/1 | 0/0 | 64/1/0 |
| Tree_Yoshino_Cherry_01_B.atree | 2 | 4 | 1 | 54330066 | 72576144 | 108B | 787 | 1573 | 5656 | 842 | 1684 | 842 | 253500 | 2 | 0x3 | 8/-1 | 16/1 | 0/0 | 64/1/0 |
| Tree_Yoshino_Cherry_01_C.atree | 2 | 4 | 1 | 10462304 | 13755860 | 108B | 618 | 1235 | 4039 | 637 | 1274 | 637 | 89597 | 2 | 0x3 | 8/-1 | 16/1 | 0/0 | 64/1/0 |
| Tree_Yoshino_Cherry_01_D.atree | 2 | 4 | 1 | 6567570 | 8734432 | 108B | 146 | 291 | 920 | 165 | 330 | 165 | 34853 | 2 | 0x3 | 8/-1 | 16/1 | 0/0 | 64/1/0 |

### Which bytes these numbers came from

The round-2 baseline had no file identity at all: it hashed only the derived per-node CSV, so a reader could not tell whether a contradiction meant a wrong decode or a different file. These four lines are the answer, and they are the first thing to check if a later run disagrees with this document.

| asset | file bytes | sha256 of the whole file | last write | `counts[3]` | `counts[4]` |
|---|---|---|---|---|---|
| Tree_Yoshino_Cherry_01_A.atree | 56686507 | `20311c3d8aa70546047cd8b40d2f24549e07fcc489494334d8fb909103f4abce` | 2026-12-13 15:51:49 | 8888 | 1236 |
| Tree_Yoshino_Cherry_01_B.atree | 54330066 | `71ad639df4ecf71988eff0bdb86cfbed0929a36451c11636ad26c95fd21612ed` | 2026-12-13 15:59:32 | 5656 | 842 |
| Tree_Yoshino_Cherry_01_C.atree | 10462304 | `06fea5620e63468457a1d521e224b4b15e3cd1c2d5abbe1cb251da5ff13af3a0` | 2026-12-13 16:05:36 | 4039 | 637 |
| Tree_Yoshino_Cherry_01_D.atree | 6567570 | `80568f377664f445e24125a2f006fed5c27dc0e5ec265a3fd12339211ca98d2c` | 2026-12-13 16:07:40 | 920 | 165 |

A stale decode is *internally consistent*: it passes the payload equation, the chain test and every range check, because those are relations inside one file. Only an external identity pins a document to bytes, which is why the digests of section 12 are now the CSV digest **and** the file digest of section 2, and why the arithmetic guard of section 4a is stated against `counts[3]` rather than against a remembered total.

The assets differ in their material name table, 2 entries: `/Tree_Yoshino_Cherry_01_A/Materials/TwoSided_Material`, `/Tree_Yoshino_Cherry_01_A/Materials/Tileable_Material`. `ray_backup = 0`, `separable = 0`, `num_materials = 2`, `voxel_materials_mask = 0x3` for all four. The name blob is 108 bytes (NUL-separated, zero-padded to a multiple of 4). Header box and sphere:

| asset | mesh_bounds_min | mesh_bounds_max | mesh_sphere (cx,cy,cz,r) |
|---|---|---|---|
| Tree_Yoshino_Cherry_01_A.atree | (-6.57183, 1.39748, -5.59387) | (6.10355, 8.4512, 6.94749) | (-0.23414, 4.92434, 0.67681, 8.36311) |
| Tree_Yoshino_Cherry_01_B.atree | (-3.72619, 1.89849, -3.44867) | (4.92026, 7.22335, 4.48348) | (0.59703, 4.56092, 0.5174, 5.23017) |
| Tree_Yoshino_Cherry_01_C.atree | (-2.08154, 0.79313, -1.82768) | (1.73482, 3.80376, 2.22903) | (-0.17336, 2.29844, 0.20068, 3.01669) |
| Tree_Yoshino_Cherry_01_D.atree | (-1.02999, 0.89538, -1.18725) | (1.3854, 2.50002, 1.28199) | (0.1777, 1.6977, 0.04737, 1.98291) |

## 3. Voxel span storage order (the LOD0 question)

**Verdict: fine -> coarse. `span[0]` is LOD0 and is the finest level (`lod_error` is the voxel size, so smaller = finer). Zero exceptions on any of the four assets.** The v3 assets were the opposite when they were measured (round 1, `layout_audit.md`). Their archive is still on disk in `2026.6.5/` and section 13 pins it byte-for-byte, but this run measures only its header, not its payload, so the ordering half of that sentence is cited history; the v4 half above it is a result of this run. Either way the conclusion stands as a review point: an order inferred at runtime rather than gated on `format_version` is the failure mode to avoid.

| asset | nodes | spans >= 2 levels | adjacent pairs that *decrease* (expected 0) |
|---|---|---|---|
| Tree_Yoshino_Cherry_01_A.atree | 2361 | 1181 | **0** |
| Tree_Yoshino_Cherry_01_B.atree | 1573 | 787 | **0** |
| Tree_Yoshino_Cherry_01_C.atree | 1235 | 618 | **0** |
| Tree_Yoshino_Cherry_01_D.atree | 291 | 146 | **0** |

## 4. Level counts and `MAX_MIPS`

Two different quantities are counted, and conflating them is the trap this section exists to close:

* **(a) node span** - the interval `voxel_representation_indices[voxel_index_offset, +voxel_index_count)` that one node names. This is what a viewer walks at runtime, so it is the only thing that can size `MAX_MIPS`.
* **(b) source-mesh ladder** - the run of voxel representation records the *representation array* stores immediately after a source mesh's mesh row, bounded by the next mesh row. It is a property of the bake, not of any node, and for the last source mesh it is not even bounded by the representation table alone (the internal nodes' single rows follow it with nothing to separate them; only the node table says where they start).

### (a) node spans

| asset | leaves | internal | span-length census (all nodes) | sum of span lengths | counts[3] (vci table length) | max | internal-node census |
|---|---|---|---|---|---|---|---|
| Tree_Yoshino_Cherry_01_A.atree | 1181 | 1180 | {1: 1180, 5: 251, 6: 509, 7: 63, 8: 264, 9: 94} | 8888 | 8888 | 9 | {1: 1180} |
| Tree_Yoshino_Cherry_01_B.atree | 787 | 786 | {1: 786, 5: 200, 6: 413, 7: 1, 8: 172, 9: 1} | 5656 | 5656 | 9 | {1: 786} |
| Tree_Yoshino_Cherry_01_C.atree | 618 | 617 | {1: 617, 5: 286, 6: 332} | 4039 | 4039 | 6 | {1: 617} |
| Tree_Yoshino_Cherry_01_D.atree | 146 | 145 | {1: 145, 5: 101, 6: 45} | 920 | 920 | 6 | {1: 145} |

The two middle columns are the equation the census has to satisfy: `sum(voxel_index_count)` must equal the length of the `voxel_representation_indices` table. It does on all four assets (A 8888, B 5656, C 4039, D 920 against table lengths 8888, 5656, 4039, 920). Over the same interval, entries claimed more than once: A 0, B 0, C 0, D 0; never-claimed entries: A 0, B 0, C 0, D 0. So each table slot belongs to exactly one node, which is what proves `voxel_index_count` is being read from the right field.

### (b) source-mesh ladders, read off the representation array

| asset | mesh rep | ladder bound | row run | length (b) | leaf span length (a) | (a) == (b) |
|---|---|---|---|---|---|---|
| A | 0 | next mesh rep | 1..9 (9) | 9 | 9 | yes |
| A | 10 | next mesh rep | 11..18 (8) | 8 | 8 | yes |
| A | 19 | next mesh rep | 20..27 (8) | 8 | 8 | yes |
| A | 28 | next mesh rep | 29..35 (7) | 7 | 7 | yes |
| A | 36 | next mesh rep | 37..42 (6) | 6 | 6 | yes |
| A | 43 | next mesh rep | 44..49 (6) | 6 | 6 | yes |
| A | 50 | internal tail (needs nodes) | 51..55 (5) | 5 | 5 | yes |
| B | 0 | next mesh rep | 1..9 (9) | 9 | 9 | yes |
| B | 10 | next mesh rep | 11..18 (8) | 8 | 8 | yes |
| B | 19 | next mesh rep | 20..27 (8) | 8 | 8 | yes |
| B | 28 | next mesh rep | 29..35 (7) | 7 | 7 | yes |
| B | 36 | next mesh rep | 37..42 (6) | 6 | 6 | yes |
| B | 43 | next mesh rep | 44..49 (6) | 6 | 6 | yes |
| B | 50 | internal tail (needs nodes) | 51..55 (5) | 5 | 5 | yes |
| C | 0 | next mesh rep | 1..6 (6) | 6 | 6 | yes |
| C | 7 | next mesh rep | 8..13 (6) | 6 | 6 | yes |
| C | 14 | internal tail (needs nodes) | 15..19 (5) | 5 | 5 | yes |
| D | 0 | next mesh rep | 1..6 (6) | 6 | 6 | yes |
| D | 7 | next mesh rep | 8..13 (6) | 6 | 6 | yes |
| D | 14 | internal tail (needs nodes) | 15..19 (5) | 5 | 5 | yes |

**Maxima: node span (a) = 9 across all four assets, source-mesh ladder (b) = 9.** They agree: on every source mesh of every asset, the leaf span is exactly the whole representation-array ladder (source meshes where it is not: 0). `MAX_MIPS` must be at least 9; per-asset maxima are A=9, B=9, C=6, D=6 for (a) and A=9, B=9, C=6, D=6 for (b). The format itself promises no bound: `voxel_index_count` is a `u32`.

Two structural facts fall out of the census, both needed by the model layer:

* **Every internal node, the root included, carries exactly one voxel level** (internal-node census, last column). The round-1 reading of the v3 layout was three on the root; the archive is on disk but this run reads only its header (section 13), so only the v4 half of that contrast is reproducible here. Any root special-case, or any code that finds "the multi-level nodes" by testing `count > 1`, now selects only leaves - and silently mis-ranks the root if it was written around v3.
* **Every leaf carries its source mesh's whole ladder** - measured, not assumed: the leaf span equals the representation-array run in every source mesh of every asset (table (b) above). Leaves are the only multi-level nodes, and all leaves of one source mesh store the identical span (section 6), so a leaf's level count is a property of the source mesh, and the number of *distinct* ladders is the number of source meshes, not the number of leaves.

Duplicate `lod_error` values *within one ladder* (statistic (b), independent of any node): 2 of the 20 source-mesh ladders in this bake contain one. Measured shape: run lengths [2], runs per ladder [1], and the run reaches the coarse end (`span[-1]`) in 2 of 2 tied ladders: A mesh-row 0: 9 levels, tail indices [7, 8] share error 0.025890 (run of 2), B mesh-row 0: 9 levels, tail indices [7, 8] share error 0.025890 (run of 2). A level count derived from a ladder is a count of levels, not of distinct error values.

## 5. Value rule vs positional rule

Value rule: `coarsest = index of the first entry equal to max(span)`, `finest = index of the first entry equal to min(span)` - ties resolved to the smallest LOD index. Positional rule: `finest = 0`, `coarsest = len(span) - 1`.

| asset | nodes with a duplicate coarse-end value | duplicate fine-end | duplicates elsewhere | coarsest index disagrees | finest index disagrees |
|---|---|---|---|---|---|
| Tree_Yoshino_Cherry_01_A.atree | 94 | 0 | 0 | **94** | 0 |
| Tree_Yoshino_Cherry_01_B.atree | 1 | 0 | 0 | **1** | 0 |
| Tree_Yoshino_Cherry_01_C.atree | 0 | 0 | 0 | **0** | 0 |
| Tree_Yoshino_Cherry_01_D.atree | 0 | 0 | 0 | **0** | 0 |

**Yes - the coarse-end tie survives the re-bake, and where it survives the two rules still select different representations.** 95 of 5460 nodes (1.7%) carry a duplicate coarse-end value (A 94, B 1, C 0, D 0). The nodes where the two rules pick different LOD indices number 95 (A 94, B 1, C 0, D 0); the two counts are equal, which is only possible when every tie is a trailing pair, so value-rule and positional-rule disagree on every tied node and on no others. A viewer that ranks levels by value selects the first occurrence of the maximum, the positional one selects `span[-1]`: different representation index, different voxel count, different brick count. Which source mesh causes it is a ladder-level (statistic (b)) fact: A mesh-row 0: levels 7..8 of 9 share error 0.025890; B mesh-row 0: levels 7..8 of 9 share error 0.025890. Per asset the node-level tie count equals the number of leaves of the tied source mesh(es): A ties 94 vs tied-mesh leaves 94 -> equal, B ties 1 vs tied-mesh leaves 1 -> equal, C ties 0 vs tied-mesh leaves 0 -> equal, D ties 0 vs tied-mesh leaves 0 -> equal. An asset whose ladders are all strictly decreasing shows 0 ties and 0 disagreements, so this is a property of the ladder content, not of the decode.

Measured shape of the ties: trailing equal-value run lengths {2: 95} - a run of exactly 2 on 95 spans and never longer, which is why the two rule outcomes are always 1 apart and the positional pick is never more than one level off. Redundant entries (span length minus distinct values, summed over every node) total 95, and every one of them (95) is the second element of a trailing coarse pair; 0 spans hold a duplicate that is not part of a trailing run; 0 spans duplicate something other than the maximum. The fine end is unique on every node (0 ties out of 5460), so `span[0]` is unambiguous and the coarse end is the only place the two rules diverge.

The two tied entries are **not the same representation** - two different rows that happen to carry the same error. Over all 95 tied spans the later row has strictly fewer voxels in 95 cases, the same count in 0, more in 0; the earlier row of a tied pair holds 661 voxels and the later one 472, so the positional pick is always the cheaper of the two.

Example 1 - the whole ladder of that source mesh, read straight off the representation array (statistic (b), no node involved). Tree_Yoshino_Cherry_01_A.atree, mesh rep 0, span 1..9 (9):

| LOD index (position) | row | lod_error | num_voxels | num_bricks |
|---|---|---|---|---|
| 0 | 1 | 0.001795 | 221829 | 35592 |
| 1 | 2 | 0.002628 | 94828 | 15627 |
| 2 | 3 | 0.003848 | 41672 | 7145 |
| 3 | 4 | 0.005634 | 18339 | 3280 |
| 4 | 5 | 0.008249 | 8020 | 1481 |
| 5 | 6 | 0.012078 | 3472 | 700 |
| 6 | 7 | 0.017683 | 1521 | 331 |
| 7 | 8 | 0.025890 | 661 | 140 |
| 8 | 9 | 0.025890 | 472 | 111 |

Example 2 - the same source mesh through one leaf's own span record (statistic (a)); `voxel_index_offset`/`_count` at byte 68/72, so these are the rows a decoder actually walks. All 94 leaves of that source mesh share the span, so the two examples are the same 9 rows seen two ways:

| node | mesh rep | LOD index | row | lod_error | num_voxels | num_bricks |
|---|---|---|---|---|---|---|
| 55 | 0 | 0 | 1 | 0.001795 | 221829 | 35592 |
| 55 | 0 | 1 | 2 | 0.002628 | 94828 | 15627 |
| 55 | 0 | 2 | 3 | 0.003848 | 41672 | 7145 |
| 55 | 0 | 3 | 4 | 0.005634 | 18339 | 3280 |
| 55 | 0 | 4 | 5 | 0.008249 | 8020 | 1481 |
| 55 | 0 | 5 | 6 | 0.012078 | 3472 | 700 |
| 55 | 0 | 6 | 7 | 0.017683 | 1521 | 331 |
| 55 | 0 | 7 | 8 | 0.025890 | 661 | 140 |
| 55 | 0 | 8 | 9 | 0.025890 | 472 | 111 |

The only duplicate error value in that ladder is (0.025890), shared by LOD indices 7 and 8. The value rule takes the first, the positional rule the last, so on every leaf of A mesh-row 0 the two rules name rows 8 and 9 - 661 vs 472 voxels, 140 vs 111 bricks - while printing the same error.

Consequences for the wave: an error value is **not** a key. Anything that maps `lod_error -> level` (a dict, a bisect, a rank derived from the value, a cache key, a label) collapses the two levels into one on those nodes. Rank must be the position in the stored span, and any sort keyed on the error must be stable. `span[-1]` happens to be the cheaper tied level, while the value rule asks for the first, so the two rules differ in identity and memory cost even though the displayed error is the same number.

Two more facts the truth table has to carry, both from this bake:

* `MAX_MIPS` is sized from statistic (a), and (a) counts **levels**, not distinct error values: anything that sizes an array by the number of different `lod_error`s it sees in a ladder is one short on the tied source meshes. Both maxima are in section 4: node-span maximum (a) A=9, B=9, C=6, D=6 versus ladder maximum (b) A=9, B=9, C=6, D=6, giving MAX_MIPS >= 9. The tie changes the *identity* of the top level on 95 nodes, not the array size.
* Nodes of one source mesh share one span exactly: inconsistent groups 0 across 20 source meshes, so the ladder is a per-source-mesh table with a per-node pointer into it, not a per-node allocation.
* Ladder content is shared *between* assets in this bake, and that is a bake artifact, not a format fact: the 20 source meshes across the four files collapse to 10 distinct (span, error) ladders, and 10 of those ladders appear in more than one asset (e.g. 7 levels in A/B; 5 levels in A/B; 6 levels in A/B). Within a single file the source meshes already differ in ladder length (section 4b), so a decode path that caches "the" ladder globally will work on this data and be wrong on the next bake. Key any cache on the span, not on the asset or the source mesh.

* Tree_Yoshino_Cherry_01_A.atree: 94 nodes, first ones: 55, 57-58, 125, 161, 170, 198, 232, 234, 241, 257-258 ... (85 ranges total)
* Tree_Yoshino_Cherry_01_B.atree: 1 nodes, first ones: 1432

## 6. Per-node span table (lossless)

A node's span and error tuple determine its length, both tie classes, and both rule outcomes, so grouping nodes by `(span, errors)` is a lossless rendering of sections 3-5. Spans of one level are folded into the last row: with a single entry the two rules cannot differ. The complete per-node rows, including the single-level ones, are in the `--csv` dump and are covered by the digests in section 12.

### Tree_Yoshino_Cherry_01_A.atree

| mesh rep | span (representation ids) | level count | lod_error tuple (fine -> coarse) | nodes | coarsest value/pos | finest value/pos |
|---|---|---|---|---|---|---|
| 36 | 37..42 (6) | 6 | (0.001741, 0.002548, 0.003731, 0.005463, 0.007998, 0.009677) | 260 | 5/5 | 0/0 |
| 50 | 51..55 (5) | 5 | (0.001627, 0.002382, 0.003488, 0.005107, 0.006797) | 251 | 4/4 | 0/0 |
| 43 | 44..49 (6) | 6 | (0.001757, 0.002573, 0.003767, 0.005515, 0.008074, 0.008881) | 249 | 5/5 | 0/0 |
| 19 | 20..27 (8) | 8 | (0.001786, 0.002615, 0.003829, 0.005605, 0.008207, 0.012016, 0.017592, 0.019351) | 167 | 7/7 | 0/0 |
| 10 | 11..18 (8) | 8 | (0.001766, 0.002586, 0.003786, 0.005544, 0.008116, 0.011883, 0.019138, 0.023157) | 97 | 7/7 | 0/0 |
| 0 | 1..9 (9) | 9 | (0.001795, 0.002628, 0.003848, 0.005634, 0.008249, 0.012078, 0.017683, 0.025890, 0.025890) | 94 | 7/8 | 0/0 |
| 28 | 29..35 (7) | 7 | (0.001835, 0.002687, 0.003934, 0.005759, 0.008432, 0.012346, 0.014938) | 63 | 6/6 | 0/0 |
| (one-level spans: internal nodes, incl. the root) | 56..1235 (1180) | 1 | one value per node | 1180 | 0/0 | 0/0 |

Single-level error values, ascending: 0.016111, 0.025509, 0.013141, 0.010657, 0.008184, 0.013723 ... (1180 values, max 0.351936)

### Tree_Yoshino_Cherry_01_B.atree

| mesh rep | span (representation ids) | level count | lod_error tuple (fine -> coarse) | nodes | coarsest value/pos | finest value/pos |
|---|---|---|---|---|---|---|
| 36 | 37..42 (6) | 6 | (0.001741, 0.002548, 0.003731, 0.005463, 0.007998, 0.009677) | 209 | 5/5 | 0/0 |
| 43 | 44..49 (6) | 6 | (0.001757, 0.002573, 0.003767, 0.005515, 0.008074, 0.008881) | 204 | 5/5 | 0/0 |
| 50 | 51..55 (5) | 5 | (0.001627, 0.002382, 0.003488, 0.005107, 0.006797) | 200 | 4/4 | 0/0 |
| 19 | 20..27 (8) | 8 | (0.001786, 0.002615, 0.003829, 0.005605, 0.008207, 0.012016, 0.017592, 0.019351) | 114 | 7/7 | 0/0 |
| 10 | 11..18 (8) | 8 | (0.001766, 0.002586, 0.003786, 0.005544, 0.008116, 0.011883, 0.019138, 0.023157) | 58 | 7/7 | 0/0 |
| 0 | 1..9 (9) | 9 | (0.001795, 0.002628, 0.003848, 0.005634, 0.008249, 0.012078, 0.017683, 0.025890, 0.025890) | 1 | 7/8 | 0/0 |
| 28 | 29..35 (7) | 7 | (0.001835, 0.002687, 0.003934, 0.005759, 0.008432, 0.012346, 0.014938) | 1 | 6/6 | 0/0 |
| (one-level spans: internal nodes, incl. the root) | 56..841 (786) | 1 | one value per node | 786 | 0/0 | 0/0 |

Single-level error values, ascending: 0.008947, 0.010733, 0.012681, 0.009222, 0.010793, 0.009329 ... (786 values, max 0.238013)

### Tree_Yoshino_Cherry_01_C.atree

| mesh rep | span (representation ids) | level count | lod_error tuple (fine -> coarse) | nodes | coarsest value/pos | finest value/pos |
|---|---|---|---|---|---|---|
| 14 | 15..19 (5) | 5 | (0.001627, 0.002382, 0.003488, 0.005107, 0.006797) | 286 | 4/4 | 0/0 |
| 7 | 8..13 (6) | 6 | (0.001757, 0.002573, 0.003767, 0.005515, 0.008074, 0.008881) | 264 | 5/5 | 0/0 |
| 0 | 1..6 (6) | 6 | (0.001741, 0.002548, 0.003731, 0.005463, 0.007998, 0.009677) | 68 | 5/5 | 0/0 |
| (one-level spans: internal nodes, incl. the root) | 20..636 (617) | 1 | one value per node | 617 | 0/0 | 0/0 |

Single-level error values, ascending: 0.007739, 0.008798, 0.008996, 0.009295, 0.009284, 0.008653 ... (617 values, max 0.129758)

### Tree_Yoshino_Cherry_01_D.atree

| mesh rep | span (representation ids) | level count | lod_error tuple (fine -> coarse) | nodes | coarsest value/pos | finest value/pos |
|---|---|---|---|---|---|---|
| 14 | 15..19 (5) | 5 | (0.001627, 0.002382, 0.003488, 0.005107, 0.006797) | 101 | 4/4 | 0/0 |
| 7 | 8..13 (6) | 6 | (0.001757, 0.002573, 0.003767, 0.005515, 0.008074, 0.008881) | 27 | 5/5 | 0/0 |
| 0 | 1..6 (6) | 6 | (0.001741, 0.002548, 0.003731, 0.005463, 0.007998, 0.009677) | 18 | 5/5 | 0/0 |
| (one-level spans: internal nodes, incl. the root) | 20..164 (145) | 1 | one value per node | 145 | 0/0 | 0/0 |

Single-level error values, ascending: 0.013197, 0.013263, 0.009341, 0.009165, 0.009905, 0.008076 ... (145 values, max 0.075182)

## 7. Tree shape

| asset | nodes | roots | leaves | internal | internal with fewer than 2 children | nodes unreachable from root | child index smaller than parent | max depth | distinct mip_level values | mip_level on leaves |
|---|---|---|---|---|---|---|---|---|---|---|
| Tree_Yoshino_Cherry_01_A.atree | 2361 | 1 ([0]) | 1181 | 1180 | 0 | 0 | 0 | 16 | [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16] | [0] |
| Tree_Yoshino_Cherry_01_B.atree | 1573 | 1 ([0]) | 787 | 786 | 0 | 0 | 0 | 16 | [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16] | [0] |
| Tree_Yoshino_Cherry_01_C.atree | 1235 | 1 ([0]) | 618 | 617 | 0 | 0 | 0 | 13 | [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13] | [0] |
| Tree_Yoshino_Cherry_01_D.atree | 291 | 1 ([0]) | 146 | 145 | 0 | 0 | 0 | 10 | [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10] | [0] |

Measured properties, all four assets, zero exceptions:

* The node array is a **strictly binary tree in topological order**: exactly one root (node 0), every internal node has two children, no node is a child twice, every child has a larger index than its parent, and every node is reachable from the root. `nodes == 2 * leaves - 1` holds throughout. A viewer may therefore build the tree in a single forward pass without a visited set.
* **`mip_level` is the height of the node's own subtree, not its depth from the root, and not a voxel LOD rank.** Every leaf reads [0]; `mip_level == subtree height` fails on 0 of 5460 nodes, while the competing reading `tree_height - depth` fails on 5317 of 5460. The root's value is the depth of the whole tree: A=16, B=16, C=13, D=10. So the field is a per-node recursion bound. It is unrelated to the number of voxel levels: max tree depth is A=16, B=16, C=13, D=10 but the longest voxel ladder is 9, so a `MAX_MIPS` sized from one and used for the other will be wrong in both directions.
* Tree depth is uneven (a spatial split, not a complete tree). Nodes per depth, first asset: {0: 1, 1: 2, 2: 4, 3: 8, 4: 16, 5: 32, 6: 64, 7: 126, 8: 228, 9: 342, 10: 424, 11: 438, 12: 346, 13: 208, 14: 88, 15: 30, 16: 4}.

## 8. Ownership: instance -> owner node -> representation

Rebuilt from `PackedNode.instance_index` (60) and `PackedNode.mesh_index` (64) only. `part_index` does not exist in v4.

| asset | instances | leaves | leaves without an instance | instances with no owner | with > 1 owner | distinct mesh reps | mesh rows by `flags` bit 0 |
|---|---|---|---|---|---|---|---|
| Tree_Yoshino_Cherry_01_A.atree | 1181 | 1181 | 0 | 0 | 0 | 7 | 7 |
| Tree_Yoshino_Cherry_01_B.atree | 787 | 787 | 0 | 0 | 0 | 7 | 7 |
| Tree_Yoshino_Cherry_01_C.atree | 618 | 618 | 0 | 0 | 0 | 3 | 3 |
| Tree_Yoshino_Cherry_01_D.atree | 146 | 146 | 0 | 0 | 0 | 3 | 3 |

`instances == leaves` and the owner map is a bijection on all four assets, so *instance i is identified with leaf i's record* - there is exactly one leaf per instance and it carries both the mesh row index and the level ladder.

### Representation array layout, per source mesh

| asset | mesh rep | its voxel span | levels | leaves | instance index block | block contiguous |
|---|---|---|---|---|---|---|
| A | 0 | 1..9 (9) | 9 | 94 | 0-93 | yes |
| A | 10 | 11..18 (8) | 8 | 97 | 94-190 | yes |
| A | 19 | 20..27 (8) | 8 | 167 | 191-357 | yes |
| A | 28 | 29..35 (7) | 7 | 63 | 358-420 | yes |
| A | 36 | 37..42 (6) | 6 | 260 | 421-680 | yes |
| A | 43 | 44..49 (6) | 6 | 249 | 681-929 | yes |
| A | 50 | 51..55 (5) | 5 | 251 | 930-1180 | yes |
| B | 0 | 1..9 (9) | 9 | 1 | 0-0 | yes |
| B | 10 | 11..18 (8) | 8 | 58 | 1-58 | yes |
| B | 19 | 20..27 (8) | 8 | 114 | 59-172 | yes |
| B | 28 | 29..35 (7) | 7 | 1 | 173-173 | yes |
| B | 36 | 37..42 (6) | 6 | 209 | 174-382 | yes |
| B | 43 | 44..49 (6) | 6 | 204 | 383-586 | yes |
| B | 50 | 51..55 (5) | 5 | 200 | 587-786 | yes |
| C | 0 | 1..6 (6) | 6 | 68 | 0-67 | yes |
| C | 7 | 8..13 (6) | 6 | 264 | 68-331 | yes |
| C | 14 | 15..19 (5) | 5 | 286 | 332-617 | yes |
| D | 0 | 1..6 (6) | 6 | 18 | 0-17 | yes |
| D | 7 | 8..13 (6) | 6 | 27 | 18-44 | yes |
| D | 14 | 15..19 (5) | 5 | 101 | 45-145 | yes |

Laws that hold for every leaf of every asset, measured:

* `mesh_index == span[0] - 1`: a source mesh's mesh row sits immediately before its voxel ladder, so the representation array is laid out mesh by mesh (`mesh, level0 .. levelL-1, next mesh, ...`). Violations: 0.
* Spans are contiguous ascending runs: non-contiguous spans = 0. Internal nodes' single rows come after all source-mesh ladders (see the last row of each table in section 6).
* Instance indices are grouped by source mesh and the groups appear in mesh-index order: contiguous = True, monotone = True. **This is a build artifact, not a format guarantee** - the boundaries are only visible by walking the nodes, so `part_index` still cannot be recovered from the instance array alone, which is the point of removing it.

The per-instance rows (owner node, depth, mesh rep, level count, LOD0 row, coarsest row, value-rule index) are in section 14, and every one of them is in the `--csv` dump: this section states the laws, the appendix carries the bulk.

## 9. Boxes and spheres

| asset | root box == header box | root sphere == header sphere | internal box == union(children) | internal strictly wider than union | internal not containing union | child spheres escaping parent sphere | node spheres containing their own box **corners** | worst corner-distance / radius | sampled leaves whose LOD sphere covers every mesh vertex within 1e-3 | strictly outside, no tolerance | worst vertex past that sphere (and worst dist/r) | leaf box containing exact transformed box (sampled) | instances whose conservative box escaped the header box | of those, exhaustively scanned | vertices outside header box in the scan | largest overshoot beyond the header box |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Tree_Yoshino_Cherry_01_A.atree | 1 | 0 | 1112 | 68 | 0 | 0 | 54/2361 | 1.442 (median 1.164) | 36/36 | 13/36 | +0.000824 (dist/r 1.0013) | 36/36 | 9 | 9 | 4 | 3.236e-07 |
| Tree_Yoshino_Cherry_01_B.atree | 1 | 0 | 676 | 110 | 0 | 0 | 22/1573 | 1.401 (median 1.166) | 34/34 | 17/34 | +0.000760 (dist/r 1.0013) | 34/34 | 13 | 13 | 1 | 7.912e-08 |
| Tree_Yoshino_Cherry_01_C.atree | 1 | 0 | 542 | 75 | 0 | 0 | 11/1235 | 1.389 (median 1.171) | 22/22 | 1/22 | +0.000006 (dist/r 1.0000) | 22/22 | 10 | 10 | 3 | 1.090e-07 |
| Tree_Yoshino_Cherry_01_D.atree | 1 | 0 | 140 | 5 | 0 | 0 | 3/291 | 1.297 (median 1.158) | 21/21 | 1/21 | +0.000001 (dist/r 1.0000) | 21/21 | 12 | 12 | 5 | 7.062e-08 |

* Header-box coverage is proved, not sampled, wherever it can be: each source mesh's local vertex box is computed exactly, mapped by the instance affine in interval arithmetic, and an instance whose conservative image still fits inside the header box needs no vertex scan. Per asset: A 1172/1181 proven, 9 escaping the filter (9 fully scanned), B 774/787 proven, 13 escaping the filter (13 fully scanned), C 608/618 proven, 10 escaping the filter (10 fully scanned), D 134/146 proven, 12 escaping the filter (12 fully scanned). The cap `MAX_EXACT_SCANS = 32` was not reached on any asset (max escapes = 13), so the `scanned` column equals the `escaped` column and the vertex statement below is exhaustive over every instance the filter could not already prove clean.
* Taken together the header box IS exhaustively covered by the geometry, on every instance of every asset: 2688 instances proved inside by the interval filter plus 44 escaped instances checked vertex-by-vertex = 2732 = all instances, and the scans finished (44 of 44, nothing left unscanned).
* Of the fully scanned instances, 13 vertices in total fall outside the header `meshBounds`, by at most 3.236e-07 world units, i.e. 1.688e-08 of the largest header-box diagonal (19.176). That is float32 round-off at the box face, not a broken box: the header box is written from the mesh side while node boxes grow from the voxel side, and the two are not forced equal. Consequence for the viewer: do **not** derive a frustum or an error normaliser from the header box and then assert it contains every decoded vertex; use it as a bound only with a margin. The root `PackedNode` box is exactly equal to the header box on all four assets (column 1 of the table), so it inherits the same caveat.
*   Tree_Yoshino_Cherry_01_A.atree: inst 581 / node 906: 1 pts out, overshoot 7.174e-09; inst 166 / node 1812: 1 pts out, overshoot 2.102e-07; inst 93 / node 1407: 1 pts out, overshoot 3.236e-07; inst 90 / node 232: 1 pts out, overshoot 6.433e-08
*   Tree_Yoshino_Cherry_01_B.atree: inst 134 / node 727: 1 pts out, overshoot 7.912e-08
*   Tree_Yoshino_Cherry_01_C.atree: inst 100 / node 756: 1 pts out, overshoot 1.881e-08; inst 53 / node 625: 1 pts out, overshoot 1.090e-07; inst 52 / node 855: 1 pts out, overshoot 6.980e-09
*   Tree_Yoshino_Cherry_01_D.atree: inst 46 / node 125: 1 pts out, overshoot 9.627e-09; inst 36 / node 242: 1 pts out, overshoot 4.864e-08; inst 26 / node 5: 1 pts out, overshoot 2.132e-08; inst 2 / node 14: 1 pts out, overshoot 4.303e-08; inst 0 / node 11: 1 pts out, overshoot 7.062e-08
* Internal boxes are strictly larger than the union of their children's boxes on 258 of 2728 internal nodes, by 0.000140 to 0.121528 world units. That is the byte-level proof of the `PackedNode` docstring change: a node's box now covers its children **and its own representations**. Any `box == union(children)` assertion, or any culling test written against the v3 invariant, is wrong in the safe direction here (too large, never clipped), but the reverse inference - children union is a valid node box - would clip geometry.

* **Transform convention, settled on bytes.** `float transform[3][4]` is row-major with the translation in the 4th column, and the 3x3 acts as `p' = M p + t`, not `M^T p + t`: over the sampled instances the leaf's own `bounds` box contains the exact transformed vertex box in 113 of 113 cases under `M` (worst shortfall 0.000000) but in only 0 of 113 under `M^T` (worst shortfall 2.032227). The three rows of `M` have nearly the same length, all within 1.0e-03 of `max_scale`, so a row-length test alone cannot distinguish `M` from `M^T`; the box containment can.

| asset | instances | max abs row-length deviation from `max_scale` | max relative | max off-diagonal cosine between rows | instances with `sigma_max > max_scale` | largest `sigma_max - max_scale` | largest relative |
|---|---|---|---|---|---|---|---|
| A | 1181 | 0.001047 | 8.86e-04 | 0.001246 | 1175 (99.5%) | 0.000629 | 5.83e-04 |
| B | 787 | 0.001041 | 9.12e-04 | 0.001181 | 777 (98.7%) | 0.000521 | 5.11e-04 |
| C | 618 | 0.000858 | 8.84e-04 | 0.001092 | 613 (99.2%) | 0.000498 | 4.87e-04 |
| D | 146 | 0.000813 | 8.04e-04 | 0.000918 | 145 (99.3%) | 0.000419 | 4.08e-04 |

* **The instance 3x3 is NOT an exact similarity transform, and `max_scale` is not a rigorous upper bound on it.** The three rows agree with `max_scale` to about `1e-3` in absolute terms but not to float32 noise, and they are not orthogonal to float32 noise either: the residual is real shear / per-axis scale in the imported placements, i.e. asset data rather than a format change. Note that almost every instance shows `sigma_max > max_scale`; for a near-orthogonal float32 matrix that is the expected sign of the rounding, and what matters is the size, which the table bounds at about `1e-3` relative. Three viewer consequences. (1) Any code that assumes `transform == scale * rotation` - decomposing it to a quaternion, or inverting it by transpose-over-scale-squared - is wrong at the `1e-3` level. (2) Scaling a bounding sphere by `max_scale` under-covers the transformed geometry by that amount, which is exactly the residual seen in the vertex-vs-sphere column above. (3) `node.lod_error == max(span) * max_scale` (verified on every leaf, section 11) therefore under-states the true worst-case error by up to the relative figure above; if LOD selection is meant to be conservative, add a margin rather than trusting the product, and do not treat `max_scale` as an exact uniform scale.
* Leaf boxes: the box stored on a leaf is the box of *the subtree and the node's own representations* (builder docstring), not necessarily of the triangle mesh, so containment is a measured property, not an assumption: it held in 113 of the 113 exhaustively scanned instances, worst shortfall 0.000000 world units. The scan set is the instances whose conservative box image escaped the header box plus up to 4 spread over each source mesh; it is a sample, and a viewer that needs a proof should re-run this script, not trust the count.
* **`bounding_sphere` is a good *culling* volume, not an exact geometry bound and not a box bound.** Three measurements, stated separately, because they answer different questions. (a) Nesting: over 5456 parent-child edges the sphere-vs-children-sphere test is violated 0 times, so the containment the builder docstring promises between a node and its children holds. (b) Box corners: a sphere that contains a point set need **not** contain the corners of that set's AABB - two points at +-x give r = 1 while the box corner (1,1,1) sits at sqrt(3) - and that is exactly what is observed here: only 90 of 5460 node spheres cover their own box corners, worst corner distance 1.442 times the radius (median 1.165). That is geometry, not corruption, and it is why a sphere-vs-AABB-corner test is the wrong way to validate these spheres. (c) The direct test, which is the one to code against: over every vertex of the sampled leaves' source meshes (113 instances, exhaustive per instance), 113 of 113 leaves keep all transformed mesh vertices inside their own LOD sphere **within a 1e-3 absolute tolerance**, but only 81 of 113 do it with no tolerance at all - 32 leaves have at least one vertex strictly outside the radius. The worst excess is +0.000824 world units and the worst vertex-distance / radius is 1.001307, i.e. 1.3e-03 of the radius - the same order as the +1.25e-03 maximum off-diagonal cosine in 9a, which says the misses are round-off and shear in the imported placements rather than a systematically undersized sphere. Consequences for the team: cull with a margin (about 1e-3 relative is this data's own worst overshoot, and is cheap), and do **not** write an assertion that a node sphere contains all of its geometry, because these bytes fail it in 32 of the 113 sampled cases. The earlier revision of this section claimed containment outright from a 1e-3-tolerant counter; that was an overclaim and the tolerance is now shown in the column header. The header `mesh_sphere` is the same kind of object and behaves the same way: its own box corners reach 0.960-1.232 times its radius, so it does not contain the header box either, and `root sphere == header sphere` is 0 for every asset because the root's LOD sphere is built bottom-up from representations, not from the mesh AABB.

## 10. LOD0, default representation and label strings

Identities pinned by the bytes, per node: `LOD0 = span[0]` (finest), `coarsest_value_rule = index of first max`, `coarsest_positional = len - 1`. **What a node should show by default is a contract decision, not a byte fact**, so this section lists the candidates with their byte values instead of choosing one.

| asset | node | kind | levels | LOD0 row | LOD0 error (finest) | coarsest (value rule) row / error | positional len-1 row / error |
|---|---|---|---|---|---|---|---|
| A | 0 | root | 1 | 1235 | 0.351936 | 1235 / 0.351936 | 1235 / 0.351936 |
| A | 55 | leaf, longest span | 9 | 1 | 0.001795 | 8 / 0.025890 | 9 / 0.025890 |
| B | 0 | root | 1 | 841 | 0.238013 | 841 / 0.238013 | 841 / 0.238013 |
| B | 1432 | leaf, longest span | 9 | 1 | 0.001795 | 8 / 0.025890 | 9 / 0.025890 |
| C | 0 | root | 1 | 636 | 0.129758 | 636 / 0.129758 | 636 / 0.129758 |
| C | 8 | leaf, longest span | 6 | 1 | 0.001741 | 6 / 0.009677 | 6 / 0.009677 |
| D | 0 | root | 1 | 164 | 0.075182 | 164 / 0.075182 | 164 / 0.075182 |
| D | 5 | leaf, longest span | 6 | 8 | 0.001757 | 13 / 0.008881 | 13 / 0.008881 |

Expected label strings, using the format named in the assignment brief (`node %d voxel LOD %d (%.4f)`); the index is the position in the stored span and the error is that position's `lod_error`, so `LOD 0` is the finest:

  - A root -> `node 0 voxel LOD 0 (0.3519)`
  - A longest-span leaf -> `node 55 voxel LOD 0 (0.0018)`
  - A longest-span leaf -> `node 55 voxel LOD 7 (0.0259)`
  - A longest-span leaf -> `node 55 voxel LOD 8 (0.0259)`
  - A tied leaf 55 (value rule vs positional) -> `node 55 voxel LOD 7 (0.0259)`  [row 8]
  - A tied leaf 55 (value rule vs positional) -> `node 55 voxel LOD 8 (0.0259)`  [row 9]
  - B root -> `node 0 voxel LOD 0 (0.2380)`
  - B longest-span leaf -> `node 1432 voxel LOD 0 (0.0018)`
  - B longest-span leaf -> `node 1432 voxel LOD 7 (0.0259)`
  - B longest-span leaf -> `node 1432 voxel LOD 8 (0.0259)`
  - B tied leaf 1432 (value rule vs positional) -> `node 1432 voxel LOD 7 (0.0259)`  [row 8]
  - B tied leaf 1432 (value rule vs positional) -> `node 1432 voxel LOD 8 (0.0259)`  [row 9]
  - C root -> `node 0 voxel LOD 0 (0.1298)`
  - C longest-span leaf -> `node 8 voxel LOD 0 (0.0017)`
  - C longest-span leaf -> `node 8 voxel LOD 5 (0.0097)`
  - D root -> `node 0 voxel LOD 0 (0.0752)`
  - D longest-span leaf -> `node 5 voxel LOD 0 (0.0018)`
  - D longest-span leaf -> `node 5 voxel LOD 5 (0.0089)`

## 11. Structural invariants re-checked in this run

Counts of *violations*; 0 means the invariant holds for every object checked.

| asset | payload equation | brick popcount != num_voxels | vertex_offset chain breaks | vattr anchor break | stride mismatches | material_index out of range | mesh range violations | node vci out of range | span lengths != table length | vci slots claimed twice | vci slots never claimed | node id != DFS preorder row | source-mesh ladder != leaf span | unreferenced rows | mesh row inside a voxel span | vci chain breaks | unused vci tail | max_scale != max row length | negative max_scale | leaf own_lod != max(span) * max_scale | child.parent_min_error != parent.lod_error |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Tree_Yoshino_Cherry_01_A.atree | ok | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| Tree_Yoshino_Cherry_01_B.atree | ok | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| Tree_Yoshino_Cherry_01_C.atree | ok | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| Tree_Yoshino_Cherry_01_D.atree | ok | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |

* `span lengths != table length` is `sum(voxel_index_count) - counts[3]`; zero means the node spans exactly tile the `voxel_representation_indices` table. `vci slots claimed twice` / `never claimed` check the same tiling per slot rather than per total, so overlapping or gapped intervals cannot hide behind a correct sum. Both were missing from the round-2 document; they are what makes the census in section 4 trustworthy independently of the header.
* `node id != DFS preorder row` walks child0-before-child1 from the single root and compares the visit order to the array order: A ok, B ok, C ok, D ok. `source-mesh ladder != leaf span` counts source meshes whose representation-array run (section 4 (b)) differs from the span its leaves name (section 4 (a)): A 0, B 0, C 0, D 0.
* `source-mesh ladder != leaf span` needs the internal tail boundary, and that boundary is **not** readable from the representation array: only 16 of the 20 source-mesh ladders are delimited by the next mesh row; the highest mesh rep of each asset runs into the internal nodes' single rows with nothing between them, so its end comes from the node table (`min voxel_representation_indices[i]` over internal nodes). Statistic (b) is therefore *not* a representation-array-only measurement, even though it is a property of the representation array: the tail starts at row A 56, B 56, C 20, D 20, and the internal nodes name exactly one row each, contiguously from there: A 1180 internal nodes name 1180 distinct rows, ids unique True, contiguous tail True, B 786 internal nodes name 786 distinct rows, ids unique True, contiguous tail True, C 617 internal nodes name 617 distinct rows, ids unique True, contiguous tail True, D 145 internal nodes name 145 distinct rows, ids unique True, contiguous tail True.
* `unreferenced rows` counts representation records that no node names, either as its `mesh_index` or as an entry of its voxel span. A previous version of this probe compared only against mesh reps and internal singletons and therefore reported a phantom 76 unreferenced rows per asset; the definition here walks every span of every node, and the residual is 0.
* `vci chain breaks` tests whether the `voxel_representation_indices` array is exactly the concatenation of the node spans in node order: for every node, `voxel_index_offset == sum of the previous nodes' voxel_index_count`. Per asset A 0 breaks / tail 0 of 8888 entries (8888 slots used), B 0 breaks / tail 0 of 5656 entries (5656 slots used), C 0 breaks / tail 0 of 4039 entries (4039 slots used), D 0 breaks / tail 0 of 920 entries (920 slots used). If this holds, the array can be walked as a stream without reading the offset field at all; it is an observation about this builder, not a documented promise, so a reader should still honour `voxel_index_offset`.

The payload equation is an `assert` in `load`, so it cannot be nonzero here. Attribute stride expectations from the header are mesh 8 and voxel 12 bytes (normal 4 + uv 4 x 1, plus a constant 4 for the colour word on voxel rows). `child.parent_min_error == parent.lod_error` holds everywhere, but only because internal nodes carry a single level; the builder derives the two from different functions, so the field must stay (`layout_audit.md` finding C).

## 12. Digests for post-merge regression

sha256 over the per-node CSV (15 columns: file, node, voxel_index_offset, span, lods, coarsest/finest under both rules, mip, depth, instance, mesh, child0, child1). It pins every claim above to one hash per asset:

| asset | file sha256 (section 2) | CSV rows | CSV digest |
|---|---|---|---|
| Tree_Yoshino_Cherry_01_A.atree | `20311c3d8aa70546...` | 2361 | `b3a65d1ea98bdbc6a659ffcca06e3e0a032862398db4f1a43aac170c6daddc52` |
| Tree_Yoshino_Cherry_01_B.atree | `71ad639df4ecf719...` | 1573 | `27c36afcc45153a0584d5bb431d6d6a5459647ae8cb74a2dbbdaa47a14719841` |
| Tree_Yoshino_Cherry_01_C.atree | `06fea5620e634684...` | 1235 | `6cf772b63fd118f168eaf09a90ab3b822645db3a617dfcd0a916867be266faf4` |
| Tree_Yoshino_Cherry_01_D.atree | `80568f377664f445...` | 291 | `3c80676922aad60fc991d004f972588c4844f751eb329b2dda3cbc40eb323be7` |

`--csv <path>` writes the concatenated CSV; re-run it after the merge and diff, or compare digests, to prove the *data* reading did not move while the viewer code changed. The two hashes answer different questions and both are needed: the CSV digest moves if the decode or the reported columns change *on the same bytes*, the file digest moves if the bytes change. The round-3 contradiction was invisible for exactly one round because only the first was recorded. Truncation here is display only; section 2 carries the full value.

## 13. Not established by these bytes

* **Tangent decode.** `has_tangents = 0` in all four assets, so the tangent stream is absent. The claimed layout (two coordinates plus a sign byte plus padding) is a comment, not a measurement, and no viewer tangent path is validated by these files.
* **Vertex colours.** `has_vertex_colors = 0` everywhere, so the per-source-mesh colour stream and any 'white default' fallback are unexercised.
* **Opacity / coverage.** `voxel_opacity = 0` in all four, so the 'B channel carries coverage' behaviour cannot be reached. (That behaviour is also not new in v4; it is documented at builder `c213d3b9`.)
* **Single-instance assets.** The documented 'its leaf is the root' shape has no sample: the smallest asset here has 146 instances.
* **Uncompressed payload.** `flags == 1` on all four, so the bit-0-clear read path has no data behind it.
* **More than one UV set.** `num_tex_coords = 1` everywhere.
* **Format-3 *payload* decoding is out of scope here, but format-3 *rejection* is testable, and it is tested below.** `assets/yoshino_cherry_01/2026.6.5/` holds four archived assets with exactly the v4 file names; the table at the end of this section measures their headers from the current bytes. `load` asserts `format == 4` before it touches the payload, so this tool refuses them with a named-format error, which is the behaviour a reviewer should expect from the viewer too. Whether the viewer's *message* is correct is a review question, not a byte question. What the archive does prove is the layout hazard: `container_version = 2` and `flags = 1` are identical to the v4 files, so the version word at offset 8 and nothing else distinguishes them, and the v4 counts position (offset 120) is not the v3 one.
* **The v3 *ordering* claims are still a round-1 record, not a result of this run.** Sections 3 and 4 quote the earlier reading of those assets (coarse-first spans, three levels on the root). The archive is on disk, but this script does not decode a v3 payload - the v3 element sizes and array order come from round 1's `layout_audit.md`, and re-deriving them is a separate job. The v4 halves of those contrasts are measurements of this run; the v3 halves are cited history.
* **Continuity promises.** Contiguous spans, `mesh_index == span[0] - 1`, grouped instance blocks and the internal-node level count of 1 are all observed on this build. The builder documents only 'in node order'. A viewer must treat them as unguaranteed and keep working (perhaps slower) if a future bake breaks one.
* **Exact sphere containment is not established either.** Section 9 scans 113 sampled leaves exhaustively by vertex: only 81 keep every mesh vertex strictly inside the node's own LOD sphere, 32 have at least one vertex past the radius (worst +0.000824 world units, worst distance/radius 1.0013). A culling radius with a ~1e-3 relative margin is what these bytes support; `assert sphere contains geometry` is not.

### The format-3 archive in this workspace, measured

`probe_versions` globs `*/*.atree` one level below the v4 directory, digests each file and decodes header words only: no v3 decompression, no v3 element sizes, nothing written. This is the reproducible half of the v3/v4 contrast.

| path | bytes | last write | sha256 | magic | cont | fmt @8 | flags @12 | payload_size @16 | LZ4 frame magic @ | u32[6] @120 | u32@192 | u32@200 | u32@204 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `2026.6.5/Tree_Yoshino_Cherry_01_A.atree` | 56601031 | 2026-11-29 19:39:50 | `196f2af86e8d91d4...` | ATRE | 2 | 3 | 1 | 75596024 | 240 | 4294967295 8 16 1 0 0 | 1181 | 8827 | 1237 |
| `2026.6.5/Tree_Yoshino_Cherry_01_B.atree` | 54273346 | 2026-11-29 20:34:31 | `4b635e9c89dc74eb...` | ATRE | 2 | 3 | 1 | 72516672 | 240 | 4294967295 8 16 1 0 0 | 787 | 5657 | 843 |
| `2026.6.5/Tree_Yoshino_Cherry_01_C.atree` | 10410254 | 2026-11-29 20:46:20 | `16a84a038d29c3cc...` | ATRE | 2 | 3 | 1 | 13698284 | 240 | 4294967295 8 16 1 0 0 | 618 | 4041 | 639 |
| `2026.6.5/Tree_Yoshino_Cherry_01_D.atree` | 6561763 | 2026-11-29 20:48:31 | `c7624120474ac793...` | ATRE | 2 | 3 | 1 | 8729392 | 240 | 4294967295 8 16 1 0 0 | 146 | 922 | 167 |

Four things follow, all from the table:

* The archived files are `format_version = 3` and their base names are exactly the four v4 names, which is the collision that broke the round-1 probe. A name-keyed cache still cannot tell them apart; only the version word says so, because `container_version = 2` and `flags = 1` match the v4 files.
* The LZ4 frame magic sits at **240** in every v3 file and at **168** in every v4 file, so these two bakes really do differ by 72 header bytes, and the `c213d3b9` row of `layout_audit.md` section A (format 3, header 240) is confirmed on the archive. It is confirmed as a property of *that builder*, not of the version: the same audit records `b5a40087` emitting format 3 with a 168-byte header, so no reader may infer a header length from `format_version`. Find the frame by its magic, or gate the offset explicitly.
* The counts position is not stable, and the failure is not loud. In v4, `normal_precision, normal_bits, uv_bits, num_tex_coords, has_tangents, has_vertex_colors` read `-1 8 16 1 0 0` at offsets 52..72 (section 2). In the v3 files the identical sextuple sits at **120..140** - first word signed, so as u32 it prints 4294967295 - which is exactly where a v4 reader looks for `counts u32[12]`. A v4-offset read of a v3 header therefore returns six small plausible integers and then float bit patterns: an array of counts that looks almost right until the payload equation is checked. `load` asserts `sum(counts * element_size) == payload_size == len(decompressed)`, so the mix-up cannot survive a run of this tool; a probe that only printed `counts` would have published it, and that is the shape of the round-1 defect.
* The word at 192 is 1181, 787, 618, 146 across the four archive files, which equals `counts[instances]` of the same-named v4 asset (1181, 787, 618, 146) exactly. So the v3 counts array most plausibly begins near 192 with a different element order, and any v3 offset in a review document should be re-checked before it is used to fix a v4 bug.

Rejection is exercised, not just described: pointing this script at the archive directory raises `... is format 3, this tool only reads v4` from the assertion in `load`, before any decompression.

## 14. Appendix: one row per instance

Kept out of section 8 so the readable part of the document stays readable. `levels` is the length of the owner leaf's span, i.e. statistic (a); `LOD0` is `span[0]`, the finest row; `last` is `span[-1]`, the positional coarse end; `coarsest_value_rule` is the value-rule index, and wherever it differs from `levels - 1` the node is one of section 5's ties. The same rows are in the `--csv` dump.

<details><summary>Tree_Yoshino_Cherry_01_A.atree - 1181 instances</summary>

```
instance owner_node depth mesh_rep levels LOD0 last coarsest_value_rule
       0       2297     9        0      9      1            9                7
       1        831     9        0      9      1            9                7
       2        955     7        0      9      1            9                7
       3       1410     8        0      9      1            9                7
       4       2177    10        0      9      1            9                7
       5       1047     9        0      9      1            9                7
       6       1259     9        0      9      1            9                7
       7       1134     8        0      9      1            9                7
       8       2084    11        0      9      1            9                7
       9       1106    10        0      9      1            9                7
      10       1805    10        0      9      1            9                7
      11       1479     8        0      9      1            9                7
      12        731     7        0      9      1            9                7
      13        125    11        0      9      1            9                7
      14       1952    10        0      9      1            9                7
      15       1304    10        0      9      1            9                7
      16        257     8        0      9      1            9                7
      17        398    10        0      9      1            9                7
      18        170     9        0      9      1            9                7
      19        840     9        0      9      1            9                7
      20       1468     9        0      9      1            9                7
      21       1802    10        0      9      1            9                7
      22       1726    10        0      9      1            9                7
      23       2142     9        0      9      1            9                7
      24        234     7        0      9      1            9                7
      25        836     9        0      9      1            9                7
      26        682     9        0      9      1            9                7
      27       1766    10        0      9      1            9                7
      28       1235    10        0      9      1            9                7
      29        829     9        0      9      1            9                7
      30       2207    10        0      9      1            9                7
      31        936     8        0      9      1            9                7
      32       1937     9        0      9      1            9                7
      33       1294     8        0      9      1            9                7
      34         58     9        0      9      1            9                7
      35       2079    11        0      9      1            9                7
      36       1988     9        0      9      1            9                7
      37        517     8        0      9      1            9                7
      38         55     8        0      9      1            9                7
      39       2141    10        0      9      1            9                7
      40       1993     8        0      9      1            9                7
      41       1322     8        0      9      1            9                7
      42        161    10        0      9      1            9                7
      43        377    11        0      9      1            9                7
      44        309    10        0      9      1            9                7
      45        683     9        0      9      1            9                7
      46       1970    11        0      9      1            9                7
      47        366     9        0      9      1            9                7
      48       1298    10        0      9      1            9                7
      49        198     9        0      9      1            9                7
      50       1793     8        0      9      1            9                7
      51       1339     7        0      9      1            9                7
      52       2327     9        0      9      1            9                7
      53       1746    10        0      9      1            9                7
      54        679    10        0      9      1            9                7
      55       2206    10        0      9      1            9                7
      56       2136     8        0      9      1            9                7
      57       1913     8        0      9      1            9                7
      58       1396     9        0      9      1            9                7
      59        888     7        0      9      1            9                7
      60       1492    11        0      9      1            9                7
      61        959     9        0      9      1            9                7
      62       1778     8        0      9      1            9                7
      63       1138     9        0      9      1            9                7
      64         57     9        0      9      1            9                7
      65       1734    11        0      9      1            9                7
      66        518     8        0      9      1            9                7
      67       1706    10        0      9      1            9                7
      68        575    10        0      9      1            9                7
      69        860    10        0      9      1            9                7
      70        508     9        0      9      1            9                7
      71       2334     7        0      9      1            9                7
      72       1305     8        0      9      1            9                7
      73        825     9        0      9      1            9                7
      74       1321     8        0      9      1            9                7
      75       2305     8        0      9      1            9                7
      76       2125     9        0      9      1            9                7
      77       1939     8        0      9      1            9                7
      78       2294     8        0      9      1            9                7
      79       2066    10        0      9      1            9                7
      80        277    10        0      9      1            9                7
      81        498     9        0      9      1            9                7
      82       1303    10        0      9      1            9                7
      83       2282     7        0      9      1            9                7
      84       1810    11        0      9      1            9                7
      85        370     8        0      9      1            9                7
      86       1400     9        0      9      1            9                7
      87       1923    10        0      9      1            9                7
      88       2292     9        0      9      1            9                7
      89        258     8        0      9      1            9                7
      90        232     8        0      9      1            9                7
      91       1714    10        0      9      1            9                7
      92        241     8        0      9      1            9                7
      93       1407     8        0      9      1            9                7
      94       1943    11       10      8     11           18                7
      95       1076    11       10      8     11           18                7
      96       1027     9       10      8     11           18                7
      97       1770     9       10      8     11           18                7
      98        599    10       10      8     11           18                7
      99        514    10       10      8     11           18                7
     100        280    10       10      8     11           18                7
     101       2065    12       10      8     11           18                7
     102        274     9       10      8     11           18                7
     103       2339     9       10      8     11           18                7
     104       1290    12       10      8     11           18                7
     105       1549    10       10      8     11           18                7
     106       1911    10       10      8     11           18                7
     107       2270    10       10      8     11           18                7
     108        278    10       10      8     11           18                7
     109       1854     8       10      8     11           18                7
     110        233     8       10      8     11           18                7
     111        500     9       10      8     11           18                7
     112        894     8       10      8     11           18                7
     113       1590    10       10      8     11           18                7
     114        960     9       10      8     11           18                7
     115       1399     9       10      8     11           18                7
     116        497     9       10      8     11           18                7
     117       1140    10       10      8     11           18                7
     118         62    10       10      8     11           18                7
     119        861     9       10      8     11           18                7
     120       2296     9       10      8     11           18                7
     121       1872     9       10      8     11           18                7
     122        638    11       10      8     11           18                7
     123       1811     8       10      8     11           18                7
     124       1646    11       10      8     11           18                7
     125       1517    10       10      8     11           18                7
     126       1961    12       10      8     11           18                7
     127       1768    11       10      8     11           18                7
     128        197     9       10      8     11           18                7
     129       1974    11       10      8     11           18                7
     130       1774     9       10      8     11           18                7
     131        828     9       10      8     11           18                7
     132        999     8       10      8     11           18                7
     133       1406     8       10      8     11           18                7
     134       1557    10       10      8     11           18                7
     135       2336     8       10      8     11           18                7
     136        878     9       10      8     11           18                7
     137       2178    10       10      8     11           18                7
     138        501     9       10      8     11           18                7
     139        455    11       10      8     11           18                7
     140       2338     9       10      8     11           18                7
     141         76     9       10      8     11           18                7
     142        730     7       10      8     11           18                7
     143       1262     9       10      8     11           18                7
     144        475     9       10      8     11           18                7
     145       2304     9       10      8     11           18                7
     146        326     8       10      8     11           18                7
     147       1777    10       10      8     11           18                7
     148        994     9       10      8     11           18                7
     149       1769    11       10      8     11           18                7
     150       1403     9       10      8     11           18                7
     151        887     7       10      8     11           18                7
     152         86     9       10      8     11           18                7
     153        263    11       10      8     11           18                7
     154       1409     8       10      8     11           18                7
     155        451     9       10      8     11           18                7
     156        238     8       10      8     11           18                7
     157        515     9       10      8     11           18                7
     158       1633    10       10      8     11           18                7
     159       1577    10       10      8     11           18                7
     160        339     9       10      8     11           18                7
     161       2203     8       10      8     11           18                7
     162       1293     8       10      8     11           18                7
     163       2152     8       10      8     11           18                7
     164       2192    11       10      8     11           18                7
     165       1498    10       10      8     11           18                7
     166       1812     7       10      8     11           18                7
     167        863     9       10      8     11           18                7
     168       1073     9       10      8     11           18                7
     169       2140    10       10      8     11           18                7
     170        937     7       10      8     11           18                7
     171       1661    11       10      8     11           18                7
     172       1803    10       10      8     11           18                7
     173       2240    11       10      8     11           18                7
     174       2062    11       10      8     11           18                7
     175         17    10       10      8     11           18                7
     176       1281     9       10      8     11           18                7
     177       1792    10       10      8     11           18                7
     178        336     8       10      8     11           18                7
     179       1141    10       10      8     11           18                7
     180         97    10       10      8     11           18                7
     181       2135     9       10      8     11           18                7
     182       2111     8       10      8     11           18                7
     183       2360     6       10      8     11           18                7
     184       1992     9       10      8     11           18                7
     185       1025    10       10      8     11           18                7
     186       1707    10       10      8     11           18                7
     187       2143     8       10      8     11           18                7
     188        453    10       10      8     11           18                7
     189       1912    10       10      8     11           18                7
     190         79    10       10      8     11           18                7
     191       1285    11       19      8     20           27                7
     192        457    12       19      8     20           27                7
     193       1247    10       19      8     20           27                7
     194        315    10       19      8     20           27                7
     195        282    11       19      8     20           27                7
     196        115    11       19      8     20           27                7
     197        607    10       19      8     20           27                7
     198        188    11       19      8     20           27                7
     199       1749    12       19      8     20           27                7
     200       1287    11       19      8     20           27                7
     201       1536    11       19      8     20           27                7
     202       1026    10       19      8     20           27                7
     203       2114     9       19      8     20           27                7
     204         80    10       19      8     20           27                7
     205        184    11       19      8     20           27                7
     206       1550    10       19      8     20           27                7
     207        832     9       19      8     20           27                7
     208        474    11       19      8     20           27                7
     209        853     9       19      8     20           27                7
     210        402    12       19      8     20           27                7
     211       1022     8       19      8     20           27                7
     212       1395    11       19      8     20           27                7
     213       1510    11       19      8     20           27                7
     214       1719    12       19      8     20           27                7
     215        338     9       19      8     20           27                7
     216       1567    10       19      8     20           27                7
     217       1744    10       19      8     20           27                7
     218        604    11       19      8     20           27                7
     219       2086    11       19      8     20           27                7
     220       1612    13       19      8     20           27                7
     221       1647    11       19      8     20           27                7
     222        436    10       19      8     20           27                7
     223       1728    10       19      8     20           27                7
     224       1588    11       19      8     20           27                7
     225        124    11       19      8     20           27                7
     226       1484    12       19      8     20           27                7
     227       1402     9       19      8     20           27                7
     228        313    10       19      8     20           27                7
     229       1300    11       19      8     20           27                7
     230       1936     9       19      8     20           27                7
     231        494     9       19      8     20           27                7
     232       1507    11       19      8     20           27                7
     233       1576    10       19      8     20           27                7
     234        577    11       19      8     20           27                7
     235       1985    11       19      8     20           27                7
     236        695    12       19      8     20           27                7
     237        676    11       19      8     20           27                7
     238       1908    10       19      8     20           27                7
     239       2110     9       19      8     20           27                7
     240        631    10       19      8     20           27                7
     241        187    11       19      8     20           27                7
     242        630    11       19      8     20           27                7
     243         81     9       19      8     20           27                7
     244        633    10       19      8     20           27                7
     245        844     9       19      8     20           27                7
     246       2083    11       19      8     20           27                7
     247       1787    10       19      8     20           27                7
     248        698    11       19      8     20           27                7
     249       2077    12       19      8     20           27                7
     250        912    10       19      8     20           27                7
     251       1589    11       19      8     20           27                7
     252       2064    12       19      8     20           27                7
     253       1497    10       19      8     20           27                7
     254        656    10       19      8     20           27                7
     255       1991     9       19      8     20           27                7
     256        592    11       19      8     20           27                7
     257        805    11       19      8     20           27                7
     258        195    11       19      8     20           27                7
     259        580    12       19      8     20           27                7
     260        847    10       19      8     20           27                7
     261        553    10       19      8     20           27                7
     262        130    11       19      8     20           27                7
     263        375    11       19      8     20           27                7
     264       1649    10       19      8     20           27                7
     265       1274    11       19      8     20           27                7
     266       2099    10       19      8     20           27                7
     267       1670    10       19      8     20           27                7
     268        533     9       19      8     20           27                7
     269        571     9       19      8     20           27                7
     270        403    11       19      8     20           27                7
     271       1790    11       19      8     20           27                7
     272       1289    12       19      8     20           27                7
     273        603    12       19      8     20           27                7
     274       2101    11       19      8     20           27                7
     275       2092    12       19      8     20           27                7
     276       2097    11       19      8     20           27                7
     277       1494    11       19      8     20           27                7
     278       1944    11       19      8     20           27                7
     279        650    10       19      8     20           27                7
     280       2109    10       19      8     20           27                7
     281        606    10       19      8     20           27                7
     282       1951    10       19      8     20           27                7
     283        724    11       19      8     20           27                7
     284       1502     9       19      8     20           27                7
     285        185    11       19      8     20           27                7
     286       2102    11       19      8     20           27                7
     287       2071    11       19      8     20           27                7
     288       1509    11       19      8     20           27                7
     289        843     9       19      8     20           27                7
     290       2070    11       19      8     20           27                7
     291       1132     9       19      8     20           27                7
     292         93    10       19      8     20           27                7
     293       2093    12       19      8     20           27                7
     294        579    12       19      8     20           27                7
     295       2094    11       19      8     20           27                7
     296       1593     9       19      8     20           27                7
     297       1973    11       19      8     20           27                7
     298        696    12       19      8     20           27                7
     299       1729    10       19      8     20           27                7
     300       1560    10       19      8     20           27                7
     301       1551     9       19      8     20           27                7
     302        458    12       19      8     20           27                7
     303        723    11       19      8     20           27                7
     304       1522     9       19      8     20           27                7
     305        365    10       19      8     20           27                7
     306       1619    11       19      8     20           27                7
     307       2028    11       19      8     20           27                7
     308        176    11       19      8     20           27                7
     309        312    10       19      8     20           27                7
     310        614    11       19      8     20           27                7
     311        401    12       19      8     20           27                7
     312       1585    10       19      8     20           27                7
     313        513    11       19      8     20           27                7
     314        190    10       19      8     20           27                7
     315        615    10       19      8     20           27                7
     316       1495    11       19      8     20           27                7
     317       1086    11       19      8     20           27                7
     318       2126     9       19      8     20           27                7
     319        699    11       19      8     20           27                7
     320       1965    11       19      8     20           27                7
     321       1713    12       19      8     20           27                7
     322        507     9       19      8     20           27                7
     323        126    10       19      8     20           27                7
     324        623    11       19      8     20           27                7
     325       1791    11       19      8     20           27                7
     326        629    11       19      8     20           27                7
     327       1650    10       19      8     20           27                7
     328       1720    12       19      8     20           27                7
     329        343    10       19      8     20           27                7
     330       1475     9       19      8     20           27                7
     331        663    11       19      8     20           27                7
     332       1501     9       19      8     20           27                7
     333        593    10       19      8     20           27                7
     334       1710    11       19      8     20           27                7
     335       2087    11       19      8     20           27                7
     336       1136     8       19      8     20           27                7
     337       2080    10       19      8     20           27                7
     338        602    12       19      8     20           27                7
     339       2068    10       19      8     20           27                7
     340       2174     9       19      8     20           27                7
     341       1584    11       19      8     20           27                7
     342        512    11       19      8     20           27                7
     343        345    11       19      8     20           27                7
     344        657    10       19      8     20           27                7
     345        283    11       19      8     20           27                7
     346       2096    11       19      8     20           27                7
     347        885     9       19      8     20           27                7
     348       1620    10       19      8     20           27                7
     349       1776    10       19      8     20           27                7
     350        651    10       19      8     20           27                7
     351       1987     9       19      8     20           27                7
     352        837     9       19      8     20           27                7
     353        624    10       19      8     20           27                7
     354       1559    10       19      8     20           27                7
     355        839     9       19      8     20           27                7
     356       2078    12       19      8     20           27                7
     357        572     9       19      8     20           27                7
     358        993     9       28      7     29           35                6
     359        734     8       28      7     29           35                6
     360         34    10       28      7     29           35                6
     361       1002    10       28      7     29           35                6
     362        913    10       28      7     29           35                6
     363       1809    12       28      7     29           35                6
     364        464    11       28      7     29           35                6
     365         42     9       28      7     29           35                6
     366       2332    10       28      7     29           35                6
     367        948    10       28      7     29           35                6
     368        742    11       28      7     29           35                6
     369       1808    12       28      7     29           35                6
     370       1385    10       28      7     29           35                6
     371         27    10       28      7     29           35                6
     372       1825    11       28      7     29           35                6
     373       2287    10       28      7     29           35                6
     374        790    10       28      7     29           35                6
     375         10    10       28      7     29           35                6
     376        772     7       28      7     29           35                6
     377        859    10       28      7     29           35                6
     378        779     9       28      7     29           35                6
     379       2289     9       28      7     29           35                6
     380       2343     8       28      7     29           35                6
     381        794    12       28      7     29           35                6
     382        935     9       28      7     29           35                6
     383       2239    11       28      7     29           35                6
     384       1170     9       28      7     29           35                6
     385        974    11       28      7     29           35                6
     386       2291     9       28      7     29           35                6
     387       1700    11       28      7     29           35                6
     388        374    11       28      7     29           35                6
     389        247    10       28      7     29           35                6
     390       1284    11       28      7     29           35                6
     391         19    11       28      7     29           35                6
     392       1045    10       28      7     29           35                6
     393       1133     9       28      7     29           35                6
     394        239     8       28      7     29           35                6
     395       1244    11       28      7     29           35                6
     396       1163     9       28      7     29           35                6
     397        735     8       28      7     29           35                6
     398        954    10       28      7     29           35                6
     399       2134    10       28      7     29           35                6
     400       1252    13       28      7     29           35                6
     401        744    11       28      7     29           35                6
     402        219    10       28      7     29           35                6
     403       1149     8       28      7     29           35                6
     404        203     8       28      7     29           35                6
     405       1845    11       28      7     29           35                6
     406         52    10       28      7     29           35                6
     407       1032    10       28      7     29           35                6
     408       1316     9       28      7     29           35                6
     409         43     9       28      7     29           35                6
     410       2191    13       28      7     29           35                6
     411        902     9       28      7     29           35                6
     412       2163     9       28      7     29           35                6
     413       1187    10       28      7     29           35                6
     414       1037    10       28      7     29           35                6
     415       1177     8       28      7     29           35                6
     416        775     8       28      7     29           35                6
     417        991    10       28      7     29           35                6
     418        220    10       28      7     29           35                6
     419        738     9       28      7     29           35                6
     420        949    10       28      7     29           35                6
     421       1352    14       36      6     37           42                5
     422       1361    13       36      6     37           42                5
     423        300    13       36      6     37           42                5
     424        299    13       36      6     37           42                5
     425       1922    12       36      6     37           42                5
     426       1839    12       36      6     37           42                5
     427       1084    13       36      6     37           42                5
     428       1763    14       36      6     37           42                5
     429       1373    13       36      6     37           42                5
     430        541    13       36      6     37           42                5
     431       2255    13       36      6     37           42                5
     432        920    12       36      6     37           42                5
     433       1888    12       36      6     37           42                5
     434       1255    13       36      6     37           42                5
     435        468    13       36      6     37           42                5
     436         49    11       36      6     37           42                5
     437       1110    12       36      6     37           42                5
     438       1529    11       36      6     37           42                5
     439       1019    12       36      6     37           42                5
     440       2330    11       36      6     37           42                5
     441       1278    13       36      6     37           42                5
     442       1829    13       36      6     37           42                5
     443         71    13       36      6     37           42                5
     444         68    13       36      6     37           42                5
     445        246    11       36      6     37           42                5
     446        751    11       36      6     37           42                5
     447       1841    11       36      6     37           42                5
     448       1301    11       36      6     37           42                5
     449       1094    12       36      6     37           42                5
     450        390    15       36      6     37           42                5
     451        965    11       36      6     37           42                5
     452       1389    11       36      6     37           42                5
     453       1456    11       36      6     37           42                5
     454       1338     9       36      6     37           42                5
     455        473    12       36      6     37           42                5
     456       1219    14       36      6     37           42                5
     457       1644    12       36      6     37           42                5
     458        824    11       36      6     37           42                5
     459        418    15       36      6     37           42                5
     460       1521     9       36      6     37           42                5
     461       1756    14       36      6     37           42                5
     462       1758    13       36      6     37           42                5
     463        792    11       36      6     37           42                5
     464         14    12       36      6     37           42                5
     465        783     9       36      6     37           42                5
     466        877    10       36      6     37           42                5
     467       1722    12       36      6     37           42                5
     468       1333    10       36      6     37           42                5
     469        869    11       36      6     37           42                5
     470       1358    13       36      6     37           42                5
     471       1353    14       36      6     37           42                5
     472        206    10       36      6     37           42                5
     473        546    14       36      6     37           42                5
     474        301    12       36      6     37           42                5
     475        803    11       36      6     37           42                5
     476       1884    12       36      6     37           42                5
     477        709    13       36      6     37           42                5
     478       1271    13       36      6     37           42                5
     479       1683    12       36      6     37           42                5
     480       2353     9       36      6     37           42                5
     481        547    13       36      6     37           42                5
     482        923    11       36      6     37           42                5
     483       1208    13       36      6     37           42                5
     484       1697    11       36      6     37           42                5
     485       1896    11       36      6     37           42                5
     486       2313    12       36      6     37           42                5
     487       1172    10       36      6     37           42                5
     488       1618    14       36      6     37           42                5
     489        973    11       36      6     37           42                5
     490         72    13       36      6     37           42                5
     491        818    12       36      6     37           42                5
     492       1699    11       36      6     37           42                5
     493        380    13       36      6     37           42                5
     494       1190     9       36      6     37           42                5
     495       1311     9       36      6     37           42                5
     496        909    11       36      6     37           42                5
     497        167    12       36      6     37           42                5
     498       2248    12       36      6     37           42                5
     499        152    11       36      6     37           42                5
     500       2008    14       36      6     37           42                5
     501         96    10       36      6     37           42                5
     502        270    11       36      6     37           42                5
     503       1126    11       36      6     37           42                5
     504       1127    11       36      6     37           42                5
     505        564    14       36      6     37           42                5
     506        529    11       36      6     37           42                5
     507       2254    13       36      6     37           42                5
     508        294    10       36      6     37           42                5
     509         51    10       36      6     37           42                5
     510        173    11       36      6     37           42                5
     511        159    13       36      6     37           42                5
     512        178    12       36      6     37           42                5
     513        568    14       36      6     37           42                5
     514        550    11       36      6     37           42                5
     515         30    12       36      6     37           42                5
     516         32    11       36      6     37           42                5
     517        812    13       36      6     37           42                5
     518        952    11       36      6     37           42                5
     519        114    12       36      6     37           42                5
     520        490    12       36      6     37           42                5
     521       2158    10       36      6     37           42                5
     522       2303     9       36      6     37           42                5
     523       2053    11       36      6     37           42                5
     524       1786    12       36      6     37           42                5
     525        988    10       36      6     37           42                5
     526        527    12       36      6     37           42                5
     527       1229    14       36      6     37           42                5
     528       2120    11       36      6     37           42                5
     529       1762    14       36      6     37           42                5
     530       1890    11       36      6     37           42                5
     531        396    15       36      6     37           42                5
     532        763     9       36      6     37           42                5
     533       1020    11       36      6     37           42                5
     534       1438    11       36      6     37           42                5
     535        363    12       36      6     37           42                5
     536       2016    14       36      6     37           42                5
     537       2025    14       36      6     37           42                5
     538       1627    12       36      6     37           42                5
     539        229    10       36      6     37           42                5
     540       1491    14       36      6     37           42                5
     541       1487    14       36      6     37           42                5
     542       1118    11       36      6     37           42                5
     543       1101    11       36      6     37           42                5
     544       1378    12       36      6     37           42                5
     545       1018    12       36      6     37           42                5
     546       1947    12       36      6     37           42                5
     547        648    12       36      6     37           42                5
     548       1153    11       36      6     37           42                5
     549        619    12       36      6     37           42                5
     550        117    10       36      6     37           42                5
     551        216     9       36      6     37           42                5
     552       1836    11       36      6     37           42                5
     553       1379    12       36      6     37           42                5
     554        718    14       36      6     37           42                5
     555        637    12       36      6     37           42                5
     556        548    12       36      6     37           42                5
     557        545    14       36      6     37           42                5
     558       2222    16       36      6     37           42                5
     559       1046    10       36      6     37           42                5
     560         91    12       36      6     37           42                5
     561        557    12       36      6     37           42                5
     562       2042    12       36      6     37           42                5
     563       1600    13       36      6     37           42                5
     564        692    13       36      6     37           42                5
     565       1725    13       36      6     37           42                5
     566       1556    11       36      6     37           42                5
     567        446    13       36      6     37           42                5
     568        427    14       36      6     37           42                5
     569        561    13       36      6     37           42                5
     570        359    13       36      6     37           42                5
     571        349    11       36      6     37           42                5
     572       2189    14       36      6     37           42                5
     573       2358    10       36      6     37           42                5
     574       1231    15       36      6     37           42                5
     575       1225    14       36      6     37           42                5
     576        884    10       36      6     37           42                5
     577       1391    12       36      6     37           42                5
     578       1216    13       36      6     37           42                5
     579       2002    14       36      6     37           42                5
     580       2004    13       36      6     37           42                5
     581        906    11       36      6     37           42                5
     582       2157    10       36      6     37           42                5
     583       2200    12       36      6     37           42                5
     584        307    13       36      6     37           42                5
     585       2162    10       36      6     37           42                5
     586       2151     9       36      6     37           42                5
     587       2331    11       36      6     37           42                5
     588        391    15       36      6     37           42                5
     589        388    15       36      6     37           42                5
     590        770     9       36      6     37           42                5
     591       1819    11       36      6     37           42                5
     592       1114     9       36      6     37           42                5
     593       1057    11       36      6     37           42                5
     594       1066    11       36      6     37           42                5
     595       2219    15       36      6     37           42                5
     596        782     9       36      6     37           42                5
     597       1431    11       36      6     37           42                5
     598       1488    14       36      6     37           42                5
     599        967    11       36      6     37           42                5
     600       1220    12       36      6     37           42                5
     601       2320    12       36      6     37           42                5
     602       2323    12       36      6     37           42                5
     603        472    12       36      6     37           42                5
     604        466    12       36      6     37           42                5
     605        526    12       36      6     37           42                5
     606       1901    12       36      6     37           42                5
     607        987    11       36      6     37           42                5
     608        107    12       36      6     37           42                5
     609       1254    13       36      6     37           42                5
     610       1258    12       36      6     37           42                5
     611        224    12       36      6     37           42                5
     612       1847    11       36      6     37           42                5
     613        661    12       36      6     37           42                5
     614       2058    12       36      6     37           42                5
     615        448    11       36      6     37           42                5
     616       1532    12       36      6     37           42                5
     617       1658    12       36      6     37           42                5
     618       1668    12       36      6     37           42                5
     619       1827    12       36      6     37           42                5
     620       2185    14       36      6     37           42                5
     621       2190    14       36      6     37           42                5
     622       2003    14       36      6     37           42                5
     623       1473    11       36      6     37           42                5
     624       1474    10       36      6     37           42                5
     625         21    12       36      6     37           42                5
     626       1450    11       36      6     37           42                5
     627       1452    11       36      6     37           42                5
     628       1963    13       36      6     37           42                5
     629       1272    13       36      6     37           42                5
     630       2046    13       36      6     37           42                5
     631        932    12       36      6     37           42                5
     632        934    10       36      6     37           42                5
     633       1111    12       36      6     37           42                5
     634       1602    13       36      6     37           42                5
     635        360    13       36      6     37           42                5
     636        747    12       36      6     37           42                5
     637        741    11       36      6     37           42                5
     638       1928    12       36      6     37           42                5
     639       2035    13       36      6     37           42                5
     640       2275    11       36      6     37           42                5
     641       2261    12       36      6     37           42                5
     642       1168    10       36      6     37           42                5
     643        254    10       36      6     37           42                5
     644        332    10       36      6     37           42                5
     645       1643    12       36      6     37           42                5
     646       2019    14       36      6     37           42                5
     647         38    12       36      6     37           42                5
     648       1752    13       36      6     37           42                5
     649        642    11       36      6     37           42                5
     650        716    13       36      6     37           42                5
     651       2184    14       36      6     37           42                5
     652       2198    12       36      6     37           42                5
     653       2236    12       36      6     37           42                5
     654       2133    11       36      6     37           42                5
     655        945     9       36      6     37           42                5
     656        801    12       36      6     37           42                5
     657        817    12       36      6     37           42                5
     658       2350    11       36      6     37           42                5
     659       2345     9       36      6     37           42                5
     660        665    11       36      6     37           42                5
     661        666    11       36      6     37           42                5
     662       1665    14       36      6     37           42                5
     663       1678    14       36      6     37           42                5
     664       2170    11       36      6     37           42                5
     665       2196    13       36      6     37           42                5
     666       2197    13       36      6     37           42                5
     667       1123    10       36      6     37           42                5
     668        443    12       36      6     37           42                5
     669        420    15       36      6     37           42                5
     670       1417     8       36      6     37           42                5
     671       1419     8       36      6     37           42                5
     672       1435    13       36      6     37           42                5
     673       1513    11       36      6     37           42                5
     674       1885    12       36      6     37           42                5
     675        868    12       36      6     37           42                5
     676       1371    12       36      6     37           42                5
     677       1615    13       36      6     37           42                5
     678         15    12       36      6     37           42                5
     679         74    13       36      6     37           42                5
     680        551    11       36      6     37           42                5
     681       1063    11       43      6     44           49                5
     682        746    12       43      6     44           49                5
     683        990    10       43      6     44           49                5
     684        432    15       43      6     44           49                5
     685       1160    10       43      6     44           49                5
     686        308    12       43      6     44           49                5
     687       1186    10       43      6     44           49                5
     688       1981    13       43      6     44           49                5
     689        622    13       43      6     44           49                5
     690       1751    13       43      6     44           49                5
     691       1204    13       43      6     44           49                5
     692       1199    13       43      6     44           49                5
     693       1632    12       43      6     44           49                5
     694        921    11       43      6     44           49                5
     695       1014    12       43      6     44           49                5
     696       2324    12       43      6     44           49                5
     697        273    12       43      6     44           49                5
     698       1909    10       43      6     44           49                5
     699       2266    12       43      6     44           49                5
     700       1852    12       43      6     44           49                5
     701       1528    12       43      6     44           49                5
     702        802    12       43      6     44           49                5
     703        179    12       43      6     44           49                5
     704        481    12       43      6     44           49                5
     705        485    13       43      6     44           49                5
     706        486    13       43      6     44           49                5
     707         23    13       43      6     44           49                5
     708       1818    11       43      6     44           49                5
     709        850    12       43      6     44           49                5
     710        905    11       43      6     44           49                5
     711        387    15       43      6     44           49                5
     712        132    11       43      6     44           49                5
     713       1012    11       43      6     44           49                5
     714       1337    10       43      6     44           49                5
     715        321    13       43      6     44           49                5
     716        361    12       43      6     44           49                5
     717        329    10       43      6     44           49                5
     718       2048    14       43      6     44           49                5
     719       1606    12       43      6     44           49                5
     720        823    11       43      6     44           49                5
     721        395    15       43      6     44           49                5
     722       1093    13       43      6     44           49                5
     723        147    13       43      6     44           49                5
     724        876    10       43      6     44           49                5
     725       1460    10       43      6     44           49                5
     726       1545    10       43      6     44           49                5
     727        129    11       43      6     44           49                5
     728       1875    11       43      6     44           49                5
     729        867    12       43      6     44           49                5
     730        156    13       43      6     44           49                5
     731        211    10       43      6     44           49                5
     732        212    10       43      6     44           49                5
     733       1233    13       43      6     44           49                5
     734       1921    12       43      6     44           49                5
     735       1878    11       43      6     44           49                5
     736       1453    11       43      6     44           49                5
     737       1681    14       43      6     44           49                5
     738        556    12       43      6     44           49                5
     739        933    11       43      6     44           49                5
     740       1929    12       43      6     44           49                5
     741       1737    13       43      6     44           49                5
     742       1897    11       43      6     44           49                5
     743       2229    14       43      6     44           49                5
     744       1116    10       43      6     44           49                5
     745        647    12       43      6     44           49                5
     746        168    12       43      6     44           49                5
     747       1933    12       43      6     44           49                5
     748       1238    12       43      6     44           49                5
     749       1964    13       43      6     44           49                5
     750         75    13       43      6     44           49                5
     751       2257    13       43      6     44           49                5
     752        532    12       43      6     44           49                5
     753         67    13       43      6     44           49                5
     754         65    12       43      6     44           49                5
     755        636    12       43      6     44           49                5
     756       2224    15       43      6     44           49                5
     757       2041    13       43      6     44           49                5
     758       1743    13       43      6     44           49                5
     759        693    13       43      6     44           49                5
     760       1173    10       43      6     44           49                5
     761       1617    14       43      6     44           49                5
     762       1583    12       43      6     44           49                5
     763       1058    11       43      6     44           49                5
     764       1062    12       43      6     44           49                5
     765       1061    12       43      6     44           49                5
     766       2026    14       43      6     44           49                5
     767       1085    13       43      6     44           49                5
     768       1079    12       43      6     44           49                5
     769        120    11       43      6     44           49                5
     770        272    12       43      6     44           49                5
     771        330    10       43      6     44           49                5
     772       2022    14       43      6     44           49                5
     773        771     9       43      6     44           49                5
     774        352    12       43      6     44           49                5
     775       1251    13       43      6     44           49                5
     776       1257    12       43      6     44           49                5
     777       1167    11       43      6     44           49                5
     778        480    12       43      6     44           49                5
     779        483    12       43      6     44           49                5
     780       2356     9       43      6     44           49                5
     781       1232    15       43      6     44           49                5
     782       1226    13       43      6     44           49                5
     783        590    14       43      6     44           49                5
     784       2132    11       43      6     44           49                5
     785        752    11       43      6     44           49                5
     786        753    10       43      6     44           49                5
     787        755    10       43      6     44           49                5
     788       2277    11       43      6     44           49                5
     789        673    13       43      6     44           49                5
     790        383    14       43      6     44           49                5
     791        382    14       43      6     44           49                5
     792        489    12       43      6     44           49                5
     793       1656    12       43      6     44           49                5
     794       1831    10       43      6     44           49                5
     795       2032    13       43      6     44           49                5
     796       2031    13       43      6     44           49                5
     797        678    10       43      6     44           49                5
     798       1692    11       43      6     44           49                5
     799       2123    12       43      6     44           49                5
     800        585    13       43      6     44           49                5
     801       1760    13       43      6     44           49                5
     802       1892    12       43      6     44           49                5
     803        767    11       43      6     44           49                5
     804       2015    14       43      6     44           49                5
     805       2216    14       43      6     44           49                5
     806       1119    11       43      6     44           49                5
     807       1332    10       43      6     44           49                5
     808       1382    13       43      6     44           49                5
     809       1008    12       43      6     44           49                5
     810       1009    12       43      6     44           49                5
     811       1858    10       43      6     44           49                5
     812        140    12       43      6     44           49                5
     813        141    12       43      6     44           49                5
     814        145    13       43      6     44           49                5
     815        144    13       43      6     44           49                5
     816        449    11       43      6     44           49                5
     817        645    11       43      6     44           49                5
     818       1690    10       43      6     44           49                5
     819       2309    10       43      6     44           49                5
     820       2314    12       43      6     44           49                5
     821        164    12       43      6     44           49                5
     822        165    12       43      6     44           49                5
     823        621    13       43      6     44           49                5
     824        119    11       43      6     44           49                5
     825       1840    12       43      6     44           49                5
     826       1949    11       43      6     44           49                5
     827       1365    13       43      6     44           49                5
     828        703    12       43      6     44           49                5
     829       1516    12       43      6     44           49                5
     830       1666    14       43      6     44           49                5
     831        643    11       43      6     44           49                5
     832       2023    14       43      6     44           49                5
     833       2044    12       43      6     44           49                5
     834        852    11       43      6     44           49                5
     835        851    12       43      6     44           49                5
     836       2006    13       43      6     44           49                5
     837       2010    15       43      6     44           49                5
     838        899    10       43      6     44           49                5
     839       1108    11       43      6     44           49                5
     840         89    11       43      6     44           49                5
     841       1034    11       43      6     44           49                5
     842        565    14       43      6     44           49                5
     843       2040    13       43      6     44           49                5
     844       1595    10       43      6     44           49                5
     845        690    13       43      6     44           49                5
     846       1679    14       43      6     44           49                5
     847       1319    10       43      6     44           49                5
     848        353    10       43      6     44           49                5
     849        871    11       43      6     44           49                5
     850       1903    12       43      6     44           49                5
     851       1243    13       43      6     44           49                5
     852       1613    13       43      6     44           49                5
     853       1205    13       43      6     44           49                5
     854        908    11       43      6     44           49                5
     855       2150     9       43      6     44           49                5
     856       1467    10       43      6     44           49                5
     857       1449    11       43      6     44           49                5
     858       1189     9       43      6     44           49                5
     859       2280    10       43      6     44           49                5
     860       2281    10       43      6     44           49                5
     861       1441    13       43      6     44           49                5
     862       1433    12       43      6     44           49                5
     863       1861    11       43      6     44           49                5
     864       1863    12       43      6     44           49                5
     865        393    14       43      6     44           49                5
     866       1582    12       43      6     44           49                5
     867        540    13       43      6     44           49                5
     868        155    13       43      6     44           49                5
     869       1348    13       43      6     44           49                5
     870       1349    13       43      6     44           49                5
     871       1053    10       43      6     44           49                5
     872       1050     9       43      6     44           49                5
     873       1442    13       43      6     44           49                5
     874        979    11       43      6     44           49                5
     875       2117    11       43      6     44           49                5
     876        265    12       43      6     44           49                5
     877       2325    11       43      6     44           49                5
     878        469    13       43      6     44           49                5
     879        713    15       43      6     44           49                5
     880        675    12       43      6     44           49                5
     881       1904    12       43      6     44           49                5
     882        113    13       43      6     44           49                5
     883       1851    13       43      6     44           49                5
     884        351    12       43      6     44           49                5
     885       1425    10       43      6     44           49                5
     886       2265    12       43      6     44           49                5
     887       2268    12       43      6     44           49                5
     888       2269    12       43      6     44           49                5
     889       1659    12       43      6     44           49                5
     890        411    13       43      6     44           49                5
     891         48    11       43      6     44           49                5
     892        613    12       43      6     44           49                5
     893       1506    11       43      6     44           49                5
     894       1673    12       43      6     44           49                5
     895       1630    13       43      6     44           49                5
     896        364    12       43      6     44           49                5
     897       1328    11       43      6     44           49                5
     898       1394    11       43      6     44           49                5
     899       2034    13       43      6     44           49                5
     900       2168    10       43      6     44           49                5
     901       2288    10       43      6     44           49                5
     902       1574    13       43      6     44           49                5
     903        492    12       43      6     44           49                5
     904        493    12       43      6     44           49                5
     905       1314    10       43      6     44           49                5
     906        268    13       43      6     44           49                5
     907       1783    11       43      6     44           49                5
     908       1785    12       43      6     44           49                5
     909        323    12       43      6     44           49                5
     910        318    12       43      6     44           49                5
     911       1128    10       43      6     44           49                5
     912       1097    13       43      6     44           49                5
     913       1098    13       43      6     44           49                5
     914        669    10       43      6     44           49                5
     915        100    10       43      6     44           49                5
     916       1599    13       43      6     44           49                5
     917       1605    12       43      6     44           49                5
     918       1742    14       43      6     44           49                5
     919       1279    13       43      6     44           49                5
     920       1969    12       43      6     44           49                5
     921       1015    12       43      6     44           49                5
     922       2172    12       43      6     44           49                5
     923       2231    14       43      6     44           49                5
     924       2234    15       43      6     44           49                5
     925       2237    12       43      6     44           49                5
     926        440    12       43      6     44           49                5
     927       1427    11       43      6     44           49                5
     928       1555    11       43      6     44           49                5
     929        591    13       43      6     44           49                5
     930       1844    11       50      5     51           55                4
     931       1183    11       50      5     51           55                4
     932        612    12       50      5     51           55                4
     933         31    12       50      5     51           55                4
     934       1006    12       50      5     51           55                4
     935       1154    11       50      5     51           55                4
     936        898    10       50      5     51           55                4
     937       1640    12       50      5     51           55                4
     938        253    11       50      5     51           55                4
     939        105    11       50      5     51           55                4
     940        194    12       50      5     51           55                4
     941       2347    10       50      5     51           55                4
     942        931    12       50      5     51           55                4
     943       2319    12       50      5     51           55                4
     944       2249    12       50      5     51           55                4
     945        133    11       50      5     51           55                4
     946        757    11       50      5     51           55                4
     947         39    12       50      5     51           55                4
     948        943    10       50      5     51           55                4
     949       1893    12       50      5     51           55                4
     950       1384    12       50      5     51           55                4
     951       1948    12       50      5     51           55                4
     952         24    13       50      5     51           55                4
     953       1099    12       50      5     51           55                4
     954       1458    12       50      5     51           55                4
     955       1667    13       50      5     51           55                4
     956       1569    11       50      5     51           55                4
     957       1329    11       50      5     51           55                4
     958       1354    13       50      5     51           55                4
     959       2056    13       50      5     51           55                4
     960       1218    14       50      5     51           55                4
     961        808    13       50      5     51           55                4
     962        412    13       50      5     51           55                4
     963       1687     9       50      5     51           55                4
     964       1103    12       50      5     51           55                4
     965       1104    12       50      5     51           55                4
     966         12    11       50      5     51           55                4
     967       1850    13       50      5     51           55                4
     968         92    12       50      5     51           55                4
     969       1724    13       50      5     51           55                4
     970       1360    13       50      5     51           55                4
     971       1490    14       50      5     51           55                4
     972       1876    11       50      5     51           55                4
     973        765    10       50      5     51           55                4
     974       1052    10       50      5     51           55                4
     975        780     9       50      5     51           55                4
     976       1357    13       50      5     51           55                4
     977       1864    12       50      5     51           55                4
     978       1919    11       50      5     51           55                4
     979       1201    14       50      5     51           55                4
     980       1879    11       50      5     51           55                4
     981       1571    12       50      5     51           55                4
     982       1541    12       50      5     51           55                4
     983        560    13       50      5     51           55                4
     984       1674    12       50      5     51           55                4
     985       1682    14       50      5     51           55                4
     986        811    13       50      5     51           55                4
     987        324    12       50      5     51           55                4
     988        924    11       50      5     51           55                4
     989        706    13       50      5     51           55                4
     990        689    13       50      5     51           55                4
     991       1211    13       50      5     51           55                4
     992       1212    13       50      5     51           55                4
     993        293    11       50      5     51           55                4
     994        292    11       50      5     51           55                4
     995        158    13       50      5     51           55                4
     996       1155    10       50      5     51           55                4
     997       1934    11       50      5     51           55                4
     998       1241    14       50      5     51           55                4
     999        305    14       50      5     51           55                4
    1000        969    12       50      5     51           55                4
    1001        434    14       50      5     51           55                4
    1002       2258    13       50      5     51           55                4
    1003       2260    12       50      5     51           55                4
    1004        820    12       50      5     51           55                4
    1005       1040    12       50      5     51           55                4
    1006       1005    12       50      5     51           55                4
    1007       1368    13       50      5     51           55                4
    1008       1369    13       50      5     51           55                4
    1009       1984    14       50      5     51           55                4
    1010        251    12       50      5     51           55                4
    1011       1318    10       50      5     51           55                4
    1012       1445    13       50      5     51           55                4
    1013       1436    13       50      5     51           55                4
    1014       1078    12       50      5     51           55                4
    1015        441    12       50      5     51           55                4
    1016         99    10       50      5     51           55                4
    1017        245    11       50      5     51           55                4
    1018        714    14       50      5     51           55                4
    1019        705    13       50      5     51           55                4
    1020        882    11       50      5     51           55                4
    1021         46    10       50      5     51           55                4
    1022        430    16       50      5     51           55                4
    1023       2250    11       50      5     51           55                4
    1024        112    13       50      5     51           55                4
    1025        809    13       50      5     51           55                4
    1026        944    10       50      5     51           55                4
    1027        953    11       50      5     51           55                4
    1028       2050    15       50      5     51           55                4
    1029        758    11       50      5     51           55                4
    1030       2278    11       50      5     51           55                4
    1031        108    12       50      5     51           55                4
    1032       1269    12       50      5     51           55                4
    1033       1655    12       50      5     51           55                4
    1034       2317    11       50      5     51           55                4
    1035       1603    13       50      5     51           55                4
    1036       1266    12       50      5     51           55                4
    1037       1686     9       50      5     51           55                4
    1038        986    12       50      5     51           55                4
    1039       1693    11       50      5     51           55                4
    1040        586    13       50      5     51           55                4
    1041       1738    13       50      5     51           55                4
    1042       1757    14       50      5     51           55                4
    1043       1330    10       50      5     51           55                4
    1044        424    14       50      5     51           55                4
    1045       1067    11       50      5     51           55                4
    1046       2215    15       50      5     51           55                4
    1047       1182    11       50      5     51           55                4
    1048       1184    10       50      5     51           55                4
    1049        964    11       50      5     51           55                4
    1050       1978    13       50      5     51           55                4
    1051       1979    13       50      5     51           55                4
    1052       2233    15       50      5     51           55                4
    1053       2228    14       50      5     51           55                4
    1054        228    11       50      5     51           55                4
    1055        226    13       50      5     51           55                4
    1056       1383    13       50      5     51           55                4
    1057       2108    10       50      5     51           55                4
    1058       1857    10       50      5     51           55                4
    1059       1159    11       50      5     51           55                4
    1060       1158    11       50      5     51           55                4
    1061        215     9       50      5     51           55                4
    1062       1835    11       50      5     51           55                4
    1063       1867    11       50      5     51           55                4
    1064       1866    11       50      5     51           55                4
    1065       1366    13       50      5     51           55                4
    1066        421    15       50      5     51           55                4
    1067        417    15       50      5     51           55                4
    1068        524    11       50      5     51           55                4
    1069        531    12       50      5     51           55                4
    1070        208    11       50      5     51           55                4
    1071        209    11       50      5     51           55                4
    1072        193    12       50      5     51           55                4
    1073       2225    15       50      5     51           55                4
    1074       1459    12       50      5     51           55                4
    1075        821    12       50      5     51           55                4
    1076        919    13       50      5     51           55                4
    1077        918    13       50      5     51           55                4
    1078        896     9       50      5     51           55                4
    1079       1041    12       50      5     51           55                4
    1080       1035    11       50      5     51           55                4
    1081        721    15       50      5     51           55                4
    1082        720    15       50      5     51           55                4
    1083        567    14       50      5     51           55                4
    1084       1932    12       50      5     51           55                4
    1085       1543    12       50      5     51           55                4
    1086       1544    12       50      5     51           55                4
    1087       1527    12       50      5     51           55                4
    1088       1641    12       50      5     51           55                4
    1089        435    14       50      5     51           55                4
    1090        674    13       50      5     51           55                4
    1091        872    11       50      5     51           55                4
    1092       1926    11       50      5     51           55                4
    1093       2359    10       50      5     51           55                4
    1094       1224    14       50      5     51           55                4
    1095       1242    14       50      5     51           55                4
    1096       1696    11       50      5     51           55                4
    1097       1392    12       50      5     51           55                4
    1098       1625    13       50      5     51           55                4
    1099       1209    13       50      5     51           55                4
    1100       2155     9       50      5     51           55                4
    1101       2186    13       50      5     51           55                4
    1102        174    11       50      5     51           55                4
    1103        306    14       50      5     51           55                4
    1104       2161    10       50      5     51           55                4
    1105       1472    11       50      5     51           55                4
    1106        538    12       50      5     51           55                4
    1107        768    11       50      5     51           55                4
    1108       1821    11       50      5     51           55                4
    1109        149    14       50      5     51           55                4
    1110        150    14       50      5     51           55                4
    1111       1068    10       50      5     51           55                4
    1112       1465    11       50      5     51           55                4
    1113       1466    11       50      5     51           55                4
    1114       1176     8       50      5     51           55                4
    1115       2214    15       50      5     51           55                4
    1116        776     8       50      5     51           55                4
    1117        970    12       50      5     51           55                4
    1118        978    12       50      5     51           55                4
    1119        977    12       50      5     51           55                4
    1120       2118    11       50      5     51           55                4
    1121        252    12       50      5     51           55                4
    1122       1082    12       50      5     51           55                4
    1123        712    15       50      5     51           55                4
    1124       1276    12       50      5     51           55                4
    1125       1712    12       50      5     51           55                4
    1126       1900    12       50      5     51           55                4
    1127        985    12       50      5     51           55                4
    1128        227    13       50      5     51           55                4
    1129       2057    13       50      5     51           55                4
    1130       1534    13       50      5     51           55                4
    1131       1535    13       50      5     51           55                4
    1132        333    10       50      5     51           55                4
    1133       1822    11       50      5     51           55                4
    1134       1830    13       50      5     51           55                4
    1135       2018    14       50      5     51           55                4
    1136        409    12       50      5     51           55                4
    1137        662    12       50      5     51           55                4
    1138        589    14       50      5     51           55                4
    1139       2051    15       50      5     51           55                4
    1140       1631    13       50      5     51           55                4
    1141       1336    10       50      5     51           55                4
    1142       2011    15       50      5     51           55                4
    1143       2274    11       50      5     51           55                4
    1144       1573    13       50      5     51           55                4
    1145       1166    11       50      5     51           55                4
    1146       1313    10       50      5     51           55                4
    1147       1122    10       50      5     51           55                4
    1148        346    11       50      5     51           55                4
    1149        267    13       50      5     51           55                4
    1150        320    13       50      5     51           55                4
    1151       1092    13       50      5     51           55                4
    1152       1202    14       50      5     51           55                4
    1153        883    11       50      5     51           55                4
    1154         36    11       50      5     51           55                4
    1155       1741    14       50      5     51           55                4
    1156       1267    12       50      5     51           55                4
    1157       1968    12       50      5     51           55                4
    1158       2201    12       50      5     51           55                4
    1159       2122    12       50      5     51           55                4
    1160       2311    11       50      5     51           55                4
    1161       2354     9       50      5     51           55                4
    1162       2349    11       50      5     51           55                4
    1163       1983    14       50      5     51           55                4
    1164       1042    11       50      5     51           55                4
    1165       2173    12       50      5     51           55                4
    1166       2221    16       50      5     51           55                4
    1167        445    13       50      5     51           55                4
    1168        431    16       50      5     51           55                4
    1169        423    14       50      5     51           55                4
    1170       1416     8       50      5     51           55                4
    1171       1420     8       50      5     51           55                4
    1172       1428    11       50      5     51           55                4
    1173       1444    13       50      5     51           55                4
    1174       1540    12       50      5     51           55                4
    1175       1515    12       50      5     51           55                4
    1176       1887    12       50      5     51           55                4
    1177        797    13       50      5     51           55                4
    1178        796    13       50      5     51           55                4
    1179       1374    13       50      5     51           55                4
    1180       1626    13       50      5     51           55                4
```

</details>

<details><summary>Tree_Yoshino_Cherry_01_B.atree - 787 instances</summary>

```
instance owner_node depth mesh_rep levels LOD0 last coarsest_value_rule
       0       1432     5        0      9      1            9                7
       1        617     8       10      8     11           18                7
       2        155     6       10      8     11           18                7
       3       1111     7       10      8     11           18                7
       4        449     9       10      8     11           18                7
       5       1572     7       10      8     11           18                7
       6       1162     9       10      8     11           18                7
       7       1342     8       10      8     11           18                7
       8       1346     9       10      8     11           18                7
       9        699    10       10      8     11           18                7
      10         64     8       10      8     11           18                7
      11       1277     8       10      8     11           18                7
      12        919     9       10      8     11           18                7
      13       1515     6       10      8     11           18                7
      14        298     6       10      8     11           18                7
      15        447    11       10      8     11           18                7
      16        920     8       10      8     11           18                7
      17       1522     8       10      8     11           18                7
      18       1502     7       10      8     11           18                7
      19       1568     7       10      8     11           18                7
      20       1125    10       10      8     11           18                7
      21        692    11       10      8     11           18                7
      22        977     9       10      8     11           18                7
      23       1468     8       10      8     11           18                7
      24       1444     7       10      8     11           18                7
      25        152     7       10      8     11           18                7
      26       1159     8       10      8     11           18                7
      27        324     7       10      8     11           18                7
      28        923     9       10      8     11           18                7
      29       1039     9       10      8     11           18                7
      30        287    11       10      8     11           18                7
      31        259    11       10      8     11           18                7
      32       1464     8       10      8     11           18                7
      33        340     7       10      8     11           18                7
      34       1536     8       10      8     11           18                7
      35        399     8       10      8     11           18                7
      36         97     9       10      8     11           18                7
      37       1392    10       10      8     11           18                7
      38          6     6       10      8     11           18                7
      39        150     9       10      8     11           18                7
      40        986     7       10      8     11           18                7
      41       1140    11       10      8     11           18                7
      42         61     6       10      8     11           18                7
      43        985     9       10      8     11           18                7
      44       1463     8       10      8     11           18                7
      45       1441     7       10      8     11           18                7
      46         47     7       10      8     11           18                7
      47       1470     8       10      8     11           18                7
      48         76     7       10      8     11           18                7
      49        992     8       10      8     11           18                7
      50        327     7       10      8     11           18                7
      51       1569     7       10      8     11           18                7
      52        291     8       10      8     11           18                7
      53        609     7       10      8     11           18                7
      54        521     6       10      8     11           18                7
      55        572     5       10      8     11           18                7
      56        154     6       10      8     11           18                7
      57       1467     8       10      8     11           18                7
      58        520     6       10      8     11           18                7
      59        723    11       19      8     20           27                7
      60       1262    10       19      8     20           27                7
      61        620    10       19      8     20           27                7
      62        724    11       19      8     20           27                7
      63       1281    10       19      8     20           27                7
      64       1376    10       19      8     20           27                7
      65       1324    11       19      8     20           27                7
      66       1347     9       19      8     20           27                7
      67        434    11       19      8     20           27                7
      68        981     9       19      8     20           27                7
      69        930    10       19      8     20           27                7
      70        264    11       19      8     20           27                7
      71       1137    11       19      8     20           27                7
      72        448    10       19      8     20           27                7
      73       1283    10       19      8     20           27                7
      74       1108     9       19      8     20           27                7
      75        108     7       19      8     20           27                7
      76        736     8       19      8     20           27                7
      77       1388     9       19      8     20           27                7
      78        308     8       19      8     20           27                7
      79       1314     9       19      8     20           27                7
      80        756     7       19      8     20           27                7
      81       1280    10       19      8     20           27                7
      82        704    10       19      8     20           27                7
      83       1128    10       19      8     20           27                7
      84        296     8       19      8     20           27                7
      85        415    12       19      8     20           27                7
      86        432    10       19      8     20           27                7
      87        366    10       19      8     20           27                7
      88        622     9       19      8     20           27                7
      89       1471     8       19      8     20           27                7
      90        222    10       19      8     20           27                7
      91        753     9       19      8     20           27                7
      92        721    10       19      8     20           27                7
      93        740    10       19      8     20           27                7
      94        931    10       19      8     20           27                7
      95       1268    10       19      8     20           27                7
      96       1142    10       19      8     20           27                7
      97        284    10       19      8     20           27                7
      98       1387    10       19      8     20           27                7
      99        693    11       19      8     20           27                7
     100        861    12       19      8     20           27                7
     101       1381    11       19      8     20           27                7
     102       1124    11       19      8     20           27                7
     103       1273    10       19      8     20           27                7
     104         81     8       19      8     20           27                7
     105        219    10       19      8     20           27                7
     106        814    10       19      8     20           27                7
     107        297     8       19      8     20           27                7
     108        681    10       19      8     20           27                7
     109       1050     9       19      8     20           27                7
     110        346     8       19      8     20           27                7
     111        732     8       19      8     20           27                7
     112        261    10       19      8     20           27                7
     113        698    10       19      8     20           27                7
     114       1390     9       19      8     20           27                7
     115       1341     9       19      8     20           27                7
     116       1042    10       19      8     20           27                7
     117        859    12       19      8     20           27                7
     118        954     8       19      8     20           27                7
     119        726     9       19      8     20           27                7
     120         58     7       19      8     20           27                7
     121       1375    10       19      8     20           27                7
     122       1521     8       19      8     20           27                7
     123       1161     9       19      8     20           27                7
     124       1340     9       19      8     20           27                7
     125        796    10       19      8     20           27                7
     126       1440     8       19      8     20           27                7
     127        293     9       19      8     20           27                7
     128        984     9       19      8     20           27                7
     129        905    10       19      8     20           27                7
     130        695    11       19      8     20           27                7
     131        436     9       19      8     20           27                7
     132        786    11       19      8     20           27                7
     133        621    10       19      8     20           27                7
     134        727     9       19      8     20           27                7
     135        228     9       19      8     20           27                7
     136        304     7       19      8     20           27                7
     137       1139    11       19      8     20           27                7
     138        982     9       19      8     20           27                7
     139        185     9       19      8     20           27                7
     140         80     8       19      8     20           27                7
     141       1263     9       19      8     20           27                7
     142        341     7       19      8     20           27                7
     143        924     9       19      8     20           27                7
     144       1393    10       19      8     20           27                7
     145        730     9       19      8     20           27                7
     146        263    11       19      8     20           27                7
     147       1275     8       19      8     20           27                7
     148        461     9       19      8     20           27                7
     149         57     8       19      8     20           27                7
     150        928    10       19      8     20           27                7
     151       1284    10       19      8     20           27                7
     152        696    11       19      8     20           27                7
     153        731     9       19      8     20           27                7
     154       1109     9       19      8     20           27                7
     155       1571     7       19      8     20           27                7
     156        918     9       19      8     20           27                7
     157        757     7       19      8     20           27                7
     158       1274    10       19      8     20           27                7
     159       1373    10       19      8     20           27                7
     160       1110     8       19      8     20           27                7
     161        472     8       19      8     20           27                7
     162        446    12       19      8     20           27                7
     163       1361    12       19      8     20           27                7
     164        403    10       19      8     20           27                7
     165        754     8       19      8     20           27                7
     166        738     9       19      8     20           27                7
     167         51     9       19      8     20           27                7
     168        109     7       19      8     20           27                7
     169        674    12       19      8     20           27                7
     170        305     7       19      8     20           27                7
     171       1127    10       19      8     20           27                7
     172        927    10       19      8     20           27                7
     173        144    10       28      7     29           35                6
     174        712    13       36      6     37           42                5
     175        151     8       36      6     37           42                5
     176        853    13       36      6     37           42                5
     177        976    11       36      6     37           42                5
     178       1254    12       36      6     37           42                5
     179       1309    11       36      6     37           42                5
     180        902    14       36      6     37           42                5
     181       1307    10       36      6     37           42                5
     182        103    13       36      6     37           42                5
     183       1333    13       36      6     37           42                5
     184        314    12       36      6     37           42                5
     185         26    12       36      6     37           42                5
     186       1175    12       36      6     37           42                5
     187       1171    11       36      6     37           42                5
     188        945    10       36      6     37           42                5
     189        959    12       36      6     37           42                5
     190       1088    12       36      6     37           42                5
     191       1078    11       36      6     37           42                5
     192       1271    11       36      6     37           42                5
     193        913    13       36      6     37           42                5
     194        914    11       36      6     37           42                5
     195        708    13       36      6     37           42                5
     196       1122    13       36      6     37           42                5
     197       1182    11       36      6     37           42                5
     198        425    14       36      6     37           42                5
     199        414    12       36      6     37           42                5
     200        427    13       36      6     37           42                5
     201       1484     9       36      6     37           42                5
     202        361    13       36      6     37           42                5
     203        666    14       36      6     37           42                5
     204        678    14       36      6     37           42                5
     205       1439     9       36      6     37           42                5
     206       1543    11       36      6     37           42                5
     207        125     9       36      6     37           42                5
     208        126     9       36      6     37           42                5
     209        973    13       36      6     37           42                5
     210        952    11       36      6     37           42                5
     211       1070     9       36      6     37           42                5
     212        247    14       36      6     37           42                5
     213        258    15       36      6     37           42                5
     214       1006    12       36      6     37           42                5
     215       1558    11       36      6     37           42                5
     216       1561    11       36      6     37           42                5
     217       1562    11       36      6     37           42                5
     218        136     9       36      6     37           42                5
     219       1232    12       36      6     37           42                5
     220       1216    14       36      6     37           42                5
     221        630    13       36      6     37           42                5
     222        888    15       36      6     37           42                5
     223        898    14       36      6     37           42                5
     224        174    12       36      6     37           42                5
     225        175    11       36      6     37           42                5
     226        393    12       36      6     37           42                5
     227        391    12       36      6     37           42                5
     228        684    12       36      6     37           42                5
     229        679    13       36      6     37           42                5
     230       1427     9       36      6     37           42                5
     231       1458     9       36      6     37           42                5
     232       1372    12       36      6     37           42                5
     233       1244    13       36      6     37           42                5
     234       1000    12       36      6     37           42                5
     235       1548    11       36      6     37           42                5
     236        948    11       36      6     37           42                5
     237        337     9       36      6     37           42                5
     238        368    11       36      6     37           42                5
     239        709    13       36      6     37           42                5
     240       1532    10       36      6     37           42                5
     241       1534    11       36      6     37           42                5
     242         21    10       36      6     37           42                5
     243       1304    12       36      6     37           42                5
     244        482    10       36      6     37           42                5
     245       1154    13       36      6     37           42                5
     246       1157    13       36      6     37           42                5
     247         85    10       36      6     37           42                5
     248       1291    11       36      6     37           42                5
     249        780    12       36      6     37           42                5
     250       1409    10       36      6     37           42                5
     251        192    10       36      6     37           42                5
     252        194    10       36      6     37           42                5
     253        294     9       36      6     37           42                5
     254       1500    11       36      6     37           42                5
     255        941    10       36      6     37           42                5
     256        794    11       36      6     37           42                5
     257        895    14       36      6     37           42                5
     258        242    12       36      6     37           42                5
     259        467    12       36      6     37           42                5
     260       1238    12       36      6     37           42                5
     261       1236    13       36      6     37           42                5
     262       1491    10       36      6     37           42                5
     263       1499    11       36      6     37           42                5
     264       1068    10       36      6     37           42                5
     265       1010    11       36      6     37           42                5
     266       1014    13       36      6     37           42                5
     267        629    13       36      6     37           42                5
     268        649    13       36      6     37           42                5
     269        233    11       36      6     37           42                5
     270        236    13       36      6     37           42                5
     271        226    12       36      6     37           42                5
     272        227    11       36      6     37           42                5
     273        332    10       36      6     37           42                5
     274        330     9       36      6     37           42                5
     275       1423     8       36      6     37           42                5
     276         36    11       36      6     37           42                5
     277         68    10       36      6     37           42                5
     278         74    11       36      6     37           42                5
     279       1069    10       36      6     37           42                5
     280       1153    13       36      6     37           42                5
     281        822    13       36      6     37           42                5
     282        841    13       36      6     37           42                5
     283        169    11       36      6     37           42                5
     284        214    12       36      6     37           42                5
     285         91    11       36      6     37           42                5
     286         94    12       36      6     37           42                5
     287         95    10       36      6     37           42                5
     288        741    10       36      6     37           42                5
     289        338     9       36      6     37           42                5
     290        897    14       36      6     37           42                5
     291        889    15       36      6     37           42                5
     292        908    12       36      6     37           42                5
     293       1539     9       36      6     37           42                5
     294       1098    10       36      6     37           42                5
     295       1295    13       36      6     37           42                5
     296        807    12       36      6     37           42                5
     297        687    12       36      6     37           42                5
     298        209    11       36      6     37           42                5
     299         15     9       36      6     37           42                5
     300         42     9       36      6     37           42                5
     301       1177    12       36      6     37           42                5
     302       1195    12       36      6     37           42                5
     303       1200    14       36      6     37           42                5
     304       1204    11       36      6     37           42                5
     305        498    10       36      6     37           42                5
     306       1411     8       36      6     37           42                5
     307       1438     9       36      6     37           42                5
     308         56    10       36      6     37           42                5
     309       1057    11       36      6     37           42                5
     310        835    14       36      6     37           42                5
     311        894    14       36      6     37           42                5
     312        550    10       36      6     37           42                5
     313        548     9       36      6     37           42                5
     314       1320    13       36      6     37           42                5
     315       1329    14       36      6     37           42                5
     316        660    14       36      6     37           42                5
     317        885    14       36      6     37           42                5
     318       1174    12       36      6     37           42                5
     319       1170    11       36      6     37           42                5
     320       1178    12       36      6     37           42                5
     321        967    13       36      6     37           42                5
     322        963    14       36      6     37           42                5
     323        972    13       36      6     37           42                5
     324       1530    10       36      6     37           42                5
     325       1564    11       36      6     37           42                5
     326        493    11       36      6     37           42                5
     327        516    11       36      6     37           42                5
     328        201    10       36      6     37           42                5
     329        274    12       36      6     37           42                5
     330        279    14       36      6     37           42                5
     331        847    13       36      6     37           42                5
     332        581     9       36      6     37           42                5
     333        580     9       36      6     37           42                5
     334        602    10       36      6     37           42                5
     335        604    10       36      6     37           42                5
     336        608     8       36      6     37           42                5
     337       1245    13       36      6     37           42                5
     338       1202    12       36      6     37           42                5
     339       1205    11       36      6     37           42                5
     340       1221    12       36      6     37           42                5
     341        545     9       36      6     37           42                5
     342        534    10       36      6     37           42                5
     343        541    10       36      6     37           42                5
     344        539    11       36      6     37           42                5
     345        537    12       36      6     37           42                5
     346        542    10       36      6     37           42                5
     347       1255    12       36      6     37           42                5
     348       1248    12       36      6     37           42                5
     349       1049    12       36      6     37           42                5
     350        578     9       36      6     37           42                5
     351        586    10       36      6     37           42                5
     352        593    10       36      6     37           42                5
     353        591    10       36      6     37           42                5
     354        594    10       36      6     37           42                5
     355        166    11       36      6     37           42                5
     356        120    10       36      6     37           42                5
     357        122    10       36      6     37           42                5
     358        149    11       36      6     37           42                5
     359        148    12       36      6     37           42                5
     360        147    12       36      6     37           42                5
     361        570     9       36      6     37           42                5
     362        411    13       36      6     37           42                5
     363        421    15       36      6     37           42                5
     364        428    13       36      6     37           42                5
     365        445    13       36      6     37           42                5
     366        435    11       36      6     37           42                5
     367       1428     9       36      6     37           42                5
     368       1456     9       36      6     37           42                5
     369       1296    12       36      6     37           42                5
     370        353    10       36      6     37           42                5
     371       1231    12       36      6     37           42                5
     372        531     9       36      6     37           42                5
     373        768    11       36      6     37           42                5
     374         30    14       36      6     37           42                5
     375        254    15       36      6     37           42                5
     376        106    11       36      6     37           42                5
     377        396    13       36      6     37           42                5
     378        459    10       36      6     37           42                5
     379        322    12       36      6     37           42                5
     380        311    10       36      6     37           42                5
     381        316    11       36      6     37           42                5
     382        903    13       36      6     37           42                5
     383        654    15       43      6     44           49                5
     384        671    14       43      6     44           49                5
     385       1383    12       43      6     44           49                5
     386       1147    13       43      6     44           49                5
     387        443    14       43      6     44           49                5
     388        801    12       43      6     44           49                5
     389       1135    13       43      6     44           49                5
     390       1330    14       43      6     44           49                5
     391        658    15       43      6     44           49                5
     392       1513     8       43      6     44           49                5
     393        408    12       43      6     44           49                5
     394        961    13       43      6     44           49                5
     395        838    15       43      6     44           49                5
     396       1460    10       43      6     44           49                5
     397       1551    12       43      6     44           49                5
     398        752    11       43      6     44           49                5
     399        865    14       43      6     44           49                5
     400        970    14       43      6     44           49                5
     401        842    13       43      6     44           49                5
     402        643    14       43      6     44           49                5
     403       1214    13       43      6     44           49                5
     404       1212    12       43      6     44           49                5
     405        951    11       43      6     44           49                5
     406        202     9       43      6     44           49                5
     407       1450    10       43      6     44           49                5
     408       1557    12       43      6     44           49                5
     409       1565    11       43      6     44           49                5
     410        139    10       43      6     44           49                5
     411       1222    11       43      6     44           49                5
     412       1150    13       43      6     44           49                5
     413        419    14       43      6     44           49                5
     414        463    10       43      6     44           49                5
     415        884    15       43      6     44           49                5
     416       1026    11       43      6     44           49                5
     417        484     9       43      6     44           49                5
     418        808    12       43      6     44           49                5
     419        286    11       43      6     44           49                5
     420        381    11       43      6     44           49                5
     421       1037    12       43      6     44           49                5
     422       1038    12       43      6     44           49                5
     423       1035    13       43      6     44           49                5
     424        370    12       43      6     44           49                5
     425       1430     9       43      6     44           49                5
     426       1370    14       43      6     44           49                5
     427       1246    12       43      6     44           49                5
     428        877    15       43      6     44           49                5
     429        949    11       43      6     44           49                5
     430        323    12       43      6     44           49                5
     431        677    14       43      6     44           49                5
     432         33    12       43      6     44           49                5
     433       1479     9       43      6     44           49                5
     434       1519     7       43      6     44           49                5
     435       1319    13       43      6     44           49                5
     436       1323    13       43      6     44           49                5
     437        782    11       43      6     44           49                5
     438       1408    10       43      6     44           49                5
     439        190    11       43      6     44           49                5
     440        191    11       43      6     44           49                5
     441        197    11       43      6     44           49                5
     442        282    10       43      6     44           49                5
     443       1501    10       43      6     44           49                5
     444       1301    13       43      6     44           49                5
     445       1312    12       43      6     44           49                5
     446       1360    14       43      6     44           49                5
     447         12     8       43      6     44           49                5
     448        248    14       43      6     44           49                5
     449        249    13       43      6     44           49                5
     450        465    11       43      6     44           49                5
     451        469    13       43      6     44           49                5
     452        470    13       43      6     44           49                5
     453        165    12       43      6     44           49                5
     454        134    10       43      6     44           49                5
     455       1239    11       43      6     44           49                5
     456        777    11       43      6     44           49                5
     457       1136    13       43      6     44           49                5
     458        641    15       43      6     44           49                5
     459        664    13       43      6     44           49                5
     460        384    11       43      6     44           49                5
     461        858    14       43      6     44           49                5
     462        714    12       43      6     44           49                5
     463        335    11       43      6     44           49                5
     464       1405    10       43      6     44           49                5
     465       1424     8       43      6     44           49                5
     466         67    10       43      6     44           49                5
     467         75    10       43      6     44           49                5
     468       1133    12       43      6     44           49                5
     469        830    13       43      6     44           49                5
     470        846    13       43      6     44           49                5
     471        168    11       43      6     44           49                5
     472        213    12       43      6     44           49                5
     473         87    11       43      6     44           49                5
     474         99    10       43      6     44           49                5
     475       1229    12       43      6     44           49                5
     476       1260    11       43      6     44           49                5
     477        507    10       43      6     44           49                5
     478        477     9       43      6     44           49                5
     479        936     9       43      6     44           49                5
     480        939    11       43      6     44           49                5
     481        823    13       43      6     44           49                5
     482        829    13       43      6     44           49                5
     483       1101    11       43      6     44           49                5
     484       1102    11       43      6     44           49                5
     485       1103    10       43      6     44           49                5
     486       1431     9       43      6     44           49                5
     487       1097    10       43      6     44           49                5
     488       1089    12       43      6     44           49                5
     489       1300    13       43      6     44           49                5
     490       1386    13       43      6     44           49                5
     491        386    12       43      6     44           49                5
     492        863    13       43      6     44           49                5
     493        277    13       43      6     44           49                5
     494         22    10       43      6     44           49                5
     495         46     8       43      6     44           49                5
     496       1093    11       43      6     44           49                5
     497       1191    13       43      6     44           49                5
     498        456    10       43      6     44           49                5
     499       1414    10       43      6     44           49                5
     500       1415    10       43      6     44           49                5
     501       1418    11       43      6     44           49                5
     502       1420    10       43      6     44           49                5
     503        208    11       43      6     44           49                5
     504        217    11       43      6     44           49                5
     505       1055    10       43      6     44           49                5
     506        810    12       43      6     44           49                5
     507        813    13       43      6     44           49                5
     508        565     8       43      6     44           49                5
     509        546     9       43      6     44           49                5
     510       1086    12       43      6     44           49                5
     511       1336    12       43      6     44           49                5
     512       1334    13       43      6     44           49                5
     513       1331    13       43      6     44           49                5
     514        376    11       43      6     44           49                5
     515        637    15       43      6     44           49                5
     516        647    14       43      6     44           49                5
     517        652    14       43      6     44           49                5
     518        655    15       43      6     44           49                5
     519        868    15       43      6     44           49                5
     520        912    14       43      6     44           49                5
     521       1062    11       43      6     44           49                5
     522       1065    11       43      6     44           49                5
     523       1180    10       43      6     44           49                5
     524        975    11       43      6     44           49                5
     525       1541    10       43      6     44           49                5
     526       1544    11       43      6     44           49                5
     527        511    12       43      6     44           49                5
     528        515    11       43      6     44           49                5
     529        513    11       43      6     44           49                5
     530        200    10       43      6     44           49                5
     531        273    13       43      6     44           49                5
     532       1496    10       43      6     44           49                5
     533        844    12       43      6     44           49                5
     534        798    11       43      6     44           49                5
     535        800    12       43      6     44           49                5
     536       1506     8       43      6     44           49                5
     537        600    11       43      6     44           49                5
     538       1076    12       43      6     44           49                5
     539       1198    13       43      6     44           49                5
     540        538    12       43      6     44           49                5
     541       1094    10       43      6     44           49                5
     542       1256    11       43      6     44           49                5
     543       1251    13       43      6     44           49                5
     544       1032    12       43      6     44           49                5
     545       1048    12       43      6     44           49                5
     546       1046    12       43      6     44           49                5
     547        563     9       43      6     44           49                5
     548        584     9       43      6     44           49                5
     549        590    10       43      6     44           49                5
     550        164    12       43      6     44           49                5
     551        177    11       43      6     44           49                5
     552        129     9       43      6     44           49                5
     553        123    10       43      6     44           49                5
     554        119    11       43      6     44           49                5
     555        500    11       43      6     44           49                5
     556        487     9       43      6     44           49                5
     557        444    14       43      6     44           49                5
     558       1406    10       43      6     44           49                5
     559       1452    11       43      6     44           49                5
     560       1461    10       43      6     44           49                5
     561       1302    12       43      6     44           49                5
     562        357    12       43      6     44           49                5
     563        356    12       43      6     44           49                5
     564        406    11       43      6     44           49                5
     565        360    13       43      6     44           49                5
     566        402    10       43      6     44           49                5
     567        746    11       43      6     44           49                5
     568       1270    11       43      6     44           49                5
     569        750    12       43      6     44           49                5
     570        557     9       43      6     44           49                5
     571        558     9       43      6     44           49                5
     572        528    11       43      6     44           49                5
     573        770    11       43      6     44           49                5
     574         17    10       43      6     44           49                5
     575        238    14       43      6     44           49                5
     576        104    13       43      6     44           49                5
     577        395    13       43      6     44           49                5
     578        371    12       43      6     44           49                5
     579        320    11       43      6     44           49                5
     580        318    10       43      6     44           49                5
     581        315    12       43      6     44           49                5
     582       1123    13       43      6     44           49                5
     583        820    13       43      6     44           49                5
     584        819    13       43      6     44           49                5
     585        964    14       43      6     44           49                5
     586        839    13       43      6     44           49                5
     587       1250    13       50      5     51           55                4
     588        718    14       50      5     51           55                4
     589        766    12       50      5     51           55                4
     590        390    12       50      5     51           55                4
     591       1020    13       50      5     51           55                4
     592        422    15       50      5     51           55                4
     593       1045    12       50      5     51           55                4
     594        792    12       50      5     51           55                4
     595        793    12       50      5     51           55                4
     596        788    12       50      5     51           55                4
     597        944    10       50      5     51           55                4
     598        118    11       50      5     51           55                4
     599       1220    12       50      5     51           55                4
     600        857    15       50      5     51           55                4
     601        874    14       50      5     51           55                4
     602       1485     9       50      5     51           55                4
     603        747    11       50      5     51           55                4
     604       1034    13       50      5     51           55                4
     605       1001    12       50      5     51           55                4
     606        781    12       50      5     51           55                4
     607        773    12       50      5     51           55                4
     608        772    12       50      5     51           55                4
     609        638    15       50      5     51           55                4
     610       1194    14       50      5     51           55                4
     611       1385    13       50      5     51           55                4
     612       1366    15       50      5     51           55                4
     613        997    12       50      5     51           55                4
     614       1210    12       50      5     51           55                4
     615        634    15       50      5     51           55                4
     616        486     9       50      5     51           55                4
     617        173    12       50      5     51           55                4
     618       1492    10       50      5     51           55                4
     619        375    11       50      5     51           55                4
     620       1489     9       50      5     51           55                4
     621        380    12       50      5     51           55                4
     622        379    12       50      5     51           55                4
     623        348     9       50      5     51           55                4
     624        349     9       50      5     51           55                4
     625        688    12       50      5     51           55                4
     626        685    12       50      5     51           55                4
     627        241    15       50      5     51           55                4
     628       1357    14       50      5     51           55                4
     629        667    14       50      5     51           55                4
     630        672    14       50      5     51           55                4
     631        669    13       50      5     51           55                4
     632        711    13       50      5     51           55                4
     633       1528    11       50      5     51           55                4
     634       1535    11       50      5     51           55                4
     635         28    13       50      5     51           55                4
     636       1294    13       50      5     51           55                4
     637       1477     8       50      5     51           55                4
     638       1480     9       50      5     51           55                4
     639       1009    11       50      5     51           55                4
     640       1021    12       50      5     51           55                4
     641       1156    13       50      5     51           55                4
     642         88    11       50      5     51           55                4
     643       1419    11       50      5     51           55                4
     644        196    11       50      5     51           55                4
     645        827    13       50      5     51           55                4
     646       1311    12       50      5     51           55                4
     647       1337    12       50      5     51           55                4
     648       1359    14       50      5     51           55                4
     649         11     9       50      5     51           55                4
     650         10     9       50      5     51           55                4
     651        257    15       50      5     51           55                4
     652        255    15       50      5     51           55                4
     653        132    11       50      5     51           55                4
     654        133    11       50      5     51           55                4
     655        138    10       50      5     51           55                4
     656       1237    13       50      5     51           55                4
     657       1495    10       50      5     51           55                4
     658       1019    13       50      5     51           55                4
     659       1016    12       50      5     51           55                4
     660        363    13       50      5     51           55                4
     661        642    15       50      5     51           55                4
     662        648    14       50      5     51           55                4
     663        364    13       50      5     51           55                4
     664        873    14       50      5     51           55                4
     665        856    15       50      5     51           55                4
     666        716    13       50      5     51           55                4
     667        719    14       50      5     51           55                4
     668        225    12       50      5     51           55                4
     669        458    10       50      5     51           55                4
     670        334    11       50      5     51           55                4
     671       1402     9       50      5     51           55                4
     672         37    11       50      5     51           55                4
     673         72    12       50      5     51           55                4
     674         73    12       50      5     51           55                4
     675       1015    13       50      5     51           55                4
     676       1146    13       50      5     51           55                4
     677       1149    13       50      5     51           55                4
     678         93    12       50      5     51           55                4
     679       1228    12       50      5     51           55                4
     680        789    12       50      5     51           55                4
     681       1261    11       50      5     51           55                4
     682        506    10       50      5     51           55                4
     683        475    10       50      5     51           55                4
     684        476    10       50      5     51           55                4
     685        812    13       50      5     51           55                4
     686        890    14       50      5     51           55                4
     687       1482     8       50      5     51           55                4
     688        940    11       50      5     51           55                4
     689        826    13       50      5     51           55                4
     690       1401     9       50      5     51           55                4
     691       1355    15       50      5     51           55                4
     692       1356    15       50      5     51           55                4
     693       1369    16       50      5     51           55                4
     694       1371    13       50      5     51           55                4
     695       1368    16       50      5     51           55                4
     696        387    12       50      5     51           55                4
     697        879    14       50      5     51           55                4
     698        883    15       50      5     51           55                4
     699        280    14       50      5     51           55                4
     700        240    15       50      5     51           55                4
     701        281    12       50      5     51           55                4
     702         44    10       50      5     51           55                4
     703         45    10       50      5     51           55                4
     704       1185    12       50      5     51           55                4
     705       1193    14       50      5     51           55                4
     706        455    10       50      5     51           55                4
     707       1443     7       50      5     51           55                4
     708        183    10       50      5     51           55                4
     709        218    11       50      5     51           55                4
     710         18    10       50      5     51           55                4
     711        211    11       50      5     51           55                4
     712         34    12       50      5     51           55                4
     713         55    11       50      5     51           55                4
     714         54    11       50      5     51           55                4
     715        901    14       50      5     51           55                4
     716        553    11       50      5     51           55                4
     717        552    11       50      5     51           55                4
     718       1083    14       50      5     51           55                4
     719       1085    13       50      5     51           55                4
     720       1322    13       50      5     51           55                4
     721        635    15       50      5     51           55                4
     722        659    15       50      5     51           55                4
     723        878    15       50      5     51           55                4
     724        867    15       50      5     51           55                4
     725        911    14       50      5     51           55                4
     726       1061    11       50      5     51           55                4
     727       1184    12       50      5     51           55                4
     728        969    14       50      5     51           55                4
     729       1514     8       50      5     51           55                4
     730       1529    11       50      5     51           55                4
     731       1555    13       50      5     51           55                4
     732       1556    13       50      5     51           55                4
     733       1550    12       50      5     51           55                4
     734        568    10       50      5     51           55                4
     735        512    12       50      5     51           55                4
     736        184    10       50      5     51           55                4
     737        272    14       50      5     51           55                4
     738        271    14       50      5     51           55                4
     739       1509    10       50      5     51           55                4
     740       1510    10       50      5     51           55                4
     741       1511     9       50      5     51           55                4
     742        601    11       50      5     51           55                4
     743        607    11       50      5     51           55                4
     744        606    11       50      5     51           55                4
     745       1077    12       50      5     51           55                4
     746       1092    11       50      5     51           55                4
     747       1201    14       50      5     51           55                4
     748       1217    14       50      5     51           55                4
     749       1064    11       50      5     51           55                4
     750       1029    12       50      5     51           55                4
     751       1028    12       50      5     51           55                4
     752        561    10       50      5     51           55                4
     753        562    10       50      5     51           55                4
     754        577     9       50      5     51           55                4
     755        587    10       50      5     51           55                4
     756        179    12       50      5     51           55                4
     757        180    12       50      5     51           55                4
     758        569    10       50      5     51           55                4
     759        492    11       50      5     51           55                4
     760        496    11       50      5     51           55                4
     761        495    11       50      5     51           55                4
     762        503    12       50      5     51           55                4
     763        502    12       50      5     51           55                4
     764        483    10       50      5     51           55                4
     765        410    13       50      5     51           55                4
     766        424    14       50      5     51           55                4
     767       1454    12       50      5     51           55                4
     768       1455    12       50      5     51           55                4
     769       1084    14       50      5     51           55                4
     770       1305    12       50      5     51           55                4
     771       1209    12       50      5     51           55                4
     772        751    12       50      5     51           55                4
     773        529    11       50      5     51           55                4
     774        530    10       50      5     51           55                4
     775        776    11       50      5     51           55                4
     776        767    12       50      5     51           55                4
     777         31    14       50      5     51           55                4
     778        251    13       50      5     51           55                4
     779        105    12       50      5     51           55                4
     780       1058    11       50      5     51           55                4
     781        998    12       50      5     51           55                4
     782       1005    12       50      5     51           55                4
     783       1003    11       50      5     51           55                4
     784       1120    13       50      5     51           55                4
     785       1119    13       50      5     51           55                4
     786        837    15       50      5     51           55                4
```

</details>

<details><summary>Tree_Yoshino_Cherry_01_C.atree - 618 instances</summary>

```
instance owner_node depth mesh_rep levels LOD0 last coarsest_value_rule
       0        588    10        0      6      1            6                5
       1        165    10        0      6      1            6                5
       2        259    10        0      6      1            6                5
       3        616    11        0      6      1            6                5
       4        352    10        0      6      1            6                5
       5        712     9        0      6      1            6                5
       6        673     8        0      6      1            6                5
       7        215    10        0      6      1            6                5
       8        438    11        0      6      1            6                5
       9        361     8        0      6      1            6                5
      10       1046     7        0      6      1            6                5
      11       1206    11        0      6      1            6                5
      12        991     9        0      6      1            6                5
      13         89     9        0      6      1            6                5
      14        141     9        0      6      1            6                5
      15        755     8        0      6      1            6                5
      16        597    10        0      6      1            6                5
      17       1098     9        0      6      1            6                5
      18        295     8        0      6      1            6                5
      19        977     9        0      6      1            6                5
      20        948     8        0      6      1            6                5
      21       1051    10        0      6      1            6                5
      22        692     9        0      6      1            6                5
      23         76     8        0      6      1            6                5
      24        208    11        0      6      1            6                5
      25        774     8        0      6      1            6                5
      26        740     8        0      6      1            6                5
      27        926     9        0      6      1            6                5
      28       1065     8        0      6      1            6                5
      29        499     9        0      6      1            6                5
      30        517     9        0      6      1            6                5
      31        660     9        0      6      1            6                5
      32       1158     8        0      6      1            6                5
      33       1203    10        0      6      1            6                5
      34        972    12        0      6      1            6                5
      35        174     9        0      6      1            6                5
      36        812     8        0      6      1            6                5
      37        747     9        0      6      1            6                5
      38        843     9        0      6      1            6                5
      39         84     9        0      6      1            6                5
      40        404     8        0      6      1            6                5
      41       1144     9        0      6      1            6                5
      42        500     9        0      6      1            6                5
      43         18     8        0      6      1            6                5
      44        530    11        0      6      1            6                5
      45        288     8        0      6      1            6                5
      46        279    11        0      6      1            6                5
      47        574     9        0      6      1            6                5
      48        722     9        0      6      1            6                5
      49       1059     9        0      6      1            6                5
      50        456     9        0      6      1            6                5
      51        276    11        0      6      1            6                5
      52        855     7        0      6      1            6                5
      53        625     9        0      6      1            6                5
      54       1211    10        0      6      1            6                5
      55        993     8        0      6      1            6                5
      56        318     9        0      6      1            6                5
      57          8     8        0      6      1            6                5
      58       1135     9        0      6      1            6                5
      59        269    10        0      6      1            6                5
      60        667     9        0      6      1            6                5
      61         59     8        0      6      1            6                5
      62        445     8        0      6      1            6                5
      63        791     8        0      6      1            6                5
      64        487     8        0      6      1            6                5
      65       1095     8        0      6      1            6                5
      66        159     8        0      6      1            6                5
      67        944     9        0      6      1            6                5
      68        579    10        7      6      8           13                5
      69        578    10        7      6      8           13                5
      70        584    12        7      6      8           13                5
      71        164    11        7      6      8           13                5
      72        166     9        7      6      8           13                5
      73        265    11        7      6      8           13                5
      74        266    10        7      6      8           13                5
      75        258    10        7      6      8           13                5
      76        713     9        7      6      8           13                5
      77        374    10        7      6      8           13                5
      78        353    10        7      6      8           13                5
      79        705    10        7      6      8           13                5
      80        672     9        7      6      8           13                5
      81        222    10        7      6      8           13                5
      82        213    11        7      6      8           13                5
      83        364     9        7      6      8           13                5
      84        564     9        7      6      8           13                5
      85       1058    11        7      6      8           13                5
      86       1222    11        7      6      8           13                5
      87       1200    11        7      6      8           13                5
      88       1201    10        7      6      8           13                5
      89       1205    11        7      6      8           13                5
      90       1199    11        7      6      8           13                5
      91        967    11        7      6      8           13                5
      92        104     9        7      6      8           13                5
      93         95     9        7      6      8           13                5
      94         90     9        7      6      8           13                5
      95        146     9        7      6      8           13                5
      96        140     9        7      6      8           13                5
      97        152    10        7      6      8           13                5
      98        759     8        7      6      8           13                5
      99        761     7        7      6      8           13                5
     100        756     8        7      6      8           13                5
     101        552     9        7      6      8           13                5
     102       1097     9        7      6      8           13                5
     103        359    10        7      6      8           13                5
     104        296     8        7      6      8           13                5
     105        358    10        7      6      8           13                5
     106        987    10        7      6      8           13                5
     107        980    10        7      6      8           13                5
     108        974    10        7      6      8           13                5
     109       1004     8        7      6      8           13                5
     110       1216    10        7      6      8           13                5
     111       1217    10        7      6      8           13                5
     112       1010    10        7      6      8           13                5
     113       1049     9        7      6      8           13                5
     114       1055    10        7      6      8           13                5
     115        685    10        7      6      8           13                5
     116        688    10        7      6      8           13                5
     117        112    10        7      6      8           13                5
     118         79     9        7      6      8           13                5
     119         73    11        7      6      8           13                5
     120         81     8        7      6      8           13                5
     121         70    10        7      6      8           13                5
     122        209    11        7      6      8           13                5
     123        214    11        7      6      8           13                5
     124        772     9        7      6      8           13                5
     125       1179    11        7      6      8           13                5
     126       1188     9        7      6      8           13                5
     127       1193    11        7      6      8           13                5
     128        914    10        7      6      8           13                5
     129        929     9        7      6      8           13                5
     130        925     9        7      6      8           13                5
     131        778     8        7      6      8           13                5
     132       1068     9        7      6      8           13                5
     133        779     7        7      6      8           13                5
     134       1074     9        7      6      8           13                5
     135        497    10        7      6      8           13                5
     136        476    10        7      6      8           13                5
     137        528    10        7      6      8           13                5
     138        532     9        7      6      8           13                5
     139        525     9        7      6      8           13                5
     140        516     9        7      6      8           13                5
     141        658    11        7      6      8           13                5
     142        651    10        7      6      8           13                5
     143        656    10        7      6      8           13                5
     144        652    10        7      6      8           13                5
     145        984    10        7      6      8           13                5
     146       1153     9        7      6      8           13                5
     147       1150    11        7      6      8           13                5
     148       1159     8        7      6      8           13                5
     149       1168    10        7      6      8           13                5
     150       1171    11        7      6      8           13                5
     151        133     9        7      6      8           13                5
     152        961    10        7      6      8           13                5
     153        970    11        7      6      8           13                5
     154        954     9        7      6      8           13                5
     155        197    12        7      6      8           13                5
     156        815     8        7      6      8           13                5
     157        813     8        7      6      8           13                5
     158        735    10        7      6      8           13                5
     159        733    10        7      6      8           13                5
     160        744    11        7      6      8           13                5
     161        746    10        7      6      8           13                5
     162       1113     9        7      6      8           13                5
     163       1114     8        7      6      8           13                5
     164       1086     9        7      6      8           13                5
     165        833     8        7      6      8           13                5
     166        837     8        7      6      8           13                5
     167        840     8        7      6      8           13                5
     168        838     8        7      6      8           13                5
     169        842     9        7      6      8           13                5
     170        113     9        7      6      8           13                5
     171        117    10        7      6      8           13                5
     172        116    10        7      6      8           13                5
     173        386     8        7      6      8           13                5
     174        382     9        7      6      8           13                5
     175        394     8        7      6      8           13                5
     176        401    10        7      6      8           13                5
     177        396     9        7      6      8           13                5
     178        402    10        7      6      8           13                5
     179        643    10        7      6      8           13                5
     180        403     9        7      6      8           13                5
     181        900     7        7      6      8           13                5
     182       1117     9        7      6      8           13                5
     183       1119    10        7      6      8           13                5
     184        983    10        7      6      8           13                5
     185       1124     9        7      6      8           13                5
     186        986    10        7      6      8           13                5
     187       1125     9        7      6      8           13                5
     188        391     8        7      6      8           13                5
     189        479     8        7      6      8           13                5
     190        491    10        7      6      8           13                5
     191         27    10        7      6      8           13                5
     192         28     8        7      6      8           13                5
     193         30     8        7      6      8           13                5
     194        508    10        7      6      8           13                5
     195        514    10        7      6      8           13                5
     196        523    11        7      6      8           13                5
     197        531    11        7      6      8           13                5
     198        521    10        7      6      8           13                5
     199        190    12        7      6      8           13                5
     200        879     9        7      6      8           13                5
     201        183    10        7      6      8           13                5
     202        913    10        7      6      8           13                5
     203        254    11        7      6      8           13                5
     204        283    10        7      6      8           13                5
     205        275    12        7      6      8           13                5
     206        938     9        7      6      8           13                5
     207        541     9        7      6      8           13                5
     208        546     9        7      6      8           13                5
     209        596    10        7      6      8           13                5
     210        573    10        7      6      8           13                5
     211        567    10        7      6      8           13                5
     212        571    11        7      6      8           13                5
     213        566    10        7      6      8           13                5
     214        940    10        7      6      8           13                5
     215        726     9        7      6      8           13                5
     216        706    10        7      6      8           13                5
     217        717    11        7      6      8           13                5
     218        708    10        7      6      8           13                5
     219        721    10        7      6      8           13                5
     220        709    10        7      6      8           13                5
     221        898     9        7      6      8           13                5
     222       1033    10        7      6      8           13                5
     223       1036     9        7      6      8           13                5
     224       1044     9        7      6      8           13                5
     225       1052    10        7      6      8           13                5
     226        466     9        7      6      8           13                5
     227        451     8        7      6      8           13                5
     228        467     9        7      6      8           13                5
     229        458     7        7      6      8           13                5
     230        455     9        7      6      8           13                5
     231        460     8        7      6      8           13                5
     232        453     8        7      6      8           13                5
     233        307    10        7      6      8           13                5
     234        304    10        7      6      8           13                5
     235        305    10        7      6      8           13                5
     236        308    10        7      6      8           13                5
     237        244    11        7      6      8           13                5
     238        241    10        7      6      8           13                5
     239        849     8        7      6      8           13                5
     240        850     8        7      6      8           13                5
     241        871     7        7      6      8           13                5
     242        861     8        7      6      8           13                5
     243        853     6        7      6      8           13                5
     244        856     7        7      6      8           13                5
     245        544    10        7      6      8           13                5
     246        559     9        7      6      8           13                5
     247        612    10        7      6      8           13                5
     248        605    11        7      6      8           13                5
     249        601     9        7      6      8           13                5
     250        615    11        7      6      8           13                5
     251        621    10        7      6      8           13                5
     252        617    10        7      6      8           13                5
     253        623     9        7      6      8           13                5
     254        622    10        7      6      8           13                5
     255        626     9        7      6      8           13                5
     256       1165    10        7      6      8           13                5
     257       1178    11        7      6      8           13                5
     258       1180    10        7      6      8           13                5
     259       1214     9        7      6      8           13                5
     260       1221    11        7      6      8           13                5
     261       1224    11        7      6      8           13                5
     262       1208     9        7      6      8           13                5
     263       1210    10        7      6      8           13                5
     264        893     9        7      6      8           13                5
     265       1003     9        7      6      8           13                5
     266        964    10        7      6      8           13                5
     267        313     8        7      6      8           13                5
     268        348    10        7      6      8           13                5
     269        369     9        7      6      8           13                5
     270        341    10        7      6      8           13                5
     271        360     9        7      6      8           13                5
     272        326    10        7      6      8           13                5
     273        350     9        7      6      8           13                5
     274        320    10        7      6      8           13                5
     275        333    11        7      6      8           13                5
     276         49     8        7      6      8           13                5
     277         51     8        7      6      8           13                5
     278         43     8        7      6      8           13                5
     279         36     7        7      6      8           13                5
     280         17     9        7      6      8           13                5
     281         16     9        7      6      8           13                5
     282       1122    11        7      6      8           13                5
     283       1088     9        7      6      8           13                5
     284       1138     9        7      6      8           13                5
     285       1132     9        7      6      8           13                5
     286       1134     9        7      6      8           13                5
     287        240    11        7      6      8           13                5
     288        226     9        7      6      8           13                5
     289        633    10        7      6      8           13                5
     290        646    10        7      6      8           13                5
     291        663    10        7      6      8           13                5
     292        690    11        7      6      8           13                5
     293        671     9        7      6      8           13                5
     294        691    11        7      6      8           13                5
     295        129    10        7      6      8           13                5
     296        101     9        7      6      8           13                5
     297        103     9        7      6      8           13                5
     298         66     9        7      6      8           13                5
     299         65    10        7      6      8           13                5
     300         68     9        7      6      8           13                5
     301         60     8        7      6      8           13                5
     302         64    10        7      6      8           13                5
     303        423     9        7      6      8           13                5
     304        420    10        7      6      8           13                5
     305       1190    10        7      6      8           13                5
     306        441    12        7      6      8           13                5
     307        435     9        7      6      8           13                5
     308        442    10        7      6      8           13                5
     309        444     8        7      6      8           13                5
     310        769     7        7      6      8           13                5
     311        801     7        7      6      8           13                5
     312        793     8        7      6      8           13                5
     313        800     8        7      6      8           13                5
     314        787    10        7      6      8           13                5
     315        799     8        7      6      8           13                5
     316        785     9        7      6      8           13                5
     317        461     8        7      6      8           13                5
     318        496    10        7      6      8           13                5
     319        478     9        7      6      8           13                5
     320        486     9        7      6      8           13                5
     321       1101     7        7      6      8           13                5
     322       1085    10        7      6      8           13                5
     323       1076     9        7      6      8           13                5
     324       1084    10        7      6      8           13                5
     325        191    11        7      6      8           13                5
     326        195    13        7      6      8           13                5
     327        148     8        7      6      8           13                5
     328        157     7        7      6      8           13                5
     329        934    10        7      6      8           13                5
     330        889     9        7      6      8           13                5
     331        922     9        7      6      8           13                5
     332        608    11       14      5     15           19                4
     333        611    10       14      5     15           19                4
     334        347    11       14      5     15           19                4
     335        340    11       14      5     15           19                4
     336        701    10       14      5     15           19                4
     337        727     9       14      5     15           19                4
     338        649    11       14      5     15           19                4
     339        666    11       14      5     15           19                4
     340        221    11       14      5     15           19                4
     341        431    10       14      5     15           19                4
     342        433     9       14      5     15           19                4
     343        432    10       14      5     15           19                4
     344        539    11       14      5     15           19                4
     345        372    11       14      5     15           19                4
     346        367    10       14      5     15           19                4
     347        366    10       14      5     15           19                4
     348        373    11       14      5     15           19                4
     349       1031    11       14      5     15           19                4
     350       1024    11       14      5     15           19                4
     351       1028    10       14      5     15           19                4
     352       1018    12       14      5     15           19                4
     353       1027    10       14      5     15           19                4
     354       1013    11       14      5     15           19                4
     355       1057    11       14      5     15           19                4
     356       1230    11       14      5     15           19                4
     357        959    12       14      5     15           19                4
     358        999    12       14      5     15           19                4
     359        992     9       14      5     15           19                4
     360         93    10       14      5     15           19                4
     361         94    10       14      5     15           19                4
     362        203    12       14      5     15           19                4
     363        765     9       14      5     15           19                4
     364        795     9       14      5     15           19                4
     365        764     9       14      5     15           19                4
     366        758     8       14      5     15           19                4
     367        555    10       14      5     15           19                4
     368        550    10       14      5     15           19                4
     369        557    11       14      5     15           19                4
     370        551    10       14      5     15           19                4
     371        604    11       14      5     15           19                4
     372       1079    10       14      5     15           19                4
     373       1092    11       14      5     15           19                4
     374       1078    10       14      5     15           19                4
     375        346    12       14      5     15           19                4
     376        328    11       14      5     15           19                4
     377        903     9       14      5     15           19                4
     378        979    10       14      5     15           19                4
     379       1166    10       14      5     15           19                4
     380        941    10       14      5     15           19                4
     381        946    10       14      5     15           19                4
     382        947    10       14      5     15           19                4
     383        892     9       14      5     15           19                4
     384       1032    11       14      5     15           19                4
     385       1016    11       14      5     15           19                4
     386       1023    12       14      5     15           19                4
     387       1012    11       14      5     15           19                4
     388        679    11       14      5     15           19                4
     389        677    10       14      5     15           19                4
     390        683    11       14      5     15           19                4
     391        684    11       14      5     15           19                4
     392        126     9       14      5     15           19                4
     393         83     9       14      5     15           19                4
     394         78     9       14      5     15           19                4
     395        206    12       14      5     15           19                4
     396        777     8       14      5     15           19                4
     397        773     9       14      5     15           19                4
     398       1183     9       14      5     15           19                4
     399       1185    10       14      5     15           19                4
     400        731    11       14      5     15           19                4
     401       1186    10       14      5     15           19                4
     402        732    11       14      5     15           19                4
     403       1192    11       14      5     15           19                4
     404        917    10       14      5     15           19                4
     405        920    10       14      5     15           19                4
     406        921    10       14      5     15           19                4
     407        928     9       14      5     15           19                4
     408       1072    10       14      5     15           19                4
     409       1067     9       14      5     15           19                4
     410        485    10       14      5     15           19                4
     411        524    11       14      5     15           19                4
     412        512    11       14      5     15           19                4
     413        642    11       14      5     15           19                4
     414        637    12       14      5     15           19                4
     415        659    11       14      5     15           19                4
     416       1147    11       14      5     15           19                4
     417       1156    10       14      5     15           19                4
     418       1151    11       14      5     15           19                4
     419       1148    11       14      5     15           19                4
     420       1155    10       14      5     15           19                4
     421        408     8       14      5     15           19                4
     422        414    10       14      5     15           19                4
     423        411    10       14      5     15           19                4
     424        415    10       14      5     15           19                4
     425        412    10       14      5     15           19                4
     426       1170    11       14      5     15           19                4
     427        132    11       14      5     15           19                4
     428        131    11       14      5     15           19                4
     429        957    11       14      5     15           19                4
     430        180    10       14      5     15           19                4
     431        172    10       14      5     15           19                4
     432        196    13       14      5     15           19                4
     433        808     8       14      5     15           19                4
     434        817     9       14      5     15           19                4
     435        806     8       14      5     15           19                4
     436        818     9       14      5     15           19                4
     437        384    10       14      5     15           19                4
     438        385    10       14      5     15           19                4
     439        737    11       14      5     15           19                4
     440        745    11       14      5     15           19                4
     441        738    11       14      5     15           19                4
     442       1108     9       14      5     15           19                4
     443        827     8       14      5     15           19                4
     444        832     9       14      5     15           19                4
     445        831     9       14      5     15           19                4
     446        182    10       14      5     15           19                4
     447        178    11       14      5     15           19                4
     448        179    11       14      5     15           19                4
     449        122    10       14      5     15           19                4
     450        120    11       14      5     15           19                4
     451        111    11       14      5     15           19                4
     452        121    11       14      5     15           19                4
     453        110    11       14      5     15           19                4
     454        641    11       14      5     15           19                4
     455        397     9       14      5     15           19                4
     456       1121    11       14      5     15           19                4
     457        390     9       14      5     15           19                4
     458        471    10       14      5     15           19                4
     459        472     9       14      5     15           19                4
     460        494    11       14      5     15           19                4
     461        477    10       14      5     15           19                4
     462        493    11       14      5     15           19                4
     463         48     9       14      5     15           19                4
     464         33     9       14      5     15           19                4
     465         32     9       14      5     15           19                4
     466         24    10       14      5     15           19                4
     467         26    10       14      5     15           19                4
     468        389     9       14      5     15           19                4
     469        509    10       14      5     15           19                4
     470        513    11       14      5     15           19                4
     471        293     9       14      5     15           19                4
     472        291    10       14      5     15           19                4
     473        292    10       14      5     15           19                4
     474        312     9       14      5     15           19                4
     475        229    11       14      5     15           19                4
     476        253    12       14      5     15           19                4
     477        233    11       14      5     15           19                4
     478        249    13       14      5     15           19                4
     479        232    11       14      5     15           19                4
     480        916    10       14      5     15           19                4
     481        537    10       14      5     15           19                4
     482        540    11       14      5     15           19                4
     483        593    11       14      5     15           19                4
     484        592    11       14      5     15           19                4
     485        594    10       14      5     15           19                4
     486        583    12       14      5     15           19                4
     487        586    12       14      5     15           19                4
     488        587    12       14      5     15           19                4
     489        572    11       14      5     15           19                4
     490        936     9       14      5     15           19                4
     491       1174    10       14      5     15           19                4
     492       1175    10       14      5     15           19                4
     493        545    10       14      5     15           19                4
     494        699    10       14      5     15           19                4
     495        702    10       14      5     15           19                4
     496        698    10       14      5     15           19                4
     497        720    12       14      5     15           19                4
     498        719    12       14      5     15           19                4
     499        881    10       14      5     15           19                4
     500        883    11       14      5     15           19                4
     501        897    10       14      5     15           19                4
     502        888    10       14      5     15           19                4
     503       1022    12       14      5     15           19                4
     504       1038    10       14      5     15           19                4
     505       1042    10       14      5     15           19                4
     506       1019    12       14      5     15           19                4
     507       1039    10       14      5     15           19                4
     508       1043    10       14      5     15           19                4
     509        450     8       14      5     15           19                4
     510        300     9       14      5     15           19                4
     511        198    11       14      5     15           19                4
     512        238    12       14      5     15           19                4
     513        219    12       14      5     15           19                4
     514        239    12       14      5     15           19                4
     515        246    12       14      5     15           19                4
     516        220    12       14      5     15           19                4
     517        248    13       14      5     15           19                4
     518        824     7       14      5     15           19                4
     519        828     8       14      5     15           19                4
     520        823     7       14      5     15           19                4
     521        846     8       14      5     15           19                4
     522        847     8       14      5     15           19                4
     523        868     9       14      5     15           19                4
     524        864     8       14      5     15           19                4
     525        860     8       14      5     15           19                4
     526        869     9       14      5     15           19                4
     527        863     8       14      5     15           19                4
     528        870     8       14      5     15           19                4
     529        558    11       14      5     15           19                4
     530        607    11       14      5     15           19                4
     531       1233    11       14      5     15           19                4
     532       1226    12       14      5     15           19                4
     533       1234    11       14      5     15           19                4
     534       1227    12       14      5     15           19                4
     535       1231    11       14      5     15           19                4
     536        906     9       14      5     15           19                4
     537        907     9       14      5     15           19                4
     538        904     9       14      5     15           19                4
     539        896    10       14      5     15           19                4
     540        973    12       14      5     15           19                4
     541        960    12       14      5     15           19                4
     542       1000    12       14      5     15           19                4
     543       1002    10       14      5     15           19                4
     544        966    11       14      5     15           19                4
     545       1001    11       14      5     15           19                4
     546        311     9       14      5     15           19                4
     547        301     9       14      5     15           19                4
     548        345    12       14      5     15           19                4
     549        339    11       14      5     15           19                4
     550        329    11       14      5     15           19                4
     551        334    10       14      5     15           19                4
     552        323    11       14      5     15           19                4
     553        322    11       14      5     15           19                4
     554        332    11       14      5     15           19                4
     555         54     9       14      5     15           19                4
     556         53     9       14      5     15           19                4
     557         47     9       14      5     15           19                4
     558         23    10       14      5     15           19                4
     559         41    10       14      5     15           19                4
     560         42     9       14      5     15           19                4
     561         40    10       14      5     15           19                4
     562         13    10       14      5     15           19                4
     563         10     9       14      5     15           19                4
     564         12    10       14      5     15           19                4
     565       1112     9       14      5     15           19                4
     566       1093    10       14      5     15           19                4
     567       1091    11       14      5     15           19                4
     568       1140     8       14      5     15           19                4
     569       1139     9       14      5     15           19                4
     570       1131     9       14      5     15           19                4
     571        230    11       14      5     15           19                4
     572        252    12       14      5     15           19                4
     573        263    12       14      5     15           19                4
     574        274    13       14      5     15           19                4
     575        281    12       14      5     15           19                4
     576        264    12       14      5     15           19                4
     577        273    13       14      5     15           19                4
     578        282    12       14      5     15           19                4
     579        635    11       14      5     15           19                4
     580        638    12       14      5     15           19                4
     581        680    11       14      5     15           19                4
     582        648    11       14      5     15           19                4
     583        665    11       14      5     15           19                4
     584        125     9       14      5     15           19                4
     585        100    10       14      5     15           19                4
     586         72    11       14      5     15           19                4
     587         99    10       14      5     15           19                4
     588        425    10       14      5     15           19                4
     589        426    10       14      5     15           19                4
     590        419    10       14      5     15           19                4
     591        440    12       14      5     15           19                4
     592        421     9       14      5     15           19                4
     593        809     8       14      5     15           19                4
     594        805     8       14      5     15           19                4
     595        796     9       14      5     15           19                4
     596        766     8       14      5     15           19                4
     597        789    11       14      5     15           19                4
     598        790    11       14      5     15           19                4
     599        470    10       14      5     15           19                4
     600        484    10       14      5     15           19                4
     601       1107     9       14      5     15           19                4
     602       1105     9       14      5     15           19                4
     603       1073    10       14      5     15           19                4
     604       1104     9       14      5     15           19                4
     605        189    12       14      5     15           19                4
     606        205    12       14      5     15           19                4
     607        173    10       14      5     15           19                4
     608        202    12       14      5     15           19                4
     609        155    10       14      5     15           19                4
     610        145    10       14      5     15           19                4
     611        154    10       14      5     15           19                4
     612        151    10       14      5     15           19                4
     613        163    11       14      5     15           19                4
     614        144    10       14      5     15           19                4
     615        884    11       14      5     15           19                4
     616        935    10       14      5     15           19                4
     617        887    10       14      5     15           19                4
```

</details>

<details><summary>Tree_Yoshino_Cherry_01_D.atree - 146 instances</summary>

```
instance owner_node depth mesh_rep levels LOD0 last coarsest_value_rule
       0         11     6        0      6      1            6                5
       1         15     6        0      6      1            6                5
       2         14     6        0      6      1            6                5
       3        215     7        0      6      1            6                5
       4        216     7        0      6      1            6                5
       5         33     7        0      6      1            6                5
       6         63     6        0      6      1            6                5
       7         66     7        0      6      1            6                5
       8        146     6        0      6      1            6                5
       9        157     7        0      6      1            6                5
      10        278     6        0      6      1            6                5
      11        290     6        0      6      1            6                5
      12        211     6        0      6      1            6                5
      13        229     6        0      6      1            6                5
      14        236     7        0      6      1            6                5
      15        230     6        0      6      1            6                5
      16         43     9        0      6      1            6                5
      17         49     9        0      6      1            6                5
      18        279     6        7      6      8           13                5
      19        289     8        7      6      8           13                5
      20         45     8        7      6      8           13                5
      21         40     8        7      6      8           13                5
      22         65     7        7      6      8           13                5
      23         92     9        7      6      8           13                5
      24         44     9        7      6      8           13                5
      25         38     9        7      6      8           13                5
      26          5     5        7      6      8           13                5
      27          6     5        7      6      8           13                5
      28          7     4        7      6      8           13                5
      29        147     6        7      6      8           13                5
      30        212     6        7      6      8           13                5
      31        237     7        7      6      8           13                5
      32        233     5        7      6      8           13                5
      33        238     6        7      6      8           13                5
      34        243     5        7      6      8           13                5
      35        241     6        7      6      8           13                5
      36        242     6        7      6      8           13                5
      37        254     6        7      6      8           13                5
      38        252     5        7      6      8           13                5
      39        247     5        7      6      8           13                5
      40        255     6        7      6      8           13                5
      41        249     6        7      6      8           13                5
      42        250     6        7      6      8           13                5
      43        218     7        7      6      8           13                5
      44        219     7        7      6      8           13                5
      45        140     8       14      5     15           19                4
      46        125     8       14      5     15           19                4
      47         27     9       14      5     15           19                4
      48         28     9       14      5     15           19                4
      49        163     6       14      5     15           19                4
      50        155     8       14      5     15           19                4
      51        153     9       14      5     15           19                4
      52        113     9       14      5     15           19                4
      53        122     7       14      5     15           19                4
      54        118     9       14      5     15           19                4
      55        119     9       14      5     15           19                4
      56        179     9       14      5     15           19                4
      57        203     9       14      5     15           19                4
      58        130     9       14      5     15           19                4
      59        136     8       14      5     15           19                4
      60        137     8       14      5     15           19                4
      61        264     8       14      5     15           19                4
      62        261     7       14      5     15           19                4
      63        268     6       14      5     15           19                4
      64        272     8       14      5     15           19                4
      65        274     8       14      5     15           19                4
      66         32     8       14      5     15           19                4
      67         31     8       14      5     15           19                4
      68        114     9       14      5     15           19                4
      69         84    10       14      5     15           19                4
      70        134     9       14      5     15           19                4
      71        190     9       14      5     15           19                4
      72        188     9       14      5     15           19                4
      73        194     9       14      5     15           19                4
      74        167     9       14      5     15           19                4
      75        174    10       14      5     15           19                4
      76        175     9       14      5     15           19                4
      77        202     9       14      5     15           19                4
      78        204     8       14      5     15           19                4
      79         51    10       14      5     15           19                4
      80         55     9       14      5     15           19                4
      81         52    10       14      5     15           19                4
      82        226     7       14      5     15           19                4
      83        227     7       14      5     15           19                4
      84        223     7       14      5     15           19                4
      85        224     7       14      5     15           19                4
      86         81    10       14      5     15           19                4
      87         85    10       14      5     15           19                4
      88         97     9       14      5     15           19                4
      89        102    10       14      5     15           19                4
      90         95    10       14      5     15           19                4
      91         98     9       14      5     15           19                4
      92        191     9       14      5     15           19                4
      93        187     9       14      5     15           19                4
      94        197     9       14      5     15           19                4
      95        195     9       14      5     15           19                4
      96        198     9       14      5     15           19                4
      97         72     9       14      5     15           19                4
      98        182    10       14      5     15           19                4
      99        173    10       14      5     15           19                4
     100        170    10       14      5     15           19                4
     101        177     8       14      5     15           19                4
     102         87    10       14      5     15           19                4
     103        131     9       14      5     15           19                4
     104        141     8       14      5     15           19                4
     105        124     8       14      5     15           19                4
     106        142     7       14      5     15           19                4
     107         71     9       14      5     15           19                4
     108         54     9       14      5     15           19                4
     109         57     8       14      5     15           19                4
     110        169    10       14      5     15           19                4
     111         58     8       14      5     15           19                4
     112        283     8       14      5     15           19                4
     113        287     9       14      5     15           19                4
     114        288     9       14      5     15           19                4
     115        284     8       14      5     15           19                4
     116         78     9       14      5     15           19                4
     117         74     9       14      5     15           19                4
     118         94    10       14      5     15           19                4
     119         88    10       14      5     15           19                4
     120        133     9       14      5     15           19                4
     121        103    10       14      5     15           19                4
     122        104     9       14      5     15           19                4
     123        107     9       14      5     15           19                4
     124        150     7       14      5     15           19                4
     125        160     8       14      5     15           19                4
     126        154     9       14      5     15           19                4
     127        159     8       14      5     15           19                4
     128         80    10       14      5     15           19                4
     129        260     7       14      5     15           19                4
     130        271     8       14      5     15           19                4
     131        106     9       14      5     15           19                4
     132        265     8       14      5     15           19                4
     133        275     8       14      5     15           19                4
     134        266     7       14      5     15           19                4
     135         39     9       14      5     15           19                4
     136         25     9       14      5     15           19                4
     137         21     8       14      5     15           19                4
     138         12     6       14      5     15           19                4
     139         24     9       14      5     15           19                4
     140         20     8       14      5     15           19                4
     141         75     9       14      5     15           19                4
     142        181    10       14      5     15           19                4
     143        115     8       14      5     15           19                4
     144        120     8       14      5     15           19                4
     145        205     7       14      5     15           19                4
```

</details>


